# -*- coding: utf-8 -*-
"""网页层回归测试。

来自两次真实事故：
  1. 页面 JS 一句话写坏（字面量 \\n），整段脚本失效 → 腿号按钮与遥测全空白；
  2. 转向按钮的 refresh() 把 wz 写死成 0，按了没反应。
所以这里既检查 JS 语法，也真的起一个服务把接口跑一遍。

运行： python tests/test_web.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from srobot import config, gait, legs, web
from srobot.sim import SimWorld

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _node():
    """找 node：PATH 优先，再试各平台常见安装位置（不写死某台机器的用户目录）。"""
    for c in (shutil.which("node"), shutil.which("node.exe"),
              r"C:\Program Files\nodejs\node.exe",
              "/usr/bin/node", "/usr/local/bin/node"):
        if c and os.path.exists(c):
            return c
    return None


def test_page_js_syntax():
    """页面里的 <script> 必须能被 JS 引擎解析（Python 的语法检查发现不了这类错误）。"""
    src = open(os.path.join(ROOT, "srobot", "web.py"), encoding="utf-8").read()
    m = re.search(r"(?s)<script>(.*?)</script>", src)
    assert m, "页面里找不到 script 块"
    js = m.group(1)
    for bad in ("\\n", "\\t"):
        assert bad not in js, "JS 里出现字面量 %r，多半是替换时把转义写死了" % bad
    node = _node()
    if not node:
        print("     （未找到 node，跳过 JS 语法检查）")
        return
    tmp = os.path.join(ROOT, "tests", "_page_check.js")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(js)
    try:
        r = subprocess.run([node, "--check", tmp], capture_output=True, text=True)
        assert r.returncode == 0, "JS 语法错误：\n%s" % (r.stderr or r.stdout)[:800]
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def test_page_contains_controls():
    src = open(os.path.join(ROOT, "srobot", "web.py"), encoding="utf-8").read()
    for token in ('id="legs"', 'data-k="tl"', 'data-k="tr"', "retryStream",
                  "wz:t*0.50", 'src="/stream_cam"'):
        assert token in src, "页面缺少 %s" % token


class _Srv:
    def __enter__(self):
        rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
        gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
        self.world = SimWorld(legs.build_robot(rc), gait.GaitConfig.from_dict(gc), size=(240, 180))
        self.world.start()
        self.httpd = web.serve(self.world, "127.0.0.1", 0)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        time.sleep(0.3)
        return self

    def __exit__(self, *a):
        self.httpd.shutdown()
        self.world.stop()

    def get(self, path):
        with urllib.request.urlopen("http://127.0.0.1:%d%s" % (self.port, path), timeout=5) as r:
            return r.read()

    def post(self, payload):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request("http://127.0.0.1:%d/api/cmd" % self.port, data=data,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())

    def state(self):
        return json.loads(self.get("/api/state"))


def test_http_endpoints():
    with _Srv() as s:
        html = s.get("/").decode("utf-8")
        assert "八足蜘蛛机器人" in html
        assert "legs" in html and "左转 Q" in html
        st = s.state()
        assert st["mode"] in ("tetrapod", "wave", "protect"), st["mode"]
        assert "legs" in st and len(st["legs"]) == 8


def test_turn_command_works():
    """网页“左转”按钮发的就是 {vx:0, vy:0, wz:0.5}，机身在 2 秒内应明显转向。"""
    with _Srv() as s:
        y0 = s.state()["yaw"]
        s.post({"vx": 0, "vy": 0, "wz": 0.5})
        time.sleep(2.0)
        y1 = s.state()["yaw"]
        d = (y1 - y0 + 180) % 360 - 180
        assert 40 < d < 80, "2 秒转了 %.1f°，期望约 57°" % d


def test_voice_and_fault_over_http():
    with _Srv() as s:
        s.post({"voice": "去找红色的瓶子"})
        time.sleep(0.8)
        st = s.state()
        assert st["task"]["mode"] == "SEEK", st["task"]["mode"]
        assert "红色" in (st["reply"] or "")
        s.post({"fault": "L2"})
        time.sleep(0.5)
        assert s.state()["legs"]["L2"]["state"] == "fault"
        s.post({"clear_faults": True})
        time.sleep(0.3)
        assert s.state()["legs"]["L2"]["state"] != "fault"


def test_web_clear_estop_button_recovers():
    """网页必须能解除急停：按钮存在、走 {estop:false}，解除后能再执行指令。

    旧实现只有“急停”和“复位”，而“复位”按安全约束不解除急停，
    导致浏览器里没有任何恢复路径（本用例在旧代码上失败）。
    """
    with _Srv() as s:
        html = s.get("/").decode("utf-8")
        assert 'id="clear_estop"' in html, "网页缺少“解除急停”按钮"
        assert "post({estop:false})" in html, "“解除急停”未接 {estop:false}"

        s.post({"estop": True})
        time.sleep(0.3)
        st = s.state()
        assert st["task"]["estop"] is True and st["task"]["mode"] == "ESTOP"
        assert st["speed"] == 0.0

        # “复位”只重建机身/故障，既有安全约束要求它不得静默解急停
        s.post({"reset": True})
        time.sleep(0.2)
        assert s.state()["task"]["estop"] is True

        # 网页“解除急停”按钮发的就是这个请求
        s.post({"estop": False})
        time.sleep(0.2)
        st = s.state()
        assert st["task"]["estop"] is False and st["task"]["mode"] == "IDLE"

        # 解除后必须能接受并执行新的运动指令
        s.post({"vx": 0.05})
        time.sleep(1.0)
        assert s.state()["speed"] > 0.02, "解除急停后仍不接受运动指令"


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
