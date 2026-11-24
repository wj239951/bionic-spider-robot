# -*- coding: utf-8 -*-
"""麦克风采集环：USB 麦 → 16 kHz 单声道 PCM → ASR.feed()。

为什么单独有这个模块：`asr.py` 早就留了 `feed(pcm)` 接口，但**没有任何代码往里送数据**
（交接文档第一条待办"没有麦克风采集环"就是这件事）。这里补上，且不引新依赖：
树莓派上用 `arecord`（alsa-utils 自带）读裸流；开发机上没有 arecord 就自动禁用，
不会把主程序拖崩。

数据流：
    arecord ──100 ms 块──> EnergyVad ──有语音时──> AsrBackend.feed()
                              │
                              └─ 静音时只留 preroll（预卷），避免吃掉第一个字

设计取舍：
· VAD 用能量门限而不是神经网络——为了零依赖、在 Pi 上不吃 CPU。噪声环境下可以把
  `vad_threshold` 调高，或直接关掉 VAD（`vad: false`）让 ASR 自己断句。
· 只在"有语音 + 拖尾"时喂数据：sherpa 的 endpointer 需要尾部静音才能断句，
  所以拖尾 500 ms 必须喂进去，否则一句话切不出来。
"""
from __future__ import annotations

import shutil
import subprocess
import threading
from collections import deque
from typing import Dict, Iterable, List, Optional

from ..log import get_logger

_log = get_logger("mic")

DEFAULT_RATE = 16000
DEFAULT_CHUNK_MS = 100


def pcm_rms(pcm: bytes) -> float:
    """一块 int16 PCM 的 RMS（0..1）。numpy 不可用时退回纯 Python。"""
    if not pcm:
        return 0.0
    try:
        import numpy as np  # type: ignore

        a = np.frombuffer(pcm, dtype="<i2").astype("float32") / 32768.0
        return float((a * a).mean() ** 0.5) if a.size else 0.0
    except Exception:
        n = len(pcm) // 2
        if not n:
            return 0.0
        s = 0
        for i in range(0, n * 2, 2):
            v = int.from_bytes(pcm[i:i + 2], "little", signed=True) / 32768.0
            s += v * v
        return (s / n) ** 0.5


