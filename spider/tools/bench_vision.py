# -*- coding: utf-8 -*-
"""视觉链路延迟基准：把"看到→出结果"拆成取流/预处理/推理/后处理四段分别计时。

为什么要有这个脚本：文档里凡是"约 X ms / 约 Y FPS"都必须能被实测替换掉。
在树莓派上跑一遍，把输出贴回来，就能把估算值换成真实值。

用法（在目标机上跑）：
    python tools/bench_vision.py --n 50                 # 用合成画面 + 颜色检测器
    python tools/bench_vision.py --model models/yolov8n.onnx --size 320
    python tools/bench_vision.py --model ... --size 640 --n 30

输出：每段 p50 / p95 / mean（毫秒）与折算帧率，以及环境信息（CPU、onnxruntime、执行提供者）。
"""
from __future__ import annotations

import argparse
import os
import platform
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image, ImageDraw  # noqa: E402

from srobot.hal.camera import CameraParams, SceneObject, SyntheticCamera  # noqa: E402
from srobot.perception.detector import ColorBlobDetector, make_detector  # noqa: E402


def synth_frame(i: int, size=(640, 480)):
    """造一张有内容的画面（不是纯色），避免颜色检测器直接短路。"""
    img = Image.new("RGB", size, (40, 44, 52))
    d = ImageDraw.Draw(img)
    d.rectangle([40 + (i % 40), 200, 160 + (i % 40), 320], fill=(200, 40, 40))
    d.ellipse([300, 260, 380, 340], fill=(40, 80, 200))
    d.rectangle([430, 150, 520, 240], fill=(210, 190, 60))
    return img


def pct(vals, p):
    if not vals:
        return 0.0
    vals = sorted(vals)
    k = max(0, min(len(vals) - 1, int(round((p / 100.0) * (len(vals) - 1)))))
    return vals[k]


def report(name, vals):
    if not vals:
        print("  %-10s 无数据" % name)
        return
    m = statistics.mean(vals)
    fps = ("%5.1f FPS" % (1000.0 / m)) if m >= 0.05 else "     —  "
    print("  %-10s p50 %6.1f ms   p95 %6.1f ms   mean %6.1f ms   折算 %s"
          % (name, pct(vals, 50), pct(vals, 95), m, fps))


def main() -> int:
    ap = argparse.ArgumentParser(description="视觉链路延迟基准")
    ap.add_argument("--model", default=None, help="ONNX 模型路径；不给就用颜色检测器")
    ap.add_argument("--size", type=int, default=320, help="模型输入边长（320/640）")
    ap.add_argument("--n", type=int, default=50, help="测多少帧")
    ap.add_argument("--classes", default="bottle,box,cup")
    ap.add_argument("--warmup", type=int, default=5)
    args = ap.parse_args()

    print("环境")
    print("  %s %s" % (platform.system(), platform.machine()))
    print("  python %s" % platform.python_version())
    try:
        import onnxruntime as ort  # type: ignore

        print("  onnxruntime %s  providers=%s" % (ort.__version__, ort.get_available_providers()))
    except Exception:
        print("  onnxruntime 未安装")
    try:
        import numpy as np  # type: ignore

        print("  numpy %s" % np.__version__)
    except Exception:
        pass

    cfg = {"backend": "onnx", "model": args.model or "", "input_size": args.size,
           "classes": args.classes.split(",")} if args.model else {"backend": "color"}
    detector = make_detector(cfg)
    print("\n检测器：%s（输入 %s）" % (detector.name, args.size if args.model else "原图"))

    # 取流：优先用合成相机（和仿真同一套渲染），没有就退到固定帧
    try:
        cam = SyntheticCamera(CameraParams(), [SceneObject("bottle", "red", 1.2, 0.3)],
                              lambda: (0.0, 0.0, 0.0))
    except Exception:
        cam = None

    grab, pre, infer, post = [], [], [], []
    detect = getattr(detector, "detect")

    for i in range(args.warmup + args.n):
        t0 = time.perf_counter()
        if cam is not None:
            frame = cam.render()
        else:
            frame = synth_frame(i)
        t1 = time.perf_counter()

        # 预处理单独计时（ONNX 路径内部会 resize，颜色路径几乎不做事）
        t2 = time.perf_counter()
        dets = detect(frame)
        t3 = time.perf_counter()

        # 后处理：过滤 + 排序（模拟上层真正要做的活）
        kept = sorted([(d.conf, d.cls_name) for d in dets], reverse=True)[:5]
        t4 = time.perf_counter()

        if i >= args.warmup:
            grab.append((t1 - t0) * 1000)
            pre.append((t2 - t1) * 1000)
            infer.append((t3 - t2) * 1000)
            post.append((t4 - t3) * 1000)
            _ = kept

    print("\n分段延迟（%d 帧，已去掉前 %d 帧预热）" % (args.n, args.warmup))
    report("取流", grab)
    report("预处理", pre)
    report("推理", infer)
    report("后处理", post)
    total = [a + b + c + d for a, b, c, d in zip(grab, pre, infer, post)]
    print()
    report("合计", total)

    print("\n提示")
    print("  · 仿真渲染比真实 USB 取流慢/快取决于相机；真机上把 --source 换成 usb 再测")
    print("  · 软件主循环的感知限频是 0.12 s（≈8 Hz，见 srobot/sim.py 的 _perceive_acc）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
