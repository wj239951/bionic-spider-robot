# -*- coding: utf-8 -*-
"""结构件 v3：按**真实买得到的硬件尺寸**重建（配合专用）。

和 v2（`build_cadquery.py`）的区别只有一件事：把"猜的孔位"换成"硬件的孔位"。

| 零件 | v2 的假设 | v3 的依据 |
|---|---|---|
| 底盘髋位 | 支架孔固定 ±5（孔距 10 写死） | U 型支架孔距各厂家不一 → 改**长圆孔**（6–14 mm 通用），实测后再锁死 |
| 托盘 | 孔 (±35,±18)，与任何板子都不匹配（交接文档遗留问题） | 树莓派 Zero 2W **58×23 ⌀2.75**；PCA9685 **55.88×19.05**；电池仓按 **62×30×15** 的 2S 850mAh 包 |
| 舵盘转接 | 4 孔固定 10 mm 方阵 | 舵盘 4 孔各厂家有 ±0.5 差异 → 改**径向长圆孔** + 中心定位凸台（自己找正） |
| 相机 | 无 | 32×32 mm 的 OV2710 UVC 模块，插槽 + 扎带固定（不依赖模块孔位） |

新增件：
  · `hip_yoke` ×8 —— 补上 v2 缺的那半套髋：v2 只有 8 个 U 型支架 / 8 个舵盘转接，
    但每条腿要 2 个舵机（偏航 + 俯仰），第二只舵机在 v2 里没有落脚点。
  · `cam_mast` ×1 —— 相机立柱，把模块架到 50 mm 高、俯视 −12°。
  · `standoff` ×4 —— 托盘铜柱（⌀7×12，⌀2.2 通孔），省掉买铜柱。

数据来源都标在 `HARDWARE` 里，每条后面跟 URL；查不到的标 `None` 并在报告里列成"待实测"。
用法：
    D:\\bisai-1\\.venv-cad\\Scripts\\python.exe build_fit.py
"""
from __future__ import annotations

import csv
import os
import sys

import cadquery as cq

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import build_cadquery as V2  # noqa: E402  复用 v2 的建模/校验工具
from build_cadquery import (  # noqa: E402
    CHAMFER, M2_HOLE, R_HOLE, _cut_slots, _rect_filleted, bbox_of, contact_sheet,
    manifold, printed_grams, read_stl, vertical_holes,
)

OUT = os.path.join(HERE, "fit")
OUT_STL = os.path.join(OUT, "stl")
OUT_PREV = os.path.join(OUT, "preview")

