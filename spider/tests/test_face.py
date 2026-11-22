# -*- coding: utf-8 -*-
"""人脸功能测试：特征比对、样本库存取、缺依赖时的降级、与主循环的接线。

没有相机、没装 opencv 也能跑：检测器用替身注入，特征向量直接构造。
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from srobot import config, gait, legs                           # noqa: E402
from srobot.perception.face import (DEFAULT_THRESHOLD, Face,     # noqa: E402
                                    FaceDetectorBase, FaceGallery, FaceRecognizer,
                                    NullFaceDetector, cosine, make_face_detector)
from srobot.sim import SimWorld                                  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def world(**kw):
    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    return SimWorld(legs.build_robot(rc), gait.GaitConfig.from_dict(gc), **kw)


class FakeDetector(FaceDetectorBase):
    """总是返回一张固定的人脸（不看画面）。"""
    name = "fake"

    def __init__(self, faces=None):
        self.faces = faces if faces is not None else [Face(box=(100, 60, 80, 80), score=0.99)]

    def detect(self, img):
        return list(self.faces)


# ---------------------------------------------------------------- 比对
def test_cosine_basics():
    assert cosine([1, 0], [1, 0]) == 1.0
    assert abs(cosine([1, 0], [0, 1])) < 1e-9
    assert cosine([], [1]) == 0.0
    assert cosine([1, 2], [1, 2, 3]) == 0.0          # 维度不一致


def test_gallery_identifies_and_rejects():
    g = FaceGallery(None, threshold=0.62)
    g.add("小王", [1.0, 0.0, 0.0])
    g.add("小李", [0.0, 1.0, 0.0])
    name, d = g.identify([0.98, 0.19, 0.0])          # 与小王很近
    assert name == "小王" and d > 0.9
    name2, d2 = g.identify([0.6, 0.6, 0.5])          # 都不太像
    assert name2 == "", "低于阈值必须返回空名，不能瞎认"
    assert 0 < d2 < 0.62


def test_gallery_roundtrip():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "faces.json")
        g = FaceGallery(path, 0.7)
        g.add("小王", [0.1, 0.2, 0.3], note="front")
        g.save()
        assert json.load(open(path, encoding="utf-8"))["faces"][0]["name"] == "小王"
        g2 = FaceGallery(path)
        assert g2.known() == ["小王"] and g2.threshold == 0.7


def test_recognizer_without_model_is_disabled():
    rec = FaceRecognizer({"recognizer_model": "models/没有这个.onnx"})
    assert rec.ok is False
    f = [Face(box=(1, 2, 3, 4))]
    assert rec.annotate(None, f) is f, "没模型时必须原样返回，不能改结果也不能抛"


# ---------------------------------------------------------------- 工厂与降级
def test_factory_disabled_returns_null():
    assert isinstance(make_face_detector({}), NullFaceDetector)
    assert isinstance(make_face_detector({"enabled": False}), NullFaceDetector)
    assert make_face_detector({}).detect(None) == []


def test_factory_never_raises_when_opencv_missing():
    """没装 opencv 时也要安静退回 Null，而不是把启动流程炸掉。"""
    try:
        import cv2  # noqa: F401
        has_cv = True
    except Exception:
        has_cv = False
    det = make_face_detector({"enabled": True, "backend": "haar"})
    assert isinstance(det, FaceDetectorBase)
    if not has_cv:
        assert isinstance(det, NullFaceDetector)


# ---------------------------------------------------------------- 主循环接线
def test_world_exposes_faces_in_telemetry():
    w = world(face_cfg={"enabled": True, "interval": 0.0},
              face_detector=FakeDetector())
    w._perceive()
    tel = w.state()
    assert len(tel["faces"]) == 1
    assert tel["faces"][0]["box"] == [100.0, 60.0, 80.0, 80.0]
    assert tel["face"]["detector"] == "fake"


def test_world_greets_once_then_cools_down():
    w = world(face_cfg={"enabled": True, "interval": 0.0, "greet": True,
                        "greet_cooldown": 60.0},
              face_detector=FakeDetector(),
              speech_cfg={"tts": {"backend": "null"}, "mic": {"enabled": False}})
    w._perceive()
    assert any("小蜘蛛" in s for s in w.tts.history), "第一次见到人应该打招呼"
    n = len(w.tts.history)
    w._perceive()
    assert len(w.tts.history) == n, "冷却期内不该重复打招呼"


def test_world_without_face_keeps_working():
    """默认不启用人脸：不影响原有功能，faces 是空列表。"""
    w = world()
    w._perceive()
    assert w.state()["faces"] == []
    assert isinstance(w.face_det, NullFaceDetector)


def test_face_failure_never_breaks_perception():
    class Boom(FaceDetectorBase):
        name = "boom"

        def detect(self, img):
            raise RuntimeError("相机炸了")

    w = world(face_cfg={"enabled": True, "interval": 0.0}, face_detector=Boom())
    w._perceive()                       # 不允许抛出
    assert w.state()["faces"] == []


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
