# -*- coding: utf-8 -*-
"""控制链路测试：意图解析、任务状态机、感知（仿真相机 → 检测 → 跟踪 → 测距）、标定产物。

运行： python tests/test_control.py
"""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from srobot import config
from srobot.control.task import Mode, TaskConfig, TaskState
from srobot.gait import Command
from srobot.hal.camera import CameraParams, SceneObject, SyntheticCamera
from srobot.perception import IoUTracker, MonocularRanger, PerceptionPipeline
from srobot.perception.detector import ColorBlobDetector
from srobot.speech.intent import IntentParser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---------------------------------------------------------------- 意图
CASES = [
    ("往前走", "move", "forward", "", ""),
    ("往后退", "move", "backward", "", ""),
    ("左转", "turn", "left", "", ""),
    ("右转一下", "turn", "right", "", ""),
    ("停下", "stop", "", "", ""),
    ("跟着我", "follow", "", "", ""),
    ("去找红色的瓶子", "seek", "", "bottle", "red"),
    ("找一下蓝色的杯子", "seek", "", "cup", "blue"),
    ("去拿那个盒子", "seek", "", "box", ""),
    ("垂降", "descend", "", "", ""),
    ("收线", "ascend", "", "", ""),
    ("蹲下", "sit", "", "", ""),
    ("回来", "return", "", "", ""),
    ("红色的瓶子", "seek", "", "bottle", "red"),      # 只有目标，隐含“去找”
    ("向钱走", "move", "forward", "", ""),            # ASR 错字，靠模糊匹配
    ("慢一点", "speed", "", "", ""),
    ("是", "confirm", "", "", ""),
    ("不对", "confirm", "", "", ""),
]


def test_intent_cases():
    p = IntentParser()
    bad = []
    for text, action, direction, target, color in CASES:
        it = p.parse(text)
        ok = (it.action == action and it.direction == direction
              and it.target == target and it.color == color)
        if not ok:
            bad.append((text, it.action, it.direction, it.target, it.color))
    assert not bad, bad


def test_intent_unknown_and_clarify():
    p = IntentParser()
    it = p.parse("今天天气怎么样")
    assert it.action == "unknown", it.action
    assert it.needs_clarify
    it2 = p.parse("去找")
    assert it2.action == "seek" and it2.needs_clarify


def test_reply_text():
    p = IntentParser()
    assert "红色的瓶子" in p.reply_for(p.parse("去找红色的瓶子"))
    assert p.reply_for(p.parse("停")) == "停"


# ---------------------------------------------------------------- 感知
def _pipeline():
    params = CameraParams()
    return PerceptionPipeline(ColorBlobDetector(), IoUTracker(),
                              MonocularRanger(params.fy, img_h=params.height), params.cx)


def test_detect_red_bottle_and_range():
    params = CameraParams()
    obj = SceneObject("bottle", "red", 1.20, 0.45)
    cam = SyntheticCamera(params, [obj], lambda: (0.0, 0.0, 0.0))
    img = cam.render()
    pipe = _pipeline()
    targets = pipe.process(img)
    assert targets, "没检测到目标"
    t = targets[0]
    assert t.color == "red", t.color
    assert t.cls_name == "bottle", t.cls_name
    true_d = math.hypot(1.20, 0.45)
    assert t.distance is not None
    assert abs(t.distance - true_d) / true_d < 0.35, (t.distance, true_d)
    assert t.bearing > 0, t.bearing      # 瓶子在左前方 → 左正


def test_detect_ignores_gray_box():
    params = CameraParams()
    obj = SceneObject("box", "white", 1.5, 0.0, height=0.2, width=0.2)
    cam = SyntheticCamera(params, [obj], lambda: (0.0, 0.0, 0.0))
    pipe = _pipeline()
    targets = pipe.process(cam.render())
    assert not targets, [(t.cls_name, t.color) for t in targets]


def test_tracker_keeps_id_across_frames():
    params = CameraParams()
    obj = SceneObject("bottle", "red", 1.2, 0.0)
    pose = [0.0, 0.0, 0.0]
    cam = SyntheticCamera(params, [obj], lambda: tuple(pose))
    pipe = _pipeline()
    ids = []
    for i in range(6):
        pose[0] = 0.05 * i          # 机器人缓慢前移
        t = pipe.process(cam.render())
        if t:
            ids.append(t[0].tid)
    assert len(set(ids)) == 1, ids


# ---------------------------------------------------------------- 状态机
def _targets(dist, bearing=0.0, color="red", cls="bottle"):
    class T:
        pass

    from srobot.perception import Target

    return [Target(tid=1, cls_name=cls, color=color, conf=0.9, box=(10, 10, 40, 80),
                   distance=dist, bearing=bearing)]


def test_seek_reaches_target():
    task = TaskState(TaskConfig(), None)
    p = IntentParser()
    task.on_intent(p.parse("去找红色的瓶子"))
    assert task.mode == Mode.SEEK
    step = 0
    while task.mode == Mode.SEEK and step < 2000:
        cmd = task.step(0.02, Command(), _targets(max(0.6, 1.5 - step * 0.005)))
        step += 1
    assert task.mode == Mode.IDLE, task.mode
    assert "找到" in task.speech[-1], task.speech[-1]


def test_seek_search_timeout():
    task = TaskState(TaskConfig(search_timeout=0.5), None)
    task.on_intent(IntentParser().parse("去找红色的瓶子"))
    t = 0.0
    while task.mode == Mode.SEEK and t < 3:
        task.step(0.02, Command(), [])
        t += 0.02
    assert task.mode == Mode.IDLE
    assert "没找到" in task.speech[-1]


def test_joystick_overrides_autonomy():
    task = TaskState(TaskConfig(), None)
    task.on_intent(IntentParser().parse("跟着我"))
    assert task.mode == Mode.FOLLOW
    task.step(0.02, Command(vx=0.08), [])
    assert task.mode == Mode.MANUAL


def test_estop_blocks_everything():
    task = TaskState(TaskConfig(), None)
    task.set_estop(True)
    task.on_intent(IntentParser().parse("去找红色的瓶子"))
    cmd = task.step(0.02, Command(vx=0.09), _targets(1.0))
    assert cmd.vx == 0 and cmd.wz == 0
    assert task.mode in (Mode.ESTOP, Mode.SEEK)


def test_winch_sequence():
    task = TaskState(TaskConfig(enable_winch=True), None)
    task.on_intent(IntentParser().parse("垂降"))
    assert task.mode == Mode.DESCEND
    for _ in range(200):
        task.step(0.05, Command(), [])
        if task.mode != Mode.DESCEND:
            break
    assert task.winch.length > 0.9
    assert task.mode == Mode.IDLE


# ---------------------------------------------------------------- 标定
def test_winch_disabled_by_default():
    """吐丝垂降已裁剪：默认说“垂降”应回执未启用，且不进入 DESCEND 模式。"""
    task = TaskState(TaskConfig(), None)
    reply = task.on_intent(IntentParser().parse("垂降"))
    assert "不启用" in reply, reply
    assert task.mode != Mode.DESCEND, task.mode


def test_servo_yaml_generated():
    path = os.path.join(ROOT, "configs", "servo.yaml")
    if not os.path.exists(path):
        return
    d = config.load(path)
    chans = (d.get("servo") or {}).get("channels") or []
    assert len(chans) == 16, len(chans)
    for c in chans:
        assert c["max_us"] > c["min_us"]
        assert 400 < c["center_us"] < 2600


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
