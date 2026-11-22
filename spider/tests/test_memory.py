# -*- coding: utf-8 -*-
"""人物记忆测试：在线聚类、持久化、淘汰、招呼语、与主循环接线。

不需要相机/模型：直接构造特征向量，测的是"记忆"这套逻辑本身。
"""
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from srobot import config, gait, legs                       # noqa: E402
from srobot.memory.people import PeopleMemory, Person       # noqa: E402
from srobot.perception.face import Face, FaceDetectorBase   # noqa: E402
from srobot.sim import SimWorld                             # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
A = [1.0, 0.0, 0.0]
A2 = [0.98, 0.15, 0.0]      # 同一个人的另一次（略偏）
B = [0.0, 1.0, 0.0]         # 另一个人
C = [0.0, 0.0, 1.0]


# ---------------------------------------------------------------- 聚类
def test_same_face_updates_one_person():
    m = PeopleMemory()
    p1, new1, _ = m.observe(A, now=1000)
    p2, new2, sim = m.observe(A2, now=2000)
    assert new1 is True and new2 is False
    assert p1.pid == p2.pid, "同一个人的第二张脸必须并进同一份档案"
    assert p2.seen == 2 and sim > 0.9 and p2.last_seen == 2000


def test_different_faces_make_separate_records():
    m = PeopleMemory()
    a, _, _ = m.observe(A)
    b, _, _ = m.observe(B)
    assert a.pid != b.pid
    assert len(m.people) == 2
    assert a.label().startswith("陌生")


def test_below_threshold_is_a_new_person():
    """像但不那么像（0.5 左右）→ 宁可新建档案，也不能认错。"""
    m = PeopleMemory(match_threshold=0.62)
    m.observe(A)
    mid = [0.6, 0.8, 0.0]            # 与 A 的余弦约 0.6
    p, is_new, _ = m.observe(mid)
    assert is_new is True and len(m.people) == 2


def test_embeddings_are_capped():
    m = PeopleMemory(max_emb=3)
    p, _, _ = m.observe(A)
    for i in range(6):
        m.observe([1.0, 0.02 * i, 0.0])
    assert len(p.emb) <= 3, "样本要有上限，否则档案会无限涨"


# ---------------------------------------------------------------- 持久化
def test_roundtrip_and_atomic_save():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "people.json")
        m = PeopleMemory(path, match_threshold=0.66)
        p, _, _ = m.observe(A, now=100)
        m.name_person(p.pid, "小王")
        m.note(p.pid, "去找红色的瓶子")
        assert m.save() is True
        assert json.load(open(path, encoding="utf-8"))["people"][0]["name"] == "小王"
        assert not os.path.exists(path + ".tmp"), "临时文件必须被原子替换掉"

        m2 = PeopleMemory(path)
        assert m2.stats()["named"] == 1
        assert m2.match_threshold == 0.66
        person = list(m2.people.values())[0]
        assert person.events[0]["text"] == "去找红色的瓶子"


def test_corrupted_file_does_not_crash():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "bad.json")
        open(path, "w", encoding="utf-8").write("{ 这不是 json")
        m = PeopleMemory(path)
        assert m.people == {} and m.error


# ---------------------------------------------------------------- 维护
def test_events_capped():
    m = PeopleMemory(max_events=2)
    p, _, _ = m.observe(A)
    for i in range(5):
        m.note(p.pid, "第%d句" % i)
    assert len(p.events) == 2 and p.events[-1]["text"] == "第4句"


def test_prune_keeps_named_people():
    m = PeopleMemory(max_people=2)
    p1, _, _ = m.observe(A, now=100)
    m.name_person(p1.pid, "小王")
    m.observe(B, now=200)
    m.observe(C, now=300)              # 超员 → 应该淘汰"最久没见且没名字"的
    assert p1.pid in m.people, "有名字的人不该被淘汰"
    assert len(m.people) == 2


def test_forget_and_lookup():
    m = PeopleMemory()
    p, _, _ = m.observe(A)
    m.name_person(p.pid, "小王")
    assert [x.pid for x in m.find_by_name("小王")] == [p.pid]
    assert m.recent(days=1)                 # 刚见过
    assert m.forget(p.pid) is True and not m.people


# ---------------------------------------------------------------- 招呼语
def test_greeting_wording_follows_memory():
    m = PeopleMemory()
    p, is_new, _ = m.observe(A, now=1000)
    assert "第一次见" in m.greeting_for(p, is_new, now=1000)

    p.seen = 2
    assert "又见面了" in m.greeting_for(p, False, now=2000)

    p.name = "小王"
    p.seen = 9
    p.first_seen = 1000
    msg = m.greeting_for(p, False, now=1000 + 3 * 86400)
    assert "小王" in msg and "3 天" in msg


# ---------------------------------------------------------------- 主循环接线
class FakeDetector(FaceDetectorBase):
    name = "fake"

    def detect(self, img):
        return [Face(box=(10, 10, 60, 60), score=0.99)]


class FakeRecognizer:
    """假识别器：直接给每张脸塞固定特征，用来验证记忆链路。"""
    ok = True
    error = ""
    emb = A

    def __init__(self, emb=None):
        if emb:
            self.emb = emb

    def annotate(self, img, faces):
        for f in faces:
            f.emb = list(self.emb)
        return faces

    def stats(self):
        return {"ok": True}


def world(tmp, recognizer=None):
    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    w = SimWorld(legs.build_robot(rc), gait.GaitConfig.from_dict(gc),
                 face_cfg={"enabled": True, "interval": 0.0, "greet": True,
                           "greet_cooldown": 0.0, "threshold": 0.62,
                           "memory": {"path": os.path.join(tmp, "people.json")}},
                 face_detector=FakeDetector(),
                 speech_cfg={"tts": {"backend": "null"}, "mic": {"enabled": False}})
    if recognizer is not None:
        w.recognizer = recognizer
    return w


def test_world_builds_memory_and_greets_differently():
    with tempfile.TemporaryDirectory() as d:
        w = world(d, FakeRecognizer(A))
        w._perceive()
        first = w.tts.last()
        assert "第一次见" in first, first
        assert w.memory.stats()["people"] == 1

        w._perceive()                     # 同一个人第二次
        assert "又见面了" in w.tts.last()
        p = list(w.memory.people.values())[0]
        assert p.seen == 2


def test_world_remembers_across_restart():
    with tempfile.TemporaryDirectory() as d:
        w = world(d, FakeRecognizer(A))
        w._perceive()
        pid = list(w.memory.people.values())[0].pid

        w2 = world(d, FakeRecognizer(A))   # 新进程：从磁盘恢复
        w2._perceive()
        assert list(w2.memory.people.values())[0].pid == pid
        assert "又见面了" in w2.tts.last(), "重启后必须认得这个人"


def test_telemetry_exposes_memory():
    with tempfile.TemporaryDirectory() as d:
        w = world(d, FakeRecognizer(B))
        w._perceive()
        st = w.state()
        assert st["face"]["memory"]["people"] == 1
        assert st["faces"][0]["name"].startswith("陌生")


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
