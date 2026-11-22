# -*- coding: utf-8 -*-
"""生成结构图：装配总图（等距）+ 俯视尺寸图 + 单腿几何图。

数据全部来自真实零件网格与 srobot 的运动学，改参数重跑即可同步更新。
"""
from __future__ import annotations

import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "spider"))

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from build_cad import build_parts  # noqa: E402
from srobot import config, legs  # noqa: E402

OUT = os.path.join(HERE, "..", "figures")
os.makedirs(OUT, exist_ok=True)

NAVY = (31, 58, 95)
INK = (28, 34, 44)
GREY = (105, 115, 130)
ACCENT = (79, 168, 224)
WARN = (196, 106, 38)
GOOD = (46, 130, 88)
SOFT = (222, 230, 240)
PLATE_W, PLATE_H, PLATE_T = 190.0, 100.0, 4.0


def font(size):
    for p in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf"):
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def norm(v):
    n = math.sqrt(sum(c * c for c in v)) or 1.0
    return tuple(c / n for c in v)


def cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def place(tris, origin, ex, ey, ez):
    o = origin
    out = []
    for tri in tris:
        pts = []
        for p in tri:
            pts.append((o[0] + ex[0] * p[0] + ey[0] * p[1] + ez[0] * p[2],
                        o[1] + ex[1] * p[0] + ey[1] * p[1] + ez[1] * p[2],
                        o[2] + ex[2] * p[0] + ey[2] * p[1] + ez[2] * p[2]))
        out.append(tuple(pts))
    return out


# ---------------------------------------------------------------- 装配
def build_assembly():
    rc = config.load(os.path.join(HERE, "..", "..", "spider", "configs", "robot.yaml"))
    robot = legs.build_robot(rc)
    parts = {p.name: p.tris for p in build_parts()}
    stand = robot.stand_height * 1000.0

    tris = []
    for tri in parts["base_plate"]:
        tris.append(tuple((p[0], p[1], p[2] + stand) for p in tri))

    marks = {}
    for leg in robot.legs:
        phi = leg.phi
        dirh = (math.cos(phi), math.sin(phi), 0.0)
        perp = (-math.sin(phi), math.cos(phi), 0.0)
        hip = (leg.hip_x * 1000.0, leg.hip_y * 1000.0, stand)

        r0 = robot.nominal_radius() * 1000.0
        L = math.hypot(r0, stand)
        delta = leg.delta_for_len(L / 1000.0)
        th2 = math.atan2(stand, r0) - leg.alpha(delta)

        o_ad = (hip[0] - dirh[0] * 17, hip[1] - dirh[1] * 17, hip[2] - 2)
        tris += place(parts["horn_adapter"], o_ad, dirh, perp, (0.0, 0.0, 1.0))

        ex_f = (math.cos(th2) * dirh[0], math.cos(th2) * dirh[1], -math.sin(th2))
        ez_f = norm(cross(ex_f, perp))
        knee = tuple(hip[i] + ex_f[i] * 70.0 for i in range(3))
        tris += place(parts["femur"], tuple(hip[i] + ex_f[i] * 35.0 for i in range(3)), ex_f, perp, ez_f)

        ang2 = th2 + delta
        ex_t = (math.cos(ang2) * dirh[0], math.cos(ang2) * dirh[1], -math.sin(ang2))
        ez_t = norm(cross(ex_t, perp))
        foot = tuple(knee[i] + ex_t[i] * 70.0 for i in range(3))
        tris += place(parts["tibia"], tuple(knee[i] + ex_t[i] * 35.0 for i in range(3)), ex_t, perp, ez_t)

        tris += place(parts["foot"], (foot[0], foot[1], foot[2] - 2.5), dirh, perp, (0.0, 0.0, 1.0))

        if leg.id == "L1":
            marks = {"hip": (hip[0], hip[1], hip[2] + 7), "knee": knee, "foot": foot,
                     "adapter": (o_ad[0] + dirh[0] * 20, o_ad[1] + dirh[1] * 20, o_ad[2]),
                     "femur_mid": ((hip[0] + knee[0]) / 2, (hip[1] + knee[1]) / 2, (hip[2] + knee[2]) / 2),
                     "tibia_mid": ((knee[0] + foot[0]) / 2, (knee[1] + foot[1]) / 2, (knee[2] + foot[2]) / 2)}
    return tris, robot, stand, marks


