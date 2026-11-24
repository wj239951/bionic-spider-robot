# -*- coding: utf-8 -*-
"""安全边界：急停链独立、模型 estop 只是触发源、状态门禁与零副作用回退。

对应方案 §1.3/§1.5 与验收项“reject 放行为 0”：
- 急停/保护/故障时只接受单步 stop/estop；
- 模型的 estop 必须经 SimWorld._set_estop（含舵机回中），不能自己碰硬件；
- 语音急停不依赖模型是否可用；
- reject/clarify/取消后的计划不得产生任何位移。
"""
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
from srobot.gait import Command
from srobot.plan import PlanRouter
from srobot.plan.backend import BaseBackend
from srobot.sim import SimWorld

UNKNOWN = "朝前移动大约二十厘米"
MOVE_PLAN = json.dumps({"type": "plan", "steps": [
    {"op": "move", "direction": "forward", "distance_m": 0.12, "speed": "normal"}]},
    ensure_ascii=False)
ESTOP_PLAN = json.dumps({"type": "plan", "steps": [{"op": "estop"}]})
REJECT_PLAN = json.dumps({"type": "reject", "message": "我没有手臂"},
                         ensure_ascii=False)
CLARIFY_PLAN = json.dumps({"type": "clarify", "message": "去哪个方向？"},
                          ensure_ascii=False)


class FakeBackend(BaseBackend):
    name = "fake"

    def __init__(self, reply=MOVE_PLAN, delay=0.0, health=True):
        super().__init__()
        self.reply = reply
        self.delay = float(delay)
        self.health = bool(health)
        self.texts = []

    def start(self):
        pass

    def infer(self, text, timeout=4.0):
        self.texts.append(text)
        self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        return self.reply


class FakeServo:
    def __init__(self):
        self.center_calls = 0
        self.frames = 0
        self.estop_hold = 0.2

    def center(self):
        self.center_calls += 1

    def apply(self, eng, dt):
        self.frames += 1

    def stats(self):
        return {"center_calls": self.center_calls, "frames": self.frames}


def make_world(servo=None, enabled=True):
    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    plan = {"enabled": bool(enabled), "mode": "enforce",
            "min_interval_s": 0.0, "audit_log": ""}
    return SimWorld(legs.build_robot(rc), gait.GaitConfig.from_dict(gc),
                    size=(160, 120), servo_bridge=servo,
                    plan_cfg={"plan": plan})


def make_router(world, reply=MOVE_PLAN, delay=0.0, health=True):
    fake = FakeBackend(reply, delay, health)
    router = PlanRouter({"plan": {"enabled": True, "mode": "enforce",
                                  "min_interval_s": 0.0, "timeout_s": 2.0,
                                  "audit_log": ""}},
                        backend=fake, runner=world.plan_runner)
    world.plan_router = router
    return router, fake


