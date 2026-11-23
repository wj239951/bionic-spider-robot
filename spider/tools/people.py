# -*- coding: utf-8 -*-
"""人物记忆管理：看它记住了谁、给陌生编号起名、查看互动记录。

用法：
    python tools/people.py --list                # 记住的所有人（按最近见面排序）
    python tools/people.py --name p1a2b3 小王    # 给某个编号起名
    python tools/people.py --show p1a2b3         # 看这个人的档案与互动
    python tools/people.py --forget p1a2b3       # 忘掉这个人
    python tools/people.py --recent 3            # 最近 3 天见过的人

档案文件路径取自 configs/face.yaml 的 memory.path。
"""
from __future__ import annotations

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from srobot import config                       # noqa: E402
from srobot.memory.people import PeopleMemory   # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_memory() -> PeopleMemory:
    path = os.path.join(ROOT, "configs", "face.yaml")
    cfg = (config.load(path) if os.path.exists(path) else {}) or {}
    m = dict(cfg.get("memory") or {})
    if not m.get("path"):
        m["path"] = os.path.join(ROOT, "models", "people.json")
    elif not os.path.isabs(str(m["path"])):
        # face.yaml 写的是 models/people.json：固定锚到 spider/，不随 CWD 漂移
        m["path"] = os.path.join(ROOT, str(m["path"]))
    m.setdefault("match_threshold", float(cfg.get("threshold", 0.62)))
    return PeopleMemory(**{k: v for k, v in m.items()
                           if k in ("path", "match_threshold", "merge_threshold",
                                    "max_people", "max_emb", "max_events", "save_thumb")})


def ago(t: float) -> str:
    if not t:
        return "从未"
    d = time.time() - t
    if d < 60:
        return "%d 秒前" % int(d)
    if d < 3600:
        return "%d 分钟前" % int(d / 60)
    if d < 86400:
        return "%d 小时前" % int(d / 3600)
    return "%d 天前" % int(d / 86400)


def main() -> int:
    ap = argparse.ArgumentParser(description="人物记忆管理")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--recent", type=float, default=None, metavar="DAYS")
    ap.add_argument("--name", nargs=2, metavar=("PID", "NAME"))
    ap.add_argument("--show", default="", metavar="PID")
    ap.add_argument("--forget", default="", metavar="PID")
    args = ap.parse_args()

    m = load_memory()
    if m.error:
        print("! %s" % m.error)

    if args.name:
        pid, name = args.name
        if not m.name_person(pid, name):
            print("没有这个编号：%s" % pid)
            return 1
        m.save()
        print("已命名：%s → %s" % (pid, name))
        return 0

    if args.forget:
        if not m.forget(args.forget):
            print("没有这个编号：%s" % args.forget)
            return 1
        m.save()
        print("已忘记：%s" % args.forget)
        return 0

    if args.show:
        p = m.people.get(args.show)
        if not p:
            print("没有这个编号：%s" % args.show)
            return 1
        print("%s（%s）  见过 %d 次" % (p.label(), p.pid, p.seen))
        print("  第一次 %s / 最近 %s" % (ago(p.first_seen), ago(p.last_seen)))
        print("  特征样本 %d 条" % len(p.emb))
        for e in p.events[-8:]:
            print("  · %s  [%s] %s" % (ago(e["t"]), e.get("kind", ""), e.get("text", "")))
        return 0

    people = m.recent(args.recent) if args.recent is not None else \
        sorted(m.people.values(), key=lambda x: -x.last_seen)
    if not people:
        print("还谁都没记住。路径：%s" % (m.path or "（未配置）"))
        return 0
    print("记住 %d 人（有名字 %d），档案 %s"
          % (len(m.people), len([p for p in m.people.values() if p.name]), m.path))
    print("%-10s %-8s %6s  %-12s %s" % ("编号", "称呼", "次数", "最近见面", "互动"))
    for p in people:
        last = p.events[-1]["text"] if p.events else ""
        print("%-10s %-8s %6d  %-12s %s" % (p.pid, p.label(), p.seen, ago(p.last_seen), last[:28]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
