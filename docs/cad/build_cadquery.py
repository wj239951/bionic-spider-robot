# -*- coding: utf-8 -*-
"""CadQuery 参数化重建全部 6 种结构件（真 CAD 内核版）。

与旧脚本 `build_cad.py` 的分工：

- `build_cad.py`：零依赖"板+孔"网格生成器，只能做矩形板挖圆孔，是**当前交付件**；
- 本脚本：走 OCP 内核，能做出圆角、孔口倒角、减重槽这些"板+孔"做不到的特征。
  输出到 `docs/cad/cq/`，**不覆盖** docs/cad/stl 与打印交付包，便于对比后再决定采用。

铁律：**已验证的接口一个都不许动**
  · 孔距 45 mm == robot.yaml 的 leg.femur / leg.tibia（运动学 a=b=45）
  · 底盘髋位 (±52,±27)/(±18,±30) 直接读 robot.yaml；支架孔 = 髋位 ±5 mm
  · 所有装配孔 ⌀2.4（M2 过孔），倒角 0.3×45°
  · 每个零件的包围盒与旧件逐轴相同（打印排版、装配堆叠都不受影响）

新增特征：
  · 四肢件两端整圆（stadium 外形），去掉尖角，不易翘边
  · 所有孔口双面倒角 —— 去象腿、引螺丝，省掉手工过孔
  · 大腿/小腿/托盘开减重通槽，底盘开减重盲槽（底面保持平整贴床）

用法：
    D:\\bisai-1\\.venv-cad\\Scripts\\python.exe build_cadquery.py
"""
from __future__ import annotations

import csv
import math
import os
import struct
import sys

import cadquery as cq
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.GeomAbs import GeomAbs_Cylinder

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))          # BISAI/
ROBOT_YAML = os.path.join(ROOT, "spider", "configs", "robot.yaml")
OLD_STL = os.path.join(HERE, "stl")
OUT = os.path.join(HERE, "cq")
OUT_STL = os.path.join(OUT, "stl")
OUT_PREV = os.path.join(OUT, "preview")

sys.path.insert(0, HERE)
from build_cad import render_part  # noqa: E402  复用旧脚本的等距渲染
from mesh import Part  # noqa: E402

# ---------------------------------------------------------------- 工艺常数
M2_HOLE = 2.4          # M2 过孔（与旧件一致，打印后过一遍钻头）
R_HOLE = M2_HOLE / 2.0
CHAMFER = 0.3          # 孔口倒角（mm，45°）
DENSITY = 1.24         # PLA g/cm³
INFILL = 0.40
SHELL = 2.0

# 减重槽参数（长度, 宽度, 深度）——深度 None 表示挖通
SLOTS = {
    "femur": [(0.0, 0.0, 26.0, 5.0, None)],
    "tibia": [(0.0, 0.0, 24.0, 4.0, None)],
    "tray": [(22.0, 0.0, 18.0, 8.0, None), (-22.0, 0.0, 18.0, 8.0, None)],
    "base_plate": [(38.0, 0.0, 16.0, 10.0, 1.2), (-38.0, 0.0, 16.0, 10.0, 1.2),
                   (0.0, 0.0, 40.0, 8.0, 1.2)],
}