def pump(router, world, timeout=3.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        router.poll(world)
        if not router.telemetry()["pending"]:
            return
        time.sleep(0.002)
    raise AssertionError("推理未在 %.1fs 内结束" % timeout)


def pump_until(router, world, cond, timeout=2.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        router.poll(world)
        if cond():
            return True
        time.sleep(0.002)
    return False


def plan_of(*steps):
    return {"type": "plan", "steps": list(steps)}


def move(distance=0.12):
    return {"op": "move", "direction": "forward", "distance_m": distance,
            "speed": "normal"}


# ---------------------------------------------------------------- 急停链
def test_voice_estop_works_even_when_backend_unhealthy():
    world = make_world()
    router, fake = make_router(world, health=False)
    router.handle_text("急停", world)
    assert fake.texts == []
    assert world.task.estop and world.eng.estop
    assert world.task.mode is Mode.ESTOP


def test_voice_estop_works_when_plan_disabled():
    """安全词是独立安全链，不因 plan.enabled=false 而退化成“没听清”。"""
    world = make_world(enabled=False)
    fake = FakeBackend()
    router = PlanRouter({"plan": {"enabled": False, "mode": "shadow",
                                  "audit_log": ""}},
                        backend=fake, runner=world.plan_runner)
    world.plan_router = router
    router.handle_text("急停", world)
    assert fake.texts == []
    assert world.task.estop and world.eng.estop
    assert router.last_source == "safety"

    router.handle_text("别动", world)          # 非紧急安全词仍走规则 stop
    assert not fake.texts
    assert router.counters["rule_hit"] == 1


def test_voice_estop_stops_active_plan_and_servo_centers():
    servo = FakeServo()
    world = make_world(servo=servo)
    router, fake = make_router(world)
    assert world.plan_runner.enqueue(plan_of(move()), world) == []
    for _ in range(4):
        world._advance(0.05)
    assert world.plan_runner.active
    assert world.eng.body[0] > 0.0

    router.handle_text("急停", world)
    assert fake.texts == []
    assert world.task.estop and world.eng.estop
    assert not world.plan_runner.active
    assert servo.center_calls == 1

    x = world.eng.body[0]
    for _ in range(4):
        world._advance(0.05)
    assert abs(world.eng.body[0] - x) < 1e-9, "急停后不得再产生位移"


def test_model_estop_goes_through_world_set_estop():
    servo = FakeServo()
    world = make_world(servo=servo)
    router, _ = make_router(world, reply=ESTOP_PLAN)
    router.handle_text(UNKNOWN, world)
    pump(router, world)
    assert world.plan_runner.active
    assert not world.task.estop            # 入队阶段不碰硬件

    world._advance(0.02)
    assert world.task.estop and world.eng.estop
    assert servo.center_calls == 1
    # last_source 变成 safety 说明走的是 _set_estop 统一链路（on_estop）
    assert world.plan_router.last_source == "safety"
    assert world.plan_runner.stats["estop_suggested"] == 1


def test_estop_multi_step_rejected_before_execution():
    world = make_world()
    bad = json.dumps({"type": "plan", "steps": [move(), {"op": "estop"}]})
    router, _ = make_router(world, reply=bad)
    router.handle_text(UNKNOWN, world)
    pump(router, world)
    assert router.counters["schema_fail"] == 1
    assert world.plan_runner.stats["plans_started"] == 0
    world._advance(0.02)
    assert not world.task.estop


def test_world_estop_cancels_plan_and_does_not_resume():
    world = make_world()
    assert world.plan_runner.enqueue(plan_of(move()), world) == []
    world._advance(0.05)
    assert world.plan_runner.active

    world._set_estop(True)
    assert world.task.estop and world.eng.estop
    assert not world.plan_runner.active
    assert world.plan_runner.stats["cancelled"] == 1

    world._set_estop(False)
    x = world.eng.body[0]
    for _ in range(6):
        world._advance(0.05)
    assert not world.plan_runner.active, "解除急停后不得静默续跑旧计划"
    assert abs(world.eng.body[0] - x) < 1e-9


def test_estop_drops_pending_model_result_without_extra_clarify():
    servo = FakeServo()
    world = make_world(servo=servo)
    router, _ = make_router(world, delay=0.2)
    router.handle_text(UNKNOWN, world)
    world._set_estop(True)
    assert servo.center_calls == 1
    assert router.telemetry()["pending"] is False   # 急停即释放 slot
    assert pump_until(router, world, lambda: router.counters["model_late"] >= 1)
    assert router.counters["clarify"] == 0
    assert world.plan_runner.stats["plans_started"] == 0


# ---------------------------------------------------------------- 状态门禁
def test_health_failed_only_allows_single_stop():
    world = make_world()
    world.health = "failed"
    errs = world.plan_runner.enqueue(plan_of(move()), world)
    assert errs and "故障" in errs[0]
    assert world.plan_runner.enqueue(plan_of({"op": "stop"}), world) == []
    world.plan_runner.cancel("test")


def test_protect_mode_only_allows_single_stop():
    world = make_world()
    world.task._enter(Mode.PROTECT)
    errs = world.plan_runner.enqueue(plan_of(move()), world)
    assert errs and "保护" in errs[0]
    assert world.plan_runner.enqueue(plan_of({"op": "stop"}), world) == []
    world.plan_runner.cancel("test")


def test_joystick_preempts_active_plan():
    world = make_world()
    assert world.plan_runner.enqueue(plan_of(move()), world) == []
    world.joy.vx = 0.05
    world._advance(0.02)
    assert not world.plan_runner.active
    assert world.task.mode is Mode.MANUAL
    assert world.plan_runner.stats["cancelled"] == 1
    world.joy = Command()


# ---------------------------------------------------------------- 零副作用
@pytest.mark.parametrize("reply", [REJECT_PLAN, CLARIFY_PLAN])
def test_reject_and_clarify_produce_zero_motion(reply):
    world = make_world()
    router, _ = make_router(world, reply=reply)
    router.handle_text(UNKNOWN, world)
    pump(router, world)
    assert router.last_source in ("reject", "clarify")
    assert world.plan_runner.stats["plans_started"] == 0
    x = world.eng.body[0]
    for _ in range(4):
        world._advance(0.05)
    assert world.eng.body[0] == x
    assert not world.plan_runner.active


def test_plan_motion_reaches_gait_engine():
    """正向对照：同一路径下合法 plan 确实能推动机器人，排除“测试恒为零”。"""
    world = make_world()
    assert world.plan_runner.enqueue(plan_of(move()), world) == []
    x0 = world.eng.body[0]
    for _ in range(8):
        world._advance(0.05)
    assert world.eng.body[0] - x0 > 0.005, world.eng.telemetry()
    assert world.plan_runner.active
    world.plan_runner.cancel("test")
