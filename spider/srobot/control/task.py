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
    max_vx: float = 0.085        # 与 gait.yaml 的 max_vx 保持一致（评审 P2-2 单一真源）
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
        self._spoken_ptr = 0
        self.target: Optional[Intent] = None
        self.locked: Optional[Target] = None
        self._t_state = 0.0
        self._search_t = 0.0
        self.winch = WinchState()
        self.progress = ""
        self.speed_gear = 1.0            # 语音“快一点/慢一点”调整的速度系数
        self._follow_arrived = False     # FOLLOW 到达后保持跟随，不退出模式
        self._pipeline_warned = False
        self._candidates: List[Target] = []
        self._cand_idx = 0
        self._clarify_t = 0.0
        self.last_cmd = Command()
        self.stats = {"seek_ok": 0, "seek_fail": 0, "follow": 0}

    # ---------------------------------------------------------------- 语音
    def say(self, text: str) -> None:
        self.speech.append(text)
        if len(self.speech) > 30:
            removed = len(self.speech) - 30
            del self.speech[:-30]
            self._spoken_ptr = max(0, self._spoken_ptr - removed)

    def pop_new_speech(self) -> List[str]:
        """返回上次取过之后新产生的句子（按序号消费，不再按文本去重）。

        旧实现用“文本是否重复”去重，导致重复指令（第二句「停」）被永久静音。
        """
        out = self.speech[self._spoken_ptr:]
        self._spoken_ptr = len(self.speech)
        return list(out)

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
            self.winch.stop()
            if self.estop:
                # 急停中收到“停”：保持急停，不要悄悄把状态改成 IDLE
                self.say("急停中，请先解除急停")
            else:
                self._enter(Mode.IDLE)
                self.target = None
                self.say("停")
            return self.speech[-1]

        # 急停期间丢弃一切运动/自主指令（旧实现只拦 seek/follow，move/turn 会被缓存
        # 并在解除急停后被执行 1.5 秒）。
        motion_actions = ("seek", "follow", "move", "turn", "speed", "return",
                          "descend", "ascend", "sit")
        if self.estop and it.action in motion_actions:
            self.say("急停中，指令已忽略")
            return self.speech[-1]

        self.target = it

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

        if it.action == "speed":
            # 调速：调整速度系数（0.6x ~ 1.4x），不再“解析成功却零输出”
            faster = ("快" in it.raw) or ("加速" in it.raw)
            self.speed_gear = min(1.4, self.speed_gear + 0.2) if faster else max(0.6, self.speed_gear - 0.2)
            self.say("速度 %.1fx" % self.speed_gear)
            return self.speech[-1]

        if it.action == "return":
            # 无里程计时的保守实现：后退 1.5 秒；真机接里程计后再改为回原点。
            self._enter(Mode.MANUAL)
            self._t_state = -1.5
            self.target = Intent(action="move", direction="backward", raw=it.raw,
                                 speed_scale=self.speed_gear)
            self.say("返回（后退）")
            return self.speech[-1]

        if it.action in ("move", "turn"):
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

    # ---------------------------------------------------------------- Plan
    def set_speed_gear(self, level: str) -> float:
        """plan 的 speed 步骤：只调速度系数，不动当前任务模式。"""
        gear = {"slow": 0.6, "normal": 1.0, "fast": 1.4}.get(str(level))
        if gear is not None:
            self.speed_gear = float(gear)
            self.say("速度 %.1fx" % self.speed_gear)
        return self.speed_gear

    def stand(self) -> None:
        """最小站起语义：项目没有独立 STAND 模式，回到 IDLE 并清掉目标。"""
        self.winch.stop()
        self._enter(Mode.IDLE)
        self.target = None
        self.say("站好")

    def apply_plan_step(self, step: Dict) -> bool:
        """执行 plan 中非计时步骤（move/turn/estop 由 PlanRunner 处理）。

        返回 True 表示已受理；False 表示该步骤不能由状态机执行，
        上层必须整份丢弃计划，而不是跳过继续跑。
        """
        op = str((step or {}).get("op") or "")
        if op == "stop":
            self.on_intent(Intent(action="stop", raw="plan:stop"))
            return True
        if op == "sit":
            self.on_intent(Intent(action="sit", raw="plan:sit"))
            return True
        if op == "seek":
            self.on_intent(Intent(action="seek", raw="plan:seek",
                                  target=str(step.get("target") or ""),
                                  color=str(step.get("color") or ""),
                                  confidence=1.0))
            return True
        if op == "follow":
            self.on_intent(Intent(action="follow", raw="plan:follow"))
            return True
        if op == "return":
            self.on_intent(Intent(action="return", raw="plan:return"))
            return True
        if op == "speed":
            self.set_speed_gear(str(step.get("level") or "normal"))
            return True
        if op == "stand":
            self.stand()
            return True
        return False

    # ---------------------------------------------------------------- 安全
    def set_estop(self, on: bool) -> None:
        """急停单一语义：置位时清掉待执行指令；解除时回 IDLE 并清 target。

        解除是幂等的：本来不在急停态时直接返回，避免“解除急停”
        按钮顺手把 SEEK/FOLLOW 等正常任务重置掉。
        """
        if not on and not self.estop:
            return
        self.estop = bool(on)
        if self.estop:
            self._enter(Mode.ESTOP)
            self.winch.stop()
            self.target = None
            self._t_state = 0.0
            self.say("急停")
        else:
            self._enter(Mode.IDLE)
            self.target = None
            self._t_state = 0.0
            self.say("急停解除")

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
                    vx = {"forward": 1, "backward": -1}.get(it.direction, 0)
                    vy = {"left": 1, "right": -1}.get(it.direction, 0)   # 世界 y 向左为正
                    scale = 0.06 * it.speed_scale * self.speed_gear
                    return Command(vx=vx * scale, vy=vy * 0.05 * self.speed_gear, wz=0.0)
                if it and it.action == "turn":
                    s = {"left": 1, "right": -1}.get(it.direction, 0)
                    return Command(wz=0.45 * s * self.speed_gear)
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
            cmd = self._autonomy(dt, targets)
            if self.mode == Mode.CLARIFY:
                # 本帧刚进入澄清态：立即停车，不能一边问“是哪一个”一边朝第一个候选走
                return Command()
            return cmd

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
        if cand is None and self.pipeline is None and not self._pipeline_warned:
            self._pipeline_warned = True
            self.say("没有感知管线，只能原地搜索")
        if cand is None:
            self._search_t += dt
            if self._search_t > cfg.search_timeout:
                self._enter(Mode.IDLE)
                self.stats["seek_fail"] += 1
                self.say("没找到")
                return Command()
            half = max(1.0, float(cfg.search_timeout) / 4.0)
            # 正反交替扫：单向转 8 s 只能看到一侧，扫不到身后的目标
            wz = cfg.search_wz if int(self._search_t / half) % 2 == 0 else -cfg.search_wz
            return Command(wz=wz)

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
        reached = (d <= want_dist + 0.12 or box_h >= cfg.stop_box_px) and abs(b) < 0.30
        if self.mode == Mode.FOLLOW:
            # 跟随语义：到达后保持 FOLLOW 并零速待命；目标再走开就继续跟（旧实现到达即 IDLE）
            if reached:
                if not self._follow_arrived:
                    self._follow_arrived = True
                    self.stats["follow"] += 1
                    self.say("到了")
                return Command()
            self._follow_arrived = False
            cmd.vx *= self.speed_gear
            cmd.wz *= self.speed_gear
            return cmd
        if reached:
            self._enter(Mode.IDLE)
            self.stats["seek_ok"] += 1
            self.say("找到了")
            return Command()
        cmd.vx *= self.speed_gear
        cmd.wz *= self.speed_gear
        return cmd

    # ---------------------------------------------------------------- 遥测
    def telemetry(self) -> Dict:
        return {"mode": self.mode.value, "estop": self.estop,
                "target": self.target.describe() if self.target else "",
                "speech": self.speech[-3:],
                "winch": {"active": self.winch.active, "length": round(self.winch.length, 2)},
                "stats": dict(self.stats)}
