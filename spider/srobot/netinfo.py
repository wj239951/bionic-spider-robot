# -*- coding: utf-8 -*-
"""网络信息：让机器人自己报出 IP，省掉"没屏幕找不到地址"的麻烦。

做法是 UDP connect 技巧：向 8.8.8.8 的 53 端口 connect 一次（**不发任何包**），
内核会按默认路由挑出本机出口 IP，然后 close。比解析 `ip addr` 稳，且零依赖。
拿不到时（完全离线/只有 lo）返回 "127.0.0.1"。
"""
from __future__ import annotations

import socket
from typing import Optional


def primary_ip(timeout: float = 0.3) -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.settimeout(timeout)
        s.connect(("8.8.8.8", 53))     # 不产生流量，只选路由
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        try:
            s.close()
        except Exception:
            pass


def is_loopback(ip: str) -> bool:
    return ip.startswith("127.") or ip in ("0.0.0.0", "")


def announce(port: int = 8000, ip: Optional[str] = None) -> str:
    """开机时念的那句话。离线时告诉用户去连机器人的热点。"""
    ip = ip or primary_ip()
    if is_loopback(ip):
        return "我现在没有联网，你可以连我的热点，然后用浏览器打开十点四二点零点一"
    return "我的地址是 %s，端口 %d" % (ip.replace(".", "点"), port)