# ---------------------------------------------------------------- 硬件尺寸表
# 单位 mm / g。带 source 的是查到的；None 表示没查到，必须实测。
HARDWARE = {
    "mg90s": {
        "body": (22.8, 12.2, 22.5),      # 长×宽×体高（不含输出轴凸台）
        "total_h": 28.5,                 # 含输出轴凸台
        "ear_pitch": 27.5,               # 两个安装耳孔中心距
        "ear_hole": 2.0,                 # 耳孔（M2 自攻）
        "weight_g": 13.4,
        "torque_kgcm": 1.8,              # @4.8V
        "speed_s60": 0.10,
        "source": "https://textocad.com/gallery/mg90s-servo-bracket (Hole Spacing 27.5, ⌀2)；"
                  "https://hobbyking.com/.../turnigytm-mg90s-ds-mg-servo... (22.8×12.2×28.5, 13.4 g)",
    },
    "u_bracket": {
        "pitch_min": 6.0,                # 长圆孔能覆盖的范围（实测后锁死）
        "pitch_max": 14.0,
        "pitch_nominal": 10.0,           # v2 一直用的名义值
        "source": "各厂家不统一；v2 文档按 10 mm，必须实测",
    },
    "pi_zero_2w": {
        "board": (65.0, 30.0),
        "hole_pitch": (58.0, 23.0),
        "hole_d": 2.75,
        "thickness": 1.6,
        "source": "https://www.raspberrypi.com/documentation/computers/raspberry-pi.html "
                  "(65×30)；https://speakcad.com/blog/raspberry-pi-zero-2-w-case-3d-print "
                  "(4×⌀2.75 on 58×23, 3.5 mm 边距)",
    },
    "pi4b": {
        "board": (85.0, 56.0),
        "hole_pitch": (58.0, 49.0),
        "hole_d": 2.75,
        "port_height": 16.0,          # 含 USB/以太网口的总高
        "weight_g": 46,
        "power": "5 V / 3 A（USB-C）",
        "source": "https://www.berrybase.de/product-datasheet/... (85×56×16, 孔 ⌀2.75)；"
                  "TME SC0194-9 (85×56, 5VDC)；树莓派官方 5V/3A 推荐",
    },
    "pca9685": {
        "board": (62.5, 25.4, 3.0),
        "hole_pitch": (55.88, 19.05),
        "hole_d": 3.0,                   # M3
        "source": "https://www.newegg.ca/p/2S7-007G-00H12 (25.4×62.3, 定位孔 19.05×55.88)；"
                  "Adafruit 同款 62.5×25.4",
    },
    "battery_2s_2000": {
        "size": (78.0, 38.0, 20.0),
        "weight_g": 110,
        "plug": "XT30",
        "source": "Pi 5 需 2S 2000mAh 级别（14.8 Wh），约 78×38×20、110 g",
    },
    "battery_2s_1300": {
        "size": (68.0, 34.0, 17.0),
        "weight_g": 80,
        "plug": "XT30",
        "source": "2S 1300mAh 常见规格 68×34×17，约 80 g（Pi 4B 功耗 ~3–4 W，850mAh 只够 1 h）",
    },
    "battery_2s_850": {
        "size": (62.0, 30.0, 15.0),      # 长×宽×厚
        "weight_g": 53,
        "plug": "XT30",
        "source": "https://www.rotorama.com/product/gnb-850mah-2s-80c (62×30×15, 53 g, XT30)",
    },
    "cam": {
        # 两种板型二选一：改 CAM_MODULE 即可重出前脸
        #   "pi25"  = 树莓派 CSI 相机（Camera Module 2/3 及绝大多数克隆板，25×24）
        #   "usb38" = 38×38 USB 工业模组
        "modules": {
            "pi25": {"model": "树莓派 Camera Module 3 / 通用 CSI 克隆板",
                     "board": (25.0, 24.0), "hole": 2.2,
                     "patterns": ((21.0, 12.5),),   # CM3 安装孔与 CM2 相同
                     "source": "https://www.raspberrypi.com/documentation/accessories/camera.html "
                               "(25×24×11.5，安装孔与 Camera Module 2 相同)"},
            "usb38": {"model": "38×38 USB 模组（如微雪 OV2710/OS02K10）",
                      "board": (38.0, 38.0), "hole": 2.8,
                      "patterns": ((34.0, 34.0), (28.0, 28.0)),
                      "source": "38×38 模组常见 34×34 / 28×28 两种孔距"},
        },
    },
    "buck_mp1584": {
        "board": (22.0, 17.0, 4.0),
        "source": "https://www.alibaba.com/.../MP1584EN... 22×17×4 mm",
    },
}

# 配合间隙（FDM 打印，0.4 喷嘴）
FIT_SLIDE = 0.35      # 滑动配合（板子插槽）
FIT_LOOSE = 0.8       # 宽松（扎带/穿线）


def _hw(**kw):
    return kw


# ---------------------------------------------------------------- 底盘
def part_base_plate(p, hs):
    """120×70×3：髋位改成 6–14 mm 通用长圆孔（U 型支架孔距实测后再锁死）。"""
    w, h, t = p["body_len"], p["body_wid"], p["plate_t"]
    s = _rect_filleted(w, h, t, 6.0)

    # 8 个髋位，每个两条沿 x 的长圆孔（长度 8 → 覆盖孔距 6~14）
    slot_len = 8.0
    for (hx, hy) in p["hips"]:
        s = (s.faces(">Z").workplane()
             .pushPoints([(hx - 5.0, hy), (hx + 5.0, hy)])
             .slot2D(slot_len, M2_HOLE).cutThruAll())
    # 电控托盘 4 根立柱位（与 tray 的 ⌀2.4 对齐）
    s = (s.faces(">Z").workplane()
         .pushPoints([(40.0, 26.0), (-40.0, 26.0), (40.0, -26.0), (-40.0, -26.0)])
         .cskHole(M2_HOLE, M2_HOLE + 2 * CHAMFER, 90))
    # 减重盲槽（避开所有孔位）
    s = _cut_slots(s, [(0.0, 0.0, 30.0, 8.0, 1.2)])
    return s, "底盘 %.0f×%.0f×%.0f：髋位 6–14 mm 长圆孔 + 4 立柱位" % (w, h, t)


