# -*- coding: utf-8 -*-
"""状态屏：128×64 I2C OLED（SSD1306），显示状态 / 日志流 / 告警。

为什么用 PIL 渲染而不是手写点阵字库：
· 中文点阵字库要几百 KB 的表，还得自己对码点；PIL 直接用系统 TTF，中英文都能画；
· 渲染结果是一张 1-bit 图，按 SSD1306 的"页"格式打包即可，逻辑很短；
· 没硬件时把同一张图存成 PNG 就能看效果，也能进单测。

总线是注入的（smbus2 风格：`write_i2c_block_data(addr, reg, data)`），
所以 CI 里用假总线就能验证"有没有真的往屏上写、内容变没变"。

硬件接线（0.96" SSD1306）：
    VCC → 3V3   GND → GND   SDA → GPIO2(SCL/SDA 的 SDA，pin3)   SCL → GPIO3(pin5)
    地址 0x3C，和 PCA9685（0x40）在同一条 I2C 上，不冲突。
"""
from __future__ import annotations

import os
import threading
import time
from collections import deque
from typing import Callable, Deque, Dict, List, Optional, Sequence

W, H = 128, 64

# SSD1306 初始化序列（128×64）
INIT_SEQ = (
    0xAE, 0xD5, 0x80, 0xA8, 0x3F, 0xD3, 0x00, 0x40, 0x8D, 0x14, 0x20, 0x00,
    0xA1, 0xC8, 0xDA, 0x12, 0x81, 0xCF, 0xD9, 0xF1, 0xDB, 0x40, 0xA4, 0xA6,
    0xAF,
)

FONT_CANDIDATES = (
    r"C:\Windows\Fonts\msyh.ttc",                 # 开发机
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
)


def find_font() -> Optional[str]:
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            return p
    return None


def has_cjk(font_path: Optional[str]) -> bool:
    if not font_path:
        return False
    low = font_path.lower()
    return any(k in low for k in ("msyh", "wqy", "noto", "cjk", "hei", "song"))


