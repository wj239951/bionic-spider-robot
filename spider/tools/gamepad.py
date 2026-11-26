#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""手柄遥控桥：读手柄 → 通过 HTTP 指令控制机器人（仿真或真机都适用）。

用法：
    python tools/gamepad.py --list                 # 列出识别到的手柄
    python tools/gamepad.py --calibrate            # 打印摇杆/按键编号，便于改映射
    python tools/gamepad.py --robot http://127.0.0.1:8000
    python tools/gamepad.py --robot http://<机器人IP>:8000 --hz 30
    python tools/gamepad.py --js0                  # 树莓派：直接读 /dev/input/js0，零依赖

映射（Xbox 布局）：
    左摇杆上下 → 前进/后退　左摇杆左右 → 横移　右摇杆左右 → 原地转
    A(0) → 急停　B(1) → 解除急停　X(2) → 恢复全部故障腿
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from srobot.hal.gamepad import Js0Reader, PyGameReader, map_state  # noqa: E402


def post(url: str, body: dict) -> bool:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def get_state(base: str, timeout: float = 1.5) -> dict:
    """读机器人侧遥测；失败返回空字典（网络断了就按“未知”处理）。

    手柄侧的 latched_estop 必须与机器人真值对齐：否则网页/语音急停后，
    B 键因为本地以为“没锁存”而永远发不出 clear_estop。
    """
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/api/state", timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8")) or {}
    except Exception:
        return {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true", help="列出已识别的手柄")
    ap.add_argument("--calibrate", action="store_true", help="打印摇杆与按键变化，用于确认编号")
    ap.add_argument("--robot", default="http://127.0.0.1:8000")
    ap.add_argument("--hz", type=float, default=25.0)
    ap.add_argument("--max-vx", type=float, default=0.09)
    ap.add_argument("--max-vy", type=float, default=0.05)
    ap.add_argument("--max-wz", type=float, default=0.55)
    ap.add_argument("--js0", nargs="?", const="/dev/input/js0", default=None,
                    metavar="PATH", help="树莓派零依赖模式：直接读 /dev/input/js0（可指定路径）")
    ap.add_argument("--axis-map", default=None,
                    help="js0 轴号重映射，如 0:0,1:1,3:2,4:3（js轴号:Xbox轴号）")
    args = ap.parse_args()

    use_js0 = args.js0 is not None
    axis_map = None
    if args.axis_map:
        axis_map = {}
        for pair in args.axis_map.split(","):
            k, v = pair.split(":")
            axis_map[int(k)] = int(v)

    devs = Js0Reader.list_devices() if use_js0 else PyGameReader.list_devices()
    if args.list:
        if not devs:
            print("没有检测到手柄。检查：USB 是否插好 / 2.4G 接收器是否插上 / 蓝牙是否配对。")
            return 1
        for i, name in devs:
            print("  [%d] %s" % (i, name))
        return 0

    if not devs:
        print("没有检测到手柄。先跑 python tools/gamepad.py --list 看看。")
        return 1

    if use_js0:
        rd = Js0Reader(args.js0, axis_map)
    else:
        rd = PyGameReader(0)
    if not rd.available:
        print("手柄打开失败：%s" % rd.name)
        return 1
    print("手柄：%s%s" % (rd.name, "（js0 零依赖）" if use_js0 else ""))
    url = args.robot.rstrip("/") + "/api/cmd"

    if args.calibrate:
        print("拨动摇杆 / 按按键，观察下面哪个编号在变（Ctrl+C 退出）")
        last = None
        try:
            while True:
                r = rd.read_raw() if use_js0 else rd.read()
                if r:
                    axes, btns = r
                    cur = ([round(a, 2) for a in axes], [i for i, b in enumerate(btns) if b])
                    if cur != last:
                        print("  axes=%s  buttons=%s" % (cur[0], cur[1]))
                        last = cur
                time.sleep(0.05)
        except KeyboardInterrupt:
            pass
        rd.close()
        return 0

    print("遥控已连接：%s   按 A 急停，B 解除，X 恢复故障腿" % args.robot)
    base = args.robot.rstrip("/")
    prev_estop = False
    latched_estop = False          # 机器人侧急停锁存：周期从 /api/state 同步
    last_post = 0.0
    last_sent = None
    last_sync = 0.0
    last_beat = 0.0
    try:
        while True:
            r = rd.read()
            if not r:
                if not getattr(rd, "available", True):
                    # 手柄被拔掉：必须显式停车，否则机器人会按最后速度一直走
                    post(url, {"vx": 0, "vy": 0, "wz": 0, "joy_stop": True})
                    print("\n[警告] 手柄断开（%s），已发送停车" % rd.name)
                    break
                time.sleep(0.05)
                continue
            axes, btns = r
            now = time.time()
            # 每 2 s 同步一次锁存真值：网页/语音急停后，手柄 B 键也能解除
            if now - last_sync >= 2.0:
                last_sync = now
                st_robot = get_state(base)
                if isinstance(st_robot.get("task"), dict):
                    latched_estop = bool(st_robot["task"].get("estop"))
            st = map_state(axes, btns, args.max_vx, args.max_vy, args.max_wz,
                           prev_estop, latched_estop)
            if now - last_post >= 1.0 / args.hz:
                last_post = now
                if st.estop and not prev_estop:
                    if post(url, {"estop": True}):
                        latched_estop = True
                    print("  [急停]")
                elif st.request == "clear_estop":
                    if post(url, {"estop": False}):
                        latched_estop = False
                    print("  [解除急停]")
                elif st.request == "clear_faults":
                    post(url, {"clear_faults": True})
                    print("  [恢复故障腿]")
                payload = dict(st.payload())
                moving = abs(st.vx) + abs(st.vy) + abs(st.wz) > 1e-3
                if moving:
                    # 运动指令带 0.5 s 租约：手柄拔掉/本进程被杀时机器人自动停
                    payload["ttl"] = 0.5
                if payload != last_sent or (moving and now - last_beat >= 0.25):
                    post(url, payload)
                    last_sent = payload
                    last_beat = now
            prev_estop = st.estop
            time.sleep(0.005)
    except KeyboardInterrupt:
        post(url, {"vx": 0, "vy": 0, "wz": 0, "joy_stop": True})
        print("\n已松开，机器人停止")
    finally:
        rd.close()
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    raise SystemExit(main())