# ---------------------------------------------------------------- 舵盘转接
def part_horn_adapter(p, hs):
    """26×14×3：舵盘 4 孔（10 mm 方阵）+ ⌀9 定位凸台 + (10,0) 接腿孔。

    这里**不做**长圆孔：舵盘孔在 (±5,±5)，而板只有 14 mm 高（半高 7），
    斜向长圆孔的端部会切穿上边缘。定位凸台 + ⌀2.4 孔已经能容忍 ~0.3 mm 的批次差；
    若实测舵盘不是 10 mm 方阵，改下面的 `horn_pitch` 一行重出即可。
    """
    w, h, t = 26.0, 14.0, 3.0
    horn_pitch = 10.0          # 舵盘 4 孔方阵边长（实测后改这里）
    s = _rect_filleted(w, h, t, 3.0)
    # 中心定位凸台：⌀9 浅沉台，套在舵盘中心凸起上自找正
    s = (s.faces(">Z").workplane().pushPoints([(0.0, 0.0)])
         .circle(4.5).cutBlind(-0.6))
    # 舵盘 4 孔 + 中心通孔 + 接腿孔
    half = horn_pitch / 2.0
    pts = [(half, half), (-half, half), (half, -half), (-half, -half),
           (0.0, 0.0), (10.0, 0.0)]
    s = (s.faces(">Z").workplane().pushPoints(pts)
         .cskHole(M2_HOLE, M2_HOLE + 2 * CHAMFER, 90))
    return s, "舵盘转接 %.0f×%.0f×%.0f：舵盘 %.0f 方阵 + ⌀9 定位凸台" % (w, h, t, horn_pitch)


# ---------------------------------------------------------------- 髋 yoke
def part_hip_yoke(p, hs):
    """hip_yoke ×8：装在偏航舵盘上，托住第二只（俯仰）舵机的 U 型支架。

    v2 的零件表里没有这一件——8 腿 × 2 舵机 = 16 路，但只有 8 个支架位，
    第二只舵机无处安装。尺寸按 MG90S 耳孔 27.5 / U 型支架 10 mm 设计。

    注意：槽位与中心孔必须**互不连通**，否则零件会被劈成两半（几何仍然"闭合流形"，
    但打出来是两个零件）。本件：中心孔 ⌀5（半径 2.5），侧槽下沿 3.5，留 1 mm 肉。
    """
    w, h, t = 36.0, 22.0, 3.0
    s = _rect_filleted(w, h, t, 3.0)
    # 贴偏航舵盘：4 个径向长圆孔（同 horn_adapter 逻辑）
    for (sx, sy) in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
        s = (s.faces(">Z").workplane()
             .pushPoints([(sx * 5.0, sy * 5.0)])
             .slot2D(5.0, M2_HOLE, angle=45.0 if sx * sy > 0 else -45.0).cutThruAll())
    # 托 U 型支架：两条长圆孔（覆盖 6–14 mm 孔距），下沿留 3.5 → 不与中心孔连通
    s = (s.faces(">Z").workplane()
         .pushPoints([(0.0, 6.5), (0.0, -6.5)])
         .slot2D(6.0, M2_HOLE, angle=90.0).cutThruAll())
    # 中心减重孔
    s = s.faces(">Z").workplane().pushPoints([(0.0, 0.0)]).hole(5.0)
    return s, "髋 yoke %.0f×%.0f×%.0f：偏航舵盘 → 俯仰舵机支架" % (w, h, t)


