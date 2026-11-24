# -*- coding: utf-8 -*-
"""PlanRunner：把已校验的 plan 逐步变成开环 Command。

契约（方案 §1.6）：
- move/turn 按名义速度×时间开环执行，单步 ≤ max_step_s 秒，超时截断；
- speed/stand 只允许首步，stop/sit/seek/follow/return 只允许末步（schema 已保证）；
- estop 单步：只请求 `SimWorld._set_estop(True)`，不自己碰硬件；
- 任何一步被拒/异常 → 整份计划取消，剩余步骤不执行；
- 急停、摇杆、health=failed 都可以随时抢占，runner 只让路，不阻拦。
"""
from __future__ import annotations

import math
import time
from collections import deque
from typing import Any, Dict, List, Optional, Tuple

from ..gait import Command
from .schema import (MOVE_SPEEDS, PROJECT_LIMITS, SPEED_GEARS, TERMINAL_OPS,
                     TURN_RATES, validate_project_plan)


def _plan_section(cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    c = cfg or {}
    return dict(c.get("plan") or c)


class PlanRunner:
    def __init__(self, cfg: Optional[Dict[str, Any]] = None) -> None:
        c = _plan_section(cfg)
        self.max_steps = int(c.get("max_steps") or 4)
        self.max_step_s = float(c.get("max_step_s") or 5.0)
        self.speed_gears = dict(SPEED_GEARS)
        if isinstance(c.get("speed_map"), dict):
            for k, v in c["speed_map"].items():
                try:
                    self.speed_gears[str(k)] = float(v)
                except (TypeError, ValueError):
                    pass

        self._active = False
        self._steps: List[Dict[str, Any]] = []
        self._idx = 0
        self._cmd: Optional[Command] = None
        self._remaining = 0.0
        self._last_error = ""
        self._estop_req = False
        # TFA/TTC：TFA=用户说完到第一个动作下发，TTC=用户说完到整份计划结束。
        # 二者必须分开看：TFA 由模型延迟决定，TTC 还叠加执行时长（4 步最坏 20 s）。
        self._t0: Optional[float] = None
        self._t_first: Optional[float] = None
        self._tfa: deque = deque(maxlen=50)
        self._ttc: deque = deque(maxlen=50)
        self.last_tfa_ms = 0.0
        self.last_ttc_ms = 0.0
        self.stats: Dict[str, int] = {
            "plans_started": 0, "plans_finished": 0, "steps_done": 0,
            "exec_fail": 0, "cancelled": 0, "truncated": 0, "estop_suggested": 0,
        }

    # ---------------------------------------------------------------- 契约
    @property
    def active(self) -> bool:
        return self._active

    @property
    def last_error(self) -> str:
        return self._last_error

    def take_estop(self) -> bool:
        """模型给出的 estop：由 sim 线程在锁外统一走 `_set_estop(True)`。"""
        if self._estop_req:
            self._estop_req = False
            return True
        return False

    def precheck(self, plan: Any, world=None) -> List[str]:
        """schema + 项目限幅 + 当前状态门禁；空列表才允许执行。"""
        errs = validate_project_plan(plan, self.max_steps)
        if errs or world is None:
            return errs
        steps = plan.get("steps") or []
        ops = [s.get("op") for s in steps]
        estop = bool(getattr(getattr(world, "task", None), "estop", False)
                     or getattr(getattr(world, "eng", None), "estop", False))
        mode = str(getattr(getattr(world, "task", None), "mode", ""))
        protect = mode.endswith("PROTECT")
        if (estop or protect or getattr(world, "health", "ok") == "failed"):
            if not (len(steps) == 1 and ops[0] in ("stop", "estop")):
                errs.append("急停/保护/故障状态下只接受单步 stop/estop")
        return errs

    def enqueue(self, plan: Any, world=None, t0: Optional[float] = None) -> List[str]:
        """入队；`t0` 是用户指令到达时间（用于 TFA/TTC），缺省取当前时刻。"""
        if self._active:
            return ["上一份计划尚未执行完"]
        errs = self.precheck(plan, world)
        if errs:
            return errs
        self._steps = [dict(s) for s in plan["steps"]]
        self._idx = 0
        self._cmd = None
        self._remaining = 0.0
        self._last_error = ""
        self._active = True
        self._t0 = float(t0) if t0 else time.time()
        self._t_first = None
        self.stats["plans_started"] += 1
        return []

    def cancel(self, reason: str = "") -> None:
        was = self._active
        self._active = False
        self._steps = []
        self._idx = 0
        self._cmd = None
        self._remaining = 0.0
        self._t0 = None
        self._t_first = None
        if reason:
            self._last_error = reason
        if was:
            self.stats["cancelled"] += 1

    # ---------------------------------------------------------------- 执行
    def step(self, dt: float, world) -> Optional[Command]:
        """每个 5 ms 子步调用一次；返回 None 表示“本步不接管”。"""
        if not self._active:
            return None
        if getattr(getattr(world, "eng", None), "estop", False) or \
                getattr(getattr(world, "task", None), "estop", False):
            self.cancel("estop")
            return None
        if getattr(world, "health", "ok") == "failed":
            self.cancel("health")
            return None
        joy = getattr(world, "joy", None)
        if joy is not None and abs(joy.vx) + abs(joy.vy) + abs(joy.wz) > 0.02:
            self.cancel("manual")
            return None

        while True:
            if self._remaining > 0.0:
                self._remaining -= dt
                if self._remaining > 0.0:
                    return self._cmd
                # 本步走完：下一子步开始下一步
                self._cmd = None
                self._remaining = 0.0
                self.stats["steps_done"] += 1
                self._idx += 1
                continue

            if self._idx >= len(self._steps):
                self._finish()
                return Command()

            step = self._steps[self._idx]
            op = step.get("op")

            if op in ("move", "turn"):
                made = self._motion(op, step)
                if made is None:
                    return self._fail("步骤参数无法换算：%r" % (step,))
                cmd, duration = made
                if self._t_first is None:
                    self._t_first = time.time()
                self._cmd = cmd
                self._remaining = duration
                return cmd

            if op == "estop":
                # 只置请求位：真正调用 _set_estop 在 sim 线程锁外
                self.stats["estop_suggested"] += 1
                self._estop_req = True
                self._finish()
                return None

            task = getattr(world, "task", None)
            ok = bool(task is not None and task.apply_plan_step(step))
            if not ok:
                return self._fail("任务状态机拒绝步骤：%s" % op)
            self._idx += 1
            self.stats["steps_done"] += 1
            if op in TERMINAL_OPS:
                self._finish()
                return None
            # speed / stand：继续执行后续步骤

    def _motion(self, op: str, step: Dict[str, Any]) -> Optional[Tuple[Command, float]]:
        level = str(step.get("speed") or "normal")
        if op == "move":
            name = str(step.get("direction") or "")
            v = float(MOVE_SPEEDS.get(level, 0.0))
            if v <= 0.0:
                return None
            vx = vy = 0.0
            if name == "forward":
                vx = v
            elif name == "backward":
                vx = -v
            elif name == "left":
                vy = min(v, PROJECT_LIMITS["vy"])
            elif name == "right":
                vy = -min(v, PROJECT_LIMITS["vy"])
            else:
                return None
            speed_used = abs(vx) or abs(vy)
            duration = float(step.get("distance_m", 0.0)) / max(1e-6, speed_used)
            cmd = Command(vx=_clamp(vx, PROJECT_LIMITS["vx"]),
                          vy=_clamp(vy, PROJECT_LIMITS["vy"]), wz=0.0)
        else:
            name = str(step.get("direction") or "")
            w = float(TURN_RATES.get(level, 0.0))
            if w <= 0.0 or name not in ("left", "right"):
                return None
            duration = math.radians(float(step.get("angle_deg", 0))) / w
            cmd = Command(wz=_clamp(w if name == "left" else -w, PROJECT_LIMITS["wz"]))

        if duration > self.max_step_s:
            duration = self.max_step_s
            self.stats["truncated"] += 1
        return cmd, max(1e-3, duration)

    def _finish(self) -> None:
        was = self._active
        if was:
            self.stats["plans_finished"] += 1
            self._record_timing()
        self._active = False
        self._steps = []
        self._idx = 0
        self._cmd = None
        self._remaining = 0.0
        self._t0 = None
        self._t_first = None

    def _record_timing(self) -> None:
        """计划正常结束时记一笔 TFA/TTC；取消/失败不记，避免把中断算成延迟。"""
        if self._t0 is None:
            return
        now = time.time()
        ttc = max(0.0, now - self._t0)
        self.last_ttc_ms = round(ttc * 1000.0, 1)
        self._ttc.append(ttc)
        if self._t_first is not None:
            tfa = max(0.0, self._t_first - self._t0)
            self.last_tfa_ms = round(tfa * 1000.0, 1)
            self._tfa.append(tfa)

    def _fail(self, msg: str) -> None:
        self._last_error = msg
        self.stats["exec_fail"] += 1
        self._finish()
        return None

    # ---------------------------------------------------------------- 遥测
    def telemetry(self) -> Dict[str, Any]:
        steps = len(self._steps)
        step = min(self._idx + 1, steps) if self._active else 0
        return {"active": self._active, "step": step, "steps": steps,
                "progress": ("%d/%d" % (step, steps)) if self._active else "0/0",
                "remaining_s": round(self._remaining, 3),
                "last_tfa_ms": self.last_tfa_ms, "last_ttc_ms": self.last_ttc_ms,
                "tfa_p50_ms": _p50_ms(self._tfa), "ttc_p50_ms": _p50_ms(self._ttc),
                "last_error": self._last_error, "stats": dict(self.stats)}


def _clamp(v: float, limit: float) -> float:
    return max(-limit, min(limit, v))


def _p50_ms(vals) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    return round(s[len(s) // 2] * 1000.0, 1)
