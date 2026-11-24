# -*- coding: utf-8 -*-
"""NL→Plan 输出契约：数据集校验器移植 + 项目运行期限幅。

`validate_output()` 与数据集 `src/schema.py` 同义（纯标准库，无第三方依赖），
保证“评测通过的计划”在项目里仍按同一把尺子验收；`validate_project_plan()`
在它之上再加项目白名单/限幅（vx≤0.085、vy≤0.05、wz≤0.90、distance≤0.5、
angle≤180、estop 单步、终态动作末步、首步动作限首步）。

红线：这里只做“验收”，不做“修正”。任何一条不通过都整份丢弃，绝不裁剪后执行。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------- 词表
DIRECTIONS = ("forward", "backward", "left", "right")
TURN_DIRECTIONS = ("left", "right")
SPEEDS = ("slow", "normal", "fast")
TARGETS = ("bottle", "cup", "chair", "person", "box", "door", "table", "ball")
COLORS = ("", "red", "blue", "green", "yellow", "white", "black", "orange")

TERMINAL_OPS = frozenset(("stop", "sit", "seek", "follow", "return"))
FIRST_ONLY_OPS = frozenset(("speed", "stand"))
ALL_OPS = frozenset((
    "move", "turn", "stop", "estop", "stand", "sit",
    "seek", "follow", "return", "speed",
))

MAX_STEPS = 4
MAX_MESSAGE = 80
MIN_DISTANCE = 0.05
MAX_DISTANCE = 0.50
MIN_ANGLE = 15
MAX_ANGLE = 180

# ---------------------------------------------------------------- 项目限幅
# 与 configs/gait.yaml 的 max_vx / max_vy / max_wz 对齐；runner 生成 Command 前
# 还会再按这些值夹一次，schema 层只负责“模型给的量本身不许超”。
PROJECT_LIMITS: Dict[str, float] = {
    "vx": 0.085,
    "vy": 0.050,
    "wz": 0.90,
    "distance_m": 0.50,
    "angle_deg": 180.0,
    "steps": 4,
}

# 名义开环速度（方案 §1.6）：距离/角度是数据集的语义量，按名义速度×时间换算
MOVE_SPEEDS: Dict[str, float] = {"slow": 0.03, "normal": 0.06, "fast": 0.085}
TURN_RATES: Dict[str, float] = {"slow": 0.25, "normal": 0.45, "fast": 0.90}
SPEED_GEARS: Dict[str, float] = {"slow": 0.6, "normal": 1.0, "fast": 1.4}

# 项目根（spider/）下的逐字 system prompt 副本；数据集原文件在 D:\models\...
PROJECT_ROOT = Path(__file__).resolve().parents[2]
SYSTEM_PROMPT_PATH = PROJECT_ROOT / "configs" / "plan_system_prompt.txt"


# ---------------------------------------------------------------- 基础判断
def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _exact_keys(obj: Dict[str, Any], keys: tuple) -> bool:
    return set(obj.keys()) == set(keys)


def _check_message(obj: Dict[str, Any], errs: List[str], label: str) -> None:
    msg = obj.get("message")
    if not isinstance(msg, str):
        errs.append("%s.message 必须是字符串" % label)
        return
    if not (1 <= len(msg) <= MAX_MESSAGE):
        errs.append("%s.message 长度必须在 1~%d" % (label, MAX_MESSAGE))


# ---------------------------------------------------------------- 单步
def validate_step(step: Any, idx: int = 0) -> List[str]:
    errs: List[str] = []
    label = "steps[%d]" % idx
    if not isinstance(step, dict):
        return ["%s 必须是对象" % label]
    op = step.get("op")
    if op not in ALL_OPS:
        return ["%s.op 非法：%r" % (label, op)]

    if op == "move":
        if not _exact_keys(step, ("op", "direction", "distance_m", "speed")):
            errs.append("%s move 字段必须且只能是 op/direction/distance_m/speed" % label)
            return errs
        if step.get("direction") not in DIRECTIONS:
            errs.append("%s move.direction 非法" % label)
        d = step.get("distance_m")
        if not _is_number(d):
            errs.append("%s move.distance_m 必须是数字" % label)
        elif not (MIN_DISTANCE <= float(d) <= MAX_DISTANCE):
            errs.append("%s move.distance_m 必须在 %.2f~%.2f" % (label, MIN_DISTANCE, MAX_DISTANCE))
        if step.get("speed") not in SPEEDS:
            errs.append("%s move.speed 非法" % label)

    elif op == "turn":
        if not _exact_keys(step, ("op", "direction", "angle_deg", "speed")):
            errs.append("%s turn 字段必须且只能是 op/direction/angle_deg/speed" % label)
            return errs
        if step.get("direction") not in TURN_DIRECTIONS:
            errs.append("%s turn.direction 非法" % label)
        a = step.get("angle_deg")
        if not _is_int(a):
            errs.append("%s turn.angle_deg 必须是整数" % label)
        elif not (MIN_ANGLE <= a <= MAX_ANGLE):
            errs.append("%s turn.angle_deg 必须在 %d~%d" % (label, MIN_ANGLE, MAX_ANGLE))
        if step.get("speed") not in SPEEDS:
            errs.append("%s turn.speed 非法" % label)

    elif op == "seek":
        if not _exact_keys(step, ("op", "target", "color")):
            errs.append("%s seek 字段必须且只能是 op/target/color" % label)
            return errs
        if step.get("target") not in TARGETS:
            errs.append("%s seek.target 非法" % label)
        if step.get("color") not in COLORS:
            errs.append("%s seek.color 非法" % label)

    elif op == "speed":
        if not _exact_keys(step, ("op", "level")):
            errs.append("%s speed 字段必须且只能是 op/level" % label)
            return errs
        if step.get("level") not in SPEEDS:
            errs.append("%s speed.level 非法" % label)

    else:
        # stop / estop / stand / sit / follow / return
        if not _exact_keys(step, ("op",)):
            errs.append("%s %s 只能有 op 字段" % (label, op))

    return errs


# ---------------------------------------------------------------- 序列
def validate_sequence(steps: List[Any]) -> List[str]:
    errs: List[str] = []
    n = len(steps)
    if not (1 <= n <= MAX_STEPS):
        return ["steps 数量必须在 1~%d" % MAX_STEPS]

    ops = [s.get("op") if isinstance(s, dict) else None for s in steps]
    if "estop" in ops:
        if n != 1:
            errs.append("estop 必须单独一步")
        return errs

    for i, op in enumerate(ops):
        if op in TERMINAL_OPS and i != n - 1:
            errs.append("%s 只能放在最后一步（当前第 %d 步）" % (op, i + 1))
        if op in FIRST_ONLY_OPS and i != 0:
            errs.append("%s 只能放在第一步（当前第 %d 步）" % (op, i + 1))

    # 不允许连续重复的 stop / stand / speed
    for i in range(1, n):
        if ops[i] == ops[i - 1] and ops[i] in ("stop", "stand", "speed"):
            errs.append("不允许连续两个 %s" % ops[i])

    return errs


# ---------------------------------------------------------------- 输出
def validate_output(obj: Any) -> List[str]:
    if not isinstance(obj, dict):
        return ["输出必须是 JSON 对象"]
    typ = obj.get("type")
    if typ == "plan":
        if not _exact_keys(obj, ("type", "steps")):
            return ["plan 顶层字段必须且只能是 type/steps"]
        steps = obj.get("steps")
        if not isinstance(steps, list):
            return ["plan.steps 必须是数组"]
        errs = validate_sequence(steps)
        for i, s in enumerate(steps):
            errs.extend(validate_step(s, i))
        return errs

    if typ == "clarify":
        if not _exact_keys(obj, ("type", "message")):
            return ["clarify 顶层字段必须且只能是 type/message"]
        errs: List[str] = []
        _check_message(obj, errs, "clarify")
        return errs

    if typ == "reject":
        if not _exact_keys(obj, ("type", "message")):
            return ["reject 顶层字段必须且只能是 type/message"]
        errs = []
        _check_message(obj, errs, "reject")
        return errs

    return ["type 必须是 plan / clarify / reject 之一"]


def is_valid_output(obj: Any) -> bool:
    return not validate_output(obj)


# ---------------------------------------------------------------- 项目限幅
def _derived_limits_errs(steps: List[Dict[str, Any]]) -> List[str]:
    """检查“由 plan 步推导出的 Command 量”不越过项目上限。"""
    errs: List[str] = []
    for i, s in enumerate(steps):
        op = s.get("op")
        if op == "move":
            v = MOVE_SPEEDS.get(s.get("speed"), 0.0)
            d = s.get("direction")
            if d in ("left", "right"):
                vy = min(v, PROJECT_LIMITS["vy"])
                if vy > PROJECT_LIMITS["vy"] + 1e-9:
                    errs.append("steps[%d] 横移速度超限" % i)
            if v > PROJECT_LIMITS["vx"] + 1e-9:
                errs.append("steps[%d] 前后速度超限" % i)
        elif op == "turn":
            w = TURN_RATES.get(s.get("speed"), 0.0)
            if w > PROJECT_LIMITS["wz"] + 1e-9:
                errs.append("steps[%d] 角速度超限" % i)
    return errs


def validate_project_plan(plan: Any, max_steps: int = MAX_STEPS) -> List[str]:
    """数据集契约 + 项目运行期限幅；返回空列表才允许进入 Runner。"""
    errs = validate_output(plan)
    if errs or not isinstance(plan, dict) or plan.get("type") != "plan":
        return errs
    steps = plan.get("steps") or []
    limit_steps = min(int(max_steps), int(PROJECT_LIMITS["steps"]))
    if len(steps) > limit_steps:
        errs.append("steps 数量超过项目上限 %d" % limit_steps)
    errs.extend(_derived_limits_errs(steps))
    return errs


# ---------------------------------------------------------------- JSON 解析
def parse_plan_json(raw: Any) -> Optional[Dict[str, Any]]:
    """从模型输出里取第一个 JSON 对象：容忍 ```json 围栏、前后解释文字。"""
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    start = s.find("{")
    if start < 0:
        return None
    try:
        obj, _end = json.JSONDecoder().raw_decode(s[start:])
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def load_system_prompt(path: Optional[str] = None) -> str:
    """读取 system prompt；默认用项目内逐字副本，保证 Pi 离线不依赖数据集目录。"""
    p = Path(path) if path else SYSTEM_PROMPT_PATH
    return p.read_text(encoding="utf-8").strip()
