# -*- coding: utf-8 -*-
"""舵机下发桥：关节角 → 脉宽 → ServoBus（PCA9685 / Mock）。

评审 P1-11 指出的真机头号缺口：仓库里有 `ServoBus` 和标定文件，但运行期
没有任何代码把步态算出的 `theta1/theta2` 下发出去。这里补上最后一跳：

    GaitEngine.step() → LegRuntime.joints(theta1, theta2)
        → 每路标定（servo.yaml：min_us/max_us/center_us/inverted）
        → bus.set_pulse(channel, us)

约定（可用 servo.yaml 的 `angle_scale` 覆盖）：
    theta1（水平摆角）→ yaw 通道，中心 0 rad 对应 center_us
    theta2（俯仰角）  → pitch 通道，中心 0 rad 对应 center_us
    us = center_us + sign * theta_deg * us_per_deg
    us_per_deg 默认 500/90 ≈ 5.56（常见 MG90S 的 0.1s/60° 档位在 ±90° 内线性）

无硬件时用 MockServoBus 即可在桌面验证：50 Hz 下发、限位、急停回中。
"""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from ..log import get_logger

DEFAULT_US_PER_DEG = 500.0 / 90.0
_log = get_logger("servo_bridge")


@dataclass
class ServoChannel:
    name: str
    channel: int
    min_us: float = 600.0
    max_us: float = 2400.0
    center_us: float = 1500.0
    inverted: bool = False
    us_per_deg: float = DEFAULT_US_PER_DEG


@dataclass
class ServoCalibration:
    channels: Dict[str, ServoChannel] = field(default_factory=dict)

    @staticmethod
    def from_dict(cfg: Optional[Dict]) -> "ServoCalibration":
        """从 configs/servo.yaml 读取（结构：servo.channels: [{name, channel, ...}]）。"""
        s = (cfg or {}).get("servo", cfg or {})
        out = ServoCalibration()
        for item in s.get("channels", []) or []:
            try:
                ch = ServoChannel(
                    name=str(item["name"]),
                    channel=int(item["channel"]),
                    min_us=float(item.get("min_us", 600.0)),
                    max_us=float(item.get("max_us", 2400.0)),
                    center_us=float(item.get("center_us", 1500.0)),
                    inverted=bool(item.get("inverted", False)),
                    us_per_deg=float(item.get("us_per_deg", DEFAULT_US_PER_DEG)),
                )
            except (KeyError, TypeError, ValueError):
                continue
            out.channels[ch.name] = ch
        return out


def _angle_to_us(ch: ServoChannel, theta_rad: float) -> float:
    deg = math.degrees(theta_rad)
    us = ch.center_us + (-deg if ch.inverted else deg) * ch.us_per_deg
    return max(ch.min_us, min(ch.max_us, us))


