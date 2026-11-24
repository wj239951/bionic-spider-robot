# -*- coding: utf-8 -*-
"""PlanRunner：每 op 的 Command 参数与时长、取消/抢占、单步截断、gold 回放。"""
from __future__ import annotations

import json
import os
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from srobot import config, gait, legs
from srobot.control.task import Mode
from srobot.plan import PlanRunner
from srobot.sim import SimWorld

DATASET = os.environ.get("SPIDER_NL2PLAN_DATASET",
                         r"D:\models\qwen3-0.6b-spider-nl2plan-dataset")
TEST_JSONL = os.path.join(DATASET, "data", "plans", "test.jsonl")


def make_world(mode="enforce", **over):
    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    plan = {"enabled": True, "mode": mode, "min_interval_s": 0.0, "audit_log": ""}
    plan.update(over)
    return SimWorld(legs.build_robot(rc), gait.GaitConfig.from_dict(gc),
                    size=(160, 120), plan_cfg={"plan": plan})


def plan_of(*steps):
    return {"type": "plan", "steps": list(steps)}


def move(direction="forward", distance=0.12, speed="normal"):
    return {"op": "move", "direction": direction, "distance_m": distance, "speed": speed}


def turn(direction="left", angle=90, speed="normal"):
    return {"op": "turn", "direction": direction, "angle_deg": angle, "speed": speed}


def run_ticks(runner, world, dt=0.005, limit=2000):
    """跑到计划结束，返回 (命令 tick 数, 最后一个非零命令)。"""
    ticks, last = 0, None
    cmd = runner.step(dt, world)
    if cmd is not None:
        ticks += 1
        if abs(cmd.vx) + abs(cmd.vy) + abs(cmd.wz) > 0:
            last = cmd
    while runner.active and ticks < limit:
        cmd = runner.step(dt, world)
        if cmd is not None:
            ticks += 1
            if abs(cmd.vx) + abs(cmd.vy) + abs(cmd.wz) > 0:
                last = cmd
    return ticks, last


def test_move_command_and_duration():
    world = make_world()
    runner = world.plan_runner
    assert runner.enqueue(plan_of(move(distance=0.12, speed="normal"))) == []
    ticks, last = run_ticks(runner, world)
    assert last.vx == pytest.approx(0.06)
    assert last.vy == 0.0 and last.wz == 0.0
    assert abs(ticks * 0.005 - 2.0) < 0.05      # 0.12 m / 0.06 m/s
    assert runner.stats["plans_finished"] == 1
    assert not runner.active


def test_move_backward_and_strafe_cap():
    world = make_world()
    runner = world.plan_runner
    assert runner.enqueue(plan_of(move("backward", 0.06, "fast"))) == []
    cmd = runner.step(0.005, world)
    assert cmd.vx == pytest.approx(-0.085)

    runner.cancel("test")
    assert runner.enqueue(plan_of(move("left", 0.20, "fast"))) == []
    cmd = runner.step(0.005, world)
    assert cmd.vx == 0.0 and cmd.vy == pytest.approx(0.05)   # 横移上限 0.05
    assert runner.telemetry()["remaining_s"] == pytest.approx(4.0)


def test_turn_command_and_duration():
    world = make_world()
    runner = world.plan_runner
    assert runner.enqueue(plan_of(turn("left", 90, "normal"))) == []
    ticks, last = run_ticks(runner, world)
    assert last.wz == pytest.approx(0.45)
    assert abs(ticks * 0.005 - (3.14159265 / 2 / 0.45)) < 0.05


def test_single_step_truncated_at_max():
    world = make_world(max_step_s=5.0)
    runner = world.plan_runner
    assert runner.enqueue(plan_of(turn("right", 180, "slow"))) == []
    cmd = runner.step(0.005, world)
    assert cmd.wz == pytest.approx(-0.25)
    assert runner.telemetry()["remaining_s"] == pytest.approx(5.0)
    assert runner.stats["truncated"] == 1


def test_speed_and_stand_are_immediate():
    world = make_world()
    runner = world.plan_runner
    assert runner.enqueue(plan_of({"op": "speed", "level": "slow"},
                                  move(distance=0.06))) == []
    cmd = runner.step(0.005, world)
    assert world.task.speed_gear == pytest.approx(0.6)
    assert cmd.vx == pytest.approx(0.06)        # speed 后继续执行 move
    runner.cancel("test")

    # stand 与 speed 同属首步动作（数据集契约不允许 speed+stand 连用）
    assert runner.enqueue(plan_of({"op": "stand"},
                                  move(distance=0.06))) == []
    cmd = runner.step(0.005, world)
    assert world.task.mode is Mode.IDLE
    assert cmd.vx == pytest.approx(0.06)
    runner.cancel("test")


