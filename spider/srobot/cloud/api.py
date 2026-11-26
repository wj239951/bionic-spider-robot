# -*- coding: utf-8 -*-
"""云 API 客户端：整句语音识别 + 大模型意图解析。

设计原则（重要）：**云只是加速档，不是唯一档。**
任何一次调用失败/超时/没配 key，都立刻返回 None，上层自动退回本地链路
（本地 sherpa/文字通道 + 规则意图解析）。机器人不会因为断网变傻。

零依赖：只用标准库 urllib，方便在树莓派上装（不用 requests）。
接口按 OpenAI 兼容风格写，所以 DeepSeek / 通义 / 自建 faster-whisper 服务都能接：
    base_url: https://api.deepseek.com/v1        （LLM）
    base_url: https://api.openai.com/v1          （ASR，Whisper 类）
两者也可以各配一个 base_url（见 configs/speech.yaml 的 cloud 段）。
"""
from __future__ import annotations

import json
import os
import struct
import time
import urllib.error
import urllib.request
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

# 意图的固定字段（与 speech/intent.py 的 Intent 对齐），供大模型按 schema 输出
INTENT_FIELDS = ("action", "target", "color", "direction", "speed_scale")


def _https_or_local(url: str) -> str:
    """云端点只接受 HTTPS 或显式本地回环，拒绝 file:/http 外发。"""
    if not url:
        return ""
    p = urlparse(url)
    if p.scheme == "https":
        return url
    if p.scheme == "http" and p.hostname in ("127.0.0.1", "localhost", "::1"):
        return url
    return ""


def wav_bytes(pcm: bytes, rate: int = 16000, channels: int = 1, width: int = 2) -> bytes:
    """给裸 PCM 套一个 WAV 头（16 bit 小端单声道）。"""
    n = len(pcm)
    byte_rate = rate * channels * width
    block = channels * width
    return (b"RIFF" + struct.pack("<I", 36 + n) + b"WAVE"
            + b"fmt " + struct.pack("<IHHIIHH", 16, 1, channels, rate, byte_rate, block,
                                    width * 8)
            + b"data" + struct.pack("<I", n) + pcm)


def _multipart(fields: Dict[str, str], files: Dict[str, Tuple[str, bytes, str]]) -> Tuple[bytes, str]:
    """手搓 multipart/form-data（标准库没有现成的，也不想为它装 requests）。"""
    boundary = "----dsh%08x" % (int(time.time() * 1000) % 0xFFFFFFFF)
    out: List[bytes] = []
    for k, v in fields.items():
        out.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                    % (boundary, k, v)).encode("utf-8"))
    for k, (fn, data, ctype) in files.items():
        out.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\n"
                    "Content-Type: %s\r\n\r\n" % (boundary, k, fn, ctype)).encode("utf-8"))
        out.append(data)
        out.append(b"\r\n")
    out.append(("--%s--\r\n" % boundary).encode("utf-8"))
    return b"".join(out), "multipart/form-data; boundary=%s" % boundary


