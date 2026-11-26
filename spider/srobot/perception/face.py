# -*- coding: utf-8 -*-
"""人脸：检测（有没有人）+ 识别（是谁）。

两个能力分开，别混：
· **检测**只要"画面里有没有人脸、在哪"，CPU 几十毫秒，Pi 5 完全够；
· **识别**要"这是谁"，靠人脸特征向量比对，慢一个量级，且**对清晰度和角度很敏感**。

现实约束（写在这里省得以后踩）：
1. 本项目选的 OV2710 是 **145° 广角**，1.5 m 外人脸只有几十像素 —— 检测能勉强出框，
   识别基本不可用。真要认人，得换 M12 标准镜头（60–90°）或加第二颗相机。
2. 本模块在没装 opencv 时**不报错**，工厂返回 NullFaceDetector，遥测里显示 faces=[]。
   这样核心功能（步态/避障/找物）不会因为缺一个可选依赖就起不来。
3. 识别只用于**已登记的人**（自己/队友）。不要用来认陌生人——那是隐私问题，不是技术问题。

依赖（可选）：
    pip install opencv-python            # 检测：Haar 或 YuNet
    pip install onnxruntime              # 识别：ArcFace/MobileFaceNet 特征
模型：
    YuNet：face_detection_yunet_2023mar.onnx（约 230 KB，OpenCV Zoo）
    识别：mobilefacenet.onnx（约 5 MB）或 w600k_mbf.onnx
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from ..log import get_logger

DEFAULT_THRESHOLD = 0.62      # 余弦相似度阈值：同人通常 >0.7，异人 <0.5
_log = get_logger("face")


@dataclass
class Face:
    box: tuple = (0, 0, 0, 0)      # x, y, w, h（原图像素）
    score: float = 0.0
    name: str = ""                 # 识别出的人名；空 = 只检测到、没认出
    dist: float = 0.0              # 与命中最相近的余弦相似度
    emb: List[float] = field(default_factory=list)   # 特征向量（记忆用；空=没算）

    @property
    def cx(self) -> float:
        return self.box[0] + self.box[2] / 2.0

    def as_dict(self) -> Dict:
        return {"box": [round(v, 1) for v in self.box], "score": round(self.score, 2),
                "name": self.name, "dist": round(self.dist, 3)}


# ---------------------------------------------------------------- 检测
class FaceDetectorBase:
    name = "base"

    def detect(self, img) -> List[Face]:
        raise NotImplementedError


class NullFaceDetector(FaceDetectorBase):
    """没装 opencv / 没开人脸功能：永远返回空列表，不报错。"""

    name = "off"

    def detect(self, img) -> List[Face]:
        return []


class HaarFaceDetector(FaceDetectorBase):
    """OpenCV 自带 Haar 级联：零下载、CPU 约 30–60 ms（640×480），够检测不够识别。"""

    name = "haar"

    def __init__(self, min_size: int = 40, scale: float = 1.15, neighbors: int = 5):
        import cv2  # type: ignore

        path = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
        self.cv2 = cv2
        self.cascade = cv2.CascadeClassifier(path)
        self.min_size = int(min_size)
        self.scale = float(scale)
        self.neighbors = int(neighbors)

    def detect(self, img) -> List[Face]:
        gray = self.cv2.cvtColor(img, self.cv2.COLOR_BGR2GRAY)
        found = self.cascade.detectMultiScale(gray, self.scale, self.neighbors,
                                              minSize=(self.min_size, self.min_size))
        return [Face(box=tuple(int(v) for v in b), score=1.0) for b in found]


class YuNetFaceDetector(FaceDetectorBase):
    """YuNet（OpenCV Zoo，230 KB）：比 Haar 稳得多，带 5 个关键点，约 10–25 ms。"""

    name = "yunet"

    def __init__(self, model: str, score_thres: float = 0.6, input_size=(320, 240)):
        import cv2  # type: ignore

        self.cv2 = cv2
        self.det = cv2.FaceDetectorYN.create(model, "", input_size, score_thres, 0.3, 5000)
        self.size = input_size

    def detect(self, img) -> List[Face]:
        h, w = img.shape[:2]
        self.det.setInputSize((w, h))
        _rc, faces = self.det.detect(img)
        out: List[Face] = []
        if faces is None:
            return out
        for f in faces:
            x, y, fw, fh = (int(f[0]), int(f[1]), int(f[2]), int(f[3]))
            out.append(Face(box=(x, y, fw, fh), score=float(f[-1])))
        return out


def make_face_detector(cfg: Optional[Dict] = None) -> FaceDetectorBase:
    """按配置造检测器；任何依赖缺失都退回 Null（绝不抛异常）。"""
    cfg = cfg or {}
    if not cfg.get("enabled", False):
        return NullFaceDetector()
    kind = str(cfg.get("backend", "haar")).lower()
    try:
        if kind == "yunet" and cfg.get("model"):
            return YuNetFaceDetector(str(cfg["model"]),
                                     float(cfg.get("score_thres", 0.6)),
                                     tuple(cfg.get("input_size", (320, 240))))
        return HaarFaceDetector(int(cfg.get("min_size", 40)))
    except Exception as exc:
        # 静默退回会让“开了人脸但永远没人脸”难以排查，至少留一行日志
        _log.warning("人脸检测器初始化失败（backend=%s）：%s，已退回 NullFaceDetector", kind, exc)
        return NullFaceDetector()


# ---------------------------------------------------------------- 识别
def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 0 or nb <= 0:
        return 0.0
    return dot / (na * nb)


class FaceGallery:
    """已登记人脸的特征库：JSON 存，一人可多条（不同角度/光照）。"""

    def __init__(self, path: Optional[str] = None, threshold: float = DEFAULT_THRESHOLD):
        self.path = path or ""
        self.threshold = float(threshold)
        self.items: List[Dict] = []
        self.load_failed = False     # 旧文件读失败：保存时走 .new 旁路，不覆盖好档
        if self.path and os.path.exists(self.path):
            self.load()

    def load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                self.items = data.get("faces", [])
                if data.get("threshold") is not None:      # 文件里的阈值优先
                    self.threshold = float(data["threshold"])
            else:
                self.items = list(data)
            self.load_failed = False
        except Exception as exc:
            self.items = []
            self.load_failed = True
            _log.warning("人脸库读取失败（%s）：本次保存会写到 .new 旁路，不覆盖旧档", exc)

    def save(self) -> str:
        """原子写（先 .tmp 再 replace）；旧档读失败时写 .new 并返回实际路径。"""
        if not self.path:
            return ""
        os.makedirs(os.path.dirname(self.path) or ".", mode=0o700, exist_ok=True)
        try:
            os.chmod(os.path.dirname(self.path) or ".", 0o700)
        except OSError:
            pass
        target = self.path + ".new" if self.load_failed else self.path
        tmp = target + ".tmp"
        # 人脸特征属于生物特征数据：显式 0600，避免同机其他用户读取。
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"threshold": self.threshold, "faces": self.items}, f,
                      ensure_ascii=False, indent=1)
        os.replace(tmp, target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        return target

    def add(self, name: str, emb: Sequence[float], note: str = "") -> None:
        self.items.append({"name": name, "emb": [round(float(v), 5) for v in emb], "note": note})

    def identify(self, emb: Sequence[float]):
        """返回 (name, 相似度)；低于阈值返回 ("", best)。"""
        best, best_d = "", 0.0
        for it in self.items:
            d = cosine(emb, it.get("emb") or [])
            if d > best_d:
                best, best_d = it.get("name", ""), d
        return (best if best_d >= self.threshold else ""), best_d

    def known(self) -> List[str]:
        return sorted({it.get("name", "") for it in self.items if it.get("name")})


class FaceRecognizer:
    """人脸特征提取 + 比对。没模型/没 onnxruntime 时 `self.ok=False`，调用方跳过识别。"""

    def __init__(self, cfg: Optional[Dict] = None):
        cfg = cfg or {}
        self.model_path = str(cfg.get("recognizer_model", "") or "")
        self.gallery = FaceGallery(str(cfg.get("gallery", "") or ""),
                                   float(cfg.get("threshold", DEFAULT_THRESHOLD)))
        self.ok = False
        self.sess = None
        self.error = ""
        if self.model_path and os.path.exists(self.model_path):
            try:
                import onnxruntime as ort  # type: ignore

                so = ort.SessionOptions()
                so.intra_op_num_threads = 2
                self.sess = ort.InferenceSession(self.model_path, sess_options=so,
                                                 providers=["CPUExecutionProvider"])
                self.input_name = self.sess.get_inputs()[0].name
                self.ok = True
            except Exception as exc:
                self.error = "识别模型加载失败: %s" % exc

    def embed(self, img, box) -> Optional[List[float]]:
        """裁人脸 → 112×112 → 归一化 → 推理。没准备好就返回 None。"""
        if not self.ok or self.sess is None:
            return None
        try:
            import cv2  # type: ignore
            import numpy as np  # type: ignore

            x, y, w, h = box
            crop = img[max(0, y):y + h, max(0, x):x + w]
            if crop.size == 0:
                return None
            face = cv2.resize(crop, (112, 112))
            face = cv2.cvtColor(face, cv2.COLOR_BGR2RGB).astype("float32")
            face = (face - 127.5) / 127.5
            blob = face.transpose(2, 0, 1)[None, ...]
            out = self.sess.run(None, {self.input_name: blob})[0].reshape(-1)
            n = float(np.linalg.norm(out)) or 1.0
            return (out / n).tolist()
        except Exception as exc:
            self.error = "特征提取失败: %s" % exc
            return None

    def annotate(self, img, faces: List[Face]) -> List[Face]:
        """给检测到的人脸补上名字（识别不可用时原样返回）。"""
        if not self.ok:
            return faces
        for f in faces:
            emb = self.embed(img, f.box)
            if emb is None:
                continue
            name, dist = self.gallery.identify(emb)
            f.name, f.dist, f.emb = name, dist, emb
        return faces

    def stats(self) -> Dict:
        return {"ok": self.ok, "known": self.gallery.known(),
                "threshold": self.gallery.threshold, "error": self.error}
