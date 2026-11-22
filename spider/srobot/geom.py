# -*- coding: utf-8 -*-
"""二维几何工具：凸包、点是否在多边形内、到多边形边界的带符号距离。

支撑多边形判据（论文里写的那条“重心投影必须落在支撑多边形内”）就用这里实现，
margin > 0 表示重心在支撑多边形内，数值等于到最近边的距离（米）。
"""
from __future__ import annotations

import math
from typing import List, Sequence, Tuple

Point = Tuple[float, float]


def convex_hull(points: Sequence[Point]) -> List[Point]:
    """Andrew monotone chain，返回逆时针凸包。"""
    pts = sorted(set((round(x, 9), round(y, 9)) for x, y in points))
    if len(pts) <= 2:
        return list(pts)

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def polygon_area(poly: Sequence[Point]) -> float:
    if len(poly) < 3:
        return 0.0
    s = 0.0
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return abs(s) * 0.5


def _seg_distance(p: Point, a: Point, b: Point) -> float:
    ax, ay = a
    bx, by = b
    px, py = p
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    if L2 < 1e-12:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def point_in_polygon(p: Point, poly: Sequence[Point]) -> bool:
    """射线法，适用于任意简单多边形。"""
    x, y = p
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            xin = (x2 - x1) * (y - y1) / (y2 - y1 + 1e-12) + x1
            if x < xin:
                inside = not inside
    return inside


def polygon_margin(p: Point, poly: Sequence[Point]) -> float:
    """带符号距离：重心在内部为正（到最近边），外部为负。"""
    if len(poly) < 3:
        if not poly:
            return -1.0
        return -min(math.hypot(p[0] - q[0], p[1] - q[1]) for q in poly)
    d = min(_seg_distance(p, poly[i], poly[(i + 1) % len(poly)]) for i in range(len(poly)))
    return d if point_in_polygon(p, poly) else -d


def centroid(points: Sequence[Point]) -> Point:
    if not points:
        return (0.0, 0.0)
    return (sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points))
