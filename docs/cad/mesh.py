# -*- coding: utf-8 -*-
"""零依赖参数化网格 + STL 导出。

为什么自己写：pip 装不了 CadQuery/trimesh，而结构件必须“生成得出来、打印得出来”。
这里的零件只有一类形状——**带圆孔的矩形板**（底盘、大腿、小腿、舵盘转接、足端、卷线支架）。
做法：按 y 分行 → 行间整条实心 → 行内按 x 切成实心段与孔格 → 孔格用四角扇面三角化。
不需要布尔运算，不会自交，孔壁是精确圆柱面。

坐标：毫米；z 从 0 到 t（板厚），底面贴热床。
"""
from __future__ import annotations

import math
import os
import struct
from dataclasses import dataclass, field
from typing import Dict, List, Sequence, Tuple

Vec = Tuple[float, float, float]
Tri = Tuple[Vec, Vec, Vec]


def quad(a: Vec, b: Vec, c: Vec, d: Vec) -> List[Tri]:
    return [(a, b, c), (a, c, d)]


def _normal(t: Tri) -> Vec:
    ax, ay, az = t[1][0] - t[0][0], t[1][1] - t[0][1], t[1][2] - t[0][2]
    bx, by, bz = t[2][0] - t[0][0], t[2][1] - t[0][1], t[2][2] - t[0][2]
    nx, ny, nz = ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx
    n = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
    return (nx / n, ny / n, nz / n)


def _area(t: Tri) -> float:
    ax, ay, az = t[1][0] - t[0][0], t[1][1] - t[0][1], t[1][2] - t[0][2]
    bx, by, bz = t[2][0] - t[0][0], t[2][1] - t[0][1], t[2][2] - t[0][2]
    cx = ay * bz - az * by
    cy = az * bx - ax * bz
    cz = ax * by - ay * bx
    return 0.5 * math.sqrt(cx * cx + cy * cy + cz * cz)


def flip(t: Tri) -> Tri:
    return (t[0], t[2], t[1])


# ---------------------------------------------------------------- 带孔板
def plate_with_holes(w: float, h: float, t: float,
                     holes: Sequence[Tuple[float, float, float]],
                     seg: int = 28) -> List[Tri]:
    """矩形板（中心在原点）开若干互不重叠的圆孔。

    做法：把 x、y 方向所有“孔的边缘 / 孔心”都作为切分线，形成一个网格；
    落在孔外接正方形内的格子交给四角扇面，其余格子是两个三角形。
    因为所有相邻面共用同一组切分线，不会出现 T 型接点，网格是闭合流形。
    """
    if seg % 4:
        raise ValueError("seg 必须是 4 的倍数")
    x0, x1, y0, y1 = -w / 2.0, w / 2.0, -h / 2.0, h / 2.0
    hs = [tuple(map(float, p)) for p in holes]
    z0, z1 = 0.0, float(t)

    xcuts = {x0, x1}
    ycuts = {y0, y1}
    for (cx, cy, r) in hs:
        xcuts.update((cx - r, cx, cx + r))
        ycuts.update((cy - r, cy, cy + r))
    xs = sorted(xcuts)
    ys = sorted(ycuts)

    # 安全校验：别的孔的切分线如果穿过这个孔的外接正方形，会在顶面留下 T 型接点，
    # 网格就不闭合了。这里提前报错，而不是生成一个坏 STL。
    for (cx, cy, r) in hs:
        for x in xs:
            if cx - r + 1e-9 < x < cx + r - 1e-9 and abs(x - cx) > 1e-9:
                raise ValueError(
                    "孔 (%.2f, %.2f, r=%.2f) 的方框内有外来竖切分线 x=%.2f；"
                    "请让同一板上所有孔的半径一致，或错开孔位" % (cx, cy, r, x))
        for y in ys:
            if cy - r + 1e-9 < y < cy + r - 1e-9 and abs(y - cy) > 1e-9:
                raise ValueError(
                    "孔 (%.2f, %.2f, r=%.2f) 的方框内有外来横切分线 y=%.2f；"
                    "请让同一板上所有孔的半径一致，或错开孔位" % (cx, cy, r, y))

    def in_hole_square(px, py):
        for (cx, cy, r) in hs:
            if abs(px - cx) < r - 1e-9 and abs(py - cy) < r - 1e-9:
                return (cx, cy, r)
        return None

    tris: List[Tri] = []
    # 顶面 / 底面网格
    for i in range(len(xs) - 1):
        for j in range(len(ys) - 1):
            xa, xb, ya, yb = xs[i], xs[i + 1], ys[j], ys[j + 1]
            if in_hole_square((xa + xb) / 2, (ya + yb) / 2):
                continue
            tris.extend(quad((xa, ya, z1), (xb, ya, z1), (xb, yb, z1), (xa, yb, z1)))
            tris.extend(quad((xa, ya, z0), (xa, yb, z0), (xb, yb, z0), (xb, ya, z0)))

    # 孔格：四角扇面
    for (cx, cy, r) in hs:
        for (sx, sy) in ((1, 1), (-1, 1), (-1, -1), (1, -1)):
            corner = (cx + sx * r, cy + sy * r)
            if sx > 0 and sy > 0:
                a0, a1 = math.pi / 2, 0.0
            elif sx < 0 and sy > 0:
                a0, a1 = math.pi / 2, math.pi
            elif sx < 0 and sy < 0:
                a0, a1 = 3 * math.pi / 2, math.pi
            else:
                a0, a1 = 3 * math.pi / 2, 2 * math.pi
            n = seg // 4
            pts = []
            for k in range(n + 1):
                a = a0 + (a1 - a0) * k / n
                pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
            for k in range(n):
                p, q = pts[k], pts[k + 1]
                tris.append(((corner[0], corner[1], z1), (p[0], p[1], z1), (q[0], q[1], z1)))
                tris.append(((corner[0], corner[1], z0), (q[0], q[1], z0), (p[0], p[1], z0)))

    # 外壁：沿切分线分段，保证与顶/底面顶点一致
    for k in range(len(ys) - 1):
        ya, yb = ys[k], ys[k + 1]
        tris.extend(quad((x0, ya, z0), (x0, yb, z0), (x0, yb, z1), (x0, ya, z1)))
        tris.extend(quad((x1, yb, z0), (x1, ya, z0), (x1, ya, z1), (x1, yb, z1)))
    for k in range(len(xs) - 1):
        xa, xb = xs[k], xs[k + 1]
        tris.extend(quad((xb, y0, z0), (xa, y0, z0), (xa, y0, z1), (xb, y0, z1)))
        tris.extend(quad((xa, y1, z0), (xb, y1, z0), (xb, y1, z1), (xa, y1, z1)))

    # 孔壁
    for (cx, cy, r) in hs:
        ring = [(cx + r * math.cos(-2 * math.pi * i / seg),
                 cy + r * math.sin(-2 * math.pi * i / seg)) for i in range(seg)]
        for i in range(seg):
            a, b = ring[i], ring[(i + 1) % seg]
            tris.extend(quad((a[0], a[1], z0), (b[0], b[1], z0),
                             (b[0], b[1], z1), (a[0], a[1], z1)))

    tris = [x for x in tris if _area(x) > 1e-9]
    return _orient(tris, hs, t)


