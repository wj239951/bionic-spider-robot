# -*- coding: utf-8 -*-
"""回归测试：P0 止血项的验收（protect 渲染 / 相机接口 / 相机空帧 / 生命周期 / 急停）。

只依赖 numpy + pillow（与项目现有测试一致）。
"""
from __future__ import annotations

import os
import sys
import time
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from srobot import config, gait, legs  # noqa: E402
from srobot.sim import FrameHub, SimWorld  # noqa: E402


def load_world(**kw):
    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    return SimWorld(legs.build_robot(rc), gait.GaitConfig.from_dict(gc),
                    size=(240, 180), **kw)


# ---------------------------------------------------------------- P0-1
def test_protect_mode_renders_without_keyerror():
    """任意进入 protect 的断腿组合都不能让渲染抛异常（旧实现字典只有两个键）。"""
    from srobot import render

    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    robot, cfg = legs.build_robot(rc), gait.GaitConfig.from_dict(gc)
    for combo in (("L1", "L2"), ("L1", "L3", "R2", "R4"), ("L1", "L2", "L3", "L4")):
        eng = gait.GaitEngine(robot, cfg)
        for lid in combo:
            eng.set_fault(lid, True)
        assert eng.mode == "protect", (combo, eng.mode)
        render.render(eng, robot, size=(320, 240))   # 旧实现这里 KeyError


def test_sim_loop_survives_render_error(monkeypatch):
    """渲染异常不许杀死 sim 线程：健康度要降级、遥测继续更新。"""
    w = load_world()
    w.fps = 50.0

    def boom(*_a, **_k):
        raise RuntimeError("render boom")

    monkeypatch.setattr("srobot.sim.render.render", boom)
    w.start()
    try:
        time.sleep(0.5)
        t1 = w.state()["t"]
        time.sleep(0.4)
        t2 = w.state()["t"]
        assert w.state()["health"] == "degraded"
        assert t2 > t1, "渲染异常后控制回路必须还活着"
    finally:
        w.stop()


# ---------------------------------------------------------------- P0-2 / P0-7
def test_synthetic_camera_has_read_alias():
    from srobot.hal.camera import CameraParams, SyntheticCamera

    cam = SyntheticCamera(CameraParams(), [], lambda: (0.0, 0.0, 0.0))
    img = cam.read()
    assert img is not None and img.size == (480, 320)


def test_sim_uses_read_interface(monkeypatch):
    """USB 相机只有 read()：sim 必须调 read()，不能调已被移除的 render()。"""
    fake = types.ModuleType("cv2")
    fake.CAP_PROP_FRAME_WIDTH = 3
    fake.CAP_PROP_FRAME_HEIGHT = 4
    fake.COLOR_BGR2RGB = 4
    fake.cvtColor = lambda a, b: a

    class Cap:
        def __init__(self, *_a):
            self.ok = True

        def isOpened(self):
            return True

        def read(self):
            import numpy as np
            return True, np.zeros((320, 480, 3), np.uint8)

        def set(self, *_a):
            pass

        def release(self):
            pass

    fake.VideoCapture = lambda idx: Cap()
    monkeypatch.setitem(sys.modules, "cv2", fake)

    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    w = SimWorld(legs.build_robot(rc), gait.GaitConfig.from_dict(gc),
                 size=(320, 240), camera_cfg={"camera": {"source": "usb"}})
    assert w.camera.name == "usb"
    w._perceive()                        # 旧实现这里 AttributeError: no render
    assert w.state()["cam"]["source"] == "usb"


def test_camera_read_failure_keeps_last_frame():
    w = load_world()
    w._perceive()
    first = w.frame
    assert first is not None

    class Broken:
        name = "broken"

        def read(self):
            raise RuntimeError("camera unplugged")

        def close(self):
            pass

    w.camera = Broken()
    w._perceive()
    assert w.frame is first, "相机读失败应保留上一帧"
    assert w.camera_misses >= 0 and w.state()["health"] in ("ok", "degraded")


def test_face_read_exception_does_not_escape(monkeypatch):
    """CSI 人脸相机 read() 抛异常时，_perceive_faces 不许把异常抛出去（P0-7）。"""
    w = load_world()
    w._face_cam_src = "csi"

    class Boom:
        def read(self):
            raise RuntimeError("csi read boom")

        def close(self):
            pass

    w._face_cam = Boom()

    class Det:
        name = "fake"

        def detect(self, *_a):
            return []

    w.face_det = Det()
    w.frame = w._read_frame()
    w._perceive_faces()                 # 旧实现异常直接穿透


# ---------------------------------------------------------------- P0-10
def test_frame_hub_closed_stops_waiting():
    hub = FrameHub()
    hub.publish(b"x")
    hub.close()
    t0 = time.perf_counter()
    for _ in range(50):
        hub.wait(-1, timeout=1.0)
    assert time.perf_counter() - t0 < 0.2, "close() 后 wait 必须立刻返回"
    assert hub.closed() is True


def test_start_is_idempotent_and_stop_joins():
    import threading

    w = load_world()
    w.start()
    w.start()
    time.sleep(0.2)
    assert len([t for t in threading.enumerate() if t.name == "sim"]) == 1
    w.stop()
    time.sleep(0.1)
    assert not any(t.name == "sim" and t.is_alive() for t in threading.enumerate())
    assert w.hub.closed() and w.hub_cam.closed()


def test_exception_in_advance_is_captured(monkeypatch):
    w = load_world()
    w.fps = 50.0

    def boom(elapsed):
        raise RuntimeError("advance boom")

    w._advance = boom
    w.start()
    try:
        time.sleep(0.4)
        st = w.state()
        assert st["health"] == "degraded"
        assert any("advance" in e for e in st["errors"]), st["errors"]
    finally:
        w.stop()


# ---------------------------------------------------------------- P0-8 / P0-9
def test_reset_keeps_estop():
    w = load_world()
    w.apply({"estop": True})
    assert w.eng.estop and w.task.estop
    res = w.apply({"reset": True})
    assert res["estop"] is True
    assert w.eng.estop and w.task.estop, "复位不能静默解除急停"
    w.apply({"estop": False})
    assert not w.eng.estop and not w.task.estop


def test_bad_leg_id_raises_and_keeps_mask_size():
    w = load_world()
    with pytest.raises(ValueError):
        w.apply({"fault": "BOGUS"})
    assert len(w.eng.mask) == len(w.robot.leg_ids)


def test_non_finite_command_rejected():
    w = load_world()
    with pytest.raises(ValueError):
        w.apply({"vx": "nan"})
    with pytest.raises(ValueError):
        w.apply({"vx": "inf"})
    with pytest.raises(ValueError):
        w.apply({"vx": "abc"})