def test_terminal_seek_hands_over_to_task():
    world = make_world()
    runner = world.plan_runner
    assert runner.enqueue(plan_of(move(distance=0.06),
                                  {"op": "seek", "target": "bottle",
                                   "color": "red"})) == []
    ticks, _ = run_ticks(runner, world, limit=1000)
    assert ticks > 0
    assert not runner.active
    assert world.task.mode is Mode.SEEK
    assert world.task.target is not None
    assert world.task.target.target == "bottle"
    assert world.task.target.color == "red"


def test_stop_step_returns_idle():
    world = make_world()
    runner = world.plan_runner
    assert runner.enqueue(plan_of({"op": "stop"})) == []
    assert runner.step(0.005, world) is None
    assert not runner.active
    assert world.task.mode is Mode.IDLE


def test_estop_step_only_requests_world_estop():
    world = make_world()
    runner = world.plan_runner
    assert runner.enqueue(plan_of({"op": "estop"})) == []
    assert runner.step(0.005, world) is None
    assert not runner.active
    assert runner.stats["estop_suggested"] == 1
    assert runner.take_estop() is True
    assert runner.take_estop() is False          # 只取一次


def test_cancel_on_joystick_and_estop():
    world = make_world()
    runner = world.plan_runner
    assert runner.enqueue(plan_of(move())) == []
    assert runner.step(0.005, world) is not None
    world.joy.vx = 0.05
    assert runner.step(0.005, world) is None
    assert not runner.active
    assert runner.stats["cancelled"] == 1

    world.joy = type(world.joy)()
    assert runner.enqueue(plan_of(move())) == []
    world._set_estop(True)
    assert runner.step(0.005, world) is None
    assert not runner.active
    assert runner.stats["cancelled"] == 2


def test_state_gate_rejects_motion_while_estop():
    world = make_world()
    world._set_estop(True)
    errs = world.plan_runner.enqueue(plan_of(move()), world)
    assert errs and "急停" in errs[0]
    assert world.plan_runner.enqueue(plan_of({"op": "stop"}), world) == []


def test_precheck_has_no_side_effects():
    runner = PlanRunner({"plan": {"audit_log": ""}})
    assert runner.precheck(plan_of(move())) == []
    assert not runner.active
    assert runner.stats["plans_started"] == 0
    assert runner.precheck(plan_of({"op": "estop"}, move())) != []


def test_tfa_ttc_recorded_on_finish():
    """TFA/TTC 分开埋点：TFA=指令到首动作，TTC=指令到计划结束。"""
    world = make_world()
    runner = world.plan_runner
    t0 = time.time() - 0.15                     # 模拟“模型已花了 150 ms”
    assert runner.enqueue(plan_of(move(distance=0.06)), world, t0=t0) == []
    run_ticks(runner, world)
    assert runner.last_tfa_ms >= 140
    assert runner.last_ttc_ms >= 150
    tel = runner.telemetry()
    assert tel["tfa_p50_ms"] >= 140 and tel["ttc_p50_ms"] >= 150
    assert tel["progress"] == "0/0"


def test_progress_reports_current_step():
    world = make_world()
    runner = world.plan_runner
    assert runner.enqueue(plan_of(move(distance=0.06), move(distance=0.06))) == []
    runner.step(0.005, world)
    assert runner.telemetry()["progress"] == "1/2"
    runner.cancel("test")
    assert runner.telemetry()["progress"] == "0/0"


def test_cancel_does_not_record_timing():
    world = make_world()
    runner = world.plan_runner
    assert runner.enqueue(plan_of(move()), world, t0=time.time() - 0.2) == []
    runner.step(0.005, world)
    runner.cancel("test")
    assert runner.last_tfa_ms == 0.0 and runner.last_ttc_ms == 0.0


@pytest.mark.skipif(not os.path.exists(TEST_JSONL), reason="v13 数据集不在本机")
def test_all_v13_gold_plans_executable():
    rows = []
    with open(TEST_JSONL, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    plans = [r for r in rows if r["output"].get("type") == "plan"]
    assert len(plans) == 175
    runner = PlanRunner({"plan": {"audit_log": ""}})
    bad = [(r["id"], runner.precheck(r["output"])) for r in plans
           if runner.precheck(r["output"])]
    assert not bad, bad[:3]
