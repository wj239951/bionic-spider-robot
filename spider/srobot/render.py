# -*- coding: utf-8 -*-
"""等距视图渲染（纯 Pillow，无 OpenGL 依赖）。

为什么自己画而不上 MuJoCo 渲染：一是评审笔记本上零依赖就能跑，二是它同时充当
“网页画面源”，MJPEG 推的就是这里出的帧；MuJoCo 只用于物理验证（本仓库未包含该模型文件）。
"""
from __future__ import annotations

import math
import os
from typing import Dict, List, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont

BG = (11, 18, 32)
GRID = (24, 36, 58)
GRID2 = (34, 50, 78)
BODY_TOP = (62, 104, 158)
BODY_SIDE = (38, 66, 104)
BODY_EDGE = (126, 176, 226)
STANCE = (245, 184, 66)
SWING = (79, 195, 247)
FAULT = (226, 90, 48)
JOINT = (220, 232, 245)
SUPPORT = (56, 161, 105)
COM = (255, 96, 96)
TEXT = (214, 226, 240)
DIM = (140, 160, 184)

_FONT_CACHE: Dict[int, ImageFont.FreeTypeFont] = {}
_FONT_PATHS = [
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def font(size: int) -> ImageFont.FreeTypeFont:
    if size in _FONT_CACHE:
        return _FONT_CACHE[size]
    f = None
    for p in _FONT_PATHS:
        if os.path.exists(p):
            try:
                f = ImageFont.truetype(p, size)
                break
            except Exception:
                continue
    if f is None:
        f = ImageFont.load_default()
    _FONT_CACHE[size] = f
    return f


def has_cjk() -> bool:
    try:
        f = font(12)
        return f.getbbox("腿")[2] > 0
    except Exception:
        return False


class Camera:
    def __init__(self, size=(760, 560), scale=980.0, follow=(0.0, 0.0)):
        self.w, self.h = size
        self.scale = scale
        self.cx = self.w * 0.5
        self.cy = self.h * 0.60
        self.follow = follow

    def project(self, p: Sequence[float]) -> Tuple[float, float]:
        x = p[0] - self.follow[0]
        y = p[1] - self.follow[1]
        z = p[2]
        sx = (x - y) * 0.8660254
        sy = (x + y) * 0.5 - z
        return (self.cx + sx * self.scale, self.cy + sy * self.scale)


def _alpha(draw_layer: Image.Image, color, alpha):
    return color + (alpha,)


def render(eng, robot, size=(760, 560), hud=True, title=None) -> Image.Image:
    """把 GaitEngine 的当前状态画成一帧。"""
    cam = Camera(size=size, follow=(eng.body[0], eng.body[1]))
    img = Image.new("RGB", (cam.w, cam.h), BG)
    d = ImageDraw.Draw(img)

    # ---- 地面网格 ----
    for i in range(-6, 7):
        for axis in (0, 1):
            step = 0.05 * i
            p0 = (step, -0.30, 0) if axis == 0 else (-0.30, step, 0)
            p1 = (step, 0.30, 0) if axis == 0 else (0.30, step, 0)
            a, b = cam.project(p0), cam.project(p1)
            d.line([a, b], fill=GRID2 if i == 0 else GRID, width=2 if i == 0 else 1)

    # ---- 影子 ----
    bx, by = eng.body[0], eng.body[1]
    shadow = []
    for ang in range(0, 360, 20):
        rr = 0.075
        shadow.append(cam.project((bx + rr * math.cos(math.radians(ang)),
                                   by + rr * math.sin(math.radians(ang)), 0.0)))
    d.polygon(shadow, fill=(18, 28, 46))

    # ---- 支撑多边形 ----
    hull = getattr(eng, "support_hull", [])
    if len(hull) >= 3:
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        dl = ImageDraw.Draw(layer)
        poly = [cam.project((p[0], p[1], 0.0)) for p in hull]
        dl.polygon(poly, fill=SUPPORT + (54,), outline=SUPPORT + (200,))
        dl.line(poly + [poly[0]], fill=SUPPORT + (200,), width=2)
        img = Image.alpha_composite(img.convert("RGBA"), layer).convert("RGB")
        d = ImageDraw.Draw(img)

    # ---- 腿：按 hip_y 排序，保证左右腿的遮挡关系稳定 ----
    order = sorted(robot.legs, key=lambda L: (L.hip_y))
    for leg in order:
        rt = eng.legs[leg.id]
        j = rt.joints
        hx, hy = leg.hip_x, leg.hip_y
        c, s = math.cos(eng.body[2]), math.sin(eng.body[2])
        hip_w = (bx + c * hx - s * hy, by + s * hx + c * hy, eng.body_z)
        psi = leg.phi + j.theta1
        # 股节
        knee = (hip_w[0] + leg.a * math.cos(j.theta2) * math.cos(psi),
                hip_w[1] + leg.a * math.cos(j.theta2) * math.sin(psi),
                hip_w[2] - leg.a * math.sin(j.theta2))
        # 胫节
        beta2 = j.theta2 + j.delta
        foot = (knee[0] + leg.b * math.cos(beta2) * math.cos(psi),
                knee[1] + leg.b * math.cos(beta2) * math.sin(psi),
                knee[2] - leg.b * math.sin(beta2))

        col = FAULT if rt.state == "fault" else (STANCE if rt.state == "stance" else SWING)
        w = 6 if rt.state == "stance" else (6 if rt.state == "fault" else 5)
        ph, pk, pf = cam.project(hip_w), cam.project(knee), cam.project(foot)
        d.line([ph, pk], fill=col, width=w)
        d.line([pk, pf], fill=col, width=max(3, w - 1))
        d.ellipse([pk[0] - 4, pk[1] - 4, pk[0] + 4, pk[1] + 4], fill=col)
        r = 6 if rt.state != "fault" else 5
        d.ellipse([pf[0] - r, pf[1] - r, pf[0] + r, pf[1] + r],
                  fill=col if rt.state != "fault" else FAULT,
                  outline=(16, 22, 34), width=2)
        if rt.state == "fault":
            d.line([pf[0] - 7, pf[1] - 7, pf[0] + 7, pf[1] + 7], fill=(255, 255, 255), width=2)
            d.line([pf[0] - 7, pf[1] + 7, pf[0] + 7, pf[1] - 7], fill=(255, 255, 255), width=2)

    # ---- 机身 ----
    hl, hw = robot.body_half_length, robot.body_half_width
    body_pts = [(-hl + 0.02, -hw), (hl - 0.03, -hw * 0.92), (hl, -hw * 0.45),
                (hl, hw * 0.45), (hl - 0.03, hw * 0.92), (-hl + 0.02, hw),
                (-hl, hw * 0.55), (-hl, -hw * 0.55)]
    c, s = math.cos(eng.body[2]), math.sin(eng.body[2])
    top = []
    for (px, py) in body_pts:
        wx = bx + c * px - s * py
        wy = by + s * px + c * py
        top.append(cam.project((wx, wy, eng.body_z)))
    # 侧面（厚度）
    th = 0.012
    side = []
    for (px, py) in body_pts:
        wx = bx + c * px - s * py
        wy = by + s * px + c * py
        side.append(cam.project((wx, wy, eng.body_z - th)))
    d.polygon(side, fill=BODY_SIDE)
    d.polygon(top, fill=BODY_TOP, outline=BODY_EDGE)
    # 顶面细节：电池与主控
    for (ox, oy, w2, h2, col) in ((-0.055, 0.0, 0.06, 0.045, (44, 62, 88)),
                                  (0.045, 0.0, 0.035, 0.038, (70, 92, 120))):
        quad = []
        for (px, py) in ((ox - w2 / 2, oy - h2 / 2), (ox + w2 / 2, oy - h2 / 2),
                         (ox + w2 / 2, oy + h2 / 2), (ox - w2 / 2, oy + h2 / 2)):
            wx = bx + c * px - s * py
            wy = by + s * px + c * py
            quad.append(cam.project((wx, wy, eng.body_z + 0.001)))
        d.polygon(quad, fill=col, outline=(110, 140, 175))

    # ---- 重心 ----
    com = getattr(eng, "com", (bx, by))
    pc = cam.project((com[0], com[1], 0.004))
    d.ellipse([pc[0] - 7, pc[1] - 7, pc[0] + 7, pc[1] + 7], outline=COM, width=3)
    d.line([pc[0] - 12, pc[1], pc[0] + 12, pc[1]], fill=COM, width=1)
    d.line([pc[0], pc[1] - 12, pc[0], pc[1] + 12], fill=COM, width=1)

    if hud:
        img = _draw_hud(img, eng, robot, title)
    return img


def _draw_hud(img: Image.Image, eng, robot, title=None) -> Image.Image:
    d = ImageDraw.Draw(img)
    f14 = font(14)
    f16 = font(16)
    f20 = font(20)
    cjk = has_cjk()

    def tx(s):
        return s

    # 左上标题
    d.text((14, 12), title or ("八足蜘蛛机器人 · 仿真" if cjk else "Octopod Simulator"),
           font=f20, fill=TEXT)
    d.text((14, 40), tx("MuJoCo-free kinematic sim · 8 legs / 16 servos" if not cjk
                        else "纯运动学仿真 · 8 腿 16 舵机"), font=f14, fill=DIM)

    # 右上状态
    x0 = img.size[0] - 250
    y = 12
    mode = {"tetrapod": "交替四足" if cjk else "TETRAPOD",
            "wave": "波状（降级）" if cjk else "WAVE (degraded)",
            "protect": "保护姿态" if cjk else "PROTECT (defensive)"}.get(eng.mode, eng.mode)
    rows = [
        ("模式", mode),
        ("速度", "%.3f m/s" % eng.speed),
        ("机身高度", "%.1f mm" % (eng.body_z * 1000)),
        ("支撑裕度", "%.1f mm" % (eng.margin * 1000)),
        ("占空比", "%.2f" % eng.duty),
    ]
    for k, v in rows:
        d.text((x0, y), ("%s  %s" % (k, v)) if cjk else ("%s: %s" % (k, v)),
               font=f14, fill=TEXT if k != "支撑裕度" else
               ((96, 220, 140) if eng.margin > 0.01 else COM))
        y += 22
    if eng.estop:
        d.rectangle([x0 - 8, y + 4, img.size[0] - 8, y + 34], fill=(140, 30, 30))
        d.text((x0, y + 10), "急停 / E-STOP", font=f16, fill=(255, 235, 235))

    # 左下：腿状态条
    bx0, by0 = 14, img.size[1] - 96
    d.text((bx0, by0 - 22), "腿部状态" if cjk else "LEGS", font=f14, fill=DIM)
    for i, leg in enumerate(robot.legs):
        rt = eng.legs[leg.id]
        col = FAULT if rt.state == "fault" else (STANCE if rt.state == "stance" else SWING)
        x = bx0 + i * 44
        d.rectangle([x, by0, x + 36, by0 + 26], fill=(20, 30, 48), outline=col, width=2)
        d.text((x + 8, by0 + 4), leg.id, font=f14, fill=col)

    # 右下：相位指示
    px0, py0, pw = 14, img.size[1] - 40, img.size[0] - 28
    d.rectangle([px0, py0, px0 + pw, py0 + 12], fill=(20, 30, 48), outline=(40, 56, 80))
    for k in (0.0, 0.5):
        x = px0 + int(pw * ((k) % 1.0))
        d.line([x, py0, x, py0 + 12], fill=(70, 90, 120))
    x = px0 + int(pw * eng.phase)
    d.rectangle([x - 2, py0 - 3, x + 2, py0 + 15], fill=(120, 190, 255))
    d.text((px0, py0 - 22), "相位" if cjk else "PHASE", font=f14, fill=DIM)
    return img

# ---------------------------------------------------------------- 感知叠加
_BOX_COLORS = {"red": (255, 86, 86), "blue": (86, 156, 255), "green": (86, 220, 140),
               "yellow": (250, 210, 90), "": (120, 200, 255)}


def overlay_detections(img, dets, show_center=True):
    """在相机画面上叠检测框与类别/颜色/置信度。"""
    out = img.copy()
    d = ImageDraw.Draw(out)
    f = font(13)
    f2 = font(11)
    W, H = out.size
    if show_center:
        d.line([(W // 2, H - 14), (W // 2, H)], fill=(120, 200, 255), width=2)
        d.line([(W // 2 - 6, H - 8), (W // 2 + 6, H - 8)], fill=(120, 200, 255), width=2)
    for det in dets:
        x1, y1, x2, y2 = det.box
        col = _BOX_COLORS.get(det.color, (120, 200, 255))
        d.rectangle([x1, y1, x2, y2], outline=col, width=2)
        label = "%s %s %.0f%%" % (det.cls_name, det.color, det.conf * 100)
        tw = d.textlength(label, font=f2)
        ty = max(0, y1 - 18)
        d.rectangle([x1, ty, x1 + tw + 8, ty + 17], fill=(10, 16, 26))
        d.text((x1 + 4, ty + 1), label, font=f2, fill=col)
    # 角标
    d.rectangle([0, 0, 118, 22], fill=(10, 16, 26))
    d.text((8, 3), "CAMERA %dx%d" % (W, H), font=f2, fill=(150, 180, 210))
    return out
