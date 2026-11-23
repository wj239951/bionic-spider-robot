# -*- coding: utf-8 -*-
"""参数扫描：步幅 → 速度 / 机身起伏 / 支撑裕度 / 滑移，用来定 stride_max 与 max_vx。"""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from srobot import config, gait, legs

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def trial(stride, cycle, duty, vx):
    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    robot = legs.build_robot(rc)
    cfg = gait.GaitConfig(cycle=cycle, duty=duty, stride_max=stride,
                          max_vx=vx, max_vy=vx * 0.6, max_wz=0.55,
                          wave_gait_threshold=2)
    eng = gait.GaitEngine(robot, cfg)
    dt = 0.004
    zs, ms, sags = [], [], []
    for _ in range(int(8.0 / dt)):
        eng.step(dt, gait.Command(vx=vx))
        zs.append(eng.body_z)
        ms.append(eng.margin)
        sags.extend(abs(r.joints.sag) for r in eng.legs.values())
    dist = math.hypot(eng.body[0], eng.body[1])
    return dict(v=dist / 8.0, bob=(max(zs) - min(zs)) * 1000,
                zmin=min(zs) * 1000, zmax=max(zs) * 1000,
                margin=min(ms) * 1000, sag=max(sags) * 1000)


print("stride  cycle  v(m/s)   bob(mm)   z(mm)        margin(mm)  sag(mm)")


def main():
    for stride in (0.028, 0.035, 0.045, 0.055, 0.065):
        for cycle in (0.72, 0.60):
            v = stride / (0.60 * cycle)
            r = trial(stride, cycle, 0.60, v)
            print("%4.0fmm  %.2fs  %.3f    %5.1f    %5.1f..%5.1f   %5.1f      %.2f"
                  % (stride * 1000, cycle, r["v"], r["bob"], r["zmin"], r["zmax"],
                     r["margin"], r["sag"]))


if __name__ == "__main__":
    main()
