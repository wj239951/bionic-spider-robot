# -*- coding: utf-8 -*-
"""单腿运动学（本项目修正后的模型）。

设计方案的 6.1 节把两条腿写成了两套互斥的描述：既给刚性定长解
θ2 = arctan(−z/r)，又说“足端到髋的距离由被动弹簧自适应”。此处按后者
建模，并把前者修正为“名义腿长 L0”的特殊情况：

    每条腿 2 个主动自由度：
        θ1  髋偏航（绕竖直轴，决定腿的水平指向）
        θ2  股节俯仰（绕水平轴）
    1 个被动自由度：
        δ   膝关节（弹簧连杆）屈曲角，由负载与弹簧共同决定

    股节 a、胫节 b，膝角 δ ⇒ 等效腿长 L(δ) = √(a² + b² + 2ab·cosδ)
    足端相对髋：r = L·cosβ, z = −L·sinβ，β 为足端方向与水平面夹角
    其中 β = θ2 + α，α = atan2(b·sinδ, a + b·cosδ)

逆解：给定足端相对髋的 (dx, dy, dz)
    r = √(dx²+dy²)，ψ = atan2(dy, dx)
    θ1 = ψ − φ            （φ 为髋的安装朝向）
    L_req = √(r² + dz²)   （若无解则按膝角限位截断，并报告 sag）
    δ = acos((L² − a² − b²) / (2ab))，夹在 [δ_min, δ_max]
    θ2 = atan2(−dz, r) − α(δ)

这样“步幅 / 抬腿高度 / 躯干高度”三者的耦合是可算的：给定躯干高度 h 和步幅 s，
所需的膝角行程由 compute_spring_spec() 直接算出来，用于选弹簧与验证可行性。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from . import config as cfgmod


def clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else (hi if v > hi else v)


def wrap_pi(a: float) -> float:
    while a > math.pi:
        a -= 2 * math.pi
    while a < -math.pi:
        a += 2 * math.pi
    return a


@dataclass
class JointState:
    theta1: float = 0.0
    theta2: float = 0.0
    delta: float = 0.0
    length: float = 0.0
    sag: float = 0.0
    reachable: bool = True


@dataclass
class Leg:
    id: str
    side: str
    hip_x: float
    hip_y: float
    phi: float
    a: float
    b: float
    delta_min: float
    delta_max: float
    delta_nominal: float

    # ---------------------------------------------------------------- 基础量
    def eff_len(self, delta: float) -> float:
        return math.sqrt(self.a * self.a + self.b * self.b
                         + 2 * self.a * self.b * math.cos(delta))

    def delta_for_len(self, L: float) -> float:
        """由等效腿长反解膝角（三角形）。"""
        c = (L * L - self.a * self.a - self.b * self.b) / (2 * self.a * self.b)
        return math.acos(clamp(c, -1.0, 1.0))

    def alpha(self, delta: float) -> float:
        return math.atan2(self.b * math.sin(delta), self.a + self.b * math.cos(delta))

    @property
    def l_max(self) -> float:
        return self.eff_len(self.delta_min)

    @property
    def l_min(self) -> float:
        return self.eff_len(self.delta_max)

    # ---------------------------------------------------------------- 运动学
    def fk(self, theta1: float, theta2: float, delta: float) -> Tuple[float, float, float]:
        """关节角 → 足端相对髋的坐标（机身系）。"""
        L = self.eff_len(delta)
        psi = self.phi + theta1
        beta = theta2 + self.alpha(delta)
        r = L * math.cos(beta)
        z = -L * math.sin(beta)
        return (r * math.cos(psi), r * math.sin(psi), z)

    def ik(self, dx: float, dy: float, dz: float) -> JointState:
        """足端目标（相对髋，机身系）→ 关节角。dz 向下为负。"""
        r = math.hypot(dx, dy)
        psi = math.atan2(dy, dx)
        theta1 = wrap_pi(psi - self.phi)

        L_req = math.hypot(r, dz)
        delta_req = self.delta_for_len(clamp(L_req, self.l_min, self.l_max))
        delta = clamp(delta_req, self.delta_min, self.delta_max)
        L_used = self.eff_len(delta)

        if r > 1e-9:
            beta = math.atan2(-dz, r)
        else:
            # r≈0 时 atan2 分母为 0：按竖直方向取符号，向上目标（dz>0）应得 −90°
            beta = math.pi / 2 if dz <= 0 else -math.pi / 2
        theta2 = beta - self.alpha(delta)

        # 实际足端偏差：径向 + 竖直都要算。旧实现只算径向（且 hypot(x,0)≡abs(x)），
        # 导致“竖直目标超过腿长”被误标为可达（评审 P3-2）。
        r_act = abs(L_used * math.cos(beta)) if L_used * math.cos(beta) >= 0 else 0.0
        z_act = -L_used * math.sin(beta)
        sag = math.hypot(r_act - r, z_act - dz)
        return JointState(
            theta1=theta1,
            theta2=theta2,
            delta=delta,
            length=L_used,
            sag=sag,
            reachable=sag < 1e-4,
        )

    def tuck(self) -> JointState:
        """失效腿的收腿姿态：抬起并收向机身，避免拖地。"""
        return JointState(theta1=0.0, theta2=-0.55, delta=self.delta_max,
                          length=self.l_min, sag=0.0, reachable=True)

    def foot_world_target(self, body_xy: Tuple[float, float], yaw: float,
                          local: Tuple[float, float, float]) -> Tuple[float, float, float]:
        """机身系足端目标 → 世界坐标。local 为相对髋的偏移。"""
        c, s = math.cos(yaw), math.sin(yaw)
        lx = self.hip_x + local[0]
        ly = self.hip_y + local[1]
        return (body_xy[0] + c * lx - s * ly,
                body_xy[1] + s * lx + c * ly,
                local[2])


@dataclass
class Robot:
    legs: List[Leg]
    body_half_length: float
    body_half_width: float
    stand_height: float
    mass: float = 2.4
    groups: Dict[str, List[str]] = field(default_factory=dict)

    def leg(self, leg_id: str) -> Leg:
        for g in self.legs:
            if g.id == leg_id:
                return g
        raise KeyError(leg_id)

    @property
    def leg_ids(self) -> List[str]:
        return [g.id for g in self.legs]

    # 名义站立时足端在机身系的水平半径
    def nominal_radius(self) -> float:
        L0 = self.legs[0].eff_len(self.legs[0].delta_nominal)
        return math.sqrt(max(L0 * L0 - self.stand_height ** 2, 1e-6))

    def neutral_local(self, leg: Leg) -> Tuple[float, float, float]:
        r0 = self.nominal_radius()
        return (r0 * math.cos(leg.phi), r0 * math.sin(leg.phi), -self.stand_height)

    def spring_spec(self, stride: float, stand_height: float) -> Dict[str, float]:
        """给定步幅与站高，算出所需膝角行程与腿长范围（用于选弹簧/验证可行性）。"""
        r0 = math.sqrt(max(self.legs[0].eff_len(self.legs[0].delta_nominal) ** 2
                           - stand_height ** 2, 1e-9))
        out = {}
        dmin, dmax = 9e9, -9e9
        Lmin, Lmax = 9e9, -9e9
        for dr in (-stride / 2, 0.0, stride / 2):
            r = r0 + dr
            L = math.hypot(r, stand_height)
            d = self.legs[0].delta_for_len(clamp(L, self.legs[0].l_min, self.legs[0].l_max))
            dmin, dmax = min(dmin, d), max(dmax, d)
            Lmin, Lmax = min(Lmin, L), max(Lmax, L)
        out["delta_min_deg"] = math.degrees(dmin)
        out["delta_max_deg"] = math.degrees(dmax)
        out["delta_travel_deg"] = math.degrees(dmax - dmin)
        out["length_min_mm"] = Lmin * 1000
        out["length_max_mm"] = Lmax * 1000
        out["length_travel_mm"] = (Lmax - Lmin) * 1000
        out["feet_span_mm"] = 2 * (r0 + stride / 2) * 1000
        return out


def build_robot(cfg: Dict) -> Robot:
    r = cfg["robot"]
    body = r["body"]
    leg_cfg = r["leg"]
    a = float(leg_cfg["femur"])
    b = float(leg_cfg["tibia"])
    legs = []
    for h in r["hips"]:
        legs.append(Leg(
            id=h["id"], side=h["side"],
            hip_x=float(h["x"]), hip_y=float(h["y"]),
            phi=math.radians(float(h["phi_deg"])),
            a=a, b=b,
            delta_min=math.radians(float(leg_cfg["delta_min_deg"])),
            delta_max=math.radians(float(leg_cfg["delta_max_deg"])),
            delta_nominal=math.radians(float(leg_cfg["delta_nominal_deg"])),
        ))
    groups = dict(cfg.get("groups", {}))
    return Robot(
        legs=legs,
        body_half_length=float(body["half_length"]),
        body_half_width=float(body["half_width"]),
        stand_height=float(r["stand_height"]),
        mass=float(r.get("mass", 2.4)),
        groups=groups,
    )


def load_robot(path: str) -> Robot:
    return build_robot(cfgmod.load(path))
