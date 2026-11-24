# -*- coding: utf-8 -*-
"""PlanRouter：规则优先、模型兜底、shadow/enforce、超时/熔断/限流/坏输出。

对应方案 §4.1 的 router 行与 §1.3/§1.4：
- 规则命中、安全关键词永不调用模型；
- 只有规则 unknown 才提交模型，且单在途、4 s 级超时、失败熔断；
- shadow 只记录不执行，enforce 才把校验通过的 plan 交给共享 runner。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from srobot import config, gait, legs
from srobot.control.task import Mode
from srobot.plan import PlanRouter
from srobot.plan.backend import BaseBackend
from srobot.sim import SimWorld

# 规则词表（动作/目标/颜色）都不命中，且不含安全关键词
UNKNOWN = "朝前移动大约二十厘米"
PLAN_REPLY = json.dumps({"type": "plan", "steps": [
    {"op": "move", "direction": "forward", "distance_m": 0.12, "speed": "normal"}]},
    ensure_ascii=False)


class FakeBackend(BaseBackend):
    """记录调用、可注入延迟/异常/固定输出的假后端。"""

    name = "fake"

    def __init__(self, reply=PLAN_REPLY, delay=0.0, exc=None):
        super().__init__()
        self.reply = reply
        self.delay = float(delay)
        self.exc = exc
        self.health = True
        self.texts = []
        self.timeouts = []

    def start(self):
        self.health = True

    def infer(self, text, timeout=4.0):
        self.texts.append(text)
        self.timeouts.append(timeout)
        self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        if self.exc is not None:
            raise self.exc
        return self.reply


def make_world():
    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    return SimWorld(legs.build_robot(rc), gait.GaitConfig.from_dict(gc), size=(160, 120))


def make_router(world, mode="shadow", reply=PLAN_REPLY, delay=0.0, exc=None, **over):
    plan = {"enabled": True, "mode": mode, "min_interval_s": 0.0,
            "timeout_s": 2.0, "audit_log": ""}
    plan.update(over)
    fake = FakeBackend(reply, delay, exc)
    router = PlanRouter({"plan": plan}, backend=fake, runner=world.plan_runner)
    world.plan_router = router
    return router, fake


def pump(router, world, timeout=3.0):
    """轮询到在途推理结束（poll 不取 world.lock）。"""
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


# ---------------------------------------------------------------- 规则/安全优先
def test_rule_hit_never_calls_model():
    world = make_world()
    router, fake = make_router(world)
    router.handle_text("向左转", world)
    assert fake.texts == []
    assert world.task.mode is Mode.MANUAL
    assert router.last_source == "rule"
    assert router.counters["rule_hit"] == 1


@pytest.mark.parametrize("word", ["急停", "刹车", "立即停", "危险", "断电", "emergency"])
def test_emergency_words_estop_without_model(word):
    world = make_world()
    router, fake = make_router(world)
    router.handle_text(word, world)
    assert fake.texts == []
    assert world.task.estop and world.eng.estop
    assert router.last_source == "safety"
    assert router.counters["safety_bypass"] == 1


@pytest.mark.parametrize("word", ["别动", "停下", "停止", "站住"])
def test_stop_words_stop_without_model_or_estop(word):
    world = make_world()
    router, fake = make_router(world)
    router.handle_text(word, world)
    assert fake.texts == []
    assert not world.task.estop
    assert world.task.mode is Mode.IDLE
    assert router.last_source == "safety"


# ---------------------------------------------------------------- shadow / enforce
def test_unknown_goes_to_model_and_shadow_never_executes():
    world = make_world()
    router, fake = make_router(world, mode="shadow")
    router.handle_text(UNKNOWN, world)
    assert fake.texts == [UNKNOWN]
    assert router.telemetry()["pending"] is True
    pump(router, world)
    assert router.counters["model_used"] == 1
    assert router.counters["shadow_plans"] == 1
    assert router.last_source == "model_shadow"
    assert router.last_plan["ops"] == ["move"]
    assert router.last_plan["executable"] is True
    assert world.plan_runner.stats["plans_started"] == 0
    assert not world.plan_runner.active


def test_enforce_executes_through_shared_runner():
    world = make_world()
    router, _ = make_router(world, mode="enforce")
    assert router.runner is world.plan_runner
    router.handle_text(UNKNOWN, world)
    pump(router, world)
    assert router.last_source == "model"
    assert world.plan_runner.active
    assert world.plan_runner.stats["plans_started"] == 1
    world.plan_runner.cancel("test")


def test_model_estop_plan_is_only_a_request():
    world = make_world()
    reply = json.dumps({"type": "plan", "steps": [{"op": "estop"}]})
    router, _ = make_router(world, mode="enforce", reply=reply)
    router.handle_text(UNKNOWN, world)
    pump(router, world)
    assert world.plan_runner.active           # 尚未推进，不在这里碰硬件
    assert not world.task.estop
    world.plan_runner.step(0.005, world)      # 推进后才置请求位
    assert world.plan_runner.take_estop() is True
    assert not world.task.estop               # 由 sim 线程锁外统一走 _set_estop


# ---------------------------------------------------------------- 失败回退
def test_bad_json_falls_back_to_clarify():
    world = make_world()
    router, _ = make_router(world, mode="enforce", reply="抱歉，我不知道。")
    router.handle_text(UNKNOWN, world)
    pump(router, world)
    assert router.counters["schema_fail"] == 1
    assert router.last_source == "clarify"
    assert "换一种说法" in router.last_reply
    assert world.plan_runner.stats["plans_started"] == 0


def test_schema_violation_never_executes():
    world = make_world()
    bad = json.dumps({"type": "plan", "steps": [
        {"op": "move", "direction": "forward", "distance_m": 0.9, "speed": "normal"}]})
    router, _ = make_router(world, mode="enforce", reply=bad)
    router.handle_text(UNKNOWN, world)
    pump(router, world)
    assert router.counters["schema_fail"] == 1
    assert "不能执行" in router.last_reply
    assert router.last_plan is None
    assert world.plan_runner.stats["plans_started"] == 0


def test_timeout_clarifies_and_drops_late_result():
    world = make_world()
    router, fake = make_router(world, mode="enforce", timeout_s=0.5, delay=0.7)
    router.handle_text(UNKNOWN, world)
    assert pump_until(router, world,
                      lambda: router.counters["model_timeout"] >= 1)
    assert router.last_source == "clarify"
    assert "超时" in router.last_reply
    # 新语义：超时即释放 slot，不等 worker 跑完
    assert router.telemetry()["pending"] is False
    pump_until(router, world, lambda: router.counters["model_late"] >= 1)
    assert fake.calls == 1
    assert world.plan_runner.stats["plans_started"] == 0


def test_timeout_releases_slot_for_next_command():
    """超时后下一条指令不能因为“旧推理还没完”被判 busy。"""
    world = make_world()
    router, fake = make_router(world, mode="shadow", timeout_s=0.5, delay=0.7)
    router.handle_text(UNKNOWN, world)
    assert pump_until(router, world,
                      lambda: router.counters["model_timeout"] >= 1)
    router.handle_text(UNKNOWN + "呢", world)
    assert router.counters["busy"] == 0
    # 单线程 executor 仍被第一个慢 infer 占着，等它进入第二趟再断言
    assert pump_until(router, world, lambda: len(fake.texts) >= 2, timeout=1.0)
    pump_until(router, world, lambda: router.counters["model_late"] >= 1)
    pump_until(router, world, lambda: router.telemetry()["pending"] is False)


def test_backend_timeout_error_is_counted_as_timeout():
    world = make_world()
    router, _ = make_router(world, mode="shadow",
                            exc=TimeoutError("推理超过 0.05s"))
    router.handle_text(UNKNOWN, world)
    pump(router, world)
    assert router.counters["model_timeout"] == 1
    assert router.counters["model_error"] == 0
    assert "超时" in router.last_reply


def test_circuit_breaker_opens_and_stops_calling_model():
    world = make_world()
    router, fake = make_router(world, reply="not json",
                               circuit_fail_threshold=2)
    for _ in range(2):
        router.handle_text(UNKNOWN, world)
        pump(router, world)
    assert router.circuit_open
    assert "熔断" in router.last_error
    n = len(fake.texts)
    router.handle_text(UNKNOWN, world)
    assert len(fake.texts) == n
    assert router.last_source == "clarify"
    assert router.counters["clarify"] >= 3


def test_busy_keeps_single_inflight():
    world = make_world()
    router, fake = make_router(world, reply=PLAN_REPLY, delay=0.2)
    router.handle_text(UNKNOWN, world)
    router.handle_text(UNKNOWN, world)
    assert len(fake.texts) == 1
    assert router.counters["busy"] == 1
    pump(router, world)
    assert router.counters["model_requests"] == 1


def test_rate_limit_skips_model_call():
    world = make_world()
    router, fake = make_router(world, min_interval_s=10.0)
    router.handle_text(UNKNOWN, world)
    pump(router, world)
    router.handle_text(UNKNOWN, world)
    assert router.counters["rate_limited"] == 1
    assert len(fake.texts) == 1
    assert router.last_source == "clarify"


def test_long_input_and_noise_skip_model():
    world = make_world()
    router, fake = make_router(world, max_input_chars=50)
    router.handle_text("啊" * 60, world)
    assert fake.texts == []
    assert router.counters["clarify"] == 1
    router.handle_text("……", world)
    assert fake.texts == []
    assert router.counters["clarify"] == 2


def test_state_gate_blocks_model_while_estop():
    world = make_world()
    router, fake = make_router(world)
    world._set_estop(True)
    router.handle_text(UNKNOWN, world)
    assert fake.texts == []
    assert router.last_source == "clarify"


def test_estop_drops_inflight_result_without_extra_clarify():
    world = make_world()
    router, _ = make_router(world, mode="enforce", delay=0.2)
    router.handle_text(UNKNOWN, world)
    world._set_estop(True)                    # on_estop → drop_pending
    # 急停时在途记录立即移出 slot；晚到的结果只记 model_late
    assert router.telemetry()["pending"] is False
    assert pump_until(router, world, lambda: router.counters["model_late"] >= 1)
    assert router.counters["clarify"] == 0
    assert router.last_source == "safety"
    assert world.plan_runner.stats["plans_started"] == 0


# ---------------------------------------------------------------- 回滚 / 话术 / 遥测
def test_plan_disabled_is_pure_rule():
    world = make_world()
    fake = FakeBackend(PLAN_REPLY)
    router = PlanRouter({"plan": {"enabled": False, "mode": "shadow",
                                  "audit_log": ""}},
                        backend=fake, runner=world.plan_runner)
    world.plan_router = router
    router.handle_text("向左转", world)
    assert world.task.mode is Mode.MANUAL
    assert router.last_source == "rule"
    router.handle_text(UNKNOWN, world)
    assert fake.texts == []
    assert router.last_source == "clarify"
    assert router.cfg.active is False


def test_reject_reply_has_no_side_effects():
    world = make_world()
    reply = json.dumps({"type": "reject", "message": "我没有手臂"},
                       ensure_ascii=False)
    router, _ = make_router(world, mode="enforce", reply=reply)
    router.handle_text(UNKNOWN, world)
    pump(router, world)
    assert router.counters["reject"] == 1
    assert router.last_source == "reject"
    assert "这个我做不了" in router.last_reply
    assert not world.plan_runner.active
    assert world.plan_runner.stats["plans_started"] == 0


def test_clarify_reply_has_no_side_effects():
    world = make_world()
    reply = json.dumps({"type": "clarify", "message": "去哪个方向？"},
                       ensure_ascii=False)
    router, _ = make_router(world, mode="enforce", reply=reply)
    router.handle_text(UNKNOWN, world)
    pump(router, world)
    assert router.counters["clarify"] == 1
    assert router.last_source == "clarify"
    assert "请具体说" in router.last_reply
    assert world.plan_runner.stats["plans_started"] == 0


def test_state_contains_plan_telemetry():
    world = make_world()
    router, _ = make_router(world, mode="shadow")
    router.handle_text(UNKNOWN, world)
    pump(router, world)
    plan = world.state()["plan"]
    assert plan["enabled"] is True and plan["mode"] == "shadow"
    assert plan["last_source"] == "model_shadow"
    assert plan["limits"]["vx"] == 0.085
    assert plan["model_used"] == 1
    assert "runner" in plan and "stats" in plan["runner"]


def test_audit_log_records_shadow(tmp_path):
    world = make_world()
    audit = tmp_path / "plan_audit.jsonl"
    router, _ = make_router(world, mode="shadow", audit_log=str(audit))
    router.handle_text(UNKNOWN, world)
    pump(router, world)
    lines = audit.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert rec["type"] == "plan"
    assert rec["executed"] is False
    assert rec["mode"] == "shadow"


def test_apply_plan_flag_off_rolls_back():
    from run_sim import apply_plan_flag

    out = apply_plan_flag({"plan": {"enabled": True, "mode": "enforce"}},
                          "off", None)
    assert out["plan"]["enabled"] is False
    assert out["plan"]["mode"] == "off"
    out = apply_plan_flag({}, "shadow", "llama_server")
    assert out["plan"]["enabled"] is True
    assert out["plan"]["backend"] == "llama_server"


# ---------------------------------------------------------------- 多动作预判（仅路由）
MULTI = "先左转再往前走"


def test_multi_action_routes_to_model_in_enforce():
    world = make_world()
    router, fake = make_router(world, mode="enforce")
    router.handle_text(MULTI, world)
    assert fake.texts == [MULTI]                 # 不再只执行规则首动作
    assert router.counters["multi_action"] == 1
    assert router.counters["rule_hit"] == 0
    assert world.task.mode is Mode.IDLE
    pump(router, world)
    assert router.last_source == "model"
    assert world.plan_runner.stats["plans_started"] == 1
    world.plan_runner.cancel("test")


def test_multi_action_shadow_keeps_rule_and_logs_model():
    world = make_world()
    router, fake = make_router(world, mode="shadow")
    router.handle_text(MULTI, world)
    assert fake.texts == [MULTI]                 # 影子只观察
    assert world.task.mode is Mode.MANUAL       # 执行仍是旧规则路径
    assert router.counters["rule_truncated"] == 1
    pump(router, world)
    assert router.counters["shadow_plans"] == 1
    assert world.plan_runner.stats["plans_started"] == 0


def test_single_action_phrase_stays_on_rule():
    world = make_world()
    router, fake = make_router(world, mode="enforce")
    router.handle_text("向左转", world)
    assert fake.texts == []
    assert router.counters["multi_action"] == 0
    assert router.counters["rule_hit"] == 1
    assert world.task.mode is Mode.MANUAL


def test_multi_action_detector_cases():
    world = make_world()
    router, _ = make_router(world, mode="shadow")
    yes = ["先左转再往前走", "往前走然后停下", "左转，右转", "前进再后退",
           "先蹲下最后回来"]
    no = ["向左转", "往前走", "去找红色的瓶子", "好的，去找红色的瓶子",
          "先停下"]
    for text in yes:
        assert router._multi_action(text) is True, text
    for text in no:
        assert router._multi_action(text) is False, text


def test_multi_action_route_can_be_disabled():
    world = make_world()
    router, fake = make_router(world, mode="enforce", multi_action_route=False)
    router.handle_text(MULTI, world)
    assert fake.texts == []
    assert router.counters["rule_hit"] == 1


# ---------------------------------------------------------------- 结果缓存 / 填充语

def test_plan_cache_avoids_second_inference():
    world = make_world()
    router, fake = make_router(world, mode="enforce")
    router.handle_text(UNKNOWN, world)
    pump(router, world)
    world.plan_runner.cancel("test")
    router.handle_text(UNKNOWN, world)
    assert router.counters["cache_hit"] == 1
    assert len(fake.texts) == 1
    assert router.last_source == "cache"
    assert world.plan_runner.stats["plans_started"] == 2
    world.plan_runner.cancel("test")


def test_plan_cache_can_be_disabled():
    world = make_world()
    router, fake = make_router(world, mode="enforce", cache_plans=False)
    router.handle_text(UNKNOWN, world)
    pump(router, world)
    world.plan_runner.cancel("test")
    router.handle_text(UNKNOWN, world)
    pump(router, world)
    assert router.counters["cache_hit"] == 0
    assert len(fake.texts) == 2
    world.plan_runner.cancel("test")


def test_filler_spoken_while_model_pending():
    world = make_world()
    router, _ = make_router(world, mode="shadow", delay=0.2,
                            filler_text="我看一下", filler_delay_s=0.0)
    router.handle_text(UNKNOWN, world)
    router.poll(world)
    assert router.counters["filler"] == 1
    assert "我看一下" in router.last_reply
    assert "我看一下" in world.task.speech
    router.poll(world)                          # 只补一次
    assert router.counters["filler"] == 1
    pump(router, world)


def test_filler_empty_by_default():
    world = make_world()
    router, _ = make_router(world, mode="shadow", delay=0.05)
    router.handle_text(UNKNOWN, world)
    router.poll(world)
    assert router.counters["filler"] == 0
    pump(router, world)


# ---------------------------------------------------------------- 审查修复回归

def test_stop_discards_inflight():
    """“停下”到达时必须丢弃在途推理，旧计划晚到不得重新入队执行。"""
    world = make_world()
    router, _ = make_router(world, mode="enforce", delay=0.2)
    router.handle_text(UNKNOWN, world)
    assert router.telemetry()["pending"] is True

    router.handle_text("停下", world)
    # 旧行为：此处 pending 仍为 True，且晚到的计划会 enqueue 成功
    assert router.telemetry()["pending"] is False
    assert pump_until(router, world, lambda: router.counters["model_late"] >= 1)
    assert router.counters["clarify"] == 0
    assert world.plan_runner.stats["plans_started"] == 0
    assert world.task.mode is Mode.IDLE


def test_cache_hit_uses_precheck():
    """忙（上一份计划未跑完）时命中缓存：不执行、不删条目，空闲后仍能命中。"""
    world = make_world()
    router, fake = make_router(world, mode="enforce")
    router.handle_text(UNKNOWN, world)
    pump(router, world)
    world.plan_runner.cancel("test")
    assert router.telemetry()["cache_size"] == 1

    assert world.plan_runner.enqueue(json.loads(PLAN_REPLY), world) == []
    router.handle_text(UNKNOWN, world)
    # 旧行为：enqueue 因 busy 失败后把合法条目 pop 掉，cache_size 归零
    assert router.telemetry()["cache_size"] == 1
    assert router.counters["cache_hit"] == 0
    assert router.last_source == "clarify"       # 忙 → 回澄清，但缓存保留

    world.plan_runner.cancel("test")
    router.handle_text(UNKNOWN, world)
    assert router.counters["cache_hit"] == 1
    assert router.last_source == "cache"
    assert len(fake.texts) == 1
    world.plan_runner.cancel("test")


def test_multi_action_reads_cache():
    """多动作句走模型前先查缓存，第二次同文本不再推理。"""
    world = make_world()
    router, fake = make_router(world, mode="enforce")
    router.handle_text(MULTI, world)
    pump(router, world)
    world.plan_runner.cancel("test")
    assert router.telemetry()["cache_size"] == 1

    router.handle_text(MULTI, world)
    # 旧行为：第二次仍会 _submit，fake.texts 变 2 个、cache_hit 为 0
    assert fake.texts == [MULTI]
    assert router.counters["cache_hit"] == 1
    assert router.counters["multi_action"] == 2
    assert router.counters["rule_truncated"] == 0
    assert router.last_source == "cache"
    world.plan_runner.cancel("test")


# ---------------------------------------------------------------- 第二批（Medium）回归

def test_stale_append_not_lost_during_drain():
    """_drain_stale 重绑 _stale 时，Web 线程的 _detach 不能丢记录。"""
    from concurrent.futures import Future

    from srobot.plan.router import _Inflight

    world = make_world()
    router, _ = make_router(world, mode="shadow")
    gate = threading.Event()

    class _SlowDone(Future):
        def done(self):
            gate.set()              # 让 detacher 在“重绑前一刻”插入
            time.sleep(0.05)
            return False            # 留在 keep 里，最后才整体重绑

    slow = _SlowDone()
    router._stale.append(_Inflight(fut=slow, text="old", t0=0.0, deadline=0.0))
    added = []

    def _adder():
        gate.wait(1.0)
        fut = Future()
        fut.set_result(None)
        router._detach(_Inflight(fut=fut, text="new", t0=0.0, deadline=0.0), "race")
        added.append(True)

    th = threading.Thread(target=_adder)
    th.start()
    router._drain_stale()
    th.join(1.0)
    assert added == [True]
    # 旧行为：self._stale = keep 覆盖了并发 append，只剩 1 条
    assert len(router._stale) == 2


def test_timeout_s_has_floor():
    """timeout_s 配成 0/负数时按 0.5s 兜底，不能每条指令立即超时。"""
    world = make_world()
    router, _ = make_router(world, timeout_s=0.0)
    assert router.cfg.timeout_s == 0.5

    world2 = make_world()
    router2, _ = make_router(world2, timeout_s=-3.0)
    assert router2.cfg.timeout_s == 0.5

    world3 = make_world()
    router3, _ = make_router(world3, mode="shadow", timeout_s=0.0, delay=0.2)
    router3.handle_text(UNKNOWN, world3)
    pump(router3, world3)
    # 旧行为：deadline = t0 + 0，第一次 poll 即超时
    assert router3.counters["model_timeout"] == 0
    assert router3.counters["model_used"] == 1


def test_queued_inference_uses_remaining_budget():
    """排队等 stale 推理耗掉的时间，要从后续推理的预算里扣掉。"""
    world = make_world()
    router, fake = make_router(world, mode="shadow", timeout_s=1.0, delay=0.6)
    router.handle_text(UNKNOWN, world)          # #1 占住 worker
    router.handle_text("停下", world)           # 丢弃 #1，slot 立即释放
    assert router.telemetry()["pending"] is False

    router.handle_text(UNKNOWN + "呢", world)   # #2 排到 #1 后面
    assert pump_until(router, world, lambda: len(fake.timeouts) >= 2, timeout=2.0)
    assert fake.timeouts[0] > 0.9               # #1 未排队，拿满预算
    # 旧行为：第二个任务仍拿满 1.0s，不扣排队时间
    assert fake.timeouts[1] < 0.8
    assert pump_until(router, world,
                      lambda: router.counters["model_late"] >= 2, timeout=2.0)


# ---------------------------------------------------------------- 第三批（Low）回归

def test_cache_size_zero_disables_cache():
    """cache_size: 0 表示关闭缓存，不能被 max(1, …) 抬成 1。"""
    world = make_world()
    router, fake = make_router(world, mode="enforce", cache_size=0)
    router.handle_text(UNKNOWN, world)
    pump(router, world)
    world.plan_runner.cancel("test")
    assert router.telemetry()["cache_size"] == 0

    router.handle_text(UNKNOWN, world)
    pump(router, world)
    # 旧行为：仍存 1 条，第二次直接命中，texts 只有 1 次
    assert fake.texts == [UNKNOWN, UNKNOWN]
    assert router.counters["cache_hit"] == 0
    world.plan_runner.cancel("test")


def test_busy_and_rate_replies_are_distinct():
    """busy/rate 不能都说“没听清”：一个要等，一个要说慢点。"""
    world = make_world()
    router, _ = make_router(world, mode="shadow")
    assert world.plan_runner.enqueue(json.loads(PLAN_REPLY), world) == []
    router.handle_text(UNKNOWN, world)
    assert "上一条" in router.last_reply
    assert "没听清" not in router.last_reply
    world.plan_runner.cancel("test")

    world2 = make_world()
    router2, _ = make_router(world2, mode="shadow", min_interval_s=5.0)
    router2.handle_text(UNKNOWN, world2)
    pump(router2, world2)
    assert router2.last_source == "model_shadow"
    router2.handle_text(UNKNOWN, world2)
    assert "慢" in router2.last_reply
    assert "没听清" not in router2.last_reply


# ---------------------------------------------------------------- 第四批（复审 High/Medium）回归

def test_drop_pending_window_between_poll_and_enqueue(monkeypatch):
    """poll 清空 _inflight 到 enqueue 之间的窗口里，急停/新指令必须仍能作废旧结果。

    时序：结果已取回 → poll 把 _inflight 置空 → 校验计划时急停到达。
    旧实现下 drop_pending 找不到在途记录直接返回，旧计划照样 enqueue
    （急停之后仍然会动）；新实现按代际作废，且不影响后续新指令。
    """
    import srobot.plan.router as rmod

    world = make_world()
    router, _ = make_router(world, mode="enforce")
    real = rmod.validate_project_plan
    fired = []

    def _hook(obj, max_steps):
        if not fired:
            fired.append(1)
            assert router.telemetry()["pending"] is False   # 已在窗口内
            router.drop_pending("estop-window")             # 急停恰好落在窗口内
        return real(obj, max_steps)

    monkeypatch.setattr(rmod, "validate_project_plan", _hook)
    router.handle_text(UNKNOWN, world)
    pump(router, world)
    # 旧行为：旧计划仍然入队，plans_started == 1
    assert world.plan_runner.stats["plans_started"] == 0
    assert router.counters["model_late"] == 1

    # 窗口期的作废不能波及后续指令：新指令必须照常提交并执行
    router.handle_text(UNKNOWN + "呢", world)
    assert router.counters["busy"] == 0
    pump(router, world)
    assert world.plan_runner.stats["plans_started"] == 1
    world.plan_runner.cancel("test")


def test_late_result_not_double_counted():
    """超时/急停放弃的记录，done 分支与 _drain_stale 只能计一次 model_late。"""
    from concurrent.futures import Future

    from srobot.plan.router import _Inflight

    world = make_world()
    router, _ = make_router(world, mode="shadow")

    class _DropOnDone(Future):
        """done() 判定期间让急停插进来：记录先进 _stale，再由 done 分支回填。"""

        def __init__(self):
            super().__init__()
            self.fired = False

        def done(self):
            if not self.fired:
                self.fired = True
                router.drop_pending("estop")
            return super().done()

    fut = _DropOnDone()
    fut.set_result(PLAN_REPLY)
    rec = _Inflight(fut=fut, text="old", t0=time.time() - 1.0,
                    deadline=time.time() - 1.0)
    router._inflight = rec
    router.poll(world)          # done 分支：结果晚到，记录同时已在 _stale
    router.poll(world)          # 下一轮若未清理 _stale 会再计一次
    # 旧行为：2
    assert router.counters["model_late"] == 1
    assert router.telemetry()["stale"] == 0