def make_proj(tris, size, margin_top=88, margin=40):
    xs = [p[0] for t in tris for p in t]
    ys = [p[1] for t in tris for p in t]
    zs = [p[2] for t in tris for p in t]
    cx, cy, cz = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, (min(zs) + max(zs)) / 2
    us, vs = [], []
    for x in (min(xs), max(xs)):
        for y in (min(ys), max(ys)):
            for z in (min(zs), max(zs)):
                us.append(((x - cx) - (y - cy)) * 0.866)
                vs.append(((x - cx) + (y - cy)) * 0.5 - (z - cz))
    bw, bh = max(us) - min(us), max(vs) - min(vs)
    W, H = size
    scale = min((W - 2 * margin) / bw, (H - margin_top - margin) / bh)
    ox = W / 2 - (max(us) + min(us)) / 2 * scale
    oy = margin_top + (H - margin_top - margin) / 2 - (max(vs) + min(vs)) / 2 * scale

    def proj(p):
        x, y, z = p[0] - cx, p[1] - cy, p[2] - cz
        return (ox + (x - y) * 0.866 * scale, oy + ((x + y) * 0.5 - z) * scale)
    return proj


def render_iso(tris, marks, size=(1180, 820)):
    W, H = size
    proj = make_proj(tris, size)
    light = norm((0.35, -0.5, 0.85))
    img = Image.new("RGB", size, (248, 250, 253))
    d = ImageDraw.Draw(img)

    for i in range(-5, 6):
        gx = i * 50
        d.line([proj((gx, -280, 0)), proj((gx, 280, 0))], fill=(230, 235, 242))
        d.line([proj((-280, gx, 0)), proj((280, gx, 0))], fill=(230, 235, 242))

    order = sorted(range(len(tris)), key=lambda i: sum(sum(p) for p in tris[i]))
    for i in order:
        t = tris[i]
        n = norm(cross([t[1][k] - t[0][k] for k in range(3)], [t[2][k] - t[0][k] for k in range(3)]))
        if sum(n) <= 0.02:
            continue
        lam = max(0.0, sum(n[k] * light[k] for k in range(3)))
        col = tuple(int(c * (0.40 + 0.68 * lam)) for c in (74, 114, 164))
        d.polygon([proj(p) for p in t], fill=col, outline=col)

    # 标注：在一条腿上打序号，左侧图例说明，避免引线互相穿插
    f13, f15 = font(13), font(15)
    items = [("1", "髋：偏航 θ1 + 俯仰 θ2（2 舵机）", marks.get("hip")),
             ("2", "舵盘转接 44×24（4×M2.5）", marks.get("adapter")),
             ("3", "股节 84，轴孔距 70", marks.get("femur_mid")),
             ("4", "胫节 84，轴孔距 70（被动膝）", marks.get("tibia_mid")),
             ("5", "足端 26×18（贴硅胶）", marks.get("foot"))]
    for num, text, pt in items:
        if pt is None:
            continue
        px, py = proj(pt)
        d.ellipse([px - 11, py - 11, px + 11, py + 11], fill=(255, 255, 255), outline=WARN, width=2)
        bb = d.textbbox((0, 0), num, font=f13)
        d.text((px - (bb[2] - bb[0]) / 2, py - (bb[3] - bb[1]) / 2 - 1), num, font=f13, fill=WARN)

    lx, ly = 26, 96
    d.rectangle([lx - 10, ly - 12, lx + 340, ly + 5 * 24 + 6], fill=(255, 255, 255), outline=SOFT)
    for i, (num, text, pt) in enumerate(items):
        yy = ly + i * 24
        d.ellipse([lx, yy, lx + 17, yy + 17], outline=WARN, width=2)
        bb = d.textbbox((0, 0), num, font=font(12))
        d.text((lx + 8 - (bb[2] - bb[0]) / 2, yy + 2), num, font=font(12), fill=WARN)
        d.text((lx + 26, yy + 1), text, font=f13, fill=INK)

    # 顶部标题与参数
    d.text((26, 20), "图 1　装配总图（等距视图）", font=font(22), fill=NAVY)
    d.text((26, 52), "底盘 190×100×4　站立高 95　足端半径 80　8 腿 × 2 舵机 = 16 路",
           font=f13, fill=GREY)
    # 右下角信息块
    lines = ["零件：35 件 / 约 272 g",
             "底盘 1　大腿 8　小腿 8",
             "舵盘转接 8　足端 8",
             "卷线支架 1　电控托盘 1"]
    bx, by = W - 250, H - 118
    d.rectangle([bx - 12, by - 10, W - 20, H - 20], fill=(255, 255, 255), outline=SOFT)
    for i, s in enumerate(lines):
        d.text((bx, by + i * 21), s, font=font(12), fill=GREY if i else NAVY)
    return img