class Ssd1306:
    """最小 SSD1306 驱动：只有 init / show(image) 两个动作。"""

    def __init__(self, bus, addr: int = 0x3C, size=(W, H), controller: str = "ssd1306"):
        self.bus = bus
        self.addr = addr
        self.size = size
        # SSD1306 = 0.96"（128 列 RAM）；SH1106 = 1.3"（132 列 RAM，需要按页寻址并补 2 列偏移）
        self.controller = str(controller or "ssd1306").lower()
        self.writes = 0

    def _cmd(self, *cmds: int) -> None:
        for c in cmds:
            self.bus.write_i2c_block_data(self.addr, 0x00, [c & 0xFF])

    def init(self) -> None:
        # 一次发完初始化序列（部分实现不支持长包，分批发更保险）
        for c in INIT_SEQ:
            self.bus.write_i2c_block_data(self.addr, 0x00, [c])
        if self.controller != "sh1106":
            # SSD1306：开窗（列 0..127，页 0..7），之后可以整屏连写
            for c in (0x21, 0x00, 0x7F, 0x22, 0x00, 0x07):
                self.bus.write_i2c_block_data(self.addr, 0x00, [c])

    def show(self, img) -> None:
        """img：PIL 1-bit 图，尺寸必须等于 self.size。"""
        w, h = self.size
        if img.size != (w, h):
            img = img.resize((w, h))
        px = img.convert("1").load()
        for page in range(h // 8):
            data = bytearray(w)
            for x in range(w):
                byte = 0
                for bit in range(8):
                    if px[x, page * 8 + bit]:
                        byte |= 1 << bit
                data[x] = byte
            if self.controller == "sh1106":
                # SH1106 没有 SSD1306 那种开窗命令，得每页先设页地址与列地址；
                # 它的 RAM 是 132 列，可用区从第 2 列开始，所以要 +2 的列偏移。
                self.bus.write_i2c_block_data(self.addr, 0x00, [0xB0 + page])
                self.bus.write_i2c_block_data(self.addr, 0x00, [0x02 & 0x0F])
                self.bus.write_i2c_block_data(self.addr, 0x00, [0x10 | ((0x02 >> 4) & 0x0F)])
            self.bus.write_i2c_block_data(self.addr, 0x40, list(data))
            self.writes += 1


class StatusDisplay:
    """状态屏：定时把 world.state() 压成 6 行，画出来；同时保留最近若干条日志。"""

    def __init__(self, state_fn: Callable[[], Dict], bus=None,
                 interval: float = 0.25, log_lines: int = 3,
                 font_path: Optional[str] = None, preview: Optional[str] = None,
                 controller: str = "ssd1306"):
        self.state_fn = state_fn
        self.interval = max(0.05, float(interval))
        self.log_lines = max(0, int(log_lines))
        self.font_path = font_path or find_font()
        self.cjk = has_cjk(self.font_path)
        self.preview = preview
        self.driver = Ssd1306(bus, controller=controller) if bus is not None else None
        self.logs: Deque[str] = deque(maxlen=16)
        self.error = ""      # 驱动/渲染失败（屏挂了）
        self.warn = ""       # 遥测里发现的功能异常（麦克风、TTS、云）
        self.frames = 0
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._last = ""
        self._prev: Dict[str, object] = {}

    # ---------------------------------------------------------------- 日志
    def log(self, msg: str) -> None:
        msg = (msg or "").strip()
        if msg:
            self.logs.append(msg)

    def _diff_log(self, st: Dict) -> None:
        """从遥测里"变化"生成日志行：这样不用改 world 的代码就能有流式输出。"""
        def g(*path, default=None):
            cur = st
            for k in path:
                if not isinstance(cur, dict):
                    return default
                cur = cur.get(k, default)
            return cur

        now = {
            "mode": g("task", "mode"),
            "gait": g("mode"),
            "level": g("perception", "level"),
            "asr": g("speech", "asr"),
            "tts": g("speech", "tts", "name"),
            "mic": g("speech", "mic", "running"),
            "cloud_err": g("speech", "cloud", "error"),
            "mic_err": g("speech", "mic", "error"),
            "tts_err": g("speech", "tts", "error"),
            "reply": g("reply"),
        }
        prev = self._prev
        if prev:
            if now["mode"] != prev.get("mode"):
                self.log("任务 → %s" % now["mode"])
            if now["gait"] != prev.get("gait"):
                self.log("步态 → %s" % now["gait"])
            if now["level"] != prev.get("level"):
                self.log("感知降级 L%s" % now["level"])
            if now["reply"] != prev.get("reply") and now["reply"]:
                self.log("说：%s" % str(now["reply"])[:18])
        for key, label in (("mic_err", "麦克风"), ("tts_err", "语音合成"),
                           ("cloud_err", "云API")):
            if now[key] and now[key] != prev.get(key):
                self.log("!%s %s" % (label, str(now[key])[:16]))
        self._prev = now

    # ---------------------------------------------------------------- 组屏
    def lines(self, st: Dict) -> List[str]:
        """把遥测压成固定 6 行文本（单测直接断言这个，不用碰像素）。"""
        def g(*path, default=""):
            cur = st
            for k in path:
                if not isinstance(cur, dict):
                    return default
                cur = cur.get(k, default)
            return cur if cur is not None else default

        if self.cjk:
            head = "任务 %s  步态 %s" % (g("task", "mode", default="-"),
                                       g("mode", default="-"))
            batt = g("battery", default=None)
            batt_txt = "--" if batt is None else "%.0f%%" % float(batt)
            info = "%s 感知L%s 麦%s 语%s" % (
                batt_txt,
                g("perception", "level", default="?"),
                "通" if g("speech", "mic", "running") else "关",
                str(g("speech", "tts", "name", default="-"))[:4])
        else:
            head = "T:%s G:%s" % (g("task", "mode", default="-")[:6],
                                  g("mode", default="-")[:6])
            info = "L%s mic:%s tts:%s" % (g("perception", "level", default="?"),
                                          "on" if g("speech", "mic", "running") else "off",
                                          str(g("speech", "tts", "name", default="-"))[:5])

        rows = [head, info]
        rows.extend(list(self.logs)[-self.log_lines:] if self.log_lines else [])
        while len(rows) < 2 + self.log_lines:
            rows.append("")
        warn = self._warn(st)
        rows.append(warn)
        return rows[:2 + self.log_lines + 1]

    def _warn(self, st: Dict) -> str:
        for path, label in ((("speech", "mic", "error"), "麦克风"),
                            (("speech", "tts", "error"), "语音"),
                            (("speech", "cloud", "error"), "云API")):
            cur = st
            for k in path:
                cur = cur.get(k) if isinstance(cur, dict) else None
            if cur:
                self.warn = "%s: %s" % (label, cur)
                return "! %s: %s" % (label, str(cur)[:18])
        if int((st.get("perception") or {}).get("level", 1) or 1) >= 3:
            return "! 感知已降到颜色阈值"
        self.warn = ""
        return "OK  %s 中" % ((st.get("task", {}) or {}).get("mode", "-")) if self.cjk else "OK"

    # ---------------------------------------------------------------- 绘制
    @staticmethod
    def _fit(d, text: str, font, max_w: int) -> str:
        """按实际像素宽度截断（中文和英文宽度差一倍，不能按字符数切）。"""
        if not text:
            return ""
        try:
            if d.textlength(text, font=font) <= max_w:
                return text
        except Exception:
            return text[:20]
        lo, hi = 0, len(text)
        while lo < hi:                      # 二分找最长能放下的前缀
            mid = (lo + hi + 1) // 2
            try:
                if d.textlength(text[:mid], font=font) <= max_w:
                    lo = mid
                else:
                    hi = mid - 1
            except Exception:
                return text[:20]
        return text[:lo] if lo < len(text) else text

    def render_image(self, st: Dict):
        """按实测行高动态排版：放不下就少显示一条日志，绝不叠字、绝不越界。"""
        from PIL import Image, ImageDraw, ImageFont

        img = Image.new("1", (W, H), 0)
        d = ImageDraw.Draw(img)
        try:
            f_head = ImageFont.truetype(self.font_path, 11) if self.font_path else ImageFont.load_default()
            f_small = ImageFont.truetype(self.font_path, 8) if self.font_path else f_head
        except Exception:
            f_head = f_small = ImageFont.load_default()

        def h_of(font, sample="国A"):
            try:
                b = d.textbbox((0, 0), sample, font=font)
                return max(8, b[3] - b[1] + 1)
            except Exception:
                return 10

        h_head, h_small = h_of(f_head), h_of(f_small)
        bar_h = h_small + 2
        bar_top = H - bar_h

        rows = self.lines(st)
        y = -1                                     # 中文字体顶部有留白，往上提 1 px
        d.text((1, y), self._fit(d, rows[0], f_head, W - 2), font=f_head, fill=1)
        y += h_head - 1

        if y + h_small + 1 < bar_top:              # 有位置才画第二行（链接状态）
            d.text((1, y), self._fit(d, rows[1], f_small, W - 2), font=f_small, fill=1)
            y += h_small
        d.line([(0, y), (W - 1, y)], fill=1)
        y += 2

        logs = [r for r in rows[2:-1] if r]
        # 从最旧的开始丢，直到放得下
        while logs and y + len(logs) * h_small > bar_top:
            logs.pop(0)
        for r in logs:
            d.text((1, y), self._fit(d, r, f_small, W - 2), font=f_small, fill=1)
            y += h_small

        bar = rows[-1] if rows else ""
        d.rectangle([0, bar_top, W - 1, H - 1], fill=1)
        d.text((1, bar_top), self._fit(d, bar, f_small, W - 3), font=f_small, fill=0)
        return img

    def tick(self) -> List[str]:
        st = self.state_fn() or {}
        self._diff_log(st)
        rows = self.lines(st)
        key = "|".join(rows)
        if key != self._last:                 # 只在内容变化时刷屏，省 I2C 带宽
            self._last = key
            img = self.render_image(st)
            if self.driver is not None:
                if self.driver.writes == 0:
                    self.driver.init()
                self.driver.show(img)
            if self.preview:
                img.convert("L").save(self.preview)
            self.frames += 1
        return rows

    # ---------------------------------------------------------------- 线程
    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="oled", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while self._running:
            try:
                self.tick()
            except Exception as exc:          # 屏挂了也不能拖垮机器人
                self.error = "display: %s" % exc
            time.sleep(self.interval)

    def stop(self) -> None:
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None

    def stats(self) -> Dict:
        return {"driver": self.driver is not None, "frames": self.frames,
                "writes": self.driver.writes if self.driver else 0,
                "error": self.error, "warn": self.warn,
                "font": os.path.basename(self.font_path or "")}


def open_i2c_bus(bus_num: int = 1):
    """真机的 I2C 总线：优先 smbus2，其次 adafruit_blinka；都没有返回 None。"""
    try:
        from smbus2 import SMBus  # type: ignore

        return SMBus(bus_num)
    except Exception:
        pass
    try:
        from adafruit_blinka.microcontroller.generic_linux.i2c import I2C  # type: ignore

        class _B:
            def __init__(self):
                self.i2c = I2C(bus_num)

            def write_i2c_block_data(self, addr, reg, data):
                self.i2c.writeto(addr, bytes([reg]) + bytes(data))

        return _B()
    except Exception:
        return None


def make_display(state_fn: Callable[[], Dict], cfg: Optional[Dict] = None):
    """按配置造屏；没装 smbus 或没开就返回 None（整机照常跑）。"""
    cfg = cfg or {}
    if not cfg.get("enabled", False):
        return None
    bus = open_i2c_bus(int(cfg.get("i2c_bus", 1)))
    if bus is None:
        return None
    return StatusDisplay(state_fn, bus=bus,
                         interval=float(cfg.get("interval", 0.25)),
                         preview=cfg.get("preview"),
                         controller=str(cfg.get("controller", "ssd1306")))
