# -*- coding: utf-8 -*-
"""降级链测试：远程在→用远程；远程断→自动退回本地；恢复→再切回远程。

运行： python tests/test_degrade.py
"""
import math
import os
import socket
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from srobot import config, gait, legs, web  # noqa: E402
from srobot.perception import Target  # noqa: E402
from srobot.perception.router import (RemoteTargetSource, TargetRouter,  # noqa: E402
                                      pack_targets)
from srobot.sim import SimWorld  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def test_router_priority_and_fallback():
    """远程有数据用远程；超时后退回本地颜色。"""
    port = _free_port()
    remote = RemoteTargetSource(port=port, timeout=0.3)
    local_calls = {"n": 0}

    def local(frame):
        local_calls["n"] += 1
        return [Target(tid=99, cls_name="bottle", color="red", conf=0.5,
                       box=(1, 1, 10, 10), distance=0.9, bearing=0.0)]

    router = TargetRouter(local, remote=remote)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    # 1) 没有远程数据 → 本地
    t = router.get(None)
    assert router.level == 3 and t[0].tid == 99, router.backend

    # 2) 远程发来目标 → 切到远程
    sock.sendto(pack_targets([Target(tid=7, cls_name="cup", color="blue", conf=0.9,
                                     box=(2, 2, 20, 20), distance=1.1, bearing=0.2)]),
               ("127.0.0.1", port))
    time.sleep(0.05)
    t = router.get(None)
    assert router.level == 1, router.backend
    assert t and t[0].tid == 7 and t[0].cls_name == "cup", t

    # 3) 远程停发 → 超时后自动退回本地
    time.sleep(0.45)
    t = router.get(None)
    assert router.level == 3, "应已降级，实际 %s" % router.backend
    assert t[0].tid == 99

    # 4) 远程恢复 → 再切回远程
    sock.sendto(pack_targets([Target(tid=8, cls_name="bottle", color="red", conf=0.8,
                                     box=(3, 3, 30, 30), distance=0.7, bearing=0.1)]),
               ("127.0.0.1", port))
    time.sleep(0.05)
    t = router.get(None)
    assert router.level == 1 and t[0].tid == 8, (router.backend, t)

    # 记录过档位切换
    assert len(router.changes) >= 2, router.changes
    sock.close()
    remote.close()


def test_pack_roundtrip():
    port = _free_port()
    src = RemoteTargetSource(port=port, timeout=1.0)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    srcs = [Target(tid=1, cls_name="bottle", color="red", conf=0.87,
                   box=(10, 20, 30, 80), distance=1.234, bearing=math.radians(11.5))]
    sock.sendto(pack_targets(srcs), ("127.0.0.1", port))
    time.sleep(0.05)
    got = src.poll()
    assert got and len(got) == 1
    g = got[0]
    assert g.cls_name == "bottle" and g.color == "red"
    assert abs(g.distance - 1.234) < 1e-3
    assert abs(math.degrees(g.bearing) - 11.5) < 0.1
    sock.close()
    src.close()


class _Srv:
    def __init__(self):
        rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
        gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
        self.udp = _free_port()
        self.world = SimWorld(legs.build_robot(rc), gait.GaitConfig.from_dict(gc),
                              size=(240, 180), remote_port=self.udp)
        self.world.start()
        self.httpd = web.serve(self.world, "127.0.0.1", 0)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        time.sleep(0.4)

    def snapshot(self):
        import urllib.request
        with urllib.request.urlopen("http://127.0.0.1:%d/snapshot" % self.port, timeout=5) as r:
            return r.read()

    def state(self):
        import json
        import urllib.request
        with urllib.request.urlopen("http://127.0.0.1:%d/api/state" % self.port, timeout=5) as r:
            return json.loads(r.read())

    def close(self):
        self.httpd.shutdown()
        self.world.stop()


def test_snapshot_endpoint_serves_jpeg():
    s = _Srv()
    try:
        data = s.snapshot()
        assert data[:2] == b"\xff\xd8", "快照不是 JPEG"
        assert len(data) > 1000
    finally:
        s.close()


def test_sim_uses_remote_when_available():
    """整机链路：远程发目标 → 遥测里的感知档位应变成 1，目标透传到任务层。"""
    s = _Srv()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        time.sleep(0.3)
        st = s.state()
        assert st["perception"]["level"] in (1, 3), st["perception"]
        for _ in range(12):
            sock.sendto(pack_targets([Target(tid=5, cls_name="bottle", color="red", conf=0.9,
                                             box=(40, 60, 80, 140), distance=0.9, bearing=0.1)]),
                        ("127.0.0.1", s.udp))
            time.sleep(0.06)
        st = s.state()
        assert st["perception"]["level"] == 1, st["perception"]
        assert st["targets"] and st["targets"][0]["cls"] == "bottle"
    finally:
        sock.close()
        s.close()


def run_all():
    fns = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    ok = 0
    for name, fn in fns:
        try:
            fn()
            print("  PASS  %s" % name)
            ok += 1
        except AssertionError as e:
            print("  FAIL  %s -> %s" % (name, e))
    print("%d/%d 通过" % (ok, len(fns)))
    return 0 if ok == len(fns) else 1


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    raise SystemExit(run_all())
