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

import json
import math
import socket
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from . import Target

LEVELS = {1: "远程模型", 2: "本地模型", 3: "本地颜色", 0: "无视觉"}


# ---------------------------------------------------------------- 远程目标源
class RemoteTargetSource:
    """监听 UDP 端口，接收笔记本算完的目标列表。"""

    def __init__(self, port: int = 9101, timeout: float = 1.2, host: str = "0.0.0.0"):
        self.port = port
        self.timeout = timeout
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, port))
        self.sock.setblocking(False)
        self._targets: List[Target] = []
        self._last = 0.0
        self._recv_count = 0
        self._bad = 0

    def poll(self) -> Optional[List[Target]]:
        """有新数据就返回目标列表；超过 timeout 没收到返回 None（上级降级）。"""
        got = False
        while True:
            try:
                data, _addr = self.sock.recvfrom(65535)
            except (BlockingIOError, OSError):
                break
            try:
                msg = json.loads(data.decode("utf-8"))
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
    box = tuple(d.get("box", (0, 0, 0, 0)))
    return Target(tid=int(d.get("id", 0)), cls_name=str(d.get("cls", "")),
                  color=str(d.get("color", "")), conf=float(d.get("conf", 0.0)),
                  box=box, distance=d.get("dist"), bearing=math.radians(float(d.get("bearing_deg", 0.0))))


def pack_targets(targets: List[Target], extra: Optional[Dict] = None) -> bytes:
    msg = {"ts": time.time(), "targets": [
        {"id": t.tid, "cls": t.cls_name, "color": t.color, "conf": t.conf,
         "box": list(t.box),
         "dist": None if t.distance is None else round(t.distance, 3),
         "bearing_deg": round(math.degrees(t.bearing), 2)} for t in targets]}
    if extra:
        msg.update(extra)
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
        # 3) 本地颜色
        self.level, self.backend = 3, LEVELS[3]
        self._set(3)
        return self.local_fn(frame)

    def telemetry(self) -> Dict:
        out = {"level": self.level, "backend": self.backend}
        if self.remote is not None:
            out["remote"] = self.remote.stats
        if self.changes:
            out["last_change"] = self.changes[-1]
        return out
