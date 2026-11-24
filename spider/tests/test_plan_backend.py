# -*- coding: utf-8 -*-
"""推理后端：请求体开关（前缀缓存/JSON 约束）与超时映射。

不装 llama-server、不联网：`urlopen` 用替身拦截，只看“实际发出去的请求”。
"""
from __future__ import annotations

import json
import os
import socket
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from srobot.plan import backend as backend_mod
from srobot.plan.backend import LlamaServerBackend


class _Resp:
    status = 200

    def __init__(self, payload):
        self._body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _make(**kw):
    return LlamaServerBackend("http://127.0.0.1:8080", "SYSTEM", **kw)


def _capture(monkeypatch, seen):
    def fake_urlopen(req, timeout=0):
        seen["body"] = json.loads(req.data.decode("utf-8"))
        seen["timeout"] = timeout
        return _Resp({"choices": [{"message": {"content": "{\"type\":\"plan\"}"}}]})

    monkeypatch.setattr(backend_mod.urllib.request, "urlopen", fake_urlopen)


def test_payload_has_cache_prompt_and_omits_json_mode_by_default(monkeypatch):
    seen = {}
    _capture(monkeypatch, seen)
    b = _make()
    b.health = True
    assert b.infer("前进", timeout=1.5) == '{"type":"plan"}'
    body = seen["body"]
    assert body["cache_prompt"] is True          # 默认开：复用固定 system prompt
    assert "response_format" not in body         # 默认关：仍由本地 schema 校验
    assert body["max_tokens"] == 192 and body["stream"] is False
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert seen["timeout"] == 1.5                # 真超时传给 urlopen


def test_json_mode_adds_response_format(monkeypatch):
    seen = {}
    _capture(monkeypatch, seen)
    b = _make(json_mode=True, cache_prompt=False)
    b.health = True
    b.infer("前进")
    assert seen["body"]["response_format"] == {"type": "json_object"}
    assert "cache_prompt" not in seen["body"]


def test_socket_timeout_maps_to_timeout_error(monkeypatch):
    def fake_urlopen(req, timeout=0):
        raise socket.timeout("timed out")

    monkeypatch.setattr(backend_mod.urllib.request, "urlopen", fake_urlopen)
    b = _make()
    b.health = True
    with pytest.raises(TimeoutError):
        b.infer("前进", timeout=0.01)
    assert "超时" in b.last_error


def test_http_error_is_runtime_error_not_timeout(monkeypatch):
    def fake_urlopen(req, timeout=0):
        raise OSError("connection refused")

    monkeypatch.setattr(backend_mod.urllib.request, "urlopen", fake_urlopen)
    b = _make()
    b.health = True
    with pytest.raises(RuntimeError):
        b.infer("前进")
    assert "推理失败" in b.last_error


def test_stats_expose_switches(monkeypatch):
    b = _make(cache_prompt=True, json_mode=True)
    st = b.stats()
    assert st["cache_prompt"] is True and st["json_mode"] is True
    assert st["warmup_ok"] is None and st["warmup_ms"] == 0.0
