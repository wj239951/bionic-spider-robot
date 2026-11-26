# -*- coding: utf-8 -*-
"""感知降级：远程 YOLO → 本地 YOLO → 本地颜色 → 停车。

比赛现场最怕的是“某个环节挂了整机不动”。这里的做法是把每一路感知都当成
可失效的插件，路由器按优先级取第一个“还活着”的；谁挂了自动滑到下一档，
并把当前档位写进遥测，评委随时能看到系统现在靠什么在跑。

降级链（视觉）：
    1. 远程（笔记本跑 YOLOv8n，UDP 回传目标列表）
    2. 本地（树莓派跑 ONNX，模型在才启用）
    3. 本地颜色检测（永远可用，零依赖）
    4. 全挂 → 目标列表为空，任务状态机自动转搜索/停车
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import math
import socket
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from . import Target
from ..log import get_logger

LEVELS = {1: "远程模型", 2: "本地模型", 3: "本地颜色", 0: "无视觉"}


def _is_loopback(host: str) -> bool:
    host = str(host or "").strip().strip("[]")
    if host in ("localhost", "::1"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _sign_payload(msg: Dict, secret: str) -> str:
    """对除 sig 外的字段做规范化 HMAC-SHA256。"""
    body = {k: v for k, v in msg.items() if k != "sig"}
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    return hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()



# ---------------------------------------------------------------- 远程目标源
class RemoteTargetSource:
    """监听 UDP 端口，接收笔记本算完的目标列表。"""

    def __init__(self, port: int = 9101, timeout: float = 1.2,
                 host: str = "127.0.0.1", secret: str = ""):
        if not _is_loopback(host) and not secret:
            raise ValueError("远程 UDP 非回环监听必须配置 HMAC secret")
        self.port = port
        self.timeout = timeout
        self.secret = str(secret or "")
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, port))
        self.sock.setblocking(False)
        self._targets: List[Target] = []
        self._last = 0.0
        self._recv_count = 0
        self._bad = 0

    def poll(self, max_packets: int = 64) -> Optional[List[Target]]:
        """有新数据就返回目标列表；超过 timeout 没收到返回 None（上级降级）。

        `max_packets` 限制单次排空上限：对端 flooding 时主循环不会被 UDP 拖死。
        """
        got = False
        n = 0
        while n < max_packets:
            n += 1
            try:
                data, _addr = self.sock.recvfrom(65535)
            except (BlockingIOError, OSError):
                break
            try:
                msg = json.loads(data.decode("utf-8"))
                if not isinstance(msg, dict):
                    raise ValueError("message must be object")
                if self.secret:
                    sig = msg.get("sig")
                    if not isinstance(sig, str) or not hmac.compare_digest(
                            sig, _sign_payload(msg, self.secret)):
                        raise ValueError("bad HMAC")
                self._targets = [_to_target(t) for t in msg.get("targets", [])]
                self._last = time.time()
                self._recv_count += 1
                got = True
            except Exception:
                self._bad += 1
        if not got and time.time() - self._last > self.timeout:
            return None
        if self._last == 0.0:
            return None
        return list(self._targets)

    def close(self) -> None:
        try:
            self.sock.close()
        except Exception:
            pass

    @property
    def stats(self) -> Dict:
        return {"recv": self._recv_count, "bad": self._bad,
                "age": round(time.time() - self._last, 2) if self._last else None}


def _to_target(d: Dict) -> Target:
    """把 UDP JSON 转成 Target；字段缺失/类型错误/非有限值一律抛 ValueError，
    由 poll() 计入 bad，绝不让畸形数据进入主循环。"""
    def _num(v, name: str) -> float:
        x = float(v)
        if not math.isfinite(x):
            raise ValueError("%s 非有限值: %r" % (name, v))
        return x

    if not isinstance(d, dict):
        raise ValueError("目标不是对象: %r" % (d,))
    box_raw = d.get("box", (0, 0, 0, 0))
    if not isinstance(box_raw, (list, tuple)) or len(box_raw) != 4:
        raise ValueError("box 必须是 4 元组: %r" % (box_raw,))
    box = tuple(int(_num(v, "box")) for v in box_raw)
    dist = d.get("dist")
    if dist is not None:
        dist = _num(dist, "dist")
    return Target(tid=int(d.get("id", 0)), cls_name=str(d.get("cls", "")),
                  color=str(d.get("color", "")), conf=_num(d.get("conf", 0.0), "conf"),
                  box=box, distance=dist,
                  bearing=math.radians(_num(d.get("bearing_deg", 0.0), "bearing_deg")))


def pack_targets(targets: List[Target], extra: Optional[Dict] = None,
                 secret: str = "") -> bytes:
    msg = {"ts": time.time(), "targets": [
        {"id": t.tid, "cls": t.cls_name, "color": t.color, "conf": t.conf,
         "box": list(t.box),
         "dist": None if t.distance is None else round(t.distance, 3),
         "bearing_deg": round(math.degrees(t.bearing), 2)} for t in targets]}
    if extra:
        msg.update(extra)
    if secret:
        msg["sig"] = _sign_payload(msg, secret)
    return json.dumps(msg, ensure_ascii=False).encode("utf-8")


# ---------------------------------------------------------------- 路由器
class TargetRouter:
    """按优先级选一路感知；谁挂了自动降级。"""

    def __init__(self, local_fn: Callable[[object], List[Target]],
                 remote: Optional[RemoteTargetSource] = None,
                 onnx_fn: Optional[Callable[[object], List[Target]]] = None):
        self.local_fn = local_fn
        self.onnx_fn = onnx_fn
        self.remote = remote
        self.level = 3
        self.backend = LEVELS[3]
        self.last_error = ""
        self._log = get_logger("router")
        self.changes: List[Dict] = []
        self._last_level = 3

    def _set(self, level: int) -> None:
        if level != self._last_level:
            self.changes.append({"t": round(time.time(), 2), "from": self._last_level, "to": level})
            if len(self.changes) > 20:
                del self.changes[:-20]
            self._last_level = level

    def get(self, frame) -> List[Target]:
        # 1) 远程
        if self.remote is not None:
            t = self.remote.poll()
            if t is not None:
                self.level, self.backend = 1, LEVELS[1]
                self._set(1)
                return t
        # 2) 本地模型
        if self.onnx_fn is not None:
            try:
                self.level, self.backend = 2, LEVELS[2]
                self._set(2)
                return self.onnx_fn(frame)
            except Exception:
                self.onnx_fn = None      # 一次失败就永久降级，避免每帧抛异常
        # 3) 本地颜色/检测
        self.level, self.backend = 3, LEVELS[3]
        self._set(3)
        try:
            return self.local_fn(frame)
        except Exception as exc:
            # 本地感知也挂了：降到第 4 档（无视觉），任务状态机会转搜索/停车
            self.last_error = "local_fn: %s" % exc
            self.level, self.backend = 0, LEVELS[0]
            self._set(0)
            self._log.warning("本地感知失效，降级到无视觉：%s", exc)
            return []

    def telemetry(self) -> Dict:
        out = {"level": self.level, "backend": self.backend}
        if self.last_error:
            out["error"] = self.last_error
        if self.remote is not None:
            out["remote"] = self.remote.stats
        if self.changes:
            out["last_change"] = self.changes[-1]
        return out
