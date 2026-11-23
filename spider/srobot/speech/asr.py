# -*- coding: utf-8 -*-
"""语音识别与合成：有依赖就用真模型，没有就降级为文字输入 / 静音。

接口固定为 start()/feed()/text()/stop()，真机与仿真共用同一套上层逻辑。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, List, Optional

from ..log import get_logger

_log = get_logger("asr")


# ---------------------------------------------------------------- ASR
class AsrBackend:
    name = "base"

    def start(self) -> None:
        raise NotImplementedError

    def feed(self, pcm: bytes) -> None:
        raise NotImplementedError

    def poll(self) -> Optional[str]:
        """返回一条已完成的识别结果，没有则 None。"""
        raise NotImplementedError

    def end_utterance(self) -> None:
        """VAD 判定"这句话说完了"。流式后端不用管，整句上传的后端在这里发请求。"""
        pass

    def push(self, text: str) -> None:
        """外部注入一条文字（网页/命令行/测试通道）。所有后端都要支持，
        这样"麦克风"和"打字"两条路可以并存，谁先到用谁。"""
        raise NotImplementedError

    def stop(self) -> None:
        pass


class TextAsr(AsrBackend):
    """无模型时的降级通道：网页/命令行输入的文字直接当成识别结果。"""

    name = "text"

    def __init__(self):
        self._q: List[str] = []
        self._lock = threading.Lock()

    def start(self) -> None:
        pass

    def feed(self, pcm: bytes) -> None:
        pass

    def push(self, text: str) -> None:
        with self._lock:
            self._q.append(text)

    def poll(self) -> Optional[str]:
        with self._lock:
            return self._q.pop(0) if self._q else None

    def stop(self) -> None:
        pass


class SherpaAsr(AsrBackend):
    """sherpa-onnx 流式中文识别（可选依赖）。"""

    name = "sherpa-onnx"

    def __init__(self, model_dir: str, sample_rate: int = 16000):
        import os

        need = ["tokens.txt", "encoder-epoch-99-avg-1.onnx",
                "decoder-epoch-99-avg-1.onnx", "joiner-epoch-99-avg-1.onnx"]
        missing = [n for n in need if not os.path.exists(os.path.join(model_dir, n))]
        if missing:
            # 构造期就报错，让 make_asr 能干净地退回文字输入，而不是等到 start() 才炸
            raise FileNotFoundError("语音模型缺失：%s" % ", ".join(missing))
        self.model_dir = model_dir
        self.sample_rate = sample_rate
        self._rec = None
        self._stream = None
        self._done: List[str] = []
        self._lock = threading.Lock()

    def start(self) -> None:
        if self._rec is not None:
            return                      # 幂等：重复调用不重建识别器
        import sherpa_onnx  # type: ignore

        self._sherpa = sherpa_onnx
        self._rec = sherpa_onnx.OnlineRecognizer.from_transducer(
            tokens=f"{self.model_dir}/tokens.txt",
            encoder=f"{self.model_dir}/encoder-epoch-99-avg-1.onnx",
            decoder=f"{self.model_dir}/decoder-epoch-99-avg-1.onnx",
            joiner=f"{self.model_dir}/joiner-epoch-99-avg-1.onnx",
            num_threads=2,
            sample_rate=self.sample_rate,
            feature_dim=80,
            decoding_method="greedy_search",
        )
        self._stream = self._rec.create_stream()

    def feed(self, pcm: bytes) -> None:
        import numpy as np  # type: ignore

        if self._rec is None or self._stream is None:
            return
        samples = np.frombuffer(pcm, dtype=np.int16).astype("float32") / 32768.0
        self._stream.accept_waveform(self.sample_rate, samples)
        while self._rec.is_ready(self._stream):
            self._rec.decode_stream(self._stream)
        if self._rec.is_endpoint(self._stream):
            txt = self._rec.get_result(self._stream).strip()
            if txt:
                with self._lock:
                    self._done.append(txt)
            self._rec.reset(self._stream)

    def push(self, text: str) -> None:
        """打字通道：绕过识别，直接当一条识别结果（麦克风没插也能演示）。"""
        if text:
            with self._lock:
                self._done.append(text)

    def poll(self) -> Optional[str]:
        with self._lock:
            return self._done.pop(0) if self._done else None

    def stop(self) -> None:
        self._rec = None
        self._stream = None


class HttpAsr(AsrBackend):
    """整句上传的云端识别（Whisper 类 OpenAI 兼容接口）。

    和流式后端的区别：它等 VAD 说完一整句才发一次 POST。好处是零本地算力、
    模型随便换；代价是一次往返延迟（实测目标 0.6–1.2 s）。失败就返回空，
    上层自动退回本地/文字通道。
    """

    name = "http-cloud"

    def __init__(self, cloud, sample_rate: int = 16000, max_seconds: float = 8.0):
        self.cloud = cloud
        self.sample_rate = sample_rate
        self.max_bytes = int(sample_rate * 2 * max_seconds)
        self._buf = bytearray()
        self._done: List[str] = []
        self._lock = threading.Lock()
        self.dropped = 0

    def start(self) -> None:
        pass

    def feed(self, pcm: bytes) -> None:
        with self._lock:
            self._buf += pcm
            # 说太久（VAD 没断开）就只保留最后一段，别无限涨内存
            if len(self._buf) > self.max_bytes:
                self._buf = self._buf[-self.max_bytes:]
                self.dropped += 1

    def end_utterance(self) -> None:
        with self._lock:
            pcm = bytes(self._buf)
            self._buf = bytearray()
        if len(pcm) < self.sample_rate:      # <0.5 s 的碎片不发请求
            return
        text = self.cloud.transcribe(pcm, self.sample_rate)
        if text:
            with self._lock:
                self._done.append(text)

    def push(self, text: str) -> None:
        if text:
            with self._lock:
                self._done.append(text)

    def poll(self) -> Optional[str]:
        with self._lock:
            return self._done.pop(0) if self._done else None

    def stop(self) -> None:
        self._buf = bytearray()


def make_asr(cfg: dict, cloud=None) -> AsrBackend:
    """按配置挑后端；模型缺失/云端没配好时安静地退回文字输入。"""
    cfg = cfg or {}
    kind = cfg.get("backend", "text")
    if kind == "http" and cloud is not None and getattr(cloud, "asr_ready", lambda: False)():
        return HttpAsr(cloud, int(cfg.get("sample_rate", 16000)))
    if kind == "sherpa-onnx":
        try:
            return SherpaAsr(cfg["model_dir"], cfg.get("sample_rate", 16000))
        except Exception as exc:
            # 降级本身没问题，但要能看出为什么没走真模型
            _log.warning("sherpa-onnx 不可用：%s，已退回文字通道", exc)
    return TextAsr()


# ---------------------------------------------------------------- TTS
# 实现已移到 srobot/speech/tts.py：piper / sherpa / edge / espeak，带降级与
# 非阻塞队列。这里只做转发，保证 `from .asr import make_tts` 仍然可用。
from .tts import NullTts, PiperTts, TtsBackend, make_tts  # noqa: E402,F401
