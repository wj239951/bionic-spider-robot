# -*- coding: utf-8 -*-
"""手柄映射测试（不需要真实手柄）。

运行： python tests/test_gamepad.py
"""
import math
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from srobot.hal.gamepad import Js0Reader, JsState, PyGameReader, map_state


def js_event(value, typ, number, time=0):
    return struct.pack("<IhBB", time, value, typ, number)


def test_center_is_zero():
    st = map_state([0, 0, 0, 0], [])
    assert st.vx == 0 and st.vy == 0 and st.wz == 0
    assert not st.active


def test_push_forward():
    """左摇杆推上 = 轴值 -1 → 前进为正。"""
    st = map_state([0, -1.0, 0, 0], [])
    assert 0.08 < st.vx <= 0.09, st.vx
    assert st.vy == 0


def test_push_back():
    st = map_state([0, 1.0, 0, 0], [])
    assert -0.09 <= st.vx < -0.08


def test_strafe_and_turn():
    st = map_state([1.0, 0, 0, 0], [])
    assert 0.03 < st.vy <= 0.05, st.vy
    st2 = map_state([0, 0, 1.0, 0], [])
    assert 0.5 < st2.wz <= 0.55, st2.wz


def test_deadzone():
    st = map_state([0.05, -0.05, 0.05, 0], [])
    assert st.vx == 0 and st.vy == 0 and st.wz == 0


def test_estop_button():
    st = map_state([0, -1.0, 0, 0], [1, 0, 0, 0])
    assert st.estop is True
    assert st.vx == 0 and st.wz == 0


def test_clear_estop_only_when_latched():
    a = map_state([0, 0, 0, 0], [0, 1, 0, 0], prev_estop=False)
    assert a.request == "", a.request
    b = map_state([0, 0, 0, 0], [0, 1, 0, 0], prev_estop=True)
    assert b.request == "clear_estop"


def test_recover_faults_button():
    st = map_state([0, 0, 0, 0], [0, 0, 1, 0])
    assert st.request == "clear_faults"


def test_payload_shape():
    st = map_state([0, -0.8, 0.4, 0], [])
    p = st.payload()
    assert set(p) <= {"vx", "vy", "wz", "estop", "request"}
    assert isinstance(p["vx"], float)


def test_no_device_is_graceful():
    """没有手柄时不能抛异常，只返回 None / 空列表。"""
    rd = PyGameReader(0)
    if rd.available:
        print("     （本机接了手柄，跳过无设备分支）")
        rd.close()
        return
    assert rd.read() is None
    assert isinstance(PyGameReader.list_devices(), list)


# ---------------------------------------------------------------- js0 零依赖解析
def test_js_axis_forward():
    """js 轴 1（左Y）推上 = -32768 → Xbox 轴 1 = -1 → 前进为正。"""
    s = JsState()
    assert s.feed(js_event(-32768, 0x02, 1)) == 1
    axes, btns = s.snapshot()
    assert abs(axes[1] - (-1.0)) < 1e-6, axes
    st = map_state(axes, btns)
    assert st.vx > 0.08, st.vx


def test_js_axis_remap_right_stick():
    """js 轴 3（ABS_RX=右X）应重映射到 Xbox 轴 2，驱动原地转。"""
    s = JsState()
    s.feed(js_event(32767, 0x02, 3))
    axes, _ = s.snapshot()
    assert axes[2] > 0.99, axes
    assert axes[3] == 0.0          # 右Y 未被误填
    st = map_state(axes, [])
    assert st.wz > 0.5, st.wz


def test_js_button_estop():
    s = JsState()
    s.feed(js_event(1, 0x01, 0))   # A 键按下
    axes, btns = s.snapshot()
    assert btns[0] == 1
    st = map_state([0, -1.0, 0, 0], btns)
    assert st.estop is True and st.vx == 0


def test_js_init_flag_ignored():
    """0x80 初始化标志不影响解析：0x82 仍按摇杆轴处理。"""
    s = JsState()
    s.feed(js_event(16384, 0x82, 0))
    axes, _ = s.snapshot()
    assert abs(axes[0] - 0.5) < 1e-3, axes


def test_js_multiple_events_one_buffer():
    s = JsState()
    data = js_event(-32768, 0x02, 1) + js_event(1, 0x01, 2) + js_event(32767, 0x02, 3)
    assert s.feed(data) == 3
    axes, btns = s.snapshot()
    assert axes[1] < -0.99 and axes[2] > 0.99 and btns[2] == 1


def test_js_partial_event_split():
    """一个 8 字节事件分两次喂入：第一次不足 8 字节不消费，第二次补齐才生效。"""
    s = JsState()
    ev = js_event(-32768, 0x02, 1)
    assert s.feed(ev[:4]) == 0
    assert s.snapshot()[0][1] == 0.0
    assert s.feed(ev[4:]) == 1
    assert s.snapshot()[0][1] < -0.99


def test_js_normalize_range():
    s = JsState()
    s.feed(js_event(-32768, 0x02, 0) + js_event(32767, 0x02, 3))
    axes, _ = s.snapshot()
    assert axes[0] == -1.0
    assert 0.999 < axes[2] <= 1.0


def test_js_custom_axis_map():
    """不同驱动右X在 js 轴 2 时，可用自定义映射纠正。"""
    s = JsState(axis_map={0: 0, 1: 1, 2: 2, 3: 3})
    s.feed(js_event(32767, 0x02, 2))
    assert s.snapshot()[0][2] > 0.99


def test_js0_no_device_is_graceful():
    rd = Js0Reader("/dev/input/definitely-not-a-joystick")
    assert rd.available is False
    assert rd.read() is None
    assert rd.read_raw() is None
    assert isinstance(Js0Reader.list_devices(), list)
    rd.close()


def run_all():
    fns = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    ok = 0
    for name, fn in fns:
        try:
            fn()
            print("  PASS  %s" % name)
            ok += 1
        except AssertionError as e:
            print("  FAIL  %s -> %s" % (name, e))
    print("%d/%d 通过" % (ok, len(fns)))
    return 0 if ok == len(fns) else 1


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    raise SystemExit(run_all())
