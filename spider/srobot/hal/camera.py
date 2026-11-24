# -*- coding: utf-8 -*-
"""相机抽象：仿真相机与真实 USB 相机共用同一接口。

仿真相机不是“假数据”——它按针孔模型把世界里的物体投影成图像，
检测器拿到的是真正的像素阵列，颜色阈值、连通域、测距全部照常工作。
换成真机时只需要把 SyntheticCamera 换成 UsbCamera，上层一行不用改。
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFilter

from ..log import get_logger

_log = get_logger("camera")


@dataclass
class CameraParams:
    width: int = 480
    height: int = 320
    fx: float = 330.0
    fy: float = 330.0
    cx: float = 240.0
    cy: float = 160.0
    mount_height: float = 0.085     # 相机离地高度
    pitch_deg: float = -6.0         # 下俯为正；默认 -6 = 略上仰（便于看人）
    fov_h_deg: float = 62.0

    @staticmethod
    def from_dict(d: Dict) -> "CameraParams":
        c = (d or {}).get("camera", d or {})
        return CameraParams(**{k: v for k, v in c.items() if k in CameraParams.__dataclass_fields__})


@dataclass
class SceneObject:
    kind: str
    color: str
    x: float
    y: float
    height: float = 0.24
    width: float = 0.065


class CameraBase:
    name = "base"
    params: CameraParams

    def read(self) -> Optional[Image.Image]:
        raise NotImplementedError

    def close(self) -> None:
        pass


class SyntheticCamera(CameraBase):
    """按世界坐标投影出第一人称画面（地面、物体、及轻微噪声）。"""

    name = "synthetic"

    def __init__(self, params: CameraParams, objects: Sequence[SceneObject],
                 pose_fn: Callable[[], Tuple[float, float, float]]):
        self.params = params
        self.objects = list(objects)
        self.pose_fn = pose_fn
        self._t = 0.0

    # 世界点 → 相机坐标（forward, left, down）
    def _to_cam(self, p: Sequence[float], pose: Tuple[float, float, float]):
        x, y, yaw = pose
        dx, dy, dz = p[0] - x, p[1] - y, p[2] - self.params.mount_height
        c, s = math.cos(yaw), math.sin(yaw)
        x1 = c * dx + s * dy          # 前向分量
        y1 = -s * dx + c * dy         # 左向分量
        th = math.radians(self.params.pitch_deg)
        depth = x1 * math.cos(th) - dz * math.sin(th)
        if depth <= 1e-3:
            return None
        vdown = -x1 * math.sin(th) - dz * math.cos(th)
        return (y1, vdown, depth)

    def project(self, p: Sequence[float], pose: Tuple[float, float, float]) -> Optional[Tuple[float, float, float]]:
        c = self._to_cam(p, pose)
        if c is None:
            return None
        y_left, v_down, depth = c
        # 世界 +y 是左，像平面右对应 −y，因此取负号
        u = self.params.cx - self.params.fx * y_left / depth
        v = self.params.cy + self.params.fy * v_down / depth
        return (u, v, depth)

    def render(self) -> Image.Image:
        p = self.params
        W, H = p.width, p.height
        pose = self.pose_fn()
        img = Image.new("RGB", (W, H), (30, 34, 40))
        d = ImageDraw.Draw(img)

        # 地平线（相机俯角决定）
        horizon = p.cy - p.fy * math.tan(math.radians(p.pitch_deg))
        d.rectangle([0, 0, W, horizon], fill=(58, 68, 82))
        d.rectangle([0, horizon, W, H], fill=(96, 98, 96))
        for i in range(1, 14):
            yy = horizon + (H - horizon) * (i / 14.0) ** 1.9
            d.line([(0, yy), (W, yy)], fill=(88, 90, 88))

        # 地砖竖线（简单透视）
        for k in range(-6, 7):
            x0 = W / 2 + k * 90
            d.line([(x0, horizon), (W / 2 + k * 260, H)], fill=(86, 88, 86))

        objs = sorted(self.objects, key=lambda o: (o.x - pose[0]) ** 2 + (o.y - pose[1]) ** 2, reverse=True)
        for ob in objs:
            base = self.project((ob.x, ob.y, 0.0), pose)
            top = self.project((ob.x, ob.y, ob.height), pose)
            if base is None or top is None:
                continue
            u, v, depth = base
            ut, vt, _ = top
            half = max(2.0, p.fx * (ob.width / 2) / max(depth, 0.05))
            if depth < 0.15 or depth > 6.0:
                continue
            col = {"red": (186, 46, 40), "blue": (48, 84, 170), "green": (52, 140, 78),
                   "yellow": (200, 170, 40), "white": (196, 196, 190)}.get(ob.color, (120, 120, 120))
            # 投影成梯形，近大远小
            quad = [(u - half, v), (u + half, v), (ut + half * 0.86, vt), (ut - half * 0.86, vt)]
            d.polygon(quad, fill=col, outline=(max(0, col[0] - 40), max(0, col[1] - 40), max(0, col[2] - 40)))
            # 瓶盖与高光
            d.rectangle([u - half * 0.4, vt - max(2, (v - vt) * 0.08),
                         u + half * 0.4, vt], fill=(60, 60, 60))
            d.line([(u - half * 0.45, vt + (v - vt) * 0.25), (u - half * 0.45, v - 2)],
                   fill=(min(255, col[0] + 60), min(255, col[1] + 60), min(255, col[2] + 60)), width=2)
            # 影子
            d.ellipse([u - half * 1.2, v - 3, u + half * 1.2, v + 5], fill=(78, 80, 78))

        # 轻微噪声，避免阈值检测“过于干净”
        self._t += 1
        if self._t % 2 == 0:
            img = img.filter(ImageFilter.GaussianBlur(0.4))
        return img

    # 统一取帧接口：上层只依赖 read()；render 保留为旧名，避免破坏已有调用
    read = render


class UsbCamera(CameraBase):
    """真实 USB 摄像头（需要 opencv-python）。"""

    name = "usb"

    def __init__(self, params: CameraParams, index: int = 0):
        import cv2  # type: ignore

        self._cv2 = cv2
        self.params = params
        self.cap = cv2.VideoCapture(index)
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, params.width)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, params.height)
        if not self.cap.isOpened():
            raise RuntimeError("摄像头打开失败")

    def read(self) -> Optional[Image.Image]:
        ok, frame = self.cap.read()
        if not ok:
            return None
        rgb = self._cv2.cvtColor(frame, self._cv2.COLOR_BGR2RGB)
        return Image.fromarray(rgb)

    def close(self) -> None:
        try:
            self.cap.release()
        except Exception as exc:
            # 释放失败会让下次打开报“设备忙”，必须留痕
            _log.warning("USB 相机 release 失败：%s", exc)


class CsiCamera(CameraBase):
    """树莓派 CSI 排线相机（OV5647 / IMX219 / IMX477 等），走 picamera2。

    为什么单独写：CSI 相机**不能**用 cv2.VideoCapture 打开，必须走 libcamera /
    picamera2（或者在 Bookworm 上用 libcamerify 兼容层）。没有这个类，买回来的
    排线相机插上也读不到。

    Pi 5 注意：两个 CSI 口都是 **22 针 0.5 mm** 窄排线（不是 Pi 4 的 15 针宽排线），
    老款 15 针模块需要一根 15→22 的转接排线。camera_num=0/1 对应 cam0/cam1。
    """

    name = "csi"

    def __init__(self, params: CameraParams, index: int = 0, warmup: int = 3,
                 af: bool = True):
        from picamera2 import Picamera2  # type: ignore

        self.params = params
        self.af = bool(af)
        self._picam = Picamera2(camera_num=int(index))
        conf = self._picam.create_preview_configuration(
            main={"size": (int(params.width), int(params.height)), "format": "RGB888"})
        self._picam.configure(conf)
        self._picam.start()
        if self.af:                      # Camera Module 3 支持连续自动对焦
            try:
                self._picam.set_controls({"AfMode": 2, "AfSpeed": 1})   # 2=Continuous
            except Exception:
                pass                     # 定焦模块（IMX219/OV5647）会忽略
        for _ in range(max(0, int(warmup))):      # 丢掉前几帧：自动曝光还在收敛
            try:
                self._picam.capture_array()
            except Exception:
                break

    def read(self) -> Optional[Image.Image]:
        arr = self._picam.capture_array()          # RGB888 → 已经是 RGB 顺序
        return Image.fromarray(arr)

    def close(self) -> None:
        try:
            self._picam.stop()
            self._picam.close()
        except Exception as exc:
            _log.warning("CSI 相机关闭失败：%s", exc)


def make_camera(cfg: Dict, objects: Sequence[SceneObject], pose_fn) -> CameraBase:
    c = (cfg or {}).get("camera", cfg or {})
    params = CameraParams.from_dict(cfg)
    src = (c or {}).get("source", "synthetic")
    if src == "usb":
        try:
            return UsbCamera(params, int((c or {}).get("index", 0)))
        except Exception as exc:
            # 退回合成相机必须留痕：否则“改了 source 却没生效”极难发现
            _log.warning("USB 相机打开失败（index=%s）：%s，已退回合成相机",
                         (c or {}).get("index", 0), exc)
    elif src == "csi":
        try:
            return CsiCamera(params, int((c or {}).get("index", 0)),
                             int((c or {}).get("warmup", 3)),
                             af=bool((c or {}).get("af", True)))
        except Exception as exc:
            _log.warning("CSI 相机打开失败（index=%s）：%s，已退回合成相机",
                         (c or {}).get("index", 0), exc)
    return SyntheticCamera(params, objects, pose_fn)
