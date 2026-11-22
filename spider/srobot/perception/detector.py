# -*- coding: utf-8 -*-
"""检测：颜色连通域检测器（零依赖，直接吃像素）与 ONNX 检测器（可选）。"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from PIL import Image


@dataclass
class Detection:
    cls_name: str
    conf: float
    box: Tuple[int, int, int, int]      # x1, y1, x2, y2
    color: str = ""
    color_score: float = 0.0

    @property
    def w(self) -> int:
        return self.box[2] - self.box[0]

    @property
    def h(self) -> int:
        return self.box[3] - self.box[1]

    @property
    def cx(self) -> float:
        return (self.box[0] + self.box[2]) / 2.0

    @property
    def cy(self) -> float:
        return (self.box[1] + self.box[3]) / 2.0

    @property
    def area(self) -> int:
        return max(0, self.w) * max(0, self.h)


COLOR_RULES = {
    # name: (R,G,B) 中心与最大通道差
    "red": (190, 50, 45),
    "blue": (55, 85, 165),
    "green": (55, 140, 80),
    "yellow": (198, 172, 48),
    "white": (200, 200, 195),
}


def classify_color(px: Tuple[int, int, int]) -> Tuple[str, float]:
    """把像素归到最近的类别色，用于“红色的瓶子”这类修饰词。"""
    r, g, b = px
    best, score = "", 0.0
    for name, (cr, cg, cb) in COLOR_RULES.items():
        d = math.dist((r, g, b), (cr, cg, cb))
        s = max(0.0, 1.0 - d / 220.0)
        if s > score:
            best, score = name, s
    if r > 90 and r > 1.55 * max(g, b):
        return "red", min(1.0, r / 255.0)
    if b > 90 and b > 1.45 * max(r, g):
        return "blue", min(1.0, b / 255.0)
    if g > 80 and g > 1.35 * max(r, b):
        return "green", min(1.0, g / 255.0)
    return best, score


class DetectorBase:
    name = "base"
    classes: List[str] = []

    def detect(self, img: Image.Image) -> List[Detection]:
        raise NotImplementedError


class ColorBlobDetector(DetectorBase):
    """颜色阈值 + 连通域。零依赖，可直接跑在真实摄像头上（用于“找红色瓶子”）。

    为在树莓派上也够快：先缩到 200 px 宽再扫描（步长 2），框坐标再换算回原图。
    """

    name = "color-blob"

    def __init__(self, min_area: int = 220, colors: Optional[Sequence[str]] = None,
                 work_width: int = 200):
        self.min_area = min_area
        self.colors = list(colors or ("red", "blue", "green", "yellow"))
        self.classes = ["bottle", "cup", "box", "ball"]
        self.work_width = work_width

    def _mask(self, img: Image.Image, color: str) -> List[Tuple[int, int]]:
        px = img.load()
        W, H = img.size
        pts: List[Tuple[int, int]] = []
        step = 2
        for y in range(0, H, step):
            for x in range(0, W, step):
                r, g, b = px[x, y][:3]
                if color == "red" and r > 95 and r > 1.55 * max(g, b) and r > 1.35 * b:
                    pts.append((x, y))
                elif color == "blue" and b > 95 and b > 1.45 * max(r, g):
                    pts.append((x, y))
                elif color == "green" and g > 85 and g > 1.4 * max(r, b):
                    pts.append((x, y))
                elif color == "yellow" and r > 140 and g > 120 and b < 0.7 * max(r, g):
                    pts.append((x, y))
        return pts

    def detect(self, img: Image.Image) -> List[Detection]:
        W0, H0 = img.size
        if W0 > self.work_width:
            h = int(H0 * self.work_width / W0)
            work = img.resize((self.work_width, h))
        else:
            work = img
        kx = W0 / work.size[0]
        ky = H0 / work.size[1]
        out: List[Detection] = []
        for color in self.colors:
            pts = self._mask(work, color)
            if len(pts) * 4 < self.min_area * 0.25:
                continue
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            bw = max(xs) - min(xs)
            bh = max(ys) - min(ys)
            area = bw * bh
            if area < self.min_area * 0.25:
                continue
            fill = (len(pts) * 4) / max(1, area)
            if fill < 0.25:
                continue
            box = (int(min(xs) * kx), int(min(ys) * ky),
                   int(max(xs) * kx), int(max(ys) * ky))
            # 长宽比：瓶子偏瘦高，球偏方
            ar = bh / max(1.0, float(bw))
            cls = "bottle" if ar > 1.25 else ("ball" if 0.75 < ar < 1.25 else "box")
            conf = max(0.35, min(0.95, 0.4 + fill * 0.55))
            out.append(Detection(cls_name=cls, conf=conf, box=box,
                                 color=color, color_score=0.8))
        out.sort(key=lambda d: d.area, reverse=True)
        return out


class OnnxDetector(DetectorBase):
    """YOLOv8n(ONNX) 推理封装。没装 onnxruntime 或没模型时不要构造它。"""

    name = "yolov8n-onnx"

    def __init__(self, model_path: str, classes: Sequence[str], input_size: int = 320,
                 conf_thres: float = 0.35, iou_thres: float = 0.45, threads: int = 3):
        import onnxruntime as ort  # type: ignore
        import numpy as np  # type: ignore

        self.np = np
        so = ort.SessionOptions()
        so.intra_op_num_threads = threads
        self.sess = ort.InferenceSession(model_path, sess_options=so,
                                         providers=["CPUExecutionProvider"])
        self.input_name = self.sess.get_inputs()[0].name
        self.classes = list(classes)
        self.size = input_size
        self.conf_thres = conf_thres
        self.iou_thres = iou_thres

    def _pre(self, img: Image.Image):
        np = self.np
        im = img.convert("RGB").resize((self.size, self.size))
        a = np.asarray(im, dtype=np.float32) / 255.0
        a = a.transpose(2, 0, 1)[None]
        return a

    @staticmethod
    def _nms(boxes, scores, iou_thres):
        import numpy as np

        idx = scores.argsort()[::-1]
        keep = []
        while idx.size:
            i = idx[0]
            keep.append(i)
            if idx.size == 1:
                break
            xx1 = np.maximum(boxes[i, 0], boxes[idx[1:], 0])
            yy1 = np.maximum(boxes[i, 1], boxes[idx[1:], 1])
            xx2 = np.minimum(boxes[i, 2], boxes[idx[1:], 2])
            yy2 = np.minimum(boxes[i, 3], boxes[idx[1:], 3])
            w = np.maximum(0.0, xx2 - xx1)
            h = np.maximum(0.0, yy2 - yy1)
            inter = w * h
            a = (boxes[i, 2] - boxes[i, 0]) * (boxes[i, 3] - boxes[i, 1])
            b = (boxes[idx[1:], 2] - boxes[idx[1:], 0]) * (boxes[idx[1:], 3] - boxes[idx[1:], 1])
            iou = inter / np.maximum(1e-9, a + b - inter)
            idx = idx[1:][iou <= iou_thres]
        return keep

    def detect(self, img: Image.Image) -> List[Detection]:
        np = self.np
        W, H = img.size
        inp = self._pre(img)
        out = self.sess.run(None, {self.input_name: inp})[0]
        if out.ndim == 3:
            out = out[0]
        boxes, scores, cls_ids = [], [], []
        for row in out:
            if row.shape[0] < 5:
                continue
            cx, cy, w, h = row[:4]
            cls_scores = row[4:]
            cid = int(cls_scores.argmax())
            sc = float(cls_scores[cid])
            if sc < self.conf_thres:
                continue
            x1 = (cx - w / 2) / self.size * W
            y1 = (cy - h / 2) / self.size * H
            x2 = (cx + w / 2) / self.size * W
            y2 = (cy + h / 2) / self.size * H
            boxes.append([x1, y1, x2, y2])
            scores.append(sc)
            cls_ids.append(cid)
        if not boxes:
            return []
        boxes = np.array(boxes)
        scores = np.array(scores)
        keep = self._nms(boxes, scores, self.iou_thres)
        res = []
        for i in keep:
            b = boxes[i]
            cid = cls_ids[i]
            name = self.classes[cid] if cid < len(self.classes) else str(cid)
            crop = img.crop((int(b[0]), int(b[1]), int(b[2]), int(b[3]))).resize((8, 8))
            px = crop.resize((1, 1)).getpixel((0, 0))
            cname, cscore = classify_color(px)
            res.append(Detection(cls_name=name, conf=float(scores[i]),
                                 box=(int(b[0]), int(b[1]), int(b[2]), int(b[3])),
                                 color=cname, color_score=cscore))
        return res


def make_detector(cfg: dict) -> DetectorBase:
    p = (cfg or {}).get("perception", cfg or {})
    if p.get("backend") == "onnx":
        try:
            return OnnxDetector(p["model"], p.get("classes", []),
                                int(p.get("input_size", 320)),
                                float(p.get("conf", 0.35)),
                                float(p.get("iou", 0.45)))
        except Exception:
            pass
    return ColorBlobDetector(min_area=int(p.get("min_area", 220)))
