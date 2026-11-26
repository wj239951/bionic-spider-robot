#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""笔记本端：从机器人抓帧 → 跑检测 → 把目标列表通过 UDP 发回去。

这是“降级链第一档”。机器人侧只要用 --remote-port 启动就会自动接管；
笔记本这边一停，机器人 1.2 秒内自动退回本地颜色检测。

用法：
    python tools/remote_detector.py --robot http://127.0.0.1:8000 --port 9101
    python tools/remote_detector.py --robot http://192.168.1.20:8000 --model yolov8n.onnx --classes bottle,cup,chair,person

参数：
    --robot     机器人的地址（默认本机 8000）
    --port      UDP 发往的端口，要和机器人 --remote-port 一致
    --model     给了就用 ONNX 检测器，不给走颜色检测
    --hz        每秒处理帧数（默认 8，够 0.09 m/s 的机器人用）
"""
from __future__ import annotations

import argparse
import io
import os
import socket
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PIL import Image  # noqa: E402

from srobot.perception import IoUTracker, MonocularRanger, PerceptionPipeline  # noqa: E402
from srobot.perception.detector import ColorBlobDetector, OnnxDetector  # noqa: E402
from srobot.perception.router import pack_targets  # noqa: E402


def grab(url: str, timeout: float = 3.0) -> Image.Image:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return Image.open(io.BytesIO(r.read())).convert("RGB")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--robot", default="http://127.0.0.1:8000")
    ap.add_argument("--port", type=int, default=9101)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--secret", default=os.environ.get("SROBOT_REMOTE_SECRET", ""),
                    help="与机器人 --remote-secret 相同的 HMAC 密钥；非回环发送必填")
    ap.add_argument("--model", default=None)
    ap.add_argument("--classes", default="bottle,cup,chair,person,box,ball")
    ap.add_argument("--hz", type=float, default=8.0)
    ap.add_argument("--seconds", type=float, default=0.0, help="0 表示一直跑")
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()

    if args.host not in ("127.0.0.1", "localhost", "::1") and not args.secret:
        print("非回环 UDP 目标必须提供 --secret/SROBOT_REMOTE_SECRET", flush=True)
        return 2

    if args.model:
        det = OnnxDetector(args.model, args.classes.split(","), 320, 0.35, 0.45)
        print("检测器：ONNX（%s）" % args.model)
    else:
        det = ColorBlobDetector()
        print("检测器：颜色连通域（无模型时的默认档）")

    pipe = PerceptionPipeline(det, IoUTracker(), MonocularRanger(330.0, img_h=320), 240.0)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    url = args.robot.rstrip("/") + "/snapshot"

    t0 = time.time()
    n = 0
    fail = 0
    try:
        while True:
            if args.once and n >= 1:
                break
            if args.seconds and time.time() - t0 > args.seconds:
                break
            tick = time.time()
            try:
                img = grab(url)
                targets = pipe.process(img)
                sock.sendto(pack_targets(targets, {"from": "laptop"},
                                         secret=args.secret), (args.host, args.port))
                n += 1
                if n % max(1, int(args.hz)) == 0:
                    print("  %5.1fs  %d 帧  %d 目标  %.0f ms/帧"
                          % (time.time() - t0, n, len(targets), (time.time() - tick) * 1000))
            except Exception as e:
                fail += 1
                if fail <= 3:
                    print("  抓帧失败：%s" % e)
                time.sleep(0.5)
            dt = 1.0 / args.hz - (time.time() - tick)
            if dt > 0:
                time.sleep(dt)
    except KeyboardInterrupt:
        pass
    finally:
        sock.close()
    print("结束：发出 %d 帧，失败 %d 次" % (n, fail))
    return 0


if __name__ == "__main__":
    sys.exit(main())
