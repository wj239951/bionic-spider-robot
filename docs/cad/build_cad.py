# -*- coding: utf-8 -*-
"""生成全部 3D 打印件：STL + 预览图 + 清单。

尺寸全部来自代码里的几何参数（与 configs/robot.yaml 对齐）：
股节/胫节轴孔距 45 mm，髋位 ±52/±18 mm × ±27/±30 mm，
底盘 120×70×3 mm，站立时机身板离地 55 mm。改 robot.yaml 后重跑本脚本即可更新结构件。
"""
from __future__ import annotations

import csv
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from PIL import Image, ImageDraw

from mesh import Part, check_manifold, plate_with_holes, stl_binary

BASE = os.path.dirname(os.path.abspath(__file__))
STL = os.path.join(BASE, "stl")
PREV = os.path.join(BASE, "preview")
os.makedirs(STL, exist_ok=True)
os.makedirs(PREV, exist_ok=True)

DENSITY = 1.24          # PLA g/cm³
INFILL = 0.40           # 建议填充率
SHELL = 2.0             # 建议壁厚（mm）

# ---------------------------------------------------------------- 零件
def build_parts():
    parts = []

    # 底盘 120×70×3：8 处舵机支架位（每处 2 个 M2）+ 4 处电控位
    hip_holes = []
    for (hx, hy) in ((52, 27), (18, 30), (-18, 30), (-52, 27),
                     (52, -27), (18, -30), (-18, -30), (-52, -27)):
        hip_holes.append((hx - 5, hy, 1.2))
        hip_holes.append((hx + 5, hy, 1.2))
    elec = [(18, 15, 1.2), (-18, 15, 1.2), (18, -15, 1.2), (-18, -15, 1.2)]
    parts.append(Part(
        "base_plate", "底盘 120×70×3",
        plate_with_holes(120, 70, 3, hip_holes + elec),
        qty=1, note="8 处舵机支架位 + 4 处电控位，M2 通孔"))

    # 大腿 / 小腿：轴孔距 45 mm（与运动学 a=45、b=45 一致），件长 59，两端各留 7 mm 端头
    parts.append(Part(
        "femur", "大腿 59×12×4（孔距 45）",
        plate_with_holes(59, 12, 4, [(-22.5, 0, 1.2), (22.5, 0, 1.2)]),
        qty=8, note="股节，轴孔距 45 mm"))
    parts.append(Part(
        "tibia", "小腿 59×10×4（孔距 45）",
        plate_with_holes(59, 10, 4, [(-22.5, 0, 1.2), (22.5, 0, 1.2)]),
        qty=8, note="胫节，轴孔距 45 mm"))

    # 舵盘转接：贴 SG90 舵盘（4×M2，孔距 10），另一头 1×M2 与大腿刚性连接
    parts.append(Part(
        "horn_adapter", "舵盘转接 26×14×3",
        plate_with_holes(26, 14, 3, [(0, 0, 1.2), (5, 5, 1.2), (-5, 5, 1.2),
                                     (5, -5, 1.2), (-5, -5, 1.2), (10, 0, 1.2)]),
        qty=8, note="4×M2 贴舵盘 + 1×M2 接大腿"))

    # 足端：底面贴 1 mm 硅胶
    parts.append(Part(
        "foot", "足端 16×11×3",
        plate_with_holes(16, 11, 3, [(5, 0, 1.2), (-5, 0, 1.2)]),
        qty=8, note="底部贴 1 mm 硅胶"))

    # 电控托盘
    parts.append(Part(
        "tray", "电控托盘 90×50×2.5",
        plate_with_holes(90, 50, 2.5, [(35, 18, 1.2), (-35, 18, 1.2),
                                       (35, -18, 1.2), (-35, -18, 1.2)]),
        qty=1, note="Pi Zero 2W + PCA9685 + 电池"))
    return parts


