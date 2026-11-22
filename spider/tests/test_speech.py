# -*- coding: utf-8 -*-
"""语音采集链路测试：VAD 分段、采集环喂数据、配置退回。

不需要真麦克风：用合成 PCM 注入，所以能在 CI/笔记本上跑。
运行： python tests/test_speech.py
"""
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from srobot import config, gait, legs                       # noqa: E402
from srobot.sim import SimWorld                             # noqa: E402
from srobot.speech.asr import TextAsr, make_asr             # noqa: E402
from srobot.speech.mic import EnergyVad, MicCapture, make_mic, pcm_rms  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RATE = 16000


# ---------------------------------------------------------------- 合成音频
def tone(ms, freq=440, amp=0.3, rate=RATE):
    n = int(rate * ms / 1000)
    t = np.arange(n) / float(rate)
    return (np.sin(2 * np.pi * freq * t) * amp * 32767).astype("<i2").tobytes()


def quiet(ms, rate=RATE):
    return b"\x00\x00" * int(rate * ms / 1000)


# ---------------------------------------------------------------- 测试替身
class FakeAsr:
    name = "fake"

    def __init__(self):
        self.fed = []

    def feed(self, pcm):
        self.fed.append(pcm)

    def poll(self):
        return None

    def push(self, text):
        pass

    def end_utterance(self):
        self.ends = getattr(self, "ends", 0) + 1

    def start(self):
        pass

    def stop(self):
        pass


def _world(**kw):
    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    return SimWorld(legs.build_robot(rc), gait.GaitConfig.from_dict(gc), **kw)


# ---------------------------------------------------------------- VAD
def test_rms_scales_with_amplitude():
    assert pcm_rms(quiet(100)) < 1e-6
    assert pcm_rms(tone(100, amp=0.5)) > pcm_rms(tone(100, amp=0.1))
    assert pcm_rms(b"") == 0.0


def test_vad_drops_silence_and_keeps_preroll():
    """静音期不喂数据；一旦有语音，要把预卷一起补上，否则第一个字被吃掉。"""
    vad = EnergyVad(threshold=0.05, preroll_ms=200, hangover_ms=100, chunk_ms=100)
    assert vad.process(quiet(100)) == b""
    assert vad.process(quiet(100)) == b""
    loud = tone(100, amp=0.4)
    out = vad.process(loud)
    assert out.endswith(loud)
    assert len(out) > len(loud)          # 预卷被补进来了
    assert vad.speaking and vad.utterances == 1


def test_vad_hangover_then_stop():
    """拖尾必须喂（sherpa 靠尾部静音断句），拖尾结束后恢复不喂。"""
    vad = EnergyVad(threshold=0.05, preroll_ms=0, hangover_ms=200, chunk_ms=100)
    vad.process(tone(100, amp=0.4))
    assert vad.process(quiet(100)) != b""      # 拖尾第 1 块
    assert vad.process(quiet(100)) != b""      # 拖尾第 2 块 → 到点
    assert vad.process(quiet(100)) == b""      # 之后不再喂
    assert not vad.speaking


def test_vad_counts_utterances():
    vad = EnergyVad(threshold=0.05, preroll_ms=0, hangover_ms=100, chunk_ms=100)
    for _ in range(2):
        vad.process(tone(100, amp=0.4))
        vad.process(quiet(100))
        vad.process(quiet(100))
    assert vad.utterances == 2


# ---------------------------------------------------------------- 采集环
def test_mic_feeds_only_speech():
    asr = FakeAsr()
    mic = MicCapture(asr, {"sample_rate": RATE, "chunk_ms": 100,
                           "vad_threshold": 0.05, "preroll_ms": 100,
                           "hangover_ms": 100}, chunks=[quiet(300), tone(300), quiet(500)])
    assert mic.start()
    for _ in range(50):
        if not mic._running:
            break
        time.sleep(0.01)
    mic.stop()
    assert len(asr.fed) >= 3, "有语音时必须喂数据"
    st = mic.stats()
    assert st["utterances"] == 1
    assert asr.ends >= 1, "说完一句必须通知后端（整句上传型 ASR 靠这个发请求）"
    assert st["fed_kb"] > 0
    assert st["asr"] == "fake"


def test_mic_without_vad_feeds_everything():
    asr = FakeAsr()
    mic = MicCapture(asr, {"sample_rate": RATE, "chunk_ms": 100, "vad": False},
                     chunks=[quiet(200), tone(100), quiet(200)])
    mic.start()
    for _ in range(50):
        if not mic._running:
            break
        time.sleep(0.01)
    mic.stop()
    assert len(asr.fed) == 5 * 1  # 200+100+200 ms = 5 个 100 ms 帧


def test_mic_unavailable_is_graceful():
    mic = MicCapture(FakeAsr(), {"command": ["绝对不存在的程序-xyz"]})
    assert mic.available() is False
    assert mic.start() is False
    assert "找不到" in mic.error


def test_make_mic_respects_enabled_flag():
    assert make_mic({}, FakeAsr()) is None
    assert make_mic({"enabled": False}, FakeAsr()) is None
    assert make_mic({"enabled": True}, FakeAsr()) is not None


# ---------------------------------------------------------------- 配置退回
def test_asr_falls_back_to_text_when_model_missing():
    a = make_asr({"backend": "sherpa-onnx", "model_dir": os.path.join(ROOT, "models", "不存在")})
    assert a.name == "text"


def test_text_asr_push_and_poll():
    a = TextAsr()
    a.push("去找红色的瓶子")
    assert a.poll() == "去找红色的瓶子"
    assert a.poll() is None


def test_world_uses_speech_config_and_degrades():
    """配了 sherpa 但没模型 → 必须安静退回文字通道，而不是开不起来。"""
    w = _world(speech_cfg={"asr": {"backend": "sherpa-onnx", "model_dir": "nope"},
                           "mic": {"enabled": False}})
    assert w.asr.name == "text"
    assert w.mic is None
    w.apply({"voice": " 去找红色的瓶子 "})
    assert w.asr.poll() == "去找红色的瓶子"


def test_world_telemetry_has_speech_block():
    w = _world(speech_cfg={"mic": {"enabled": False}})
    tel = w.state()
    assert tel["speech"]["asr"] == "text"
    assert tel["speech"]["mic"] is None


def test_world_mic_enabled_reports_stats():
    w = _world(speech_cfg={"mic": {"enabled": True, "command": ["绝对不存在的程序-xyz"]}})
    assert w.mic is not None
    assert w.mic.start() is False           # 本机没有 arecord
    tel = w.state()
    assert tel["speech"]["mic"]["running"] is False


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
