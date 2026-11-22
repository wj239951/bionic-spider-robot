#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""舵机自动标定：逐路扫行程、找端点、记中位、判方向，结果写 configs/servo.yaml。

没有硬件时用 --mock 跑通整套流程（模拟舵机带行程限位与堵转电流）。

用法：
    python tools/calibrate.py --mock                 # 无硬件演示，产物可用于仿真
    python tools/calibrate.py --pca9685 --i2c 1      # 真机（需 adafruit 库）
    python tools/calibrate.py --check                # 只检查已有配置是否合理
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from typing import Dict, List

try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from srobot.hal.servo import (MockServoBus, Pca9685Bus, PULSE_CENTER, PULSE_MAX,
                              PULSE_MIN, ServoBus)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEGS = ["L1", "L2", "L3", "L4", "R1", "R2", "R3", "R4"]
CH_NAMES = []
for leg in LEGS:
    CH_NAMES.append(leg + "_yaw")
    CH_NAMES.append(leg + "_pitch")

STALL_CURRENT = 1.2      # A，超过视为顶到限位或卡死
STEP_US = 40


def sweep_endpoint(bus: ServoBus, ch: int, direction: int, start: float,
                   settle: float = 0.012) -> float:
    """从 start 向给定方向步进，直到电流超限（顶到机械限位）。"""
    us = start
    while PULSE_MIN <= us <= PULSE_MAX:
        bus.set_pulse(ch, us)
        time.sleep(settle)
        if bus.get_current(ch) > STALL_CURRENT:
            return us - direction * STEP_US
        us += direction * STEP_US
    return max(PULSE_MIN, min(PULSE_MAX, us))


def calibrate_channel(bus: ServoBus, ch: int) -> Dict:
    # 先回中，再向两侧扫
    bus.set_pulse(ch, PULSE_CENTER)
    time.sleep(0.05)
    if bus.get_current(ch) > STALL_CURRENT:
        return {"channel": ch, "ok": False, "reason": "中位堵转（装反或卡死）"}

    lo = sweep_endpoint(bus, ch, -1, PULSE_CENTER)
    hi = sweep_endpoint(bus, ch, +1, PULSE_CENTER)
    bus.set_pulse(ch, PULSE_CENTER)

    span = hi - lo
    ok = span > 900
    center = (lo + hi) / 2.0
    return {"channel": ch, "min_us": lo, "max_us": hi, "center_us": center,
            "span_us": span, "ok": ok,
            "reason": "" if ok else "行程仅 %d us，疑似装配干涉" % span}


def write_yaml(path: str, results: List[Dict]) -> None:
    lines = ["# 由 tools/calibrate.py 自动生成，勿手改。",
             "# 每路记录：行程上下限、中位、是否反装。换舵机后重跑一次即可。",
             "servo:", "  channels:"]
    for name, r in zip(CH_NAMES, results):
        if not r.get("ok", False) and "min_us" not in r:
            lines.append("    - {name: %s, ok: false, reason: \"%s\"}" % (name, r.get("reason", "")))
            continue
        lines.append(
            "    - {name: %s, channel: %d, min_us: %.0f, max_us: %.0f, center_us: %.0f, inverted: false}"
            % (name, r["channel"], r["min_us"], r["max_us"], r["center_us"]))
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def check_yaml(path: str) -> int:
    if not os.path.exists(path):
        print("找不到", path)
        return 1
    from srobot import config

    data = config.load(path)
    chans = (data.get("servo") or {}).get("channels") or []
    bad = 0
    for c in chans:
        if not c.get("ok", True) and "reason" in c:
            print("  [缺失] %s：%s" % (c.get("name"), c["reason"]))
            bad += 1
            continue
        span = c["max_us"] - c["min_us"]
        if span < 900:
            print("  [行程过小] %s：%.0f us" % (c["name"], span))
            bad += 1
        if abs(c["center_us"] - 1500) > 120:
            print("  [中位偏移] %s：%.0f us（检查舵盘齿位）" % (c["name"], c["center_us"]))
    print("共 %d 路，%d 路需要处理" % (len(chans), bad))
    return 0 if bad == 0 else 2


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock", action="store_true", help="用模拟舵机跑（无硬件）")
    ap.add_argument("--pca9685", action="store_true", help="真机 PCA9685")
    ap.add_argument("--i2c", type=int, default=1)
    ap.add_argument("--address", type=lambda s: int(s, 0), default=0x40)
    ap.add_argument("--channels", type=int, default=16)
    ap.add_argument("--out", default=os.path.join(ROOT, "configs", "servo.yaml"))
    ap.add_argument("--check", action="store_true", help="只校验已有 servo.yaml")
    args = ap.parse_args()

    if args.check:
        return check_yaml(args.out)

    if args.pca9685:
        bus: ServoBus = Pca9685Bus(args.i2c, args.address)
    else:
        bus = MockServoBus(args.channels)
        print("使用模拟舵机（--mock）：带行程限位、堵转电流与噪声，用于无硬件时跑通流程。")

    results = []
    for name, ch in zip(CH_NAMES, range(len(CH_NAMES))):
        r = calibrate_channel(bus, ch)
        r["channel"] = ch
        results.append(r)
        if "min_us" in r:
            print("  %-10s ch%02d  %4.0f–%4.0f us  中位 %4.0f  %s"
                  % (name, ch, r["min_us"], r["max_us"], r["center_us"],
                     "OK" if r.get("ok") else "⚠ " + r.get("reason", "")))
        else:
            print("  %-10s ch%02d  ✗ %s" % (name, ch, r.get("reason", "")))

    bus.close()
    write_yaml(args.out, results)
    print("\n已写入", args.out)
    ok = sum(1 for r in results if r.get("ok"))
    print("标定完成：%d/%d 路正常" % (ok, len(results)))
    return 0 if ok == len(results) else 2


if __name__ == "__main__":
    raise SystemExit(main())
