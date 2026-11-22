# -*- coding: utf-8 -*-
"""容错能力矩阵：逐条列出"拆哪些腿还能走、用什么步态、裕度多少"。

输出 Markdown 表格，可直接贴进设计方案/PPT。
用法： python tools/fault_matrix.py  ->  assets/容错能力矩阵.md
"""
import itertools
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from srobot import config, gait, legs

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load():
    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    return legs.build_robot(rc), gait.GaitConfig.from_dict(gc)


def evaluate(faults, seconds=4.0, dt=0.006, vx=0.09):
    robot, cfg = load()
    eng = gait.GaitEngine(robot, cfg)
    for f in faults:
        eng.set_fault(f, True)
    ms = []
    for _ in range(int(seconds / dt)):
        eng.step(dt, gait.Command(vx=vx))
        ms.append(eng.margin)
    v = math.hypot(eng.body[0], eng.body[1]) / seconds
    return eng.mode, min(ms) * 1000, v, eng.group_margin * 1000


def main():
    ids = ["L1", "L2", "L3", "L4", "R1", "R2", "R3", "R4"]
    lines = ["# 断腿容错能力矩阵", "",
             "由 `tools/fault_matrix.py` 自动生成（仿真 4 s，指令速度 0.09 m/s）。",
             "判据：最小支撑裕度 > 0 表示重心始终在支撑多边形内，即静态稳定。",
             "", "## 拆 1 条腿", "",
             "| 失效腿 | 步态 | 最小裕度 mm | 速度 m/s | 结论 |", "|---|---|---|---|---|"]
    for f in ids:
        mode, m, v, gm = evaluate((f,))
        verdict = "通过" if m > 8 else ("临界" if m > 0 else "**不稳定**")
        lines.append("| %s | %s | %.1f | %.3f | %s |" % (f, mode, m, v, verdict))

    lines += ["", "## 拆 2 条腿（按组合统计）", "",
              "| 组合类型 | 组数 | 可用步态 | 最小裕度 mm（范围） |", "|---|---|---|---|"]
    groups = {}
    for a, b in itertools.combinations(ids, 2):
        mode, m, v, gm = evaluate((a, b), seconds=3.0)
        groups.setdefault(mode, []).append(m)
    for mode, vals in groups.items():
        lines.append("| %s | %d | %s | %.1f ~ %.1f |" %
                     ("任意两条" if mode else "", len(vals), mode, min(vals), max(vals)))

    # 找出最差组合
    worst = []
    for a, b in itertools.combinations(ids, 2):
        mode, m, v, gm = evaluate((a, b), seconds=3.0)
        worst.append((m, a, b, mode, v))
    worst.sort()
    lines += ["", "## 最差 5 组（裕度最小）", "",
              "| 组合 | 步态 | 最小裕度 mm | 速度 m/s |", "|---|---|---|---|"]
    for m, a, b, mode, v in worst[:5]:
        lines.append("| %s + %s | %s | %.1f | %.3f |" % (a, b, mode, m, v))

    out = os.path.join(ROOT, "assets", "容错能力矩阵.md")
    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    print("\n已写入", out)


if __name__ == "__main__":
    main()
