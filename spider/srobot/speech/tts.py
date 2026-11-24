# -*- coding: utf-8 -*-
"""语音合成（让机器人开口）：本地神经 TTS 优先，云端次之，最后兜底。

三层设计：
1. **不阻塞**：`say()` 只入队立刻返回。步态是 50 Hz 的，TTS 合成一次要几百毫秒，
   绝不能塞在主循环里（否则腿会卡顿）。
2. **能降级**：piper（本地神经）→ edge-tts（云端，音质最好但要网）→ espeak-ng（机器人腔但永远能响）
   → null（只出字幕）。任何一层报错都自动落到下一层，不会因为没声音把整机拖垮。
3. **可测**：合成器和播放器都能注入，CI 里不需要声卡。

用法：
    tts = make_tts({"backend": "piper", "piper_model": "models/piper/zh_CN-huayan-medium.onnx"})
    tts.say("好的，去找红色的瓶子")     # 立刻返回
    tts.stop()
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
from collections import deque
from typing import Callable, Dict, List, Optional

DEFAULT_PLAY = ("aplay", "-q")          # 树莓派（alsa-utils）
ALT_PLAY = ("paplay",)                   # pulseaudio
ALT_PLAY2 = ("ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet")

# 首句优先的切点：只取第一个停顿，不递归切碎
_CLAUSE_CUT = re.compile(r"[，,；;。！？!?]")


# ---------------------------------------------------------------- 播放器
def find_player() -> Optional[List[str]]:
    for cmd in (DEFAULT_PLAY, ALT_PLAY, ALT_PLAY2):
        if shutil.which(cmd[0]):
            return list(cmd)
    return None


def default_speaker(cmd: Optional[List[str]] = None) -> Callable[[str], None]:
    """返回一个 play(path) 函数：按系统里有的播放器走；都没有就静默（只留字幕）。"""
    player = cmd or find_player()
    if player:
        def play(path: str) -> None:
            subprocess.run(player + [path], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=30, check=False)
        return play

    def play_none(path: str) -> None:      # Windows 开发机/无声卡环境
        try:
            import winsound  # type: ignore

            winsound.PlaySound(path, winsound.SND_FILENAME)  # 同步，交给工作线程
        except Exception:
            pass
    return play_none


# ---------------------------------------------------------------- 基类
class TtsBackend:
    name = "base"

    def __init__(self, cfg: Optional[Dict] = None, speaker: Optional[Callable] = None,
                 runner: Optional[Callable] = None):
        cfg = cfg or {}
        self.cfg = cfg
        self.speak = bool(cfg.get("speak", True))
        self.max_queue = max(1, int(cfg.get("max_queue", 2)))
        # 首句优先（默认关）：长句在第一个逗号处切一刀，前半句先合成先播，
        # 缩短“说完到听到回应”的空档。关掉即回到整句合并。
        self.split_clauses = bool(cfg.get("split_clauses", False))
        try:
            self.split_min_chars = max(4, int(cfg.get("split_min_chars", 12)))
        except (TypeError, ValueError):
            self.split_min_chars = 12
        self.speaker = speaker or default_speaker(cfg.get("play_cmd"))
        self.runner = runner
        self.history: List[str] = []
        self.dropped = 0
        self.played = 0
        self.error = ""
        self.fallbacks: List["TtsBackend"] = []   # auto 模式下备选后端（运行期降级用）
        self._q: deque = deque(maxlen=self.max_queue)
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._thread: Optional[threading.Thread] = None
        self._running = False

    # ---------------------------------------------------------------- 对外
    def say(self, text: str) -> None:
        """入队即返回（非阻塞）。队列满时丢最旧的一句 —— 机器人宁可少说，不能卡步态。"""
        text = (text or "").strip()
        if not text:
            return
        for part in self._clauses(text):
            self._enqueue(part)

    def _clauses(self, text: str) -> List[str]:
        """把长句切成“首句 + 后续”（只切一刀）；关闭时原样返回。"""
        if not self.split_clauses or len(text) < self.split_min_chars:
            return [text]
        m = _CLAUSE_CUT.search(text)
        if not m:
            return [text]
        head = text[:m.end()].strip()
        tail = text[m.end():].strip()
        if len(head) < 4 or len(tail) < 2:
            return [text]
        return [head, tail]

    def _enqueue(self, text: str) -> None:
        with self._lock:
            if len(self._q) == self.max_queue:
                self.dropped += 1
            self._q.append(text)
            self.history.append(text)
            if len(self.history) > 30:
                del self.history[:-30]
            self._ensure_worker()
            self._wake.notify()

    def last(self) -> str:
        with self._lock:
            return self.history[-1] if self.history else ""

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._q.clear()
            self._wake.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def stats(self) -> Dict:
        with self._lock:
            return {"name": self.name, "speak": self.speak, "queued": len(self._q),
                    "played": self.played, "dropped": self.dropped, "error": self.error}

    # ---------------------------------------------------------------- 内部
    def _ensure_worker(self) -> None:      # 调用方持锁
        if self._thread is None and self.speak:
            self._running = True
            self._thread = threading.Thread(target=self._loop, name="tts", daemon=True)
            self._thread.start()

    def _loop(self) -> None:
        while True:
            with self._lock:
                while self._running and not self._q:
                    self._wake.wait(timeout=0.5)
                if not self._running:
                    return
                text = self._q.popleft()
            try:
                self._speak_one(text)
            except Exception as exc:                     # 任何异常都不许把线程带走
                self.error = "%s: %s" % (self.name, exc)

    def _speak_one(self, text: str) -> None:
        path = self._synth(text)
        if not path:
            if self._speak_via_fallback(text):
                return
            return
        try:
            self.speaker(path)
            self.played += 1
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    def _speak_via_fallback(self, text: str) -> bool:
        """运行期降级：首选后端合成失败时，依次尝试 auto 模式选出的备选后端。

        模块承诺「任何一层报错都自动落到下一层」，旧实现只在构造期挑一次，
        运行期（如 piper 缺模型、命令失败）会直接哑掉——这里补上真正的降级。
        """
        for fb in getattr(self, "fallbacks", []):
            if fb is self:
                continue
            try:
                path = fb._synth(text)
            except Exception:
                continue
            if not path:
                continue
            try:
                self.speaker(path)
                self.played += 1
                self.error = "降级到 %s" % fb.name
                return True
            finally:
                try:
                    os.remove(path)
                except OSError:
                    pass
        return False

    def _synth(self, text: str) -> Optional[str]:
        """子类实现：把文本合成为临时 wav，返回路径；失败返回 None。"""
        raise NotImplementedError

    def available(self) -> bool:
        return True

    # ---------------------------------------------------------------- 工具
    def _run(self, cmd: List[str], stdin_text: str = "") -> bool:
        if self.runner is not None:                      # 测试注入
            ok = bool(self.runner(cmd, stdin_text))
            if not ok:
                self.error = "命令失败 %s（注入的合成器返回 False）" % cmd[0]
            return ok
        try:
            p = subprocess.run(cmd, input=stdin_text.encode("utf-8"),
                               capture_output=True, timeout=20, check=False)
            if p.returncode != 0:
                self.error = "命令失败 %s: %s" % (cmd[0],
                                                 p.stderr.decode("utf-8", "ignore")[:120])
                return False
            return True
        except Exception as exc:
            self.error = "命令异常 %s: %s" % (cmd[0], exc)
            return False


# ---------------------------------------------------------------- 后端
class NullTts(TtsBackend):
    """不出声：只把要说的记下来（网页显示字幕）。无声卡/调试时用。"""

    name = "null"

    def __init__(self, cfg: Optional[Dict] = None, speaker: Optional[Callable] = None,
                 runner: Optional[Callable] = None):
        super().__init__(cfg, speaker, runner)
        self.speak = False

    def _synth(self, text: str) -> Optional[str]:
        return None


class CommandTts(TtsBackend):
    """通用"命令行合成器"后端：合成命令和输出文件可配，piper/espeak 都是它的特例。"""

    name = "command"

    def __init__(self, cfg=None, speaker=None, runner=None,
                 exe: str = "", template: Optional[List[str]] = None, name: Optional[str] = None):
        super().__init__(cfg, speaker, runner)
        self.exe = exe or str(self.cfg.get("exe", "")) or ""
        self.template = list(template or self.cfg.get("command") or [])
        if name:
            self.name = name

    def available(self) -> bool:
        return bool(self.exe and shutil.which(self.exe))

    def _synth(self, text: str) -> Optional[str]:
        if not self.exe:
            self.error = "%s: 没配 exe" % self.name
            return None
        fd, out = tempfile.mkstemp(suffix=".wav", prefix="tts-")
        os.close(fd)
        cmd = [self.exe] + [a.replace("{out}", out).replace("{text}", text)
                            for a in self.template]
        ok = self._run(cmd, stdin_text=text)
        if not ok or not os.path.exists(out) or os.path.getsize(out) < 128:
            try:
                os.remove(out)
            except OSError:
                pass
            return None
        return out


class PiperTts(CommandTts):
    """piper：本地神经 TTS，树莓派 5 上中文一句话约 0.2–0.5 s。离线可用。"""

    name = "piper"

    def __init__(self, cfg=None, speaker=None, runner=None):
        cfg = cfg or {}
        model = str(cfg.get("piper_model", "models/piper/zh_CN-huayan-medium.onnx"))
        exe = str(cfg.get("piper_exe", "piper"))
        self._model = model
        # piper 从 stdin 读文本：piper --model X --output_file Y
        super().__init__(cfg, speaker, runner, exe=exe,
                         template=["--model", model, "--output_file", "{out}"], name="piper")

    def available(self) -> bool:
        """可用 = exe 在 + 模型文件在；只查 exe 会让“装了 piper 没下模型”被误判为可用。"""
        return bool(self.exe and shutil.which(self.exe) and os.path.exists(self._model))


class EspeakTts(CommandTts):
    """espeak-ng：音质像机器人，但几 MB、永远能响，做兜底。"""

    name = "espeak"

    def __init__(self, cfg=None, speaker=None, runner=None):
        cfg = cfg or {}
        exe = str(cfg.get("espeak_exe", "espeak-ng"))
        rate = str(cfg.get("rate", 150))
        voice = str(cfg.get("espeak_voice", "zh"))
        super().__init__(cfg, speaker, runner, exe=exe,
                         template=["-v", voice, "-s", rate, "-w", "{out}", "{text}"],
                         name="espeak")


class EdgeTts(CommandTts):
    """edge-tts：微软 Edge 的在线合成，中文音色自然、免 key；断网就失效（会自动往下退）。"""

    name = "edge"

    def __init__(self, cfg=None, speaker=None, runner=None):
        cfg = cfg or {}
        exe = str(cfg.get("edge_exe", "edge-tts"))
        voice = str(cfg.get("voice", "zh-CN-XiaoxiaoNeural"))
        rate = str(cfg.get("edge_rate", "+0%"))
        # edge-tts 只出 mp3；播放器得能吃 mp3（mpg123/ffplay），play_cmd 里配
        super().__init__(cfg, speaker, runner, exe=exe,
                         template=["--voice", voice, "--rate", rate,
                                   "--text", "{text}", "--write-media", "{out}"], name="edge")


class SherpaTts(TtsBackend):
    """sherpa-onnx 自带 TTS（vits 中文模型）：和识别共用同一个 pip 包，全离线。"""

    name = "sherpa"

    def __init__(self, cfg=None, speaker=None, runner=None):
        super().__init__(cfg, speaker, runner)
        self._tts = None

    def available(self) -> bool:
        try:
            import sherpa_onnx  # type: ignore  # noqa: F401

            return True
        except Exception:
            return False

    def _synth(self, text: str) -> Optional[str]:
        try:
            import sherpa_onnx  # type: ignore
            import numpy as np  # type: ignore
        except Exception as exc:
            self.error = "sherpa 不可用: %s" % exc
            return None
        try:
            if self._tts is None:
                cfg = self.cfg
                self._tts = sherpa_onnx.OfflineTts(
                    sherpa_onnx.OfflineTtsConfig(
                        model=sherpa_onnx.OfflineTtsModelConfig(
                            vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                                model=str(cfg.get("sherpa_model", "")),
                                tokens=str(cfg.get("sherpa_tokens", "")),
                                lexicon=str(cfg.get("sherpa_lexicon", "")),
                            ),
                            num_threads=2,
                        ),
                        rule_fsts=str(cfg.get("sherpa_rule_fsts", "")),
                    ))
            audio = self._tts.generate(text, sid=int(self.cfg.get("speaker_id", 0)),
                                       speed=float(self.cfg.get("speed", 1.0)))
            pcm = (np.asarray(audio.samples) * 32767).astype("<i2").tobytes()
            from ..cloud.api import wav_bytes

            fd, out = tempfile.mkstemp(suffix=".wav", prefix="tts-")
            os.close(fd)
            with open(out, "wb") as f:
                f.write(wav_bytes(pcm, int(audio.sample_rate or 22050)))
            return out
        except Exception as exc:
            self.error = "sherpa 合成失败: %s" % exc
            return None


# ---------------------------------------------------------------- 工厂
ORDER = ("piper", "sherpa", "edge", "espeak")


def make_tts(cfg: Optional[Dict] = None, speaker: Optional[Callable] = None,
             runner: Optional[Callable] = None) -> TtsBackend:
    """按配置挑后端；`backend: auto` 按 piper→sherpa→edge→espeak 的顺序挑第一个能用的。

    任何一层都建不起来时返回 NullTts（只出字幕）—— 机器人的动作不受影响。
    """
    cfg = cfg or {}
    kind = str(cfg.get("backend", "null")).lower()
    makers = {"piper": PiperTts, "sherpa": SherpaTts, "edge": EdgeTts,
              "espeak": EspeakTts, "null": NullTts}
    if kind == "auto":
        made: List[TtsBackend] = []
        for name in ORDER:
            try:
                t = makers[name](cfg, speaker, runner)
                if getattr(t, "available", lambda: True)():
                    made.append(t)
            except Exception:
                continue
        if made:
            made[0].fallbacks = made[1:]     # 运行期失败时依次降级
            return made[0]
        return NullTts(cfg, speaker, runner)
    if kind in ("command", "cmd"):
        return CommandTts(cfg, speaker, runner)
    maker = makers.get(kind)
    if maker is None:
        return NullTts(cfg, speaker, runner)
    try:
        return maker(cfg, speaker, runner)
    except Exception:
        return NullTts(cfg, speaker, runner)