# ---------------------------------------------------------------- 预览渲染
def render_part(part: Part, path: str, size=(900, 620)):
    tris = part.tris
    xs = [p[0] for t in tris for p in t]
    ys = [p[1] for t in tris for p in t]
    zs = [p[2] for t in tris for p in t]
    cx, cy, cz = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, (min(zs) + max(zs)) / 2
    span = max(max(xs) - min(xs), max(ys) - min(ys), 1.0)
    scale = min(size) * 0.62 / span
    W, H = size

    def proj(p):
        x, y, z = p[0] - cx, p[1] - cy, p[2] - cz
        sx = (x - y) * 0.866
        sy = (x + y) * 0.5 - z
        return (W / 2 + sx * scale, H / 2 + sy * scale)

    light = (0.35, -0.45, 0.82)
    ln = math.sqrt(sum(c * c for c in light))
    light = tuple(c / ln for c in light)

    img = Image.new("RGB", size, (250, 251, 253))
    d = ImageDraw.Draw(img)
    def depth(i):
        t = tris[i]
        return sum(t[k][0] + t[k][1] + t[k][2] for k in range(3))
    order = sorted(range(len(tris)), key=depth)
    for i in order:
        t = tris[i]
        ax = [t[1][k] - t[0][k] for k in range(3)]
        bx = [t[2][k] - t[0][k] for k in range(3)]
        n = (ax[1] * bx[2] - ax[2] * bx[1], ax[2] * bx[0] - ax[0] * bx[2], ax[0] * bx[1] - ax[1] * bx[0])
        nl = math.sqrt(sum(c * c for c in n)) or 1.0
        n = tuple(c / nl for c in n)
        view = 0.5773502691896258
        if n[0] + n[1] + n[2] <= 0.02:      # 背面剔除，避免透视穿帮
            continue
        lam = max(0.0, sum(n[k] * light[k] for k in range(3)))
        base = (70, 110, 160)
        col = tuple(int(base[k] * (0.34 + 0.70 * lam)) for k in range(3))
        pts = [proj(p) for p in t]
        d.polygon(pts, fill=col, outline=col)
    img.save(path)
    return img


# ---------------------------------------------------------------- 主流程
def main():
    parts = build_parts()
    rows = []
    total_vol = 0.0
    print("%-16s %8s %8s %10s %9s  %s" % ("零件", "三角形", "体积mm³", "重量g", "数量", "流形"))
    for p in parts:
        ok, msg = check_manifold(p.tris)
        vol = p.volume_mm3()
        # 打印件近似：外壳 2 mm 实心 + 其余 40% 填充
        box = p.bbox()
        area_xy = (box[3] - box[0]) * (box[4] - box[1])
        shell_frac = min(1.0, (SHELL * 2 / max(1e-6, box[5] - box[2])) * 0.55 + 0.18)
        eff = vol * (shell_frac + (1 - shell_frac) * INFILL)
        grams = eff * DENSITY / 1000.0 * p.qty
        total_vol += eff * p.qty
        stl_path = os.path.join(STL, p.name + ".stl")
        stl_binary(p.tris, stl_path, p.name)
        render_part(p, os.path.join(PREV, p.name + ".png"))
        print("%-16s %8d %8.0f %10.1f %9d  %s" % (p.name, len(p.tris), vol, grams, p.qty, msg))
        rows.append([p.name, p.title, p.qty, round(vol), round(grams, 1),
                     os.path.getsize(stl_path), msg, p.note])

    print("-" * 78)
    print("总打印体积 %.0f mm³　预计耗材 %.0f g（含支撑与失败余量 ×1.15 → %.0f g）"
          % (total_vol, total_vol * DENSITY / 1000, total_vol * DENSITY / 1000 * 1.15))

    with open(os.path.join(BASE, "零件清单.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["文件名", "名称", "数量", "体积mm3", "估重g", "STL字节", "流形自检", "备注"])
        w.writerows(rows)
    print("已写 零件清单.csv")


if __name__ == "__main__":
    main()
