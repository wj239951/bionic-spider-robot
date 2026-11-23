#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""舵机自动标定：逐路扫行程、找端点、记中位、判方向，结果写 configs/servo.yaml。

没有硬件时用 --mock 跑通整套流程（模拟舵机带行程限位与堵转电流）。

重要：PCA9685 没有电流采样，get_current() 恒为 0，靠电流找机械限位会得到
“满量程 500–2500 都正常”的假结果。此时本脚本只写保守行程
（700–2300 us）并以退出码 2 结束，提示真机人工核对，绝不假装标定成功。

用法：
    python tools/calibrate.py --mock                 # 无硬件演示，产物可用于仿真
    python tools/calibrate.py --pca9685 --i2c 1      # 真机（需 adafruit 库）
    python tools/calibrate.py --pca9685 --invert 1,3 # 同时记录反装通道
    python tools/calibrate.py --check                # 只检查已有配置是否合理
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any, Dict, List

try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from srobot import config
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
SAFE_MIN_US = 700.0      # 无电流采样时的保守行程（真机需人工核对）
SAFE_MAX_US = 2300.0


def has_current_feedback(bus: ServoBus) -> bool:
    """总线是否真的能读电流：基类 get_current 恒 0，未重写即视为无反馈。"""
    return type(bus).get_current is not ServoBus.get_current


def _fmt_value(value: Any) -> str:
    """把配置值写成内置解析器与 PyYAML 都能读回的形式（bool 必须小写）。"""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return ("%d" % value) if value.is_integer() else repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    return json.dumps(value, ensure_ascii=False)


def _quote(text: str) -> str:
    return json.dumps(str(text), ensure_ascii=False)


