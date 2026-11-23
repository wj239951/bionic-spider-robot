# -*- coding: utf-8 -*-
"""极简 YAML 读取（无第三方依赖），支持本项目使用的子集：
- 注释、嵌套字典（缩进）、列表（- ）、行内 {a: 1} 与 [1, 2]
优先使用 PyYAML；未安装时回退到本实现，保证树莓派/评审笔记本上零依赖可跑。
"""
from __future__ import annotations

import re
from typing import Any, List, Tuple


class ConfigError(Exception):
    """配置语法/结构错误：宁可启动即失败，也不要带着错配置继续跑。"""


def _split_inline(s: str) -> List[str]:
    """按顶层逗号切分（忽略括号内的逗号）。"""
    out, depth, buf = [], 0, []
    for ch in s:
        if ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
        if ch == "," and depth == 0:
            out.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if buf:
        out.append("".join(buf))
    return [x.strip() for x in out if x.strip()]


def parse_scalar(s: str) -> Any:
    s = s.strip()
    if not s:
        return None
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        return s[1:-1]
    if s.startswith("[") and s.endswith("]"):
        return [parse_scalar(x) for x in _split_inline(s[1:-1])]
    if s.startswith("{") and s.endswith("}"):
        d = {}
        for item in _split_inline(s[1:-1]):
            k, _, v = item.partition(":")
            d[k.strip().strip("\"'")] = parse_scalar(v)
        return d
    low = s.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if low in ("null", "~", "none"):
        return None
    try:
        return int(s, 0)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        pass
    return s


def _strip_comment(line: str) -> str:
    q = None
    for i, ch in enumerate(line):
        if ch in "\"'":
            q = None if q == ch else (ch if q is None else q)
        elif ch == "#" and q is None:
            return line[:i]
    return line


def loads(text: str) -> Any:
    lines: List[Tuple[int, str]] = []
    for raw in text.splitlines():
        line = _strip_comment(raw).rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        lines.append((indent, line.strip()))

    pos = 0

    def parse_block(indent: int) -> Any:
        nonlocal pos
        if pos >= len(lines):
            return None
        if lines[pos][1].startswith("- "):
            seq = []
            while pos < len(lines) and lines[pos][0] == indent and lines[pos][1].startswith("- "):
                item = lines[pos][1][2:].strip()
                pos += 1
                if not item:
                    seq.append(parse_block(indent + 2))
                elif ":" in item and not item.startswith("{"):
                    # 列表项本身是字典的第一行
                    k, _, v = item.partition(":")
                    d = {k.strip(): parse_scalar(v)}
                    while pos < len(lines) and lines[pos][0] > indent:
                        k2, _, v2 = lines[pos][1].partition(":")
                        d[k2.strip()] = parse_scalar(v2)
                        pos += 1
                    seq.append(d)
                else:
                    seq.append(parse_scalar(item))
            return seq

        d = {}
        while pos < len(lines) and lines[pos][0] == indent:
            key, sep, rest = lines[pos][1].partition(":")
            if not sep:
                pos += 1
                continue
            key = key.strip().strip("\"'")
            rest = rest.strip()
            pos += 1
            if rest:
                d[key] = parse_scalar(rest)
            elif pos < len(lines) and lines[pos][0] > indent:
                d[key] = parse_block(lines[pos][0])
            else:
                d[key] = None
        return d

    data = parse_block(0)
    if pos < len(lines):
        _indent, _text = lines[pos]
        raise ConfigError("缩进/结构异常（未能解析的行）：%r" % (_text,))
    return data


def load(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    try:
        import yaml  # type: ignore
    except Exception:
        return loads(text)                      # 没有 PyYAML：内置严格解析器
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:               # 语法错误不再静默回退
        raise ConfigError("%s: YAML 语法错误：%s" % (path, exc)) from exc
