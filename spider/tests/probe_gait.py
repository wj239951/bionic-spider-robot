# -*- coding: utf-8 -*-
"""数值自检：行走、机身起伏、支撑裕度、滑步、拆腿重构。"""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from srobot import config, gait, legs

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def build():
    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    robot = legs.build_robot(rc)
    eng = gait.GaitEngine(robot, gait.GaitConfig.from_dict(gc))
    return robot, eng


def run(eng, seconds, cmd, dt=0.005, faults=(), label=""):
    for f in faults:
        eng.set_fault(f, True)
    zs, margins, sags, slips = [], [], [], []
    prev_stance = {}
    for _ in range(int(seconds / dt)):
        eng.step(dt, cmd)
        zs.append(eng.body_z)
        margins.append(eng.margin)
        for lid, rt in eng.legs.items():
            sags.append(abs(rt.joints.sag))
            if rt.state == "stance":
                if lid in prev_stance:
                    slips.append(math.hypot(rt.foot[0] - prev_stance[lid][0],
                                            rt.foot[1] - prev_stance[lid][1]))
                prev_stance[lid] = rt.foot
            else:
                prev_stance.pop(lid, None)
    v0 = (eng.body[0] ** 2 + eng.body[1] ** 2) ** 0.5
    print("--- %s ---" % label)
    print("  周期内机身高度  %.1f .. %.1f mm  起伏 %.1f mm"
          % (min(zs) * 1000, max(zs) * 1000, (max(zs) - min(zs)) * 1000))
    print("  支撑裕度 min %.1f mm / 均值 %.1f mm" % (min(margins) * 1000, sum(margins) / len(margins) * 1000))
    print("  膝角偏差 max %.2f mm（逆解截断量）" % (max(sags) * 1000))
    print("  支撑足滑移 max %.2f mm/step" % (max(slips) * 1000 if slips else 0))
    print("  平均速度 %.3f m/s  mode=%s duty=%.2f" % (v0 / seconds, eng.mode, eng.duty))
    print("  机身高度 %.1f mm" % (eng.body_z * 1000))


def main():
    cmd = gait.Command(vx=0.06)
    robot, eng = build()
    print("名义腿长 L0 = %.1f mm  站立半径 r0 = %.1f mm  站高 %.0f mm"
          % (robot.legs[0].eff_len(robot.legs[0].delta_nominal) * 1000,
             robot.nominal_radius() * 1000, robot.stand_height * 1000))
    sp = robot.spring_spec(0.028, robot.stand_height)
    print("步幅 28 mm 时所需膝角行程 %.1f°（%.1f..%.1f），腿长 %.1f..%.1f mm"
          % (sp["delta_travel_deg"], sp["delta_min_deg"], sp["delta_max_deg"],
             sp["length_min_mm"], sp["length_max_mm"]))
    run(eng, 6.0, cmd, label="正常步态 直行 0.06 m/s")

    robot2, eng2 = build()
    run(eng2, 6.0, cmd, faults=("L2",), label="拆 1 条腿（左 2）")

    robot3, eng3 = build()
    run(eng3, 6.0, cmd, faults=("L2", "R3"), label="拆 2 条腿（左 2 + 右 3，分属两组）")

    robot4, eng4 = build()
    run(eng4, 6.0, cmd, faults=("L2", "L3"), label="拆 2 条腿（左 2 + 左 3，同一组）")


if __name__ == "__main__":
    main()
