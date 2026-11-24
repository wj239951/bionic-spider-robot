# -*- coding: utf-8 -*-
"""Plan 输出契约：数据集 validate_output 移植 + 项目限幅。

对应方案 §4.1 第一行：合法/非法 op、超范围、序列、estop 多步、空输出、中文。
"""
from __future__ import annotations

import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from srobot.plan.schema import (PROJECT_LIMITS, SYSTEM_PROMPT_PATH, is_valid_output,
                                load_system_prompt, parse_plan_json, validate_output,
                                validate_project_plan)

DATASET = os.environ.get("SPIDER_NL2PLAN_DATASET",
                         r"D:\models\qwen3-0.6b-spider-nl2plan-dataset")
TEST_JSONL = os.path.join(DATASET, "data", "plans", "test.jsonl")
DATASET_PROMPT = os.path.join(DATASET, "schema", "system_prompt.txt")


def _move(direction="forward", distance=0.2, speed="normal"):
    return {"op": "move", "direction": direction, "distance_m": distance, "speed": speed}


def test_legal_plan_with_first_and_terminal_steps():
    plan = {"type": "plan", "steps": [
        {"op": "speed", "level": "normal"},
        _move(),
        {"op": "turn", "direction": "left", "angle_deg": 90, "speed": "slow"},
        {"op": "seek", "target": "bottle", "color": "red"},
    ]}
    assert validate_output(plan) == []
    assert validate_project_plan(plan) == []


def test_illegal_op_and_extra_key_rejected():
    assert validate_output({"type": "plan", "steps": [{"op": "fly"}]}) != []
    assert validate_output({"type": "plan", "steps": [
        {"op": "stop", "force": True}]}) != []
    assert not is_valid_output({"type": "plan", "steps": [{"op": "launch"}]})


def test_distance_and_angle_out_of_range_rejected():
    bad = [
        {"type": "plan", "steps": [_move(distance=0.04)]},
        {"type": "plan", "steps": [_move(distance=0.51)]},
        {"type": "plan", "steps": [{"op": "turn", "direction": "left",
                                    "angle_deg": 10, "speed": "slow"}]},
        {"type": "plan", "steps": [{"op": "turn", "direction": "left",
                                    "angle_deg": 181, "speed": "slow"}]},
    ]
    for plan in bad:
        assert validate_project_plan(plan), plan


def test_estop_must_be_single_step():
    multi = {"type": "plan", "steps": [_move(), {"op": "estop"}]}
    errs = validate_project_plan(multi)
    assert any("estop" in e for e in errs), errs
    single = {"type": "plan", "steps": [{"op": "estop"}]}
    assert validate_project_plan(single) == []


def test_terminal_and_first_only_order():
    # stop 不是最后一步
    assert validate_project_plan({"type": "plan", "steps": [
        {"op": "stop"}, _move()]}) != []
    # speed 不是第一步
    assert validate_project_plan({"type": "plan", "steps": [
        _move(), {"op": "speed", "level": "fast"}]}) != []
    # 连续两个 speed
    assert validate_project_plan({"type": "plan", "steps": [
        {"op": "speed", "level": "slow"},
        {"op": "speed", "level": "fast"}]}) != []


def test_project_max_steps_can_be_tighter():
    plan = {"type": "plan", "steps": [_move(), _move(), _move()]}
    assert validate_project_plan(plan, max_steps=4) == []
    assert validate_project_plan(plan, max_steps=2) != []


def test_clarify_reject_contract():
    assert validate_output({"type": "clarify", "message": "去哪个方向？"}) == []
    assert validate_output({"type": "reject", "message": "没有手臂"}) == []
    assert validate_output({"type": "clarify", "message": ""}) != []
    assert validate_output({"type": "reject", "message": "长" * 81}) != []
    assert validate_output({"type": "plan", "steps": [], "extra": 1}) != []
    assert validate_output([]) != []


def test_parse_json_tolerates_fence_and_prose():
    raw = '说明如下：\n```json\n{"type":"clarify","message":"去哪个方向？"}\n```\n完毕'
    obj = parse_plan_json(raw)
    assert obj == {"type": "clarify", "message": "去哪个方向？"}
    assert parse_plan_json('前缀 {"type":"reject","message":"危险"} 后缀')["type"] == "reject"
    assert parse_plan_json("not json") is None
    assert parse_plan_json("") is None
    assert parse_plan_json(None) is None


def test_project_limits_match_gait_yaml():
    assert PROJECT_LIMITS["vx"] == 0.085
    assert PROJECT_LIMITS["vy"] == 0.050
    assert PROJECT_LIMITS["wz"] == 0.90
    assert PROJECT_LIMITS["distance_m"] == 0.50
    assert PROJECT_LIMITS["angle_deg"] == 180
    assert PROJECT_LIMITS["steps"] == 4


@pytest.mark.skipif(not os.path.exists(DATASET_PROMPT), reason="v13 数据集不在本机")
def test_system_prompt_is_verbatim_copy():
    with open(DATASET_PROMPT, "rb") as f:
        want = f.read()
    with open(SYSTEM_PROMPT_PATH, "rb") as f:
        got = f.read()
    assert got == want, "项目内 system prompt 必须与数据集逐字一致"
    assert load_system_prompt() == want.decode("utf-8").strip()


@pytest.mark.skipif(not os.path.exists(TEST_JSONL), reason="v13 数据集不在本机")
def test_all_v13_gold_outputs_pass_validator():
    rows = []
    with open(TEST_JSONL, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    assert len(rows) == 265
    bad = [(r.get("id"), validate_output(r["output"])) for r in rows
           if validate_output(r["output"])]
    assert not bad, bad[:3]
    plans = [r for r in rows if r["output"].get("type") == "plan"]
    assert len(plans) == 175
    assert all(validate_project_plan(r["output"]) == [] for r in plans)
