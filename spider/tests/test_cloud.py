# -*- coding: utf-8 -*-
"""云 API 层测试：WAV 封装、multipart、整句识别、LLM 意图、失败退回。

全部用注入的假 poster，不联网 —— 所以能在没有 key、没有网络的机器上跑。
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from srobot.cloud.api import CloudApi, make_cloud, wav_bytes        # noqa: E402
from srobot.speech.asr import HttpAsr, make_asr                     # noqa: E402
from srobot.speech.intent import from_cloud                         # noqa: E402


def pcm(ms=1000, rate=16000):
    import numpy as np
    n = int(rate * ms / 1000)
    t = np.arange(n) / float(rate)
    return (np.sin(2 * np.pi * 440 * t) * 0.3 * 32767).astype("<i2").tobytes()


def cloud_cfg(**kw):
    cfg = {"enabled": True, "api_key": "sk-test",
           "asr_url": "https://example.invalid/v1/audio/transcriptions",
           "llm_url": "https://example.invalid/v1/chat/completions"}
    cfg.update(kw)
    return cfg


class Poster:
    """假的 HTTP poster：记录请求，按 kind 返回预设响应。"""

    def __init__(self, asr_text="去找红色的瓶子", llm_obj=None, boom=None):
        self.calls = []
        self.asr_text = asr_text
        self.llm_obj = llm_obj if llm_obj is not None else {
            "action": "seek", "target": "bottle", "color": "red"}
        self.boom = boom

    def __call__(self, kind, url, body, ctype, key, timeout):
        self.calls.append((kind, url, len(body), ctype))
        if self.boom:
            raise RuntimeError(self.boom)
        if kind == "asr":
            return {"text": self.asr_text}
        return {"choices": [{"message": {"content": json.dumps(self.llm_obj)}}]}


# ---------------------------------------------------------------- WAV / 封装
def test_wav_header_is_valid():
    data = pcm(200)
    w = wav_bytes(data)
    assert w[:4] == b"RIFF" and w[8:12] == b"WAVE" and w[12:16] == b"fmt "
    assert w[36:40] == b"data"
    assert len(w) == 44 + len(data)


def test_multipart_contains_fields_and_file():
    p = Poster()
    api = CloudApi(cloud_cfg(), poster=p)
    assert api.transcribe(pcm(500)) == "去找红色的瓶子"
    kind, url, size, ctype = p.calls[0]
    assert kind == "asr" and "multipart/form-data; boundary=" in ctype
    assert size > 1000


# ---------------------------------------------------------------- 可用性
def test_disabled_or_unconfigured_is_not_ready():
    assert make_cloud({}).asr_ready() is False
    assert make_cloud({"enabled": True}).asr_ready() is False
    assert make_cloud(cloud_cfg()).asr_ready() is True
    assert make_cloud(cloud_cfg(asr_url="")).asr_ready() is False


# ---------------------------------------------------------------- ASR
def test_transcribe_returns_text():
    api = CloudApi(cloud_cfg(), poster=Poster())
    assert api.transcribe(pcm(800)) == "去找红色的瓶子"
    assert api.stats()["calls"] == 1


def test_transcribe_failure_returns_none():
    api = CloudApi(cloud_cfg(), poster=Poster(boom="超时"))
    assert api.transcribe(pcm(800)) is None
    assert api.stats()["fails"] == 1
    assert "超时" in api.stats()["error"]


def test_transcribe_empty_text_is_none():
    api = CloudApi(cloud_cfg(), poster=Poster(asr_text="   "))
    assert api.transcribe(pcm(800)) is None


# ---------------------------------------------------------------- LLM 意图
def test_parse_intent_ok():
    api = CloudApi(cloud_cfg(), poster=Poster())
    obj = api.parse_intent("帮我把那个红瓶子找出来")
    assert obj["action"] == "seek" and obj["target"] == "bottle" and obj["color"] == "red"


def test_parse_intent_bad_json_returns_none():
    class BadPoster(Poster):
        def __call__(self, *a, **kw):
            return {"choices": [{"message": {"content": "不是 JSON"}}]}

    api = CloudApi(cloud_cfg(), poster=BadPoster())
    assert api.parse_intent("随便说点") is None


def test_parse_intent_without_config_returns_none():
    assert make_cloud({}).parse_intent("去找瓶子") is None


# ---------------------------------------------------------------- 整句 ASR 后端
def test_http_asr_buffers_until_utterance_ends():
    api = CloudApi(cloud_cfg(), poster=Poster())
    a = HttpAsr(api, 16000)
    a.feed(pcm(300))
    assert a.poll() is None            # 还没说完，不该发请求
    a.end_utterance()                  # 太短（<0.5 s）→ 也不发
    assert a.poll() is None
    a.feed(pcm(800))
    a.end_utterance()
    assert a.poll() == "去找红色的瓶子"


def test_http_asr_push_allows_typing_channel():
    a = HttpAsr(make_cloud(cloud_cfg(), poster=Poster()), 16000)
    a.push("停止")
    assert a.poll() == "停止"


def test_make_asr_uses_http_only_when_ready():
    api = CloudApi(cloud_cfg(), poster=Poster())
    assert make_asr({"backend": "http"}, api).name == "http-cloud"
    assert make_asr({"backend": "http"}, make_cloud({})).name == "text"


# ---------------------------------------------------------------- 意图映射
def test_from_cloud_maps_and_rejects_unknown_action():
    it = from_cloud("去找红瓶子", {"action": "Seek", "target": "bottle", "color": "red"})
    assert it.action == "seek" and it.target == "bottle"
    bad = from_cloud("瞎说", {"action": "explode"})
    assert bad.action == "unknown", "模型返回未知动作时必须拒掉，不能瞎动"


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
