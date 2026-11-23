# -*- coding: utf-8 -*-
"""统一日志入口（评审 P2-7：旧实现没有 logging 框架，异常只塞进字符串）。

用法：
    from .log import get_logger
    log = get_logger("sim")
    log.warning("camera read failed: %s", exc)

默认输出到 stderr；树莓派上由 systemd 收集。run_sim 启动时可 `setup()` 统一级别。
"""
from __future__ import annotations

import logging
import os

ROOT = "srobot"


def get_logger(name: str = "") -> logging.Logger:
    return logging.getLogger(ROOT + ("." + name if name else ""))


def setup(level: str | int | None = None) -> logging.Logger:
    """初始化根 logger（幂等）。级别可用环境变量 SROBOT_LOG=DEBUG 覆盖。"""
    logger = logging.getLogger(ROOT)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("[%(levelname)s] %(name)s: %(message)s"))
        logger.addHandler(handler)
        logger.propagate = False
    lvl = level if level is not None else os.environ.get("SROBOT_LOG", "INFO")
    try:
        logger.setLevel(lvl.upper() if isinstance(lvl, str) else lvl)
    except Exception:
        logger.setLevel(logging.INFO)
    return logger
