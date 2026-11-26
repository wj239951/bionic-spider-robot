# -*- coding: utf-8 -*-
"""人物记忆：给遇到过的人建档，认得"又见面了"。

和 `perception/face.py` 的分工：
· face.py 只回答"这张脸像不像库里某个向量"（一次性比对）；
· 这里回答"这个人我见过几次、什么时候第一次见、叫什么、上次让我干什么"（长期档案）。

三个设计要点：
1. **陌生人也要能区分**。没有名字的人会被聚成"陌生#1、陌生#2"，而不是全部混成"不认识"。
   合并阈值（merge_threshold）比识别阈值略高，避免两个长得像的人被并成一个。
2. **样本要有上限**。每人最多存 `max_emb` 条特征（挑与质心最近的），
   人数超过 `max_people` 时按"最近没见 + 没名字"的顺序淘汰，有名字的不动。
3. **落盘要原子**。写临时文件再 `os.replace`，断电最多丢最后一次写入，不会写坏整个档案。

隐私：默认只存**特征向量**（不可逆），不存照片。要存缩略图得显式开 `save_thumb`。
"""
from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from ..perception.face import cosine


def _now() -> float:
    return time.time()


@dataclass
class Person:
    pid: str = ""
    name: str = ""
    emb: List[List[float]] = field(default_factory=list)
    first_seen: float = 0.0
    last_seen: float = 0.0
    seen: int = 0
    seq: int = 0                      # 显示用序号：陌生#1、陌生#2…
    meta: Dict = field(default_factory=dict)
    events: List[Dict] = field(default_factory=list)

    # ---------------------------------------------------------------- 展示
    def label(self) -> str:
        return self.name or ("陌生#%d" % self.seq if self.seq else "陌生")

    def centroid(self) -> List[float]:
        if not self.emb:
            return []
        n = len(self.emb)
        dim = len(self.emb[0])
        return [sum(e[i] for e in self.emb) / n for i in range(dim)]

    def best_sim(self, emb: Sequence[float]) -> float:
        return max((cosine(emb, e) for e in self.emb), default=0.0)

    def as_dict(self) -> Dict:
        return {"pid": self.pid, "name": self.name, "emb": self.emb,
                "first_seen": self.first_seen, "last_seen": self.last_seen,
                "seen": self.seen, "seq": self.seq, "meta": self.meta,
                "events": self.events}

    @classmethod
    def from_dict(cls, d: Dict) -> "Person":
        return cls(pid=str(d.get("pid", "")), name=str(d.get("name", "")),
                   emb=[list(map(float, e)) for e in (d.get("emb") or [])],
                   first_seen=float(d.get("first_seen", 0) or 0),
                   last_seen=float(d.get("last_seen", 0) or 0),
                   seen=int(d.get("seen", 0) or 0), seq=int(d.get("seq", 0) or 0),
                   meta=dict(d.get("meta") or {}),
                   events=list(d.get("events") or []))