# ---------------------------------------------------------------- 参数
def load_params():
    """从 robot.yaml 读几何接口；读不到就报错，绝不静默用假值。"""
    import yaml

    with open(ROBOT_YAML, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)["robot"]

    mm = 1000.0
    p = {
        "link_femur": cfg["leg"]["femur"] * mm,             # 45，运动学 a
        "link_tibia": cfg["leg"]["tibia"] * mm,             # 45，运动学 b
        "body_len": cfg["body"]["half_length"] * 2 * mm,    # 120
        "body_wid": cfg["body"]["half_width"] * 2 * mm,     # 70
        "plate_t": cfg["body"]["plate_thickness"] * mm,     # 3
        "hips": [(h["x"] * mm, h["y"] * mm) for h in cfg["hips"]],
    }
    if abs(p["link_femur"] - p["link_tibia"]) > 1e-9:
        raise SystemExit("股节/胫节长度不等，孔距 45 的前提不成立：%s" % p)
    p["pitch"] = p["link_femur"]                            # 轴孔距 = 股节长度

    # 结构件自身尺寸（yaml 里没有，属打印工艺参数）
    p["limb_end"] = 7.0                                     # 孔心到端头留 7 mm
    p["femur_w"], p["femur_t"] = 12.0, 4.0
    p["tibia_w"], p["tibia_t"] = 10.0, 4.0
    p["femur_len"] = p["pitch"] + 2 * p["limb_end"]          # 59
    p["tibia_len"] = p["pitch"] + 2 * p["limb_end"]          # 59
    p["horn_w"], p["horn_h"], p["horn_t"] = 26.0, 14.0, 3.0
    p["horn_corner"] = 3.0
    p["foot_w"], p["foot_h"], p["foot_t"] = 16.0, 11.0, 3.0
    p["tray_w"], p["tray_h"], p["tray_t"] = 90.0, 50.0, 2.5
    p["base_corner"] = 6.0
    p["tray_corner"] = 5.0
    return p


def hole_spec(p):
    """接口契约：每个零件该有哪些 ⌀2.4 孔。改这里必须同步 robot.yaml。"""
    hip = []
    for (hx, hy) in p["hips"]:
        hip.append((hx - 5.0, hy))       # U 型支架两个孔，中心距 10
        hip.append((hx + 5.0, hy))
    half = p["pitch"] / 2.0
    return {
        "base_plate": [(x, y) for (x, y) in hip] + [
            (18.0, 15.0), (-18.0, 15.0), (18.0, -15.0), (-18.0, -15.0)],
        "femur": [(-half, 0.0), (half, 0.0)],
        "tibia": [(-half, 0.0), (half, 0.0)],
        "horn_adapter": [(0.0, 0.0), (5.0, 5.0), (-5.0, 5.0),
                         (5.0, -5.0), (-5.0, -5.0), (10.0, 0.0)],
        "foot": [(5.0, 0.0), (-5.0, 0.0)],
        "tray": [(35.0, 18.0), (-35.0, 18.0), (35.0, -18.0), (-35.0, -18.0)],
    }


# ---------------------------------------------------------------- 建模工具
def _rect_filleted(w, h, t, r):
    """矩形板，四角圆角。圆角在**实体**的竖直边上做（CadQuery 不支持对 2D 线框 fillet）。"""
    plate = cq.Workplane("XY").rect(w, h).extrude(t)
    return plate.edges("|Z").fillet(r) if r > 0 else plate


def _stadium(w, h, t):
    """两端整圆的跑道形板（w 总长，h 总宽）。"""
    if h > w:
        raise ValueError("stadium 要求 总长 >= 总宽")
    return cq.Workplane("XY").slot2D(w, h).extrude(t)


def _cut_holes(solid, pts, hw, hh, max_chamfer=CHAMFER, min_rim=0.6):
    """打 ⌀2.4 直孔 + 双面倒角，倒角宽度按"孔到轮廓的净距"自适应。

    舵盘转接的 4 个舵盘孔离轮廓只有 2 mm，固定 0.3 倒角会把边壁吃到 0.5 mm
    （螺丝一压就崩）。这里规定：倒角之后边壁至少留 min_rim=0.6 mm，
    所以那几个孔自动退化成 0.2 倒角，其余孔仍是 0.3。
    """
    groups = {}
    for (x, y) in pts:
        clear = min(hw / 2.0 - abs(x), hh / 2.0 - abs(y))
        c = min(max_chamfer, max(0.0, clear - R_HOLE - min_rim))
        c = round(c, 1)
        groups.setdefault(c, []).append((x, y))

    for side in (">Z", "<Z"):
        for c, group in sorted(groups.items()):
            wp = solid.faces(side).workplane().pushPoints(group)
            solid = wp.hole(M2_HOLE) if c <= 0 else wp.cskHole(M2_HOLE, M2_HOLE + 2 * c, 90)
    return solid