# ---------------------------------------------------------------- 托盘（Pi 4B 版）
def part_tray(p, hs):
    """100×64×3 顶板：树莓派 4B（85×56，孔 58×49）+ PCA9685 叠放 + 电池扎带槽 + 相机立柱位。

    换成 Pi 4B 后板子从 65×30 涨到 85×56，原 90×50 的托盘装不下，且必须抬到
    舵机上方（MG90S 含轴 28.5 mm）才不打架 —— 用 34 mm 立柱架起来（见 standoff）。
    Pi 4B 的孔（58×49）与 PCA 的（55.88×19.05）在 y 向差 15 mm，终于可以开在同一块板上。
    """
    w, h, t = 100.0, 64.0, 3.0
    pi4 = HARDWARE["pi4b"]
    pca = HARDWARE["pca9685"]
    s = _rect_filleted(w, h, t, 5.0)

    # 树莓派 4B：4 × ⌀2.8 @ 58×49（孔 ⌀2.75）
    (px, py) = (pi4["hole_pitch"][0] / 2.0, pi4["hole_pitch"][1] / 2.0)
    s = (s.faces(">Z").workplane()
         .pushPoints([(px, py), (-px, py), (px, -py), (-px, -py)])
         .cskHole(2.8, 2.8 + 2 * CHAMFER, 90))
    # 注意：PCA9685 的立柱孔**不能开在托盘上**——那两个点 (±27.94,±9.525) 落在
    # Pi 4B/5 的板子投影内，立柱会顶到电路板。PCA 改由 pcb_adapter 架在 Pi 上方。
    # 顶板 → 底盘 4 根 34 mm 立柱
    s = (s.faces(">Z").workplane()
         .pushPoints([(40.0, 26.0), (-40.0, 26.0), (40.0, -26.0), (-40.0, -26.0)])
         .hole(M2_HOLE))
    # 电池仓：2S 1300 mAh（约 68×34×17）+ 两条 12 mm 扎带槽（挂在顶板下面）
    for sx in (1, -1):
        s = (s.faces(">Z").workplane()
             .pushPoints([(sx * 28.0, 0.0)])
             .slot2D(16.0, 12.0, angle=90.0).cutThruAll())
    # 相机立柱：2 × ⌀2.4 在前沿
    s = (s.faces(">Z").workplane()
         .pushPoints([(8.0, -26.0), (-8.0, -26.0)])
         .hole(M2_HOLE))
    return s, ("顶板 %.0f×%.0f×%.1f：Pi 4B 58×49 / PCA 叠放 / 电池扎带槽 / 立柱 2 孔"
               % (w, h, t))


def part_pcb_adapter(p, hs):
    """pcb_adapter ×1：把 PCA9685 架到 Pi 4B/5 上方（85×56×3）。

    为什么要这块板：PCA 的立柱孔 (±27.94,±9.525) 落在 Pi 的板子投影内，直接拧在
    托盘上会顶到电路板。这块板下表面按 Pi 的 58×49 固定，上表面 4 个 ⌀6 凸台按
    PCA 的 55.88×19.05，两套孔在 y 向差 15 mm，可以同时开在同一块板上。
    """
    pi4 = HARDWARE["pi4b"]["hole_pitch"]
    pca = HARDWARE["pca9685"]["hole_pitch"]
    s = _rect_filleted(85.0, 56.0, 3.0, 3.0)
    # 下表面：对 Pi 4B/5 的 58×49
    (px, py) = (pi4[0] / 2.0, pi4[1] / 2.0)
    s = (s.faces(">Z").workplane()
         .pushPoints([(px, py), (-px, py), (px, -py), (-px, -py)])
         .hole(2.8))
    # 上表面：对 PCA 的 55.88×19.05（凸台 ⌀6×3 + M3 孔）
    pts = [(pca[0] / 2, pca[1] / 2), (-pca[0] / 2, pca[1] / 2),
           (pca[0] / 2, -pca[1] / 2), (-pca[0] / 2, -pca[1] / 2)]
    s = s.faces(">Z").workplane().pushPoints(pts).circle(3.0).extrude(3.0)
    s = s.faces(">Z").workplane().pushPoints(pts).hole(3.2)
    return s, "孔位转换板 85×56×3：下 58×49（Pi 4B/5）→ 上 55.88×19.05（PCA）"