class ServoBridge:
    """把 GaitEngine 的 16 个关节角按 50 Hz 下发到总线。

    安全约束（评审 S2/M3）：
    * 急停期间**不下发关节角**（否则 center() 之后下一帧就被覆盖）；
    * `estop_hold_s` 窗口内（默认取 gait.yaml 的 safety.estop_ms=200 ms）保持中位，
      让“急停→回中”在真机上有可测量的响应时间；
    * `apply()`（sim 线程）与 `center()`（Web 线程）对总线的写用 `_io_lock` 串行；
      apply 拿到锁后二次检查急停/保持窗口，避免回中之后被 in-flight 的关节角覆盖。
    * 连续 `FAULT_STREAK_LIMIT` 帧写入失败 → 主动 disable 全通道并停发：
      I2C 掉线时继续写只会让舵机保持旧 PWM 持续堵转发热。`center()` 全部成功即自愈。
    """

    # 连续失败多少帧后停发。apply 抽稀到 50 Hz，10 帧 = 200 ms。
    FAULT_STREAK_LIMIT = 10

    def __init__(self, bus, calibration: ServoCalibration, rate: float = 50.0,
                 estop_hold_ms: float = 200.0):
        self.bus = bus
        self.cal = calibration
        self.rate = float(rate)
        self.estop_hold = float(estop_hold_ms) / 1000.0
        self._hold_until = 0.0
        self._io_lock = threading.Lock()      # 只保护总线写入循环（sim 线程 vs Web 线程）
        self.frames = 0
        self.errors = 0
        self.last_error = ""
        self._t = 0.0
        self._err_streak = 0                  # 连续失败帧数（成功一帧即清零）
        self.disabled = False                 # 连续失败后主动停发，等 center() 自愈
        self.on_fault = None                  # 可选回调：参数为一条中文描述

    # ------------------------------------------------------------------ 对外
    def apply(self, eng, dt: float = 0.005) -> None:
        """每个控制步调用一次；按 rate 抽稀到 50 Hz，避免总线被刷爆。

        `dt` 必须是控制步长（5 ms），调用点漏传会退化成 200 Hz——这是评审 S1 的根因。
        """
        if getattr(eng, "estop", False) or time.time() < self._hold_until:
            return                          # 急停/保持窗口内：保持中位，不再下发关节角
        if self.disabled:
            return                          # 连续写失败后已主动停发，等 center() 成功自愈
        self._t += dt
        if self._t < 1.0 / self.rate:
            return
        self._t = 0.0
        try:
            with self._io_lock:               # 只包 I2C 循环：与 center() 串行
                if (getattr(eng, "estop", False)
                        or time.time() < self._hold_until):
                    return                    # 等锁期间已急停/回中：本帧放弃下发
                for leg in eng.robot.legs:
                    rt = eng.legs.get(leg.id)
                    if rt is None:
                        continue
                    yaw = self.cal.channels.get("%s_yaw" % leg.id)
                    pitch = self.cal.channels.get("%s_pitch" % leg.id)
                    if yaw is not None:
                        self.bus.set_pulse(yaw.channel, _angle_to_us(yaw, rt.joints.theta1))
                    if pitch is not None:
                        self.bus.set_pulse(pitch.channel, _angle_to_us(pitch, rt.joints.theta2))
                self.frames += 1
                self._err_streak = 0
        except Exception as exc:              # 总线异常不能杀死控制回路
            self.errors += 1
            self.last_error = str(exc)
            self._err_streak += 1
            if self._err_streak >= self.FAULT_STREAK_LIMIT and not self.disabled:
                # 连续失败：继续按旧姿态写只会让舵机堵转发热，主动关断输出并上报
                self.disabled = True
                self._disable_all()
                if self.on_fault is not None:
                    try:
                        self.on_fault("舵机总线连续 %d 帧写入失败，已停发输出（%s）"
                                      % (self._err_streak, exc))
                    except Exception:
                        pass

    def _disable_all(self) -> None:
        """关断全部通道输出（尽力而为）：总线已经不健康，关断失败只能忽略。"""
        with self._io_lock:
            for ch in self.cal.channels.values():
                try:
                    self.bus.disable(ch.channel)
                except Exception:
                    pass

    def center(self) -> None:
        """急停/收腿：所有通道回中位（安全位），并在 estop_hold 窗口内保持。"""
        self._hold_until = time.time() + self.estop_hold   # 中断/异常退出兜底：逐路异常由循环后重设覆盖
        fails = 0
        with self._io_lock:                   # 与 apply() 的关节角写入串行
            for ch in self.cal.channels.values():
                try:
                    self.bus.set_pulse(ch.channel, ch.center_us)
                except Exception as exc:
                    fails += 1
                    self.errors += 1
                    self.last_error = str(exc)
            # 从最后一路写完起算：I2C 慢于 estop_hold 时也不会“刚写完就过期”
            self._hold_until = time.time() + self.estop_hold
        if fails == 0:
            # 回中全通说明总线已恢复：允许下一帧重新开始下发
            self._err_streak = 0
            self.disabled = False
        else:
            self._err_streak += fails

    def stats(self) -> Dict:
        return {"frames": self.frames, "errors": self.errors,
                "rate": self.rate, "channels": len(self.cal.channels),
                "estop_hold_ms": round(self.estop_hold * 1000.0, 0),
                "holding": time.time() < self._hold_until,
                "disabled": self.disabled,
                "err_streak": self._err_streak,
                "error": self.last_error}


def make_servo_bridge(servo_cfg: Optional[Dict], bus=None):
    """从 servo.yaml 风格配置造桥；没有总线/标定就返回 None（桌面仿真不接）。"""
    cfg = servo_cfg or {}
    s = cfg.get("servo", cfg)
    cal = ServoCalibration.from_dict(cfg)
    if not s.get("enabled", bus is not None):
        if cal.channels:
            # 真机大面积“舵机不动”都卡在这里：标定文件在，但没开 enabled
            _log.warning("servo.yaml 有 %d 路标定，但 servo.enabled 不是 true：桥不输出",
                         len(cal.channels))
        return None
    if not cal.channels:
        return None
    if bus is None:
        from .servo import make_bus

        bus = make_bus(cfg)
    return ServoBridge(bus, cal, float(s.get("rate", 50.0)))
