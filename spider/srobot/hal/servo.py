# -*- coding: utf-8 -*-
"""舵机抽象：PCA9685（真机）与 Mock（无硬件时跑标定脚本）。

统一用“脉宽 µs”表达指令（500–2500 µs 对应 −90°..+90°），
这样标定、限幅、真机与仿真共用一套数值，不用在角度与脉宽之间来回换算。
"""
from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass
from typing import Dict, List, Optional

from ..log import get_logger

_log = get_logger("servo")

PULSE_MIN = 500.0
PULSE_MAX = 2500.0
PULSE_CENTER = 1500.0


@dataclass
class ServoLimits:
    min_us: float = 600.0
    max_us: float = 2400.0
    center_us: float = 1500.0
    inverted: bool = False


class ServoBus:
    name = "base"
    channels: int = 16

    def set_pulse(self, ch: int, us: float) -> None:
        raise NotImplementedError

    def get_current(self, ch: int) -> float:
        """返回该通道电流（安培）；不支持时返回 0。"""
        return 0.0

    def disable(self, ch: int) -> None:
        pass

    def close(self) -> None:
        pass


class MockServoBus(ServoBus):
    """无硬件时的舵机模拟：带行程限位、堵转电流与随机噪声。

    用于在没有机器人时把标定脚本、限幅逻辑、断腿检测跑通。
    """

    name = "mock"

    def __init__(self, channels: int = 16, seed: int = 7,
                 limits: Optional[Dict[int, tuple]] = None,
                 stuck_channels: Optional[List[int]] = None):
        rnd = random.Random(seed)
        self.channels = channels
        self.pos = {ch: PULSE_CENTER for ch in range(channels)}
        self.limits = {}
        for ch in range(channels):
            lo = 620 + rnd.randint(-30, 40)
            hi = 2380 + rnd.randint(-40, 30)
            self.limits[ch] = limits[ch] if limits and ch in limits else (lo, hi)
        self.stuck = set(stuck_channels or [])
        self._rnd = rnd

    def set_pulse(self, ch: int, us: float) -> None:
        if ch in self.stuck:
            return
        lo, hi = self.limits[ch]
        self.pos[ch] = max(lo - 60, min(hi + 60, us))

    def get_current(self, ch: int) -> float:
        if ch in self.stuck:
            return 2.2                     # 卡死 → 持续大电流
        lo, hi = self.limits[ch]
        p = self.pos[ch]
        # 顶到机械限位时电流上升，正常运动时约 0.2–0.5 A
        if p <= lo + 5 or p >= hi - 5:
            return 1.6 + self._rnd.uniform(0, 0.3)
        return 0.25 + self._rnd.uniform(0, 0.12)


class Pca9685Bus(ServoBus):
    """真机：PCA9685 16 路 PWM（需要 adafruit-circuitpython-pca9685）。"""

    name = "pca9685"

    def __init__(self, bus: int = 1, address: int = 0x40, freq: int = 50):
        from adafruit_pca9685 import PCA9685  # type: ignore
        import board  # type: ignore
        import busio  # type: ignore

        # Blinka 只暴露默认 I2C 总线（Pi 上是 i2c-1）。`bus` 记录备查；
        # 需要非默认总线时请在系统层配置后修改这里的 board 引脚映射。
        self.bus = int(bus)
        self._i2c = busio.I2C(board.SCL, board.SDA)
        self.pca = PCA9685(self._i2c, address=address)
        self.pca.frequency = freq
        self.freq = freq

    def set_pulse(self, ch: int, us: float) -> None:
        us = max(PULSE_MIN, min(PULSE_MAX, us))
        duty = int(us * self.pca.frequency * 65535 / 1_000_000)
        self.pca.channels[ch].duty_cycle = max(0, min(65535, duty))

    def disable(self, ch: int) -> None:
        self.pca.channels[ch].duty_cycle = 0

    def close(self) -> None:
        try:
            self.pca.deinit()
        except Exception:
            pass


def _channel_count(s: dict) -> int:
    """通道数：servo.yaml 的 channels 是标定列表，也允许写成数量，两种都要能读。"""
    if "channels_count" in s:
        try:
            return int(s["channels_count"])
        except (TypeError, ValueError):
            pass
    ch = s.get("channels", 16)
    if isinstance(ch, (list, tuple)):
        return len(ch)
    try:
        return int(ch)
    except (TypeError, ValueError):
        return 16


def make_bus(cfg: dict) -> ServoBus:
    s = (cfg or {}).get("servo", cfg or {})
    backend = str(s.get("backend") or "").strip().lower()
    if backend == "pca9685":
        try:
            return Pca9685Bus(int(s.get("i2c_bus", 1)), int(s.get("address", 0x40)),
                              int(s.get("freq", 50)))
        except Exception as exc:
            # 不能静默退回 Mock：真机上“仿真在动、舵机不动”，排查成本极高
            raise RuntimeError("PCA9685 初始化失败：%s（检查 I2C 接线与 adafruit 库）" % exc) from exc
    if s.get("enabled") and backend != "mock":
        if backend:
            # backend 写错（如 pca9685x）同样会退 Mock：必须把原值打出来
            _log.warning("servo.backend=%r 无法识别（仅支持 pca9685 / mock）：使用 MockBus，"
                         "真机不会动作", s.get("backend"))
        else:
            # 只写 enabled、没写 backend：桌面能跑，真机上舵机不会动，必须提示出来
            _log.warning("servo.enabled 为 true 但未设置 servo.backend：使用 MockBus，"
                         "真机不会动作；真机请设 backend: pca9685")
    return MockServoBus(_channel_count(s))
