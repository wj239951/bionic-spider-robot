# -*- coding: utf-8 -*-
"""相机后端测试：USB / CSI 的选路与降级。

CSI 用假的 picamera2 模块注入 sys.modules，所以不需要真树莓派也能验证：
· 有 picamera2 时能建起来、能读帧、能关；
· 没 picamera2 时自动退回合成相机，不抛异常；
· platform 上真装了两者时也不会互相干扰。
"""
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from srobot.hal.camera import (CameraParams, CsiCamera, SceneObject,   # noqa: E402
                               SyntheticCamera, make_camera)


def fake_picamera2(monkeypatch_modules=None):
    """造一个最小 picamera2 模块：capture_array 返回固定帧。"""
    import numpy as np

    class FakePicamera2:
        started = 0
        closed = 0

        def __init__(self, camera_num=0):
            self.camera_num = camera_num
            self._n = 0

        def create_preview_configuration(self, main=None):
            self.main = main
            return {"main": main}

        def configure(self, conf):
            self.conf = conf

        def start(self):
            FakePicamera2.started += 1

        def capture_array(self):
            self._n += 1
            return np.zeros((int(self.main["size"][1]), int(self.main["size"][0]), 3), dtype="uint8")

        def stop(self):
            pass

        def close(self):
            FakePicamera2.closed += 1

    mod = types.ModuleType("picamera2")
    mod.Picamera2 = FakePicamera2
    return mod, FakePicamera2


def test_csi_camera_reads_frames():
    import numpy as np  # noqa: F401

    mod, cls = fake_picamera2()
    saved = sys.modules.get("picamera2")
    sys.modules["picamera2"] = mod
    try:
        cam = CsiCamera(CameraParams(width=320, height=240), index=1, warmup=2)
        img = cam.read()
        assert img.size == (320, 240), "CSI 后端必须按配置分辨率出图"
        cam.close()
        assert cls.started == 1 and cls.closed == 1
    finally:
        if saved is None:
            sys.modules.pop("picamera2", None)
        else:
            sys.modules["picamera2"] = saved


def test_csi_selected_by_config():
    mod, _cls = fake_picamera2()
    saved = sys.modules.get("picamera2")
    sys.modules["picamera2"] = mod
    try:
        cam = make_camera({"camera": {"source": "csi", "index": 0},
                           "width": 320, "height": 240}, [], lambda: (0, 0, 0))
        assert isinstance(cam, CsiCamera)
        cam.close()
    finally:
        if saved is None:
            sys.modules.pop("picamera2", None)
        else:
            sys.modules["picamera2"] = saved


def test_missing_picamera2_falls_back_to_synthetic():
    """没装 picamera2（比如开发机）时，配了 csi 也必须能起来，退回合成相机。"""
    saved = sys.modules.pop("picamera2", None)
    try:
        cam = make_camera({"camera": {"source": "csi"},
                           "width": 160, "height": 120}, [], lambda: (0, 0, 0))
        assert isinstance(cam, SyntheticCamera)
        assert cam.render() is not None
    finally:
        if saved is not None:
            sys.modules["picamera2"] = saved


def test_synthetic_is_default():
    cam = make_camera({}, [SceneObject("bottle", "red", 1.0, 0.2)], lambda: (0, 0, 0))
    assert isinstance(cam, SyntheticCamera)
    img = cam.render()
    assert img is not None and img.size[0] > 0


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