class EnergyVad:
    """按块判语音：门限 + 预卷(preroll) + 拖尾(hangover)。

    `process(chunk)` 返回本次**应该喂给 ASR** 的字节（可能是预卷 + 当前块），
    不需要喂时返回 `b""`。
    """

    def __init__(self, threshold: float = 0.012, preroll_ms: int = 300,
                 hangover_ms: int = 500, chunk_ms: int = DEFAULT_CHUNK_MS):
        self.threshold = float(threshold)
        self.chunk_ms = max(1, int(chunk_ms))
        self.hangover_ms = max(0, int(hangover_ms))
        self._pre_max = max(0, int(preroll_ms) // self.chunk_ms)
        self._pre: deque = deque(maxlen=self._pre_max)
        self._speaking = False
        self._silence_ms = 0
        self.level = 0.0
        self.speech_chunks = 0
        self.utterances = 0

    @property
    def speaking(self) -> bool:
        return self._speaking

    def process(self, chunk: bytes, level: Optional[float] = None) -> bytes:
        lv = pcm_rms(chunk) if level is None else float(level)
        self.level = lv
        loud = lv >= self.threshold

        if loud:
            self._silence_ms = 0
            if not self._speaking:
                self._speaking = True
                self.utterances += 1
                pre = b"".join(self._pre)
                self._pre.clear()
                self.speech_chunks += 1
                return pre + chunk
            self.speech_chunks += 1
            return chunk

        if self._speaking:
            # 拖尾：继续喂，让 ASR 的 endpointer 能断句
            self._silence_ms += self.chunk_ms
            if self._silence_ms >= self.hangover_ms:
                self._speaking = False
                self._silence_ms = 0
            return chunk

        self._pre.append(chunk)
        return b""


class MicCapture:
    """从 arecord 读裸 PCM，经 VAD 送进 ASR。线程安全，可 stop() 干净退出。"""

    name = "mic"

    def __init__(self, asr, cfg: Optional[Dict] = None, chunks: Optional[Iterable[bytes]] = None):
        cfg = cfg or {}
        self.asr = asr
        self.rate = int(cfg.get("sample_rate", DEFAULT_RATE))
        self.chunk_ms = int(cfg.get("chunk_ms", DEFAULT_CHUNK_MS))
        self.device = str(cfg.get("device", "default"))
        self.command: List[str] = list(cfg.get("command") or self._default_cmd())
        self.use_vad = bool(cfg.get("vad", True))
        self.vad = EnergyVad(
            threshold=float(cfg.get("vad_threshold", 0.012)),
            preroll_ms=int(cfg.get("preroll_ms", 300)),
            hangover_ms=int(cfg.get("hangover_ms", 500)),
            chunk_ms=self.chunk_ms,
        )
        self._chunks = chunks            # 测试用：直接喂 PCM 块，不碰声卡
        self._buf = bytearray()          # 分帧缓冲：保证每块正好 chunk_ms
        self._proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._running = False
        # vad: false 时没有拖尾结束信号，靠固定窗口切句（否则整句上传型 ASR 永不发请求）
        self.end_window_ms = max(500, int(cfg.get("end_window_ms", 3000)))
        self._no_vad_ms = 0
        self.error = ""
        self.fed_chunks = 0
        self.fed_bytes = 0
        self.utterances = 0

    # ---------------------------------------------------------------- 配置
    def _default_cmd(self) -> List[str]:
        return ["arecord", "-q", "-t", "raw", "-f", "S16_LE",
                "-r", str(self.rate), "-c", "1", "-D", self.device]

    def chunk_bytes(self) -> int:
        return int(self.rate * 2 * self.chunk_ms / 1000)

    def available(self) -> bool:
        if self._chunks is not None:
            return True
        return bool(shutil.which(self.command[0]))

    # ---------------------------------------------------------------- 生命周期
    def start(self) -> bool:
        if self._running:
            return True
        if not self.available():
            self.error = "找不到 %s（没装 alsa-utils？）" % self.command[0]
            return False
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="mic", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._running = False
        proc = self._proc
        self._proc = None
        if proc is not None:
            # terminate 之外还要 wait/close stdout：否则 read() 阻塞在管道上，
            # systemd 重启时 arecord 会残留并占着声卡。
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception as exc:
                _log.warning("arecord terminate 失败（%s），改 kill", exc)
                try:
                    proc.kill()
                    proc.wait(timeout=0.5)
                except Exception as exc2:
                    # 杀不掉意味着声卡可能仍被占用，必须留痕
                    _log.warning("arecord kill 失败：%s", exc2)
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except Exception as exc:
                _log.warning("arecord stdout 关闭失败：%s", exc)
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None

    # ---------------------------------------------------------------- 主循环
    def _loop(self) -> None:
        try:
            if self._chunks is not None:
                for ch in self._chunks:
                    if not self._running:
                        break
                    self._handle(ch)
                return
            self._proc = subprocess.Popen(
                self.command, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, bufsize=0)
            proc = self._proc
            n = self.chunk_bytes()
            while self._running and self._proc is proc:
                buf = proc.stdout.read(n)   # type: ignore[union-attr]
                if not buf:
                    break
                self._handle(buf)
        except Exception as exc:                  # 声卡被占用等
            if self._running:                     # stop() 主动终止进程不算错误
                self.error = "采集线程异常：%s" % exc
        finally:
            self._running = False

    def _handle(self, data: bytes) -> None:
        """按 chunk_ms 重新分帧后再进 VAD —— arecord 的 read() 不保证整块，
        测试里也可能一次给一整段音频。分帧后 VAD 的时间常数才有意义。"""
        if not data:
            return
        self._buf += data
        n = self.chunk_bytes()
        while len(self._buf) >= n:
            chunk = bytes(self._buf[:n])
            del self._buf[:n]
            self._process_chunk(chunk)

    def _process_chunk(self, chunk: bytes) -> None:
        if not chunk:
            return
        was_speaking = self.vad.speaking
        if self.use_vad:
            payload = self.vad.process(chunk)
        else:
            payload = chunk
        if not payload:
            return
        try:
            self.asr.feed(payload)
            # 一句话结束：整句上传型 ASR（HttpAsr）在这一刻才真正发请求
            ended = was_speaking and not self.vad.speaking
            if not self.use_vad:
                # 没有 VAD 就没有“拖尾结束”信号：按固定窗口切句
                self._no_vad_ms += self.chunk_ms
                if self._no_vad_ms >= self.end_window_ms:
                    self._no_vad_ms = 0
                    ended = True
            if ended:
                end = getattr(self.asr, "end_utterance", None)
                if end is not None:
                    end()
                self.utterances += 1
        except Exception as exc:
            self.error = "ASR 喂数据失败：%s" % exc
            return
        self.fed_chunks += 1
        self.fed_bytes += len(payload)

    # ---------------------------------------------------------------- 遥测
    def stats(self) -> Dict:
        return {
            "name": self.name,
            "running": bool(self._running),
            "device": self.device,
            "rate": self.rate,
            "vad": bool(self.use_vad),
            "end_window_ms": int(self.end_window_ms),
            "level": round(float(self.vad.level), 4),
            "speaking": bool(self.vad.speaking),
            "utterances": int(self.utterances),
            "fed_chunks": int(self.fed_chunks),
            "fed_kb": round(self.fed_bytes / 1024.0, 1),
            "asr": getattr(self.asr, "name", "?"),
            "error": self.error,
        }


def make_mic(cfg: Optional[Dict], asr, chunks: Optional[Iterable[bytes]] = None) -> Optional[MicCapture]:
    """按配置造采集环；`enabled: false` 或缺省时返回 None（整机照常跑，只是没语音输入）。"""
    cfg = cfg or {}
    if not cfg.get("enabled", False):
        return None
    return MicCapture(asr, cfg, chunks=chunks)