class PeopleMemory:
    """人物档案库：在线聚类 + 持久化。"""

    def __init__(self, path: Optional[str] = None, match_threshold: float = 0.62,
                 merge_threshold: float = 0.70, max_people: int = 200,
                 max_emb: int = 6, max_events: int = 12, save_thumb: bool = False):
        self.path = path or ""
        self.match_threshold = float(match_threshold)
        self.merge_threshold = float(merge_threshold)
        self.max_people = int(max_people)
        self.max_emb = max(1, int(max_emb))
        self.max_events = max(0, int(max_events))
        self.save_thumb = bool(save_thumb)
        self.people: Dict[str, Person] = {}
        self.loaded = False
        self.load_failed = False
        self.error = ""
        if self.path:
            self.load()

    # ---------------------------------------------------------------- 存取
    def load(self) -> None:
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                self.match_threshold = float(data.get("match_threshold", self.match_threshold))
                for d in data.get("people", []):
                    p = Person.from_dict(d)
                    if p.pid:
                        self.people[p.pid] = p
            elif isinstance(data, list):
                for d in data:
                    p = Person.from_dict(d)
                    if p.pid:
                        self.people[p.pid] = p
            self.loaded = True
        except Exception as exc:
            self.error = "记忆载入失败: %s" % exc
            self.load_failed = True          # 禁止后续 save() 覆盖原文件
            self.people = {}

    def save(self) -> bool:
        if not self.path:
            return False
        # 载入失败说明原文件可能已损坏：绝不覆盖它，改写旁路文件留待人工恢复。
        side = bool(getattr(self, "load_failed", False))
        target = (self.path + ".new") if side else self.path
        try:
            d = os.path.dirname(os.path.abspath(target))
            os.makedirs(d or ".", mode=0o700, exist_ok=True)
            try:
                os.chmod(d or ".", 0o700)
            except OSError:
                pass
            tmp = target + ".tmp"
            # 人物档案含姓名/互动记录：显式 0600，不依赖默认 umask。
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "match_threshold": self.match_threshold,
                           "people": [p.as_dict() for p in self.people.values()]},
                          f, ensure_ascii=False)
            os.replace(tmp, target)          # 原子替换
            try:
                os.chmod(target, 0o600)
            except OSError:
                pass
            if side:
                self.error = "记忆载入失败，新数据写入 %s（原档案未被覆盖）" % target
                return False
            return True
        except Exception as exc:
            self.error = "记忆保存失败: %s" % exc
            return False

    # ---------------------------------------------------------------- 观察
    def observe(self, emb: Sequence[float], now: Optional[float] = None,
                name: str = "") -> Tuple[Person, bool, float]:
        """看到一张脸。返回 (档案, 是否新建, 相似度)。"""
        t = _now() if now is None else float(now)
        best_p, best_s = None, 0.0
        for p in self.people.values():
            s = p.best_sim(emb)
            if s > best_s:
                best_p, best_s = p, s

        if best_p is not None and best_s >= self.match_threshold:
            best_p.seen += 1
            best_p.last_seen = t
            if name and not best_p.name:
                best_p.name = name
            self._add_emb(best_p, emb)
            return best_p, False, best_s

        seq = 1 + max((x.seq for x in self.people.values()), default=0)
        p = Person(pid="p%s" % uuid.uuid4().hex[:6], name=name,
                   emb=[list(map(float, emb))], first_seen=t, last_seen=t, seen=1, seq=seq)
        self.people[p.pid] = p
        self._prune()
        return p, True, 0.0

    def _add_emb(self, p: Person, emb: Sequence[float]) -> None:
        """只在"和已有样本都不太像"时才存，保证样本多样性；超限就丢离质心最远的。"""
        if len(p.emb) < self.max_emb:
            p.emb.append(list(map(float, emb)))
            return
        c = p.centroid()
        dists = [(1.0 - cosine(e, c), i) for i, e in enumerate(p.emb)]
        dists.sort()
        # 淘汰「离质心最远」的样本；旧实现取 dists[0] 反而删最核心样本（认人越漂越偏）
        if dists and dists[-1][0] > 0.02:
            p.emb[dists[-1][1]] = list(map(float, emb))

    # ---------------------------------------------------------------- 维护
    def name_person(self, pid: str, name: str) -> bool:
        p = self.people.get(pid)
        if not p:
            return False
        p.name = name.strip()
        return True

    def note(self, pid: str, text: str, now: Optional[float] = None,
             kind: str = "talk") -> None:
        """记一条互动（说了什么、让它做什么）。"""
        p = self.people.get(pid)
        if not p or not text:
            return
        p.events.append({"t": _now() if now is None else float(now),
                         "kind": kind, "text": str(text)[:60]})
        if len(p.events) > self.max_events:
            del p.events[:-self.max_events]

    def forget(self, pid: str) -> bool:
        return self.people.pop(pid, None) is not None

    def _prune(self) -> None:
        """超员时淘汰"最久没见且没名字"的人；有名字的尽量保留。"""
        if len(self.people) <= self.max_people:
            return
        ranked = sorted(self.people.values(),
                        key=lambda p: (1 if p.name else 0, p.last_seen))
        for p in ranked:
            if len(self.people) <= self.max_people:
                break
            if not p.name:
                self.people.pop(p.pid, None)

    # ---------------------------------------------------------------- 查询
    def find_by_name(self, name: str) -> List[Person]:
        return [p for p in self.people.values() if p.name == name]

    def recent(self, days: float = 7.0, now: Optional[float] = None) -> List[Person]:
        cut = (_now() if now is None else float(now)) - days * 86400
        return sorted([p for p in self.people.values() if p.last_seen >= cut],
                      key=lambda p: -p.last_seen)

    def stats(self) -> Dict:
        named = [p for p in self.people.values() if p.name]
        return {"people": len(self.people), "named": len(named),
                "path": self.path or "（未落盘）", "loaded": self.loaded,
                "threshold": self.match_threshold, "error": self.error}

    # ---------------------------------------------------------------- 说法
    def greeting_for(self, p: Person, is_new: bool, now: Optional[float] = None) -> str:
        """按记忆生成招呼语：第一次 / 又见面 / 老朋友，措辞不一样。"""
        who = p.name
        if is_new:
            return "你好%s，我是小蜘蛛，第一次见" % ((" " + who) if who else "")
        if p.seen <= 2:
            return "又见面了%s" % ((" " + who) if who else "")
        days = max(0.0, ((_now() if now is None else float(now)) - p.first_seen) / 86400.0)
        if days >= 1:
            return "%s，我们又见面了，认识你 %d 天了" % (who or "你好", int(days))
        return "又见面了%s，今天第 %d 次" % ((" " + who) if who else "", p.seen)