# ---------------------------------------------------------------- 俯视
def render_top(robot, size=(1200, 820)):
    W, H = size
    img = Image.new("RGB", size, (255, 255, 255))
    d = ImageDraw.Draw(img)
    f12, f14, f22 = font(12), font(14), font(22)

    r0 = robot.nominal_radius() * 1000
    S = 2.15
    cx, cy = W * 0.46, H * 0.52

    def P(x, y):
        return (cx + x * S, cy - y * S)

    # 站立足端圆
    for leg in robot.legs:
        px, py = P(leg.hip_x * 1000, leg.hip_y * 1000)
        d.ellipse([px - r0 * S, py - r0 * S, px + r0 * S, py + r0 * S], outline=(232, 237, 244))
    # 底盘
    d.rectangle([P(-PLATE_W / 2, PLATE_H / 2), P(PLATE_W / 2, -PLATE_H / 2)],
                fill=(234, 241, 250), outline=NAVY, width=3)
    # 腿
    for leg in robot.legs:
        hx, hy = leg.hip_x * 1000, leg.hip_y * 1000
        fx, fy = hx + r0 * math.cos(leg.phi), hy + r0 * math.sin(leg.phi)
        d.line([P(hx, hy), P(fx, fy)], fill=(160, 180, 205), width=3)
        px, py = P(fx, fy)
        d.ellipse([px - 9, py - 9, px + 9, py + 9], fill=ACCENT)
        px, py = P(hx, hy)
        d.ellipse([px - 4, py - 4, px + 4, py + 4], fill=NAVY)
        # 编号放在腿的外侧末端
        d.text((P(fx, fy)[0] - 9, P(fx, fy)[1] - 26), leg.id, font=f12, fill=NAVY)

    # 尺寸：长
    yb = cy + (PLATE_H / 2) * S + 44
    d.line([cx - PLATE_W / 2 * S, yb, cx + PLATE_W / 2 * S, yb], fill=INK)
    for x in (-PLATE_W / 2, PLATE_W / 2):
        d.line([cx + x * S, yb - 6, cx + x * S, yb + 6], fill=INK)
    d.text((cx - 14, yb + 6), "%.0f" % PLATE_W, font=f14, fill=INK)
    # 尺寸：宽
    xr = cx + PLATE_W / 2 * S + 52
    d.line([xr, cy - PLATE_H / 2 * S, xr, cy + PLATE_H / 2 * S], fill=INK)
    for y in (-PLATE_H / 2, PLATE_H / 2):
        d.line([xr - 6, cy - y * S, xr + 6, cy - y * S], fill=INK)
    d.text((xr + 8, cy - 8), "%.0f" % PLATE_H, font=f14, fill=INK)
    # 半径标注（只标一条腿）
    leg = robot.legs[0]
    hx, hy = leg.hip_x * 1000, leg.hip_y * 1000
    fx, fy = hx + r0 * math.cos(leg.phi), hy + r0 * math.sin(leg.phi)
    mx, my = P((hx + fx) / 2, (hy + fy) / 2)
    d.line([mx, my, mx + 26, my - 34], fill=GOOD)
    d.text((mx + 30, my - 44), "站立半径 %.0f" % r0, font=f12, fill=GOOD)

    d.text((26, 20), "图 2　俯视尺寸图（单位 mm）", font=f22, fill=NAVY)
    d.text((26, 54), "底盘 190×100；髋位坐标见下表；浅色圆为站立时足端所在位置",
           font=f12, fill=GREY)

    # 髋位坐标表
    rows = [(l.id, "%.0f" % (l.hip_x * 1000), "%.0f" % (l.hip_y * 1000),
             "%.0f" % math.degrees(l.phi)) for l in robot.legs]
    tx, ty = 26, 96
    d.text((tx, ty), "腿位    x      y     φ(°)", font=font(12), fill=NAVY)
    for i, r in enumerate(rows):
        d.text((tx, ty + 20 + i * 17), "%-5s %5s  %5s   %4s" % r, font=font(11), fill=GREY)
    return img