def _parse_invert(text: str) -> List[int]:
    """解析 --invert，如 "1,3" 或 "0x0A"；越界直接报错，避免写坏配置。"""
    out: List[int] = []
    for part in (text or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        ch = int(part, 0)
        if not 0 <= ch < len(CH_NAMES):
            raise ValueError("通道 %d 超出 0–%d" % (ch, len(CH_NAMES) - 1))
        out.append(ch)
    return out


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


def calibrate_channel(bus: ServoBus, ch: int, current_feedback: bool = True) -> Dict:
    if not current_feedback:
        # 没有电流采样就没有限位信号：只回中并写保守行程，不伪造 span/ok
        bus.set_pulse(ch, PULSE_CENTER)
        time.sleep(0.02)
        return {"channel": ch, "min_us": SAFE_MIN_US, "max_us": SAFE_MAX_US,
                "center_us": PULSE_CENTER, "span_us": SAFE_MAX_US - SAFE_MIN_US,
                "ok": False,
                "reason": "无电流采样未扫行程，已写保守值 %.0f–%.0f us，请人工核对"
                          % (SAFE_MIN_US, SAFE_MAX_US)}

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


def write_yaml(path: str, results: List[Dict], inverted: List[int] | None = None,
               current_feedback: bool = True) -> None:
    """写出 servo.yaml；保留旧文件 servo 下的其它顶层键（enabled/backend 等）。"""
    inverted_set = set(inverted or [])
    kept: Dict[str, Any] = {}
    if os.path.exists(path):
        try:
            old = config.load(path) or {}
            kept = dict((old.get("servo") or {}))
        except Exception as exc:                # 旧文件坏了也要能重新标定
            print("旧配置无法解析（%s），本次只写 channels。" % exc)

    lines = ["# 由 tools/calibrate.py 自动生成，勿手改。",
             "# 每路记录：行程上下限、中位、是否反装。换舵机后重跑一次即可。"]
    if not current_feedback:
        lines += ["# 注意：本次总线无电流采样，行程是保守值 %.0f–%.0f us，" % (SAFE_MIN_US, SAFE_MAX_US),
                  "#       真机请人工小幅微调后重跑 --check，不要直接高速跑 gait。"]
    lines.append("servo:")
    for key, value in kept.items():
        if key == "channels":
            continue
        lines.append("  %s: %s" % (key, _fmt_value(value)))
    lines.append("  channels:")
    for name, r in zip(CH_NAMES, results):
        if not r.get("ok", False) and "min_us" not in r:
            lines.append("    - {name: %s, ok: false, reason: %s}"
                         % (name, _quote(r.get("reason", ""))))
            continue
        lines.append(
            "    - {name: %s, channel: %d, min_us: %.0f, max_us: %.0f, center_us: %.0f, inverted: %s}"
            % (name, r["channel"], r["min_us"], r["max_us"], r["center_us"],
               "true" if r["channel"] in inverted_set else "false"))
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def check_yaml(path: str) -> int:
    if not os.path.exists(path):
        print("找不到", path)
        return 1

    data = config.load(path) or {}
    servo = data.get("servo") or {}
    chans = servo.get("channels") or []
    if servo.get("enabled") is not True:
        print("  [未启用] servo.enabled 不是 true：真机桥不会输出（仿真不受影响）")
    bad = 0
    conservative = 0
    spans: List[float] = []
    for c in chans:
        if not c.get("ok", True) and "reason" in c:
            print("  [缺失] %s：%s" % (c.get("name"), c["reason"]))
            bad += 1
            continue
        span = c["max_us"] - c["min_us"]
        spans.append(span)
        if c["min_us"] >= SAFE_MIN_US - 1 and c["max_us"] <= SAFE_MAX_US + 1:
            conservative += 1
        if span < 900:
            print("  [行程过小] %s：%.0f us" % (c["name"], span))
            bad += 1
        if abs(c["center_us"] - 1500) > 120:
            print("  [中位偏移] %s：%.0f us（检查舵盘齿位）" % (c["name"], c["center_us"]))
    if conservative:
        print("  [保守值] %d/%d 路为 %.0f–%.0f us：无电流采样的产物，需人工核对"
              % (conservative, len(chans), SAFE_MIN_US, SAFE_MAX_US))
    if (conservative == 0 and len(spans) >= 12
            and all(s > 1500 for s in spans)
            and (max(spans) - min(spans)) <= 140):
        print("  [疑似 mock] %d 路行程均超过 1500 us 且几乎一致：多半是 --mock 产物"
              % len(spans))
    print("共 %d 路，%d 路需要处理" % (len(chans), bad))
    return 0 if bad == 0 else 2


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock", action="store_true", help="用模拟舵机跑（无硬件）")
    ap.add_argument("--pca9685", action="store_true", help="真机 PCA9685")
    ap.add_argument("--i2c", type=int, default=1)
    ap.add_argument("--address", type=lambda s: int(s, 0), default=0x40)
    ap.add_argument("--channels", type=int, default=16)
    ap.add_argument("--invert", default="", help="反装通道列表，如 1,3 或 0x0A")
    ap.add_argument("--out", default=os.path.join(ROOT, "configs", "servo.yaml"))
    ap.add_argument("--check", action="store_true", help="只校验已有 servo.yaml")
    args = ap.parse_args()

    if args.check:
        return check_yaml(args.out)

    try:
        inverted = _parse_invert(args.invert)
    except ValueError as exc:
        print("--invert 参数错误：%s" % exc)
        return 2

    if args.pca9685:
        try:
            bus: ServoBus = Pca9685Bus(args.i2c, args.address)
        except Exception as exc:
            print("PCA9685 初始化失败：%s" % exc)
            print("排查：i2cdetect -y %d 是否能看到 0x%02x；确认已启用 I2C 并安装 adafruit 库。"
                  % (args.i2c, args.address))
            return 3
    else:
        bus = MockServoBus(args.channels)
        print("使用模拟舵机（--mock）：带行程限位、堵转电流与噪声，用于无硬件时跑通流程。")

    feedback = has_current_feedback(bus)
    if not feedback:
        print("警告：%s 总线没有电流采样，无法自动找机械限位；"
              "将写入保守行程 %.0f–%.0f us 并以退出码 2 结束。" % (bus.name, SAFE_MIN_US, SAFE_MAX_US))

    results = []
    for name, ch in zip(CH_NAMES, range(len(CH_NAMES))):
        r = calibrate_channel(bus, ch, current_feedback=feedback)
        r["channel"] = ch
        results.append(r)
        if "min_us" in r:
            print("  %-10s ch%02d  %4.0f–%4.0f us  中位 %4.0f  %s"
                  % (name, ch, r["min_us"], r["max_us"], r["center_us"],
                     "OK" if r.get("ok") else "⚠ " + r.get("reason", "")))
        else:
            print("  %-10s ch%02d  ✗ %s" % (name, ch, r.get("reason", "")))

    bus.close()
    write_yaml(args.out, results, inverted, feedback)
    print("\n已写入", args.out)
    ok = sum(1 for r in results if r.get("ok"))
    print("标定完成：%d/%d 路正常" % (ok, len(results)))
    if not feedback:
        print("注意：本次结果为保守值，真机需人工核对后再启用。")
    return 0 if (ok == len(results) and feedback) else 2


if __name__ == "__main__":
    raise SystemExit(main())