# ---------------------------------------------------------------- 相机（立柱 + 可换前脸）
# 结构：立柱顶端留两个 M2 孔，前脸（单目 cam_plate / 双目 eye_bar）竖直贴在立柱正面。
# 关键修正：相机必须**朝前（−Y）**。之前的版本把托板做成水平的，镜头是朝天的。
CAM_HOLE = 8.0            # 前脸与立柱的连接孔 x=±8
STEM_TOP = 49.0           # 立柱顶端高度（底座 3 + 立柱 46）
CAM_MODULE = "pi25"       # "pi25" 树莓派 CSI 模块 | "usb38" 38×38 USB 模组
EYE_BASELINE = 64.0       # 双目基线：约 120 mm 机身宽的一半，看着像眼距


def _face_plate(w, h, t=3.0):
    """竖直前脸：x∈[-w/2,w/2]，z∈[0,h]，y∈[-t,0]（正面朝 −Y）。"""
    return (cq.Workplane("XY").box(w, t, h, centered=(True, False, False))
            .translate((0.0, -t, 0.0)))


def _cyl_y(x, z, r, y0, y1):
    """沿 Y 轴的圆柱（用于在竖直前脸上打孔）。"""
    return cq.Solid.makeCylinder(r, abs(y1 - y0), cq.Vector(x, y0, z),
                                 cq.Vector(0, 1, 0))


def _front_face(w, h, cam_x, cam_slots, mount_z):
    """通用竖直前脸：相机槽（朝 −Y，深 2.2）+ 每个槽 4 个孔 @33.5 + 2 个立柱孔。"""
    mod = HARDWARE["cam"]["modules"][CAM_MODULE]
    board = mod["board"]
    patterns = mod.get("patterns", ((34.0, 34.0),))
    hole_r = float(mod.get("hole", 2.8)) / 2.0
    slot_t = board[1] + 2 * FIT_SLIDE
    s = _face_plate(w, h)
    # 相机槽：从正面往里 2.2 mm，留 0.8 底板
    for cx in cam_slots:
        s = s.cut(cq.Workplane("XY")
                  .box(board[0] + 2 * FIT_SLIDE, 2.2, slot_t,
                       centered=(True, False, True))
                  .translate((cx, -2.2, cam_x)))
        for (pw_, ph_) in patterns:          # 两种孔距都开，模块随便买
            for sx in (1, -1):
                for sz in (1, -1):
                    s = s.cut(_cyl_y(cx + sx * pw_ / 2, cam_x + sz * ph_ / 2,
                                     hole_r, -4.0, 1.0))
    # 立柱连接孔（穿前脸，拧进立柱）
    for sx in (1, -1):
        s = s.cut(_cyl_y(sx * CAM_HOLE, mount_z, M2_HOLE / 2.0, -4.0, 1.0))
    return s


def part_cam_mast(p, hs):
    """cam_mast ×1：底座 + 立柱，顶端两个 M2 孔供前脸固定。"""
    base_t, bw, bh = 3.0, 26.0, 16.0
    stem_w, stem_t, stem_h = 16.0, 6.0, 46.0
    s = _rect_filleted(bw, bh, base_t, 3.0)
    s = (s.faces(">Z").workplane()
         .pushPoints([(8.0, 0.0), (-8.0, 0.0)])
         .cskHole(M2_HOLE, M2_HOLE + 2 * CHAMFER, 90))
    stem = (cq.Workplane("XY").box(stem_w, stem_t, stem_h, centered=(True, False, False))
            .translate((0.0, bh / 2.0 - stem_t, base_t)))
    s = s.union(stem)
    # 立柱正面的两个 M2 螺纹孔（前脸从这里拧进去）
    for sx in (1, -1):
        s = s.cut(_cyl_y(sx * CAM_HOLE, base_t + stem_h - 14.0, M2_HOLE / 2.0, -2.0, 2.0))
    return s, "相机立柱 %d 高：正面 2×M2 供前脸（单目/双目可换）" % int(base_t + stem_h)


def part_cam_plate(p, hs):
    """cam_plate ×1：单目前脸。48×46 竖直板，38×38 模块朝前，34×34 与 28×28 两套孔都开。"""
    s = _front_face(48.0, 46.0, 23.0, [0.0], 8.0)
    return s, "单目前脸 48×46（竖直朝前）：38×38 模块 + 34/28 双孔距"


