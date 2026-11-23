# -*- coding: utf-8 -*-
"""人脸登记小工具：把一个人的几张照片变成特征向量存进 gallery。

用法（在树莓派上，接了相机）：
    python tools/face_enroll.py --name 小王 --images a.jpg b.jpg c.jpg
    python tools/face_enroll.py --name 小王 --camera 0 --shots 5      # 现场连拍 5 张
    python tools/face_enroll.py --list                                # 看已登记的人
    python tools/face_enroll.py --test a.jpg                          # 认一下这张是谁

没有识别模型时会给清晰提示并退出，不会静默写坏文件。
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from srobot import config                                  # noqa: E402
from srobot.perception.face import (FaceGallery, FaceRecognizer,  # noqa: E402
                                    make_face_detector)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _abs_models(cfg):
    """把 models/... 锚到项目根：从别的 CWD 启动也能找到模型与人脸库。"""
    if not isinstance(cfg, dict):
        return cfg
    for key, value in list(cfg.items()):
        if isinstance(value, str) and value.replace("\\", "/").startswith("models/"):
            cfg[key] = os.path.join(ROOT, *value.replace("\\", "/").split("/"))
        elif isinstance(value, dict):
            _abs_models(value)
    return cfg


def load_cfg():
    path = os.path.join(ROOT, "configs", "face.yaml")
    cfg = config.load(path) if os.path.exists(path) else {}
    cfg = cfg or {}
    cfg["enabled"] = True
    return _abs_models(cfg)


def read_image(path):
    import cv2  # type: ignore

    img = cv2.imread(path)
    if img is None:
        raise SystemExit("读不到图片：%s" % path)
    return img


def grab(camera_index: int, shots: int):
    import cv2  # type: ignore

    cap = cv2.VideoCapture(camera_index)
    if not cap.isOpened():
        raise SystemExit("打不开相机 %s（用 --images 传照片也行）" % camera_index)
    imgs = []
    print("对着镜头摆正脸，自动抓 %d 张…" % shots)
    while len(imgs) < shots:
        ok, frame = cap.read()
        if not ok:
            break
        imgs.append(frame)
        print("  抓到第 %d 张" % len(imgs))
    cap.release()
    return imgs


def main() -> int:
    ap = argparse.ArgumentParser(description="人脸登记/测试")
    ap.add_argument("--name", default="", help="登记的人名")
    ap.add_argument("--images", nargs="*", default=[], help="照片路径")
    ap.add_argument("--camera", type=int, default=None, help="用相机连拍")
    ap.add_argument("--shots", type=int, default=5)
    ap.add_argument("--list", action="store_true", help="列出已登记的人")
    ap.add_argument("--test", default="", help="测某张照片是谁")
    args = ap.parse_args()

    cfg = load_cfg()
    rec = FaceRecognizer(cfg)
    det = make_face_detector(cfg)
    gallery = FaceGallery(cfg.get("gallery", ""), float(cfg.get("threshold", 0.62)))

    if args.list:
        print("已登记：%s" % (", ".join(gallery.known()) or "（空）"))
        print("阈值 %.2f，样本 %d 条，文件 %s"
              % (gallery.threshold, len(gallery.items), gallery.path or "（未配置）"))
        return 0

    if not rec.ok:
        print("识别模型不可用：%s" % (rec.error or "没配 recognizer_model 或缺 onnxruntime"))
        print("提示：先 pip install onnxruntime，并把 mobilefacenet.onnx 放到 models/")
        return 2

    if args.test:
        img = read_image(args.test)
        faces = det.detect(img)
        if not faces:
            print("没检测到人脸（广角镜头下请靠近到 0.5 m 内）")
            return 1
        faces = rec.annotate(img, faces)
        for f in faces:
            print("  %s  box=%s  相似度=%.3f"
                  % (f.name or "未登记", f.as_dict()["box"], f.dist))
        return 0

    if not args.name:
        ap.print_help()
        return 1

    imgs = [read_image(p) for p in args.images] if args.images else grab(args.camera or 0, args.shots)
    added = 0
    for img in imgs:
        faces = det.detect(img)
        if not faces:
            print("  跳过一张：没检测到人脸")
            continue
        biggest = max(faces, key=lambda f: f.box[2] * f.box[3])
        emb = rec.embed(img, biggest.box)
        if emb is None:
            print("  跳过一张：特征提取失败")
            continue
        gallery.add(args.name, emb, note="enroll")
        added += 1
    if not added:
        print("一张都没登记成功")
        return 1
    written = gallery.save()
    print("已登记 %s：%d 条样本 → %s" % (args.name, added, written or gallery.path))
    if gallery.load_failed:
        print("注意：旧人脸库读取失败，本次写到 %s；确认内容无误后手工覆盖原文件。" % written)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
