# -*- coding: utf-8 -*-
"""跟踪、单目测距与感知流水线。

跟踪：IoU 匹配的极简关联（够用且可解释；ByteTrack 只是在低分框上多做一层，
本项目每帧目标数 ≤3，用不上）。
测距：相似三角形 d = f·H / h，H 取类别典型高度，误差随目标被遮挡/倾斜而增大。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from PIL import Image

from .detector import Detection, DetectorBase


@dataclass
class Track:
    tid: int
    cls_name: str
    box: Tuple[int, int, int, int]
    color: str = ""
    age: int = 0
    miss: int = 0
    conf: float = 0.0

    def update(self, d: Detection) -> None:
        self.box = d.box
        self.cls_name = d.cls_name
        self.color = d.color or self.color
        self.conf = d.conf
        self.age += 1
        self.miss = 0


def iou(a: Sequence[float], b: Sequence[float]) -> float:
    x1 = max(a[0], b[0]); y1 = max(a[1], b[1])
    x2 = min(a[2], b[2]); y2 = min(a[3], b[3])
    w = max(0.0, x2 - x1); h = max(0.0, y2 - y1)
    inter = w * h
    area_a = max(0.0, (a[2] - a[0]) * (a[3] - a[1]))
    area_b = max(0.0, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / max(1e-9, area_a + area_b - inter)


class IoUTracker:
    """IoU + 中心距的关联：检测框有 2–3 px 抖动时，单靠 IoU 会不断新建轨迹。"""

    def __init__(self, iou_thres: float = 0.15, max_miss: int = 3):
        self.iou_thres = iou_thres
        self.max_miss = max_miss
        self.tracks: List[Track] = []
        self._next_id = 1

    @staticmethod
    def _match_cost(t: Track, d: Detection) -> float:
        v = iou(t.box, d.box)
        cx1, cy1 = (t.box[0] + t.box[2]) / 2, (t.box[1] + t.box[3]) / 2
        cx2, cy2 = (d.box[0] + d.box[2]) / 2, (d.box[1] + d.box[3]) / 2
        diag = max(12.0, max(t.box[2] - t.box[0], t.box[3] - t.box[1]))
        near = 1.0 - min(1.0, math.hypot(cx1 - cx2, cy1 - cy2) / diag)
        return max(v, near * 0.6)

    def update(self, dets: Sequence[Detection]) -> List[Track]:
        used = set()
        for t in self.tracks:
            best, best_score = None, self.iou_thres
            for i, d in enumerate(dets):
                if i in used:
                    continue
                sc = self._match_cost(t, d)
                if sc > best_score:
                    best, best_score = i, sc
            if best is not None:
                t.update(dets[best])
                used.add(best)
            else:
                t.miss += 1
        for i, d in enumerate(dets):
            if i in used:
                continue
            self.tracks.append(Track(tid=self._next_id, cls_name=d.cls_name, box=d.box,
                                     color=d.color, conf=d.conf))
            self._next_id += 1
        self.tracks = [t for t in self.tracks if t.miss <= self.max_miss]
        return self.tracks


# 类别典型高度（米），实测后回来改
DEFAULT_HEIGHTS = {
    "bottle": 0.24, "cup": 0.10, "chair": 0.85, "person": 1.68,
    "box": 0.20, "ball": 0.07, "door": 2.00, "table": 0.75,
}


class MonocularRanger:
    """d = f·H / h（单目测距）；目前只做数值夹紧，未做“框是否触底”的修正。"""

    def __init__(self, fy: float, heights: Optional[Dict[str, float]] = None,
                 img_h: int = 320, min_px: int = 12, fx: Optional[float] = None):
        self.fy = fy
        self.fx = fy if fx is None else fx
        self.heights = dict(DEFAULT_HEIGHTS)
        if heights:
            self.heights.update(heights)
        self.img_h = img_h
        self.min_px = min_px

    def distance(self, d: Detection) -> Optional[float]:
        h = d.h
        if h < self.min_px:
            return None
        H = self.heights.get(d.cls_name)
        if not H:
            return None
        dist = self.fy * H / h
        # 注：旧注释声称“用底边做一致性检查”，实际未实现；这里只做数值夹紧。
        return max(0.2, min(6.0, dist))

    def bearing(self, d: Detection, cx: float) -> float:
        """水平偏角（弧度，左正）。水平方向应使用 fx，旧实现误用 fy（当前 fx==fy 掩盖）。"""
        return math.atan2(cx - d.cx, self.fx)


@dataclass
class Target:
    tid: int
    cls_name: str
    color: str
    conf: float
    box: Tuple[int, int, int, int]
    distance: Optional[float]
    bearing: float

    def as_dict(self) -> Dict:
        return {"id": self.tid, "cls": self.cls_name, "color": self.color,
                "conf": round(self.conf, 2),
                # 0.0 是合法距离（贴脸），只有 None 才是“测不出”
                "dist": round(self.distance, 2) if self.distance is not None else None,
                "bearing_deg": round(math.degrees(self.bearing), 1),
                "box": list(self.box)}


class PerceptionPipeline:
    def __init__(self, detector: DetectorBase, tracker: IoUTracker, ranger: MonocularRanger,
                 cx: float):
        self.detector = detector
        self.tracker = tracker
        self.ranger = ranger
        self.cx = cx
        self.last_dets: List[Detection] = []
        self.last_targets: List[Target] = []

    def process(self, img: Image.Image) -> List[Target]:
        dets = self.detector.detect(img)
        self.last_dets = dets
        tracks = self.tracker.update(dets)
        out: List[Target] = []
        for t in tracks:
            if t.miss > 0:
                continue
            d = Detection(t.cls_name, t.conf, t.box, t.color)
            out.append(Target(tid=t.tid, cls_name=t.cls_name, color=t.color, conf=t.conf,
                              box=t.box, distance=self.ranger.distance(d),
                              bearing=self.ranger.bearing(d, self.cx)))
        self.last_targets = out
        return out

    def pick(self, targets: Sequence[Target], cls_name: str = "", color: str = "") -> Optional[Target]:
        """按类别/颜色筛选，多候选取“面积大、居中、置信度高”。"""
        cands = [t for t in targets if (not cls_name or t.cls_name == cls_name)]
        if color:
            strict = [t for t in cands if t.color == color]
            if not strict:
                # 颜色不符就返回 None（报“没找到”），绝不静默换成别的颜色，
                # 否则会出现“找红瓶子锁到蓝瓶子”的错答。
                return None
            cands = strict
        if not cands:
            return None
        def score(t: Target) -> float:
            area = (t.box[2] - t.box[0]) * (t.box[3] - t.box[1])
            center = 1.0 - min(1.0, abs(t.bearing) / 1.0)
            return area * (0.5 + 0.5 * center) * t.conf
        return max(cands, key=score)
