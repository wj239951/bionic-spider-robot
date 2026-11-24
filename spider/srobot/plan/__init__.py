# -*- coding: utf-8 -*-
"""规则优先、模型兜底的离线 NL→Plan 子包。

对外只暴露四个入口，便于 sim.py 与测试按契约使用：
    PlanRouter  —— 安全旁路 → 规则 → 模型 → clarify（异步、熔断、限流）
    PlanRunner  —— plan 步骤 → 开环 Command（取消/estop 抢占）
    validate_project_plan / parse_plan_json —— 数据集 schema + 项目限幅
"""
from __future__ import annotations

from .runner import PlanRunner
from .router import PlanConfig, PlanRouter
from .schema import (PROJECT_LIMITS, is_valid_output, load_system_prompt,
                     parse_plan_json, validate_output, validate_project_plan)

__all__ = [
    "PlanRouter", "PlanConfig", "PlanRunner",
    "validate_output", "validate_project_plan", "is_valid_output",
    "parse_plan_json", "load_system_prompt", "PROJECT_LIMITS",
]
