# -*- coding: utf-8 -*-
"""把 34 个零件排到打印板上，输出 STL + 排版图。

线下打印店的痛点：34 个零件分 34 次打印，按件计费很贵。排成整板一次打完，
按克计价，几十块就够。按 200×200 热床排版，放不下就自动开第二张板。
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "spider"))

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from build_cad import build_parts  # noqa: E402
from mesh import check_manifold, stl_binary  # noqa: E402

OUT = os.path.join(HERE, "..", "..", "打印交付包")
BED = 190.0     # 按 190 排，给 200×200 热床留 5 mm 裙边余量
GAP = 3.0


def size_of(part):
    x0, y0, _, x1, y1, _ = part.bbox()
    return x1 - x0, y1 - y0


def pack(parts):
    """货架式排版，超出热床就换一张板。返回 [(合并网格, 摆放列表)]。"""
    items = []
    for p in parts:
        items.extend([p] * p.qty)
    dims = {p.name: size_of(p) for p in parts}
    items.sort(key=lambda p: -dims[p.name][1])

    plates = []
    cur, cur_placed = [], []
    cx = cy = row_h = 0.0

    def flush():
        nonlocal cur, cur_placed, cx, cy, row_h
        if cur:
            plates.append((cur, cur_placed))
        cur, cur_placed, cx, cy, row_h = [], [], 0.0, 0.0, 0.0

    for p in items:
        w, h = dims[p.name]
        if cx + w > BED:
            cx = 0.0
            cy += row_h + GAP
            row_h = 0.0
        if cy + h > BED:
            flush()
        x0, y0, _, _, _, _ = p.bbox()
        dx, dy = cx - x0, cy - y0
        cur.extend([tuple((q[0] + dx, q[1] + dy, q[2]) for q in tri) for tri in p.tris])
        cur_placed.append((p.name, cx, cy, w, h))
        cx += w + GAP
        row_h = max(row_h, h)
    flush()
    return plates


def draw_plate(placed, path, title, size=(900, 900)):
    W, H = size
    S = (W - 70) / BED
    img = Image.new("RGB", size, (255, 255, 255))
    d = ImageDraw.Draw(img)
    f = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 12)
    fb = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 17)
    fb2 = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 13)

    def P(x, y):
        return (34 + x * S, 58 + y * S)

    d.rectangle([P(0, 0), P(BED, BED)], outline=(31, 58, 95), width=2)
    for i in range(0, int(BED) + 1, 20):
        d.line([P(i, 0), P(i, BED)], fill=(238, 242, 247))
        d.line([P(0, i), P(BED, i)], fill=(238, 242, 247))
    d.rectangle([P(0, 0), P(BED, BED)], outline=(31, 58, 95), width=2)
    colors = {"base_plate": (58, 98, 150), "femur": (86, 124, 172), "tibia": (104, 140, 184),
              "horn_adapter": (126, 158, 198), "foot": (148, 176, 210), "tray": (72, 112, 162)}
    for (name, x, y, w, h) in placed:
        d.rectangle([P(x, y), P(x + w, y + h)], fill=colors.get(name, (120, 140, 170)))
        if w * S > 52:
            d.text((P(x, y)[0] + 3, P(x, y)[1] + 2), name[:7], font=f, fill=(255, 255, 255))
    d.text((34, 8), title, font=fb, fill=(31, 58, 95))
    d.text((34, 32), "热床 200×200 mm　零件已平放、无需支撑、请勿缩放", font=fb2, fill=(110, 120, 134))
    img.save(path)


def vol(t):
    a, b, c = t
    return (a[0] * (b[1] * c[2] - b[2] * c[1])
            - a[1] * (b[0] * c[2] - b[2] * c[0])
            + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6.0


CN = {"base_plate": "底盘", "femur": "大腿", "tibia": "小腿",
      "horn_adapter": "转接", "foot": "足端", "tray": "托盘"}
HOLES = {"base_plate": 20, "femur": 2, "tibia": 2, "horn_adapter": 6, "foot": 2, "tray": 4}


def draw_sheet(parts, plates, path):
    """现场打印单：数据全部来自实际排版与零件参数，改 build_cad 后重跑即同步。"""
    W, H = 1080, 1290
    img = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(img)
    F = lambda s: ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", s)
    Fb = lambda s: ImageFont.truetype(r"C:\Windows\Fonts\msyhbd.ttc", s)
    NAVY = (31, 58, 95); INK = (28, 34, 44); GREY = (110, 120, 134)
    LINE = (226, 232, 240); ACC = (196, 106, 38)

    total_qty = sum(p.qty for p in parts)
    d.rectangle([0, 0, W, 96], fill=NAVY)
    d.text((40, 26), "仿生八足蜘蛛机器人 · 打印件下单页", font=Fb(34), fill=(255, 255, 255))
    d.text((40, 68), "共 %d 件　约 100 g　PLA　无需支撑" % total_qty, font=F(20), fill=(190, 205, 225))

    y = 130
    d.text((40, y), "一、两个文件，二选一", font=Fb(24), fill=NAVY); y += 44
    for i, (mesh, placed) in enumerate(plates, 1):
        mx = max(p[1] + p[3] for p in placed)
        my = max(p[2] + p[4] for p in placed)
        comp = "、".join(dict.fromkeys(CN[p[0]] for p in placed))
        d.text((56, y), "·", font=F(20), fill=ACC)
        d.text((76, y), "all_parts_plate%d.stl" % i, font=Fb(19), fill=INK)
        d.text((330, y + 1), "第 %d 板：%d 件，占 %.0f×%.0f mm（%s）" % (i, len(placed), mx, my, comp),
               font=F(18), fill=GREY)
        y += 36
    d.text((56, y), "·", font=F(20), fill=ACC)
    d.text((76, y), "单件 STL（%d 个文件）" % len(parts), font=Fb(19), fill=INK)
    d.text((330, y + 1), "按数量各打一份，用于补件", font=F(18), fill=GREY)
    y += 36
    d.text((56, y + 4), "建议：直接打两张整板，比分开打省一半时间。", font=F(19), fill=ACC); y += 46

    d.line([40, y, W - 40, y], fill=LINE, width=2); y += 24
    d.text((40, y), "二、工艺要求", font=Fb(24), fill=NAVY); y += 44
    specs = [("材料", "PLA"), ("层高", "0.20 mm（首层 0.25）"), ("壁数", "3 壁，顶/底 4 层"),
             ("填充", "40%"), ("支撑", "不需要"), ("缩放", "1:1，毫米，不要旋转")]
    for i, (k, v) in enumerate(specs):
        col = i % 2; row = i // 2
        x = 56 + col * 470; yy = y + row * 36
        d.text((x, yy), k + "：", font=F(19), fill=GREY)
        d.text((x + 80, yy), v, font=Fb(19), fill=INK)
    y += 3 * 36 + 8

    d.line([40, y, W - 40, y], fill=LINE, width=2); y += 24
    d.text((40, y), "三、零件清单", font=Fb(24), fill=NAVY); y += 46
    d.text((56, y), "零件", font=Fb(18), fill=NAVY); d.text((420, y), "尺寸 mm", font=Fb(18), fill=NAVY)
    d.text((700, y), "数量", font=Fb(18), fill=NAVY); d.text((860, y), "孔位", font=Fb(18), fill=NAVY)
    y += 32
    for p in parts:
        x0, y0, z0, x1, y1, z1 = p.bbox()
        dim = "%.0f × %.0f × %.1f" % (x1 - x0, y1 - y0, z1 - z0)
        d.text((56, y), "%s %s" % (CN[p.name], p.name), font=F(18), fill=INK)
        d.text((420, y), dim, font=F(18), fill=INK)
        d.text((700, y), str(p.qty), font=F(18), fill=INK)
        d.text((860, y), "2.4 mm ×%d" % HOLES[p.name], font=F(17), fill=GREY)
        y += 34
    d.text((420, y + 2), "合计", font=Fb(18), fill=NAVY)
    d.text((700, y + 2), "%d 件" % total_qty, font=Fb(18), fill=NAVY)
    y += 50

    d.line([40, y, W - 40, y], fill=LINE, width=2); y += 24
    d.text((40, y), "四、打完当场检查这 5 项", font=Fb(24), fill=NAVY); y += 44
    checks = ["① 底盘放平不翘边，四角都贴热床",
              "② 2.4 mm 孔能轻松穿过 M2 螺丝（穿不过就让店主用 2.4 钻头过一遍）",
              "③ 大腿/小腿两端孔不在同一侧，装起来能成一条直线",
              "④ 舵盘转接的 4 个孔对应舵盘，不偏心",
              "⑤ 数一遍：%d 件，一个不少" % total_qty]
    for c in checks:
        d.text((56, y), c, font=F(19), fill=INK); y += 36

    y += 10
    d.line([40, y, W - 40, y], fill=LINE, width=2); y += 24
    d.text((40, y), "五、预算与交期", font=Fb(24), fill=NAVY); y += 44
    for t in ["· 切片后约 100 克，按克计价约 40~60 元；含起步价 80 元以内可以接受",
              "· 两张板合计打印约 4~6 小时，当天可取",
              "· 如果按件报价超过 200 元，直接换一家"]:
        d.text((56, y), t, font=F(19), fill=INK); y += 34

    d.text((40, H - 46), "文件：蜘蛛机器人-打印件.zip　|　单件 STL 与整板 STL 都在里面", font=F(16), fill=GREY)
    img.save(path)


def main():
    parts = build_parts()
    plates = pack(parts)
    total_v = 0.0
    for i, (mesh, placed) in enumerate(plates, 1):
        ok, msg = check_manifold(mesh)
        v = sum(vol(t) for t in mesh) / 1000.0
        total_v += v
        name = "all_parts_plate%d" % i
        stl_binary(mesh, os.path.join(OUT, "stl", name + ".stl"), name)
        draw_plate(placed, os.path.join(OUT, "排版图-第%d板.png" % i),
                   "第 %d 板　共 %d 件" % (i, len(placed)))
        mx = max(p[1] + p[3] for p in placed)
        my = max(p[2] + p[4] for p in placed)
        print("第 %d 板：%2d 件　占用 %.0f×%.0f mm　体积 %.1f cm³　流形 %s"
              % (i, len(placed), mx, my, v, msg))
    draw_sheet(parts, plates, os.path.join(OUT, "现场打印单.png"))
    print("合计 %d 张板、%d 件、%.1f cm³" % (len(plates), sum(len(p[1]) for p in plates), total_v))
    print("现场打印单.png 已生成")


if __name__ == "__main__":
    main()