# ---------------------------------------------------------------- 单腿
def render_leg(robot, stand, size=(1100, 640)):
    W, H = size
    img = Image.new("RGB", size, (255, 255, 255))
    d = ImageDraw.Draw(img)
    f12, f14, f22 = font(12), font(14), font(22)

    leg = robot.legs[0]
    a, b = leg.a * 1000, leg.b * 1000
    r0 = robot.nominal_radius() * 1000
    dz = stand
    L = math.hypot(r0, dz)
    delta = leg.delta_for_len(L / 1000.0)
    th2 = math.atan2(dz, r0) - leg.alpha(delta)

    S = 4.2
    ox, oy = 300, 128

    def P(r, z):
        return (ox + r * S, oy + z * S)

    hip = P(0, 0)
    knee = P(a * math.cos(th2), a * math.sin(th2))
    foot = P(a * math.cos(th2) + b * math.cos(th2 + delta),
             a * math.sin(th2) + b * math.sin(th2 + delta))

    d.line([P(-50, dz), P(r0 + 70, dz)], fill=(205, 210, 218), width=2)
    d.text((P(r0 + 30, dz)[0] - 20, P(r0 + 30, dz)[1] + 8), "地面", font=f12, fill=GREY)

    # 杆件（带箭头感的粗线）
    d.line([hip, knee], fill=NAVY, width=11)
    d.line([knee, foot], fill=(76, 116, 166), width=9)
    for p, c in ((hip, WARN), (knee, GOOD), (foot, ACCENT)):
        d.ellipse([p[0] - 9, p[1] - 9, p[0] + 9, p[1] + 9], fill=c)

    # 参考线
    d.line([hip, (hip[0], foot[1])], fill=(224, 229, 236), width=1)
    d.line([(hip[0], foot[1]), foot], fill=(224, 229, 236), width=1)

    # h 与 r0 尺寸
    d.line([hip[0] - 40, hip[1], hip[0] - 40, foot[1]], fill=INK)
    for yy in (hip[1], foot[1]):
        d.line([hip[0] - 46, yy, hip[0] - 34, yy], fill=INK)
    d.text((hip[0] - 96, (hip[1] + foot[1]) / 2 - 8), "h=%.0f" % dz, font=f14, fill=INK)

    yb = foot[1] + 34
    d.line([hip[0], yb, foot[0], yb], fill=INK)
    for xx in (hip[0], foot[0]):
        d.line([xx, yb - 6, xx, yb + 6], fill=INK)
    d.text(((hip[0] + foot[0]) / 2 - 18, yb + 6), "r0=%.0f" % r0, font=f14, fill=INK)

    # 角度
    d.arc([hip[0] - 78, hip[1] - 78, hip[0] + 78, hip[1] + 78], 0, math.degrees(th2),
          fill=WARN, width=2)
    d.text((hip[0] + 84, hip[1] + 6), "θ2=%.0f°" % math.degrees(th2), font=f14, fill=WARN)
    d.arc([knee[0] - 54, knee[1] - 54, knee[0] + 54, knee[1] + 54],
          math.degrees(th2), math.degrees(th2) + math.degrees(delta), fill=GOOD, width=2)
    d.text((knee[0] + 16, knee[1] - 44), "δ=%.0f°" % math.degrees(delta), font=f14, fill=GOOD)

    # 杆长标注（平行偏移）
    def offset(p0, p1, off):
        dx, dy = p1[0] - p0[0], p1[1] - p0[1]
        L2 = math.hypot(dx, dy) or 1
        nx, ny = -dy / L2, dx / L2
        return (p0[0] + nx * off, p0[1] + ny * off), (p1[0] + nx * off, p1[1] + ny * off)

    p0, p1 = offset(hip, knee, 26)
    d.line([p0, p1], fill=NAVY, width=1)
    d.text(((p0[0] + p1[0]) / 2 - 34, (p0[1] + p1[1]) / 2 - 22), "a=%.0f" % a, font=f14, fill=NAVY)
    p0, p1 = offset(knee, foot, -26)
    d.line([p0, p1], fill=(76, 116, 166), width=1)
    d.text(((p0[0] + p1[0]) / 2 + 6, (p0[1] + p1[1]) / 2), "b=%.0f" % b, font=f14, fill=(76, 116, 166))

    d.text((26, 20), "图 3　单腿几何（单位 mm，站立姿态）", font=f22, fill=NAVY)
    d.text((26, 54),
           "等效腿长 L=√(a²+b²+2ab·cosδ)=%.1f mm；两个主动角 θ1（偏航）/ θ2（俯仰）由逆解给出，膝角 δ 被动"
           % (leg.eff_len(delta) * 1000), font=f12, fill=GREY)
    return img


if __name__ == "__main__":
    tris, robot, stand, marks = build_assembly()
    render_iso(tris, marks).save(os.path.join(OUT, "结构-装配总图.png"))
    render_top(robot).save(os.path.join(OUT, "结构-俯视尺寸图.png"))
    render_leg(robot, stand).save(os.path.join(OUT, "结构-单腿几何.png"))
    print("saved 3 figures ->", os.path.abspath(OUT))
