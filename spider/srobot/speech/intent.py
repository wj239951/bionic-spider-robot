# -*- coding: utf-8 -*-
"""离线语音意图解析：动作词 + 目标词 + 修饰词 → 结构化 Intent。

设计取舍：指令集是封闭的（20 条以内），规则 + 槽位比小模型更准、更可解释，
也便于答辩时逐条讲清“它到底听懂了什么”。识别错误用编辑距离兜底。
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

# ---------------------------------------------------------------- 词表
COLORS: Dict[str, List[str]] = {
    "red": ["红色", "红", "大红"],
    "blue": ["蓝色", "蓝", "深蓝"],
    "green": ["绿色", "绿", "翠绿"],
    "yellow": ["黄色", "黄"],
    "white": ["白色", "白"],
    "black": ["黑色", "黑"],
    "orange": ["橙色", "橘色", "橙"],
}

TARGETS: Dict[str, List[str]] = {
    "bottle": ["瓶子", "瓶", "水瓶", "矿泉水瓶"],
    "cup": ["杯子", "杯", "水杯"],
    "chair": ["椅子", "椅", "凳子", "凳"],
    "person": ["人", "那个人", "老师", "同学"],
    "box": ["盒子", "箱", "箱子", "纸箱"],
    "door": ["门"],
    "table": ["桌子", "桌", "台面"],
    "ball": ["球", "小球"],
}

# 动作词按“越长越优先”匹配，避免“前进”被“前”抢先
ACTIONS: List[Tuple[str, List[str]]] = [
    ("stop", ["停下", "停止", "别动", "站住", "不要动", "停"]),
    ("seek", ["去找", "寻找", "找一下", "找到", "帮我找", "去拿", "找"]),
    ("follow", ["跟着我", "跟随", "跟上来", "跟着", "跟"]),
    ("return", ["回来", "返回", "回原点", "回到起点"]),
    ("descend", ["垂降", "放线下去", "下去", "降下去"]),
    ("ascend", ["收线", "上来", "升上去", "拉上来"]),
    ("sit", ["蹲下", "趴下", "坐下", "趴"]),
    ("turn", ["左转", "右转", "向左", "向右", "转左", "转右", "掉头"]),
    ("move", ["走", "往前走", "向前走", "往前", "向前", "前进", "往前走一点",
              "后退", "往后", "向后", "退后", "往左走", "往右走"]),
    ("speed", ["慢一点", "慢点", "快一点", "快点", "加速", "减速"]),
]

DIRECTIONS: List[Tuple[str, List[str]]] = [
    ("left", ["左转", "向左", "转左", "往左", "左"]),
    ("right", ["右转", "向右", "转右", "往右", "右"]),
    ("backward", ["后退", "往后", "向后", "退后"]),
    ("forward", ["往前走", "向前", "往前", "前进", "走"]),
]

CONFIRM_YES = ["是", "对", "没错", "是的", "确定", "好"]
CONFIRM_NO = ["不是", "不对", "错", "不", "换成"]


@dataclass
class Intent:
    action: str = "unknown"          # move/turn/stop/seek/follow/return/sit/descend/ascend/speed/confirm/unknown
    direction: str = ""              # forward/backward/left/right
    target: str = ""                 # bottle/cup/...
    color: str = ""                  # red/blue/...
    speed_scale: float = 1.0
    raw: str = ""
    confidence: float = 0.0
    needs_clarify: bool = False
    slots: Dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> Dict:
        return {
            "action": self.action, "direction": self.direction, "target": self.target,
            "color": self.color, "speed_scale": self.speed_scale,
            "raw": self.raw, "confidence": round(self.confidence, 2),
            "needs_clarify": self.needs_clarify,
        }

    def describe(self) -> str:
        names = {"move": "移动", "turn": "转向", "stop": "停止", "seek": "寻找",
                 "follow": "跟随", "return": "返回", "sit": "趴下",
                 "descend": "垂降", "ascend": "收线", "speed": "调速",
                 "confirm": "确认", "unknown": "没听懂"}
        s = names.get(self.action, self.action)
        if self.direction:
            s += "·" + {"forward": "前", "backward": "后", "left": "左", "right": "右"}.get(self.direction, self.direction)
        if self.target:
            s += "·" + self.target
        if self.color:
            s += "·" + {"red": "红", "blue": "蓝", "green": "绿", "yellow": "黄",
                        "white": "白", "black": "黑", "orange": "橙"}.get(self.color, self.color)
        return s


# 注意：不要叫 ACTIONS —— 本文件上面已有一张规则词表叫 ACTIONS（(动作, 别名列表) 元组），
# 重名会把规则解析覆盖掉。
CLOUD_ACTIONS = ("move", "turn", "stop", "seek", "follow", "return", "sit",
                 "descend", "ascend", "speed", "confirm", "unknown")


def _canon_slot(value: str, table: Dict[str, List[str]]) -> str:
    """云端槽位归一：英文枚举 / 中文别名 / 大小写混杂都收，认不出就留空。

    不归一的话 target="瓶子" 会被当成未知类别，感知层永远匹配不到。
    """
    v = str(value or "").strip().lower()
    if not v:
        return ""
    if v in table:
        return v
    for en, alts in table.items():
        if any(v == str(a).lower() for a in alts):
            return en
    for en, alts in table.items():
        if any(str(a) in v for a in alts):
            return en
    return ""


def from_cloud(raw: str, obj: Dict) -> Intent:
    """把大模型返回的 JSON 转成 Intent。字段不合法就当成 unknown（宁可听不懂，不要瞎动）。"""
    act = str((obj or {}).get("action", "")).strip().lower()
    # 兼容旧提示词里可能出现的 COME/SPIN（旧版提示词与白名单不一致的遗留）
    act = {"come": "follow", "spin": "turn"}.get(act, act)
    if act not in CLOUD_ACTIONS:
        act = "unknown"
    direction = str((obj or {}).get("direction", "") or "").strip().lower()
    if direction not in ("forward", "backward", "left", "right"):
        direction = ""
    if act == "move" and not direction:
        # 模型没给方向时，用原句兜底推断，避免“解析成 move 却零输出”
        if any(w in raw for w in ("后", "退")):
            direction = "backward"
        elif "左" in raw:
            direction = "left"
        elif "右" in raw:
            direction = "right"
        else:
            direction = "forward"
    try:
        speed_scale = max(0.5, min(1.5, float((obj or {}).get("speed_scale", 1.0) or 1.0)))
    except (TypeError, ValueError):
        speed_scale = 1.0
    it = Intent(action=act, raw=raw, confidence=0.9, direction=direction,
                speed_scale=speed_scale,
                target=_canon_slot((obj or {}).get("target", ""), TARGETS),
                color=_canon_slot((obj or {}).get("color", ""), COLORS))
    return it


def _norm(text: str) -> str:
    t = text.strip().lower()
    t = re.sub(r"[\s，。、！？,.!?~～…]+", "", t)
    t = t.replace("一下", "").replace("帮我", "").replace("请", "")
    return t


def _fuzzy_find(word: str, vocab: List[str], threshold: float = 0.66) -> Optional[str]:
    """编辑距离兜底：ASR 把“向前走”听成“向钱走”时仍能命中。"""
    best, score = None, 0.0
    for v in vocab:
        r = difflib.SequenceMatcher(None, word, v).ratio()
        if r > score:
            best, score = v, r
    return best if score >= threshold else None


class IntentParser:
    def __init__(self, fuzzy: bool = True):
        self.fuzzy = fuzzy

    def parse(self, text: str) -> Intent:
        raw = text or ""
        t = _norm(raw)
        it = Intent(raw=raw)
        if not t:
            it.action = "unknown"
            it.needs_clarify = True
            return it

        # 确认 / 否认（用于“语音—视觉确认闭环”）
        if t in CONFIRM_YES or any(t == k for k in CONFIRM_YES):
            it.action = "confirm"
            it.slots["answer"] = "yes"
            it.confidence = 0.95
            return it
        if t in CONFIRM_NO or any(t == k for k in CONFIRM_NO):
            it.action = "confirm"
            it.slots["answer"] = "no"
            it.confidence = 0.9
            return it

        # 颜色 / 目标
        for en, alts in COLORS.items():
            if any(a in t for a in alts):
                it.color = en
                break
        for en, alts in TARGETS.items():
            if any(a in t for a in alts):
                it.target = en
                break

        # 动作：由长到短匹配
        hit_action, hit_len = None, 0
        for en, alts in ACTIONS:
            for a in alts:
                if a in t and len(a) > hit_len:
                    hit_action, hit_len = en, len(a)
        if hit_action is None and self.fuzzy:
            for en, alts in ACTIONS:
                best = _fuzzy_find(t, alts)
                if best and len(best) > hit_len:
                    hit_action, hit_len = en, len(best)

        if hit_action is None:
            # 只有目标没有动作，最常见的是“红色的瓶子” → 当成寻找
            if it.target:
                hit_action = "seek"
            else:
                it.action = "unknown"
                it.needs_clarify = True
                it.confidence = 0.2
                return it

        it.action = hit_action

        # 方向
        for en, alts in DIRECTIONS:
            if any(a in t for a in alts):
                it.direction = en
                break
        if it.action == "move" and not it.direction:
            it.direction = "backward" if ("后" in t or "退" in t) else "forward"
        if it.action == "turn" and not it.direction:
            it.direction = "left" if "左" in t else "right"

        # 调速
        if "慢" in t or "减速" in t:
            it.speed_scale = 0.6
        elif "快" in t or "加速" in t:
            it.speed_scale = 1.4

        # 置信度：命中词越长越可信；同时命中动作+目标更高
        conf = 0.55 + min(0.25, 0.05 * hit_len)
        if it.target:
            conf += 0.15
        if it.color:
            conf += 0.05
        it.confidence = min(0.99, conf)

        # 语义完整性检查
        if it.action == "seek" and not it.target:
            it.needs_clarify = True
            it.confidence = min(it.confidence, 0.4)
        if it.action in ("descend", "ascend") and "垂降" not in t and "收线" not in t:
            it.confidence = min(it.confidence, 0.6)

        it.slots = {"action": it.action, "direction": it.direction,
                    "target": it.target, "color": it.color}
        return it

    def reply_for(self, it: Intent) -> str:
        """给 TTS 的一句话回执（也是答辩时的“它听懂了什么”）。"""
        if it.action == "unknown":
            return "没听清，请再说一遍"
        if it.needs_clarify:
            if it.action == "seek":
                return "要找什么？可以说“红色的瓶子”"
            return "请再说一次"
        if it.action == "seek":
            who = it.target or "目标"
            c = {"red": "红色的", "blue": "蓝色的", "green": "绿色的",
                 "yellow": "黄色的"}.get(it.color, "")
            return "好的，去找%s%s" % (c, {"bottle": "瓶子", "cup": "杯子", "chair": "椅子",
                                          "person": "人", "box": "盒子", "ball": "球"}.get(who, who))
        if it.action == "move":
            return {"forward": "前进", "backward": "后退",
                    "left": "左移", "right": "右移"}.get(it.direction, "移动")
        if it.action == "turn":
            return "左转" if it.direction == "left" else "右转"
        if it.action == "stop":
            return "停"
        if it.action == "follow":
            return "跟着你"
        if it.action == "descend":
            return "开始垂降"
        if it.action == "ascend":
            return "开始收线"
        if it.action == "sit":
            return "趴下"
        if it.action == "return":
            return "返回起点"
        if it.action == "confirm":
            return "好的" if it.slots.get("answer") == "yes" else "换一个"
        return "好的"
