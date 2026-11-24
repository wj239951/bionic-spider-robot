#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v13 gold plan 回放：不加载模型，只验证 schema 与 Runner 可执行率。

用法：
    python tools/replay_plans.py
    python tools/replay_plans.py --dataset D:/models/qwen3-0.6b-spider-nl2plan-dataset
    python tools/replay_plans.py --limit 20 --dt 0.05

判定口径：
- schema 合法：数据集 `validate_output`（逐字移植）+ 项目限幅；
- 可执行：`PlanRunner.enqueue()` 无错误，且用固定 dt 推进到计划结束（含终态动作
  交给 TaskState）——只跑 Runner 计时，不推进步态/相机，因此不是整机联调；
- estop 单步：额外要求请求位被触发，并走一次 `SimWorld._set_estop(True/False)`
  验证统一急停链路可被调用。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from srobot import config, gait, legs
from srobot.plan import validate_output, validate_project_plan
from srobot.sim import SimWorld

DEFAULT_DATASET = os.environ.get(
    "SPIDER_NL2PLAN_DATASET", r"D:\models\qwen3-0.6b-spider-nl2plan-dataset")


def load_rows(path: str):
    test_jsonl = os.path.join(path, "data", "plans", "test.jsonl")
    rows = []
    with open(test_jsonl, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def make_world() -> SimWorld:
    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    return SimWorld(legs.build_robot(rc), gait.GaitConfig.from_dict(gc),
                    size=(64, 48),
                    plan_cfg={"plan": {"enabled": False, "max_steps": 4,
                                       "max_step_s": 5.0, "audit_log": ""}})


def replay(world: SimWorld, plan: dict, dt: float, max_ticks: int):
    """返回 (ok, reason, ticks, truncated_delta, estop)。只跑 Runner，不跑步态。"""
    runner = world.plan_runner
    finished0 = runner.stats["plans_finished"]
    fail0 = runner.stats["exec_fail"]
    trunc0 = runner.stats["truncated"]
    errs = runner.enqueue(plan, world)
    if errs:
        return False, errs[0], 0, 0, False
    ticks = 0
    estop = False
    while runner.active and ticks < max_ticks:
        runner.step(dt, world)
        if runner.take_estop():
            estop = True
            world._set_estop(True)
            world._set_estop(False)
        ticks += 1
    trunc = runner.stats["truncated"] - trunc0
    if runner.active:
        runner.cancel("replay_timeout")
        return False, "超过 %d 个 tick 仍未结束" % max_ticks, ticks, trunc, estop
    if runner.stats["exec_fail"] > fail0:
        return False, runner.last_error or "exec_fail", ticks, trunc, estop
    if runner.stats["plans_finished"] <= finished0:
        return False, runner.last_error or "未正常结束", ticks, trunc, estop
    return True, "", ticks, trunc, estop


def main() -> int:
    ap = argparse.ArgumentParser(description="v13 gold plan 回放（不加载模型）")
    ap.add_argument("--dataset", default=DEFAULT_DATASET)
    ap.add_argument("--limit", type=int, default=0, help="只回放前 N 条 plan（0=全部）")
    ap.add_argument("--dt", type=float, default=0.05, help="回放步长（秒）")
    args = ap.parse_args()

    rows = load_rows(args.dataset)
    kinds = Counter()
    schema_bad = []
    for r in rows:
        out = r.get("output") or {}
        errs = validate_output(out)
        if not errs and out.get("type") == "plan":
            errs = validate_project_plan(out, 4)
        if errs:
            schema_bad.append((r.get("id"), errs[:2]))
        kinds[str(out.get("type"))] += 1

    plans = [r for r in rows if (r.get("output") or {}).get("type") == "plan"]
    if args.limit:
        plans = plans[:args.limit]

    world = make_world()
    max_ticks = int(round(5.0 / max(1e-3, args.dt))) * 4 + 20
    ok_plans, bad_plans = 0, []
    trunc_total, estop_total = 0, 0
    ops = Counter()
    for r in plans:
        plan = r["output"]
        ops.update(s.get("op") for s in plan.get("steps") or [])
        ok, reason, ticks, trunc, estop = replay(world, plan, args.dt, max_ticks)
        trunc_total += trunc
        estop_total += int(estop)
        if ok:
            ok_plans += 1
        else:
            bad_plans.append((r.get("id"), reason, ticks))

    n_plan = len(plans)
    rate = 100.0 * ok_plans / n_plan if n_plan else 0.0
    print("v13 gold plan 回放（无模型）")
    print("  数据集：%s" % args.dataset)
    print("  总条数：%d  %s" % (len(rows), dict(sorted(kinds.items()))))
    print("  schema/限幅合法：%d/%d" % (len(rows) - len(schema_bad), len(rows)))
    if schema_bad:
        print("  非法样例：%s" % (schema_bad[:3],))
    print("  plan 回放：%d/%d 可执行（%.1f%%）" % (ok_plans, n_plan, rate))
    print("  estop 单步触发：%d  单步截断：%d  op 分布：%s"
          % (estop_total, trunc_total, dict(sorted(ops.items()))))
    if bad_plans:
        print("  失败样例：%s" % (bad_plans[:5],))
    return 0 if ok_plans == n_plan and not schema_bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