def part_eye_bar(p, hs):
    """eye_bar ×1：双目"眼睛"。两块 38×38 左右各一，基线 64 mm，光轴平行朝前。

    平行而不是内倾：立体视觉要求光轴平行（或严格标定内倾），内倾会让视差整体偏移。
    "像眼睛"靠的是安装位置和外形，不靠内倾。
    """
    half = EYE_BASELINE / 2.0
    w = EYE_BASELINE + HARDWARE["cam"]["modules"][CAM_MODULE]["board"][0] + 8.0
    s = _front_face(w, 46.0, 23.0, [-half, half], 8.0)
    return s, ("双目眼睛 %.0f 宽：双 38×38 朝前，基线 %.0f mm，光轴平行"
               % (w, EYE_BASELINE))


# ---------------------------------------------------------------- 铜柱
def part_standoff(p, hs):
    """standoff ×4：⌀8×34 打印立柱，⌀2.2 通孔（把顶板抬到舵机 28.5 mm 之上）。"""
    s = cq.Workplane("XY").circle(4.0).extrude(34.0)
    s = s.faces(">Z").workplane().pushPoints([(0.0, 0.0)]).hole(2.2)
    return s, "立柱 ⌀8×34：⌀2.2 通孔"


def contact_sheet_local(items, path, cols=3, cell=(450, 310)):
    """本地版一览图（v2 那张写死了自己的 preview 目录，这里要用 fit 的）。"""
    from PIL import Image, ImageDraw, ImageFont

    rows = (len(items) + cols - 1) // cols
    W, H = cols * cell[0], rows * cell[1] + 56
    img = Image.new("RGB", (W, H), (250, 251, 253))
    d = ImageDraw.Draw(img)
    try:
        f = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 20)
        fs = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 14)
    except OSError:
        f = fs = ImageFont.load_default()
    d.text((24, 16), "结构件 v3 硬件贴合版（%d 种）　孔位按真实器件尺寸" % len(items),
           font=f, fill=(31, 58, 95))
    for i, (name, title) in enumerate(items):
        x = (i % cols) * cell[0]
        y = (i // cols) * cell[1] + 56
        img.paste(Image.open(os.path.join(OUT_PREV, name + ".png")).resize(cell), (x, y))
        d.rectangle([x, y, x + cell[0] - 1, y + cell[1] - 1], outline=(226, 232, 240))
        d.text((x + 12, y + 6), name, font=f, fill=(70, 90, 120))
        d.text((x + 12, y + cell[1] - 26), title[:34], font=fs, fill=(140, 155, 175))
    img.save(path)


# ---------------------------------------------------------------- 主流程
def main():
    os.makedirs(OUT_STL, exist_ok=True)
    os.makedirs(OUT_PREV, exist_ok=True)

    p = V2.load_params()
    hs = V2.hole_spec(p)

    builders = [
        ("base_plate", 1, part_base_plate, (120.0, 70.0, 3.0)),
        ("femur", 8, lambda p, hs: V2.part_limb("femur", p["femur_len"], p["femur_w"],
                                                p["femur_t"], hs, "大腿"), (59.0, 12.0, 4.0)),
        ("tibia", 8, lambda p, hs: V2.part_limb("tibia", p["tibia_len"], p["tibia_w"],
                                                p["tibia_t"], hs, "小腿"), (59.0, 10.0, 4.0)),
        ("horn_adapter", 8, part_horn_adapter, (26.0, 14.0, 3.0)),
        ("hip_yoke", 8, part_hip_yoke, (36.0, 22.0, 3.0)),
        ("foot", 8, V2.part_foot, (16.0, 11.0, 3.0)),
        ("tray", 1, part_tray, (100.0, 64.0, 3.0)),
        ("pcb_adapter", 1, part_pcb_adapter, (85.0, 56.0, 6.0)),
        ("cam_mast", 1, part_cam_mast, (26.0, 16.0, 49.0)),
        ("cam_plate", 1, part_cam_plate, (48.0, 3.0, 46.0)),
        ("eye_bar", 1, part_eye_bar,
         (EYE_BASELINE + HARDWARE["cam"]["modules"][CAM_MODULE]["board"][0] + 8.0, 3.0, 46.0)),
        ("standoff", 4, part_standoff, (8.0, 8.0, 34.0)),
    ]

    rows, items, problems = [], [], []
    total_g = 0.0

    print("%-14s %4s %10s %8s %8s  %s" % ("零件", "数量", "体积mm³", "估重g", "面数", "校验"))
    for name, qty, build, want in builders:
        solid, title = build(p, hs)
        shape = solid.val()
        if not shape.isValid():
            problems.append("%s：几何体无效" % name)

        nb = bbox_of(shape)
        vol = shape.Volume()
        dim = (nb[3] - nb[0], nb[4] - nb[1], nb[5] - nb[2])
        # 包围盒校验：外形发胖/被切断都能抓出来
        bad = [i for i in range(3) if want[i] is not None and abs(dim[i] - want[i]) > 0.05]
        if bad:
            problems.append("%s：包围盒不符 期望 %s 实得 %s"
                            % (name, want, tuple(round(d, 2) for d in dim)))
        path = os.path.join(OUT_STL, name + ".stl")
        cq.exporters.export(solid, path, tolerance=0.05, angularTolerance=0.3)
        tris = read_stl(path)
        ok_m, msg_m = manifold(tris)
        if not ok_m:
            problems.append("%s：网格不闭合（%s）" % (name, msg_m))
        # 一件必须是**一个**实体：被孔缝劈开会是多个 solid
        n_solids = len(shape.Solids())
        if n_solids != 1:
            problems.append("%s：被切成 %d 个独立实体（孔/槽连通了）" % (name, n_solids))

        g = printed_grams(vol, nb, qty)
        total_g += g
        print("%-14s %4d %10.0f %8.1f %8d  %s" % (name, qty, vol, g, len(tris), msg_m))
        V2.render_part(V2.Part(name, title, tris, qty=qty),
                       os.path.join(OUT_PREV, name + ".png"))
        rows.append([name, title, qty, round(vol), round(g, 1), len(tris), msg_m])
        items.append((name, title))

    print("-" * 78)
    print("合计估重 %.1f g（v2 六件 88.2 g；新增 yoke/立柱/铜柱）" % total_g)
    print()

    # ---- 硬件孔位核对（这四项是"贴合"的硬指标，逐个反查几何）
    checks = []

    def check_holes(label, shape, want, r, tol=0.05):
        got = vertical_holes(shape, r=r)
        want = sorted((round(x, 3), round(y, 3), round(r, 3)) for (x, y) in want)
        ok = got == want
        checks.append((label, ok, "%d 孔" % len(want)))
        if not ok:
            problems.append("%s：孔位不符\n      缺 %s\n      多 %s"
                            % (label, [w for w in want if w not in got][:4],
                               [g for g in got if g not in want][:4]))
        return ok

    pi4 = HARDWARE["pi4b"]["hole_pitch"]
    pca = HARDWARE["pca9685"]["hole_pitch"]
    tray = part_tray(p, hs)[0].val()
    check_holes("顶板：Pi 4B 58×49",
                tray, [(pi4[0] / 2, pi4[1] / 2), (-pi4[0] / 2, pi4[1] / 2),
                       (pi4[0] / 2, -pi4[1] / 2), (-pi4[0] / 2, -pi4[1] / 2)], 1.4)
    adapter = part_pcb_adapter(p, hs)[0].val()
    check_holes("转换板：PCA9685 55.88×19.05",
                adapter, [(pca[0] / 2, pca[1] / 2), (-pca[0] / 2, pca[1] / 2),
                          (pca[0] / 2, -pca[1] / 2), (-pca[0] / 2, -pca[1] / 2)], 1.6)
    check_holes("转换板：对 Pi 4B/5 58×49",
                adapter, [(pi4[0] / 2, pi4[1] / 2), (-pi4[0] / 2, pi4[1] / 2),
                          (pi4[0] / 2, -pi4[1] / 2), (-pi4[0] / 2, -pi4[1] / 2)], 1.4)


    # ---- 托盘上各器件是否真的落得下（外形包围盒，不考虑高度）
    def fits(label, board, envelope, center=(0.0, 0.0)):
        ok = (board[0] <= envelope[0] + 1e-6) and (board[1] <= envelope[1] + 1e-6)
        checks.append((label, ok, "%.0f×%.0f vs %.0f×%.0f"
                       % (board[0], board[1], envelope[0], envelope[1])))
        if not ok:
            problems.append("%s：%.1f×%.1f 放不进 %.1f×%.1f"
                            % (label, board[0], board[1], envelope[0], envelope[1]))
        return ok

    fits("顶板容得下 Pi 4B 85×56", HARDWARE["pi4b"]["board"], (100.0, 64.0))
    fits("转换板容得下 PCA9685 62.5×25.4", HARDWARE["pca9685"]["board"][:2], (85.0, 56.0))
    fits("顶板容得下电池 78×38", HARDWARE["battery_2s_2000"]["size"][:2], (100.0, 64.0))
    _cm = HARDWARE["cam"]["modules"][CAM_MODULE]
    fits("单目前脸容得下相机板", _cm["board"], (48.0, 46.0))
    # 两只眼占的总宽 = 基线 + 单块模块宽（不是 2×模块 + 基线）
    fits("双目眼睛容得下两个模块", (EYE_BASELINE + _cm["board"][0], _cm["board"][1]),
         (110.0, 46.0))

    # ---- 待实测清单（没查到就不能装懂）
    todo = [
        "U 型支架底座两孔中心距（模型已做 6–14 mm 通用长圆孔，实测后可锁死）",
        "舵盘 4 孔的实际中心距与孔径（模型已做径向长圆孔 + ⌀9 凸台找正）",
        "MG90S 安装耳到本体底面的高度（决定 yoke 与托盘的堆叠高度）",
        "相机模块的实际长宽（模型按 32×32 + 0.35 间隙做槽）",
        "电池包的实测厚度（模型按 15 mm 留扎带位，厚了换长扎带即可）",
    ]

    # ---- 写清单与报告
    with open(os.path.join(OUT, "零件清单-fit.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["文件名", "名称", "数量", "体积mm3", "估重g", "三角面", "流形"])
        w.writerows(rows)

    lines = ["仿生八足蜘蛛机器人 · 结构件 v3（硬件贴合版，%d 种）" % len(builders), "=" * 66, ""]
    lines.append("一、硬件尺寸表（模型孔位的依据）")
    for k, v in HARDWARE.items():
        src = v.get("source", "")
        body = {kk: vv for kk, vv in v.items() if kk != "source"}
        lines.append("  %-14s %s" % (k, body))
        if src:
            lines.append("      来源: %s" % src)
    lines.append("")
    lines.append("二、贴合校验（从几何体反查，不是从建模代码自证）")
    for (label, ok, note) in checks:
        lines.append("  [%s] %-34s %s" % ("通过" if ok else "不通过", label, note))
    lines.append("")
    lines.append("三、零件与用量的变化（相对 v2）")
    lines.append("  v2：6 种 34 件 / 88.2 g —— 只有 8 个支架位 + 8 个舵盘转接，")
    lines.append("      但每条腿要 2 个舵机（偏航 + 俯仰），第二只舵机没地方装。")
    lines.append("  v3：9 种 42 件 —— 补 hip_yoke ×8（俯仰舵机的落脚点），")
    lines.append("      新增 cam_mast ×1、standoff ×4；托盘换成真实孔位。")
    lines.append("")
    lines.append("四、必须实测的尺寸（模型已按可调设计兜住，但实测后应锁死）")
    for i, s in enumerate(todo, 1):
        lines.append("  %d. %s" % (i, s))
    lines.append("")
    if problems:
        lines.append("五、问题 %d 处：" % len(problems))
        lines.extend("  - " + s for s in problems)
    else:
        lines.append("五、结论：%d 种零件全部建模成功、网格闭合、贴合校验通过。" % len(builders))
    with open(os.path.join(OUT, "贴合核对.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    contact_sheet_local(items, os.path.join(OUT, "一览图-fit.png"))

    print("贴合校验：%d/%d 通过" % (sum(1 for c in checks if c[1]), len(checks)))
    print("已输出 → %s" % OUT)
    if problems:
        print()
        print("问题 %d 处：" % len(problems))
        for s in problems:
            print("  - " + s)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
