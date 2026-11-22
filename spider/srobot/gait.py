# -*- coding: utf-8 -*-
""" 步态引擎

职责：
  1. 相位推进与支撑/摆动状态机（交替四足；失效后自动切波状步态）
  2. 足端轨迹：支撑相世界坐标锁死（不滑步），摆动相摆线抬腿
  3. 机身姿态积分；机身高度由支撑腿几何决定（单连杆腿的必然结果）
  4. 重心补偿与支撑多边形裕度计算
  5. 输出每条腿的关节角，供渲染 / 仿真 / 真机下发

约定：世界系 x 向前、y 向左、z 向上；机身系与之一致，原点在机身板中心。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from . import geom
from .legs import JointState, Leg, Robot, clamp, wrap_pi


@dataclass
class GaitConfig:
    cycle: float = 0.72
    duty: float = 0.60
    lift_height: float = 0.026
    stride_max: float = 0.028
    max_vx: float = 0.065
    max_vy: float = 0.040
    max_wz: float = 0.55
    fault_cycle_scale: float = 1.25
    fault_stride_scale: float = 0.85
    com_shift_gain: float = 0.55
    com_shift_max: float = 0.040
    wave_gait_threshold: int = 3
    wave_duty: float = 0.85
    min_margin: float = 0.010
    stop_margin: float = 0.0
    degrade_margin: float = 0.025   # 静态裕度低于此值就降级为波状（随整机尺寸缩放）
    probe_margin: float = 0.010     # 试跑两圈后的动态裕度下限

    @staticmethod
    def from_dict(d: Dict) -> "GaitConfig":
        g = d.get("gait", d)
        return GaitConfig(**{k: v for k, v in g.items() if k in GaitConfig.__dataclass_fields__})


@dataclass
class Command:
    vx: float = 0.0
    vy: float = 0.0
    wz: float = 0.0


@dataclass
class LegRuntime:
    leg: Leg
    state: str = "stance"          # stance / swing / fault
    foot: Tuple[float, float, float] = (0.0, 0.0, 0.0)   # 世界坐标
    lift_from: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    touch_to: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    phi_prev: float = 0.0
    joints: JointState = field(default_factory=JointState)
    stride: float = 0.0


class GaitEngine:
    def __init__(self, robot: Robot, cfg: GaitConfig, allow_probe: bool = True):
        self.robot = robot
        self.cfg = cfg
        self._allow_probe = allow_probe
        self.phase = 0.0
        self.body = [0.0, 0.0, 0.0]        # x, y, yaw
        self.body_z = robot.stand_height
        self.mask: Dict[str, bool] = {lid: True for lid in robot.leg_ids}
        self.mode = "tetrapod"
        self.duty = cfg.duty
        self.offsets: Dict[str, float] = {}
        self.com_shift = (0.0, 0.0)
        self.margin = 0.0
        self.legs: Dict[str, LegRuntime] = {}
        self.t = 0.0
        self.estop = False
        self.speed = 0.0
        self._rebuild()

    # ------------------------------------------------------------------ 内部
    def _groups_available(self) -> Dict[str, int]:
        out = {}
        for gname, ids in self.robot.groups.items():
            out[gname] = sum(1 for i in ids if self.mask.get(i, True))
        return out

    def _rebuild(self) -> None:
        """掩码变化后重建相位偏移、占空比与各腿运行状态。"""
        avail = self._groups_available()

        # 重心补偿：向缺失腿的反方向偏移
        sx = sy = 0.0
        nf = 0
        for lid in self.robot.leg_ids:
            if not self.mask.get(lid, True):
                leg = self.robot.leg(lid)
                nl = self.robot.neutral_local(leg)
                sx += leg.hip_x + nl[0]
                sy += leg.hip_y + nl[1]
                nf += 1
        if nf:
            gain = self.cfg.com_shift_gain / nf
            tx, ty = -sx * gain, -sy * gain
            norm = math.hypot(tx, ty)
            cap = self.cfg.com_shift_max
            if norm > cap:
                tx, ty = tx * cap / norm, ty * cap / norm
            self.com_shift = (tx, ty)
        else:
            self.com_shift = (0.0, 0.0)

        # 选步态：先看两组各自的“支撑多边形是否包含重心”，再决定四足还是波状
        worst = 1e9
        for gname, ids in self.robot.groups.items():
            pts = []
            for lid in ids:
                if not self.mask.get(lid, True):
                    continue
                leg = self.robot.leg(lid)
                nl = self.robot.neutral_local(leg)
                pts.append((leg.hip_x + nl[0], leg.hip_y + nl[1]))
            if len(pts) >= 3:
                worst = min(worst, geom.polygon_margin(self.com_shift, geom.convex_hull(pts)))
            else:
                worst = -1.0
        degrade = (min(avail.values()) <= self.cfg.wave_gait_threshold) or (worst < self.cfg.degrade_margin)
        # 若静态判据勉强通过，再做一次“跑两圈”的试算，用真实摆动过程的最小裕度判定
        if (not degrade) and nf > 0 and self._allow_probe:
            probe_margin = self._probe_cycle("tetrapod")
            if probe_margin < 0.010:
                degrade = True
            worst = min(worst, probe_margin)
        self.mode = "wave" if degrade else "tetrapod"
        if nf > 0 and self._allow_probe:
            if self.mode == "tetrapod" and self._probe_cycle("tetrapod") < self.cfg.probe_margin:
                self.mode = "wave"
            if self.mode == "wave":
                pm = self._probe_cycle("wave")
                worst = min(worst, pm)
                if pm < 0.0:
                    self.mode = "protect"
        self.group_margin = worst
        self._apply_mode(self.mode)

    def _apply_mode(self, mode: str) -> None:
        if mode == "tetrapod":
            self.duty = self.cfg.duty
            self.offsets = {}
            for gname, ids in self.robot.groups.items():
                off = 0.0 if gname == "A" else 0.5
                for lid in ids:
                    self.offsets[lid] = off
        elif mode == "wave":
            self.duty = self.cfg.wave_duty
            order = ["L1", "R2", "L3", "R4", "L2", "R1", "L4", "R3"]
            act = [i for i in order if self.mask.get(i, True)]
            n = max(len(act), 1)
            self.offsets = {lid: k / n for k, lid in enumerate(act)}
            for lid in self.robot.leg_ids:
                self.offsets.setdefault(lid, 0.0)
        else:
            self.duty = self.cfg.duty
            self.offsets = {lid: 0.0 for lid in self.robot.leg_ids}

        # 重新播种足端位置，避免掩码切换瞬间跳变
        self.phase = 0.0
        self.legs = {}
        for leg in self.robot.legs:
            rt = LegRuntime(leg=leg)
            if self.mask.get(leg.id, True):
                rt.state = "stance"
                rt.foot = self._neutral_world(leg)
            else:
                rt.state = "fault"
                rt.foot = self._neutral_world(leg)
            rt.phi_prev = self.offsets.get(leg.id, 0.0)
            self.legs[leg.id] = rt

    def _probe_cycle(self, mode: str, dt: float = 0.01, cycles: float = 2.0) -> float:
        """用同构引擎按指定步态试跑两圈，返回最小支撑裕度（米）。"""
        try:
            probe = GaitEngine(self.robot, self.cfg, allow_probe=False)
        except Exception:
            return 1.0
        probe.mask = dict(self.mask)
        probe._rebuild()
        probe.mode = mode
        probe._apply_mode(mode)
        n = int((self.cfg.cycle * cycles) / dt)
        m = 1e9
        for _ in range(n):
            probe.step(dt, Command(vx=self.cfg.max_vx, vy=0.0, wz=0.0))
            m = min(m, probe.margin)
        return m

    def _neutral_world(self, leg: Leg, yaw: Optional[float] = None,
                       pos: Optional[Tuple[float, float]] = None) -> Tuple[float, float, float]:
        yaw = self.body[2] if yaw is None else yaw
        bx, by = (self.body[0], self.body[1]) if pos is None else pos
        nl = self.robot.neutral_local(leg)
        c, s = math.cos(yaw), math.sin(yaw)
        lx, ly = leg.hip_x + nl[0], leg.hip_y + nl[1]
        return (bx + c * lx - s * ly, by + s * lx + c * ly, 0.0)

    def set_fault(self, leg_id: str, faulty: Optional[bool] = None) -> None:
        if faulty is None:
            faulty = self.mask.get(leg_id, True)
        self.mask[leg_id] = not faulty
        self._rebuild()

    def clear_faults(self) -> None:
        for lid in self.robot.leg_ids:
            self.mask[lid] = True
        self._rebuild()

    def set_estop(self, on: bool) -> None:
        self.estop = bool(on)

    # ------------------------------------------------------------------ 主循环
    def step(self, dt: float, cmd: Command) -> None:
        self.t += dt
        cfg = self.cfg
        vx, vy, wz = cmd.vx, cmd.vy, cmd.wz
        if self.estop:
            vx = vy = wz = 0.0
        if self.mode == "protect":
            vx = vy = wz = 0.0

        # 速度限幅
        vx = clamp(vx, -cfg.max_vx, cfg.max_vx)
        vy = clamp(vy, -cfg.max_vy, cfg.max_vy)
        wz = clamp(wz, -cfg.max_wz, cfg.max_wz)

        # 失效降速
        n_ok = sum(1 for v in self.mask.values() if v)
        if n_ok < len(self.mask):
            vx *= cfg.fault_stride_scale
            vy *= cfg.fault_stride_scale
            wz *= cfg.fault_stride_scale

        # 步幅自限：一步走不完就降速
        span = cfg.stride_max
        vnorm = math.hypot(vx, vy)
        if vnorm > 1e-6:
            step_len = vnorm * self.duty * cfg.cycle
            if step_len > span:
                k = span / step_len
                vx *= k
                vy *= k
                wz *= k
                vnorm = span / (self.duty * cfg.cycle)

        moving = (abs(vx) + abs(vy) + abs(wz)) > 1e-4 and not self.estop
        cycle = cfg.cycle * (cfg.fault_cycle_scale if n_ok < len(self.mask) else 1.0)

        # 机身位姿积分
        c, s = math.cos(self.body[2]), math.sin(self.body[2])
        vwx = c * vx - s * vy
        vwy = s * vx + c * vy
        self.body[0] += vwx * dt
        self.body[1] += vwy * dt
        self.body[2] = wrap_pi(self.body[2] + wz * dt)
        self.speed = math.hypot(vwx, vwy)

        if moving:
            self.phase = (self.phase + dt / cycle) % 1.0

        # ---- 各腿状态机 ----
        for leg in self.robot.legs:
            rt = self.legs[leg.id]
            if not self.mask.get(leg.id, True):
                rt.state = "fault"
                continue
            phi = (self.phase + self.offsets.get(leg.id, 0.0)) % 1.0
            want = "stance" if phi < self.duty else "swing"

            if want == "swing" and rt.state != "swing":
                rt.lift_from = rt.foot
                t_rem = (1.0 - phi) * cycle
                cy = math.cos(self.body[2] + wz * t_rem)
                sy = math.sin(self.body[2] + wz * t_rem)
                pred = (self.body[0] + vwx * t_rem, self.body[1] + vwy * t_rem,
                        self.body[2] + wz * t_rem)
                nl = self.robot.neutral_local(leg)
                lead = 0.5 * self.duty * cycle
                rt.touch_to = (pred[0] + cy * (leg.hip_x + nl[0]) - sy * (leg.hip_y + nl[1]) + vwx * lead,
                               pred[1] + sy * (leg.hip_x + nl[0]) + cy * (leg.hip_y + nl[1]) + vwy * lead,
                               0.0)
                rt.state = "swing"
            elif want == "stance" and rt.state != "stance":
                rt.foot = rt.touch_to
                rt.state = "stance"

            if rt.state == "swing":
                span_s = (phi - self.duty) / max(1e-6, 1.0 - self.duty)
                e = span_s * span_s * (3 - 2 * span_s)      # smoothstep
                z = cfg.lift_height * math.sin(math.pi * span_s)
                rt.foot = (rt.lift_from[0] + (rt.touch_to[0] - rt.lift_from[0]) * e,
                           rt.lift_from[1] + (rt.touch_to[1] - rt.lift_from[1]) * e,
                           z)
            rt.phi_prev = phi

        # ---- 机身高度：由支撑腿几何决定（z = √(L0²−r²)），低通平滑 ----
        L0 = self.robot.legs[0].eff_len(self.robot.legs[0].delta_nominal)
        hs = []
        bx, by = self.body[0], self.body[1]
        cy, sy = math.cos(self.body[2]), math.sin(self.body[2])
        for leg in self.robot.legs:
            rt = self.legs[leg.id]
            if rt.state != "stance":
                continue
            lx, ly = leg.hip_x, leg.hip_y
            hxw = bx + cy * lx - sy * ly
            hyw = by + sy * lx + cy * ly
            r = math.hypot(rt.foot[0] - hxw, rt.foot[1] - hyw)
            if r < L0 * 0.98:
                hs.append(math.sqrt(L0 * L0 - r * r))
        if hs:
            z_t = sum(hs) / len(hs)
            z_t = clamp(z_t, 0.55 * L0, 0.985 * L0)
            self.body_z += (z_t - self.body_z) * min(1.0, dt / 0.10)

        # ---- 逆解 ----
        for leg in self.robot.legs:
            rt = self.legs[leg.id]
            if rt.state == "fault":
                rt.joints = leg.tuck()
                continue
            lx = rt.foot[0] - bx
            ly = rt.foot[1] - by
            bx_l = cy * lx + sy * ly           # 机身系
            by_l = -sy * lx + cy * ly
            dz = rt.foot[2] - self.body_z
            rt.joints = leg.ik(bx_l - leg.hip_x, by_l - leg.hip_y, dz)

        # ---- 稳定性 ----
        pts = []
        for leg in self.robot.legs:
            rt = self.legs[leg.id]
            if rt.state in ("stance", "fault") and rt.state == "stance":
                pts.append((rt.foot[0], rt.foot[1]))
        com = (bx + cy * self.com_shift[0] - sy * self.com_shift[1],
               by + sy * self.com_shift[0] + cy * self.com_shift[1])
        self.com = com
        self.support = pts
        hull = geom.convex_hull(pts) if len(pts) >= 3 else list(pts)
        self.support_hull = hull
        self.margin = geom.polygon_margin(com, hull) if len(hull) >= 3 else -1.0

    # ------------------------------------------------------------------ 遥测
    def telemetry(self) -> Dict:
        legs = {}
        for leg in self.robot.legs:
            rt = self.legs[leg.id]
            legs[leg.id] = {
                "state": rt.state,
                "foot": [round(v, 4) for v in rt.foot],
                "theta1": round(math.degrees(rt.joints.theta1), 1),
                "theta2": round(math.degrees(rt.joints.theta2), 1),
                "delta": round(math.degrees(rt.joints.delta), 1),
                "length_mm": round(rt.joints.length * 1000, 1),
                "sag_mm": round(rt.joints.sag * 1000, 2),
            }
        return {
            "t": round(self.t, 3),
            "x": round(self.body[0], 4), "y": round(self.body[1], 4),
            "yaw": round(math.degrees(self.body[2]), 1),
            "z_mm": round(self.body_z * 1000, 1),
            "speed": round(self.speed, 4),
            "phase": round(self.phase, 3),
            "mode": self.mode, "duty": round(self.duty, 3),
            "margin_mm": round(self.margin * 1000, 1),
            "com_shift_mm": [round(v * 1000, 1) for v in self.com_shift],
            "estop": self.estop,
            "legs": legs,
        }
