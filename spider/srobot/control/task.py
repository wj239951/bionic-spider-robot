# -*- coding: utf-8 -*-
"""任务状态机与安全仲裁。

状态：IDLE / MANUAL / SEEK / FOLLOW / DESCEND / CLARIFY / PROTECT / ESTOP
优先级：急停 > 手动 > 自主（SEEK/FOLLOW）> IDLE
任何自主状态被摇杆一碰就退回 MANUAL —— 这是“手动优先”原则的代码化。
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Sequence

from ..gait import Command
from ..perception import PerceptionPipeline, Target
from ..speech.intent import Intent


class Mode(str, Enum):
    IDLE = "IDLE"
    MANUAL = "MANUAL"
    SEEK = "SEEK"
    FOLLOW = "FOLLOW"
    DESCEND = "DESCEND"
    CLARIFY = "CLARIFY"
    PROTECT = "PROTECT"
    ESTOP = "ESTOP"


@dataclass
class TaskConfig:
    seek_dist: float = 0.60
    follow_dist: float = 1.00
    search_wz: float = 0.55
    search_timeout: float = 8.0
    clarify_timeout: float = 4.0
    max_vx: float = 0.10
    max_wz: float = 0.55
    bearing_gain: float = 1.8
    bearing_deadband: float = 0.10
    dist_gain: float = 1.2
    stop_box_px: int = 140        # 目标框高超过该值视为“已到”（单目测距在近距离会高估）
    enable_winch: bool = False    # 吐丝垂降已裁剪：代码保留，默认不启用

    @staticmethod
    def from_dict(d: Dict) -> "TaskConfig":
        t = (d or {}).get("task", d or {})
        return TaskConfig(**{k: v for k, v in t.items() if k in TaskConfig.__dataclass_fields__})


@dataclass
class WinchState:
    """卷线机构：垂降/收线的状态与限速（真机上把 step() 换成电机闭环即可）。"""
    speed: float = 0.15          # m/s
    height_limit: float = 1.40   # 最大放线长度
    active: bool = False
    direction: int = 0           # +1 放线, -1 收线
    length: float = 0.0
    tension_ok: bool = True
    done: bool = False

    def start(self, direction: int) -> None:
        self.active = True
        self.direction = direction
        self.done = False

    def stop(self) -> None:
        self.active = False
        self.direction = 0

    def step(self, dt: float) -> None:
        if not self.active:
            return
        self.length += self.direction * self.speed * dt
        if self.length <= 0.0:
            self.length = 0.0
            self.stop()
            self.done = True
        elif self.length >= self.height_limit:
            self.length = self.height_limit
            self.stop()
            self.done = True


class TaskState:
    def __init__(self, cfg: TaskConfig, pipeline: Optional[PerceptionPipeline] = None):
        self.cfg = cfg
        self.pipeline = pipeline
        self.mode = Mode.IDLE
        self.estop = False
        self.speech: List[str] = []
        self.target: Optional[Intent] = None
        self.locked: Optional[Target] = None
        self._t_state = 0.0
        self._search_t = 0.0
        self.winch = WinchState()
        self.progress = ""
        self._candidates: List[Target] = []
        self._cand_idx = 0
        self._clarify_t = 0.0
        self.last_cmd = Command()
        self.stats = {"seek_ok": 0, "seek_fail": 0, "follow": 0}

    # ---------------------------------------------------------------- 语音
    def say(self, text: str) -> None:
        self.speech.append(text)
        if len(self.speech) > 30:
            del self.speech[:-30]

    def _enter(self, mode: Mode) -> None:
        self.mode = mode
        self._t_state = 0.0

    def on_intent(self, it: Intent) -> str:
        """返回要播报的句子。"""
        if it.action == "unknown":
            self.say("没听清，请再说一遍")
            return self.speech[-1]

        if it.action == "confirm":
            return self._on_confirm(it)

        if it.action == "stop":
            self._enter(Mode.IDLE)
            self.winch.stop()
            self.say("停")
            return self.speech[-1]

        self.target = it
        if it.action in ("seek", "follow") and self.estop:
            self.say("急停状态下不能自主移动")
            return self.speech[-1]

        if it.action == "seek":
            if not it.target:
                self.say("要找什么？可以说“红色的瓶子”")
                return self.speech[-1]
            self._enter(Mode.SEEK)
            self._search_t = 0.0
            self.locked = None
            self.say("好的，去找%s%s" % (self._color_cn(it.color), self._cls_cn(it.target)))
            return self.speech[-1]

        if it.action == "follow":
            self._enter(Mode.FOLLOW)
            self._search_t = 0.0
            self.say("跟着你")
            return self.speech[-1]

        if it.action in ("descend", "ascend"):
            if not self.cfg.enable_winch:
                self.say("垂降功能已裁剪，本版不启用")
                return self.speech[-1]
            self._enter(Mode.DESCEND)
            self.winch.start(+1 if it.action == "descend" else -1)
            self.say("开始垂降，注意安全绳" if it.action == "descend" else "开始收线")
            return self.speech[-1]

        if it.action == "sit":
            self._enter(Mode.IDLE)
            self.say("趴下")
            return self.speech[-1]

        if it.action in ("move", "turn", "speed"):
            # 单句运动指令：给 1.5 秒的开环动作，然后回 IDLE
            self._enter(Mode.MANUAL)
            self._t_state = -1.5
            self.say(it.describe())
            return self.speech[-1]

        self.say("好的")
        return self.speech[-1]

    def _on_confirm(self, it: Intent) -> str:
        if self.mode != Mode.CLARIFY or not self._candidates:
            self.say("现在没有待确认的目标")
            return self.speech[-1]
        if it.slots.get("answer") == "yes":
            self.locked = self._candidates[min(self._cand_idx, len(self._candidates) - 1)]
            self._enter(Mode.SEEK)
            self.say("好，就它")
        else:
            self._cand_idx = (self._cand_idx + 1) % len(self._candidates)
            nxt = self._candidates[self._cand_idx]
            self.say("那是%s吗？" % self._side_cn(nxt.bearing))
            self._clarify_t = 0.0
        return self.speech[-1]

    @staticmethod
    def _color_cn(c: str) -> str:
        return {"red": "红色的", "blue": "蓝色的", "green": "绿色的",
                "yellow": "黄色的", "white": "白色的"}.get(c, "")

    @staticmethod
    def _cls_cn(c: str) -> str:
        return {"bottle": "瓶子", "cup": "杯子", "chair": "椅子", "person": "人",
                "box": "盒子", "ball": "球", "door": "门", "table": "桌子"}.get(c, c)

    @staticmethod
    def _side_cn(bearing: float) -> str:
        if bearing > 0.12:
            return "左边那个"
        if bearing < -0.12:
            return "右边那个"
        return "中间那个"

    # ---------------------------------------------------------------- 安全
    def set_estop(self, on: bool) -> None:
        self.estop = bool(on)
        if self.estop:
            self._enter(Mode.ESTOP)
            self.winch.stop()
            self.say("急停")
        elif self.mode == Mode.ESTOP:
            self._enter(Mode.IDLE)

    # ---------------------------------------------------------------- 主循环
    def step(self, dt: float, joy: Command, targets: Sequence[Target]) -> Command:
        self._t_state += dt
        self.winch.step(dt)

        if self.estop:
            return Command()

        # 摇杆一碰就接管
        if abs(joy.vx) + abs(joy.vy) + abs(joy.wz) > 0.02:
            if self.mode not in (Mode.MANUAL,):
                self._enter(Mode.MANUAL)
            return joy

        if self.mode == Mode.MANUAL:
            if self._t_state > 1.2:
                self._enter(Mode.IDLE)
            # 单句运动指令的 1.5 秒开环
            if self._t_state < 0:
                it = self.target
                if it and it.action == "move":
                    s = {"forward": 1, "backward": -1}.get(it.direction, 0)
                    return Command(vx=0.06 * s * it.speed_scale, wz=0.0)
                if it and it.action == "turn":
                    s = {"left": 1, "right": -1}.get(it.direction, 0)
                    return Command(wz=0.45 * s)
            return Command()

        if self.mode == Mode.DESCEND:
            self.progress = "垂降 %.2f m" % self.winch.length
            if not self.winch.active:
                self._enter(Mode.IDLE)
                self.say("垂降结束")
            return Command()

        if self.mode == Mode.CLARIFY:
            self._clarify_t += dt
            if self._clarify_t > self.cfg.clarify_timeout:
                self.locked = self._candidates[0] if self._candidates else None
                self._enter(Mode.SEEK)
                self.say("超时，按第一个执行")
            return Command()

        if self.mode in (Mode.SEEK, Mode.FOLLOW):
            return self._autonomy(dt, targets)

        return Command()

    # ---------------------------------------------------------------- 自主
    def _autonomy(self, dt: float, targets: Sequence[Target]) -> Command:
        cfg = self.cfg
        it = self.target
        cls = "person" if self.mode == Mode.FOLLOW else (it.target if it else "")
        color = "" if self.mode == Mode.FOLLOW else (it.color if it else "")
        want_dist = cfg.follow_dist if self.mode == Mode.FOLLOW else cfg.seek_dist

        cand = None
        if self.locked is not None:
            # 锁定的目标要按 track id 刷新；跟丢就解除锁定，重新挑
            for t in targets:
                if t.tid == self.locked.tid:
                    cand = t
                    break
            if cand is None:
                self.locked = None
        if cand is None and self.pipeline is not None:
            cand = self.pipeline.pick(targets, cls, color)
            # 多候选且指令带颜色时，先问一次（语音—视觉确认闭环）
            if cand is not None and self.mode == Mode.SEEK and it and it.color:
                same = [t for t in targets if t.cls_name == cls and t.color == color]
                if len(same) >= 2 and self._t_state < 0.1:
                    self._candidates = same
                    self._cand_idx = 0
                    self._clarify_t = 0.0
                    self._enter(Mode.CLARIFY)
                    self.say("我看到%d个%s，是%s吗？" % (len(same), self._cls_cn(cls),
                                                       self._side_cn(same[0].bearing)))
        if cand is None:
            self._search_t += dt
            if self._search_t > cfg.search_timeout:
                self._enter(Mode.IDLE)
                self.stats["seek_fail"] += 1
                self.say("没找到")
                return Command()
            return Command(wz=cfg.search_wz)

        self.locked = cand
        self._search_t = 0.0
        b = cand.bearing
        d = cand.distance or 2.0

        cmd = Command()
        if abs(b) > cfg.bearing_deadband:
            cmd.wz = max(-cfg.max_wz, min(cfg.max_wz, b * cfg.bearing_gain))
        err = d - want_dist
        if err > 0.05 and abs(b) < 0.55:
            cmd.vx = max(0.0, min(cfg.max_vx, err * cfg.dist_gain))
        box_h = cand.box[3] - cand.box[1] if hasattr(cand, "box") else 0
        if (d <= want_dist + 0.12 or box_h >= cfg.stop_box_px) and abs(b) < 0.30:
            was = self.mode
            self._enter(Mode.IDLE)
            if was == Mode.SEEK:
                self.stats["seek_ok"] += 1
                self.say("找到了")
            else:
                self.stats["follow"] += 1
                self.say("到了")
            cmd = Command()
        return cmd

    # ---------------------------------------------------------------- 遥测
    def telemetry(self) -> Dict:
        return {"mode": self.mode.value, "estop": self.estop,
                "target": self.target.describe() if self.target else "",
                "speech": self.speech[-3:],
                "winch": {"active": self.winch.active, "length": round(self.winch.length, 2)},
                "stats": dict(self.stats)}