def _post_json(url: str, payload: dict, api_key: str, timeout: float) -> dict:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    if api_key:
        req.add_header("Authorization", "Bearer %s" % api_key)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _post_multipart(url: str, body: bytes, ctype: str, api_key: str, timeout: float) -> dict:
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", ctype)
    if api_key:
        req.add_header("Authorization", "Bearer %s" % api_key)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class CloudApi:
    """云能力封装。`poster` 可注入，单测里不用真的联网。"""

    def __init__(self, cfg: Optional[Dict] = None, poster: Optional[Callable] = None):
        cfg = cfg or {}
        self.enabled = bool(cfg.get("enabled", False))
        self.api_key = str(cfg.get("api_key", "") or ""
                           or os.environ.get("SROBOT_CLOUD_API_KEY", "")
                           or os.environ.get("OPENAI_API_KEY", ""))
        self.asr_url = _https_or_local(str(cfg.get("asr_url", "") or ""))
        self.llm_url = _https_or_local(str(cfg.get("llm_url", "") or ""))
        self.asr_model = str(cfg.get("asr_model", "whisper-1"))
        self.llm_model = str(cfg.get("llm_model", "deepseek-chat"))
        self.timeout = float(cfg.get("timeout", 8.0))
        self.language = str(cfg.get("language", "zh"))
        self._poster = poster
        self.calls = 0
        self.fails = 0
        self.last_error = ""

    # ---------------------------------------------------------------- 可用性
    def asr_ready(self) -> bool:
        return bool(self.enabled and self.asr_url and (self.api_key or self._poster))

    def llm_ready(self) -> bool:
        return bool(self.enabled and self.llm_url and (self.api_key or self._poster))

    # ---------------------------------------------------------------- ASR
    def transcribe(self, pcm: bytes, rate: int = 16000) -> Optional[str]:
        """整句 PCM → 文本。失败返回 None（调用方退回本地）。"""
        if not self.asr_ready():
            return None
        body, ctype = _multipart(
            {"model": self.asr_model, "language": self.language,
             "response_format": "json"},
            {"file": ("utt.wav", wav_bytes(pcm, rate), "audio/wav")})
        self.calls += 1
        try:
            if self._poster is not None:
                data = self._poster("asr", self.asr_url, body, ctype,
                                    self.api_key, self.timeout)
            else:
                data = _post_multipart(self.asr_url, body, ctype, self.api_key, self.timeout)
            text = str((data or {}).get("text", "")).strip()
            return text or None
        except Exception as exc:
            self.fails += 1
            self.last_error = "ASR: %s" % exc
            return None

    # ---------------------------------------------------------------- LLM 意图
    def parse_intent(self, text: str, vocab: Optional[Dict[str, List[str]]] = None) -> Optional[Dict]:
        """把一句自然语言解析成 {action,target,color}。失败返回 None（退回规则解析）。"""
        if not self.llm_ready() or not text:
            return None
        vocab = vocab or {}
        # 统一 schema 真源：动作/方向词表都来自 speech/intent.py，避免提示词与校验表两张皮
        from ..speech.intent import CLOUD_ACTIONS, DIRECTIONS

        dirs = [d for d, _ in DIRECTIONS]
        sys_prompt = (
            "你是机器人指令解析器。只输出 JSON，不要解释。"
            "字段：action（%s 之一）、direction（%s 之一，或空串）、"
            "target（目标物名，如 bottle/box/cup，没有就空串）、"
            "color（red/blue/yellow/green/空串）、speed_scale（0.5~1.5，默认 1）。"
            "可用词表：%s"
            % ("/".join(CLOUD_ACTIONS), "/".join(dirs), json.dumps(vocab, ensure_ascii=False))
        )
        payload = {
            "model": self.llm_model,
            "messages": [{"role": "system", "content": sys_prompt},
                         {"role": "user", "content": text}],
            "temperature": 0.0,
            "max_tokens": 80,
            "response_format": {"type": "json_object"},
        }
        self.calls += 1
        try:
            if self._poster is not None:
                data = self._poster("llm", self.llm_url, json.dumps(payload).encode("utf-8"),
                                    "application/json", self.api_key, self.timeout)
            else:
                data = _post_json(self.llm_url, payload, self.api_key, self.timeout)
            content = (data or {}).get("choices", [{}])[0].get("message", {}).get("content", "")
            obj = json.loads(content) if content else {}
            if not isinstance(obj, dict) or "action" not in obj:
                raise ValueError("返回结构不对：%r" % (content[:80],))
            out = {k: str(obj.get(k, "") or "") for k in INTENT_FIELDS
                   if k != "speed_scale"}
            try:
                out["speed_scale"] = float(obj.get("speed_scale", 1.0) or 1.0)
            except (TypeError, ValueError):
                out["speed_scale"] = 1.0
            return out
        except Exception as exc:
            self.fails += 1
            self.last_error = "LLM: %s" % exc
            return None

    # ---------------------------------------------------------------- 遥测
    def stats(self) -> Dict:
        return {"enabled": self.enabled, "calls": self.calls, "fails": self.fails,
                "asr": self.asr_ready(), "llm": self.llm_ready(),
                "error": self.last_error}


def make_cloud(cfg: Optional[Dict] = None, poster: Optional[Callable] = None) -> CloudApi:
    return CloudApi(cfg, poster=poster)
