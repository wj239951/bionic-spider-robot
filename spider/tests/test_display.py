# -*- coding: utf-8 -*-
"""状态屏测试：I2C 写入格式、内容变化才刷屏、告警行、异常不拖垮线程。

不需要真 OLED：用假总线记录 write_i2c_block_data 的每一次调用。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from srobot.hal.display import (W, H, Ssd1306, StatusDisplay, make_display)  # noqa: E402


class FakeBus:
    def __init__(self, boom=False):
        self.calls = []
        self.boom = boom

    def write_i2c_block_data(self, addr, reg, data):
        if self.boom:
            raise OSError("no ack")
        self.calls.append((addr, reg, bytes(data)))


def state(**kw):
    st = {
        "mode": "tetrapod",
        "fps": 8.3,
        "task": {"mode": "SEEK"},
        "perception": {"level": 1},
        "speech": {"asr": "http-cloud", "tts": {"name": "piper", "error": ""},
                   "mic": {"running": True, "error": ""},
                   "cloud": {"error": ""}},
        "reply": "好的，去找红色的瓶子",
    }
    st.update(kw)
    return st


# ---------------------------------------------------------------- 驱动层
def test_init_sends_init_sequence():
    bus = FakeBus()
    Ssd1306(bus).init()
    regs = [c[1] for c in bus.calls]
    vals = [c[2][0] for c in bus.calls]
    assert 0xAE in vals and 0xAF in vals        # 关屏 → 开屏
    assert all(r == 0x00 for r in regs)         # 命令流用 0x00 控制字节


def test_show_writes_8_pages_of_128_bytes():
    from PIL import Image

    bus = FakeBus()
    drv = Ssd1306(bus)
    drv.init()
    n0 = len(bus.calls)
    drv.show(Image.new("1", (W, H), 1))
    page_writes = [c for c in bus.calls[n0:]]
    assert len(page_writes) == H // 8
    for (_addr, reg, data) in page_writes:
        assert reg == 0x40 and len(data) == W     # 数据流用 0x40
    assert page_writes[0][2][0] == 0xFF          # 全亮


def test_sh1106_uses_page_addressing():
    """1.3 寸屏多是 SH1106：没有开窗命令，要按页寻址并补 2 列偏移。"""
    from PIL import Image

    bus = FakeBus()
    drv = Ssd1306(bus, controller="sh1106")
    drv.init()
    n0 = len(bus.calls)
    drv.show(Image.new("1", (W, H), 1))
    cmds = [c[2][0] for c in bus.calls[n0:] if c[1] == 0x00]
    assert 0xB0 in cmds, "每页都要先发页地址命令"
    data_writes = [c for c in bus.calls[n0:] if c[1] == 0x40]
    assert len(data_writes) == H // 8
    assert 0x02 in cmds, "列地址低 4 位要带上 +2 偏移"
    assert 0x10 in cmds, "列地址高 4 位命令（0x10）也要发"


# ---------------------------------------------------------------- 组屏
def test_lines_show_mode_and_links():
    d = StatusDisplay(lambda: state())
    rows = d.lines(state())
    assert len(rows) == 6
    assert "SEEK" in rows[0]
    assert "L1" in rows[1] or "感知L1" in rows[1]


def test_error_shows_in_bottom_bar():
    d = StatusDisplay(lambda: state())
    st = state()
    st["speech"]["mic"]["error"] = "找不到 arecord"
    rows = d.lines(st)
    assert rows[-1].startswith("!"), rows[-1]
    assert "麦克风" in rows[-1]


def test_ok_when_everything_fine():
    d = StatusDisplay(lambda: state())
    assert not d.lines(state())[-1].startswith("!")


# ---------------------------------------------------------------- 日志流
def test_diff_log_reports_changes():
    cur = {"v": state()}
    d = StatusDisplay(lambda: cur["v"])
    d.tick()
    cur["v"] = state(mode="wave", reply="找到了")
    d.tick()
    joined = " ".join(d.logs)
    assert "步态 → wave" in joined
    assert "找到了" in joined


def test_only_redraws_when_content_changes():
    bus = FakeBus()
    d = StatusDisplay(lambda: state(), bus=bus)
    d.tick()
    d.tick()
    d.tick()
    assert d.frames == 1, "内容没变不该重复刷屏（省 I2C 带宽）"
    assert d.driver.writes == H // 8

    cur = {"v": state()}
    d2 = StatusDisplay(lambda: cur["v"], bus=FakeBus())
    d2.tick()
    cur["v"] = state(task={"mode": "IDLE"})
    d2.tick()
    assert d2.frames == 2


def test_render_image_has_pixels():
    d = StatusDisplay(lambda: state())
    img = d.render_image(state())
    assert img.size == (W, H)
    assert img.convert("L").getextrema()[1] > 0, "屏幕上得有东西"


def test_broken_bus_does_not_kill_thread():
    """屏线松了/地址不对时，线程必须活着并记错误，不能把整机带走。"""
    d = StatusDisplay(lambda: state(), bus=FakeBus(boom=True), interval=0.05)
    d.start()
    time.sleep(0.3)
    d.stop()
    assert d.error.startswith("display:")


def test_make_display_disabled_by_default():
    assert make_display(lambda: state(), {}) is None
    assert make_display(lambda: state(), {"enabled": False}) is None


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("  ok   %s" % name)
            except Exception as exc:
                fails += 1
                print("  FAIL %s: %s" % (name, exc))
    print("失败 %d 项" % fails)
    raise SystemExit(1 if fails else 0)