def _cut_slots(solid, slots):
    """减重槽：depth=None 挖通，否则从顶面挖盲槽（底面保持平整贴床）。"""
    for (x, y, length, width, depth) in slots:
        wp = solid.faces(">Z").workplane().pushPoints([(x, y)]).slot2D(length, width)
        solid = wp.cutThruAll() if depth is None else wp.cutBlind(-depth)
    return solid


# ---------------------------------------------------------------- 6 个零件
def part_base_plate(p, hs):
    w, h, t = p["body_len"], p["body_wid"], p["plate_t"]
    s = _rect_filleted(w, h, t, p["base_corner"])
    s = _cut_holes(s, hs["base_plate"], w, h)
    s = _cut_slots(s, SLOTS["base_plate"])
    return s, "底盘 %.0f×%.0f×%.0f：R%.0f 圆角 + 减重盲槽" % (w, h, t, p["base_corner"])


def part_limb(name, length, width, t, hs, corner_note):
    """四肢件：两端整圆 + 轴孔 + 孔口倒角 + 中间减重通槽。"""
    s = _stadium(length, width, t)
    s = _cut_holes(s, hs[name], length, width)
    s = _cut_slots(s, SLOTS[name])
    return s, "%s %.0f×%.0f×%.0f：两端整圆 + 减重通槽" % (corner_note, length, width, t)


def part_horn_adapter(p, hs):
    w, h, t = p["horn_w"], p["horn_h"], p["horn_t"]
    s = _rect_filleted(w, h, t, p["horn_corner"])
    s = _cut_holes(s, hs["horn_adapter"], w, h)
    return s, "舵盘转接 %.0f×%.0f×%.0f：R%.0f 圆角，孔距 10 贴舵盘" % (w, h, t, p["horn_corner"])


def part_foot(p, hs):
    w, h, t = p["foot_w"], p["foot_h"], p["foot_t"]
    s = _stadium(w, h, t)
    s = _cut_holes(s, hs["foot"], w, h)
    return s, "足端 %.0f×%.0f×%.0f：整圆外形" % (w, h, t)


def part_tray(p, hs):
    w, h, t = p["tray_w"], p["tray_h"], p["tray_t"]
    s = _rect_filleted(w, h, t, p["tray_corner"])
    s = _cut_holes(s, hs["tray"], w, h)
    s = _cut_slots(s, SLOTS["tray"])
    return s, "电控托盘 %.0f×%.0f×%.1f：R%.0f 圆角 + 扎带通槽" % (w, h, t, p["tray_corner"])


# ---------------------------------------------------------------- 校验
def bbox_of(shape):
    bb = shape.BoundingBox()
    return (bb.xmin, bb.ymin, bb.zmin, bb.xmax, bb.ymax, bb.zmax)


def vertical_holes(shape, r=R_HOLE, tol=1e-3):
    """从几何体反查竖直圆孔 → [(x, y, r)]，不与建模代码共享任何假设。"""
    out = []
    for f in shape.Faces():
        ad = BRepAdaptor_Surface(f.wrapped)
        if ad.GetType() != GeomAbs_Cylinder:
            continue
        cyl = ad.Cylinder()
        ax = cyl.Axis()
        if abs(abs(ax.Direction().Z()) - 1.0) > 1e-6:
            continue
        if abs(cyl.Radius() - r) > tol:
            continue
        loc = ax.Location()
        out.append((round(loc.X(), 3), round(loc.Y(), 3), round(cyl.Radius(), 3)))
    return sorted(out)


def read_stl(path):
    with open(path, "rb") as f:
        head = f.read(84)
        n = struct.unpack("<I", head[80:84])[0]
        return [((v[3], v[4], v[5]), (v[6], v[7], v[8]), (v[9], v[10], v[11]))
                for v in (struct.unpack("<12fH", f.read(50)) for _ in range(n))]