def _orient(tris: List[Tri], holes, t: float) -> List[Tri]:
    """按位置关系矫正法向：顶面 +z、底面 −z、外壁朝外、孔壁朝孔心。"""
    out: List[Tri] = []
    eps = 1e-6
    for tri in tris:
        n = _normal(tri)
        zs = [p[2] for p in tri]
        if all(abs(z - t) < eps for z in zs):          # 顶面
            out.append(tri if n[2] > 0 else flip(tri))
            continue
        if all(abs(z) < eps for z in zs):              # 底面
            out.append(tri if n[2] < 0 else flip(tri))
            continue
        # 侧壁：判断属于哪个孔
        cx = sum(p[0] for p in tri) / 3.0
        cy = sum(p[1] for p in tri) / 3.0
        owner = None
        for (hx, hy, hr) in holes:
            if abs(math.hypot(cx - hx, cy - hy) - hr) < 0.6:
                owner = (hx, hy)
                break
        if owner is not None:
            to_axis = (owner[0] - cx, owner[1] - cy, 0.0)
            dot = n[0] * to_axis[0] + n[1] * to_axis[1]
            out.append(tri if dot > 0 else flip(tri))
        else:
            outward = (cx, cy, 0.0)
            dot = n[0] * outward[0] + n[1] * outward[1]
            out.append(tri if dot > 0 else flip(tri))
    return out


@dataclass
class Part:
    name: str
    title: str
    tris: List[Tri] = field(default_factory=list)
    qty: int = 1
    note: str = ""

    def volume_mm3(self) -> float:
        v = 0.0
        for (a, b, c) in self.tris:
            v += (a[0] * (b[1] * c[2] - b[2] * c[1])
                  - a[1] * (b[0] * c[2] - b[2] * c[0])
                  + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6.0
        return v

    def bbox(self):
        xs = [p[0] for t in self.tris for p in t]
        ys = [p[1] for t in self.tris for p in t]
        zs = [p[2] for t in self.tris for p in t]
        return (min(xs), min(ys), min(zs), max(xs), max(ys), max(zs))

    def translate(self, dx=0.0, dy=0.0, dz=0.0) -> "Part":
        self.tris = [tuple((p[0] + dx, p[1] + dy, p[2] + dz) for p in tri) for tri in self.tris]
        return self


# ---------------------------------------------------------------- 自检
def check_manifold(tris: List[Tri], tol: float = 1e-3) -> Tuple[bool, str]:
    def key(p):
        return (round(p[0] / tol), round(p[1] / tol), round(p[2] / tol))

    edges: Dict[Tuple, int] = {}
    for (a, b, c) in tris:
        for (u, v) in ((a, b), (b, c), (c, a)):
            ku, kv = key(u), key(v)
            if ku == kv:
                return False, "退化边"
            edges[(ku, kv)] = edges.get((ku, kv), 0) + 1
    for (u, v), cnt in edges.items():
        if cnt != 1:
            return False, "同向重复边 %d 次" % cnt
        if (v, u) not in edges:
            return False, "缺少反向配对边"
    return True, "ok"


def stl_binary(tris: List[Tri], path: str, name: str = "part") -> None:
    with open(path, "wb") as f:
        f.write(("dsh-cad " + name).ljust(80, "\0").encode("ascii")[:80])
        f.write(struct.pack("<I", len(tris)))
        for tri in tris:
            n = _normal(tri)
            f.write(struct.pack("<12fH", n[0], n[1], n[2],
                                *tri[0], *tri[1], *tri[2], 0))
