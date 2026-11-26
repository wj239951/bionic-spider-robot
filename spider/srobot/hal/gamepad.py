# -*- coding: utf-8 -*-
"""手柄映射：把任意 HID 手柄的摇杆/按键翻译成底盘的 (vx, vy, wz) 与控制指令。

做三件事：
  1. 纯函数 map_state()——不依赖 pygame，可以单独测试；
  2. PyGameReader——真正读设备，Windows / 树莓派 / macOS 都能用；
  3. Js0Reader / JsState——树莓派上直接读 /dev/input/js0，零依赖（仅标准库）。

默认映射（Xbox 布局，可在文件末尾改）：
    左摇杆 Y  → 前进/后退（推上是前进）
    左摇杆 X  → 左右横移
    右摇杆 X  → 原地转向
    扳机/肩键 → 速度档位
    A / 圈   → 急停
    B / ×    → 解除急停
    X / 方   → 切换“故障腿”（演示用时可选）
"""
from __future__ import annotations

import glob
import math
import os
import struct
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

DEAD = 0.12


def _clamp(v: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return lo if v < lo else (hi if v > hi else v)


def _shape(v: float, dead: float = DEAD) -> float:
    """死区 + 指数曲线（指数 1.6）：小幅度更细腻，大幅度给满。"""
    if abs(v) < dead:
        return 0.0
    s = (abs(v) - dead) / (1.0 - dead)
    return math.copysign(s ** 1.6, v)


@dataclass
class PadState:
    vx: float = 0.0
    vy: float = 0.0
    wz: float = 0.0
    speed_gear: float = 1.0
    estop: bool = False
    request: str = ""          # 一次性动作：clear_faults / reset 等

    def payload(self) -> Dict:
        d = {"vx": round(self.vx, 3), "vy": round(self.vy, 3), "wz": round(self.wz, 3)}
        if self.estop:
            d["estop"] = True
        if self.request:
            d["request"] = self.request
        return d

    @property
    def active(self) -> bool:
        return abs(self.vx) + abs(self.vy) + abs(self.wz) > 1e-3


def map_state(axes: Sequence[float], buttons: Sequence[int],
              max_vx: float = 0.09, max_vy: float = 0.05, max_wz: float = 0.55,
              prev_estop: bool = False,
              latched_estop: Optional[bool] = None) -> PadState:
    """axes: [-1,1] 列表；buttons: 0/1 列表。索引按 Xbox 标准布局。

    左摇杆 (0=x, 1=y，上推为 -1)、右摇杆 (2=x, 3=y)。
    按键：0=A 1=B 2=X 3=Y（Xbox）；A=急停，B=解除，X=恢复故障腿。

    `latched_estop` 是**机器人侧**的急停锁存状态（优先使用）；没传时退回旧行为
    `prev_estop`（上一帧 A 键），仅为兼容旧调用，手柄桥必须传真实锁存值。
    """
    ax = list(axes) + [0.0] * 8
    bt = list(buttons) + [0] * 16

    # 左摇杆：y 轴推上为 -1，转成“前进为正”
    fwd = _shape(-ax[1])
    side = _shape(ax[0])
    turn = _shape(ax[2])

    st = PadState()
    st.vx = _clamp(fwd) * max_vx
    st.vy = _clamp(side) * max_vy * 0.8     # 横移慢一点
    st.wz = _clamp(turn) * max_wz
    st.speed_gear = 1.0

    if bt[0]:
        st.estop = True
        st.vx = st.vy = st.wz = 0.0
    elif bt[1] and (prev_estop if latched_estop is None else latched_estop):
        st.request = "clear_estop"
    elif bt[2]:
        st.request = "clear_faults"
    return st


class PyGameReader:
    """读真实手柄。没有设备时 available=False，调用方走键盘/网页兜底。"""

    def __init__(self, index: int = 0):
        self.available = False
        self.name = ""
        self.index = index
        self._pygame = None
        try:
            import os

            os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
            import pygame

            pygame.init()
            pygame.joystick.init()
            if pygame.joystick.get_count() > index:
                self._pygame = pygame
                self._js = pygame.joystick.Joystick(index)
                self._js.init()
                self.name = self._js.get_name()
                self.available = True
        except Exception:
            self.available = False

    @staticmethod
    def list_devices() -> List[Tuple[int, str]]:
        try:
            import pygame

            pygame.init()
            pygame.joystick.init()
            out = []
            for i in range(pygame.joystick.get_count()):
                js = pygame.joystick.Joystick(i)
                js.init()
                out.append((i, js.get_name()))
            return out
        except Exception:
            return []

    def read(self) -> Optional[Tuple[List[float], List[int]]]:
        if not self.available:
            return None
        self._pygame.event.pump()
        axes = [self._js.get_axis(i) for i in range(self._js.get_numaxes())]
        btns = [self._js.get_button(i) for i in range(self._js.get_numbuttons())]
        return axes, btns

    def close(self) -> None:
        try:
            if self._pygame:
                self._pygame.joystick.quit()
                self._pygame.quit()
        except Exception:
            pass


# ---------------------------------------------------------------- Linux js0（零依赖）
# Linux joystick API：/dev/input/js* 每次读出 8 字节 js_event：
#   __u32 time; __s16 value; __u8 type; __u8 number;
# type: 0x01=按键 0x02=摇杆轴，0x80 为初始化标志（开机时补发当前状态）。
JS_BUTTON = 0x01
JS_AXIS = 0x02
JS_INIT = 0x80
JS_EVENT = struct.Struct("<IhBB")

# xpad（Xbox 有线/2.4G）默认轴号 → 本文件 Xbox 约定（0=左X 1=左Y 2=右X 3=右Y）。
# js 轴号按 ABS 编码：0=ABS_X 1=ABS_Y 2=ABS_Z(LT) 3=ABS_RX 4=ABS_RY 5=ABS_RZ(RT)。
DEFAULT_JS_AXIS_MAP = {0: 0, 1: 1, 3: 2, 4: 3}


class JsState:
    """纯解析器：喂入 js_event 字节流，维护摇杆/按键状态。不碰设备，可单测。"""

    def __init__(self, axis_map: Optional[Dict[int, int]] = None):
        self.axis_map = dict(DEFAULT_JS_AXIS_MAP if axis_map is None else axis_map)
        self.raw_axes: Dict[int, float] = {}
        self.raw_buttons: Dict[int, int] = {}
        self._buf = b""

    def feed(self, data: bytes) -> int:
        """解析缓冲区里完整的 8 字节事件，返回消费的事件数；不足 8 字节的尾巴留到下次。"""
        self._buf += data
        n = 0
        while len(self._buf) >= JS_EVENT.size:
            _time, value, typ, number = JS_EVENT.unpack_from(self._buf, 0)
            self._buf = self._buf[JS_EVENT.size:]
            base = typ & ~JS_INIT
            if base == JS_AXIS:
                self.raw_axes[number] = _clamp(value / 32768.0)
            elif base == JS_BUTTON:
                self.raw_buttons[number] = 1 if value else 0
            n += 1
        return n

    def snapshot(self) -> Tuple[List[float], List[int]]:
        """重映射成 map_state() 需要的 Xbox 约定 (axes, buttons)。"""
        axes = [0.0] * 8
        for js_no, xbox_no in self.axis_map.items():
            if xbox_no < len(axes):
                axes[xbox_no] = self.raw_axes.get(js_no, 0.0)
        btns = [0] * 16
        for no, v in self.raw_buttons.items():
            if no < len(btns):
                btns[no] = v
        return axes, btns

    def raw_snapshot(self) -> Tuple[List[float], List[int]]:
        """原始 js 编号（供 --calibrate 确认轴号/键号）。"""
        na = max(self.raw_axes, default=-1) + 1
        nb = max(self.raw_buttons, default=-1) + 1
        return ([self.raw_axes.get(i, 0.0) for i in range(na)],
                [self.raw_buttons.get(i, 0) for i in range(nb)])


class Js0Reader:
    """直接读 /dev/input/js0，零依赖（仅标准库），用于树莓派。

    没有设备时 available=False。接口与 PyGameReader 一致：read() → (axes, buttons)。
    """

    def __init__(self, path: str = "/dev/input/js0",
                 axis_map: Optional[Dict[int, int]] = None):
        self.path = path
        self.name = path
        self.available = False
        self.state = JsState(axis_map)
        self._fd: Optional[int] = None
        try:
            self._fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
            self.available = True
        except OSError:
            self._fd = None

    @staticmethod
    def list_devices() -> List[Tuple[int, str]]:
        out = []
        for p in sorted(glob.glob("/dev/input/js*")):
            no = "".join(ch for ch in os.path.basename(p) if ch.isdigit())
            out.append((int(no) if no else 0, p))
        return out

    def _drain(self) -> None:
        if self._fd is None:
            return
        while True:
            try:
                chunk = os.read(self._fd, 256)
            except BlockingIOError:
                break
            except OSError:
                # 设备被拔掉/驱动异常：必须标记不可用。旧实现只 break，available
                # 仍为 True，read() 会继续返回冻结的旧摇杆值，上层按最后速度一直走。
                self.close()
                break
            if not chunk:
                break
            self.state.feed(chunk)

    def read(self) -> Optional[Tuple[List[float], List[int]]]:
        if not self.available:
            return None
        self._drain()
        return self.state.snapshot()

    def read_raw(self) -> Optional[Tuple[List[float], List[int]]]:
        if not self.available:
            return None
        self._drain()
        return self.state.raw_snapshot()

    def close(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None
            self.available = False