def stl_bbox(tris):
    xs = [q[0] for t in tris for q in t]
    ys = [q[1] for t in tris for q in t]
    zs = [q[2] for t in tris for q in t]
    return (min(xs), min(ys), min(zs), max(xs), max(ys), max(zs))


def stl_has_hole(tris, cx, cy, r, tol=2e-3, min_pts=16, max_gap_deg=45.0):
    """旧件是三角网格，没有精确圆柱面：数落在半径 r 上的顶点，看是否绕满一圈。

    判据：环上顶点 >= min_pts，且相邻顶点（含首尾环绕）最大角间隙 <= max_gap_deg。
    （旧件孔壁是 seg=28 的多边形，单圈约 28 个点，用"最角间隙"判覆盖比数格子稳。）
    """
    angs = []
    for t in tris:
        for q in t:
            if abs(math.hypot(q[0] - cx, q[1] - cy) - r) < tol:
                angs.append(math.atan2(q[1] - cy, q[0] - cx))
    if len(angs) < min_pts:
        return False, len(angs)
    angs.sort()
    gap = max([angs[i + 1] - angs[i] for i in range(len(angs) - 1)]
              + [angs[0] + 2 * math.pi - angs[-1]])
    return math.degrees(gap) <= max_gap_deg, len(angs)


def manifold(tris, tol=1e-3):
    """顶点焊接后的边配对检查（与旧脚本同一判据）。"""
    def key(q):
        return (round(q[0] / tol), round(q[1] / tol), round(q[2] / tol))

    edges = {}
    for (a, b, c) in tris:
        for (u, v) in ((a, b), (b, c), (c, a)):
            ku, kv = key(u), key(v)
            if ku == kv:
                return False, "退化边"
            edges[(ku, kv)] = edges.get((ku, kv), 0) + 1
    for (u, v), cnt in edges.items():
        if cnt != 1:
            return False, "同向重复边×%d" % cnt
        if (v, u) not in edges:
            return False, "缺少反向配对边"
    return True, "闭合流形"


