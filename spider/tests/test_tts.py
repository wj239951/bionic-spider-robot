# -*- coding: utf-8 -*-
"""TTS（让机器人开口）测试：非阻塞、降级、失败不崩、临时文件不残留。

不需要声卡：合成器与播放器都注入替身，所以 CI/笔记本上能跑。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from srobot.speech.tts import (CommandTts, NullTts, PiperTts, TtsBackend,  # noqa: E402
                               make_tts)


# ---------------------------------------------------------------- 替身
class FakeSpeaker:
    def __init__(self):
        self.played = []

    def __call__(self, path):
        self.played.append(path)


def runner_writes(created):
    """假合成器：把 {out} 参数当文件写 200 字节（模拟写出 wav），并记下命令。"""
    def run(cmd, stdin_text):
        created.append((cmd, stdin_text))
        for a in cmd:
            if isinstance(a, str) and a.endswith(".wav"):
                with open(a, "wb") as f:
                    f.write(b"RIFF" + b"\0" * 196)
        return True
    return run


def runner_fails(cmd, stdin_text):
    return False


def wait_idle(tts, timeout=3.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if tts.stats()["queued"] == 0:
            time.sleep(0.05)          # 让工作线程把播放也做完
            return
        time.sleep(0.01)


# ---------------------------------------------------------------- 基础
def test_null_tts_keeps_subtitles():
    tts = make_tts({})
    assert isinstance(tts, NullTts)
    tts.say("好的，去找红色的瓶子")
    assert tts.last() == "好的，去找红色的瓶子"
    assert tts.stats()["speak"] is False


def test_say_is_non_blocking():
    """say() 必须立刻返回：步态是 50 Hz 的，TTS 一旦阻塞腿就卡。"""
    sp = FakeSpeaker()

    def slow_run(cmd, stdin_text):
        time.sleep(0.2)
        for a in cmd:
            if a.endswith(".wav"):
                open(a, "wb").write(b"RIFF" + b"\0" * 196)
        return True

    tts = CommandTts({"exe": "echo", "command": ["{out}"]}, sp, slow_run)
    t0 = time.perf_counter()
    for i in range(5):
        tts.say("第 %d 句" % i)
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.1, "say() 花了 %.3f s，说明它在同步合成" % elapsed
    tts.stop()


def test_command_tts_synthesizes_and_plays():
    sp, created = FakeSpeaker(), []
    tts = PiperTts({"piper_model": "m.onnx", "piper_exe": "piper"}, sp, runner_writes(created))
    tts.say("找到了")
    wait_idle(tts)
    tts.stop()
    cmd, stdin_text = created[0]
    assert cmd[0] == "piper" and "--model" in cmd and "m.onnx" in cmd
    assert stdin_text == "找到了"
    assert len(sp.played) == 1
    assert tts.stats()["played"] == 1
    assert not os.path.exists(sp.played[0]), "临时 wav 必须删掉"


def test_synthesis_failure_falls_back_silently():
    sp = FakeSpeaker()
    tts = CommandTts({"exe": "echo", "command": ["{out}"]}, sp, runner_fails)
    tts.say("这句会合成失败")
    wait_idle(tts)
    tts.stop()
    assert sp.played == []
    assert tts.last() == "这句会合成失败"        # 字幕仍在
    assert "命令失败" in tts.error


def test_queue_drops_oldest_when_busy():
    """队列满时丢最旧的：宁可少说一句，不能让内存无限涨。"""
    sp = FakeSpeaker()

    def slow_ok(cmd, stdin_text):
        time.sleep(0.15)
        for a in cmd:
            if a.endswith(".wav"):
                open(a, "wb").write(b"RIFF" + b"\0" * 196)
        return True

    tts = CommandTts({"exe": "echo", "command": ["{out}"], "max_queue": 1}, sp, slow_ok)
    for i in range(4):
        tts.say("句%d" % i)
    wait_idle(tts, timeout=4)
    tts.stop()
    assert tts.stats()["dropped"] >= 2


def test_stop_is_clean():
    sp = FakeSpeaker()
    tts = CommandTts({"exe": "echo", "command": ["{out}"]}, sp, runner_writes([]))
    tts.say("一句话")
    tts.stop()
    assert tts.stats()["queued"] == 0


# ---------------------------------------------------------------- 工厂与降级
def test_factory_picks_backend():
    assert make_tts({"backend": "piper"}).name == "piper"
    assert make_tts({"backend": "espeak"}).name == "espeak"
    assert make_tts({"backend": "edge"}).name == "edge"
    assert isinstance(make_tts({"backend": "不存在的后端"}), NullTts)


def test_auto_with_nothing_installed_degrades_to_null():
    """CI/笔记本上 piper/espeak/edge 都没装，auto 必须安静退到 null，而不是抛异常。"""
    tts = make_tts({"backend": "auto"})
    assert isinstance(tts, TtsBackend)
    tts.say("测试")
    assert tts.last() == "测试"


def test_speak_false_records_without_playing():
    sp = FakeSpeaker()
    tts = CommandTts({"exe": "echo", "command": ["{out}"], "speak": False}, sp, runner_writes([]))
    tts.say("只记字幕")
    time.sleep(0.1)
    assert sp.played == []
    assert tts.last() == "只记字幕"


def test_stats_shape_for_telemetry():
    tts = make_tts({})
    st = tts.stats()
    for k in ("name", "speak", "queued", "played", "dropped", "error"):
        assert k in st


# ---------------------------------------------------------------- 首句优先
def test_split_clauses_off_keeps_one_sentence():
    """默认（不配 split_clauses）保持整句，不影响现有调用方。"""
    tts = NullTts({"split_min_chars": 4})
    tts.say("第一句话在这里，第二句话在后面")
    assert tts.history == ["第一句话在这里，第二句话在后面"]


def test_split_clauses_speaks_first_clause_first():
    """开启后长句切成两段入队：前半句先合成先播，缩短开口等待。"""
    tts = NullTts({"split_clauses": True, "split_min_chars": 4})
    tts.say("第一句话在这里，第二句话在后面")
    assert tts.history == ["第一句话在这里，", "第二句话在后面"]
    assert tts.last() == "第二句话在后面"


def test_split_clauses_keeps_short_text_intact():
    tts = NullTts({"split_clauses": True, "split_min_chars": 12})
    tts.say("好的，我去")
    assert tts.history == ["好的，我去"]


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