def stl_volume(tris):
    v = 0.0
    for (a, b, c) in tris:
        v += (a[0] * (b[1] * c[2] - b[2] * c[1])
              - a[1] * (b[0] * c[2] - b[2] * c[0])
              + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6.0
    return abs(v)


def printed_grams(vol, box, qty):
    """与 build_cad.py 同一套估重口径（外壳 + 40% 填充），便于和旧清单对比。"""
    th = max(1e-6, box[5] - box[2])
    shell_frac = min(1.0, (SHELL * 2 / th) * 0.55 + 0.18)
    eff = vol * (shell_frac + (1 - shell_frac) * INFILL)
    return eff * DENSITY / 1000.0 * qty


def contact_sheet(items, path, cols=3, cell=(450, 310)):
    """把 6 张等距预览拼成一张一览图（顺手标零件名）。"""
    from PIL import Image, ImageDraw, ImageFont

    rows = (len(items) + cols - 1) // cols
    W, H = cols * cell[0], rows * cell[1] + 56
    img = Image.new("RGB", (W, H), (250, 251, 253))
    d = ImageDraw.Draw(img)
    try:
        f = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 20)
        fs = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 15)
    except OSError:
        f = fs = ImageFont.load_default()
    d.text((24, 16), "CadQuery 重建件一览（%d 种）　孔距 45 mm、⌀2.4 孔、底面贴床" % len(items),
           font=f, fill=(31, 58, 95))
    for i, (name, title) in enumerate(items):
        x = (i % cols) * cell[0]
        y = (i // cols) * cell[1] + 56
        img.paste(Image.open(os.path.join(OUT_PREV, name + ".png")).resize(cell), (x, y))
        d.rectangle([x, y, x + cell[0] - 1, y + cell[1] - 1], outline=(226, 232, 240))
        d.text((x + 12, y + 6), name, font=f, fill=(70, 90, 120))
        d.text((x + 12, y + cell[1] - 26), title, font=fs, fill=(140, 155, 175))
    img.save(path)


# ---------------------------------------------------------------- 主流程
def main():
    os.makedirs(OUT_STL, exist_ok=True)
    os.makedirs(OUT_PREV, exist_ok=True)

    p = load_params()
    hs = hole_spec(p)
    print("参数（robot.yaml）：股节/胫节 %.0f/%.0f mm → 孔距 %.0f mm；底盘 %.0f×%.0f×%.0f"
          % (p["link_femur"], p["link_tibia"], p["pitch"], p["body_len"], p["body_wid"], p["plate_t"]))
    print("髋位：" + "  ".join("(%.0f,%.0f)" % h for h in p["hips"]))
    print()

    builders = [
        ("base_plate", 1, part_base_plate),
        ("femur", 8, lambda p, hs: part_limb("femur", p["femur_len"], p["femur_w"],
                                             p["femur_t"], hs, "大腿")),
        ("tibia", 8, lambda p, hs: part_limb("tibia", p["tibia_len"], p["tibia_w"],
                                             p["tibia_t"], hs, "小腿")),
        ("horn_adapter", 8, part_horn_adapter),
        ("foot", 8, part_foot),
        ("tray", 1, part_tray),
    ]

    rows, report, problems = [], [], []
    items = []
    total_new = total_old = 0.0

    print("%-13s %4s %9s %9s %8s %8s  %-6s" %
          ("零件", "数量", "新体积", "旧体积", "新估重g", "旧估重g", "接口"))
    for name, qty, build in builders:
        solid, title = build(p, hs)
        shape = solid.val()

        if not shape.isValid():
            problems.append("%s：几何体无效（OCP isValid=False）" % name)

        stl_path = os.path.join(OUT_STL, name + ".stl")
        # 先在**未导出**的实体上量尺寸/体积：exportStl 会写回 tessellation 容差，
        # 之后的 BoundingBox 会虚胖 0.015 mm（实测），不能拿它当交付尺寸。
        nb = bbox_of(shape)
        vol = shape.Volume()
        cq.exporters.export(solid, stl_path, tolerance=0.05, angularTolerance=0.3)
        tris = read_stl(stl_path)

        ok_m, msg_m = manifold(tris)
        if not ok_m:
            problems.append("%s：网格不闭合（%s）" % (name, msg_m))

        # 接口 1：包围盒 == 旧件
        old_path = os.path.join(OLD_STL, name + ".stl")
        old_tris = read_stl(old_path) if os.path.exists(old_path) else []
        ob = stl_bbox(old_tris) if old_tris else (float("nan"),) * 6
        dim_new = (nb[3] - nb[0], nb[4] - nb[1], nb[5] - nb[2])
        dim_old = (ob[3] - ob[0], ob[4] - ob[1], ob[5] - ob[2])
        dim_ok = all(abs(a - b) < 0.02 for a, b in zip(dim_new, dim_old))
        if not dim_ok:
            problems.append("%s：包围盒变了 新%.2f×%.2f×%.2f / 旧%.2f×%.2f×%.2f"
                            % (name, *dim_new, *dim_old))

        # 接口 2：新件孔位/孔径 == 契约
        got = vertical_holes(shape)
        want = sorted((round(x, 3), round(y, 3), R_HOLE) for (x, y) in hs[name])
        holes_ok = got == want
        if not holes_ok:
            problems.append("%s：孔位不符 缺%s 多%s"
                            % (name, [w for w in want if w not in got][:4],
                               [g for g in got if g not in want][:4]))

        # 接口 3：旧件在同样的位置确实有孔（防止契约本身写错）
        old_hit = 0
        for (x, y) in hs[name]:
            h_ok, _n = stl_has_hole(old_tris, x, y, R_HOLE) if old_tris else (False, 0)
            old_hit += 1 if h_ok else 0
        old_ok = old_hit == len(hs[name])
        if not old_ok:
            problems.append("%s：旧件孔位核对 %d/%d" % (name, old_hit, len(hs[name])))

        vol_old = stl_volume(old_tris) if old_tris else 0.0
        g_new = printed_grams(vol, nb, qty)
        g_old = printed_grams(vol_old, ob, qty) if old_tris else 0.0
        total_new += g_new
        total_old += g_old

        flag = "ok" if (dim_ok and holes_ok and ok_m and old_ok) else "见问题"
        print("%-13s %4d %9.0f %9.0f %8.1f %8.1f  %-6s %s"
              % (name, qty, vol, vol_old, g_new, g_old, flag, msg_m))

        render_part(Part(name, title, tris, qty=qty), os.path.join(OUT_PREV, name + ".png"))

        rows.append([name, title, qty, round(vol), round(g_new, 1),
                     os.path.getsize(stl_path), msg_m,
                     "孔位 ✓ 包围盒 ✓" if flag == "ok" else flag])
        report.append((name, qty, dim_new, dim_old, len(got), vol, vol_old, g_new, g_old, flag))
        items.append((name, title))

    print("-" * 84)
    pct = (total_new - total_old) / total_old * 100 if total_old else 0.0
    print("合计估重：新 %.1f g / 旧 %.1f g（差 %+.1f g，%+.0f%%）"
          % (total_new, total_old, total_new - total_old, pct))
    print()

    with open(os.path.join(OUT, "零件清单-cq.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["文件名", "名称", "数量", "体积mm3", "估重g", "STL字节", "流形自检", "接口核对"])
        w.writerows(rows)

    contact_sheet(items, os.path.join(OUT, "一览图.png"))

    lines = ["仿生八足蜘蛛机器人 · CadQuery 重建件 接口核对",
             "=" * 64,
             "参数来源：spider/configs/robot.yaml（股节/胫节 %.0f/%.0f mm，底盘 %.0f×%.0f×%.0f）"
             % (p["link_femur"], p["link_tibia"], p["body_len"], p["body_wid"], p["plate_t"]),
             "孔距 %.0f mm = 股节长度；装配孔 ⌀%.1f；孔口倒角 %.1f×45°"
             "（边壁紧张的孔自动降到 0.2，保证倒角后边壁 ≥0.6 mm）；底面贴床、无需支撑"
             % (p["pitch"], M2_HOLE, CHAMFER),
             ""]
    for (name, qty, dn, do, nh, vn, vo, gn, go, flag) in report:
        lines.append("%s ×%d" % (name, qty))
        lines.append("  尺寸 新 %.2f×%.2f×%.2f / 旧 %.2f×%.2f×%.2f mm  %s"
                     % (*dn, *do, "一致" if flag == "ok" else "不一致"))
        lines.append("  ⌀2.4 孔 %d 个（几何反查 + 旧件交叉核对）  %s" % (nh, flag))
        lines.append("  体积 新 %.0f / 旧 %.0f mm³（%+.0f%%）%s"
                     % (vn, vo, (vn - vo) / vo * 100 if vo else 0.0,
                        "　减重" if vo and vn < vo else ""))
        lines.append("  估重 新 %.1f / 旧 %.1f g" % (gn, go))
        lines.append("")
    lines.append("合计估重 新 %.1f g / 旧 %.1f g（%+.0f%%）" % (total_new, total_old, pct))
    lines.append("")
    if problems:
        lines.append("发现 %d 处问题：" % len(problems))
        lines.extend("  · " + s for s in problems)
    else:
        lines.append("结论：6 种零件全部通过——包围盒与旧件一致、孔位/孔径一致、网格闭合流形。")
    with open(os.path.join(OUT, "接口核对.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    print("已输出 → %s" % OUT)
    print("  stl/ 6 个、preview/ 6 张、一览图.png、零件清单-cq.csv、接口核对.txt")
    if problems:
        print()
        print("存在问题 %d 处：" % len(problems))
        for s in problems:
            print("  · " + s)
        return 1
    print("接口核对全部通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
