# -*- coding: utf-8 -*-
"""回归测试：P1 功能/安全项（感知、急停、指令、语音、记忆、配置、路由、HTTP、舵机桥）。

这些用例对应的都是「评审确认过、但本机无硬件」的路径：用假模块/Mock 总线在桌面验证，
真机联调项在报告末尾单列。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request

import http.client
import numpy as np
import pytest
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from srobot import config, gait, legs  # noqa: E402
from srobot.control.task import Mode, TaskConfig, TaskState  # noqa: E402
from srobot.sim import SimWorld  # noqa: E402
from srobot.speech.intent import Intent, from_cloud  # noqa: E402


def load_world(**kw):
    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    return SimWorld(legs.build_robot(rc), gait.GaitConfig.from_dict(gc),
                    size=(240, 180), **kw)


def make_task() -> TaskState:
    return TaskState(TaskConfig())


# ---------------------------------------------------------------- 感知：ONNX
def _fake_onnx(out, classes):
    from srobot.perception.detector import OnnxDetector

    d = object.__new__(OnnxDetector)
    d.np = np
    d.classes = list(classes)
    d._whitelist = {str(c) for c in classes if str(c)}
    d.size = 320
    d.conf_thres = 0.35
    d.iou_thres = 0.45
    d.input_name = "images"

    class S:
        def run(self, *_a, **_k):
            return [out]

    d.sess = S()
    return d


def _yolo_rows(n=8400, cx=160.0, cy=160.0, w=40.0, h=80.0, cid=39, score=0.9):
    out = np.zeros((1, n, 84), np.float32)
    out[0, 100, :4] = (cx, cy, w, h)
    out[0, 100, 4 + cid] = score
    return out


def test_onnx_yolov8_layout_is_transposed():
    out = _yolo_rows().transpose(0, 2, 1)          # (1, 84, 8400)
    det = _fake_onnx(out, ["bottle"])
    img = Image.new("RGB", (320, 320), (30, 30, 30))
    res = det.detect(img)
    assert res, "转置后应检出目标"
    assert res[0].cls_name == "bottle"
    assert res[0].box == (140, 120, 180, 200)


def test_onnx_yolov5_layout_still_works():
    det = _fake_onnx(_yolo_rows(), ["bottle"])     # (1, 8400, 84)
    img = Image.new("RGB", (320, 320), (30, 30, 30))
    res = det.detect(img)
    assert res and res[0].cls_name == "bottle"


def test_onnx_whitelist_filters_others():
    rows = _yolo_rows(cid=39)                      # bottle
    det = _fake_onnx(rows, ["cup"])                # 只允许 cup
    img = Image.new("RGB", (320, 320), (30, 30, 30))
    assert det.detect(img) == []


# ---------------------------------------------------------------- 感知：连通域
def test_color_blob_reports_two_objects():
    from srobot.perception.detector import ColorBlobDetector

    img = Image.new("RGB", (640, 480), (96, 98, 96))
    d = ImageDraw.Draw(img)
    det = ColorBlobDetector()
    for left in (200, 260, 320, 400, 480):
        frame = img.copy()
        dd = ImageDraw.Draw(frame)
        dd.rectangle([left, 180, left + 40, 280], fill=(186, 46, 40))
        dd.rectangle([left + 90, 180, left + 130, 280], fill=(186, 46, 40))
        n = len(det.detect(frame))
        assert n == 2, "两个同色物体必须出 2 个框（旧实现 1 或 0），left=%d got=%d" % (left, n)


def test_pick_color_is_strict():
    from srobot.perception import IoUTracker, MonocularRanger, PerceptionPipeline, Target

    pipe = PerceptionPipeline(None, IoUTracker(), MonocularRanger(330.0), cx=240.0)
    blue = Target(1, "bottle", "blue", 0.9, (10, 10, 60, 120), 1.0, 0.0)
    assert pipe.pick([blue], "bottle", "red") is None
    assert pipe.pick([blue], "bottle", "") is blue


# ---------------------------------------------------------------- 语音：ASR / TTS / 去重
def test_sherpa_asr_start_called_by_simworld(tmp_path, monkeypatch):
    model_dir = tmp_path / "asr"
    model_dir.mkdir()
    for n in ("tokens.txt", "encoder-epoch-99-avg-1.onnx",
              "decoder-epoch-99-avg-1.onnx", "joiner-epoch-99-avg-1.onnx"):
        (model_dir / n).write_bytes(b"x" * 32)

    class Stream:
        def __init__(self):
            self.text = ""

        def accept_waveform(self, *a):
            pass

        def __bool__(self):
            return True

    class Rec:
        def __init__(self):
            self.s = Stream()

        def create_stream(self):
            return self.s

        def is_ready(self, *_a):
            return False

        def decode_stream(self, *_a):
            pass

        def is_endpoint(self, *_a):
            return False

        def get_result(self, *_a):
            return type("R", (), {"strip": lambda self: "你好"})()

        def reset(self, *_a):
            pass

    fake = type(sys)("sherpa_onnx")
    fake.OnlineRecognizer = type("OR", (), {"from_transducer": staticmethod(lambda **k: Rec())})
    monkeypatch.setitem(sys.modules, "sherpa_onnx", fake)

    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    w = SimWorld(legs.build_robot(rc), gait.GaitConfig.from_dict(gc),
                 size=(160, 120),
                 speech_cfg={"asr": {"backend": "sherpa-onnx",
                                     "model_dir": str(model_dir)},
                             "tts": {"backend": "null"}})
    assert w.asr.name == "sherpa-onnx"
    w.start()
    try:
        assert w.asr._rec is not None, "SimWorld.start() 必须调用 asr.start()（P0-3）"
        assert w.asr_error == ""
    finally:
        w.stop()


def test_repeated_reply_not_silenced():
    t = make_task()
    t.on_intent(Intent(action="stop", raw="停"))
    t.on_intent(Intent(action="stop", raw="停"))
    lines = t.pop_new_speech()
    assert lines.count("停") == 2, "重复指令必须重复播报（旧实现按文本去重）"


def test_tts_runtime_fallback(tmp_path):
    from srobot.speech.tts import CommandTts

    def ok_runner(cmd, _text):
        for a in cmd:
            if a.endswith(".wav"):
                with open(a, "wb") as f:
                    f.write(b"0" * 512)
                return True
        return False

    primary = CommandTts({"exe": "piper"}, speaker=lambda p: None,
                         runner=lambda c, t: False)
    primary.name = "piper"
    fallback = CommandTts({"exe": "espeak-ng"}, speaker=lambda p: None, runner=ok_runner,
                          template=["-w", "{out}", "{text}"])
    fallback.name = "espeak"
    primary.fallbacks = [fallback]
    primary.say("你好")
    for _ in range(200):
        if primary.played:
            break
        time.sleep(0.01)
    primary.stop()
    assert primary.played == 1
    assert "espeak" in primary.error, primary.error


# ---------------------------------------------------------------- 急停 / 指令
def test_estop_discards_queued_motion():
    t = make_task()
    t.set_estop(True)
    t.on_intent(Intent(action="move", direction="forward", raw="往前走"))
    cmd = t.step(0.005, gait.Command(), [])
    assert cmd.vx == 0 and cmd.wz == 0
    assert t.mode == Mode.ESTOP
    t.set_estop(False)
    assert t.mode == Mode.IDLE
    cmd = t.step(0.005, gait.Command(), [])
    assert cmd.vx == 0, "解除急停后不得执行急停期间缓存的指令"


def test_estop_clears_residual_joystick():
    """安全词/模型触发的急停也必须清掉摇杆残余，解除后不得继续运动。

    API 的 {estop:true} 分支自己清了 joy；但语音“急停”走的是
    router 安全旁路 → _set_estop，旧实现没清，解除后会带着旧速度继续走。
    """
    w = load_world()
    try:
        w.joy.vx = 0.05
        w.plan_router.handle_text("急停", w)      # 安全旁路，不依赖 plan.enabled
        assert w.eng.estop and w.task.estop
        assert w.joy.vx == 0, "急停未清摇杆残余，解除后会继续运动"
        w.apply({"estop": False})
        assert w.task.mode is Mode.IDLE and not w.task.estop
        cmd = w.task.step(0.005, w.joy, w.targets)
        assert cmd.vx == 0 and cmd.wz == 0
    finally:
        w.stop()


def test_voice_stop_keeps_estop_latched():
    t = make_task()
    t.set_estop(True)
    t.on_intent(Intent(action="stop", raw="停"))
    assert t.estop is True and t.mode == Mode.ESTOP, "语音“停”不能解急停"


def test_gamepad_uses_latched_estop():
    from srobot.hal.gamepad import map_state

    st = map_state([0, 0, 0, 0], [0, 1, 0, 0], latched_estop=True)
    assert st.request == "clear_estop"
    st = map_state([0, 0, 0, 0], [0, 1, 0, 0], prev_estop=False, latched_estop=False)
    assert st.request == ""


def test_lateral_speed_and_return_commands():
    t = make_task()
    t.on_intent(Intent(action="move", direction="left", raw="往左走"))
    cmd = t.step(0.005, gait.Command(), [])
    assert cmd.vy > 0 and cmd.vx == 0, "往左走应输出横移速度"
    t.on_intent(Intent(action="speed", raw="快一点"))
    assert t.speed_gear > 1.0
    t.on_intent(Intent(action="return", raw="回来"))
    cmd = t.step(0.005, gait.Command(), [])
    assert cmd.vx < 0, "回来应产生后退动作"


def test_from_cloud_contract():
    it = from_cloud("往前走", {"action": "move", "direction": "forward", "speed_scale": 1.2})
    assert (it.action, it.direction, it.speed_scale) == ("move", "forward", 1.2)
    it = from_cloud("往前走", {"action": "move"})          # 模型漏 direction 时按原句兜底
    assert it.direction == "forward"
    it = from_cloud("过来", {"action": "COME"})            # 旧提示词别名
    assert it.action == "follow"


def test_follow_persists_after_arrival():
    from srobot.perception import Target

    class Pipe:
        target = None

        def pick(self, targets, cls, color):
            return self.target

    pipe = Pipe()
    t = TaskState(TaskConfig(), pipeline=pipe)
    pipe.target = Target(1, "person", "", 0.9, (0, 0, 40, 80), 0.9, 0.0)
    t.on_intent(Intent(action="follow", raw="跟着我"))
    for _ in range(6):
        t.step(0.02, gait.Command(), [pipe.target])
    assert t.mode == Mode.FOLLOW, "FOLLOW 到达后必须保持跟随（旧实现回到 IDLE）"
    pipe.target = Target(1, "person", "", 0.9, (0, 0, 40, 80), 3.0, 0.0)
    cmd = t.step(0.02, gait.Command(), [pipe.target])
    assert t.mode == Mode.FOLLOW and cmd.vx > 0, "目标再走开应继续跟"


# ---------------------------------------------------------------- 记忆
def test_memory_evicts_farthest_sample():
    from srobot.memory.people import PeopleMemory, Person

    m = PeopleMemory(max_emb=2)
    p = Person(pid="p1", emb=[[1.0, 0.0], [0.95, 0.05], [0.0, 1.0]])
    m._add_emb(p, [1.0, 0.0])
    assert p.emb[2] != [0.0, 1.0], "应淘汰离质心最远的样本（旧实现删最核心样本）"


def test_memory_load_failure_does_not_overwrite(tmp_path):
    from srobot.memory.people import PeopleMemory

    path = tmp_path / "people.json"
    original = '{"people": [{"pid": "p1"}  <-- broken'
    path.write_text(original, encoding="utf-8")
    m = PeopleMemory(path=str(path))
    assert m.load_failed and m.error
    m.save()
    assert path.read_text(encoding="utf-8") == original, "载入失败后绝不允许覆盖原档案"
    assert (tmp_path / "people.json.new").exists()


# ---------------------------------------------------------------- 配置 / 路由
def test_config_rejects_dangling_indent(tmp_path):
    from srobot import config as cfgmod

    p = tmp_path / "bad.yaml"
    p.write_text("gait:\n  duty: 0.6\n    oops: 1\n", encoding="utf-8")
    with pytest.raises(cfgmod.ConfigError):
        cfgmod.load(str(p))


def test_all_existing_configs_load():
    cfg_dir = os.path.join(ROOT, "configs")
    for name in sorted(os.listdir(cfg_dir)):
        if name.endswith(".yaml"):
            config.load(os.path.join(cfg_dir, name))


def test_router_degrades_to_level0():
    from srobot.perception.router import TargetRouter

    def boom(_frame):
        raise RuntimeError("detector died")

    r = TargetRouter(boom)
    assert r.get(None) == []
    assert r.level == 0 and "local_fn" in r.last_error


def test_udp_target_rejects_malformed():
    from srobot.perception.router import _to_target

    with pytest.raises(ValueError):
        _to_target({"box": [1, 2, 3]})
    with pytest.raises(ValueError):
        _to_target({"box": [0, 0, 1, 1], "dist": "nan"})
    ok = _to_target({"id": 1, "cls": "bottle", "box": [0, 0, 10, 10], "dist": 1.2})
    assert ok.cls_name == "bottle" and ok.distance == 1.2


# ---------------------------------------------------------------- HTTP
def test_http_token_and_input_validation():
    from srobot import web

    w = load_world()
    httpd = web.serve(w, "127.0.0.1", 0, token="s3cret")
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    time.sleep(0.2)
    try:
        req = urllib.request.Request("http://127.0.0.1:%d/api/state" % port)
        with pytest.raises(urllib.error.HTTPError) as ei:
            urllib.request.urlopen(req, timeout=3)
        assert ei.value.code == 401

        off = urllib.request.Request("http://127.0.0.1:%d/api/cmd" % port,
                                     data=b'{"vx":"abc"}',
                                     headers={"X-Auth-Token": "s3cret"})
        with pytest.raises(urllib.error.HTTPError) as ei:
            urllib.request.urlopen(off, timeout=3)
        assert ei.value.code == 400

        bad = urllib.request.Request("http://127.0.0.1:%d/api/cmd" % port,
                                     data=b'{"vx":"nan"}',
                                     headers={"X-Auth-Token": "s3cret"})
        with pytest.raises(urllib.error.HTTPError) as ei:
            urllib.request.urlopen(bad, timeout=3)
        assert ei.value.code == 400

        good = urllib.request.Request("http://127.0.0.1:%d/api/cmd" % port,
                                      data=b'{"vx":0.05}',
                                      headers={"X-Auth-Token": "s3cret"})
        with urllib.request.urlopen(good, timeout=3) as r:
            assert r.status == 200 and json.loads(r.read())["ok"] is True
    finally:
        httpd.shutdown()


# ---------------------------------------------------------------- 并发：锁外 I/O
def test_state_not_blocked_by_slow_cloud():
    w = load_world()

    calls = {"n": 0}

    class FakeAsr:
        name = "fake"

        def poll(self):
            calls["n"] += 1
            return "那个不知道什么东西" if calls["n"] == 1 else None

        def start(self):
            pass

        def stop(self):
            pass

    class SlowCloud:
        def llm_ready(self):
            return True

        def parse_intent(self, text, vocab=None):
            time.sleep(1.5)
            return None

        def stats(self):
            return {}

    w.asr = FakeAsr()
    w.cloud = SlowCloud()
    th = threading.Thread(target=w._advance, args=(0.05,))
    th.start()
    time.sleep(0.3)                        # 确信已进入云调用
    t0 = time.perf_counter()
    w.state()                              # 旧实现会被 RLock 挡住 1.5 s
    blocked = time.perf_counter() - t0
    th.join()
    assert blocked < 0.5, "慢云调用期间 /api/state 不应被锁住（实测 %.2f s）" % blocked


# ---------------------------------------------------------------- 舵机桥（Mock）
def test_servo_bridge_mock_bus():
    from srobot.hal.servo import MockServoBus
    from srobot.hal.servo_bridge import ServoBridge, ServoCalibration

    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    robot, gcfg = legs.build_robot(rc), gait.GaitConfig.from_dict(gc)
    eng = gait.GaitEngine(robot, gcfg)
    cal = ServoCalibration.from_dict(config.load(os.path.join(ROOT, "configs", "servo.yaml")))
    assert len(cal.channels) == 16
    bus = MockServoBus(16)
    br = ServoBridge(bus, cal, rate=50.0)
    for _ in range(200):
        eng.step(0.005, gait.Command(vx=0.05))
        br.apply(eng, dt=0.005)
    assert br.frames >= 8, br.stats()
    assert all(cal.channels[c].min_us <= bus.pos[cal.channels[c].channel]
               <= cal.channels[c].max_us for c in cal.channels)
    br.center()
    assert bus.pos[cal.channels["L1_yaw"].channel] == cal.channels["L1_yaw"].center_us


# ---------------------------------------------------------------- 裕度/安全联锁 / P3 边界
def test_margin_interlock_and_safety_config():
    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    cfg = gait.GaitConfig.from_dict(gc)
    assert cfg.safety_estop_ms == 200.0 and cfg.safety_max_tilt_deg == 18.0
    eng = gait.GaitEngine(legs.build_robot(rc), cfg)
    eng.margin = -0.05                                  # 低于 stop_margin(0.0) → 直接停
    eng.step(0.02, gait.Command(vx=0.05))
    assert eng.speed == 0.0, "裕度低于 stop_margin 时必须停车"
    eng.margin = 0.003                                  # 低于 min_margin(0.006) → 降速
    eng.step(0.02, gait.Command(vx=0.05))
    assert 0.0 < eng.speed < 0.05, "裕度偏低时必须降速"
    eng.tilt_deg = 30.0
    assert eng.safety_check() == "tilt"


def test_task_config_file_loads():
    from srobot.control.task import TaskConfig

    cfg = TaskConfig.from_dict(config.load(os.path.join(ROOT, "configs", "task.yaml")))
    assert cfg.seek_dist == 0.60 and cfg.search_timeout == 8.0
    assert cfg.max_vx == 0.085, "task.yaml 的 max_vx 应与 gait.yaml 单一真源一致"


def test_ik_vertical_unreachable_is_flagged():
    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    leg = legs.build_robot(rc).leg("L1")
    js = leg.ik(0.0, 0.0, -0.30)                        # 竖直 0.30 m 远超腿长
    assert js.sag > 0.01 and js.reachable is False, (js.sag, js.reachable)
    js2 = leg.ik(0.0, 0.0, -0.0798)                     # 名义腿长附近应可达
    assert js2.reachable is True, js2.sag


# ---------------------------------------------------------------- 核验结论补充回归（S1/S2/M1-M4）
def _servo_setup():
    from srobot.hal.servo import MockServoBus
    from srobot.hal.servo_bridge import ServoBridge, ServoCalibration

    cal = ServoCalibration.from_dict(config.load(os.path.join(ROOT, "configs", "servo.yaml")))
    bus = MockServoBus(16)
    return cal, bus, ServoBridge(bus, cal, rate=50.0)


def test_servo_50hz_through_simworld_call_site():
    """S1：真实调用链（SimWorld 控制循环）必须只按 50 Hz 下发，而不是每步 200 Hz。

    期望值按控制循环实际累计的 dt 算，不用墙钟：Windows 上 sleep(5ms) 实际更长，
    1 s 墙钟只累计约 0.95 s 的 dt，用墙钟会把调度抖动误判成抽稀失效。
    """
    from srobot.hal.servo_bridge import ServoBridge

    class _DtBridge(ServoBridge):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.dt_sum = 0.0

        def apply(self, eng, dt=0.005):
            self.dt_sum += dt
            return super().apply(eng, dt)

    cal, bus, _ = _servo_setup()
    br = _DtBridge(bus, cal, rate=50.0)
    w = load_world(servo_bridge=br)
    w.start()
    try:
        time.sleep(1.0)
    finally:
        w.stop()
    expected = 50.0 * br.dt_sum
    # 上界抓“未抽稀”（200 Hz 会到 ~4 倍）；下界容忍 _t 清零丢掉的不足一个周期的余数。
    assert expected - 5.0 <= br.frames <= expected + 2.0, \
        "50 Hz 抽稀异常：frames=%d，按累计 dt=%.3fs 应约 %.0f 帧" \
        % (br.frames, br.dt_sum, expected)


def test_estop_keeps_center_after_frames():
    """S2：急停回中后，后续控制帧不得覆盖成关节角。"""
    cal, bus, br = _servo_setup()
    w = load_world(servo_bridge=br)
    w._set_estop(True)
    for _ in range(20):
        w._advance(0.05)
    off = [ch.channel for ch in cal.channels.values()
           if bus.pos[ch.channel] != ch.center_us]
    assert not off, "急停期间仍有通道被关节角覆盖：%s" % off
    assert br.stats()["estop_hold_ms"] == 200.0


def test_estop_centers_even_when_request_raises():
    """急停回中必须在 finally：同一请求后续字段非法也不能把 16 路留在旧姿态。"""
    cal, bus, br = _servo_setup()
    w = load_world(servo_bridge=br)
    for ch in cal.channels.values():
        bus.set_pulse(ch.channel, ch.center_us + 120)   # 先制造“不在中位”
    with pytest.raises(ValueError):
        w.apply({"estop": True, "fault": "BOGUS"})     # 急停已置位，fault 校验抛错
    assert w.state()["estop"] is True, "急停必须已锁存"
    off = [ch.channel for ch in cal.channels.values()
           if bus.pos[ch.channel] != ch.center_us]
    assert not off, "异常路径跳过了急停回中：%s" % off


def test_center_and_apply_serialize_bus_writes():
    """并发：center() 与进行中的 apply() 必须串行写总线，中位不能被关节角覆盖。

    旧实现 apply 只在写入前检查一次急停：检查通过后 center 写满中位，apply 仍会把
    剩余通道改成关节角。用“卡住 apply 第一路写入”的总线稳定复现该窗口——加锁后
    center 必须等 apply 整轮结束再统一回中。
    """
    from srobot.hal.servo import MockServoBus
    from srobot.hal.servo_bridge import ServoBridge, ServoCalibration

    entered, release = threading.Event(), threading.Event()

    class _SlowBus(MockServoBus):
        def set_pulse(self, ch, us):
            # 只卡 apply 线程第一次写；center 线程照常写，模拟回中抢先
            if threading.current_thread().name == "apply" and not entered.is_set():
                entered.set()
                release.wait(timeout=3.0)
            super().set_pulse(ch, us)

    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    cal = ServoCalibration.from_dict(config.load(os.path.join(ROOT, "configs", "servo.yaml")))
    eng = gait.GaitEngine(legs.build_robot(rc), gait.GaitConfig.from_dict(gc))
    for rt in eng.legs.values():            # 远离中位，才能分辨“被覆盖”
        rt.joints.theta1 = rt.joints.theta2 = 0.25

    bus = _SlowBus(16)
    br = ServoBridge(bus, cal, rate=50.0, estop_hold_ms=5000.0)
    th_a = threading.Thread(target=br.apply, args=(eng, 0.1), name="apply")
    th_a.start()
    assert entered.wait(3.0), "apply 未按预期写总线"
    th_c = threading.Thread(target=br.center, name="center")
    th_c.start()
    time.sleep(0.1)                          # 旧实现：center 此刻已写满 16 路中位
    release.set()
    th_a.join(timeout=3.0)
    th_c.join(timeout=3.0)
    assert not th_a.is_alive() and not th_c.is_alive(), "线程未退出（疑似死锁）"
    off = [ch.channel for ch in cal.channels.values()
           if bus.pos[ch.channel] != ch.center_us]
    assert not off, "回中后被进行中的 apply 覆盖：%s" % off

    # 二次检查：apply 已过外层急停检查、在等锁期间 center 进入保持窗口 → 放弃本帧
    br2 = ServoBridge(MockServoBus(16), cal, rate=50.0, estop_hold_ms=5000.0)
    br2._io_lock.acquire()                  # 模拟 center() 正在写总线
    try:
        th = threading.Thread(target=br2.apply, args=(eng, 0.1))
        th.start()
        time.sleep(0.05)                    # 确保 apply 已过外层检查并在等锁
        br2._hold_until = time.time() + 5.0
    finally:
        br2._io_lock.release()
    th.join(timeout=3.0)
    assert not th.is_alive()
    assert br2.frames == 0, "等锁期间进入保持窗口后仍下发了关节角"


def test_frames_resume_after_estop_hold_expires():
    """解除急停：保持窗口内不发帧，到期后 frames 恢复增长（绝对值重发，不补帧）。

    用每路 10 ms 的慢总线模拟真机 I2C：16 路共 160 ms，远大于 60 ms 保持窗口。
    _hold_until 必须从最后一路写完起算，否则 center() 返回时窗口已过期，
    下一帧关节角会立刻覆盖中位。
    """
    from srobot.hal.servo import MockServoBus
    from srobot.hal.servo_bridge import ServoBridge, ServoCalibration

    class _SlowCenterBus(MockServoBus):
        slow = 0.0
        fail_on = None

        def set_pulse(self, ch, us):
            if ch == self.fail_on:
                raise OSError("模拟 I2C 写入失败 ch=%d" % ch)
            if self.slow:
                time.sleep(self.slow)
            super().set_pulse(ch, us)

    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    cal = ServoCalibration.from_dict(config.load(os.path.join(ROOT, "configs", "servo.yaml")))
    eng = gait.GaitEngine(legs.build_robot(rc), gait.GaitConfig.from_dict(gc))
    for rt in eng.legs.values():            # 远离中位，才能分辨“恢复后是否重发关节角”
        rt.joints.theta1 = rt.joints.theta2 = 0.25

    bus = _SlowCenterBus(16)
    br = ServoBridge(bus, cal, rate=50.0, estop_hold_ms=60.0)
    eng.set_estop(True)
    br.apply(eng, 0.1)
    assert br.frames == 0, "急停中不应下发关节角"

    bus.slow = 0.01
    t0 = time.time()
    br.center()                          # 16 路 × 10 ms = 160 ms > 60 ms 窗口
    elapsed = time.time() - t0
    bus.slow = 0.0
    assert elapsed > br.estop_hold, \
        "慢总线未生效：%.3fs ≤ %.3fs" % (elapsed, br.estop_hold)
    assert br.stats()["holding"] is True, "保持窗口应从最后一路写完起算"

    eng.set_estop(False)
    br.apply(eng, 0.1)                   # 窗口未到期：必须继续丢帧
    assert br.frames == 0, "保持窗口内下发了关节角"

    time.sleep(br.estop_hold + 0.02)     # 到期
    assert br.stats()["holding"] is False
    br.apply(eng, 0.1)                   # 到期后首帧：恢复下发
    assert br.frames == 1, "窗口到期后未恢复下发"
    stuck = [ch.channel for ch in cal.channels.values()
             if bus.pos[ch.channel] == ch.center_us]
    assert not stuck, "恢复后仍停留在中位：%s" % stuck

    # 中途抛错：逐路 OSError 被吞掉，循环后的重设仍生效 → 保持窗口内首帧被挡
    bus2 = _SlowCenterBus(16)
    bus2.fail_on = 7
    bus2.slow = 0.01                     # 其余 15 路共 150 ms > 60 ms 窗口
    br2 = ServoBridge(bus2, cal, rate=50.0, estop_hold_ms=60.0)
    br2.center()
    assert br2.errors == 1, "中途抛错未计入 errors"
    assert br2.stats()["holding"] is True, "中途抛错后保持窗口未生效"
    br2.apply(eng, 0.1)
    assert br2.frames == 0, "center() 中途抛错后，保持窗口内仍下发了关节角"
    assert br2.errors == 1, "保持窗口内仍尝试写入总线（错误计数增加）"


def test_margin_stop_roundtrip_telemetry_and_speed():
    """margin_stop 往返：遥测置位 + 步态真停 + 错误只记一次 + 恢复后自动复位。

    用调大 stop_margin 触发（不用打桩）：safety_check 与 gait.step 读同一个 cfg，
    因此能同时验证“联锁报告停车”和“步态确实不走”两件事。
    """
    w = load_world()
    w.joy.vx = 0.5                     # task 会 clamp 到 max_vx，让机器人真的在走
    w._advance(0.05)
    assert w.state()["speed"] > 0.0, "前置条件：正常应在地面行进"

    base = w.gcfg.stop_margin
    w.gcfg.stop_margin = 10.0          # 10 m 远大于任何支撑裕度 → 确定性触发
    try:
        w._advance(0.05)
        st = w.state()
        assert st["margin_stopped"] is True
        assert st["health"] == "degraded"
        assert st["speed"] == 0.0, "margin_stop 期间步态必须停车"
        w._advance(0.05)               # 连续第二帧：错误只能记一次
        hits = [e for e in w.state()["errors"] if "支撑裕度" in e]
        assert len(hits) == 1, hits
    finally:
        w.gcfg.stop_margin = base
    w._advance(0.05)                   # 恢复：裕度回到安全区
    st = w.state()
    assert st["margin_stopped"] is False
    assert st["speed"] > 0.0, "恢复后应继续行进"


def _capture_srobot_logger(name):
    """srobot.* 的 propagate=False（log.py L30），caplog 抓不到，只能自挂 handler。"""
    import logging

    class _H(logging.Handler):
        def __init__(self):
            super().__init__()
            self.msgs = []

        def emit(self, record):
            self.msgs.append(record.getMessage())

    log = logging.getLogger(name)
    old = log.level
    h = _H()
    log.addHandler(h)
    log.setLevel(logging.WARNING)      # 不依赖 run_sim 是否调用过 setup()
    return log, h, old


def test_make_bus_warns_on_missing_or_unknown_backend():
    """servo.backend 三种取值：缺省告警、写错告警并打出原值、显式 mock 静默。"""
    from srobot.hal.servo import MockServoBus, make_bus

    log, h, old = _capture_srobot_logger("srobot.servo")
    try:
        assert isinstance(make_bus({"servo": {"enabled": True}}), MockServoBus)
        assert any("未设置 servo.backend" in m for m in h.msgs), h.msgs

        h.msgs.clear()
        assert isinstance(make_bus({"servo": {"enabled": True, "backend": "pca9685x"}}),
                          MockServoBus)
        assert any("无法识别" in m and "pca9685x" in m for m in h.msgs), h.msgs

        h.msgs.clear()
        make_bus({"servo": {"enabled": True, "backend": "mock"}})
        assert h.msgs == [], h.msgs    # 显式 mock 必须静默

        h.msgs.clear()
        make_bus({"servo": {"enabled": False, "backend": "pca9685x"}})
        assert h.msgs == [], h.msgs    # 未启用时桥不输出，不刷 warning
    finally:
        log.removeHandler(h)
        log.setLevel(old)


def test_gait_config_estop_hold_wired():
    """M3：gait.yaml 的 safety.estop_ms 真正作用到舵机急停保持窗口。"""
    cal, _bus, br = _servo_setup()
    w = load_world(servo_bridge=br)
    assert abs(w.servo.estop_hold - 0.2) < 1e-9, w.servo.estop_hold


def test_gait_rejects_unknown_leg_id_and_rebuilds_mask():
    """M2：库级 set_fault 也必须校验腿 ID；clear_faults 重建干净掩码。"""
    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    robot, cfg = legs.build_robot(rc), gait.GaitConfig.from_dict(gc)
    eng = gait.GaitEngine(robot, cfg)
    with pytest.raises(ValueError):
        eng.set_fault("BOGUS", True)
    eng.mask["GHOST"] = False                      # 模拟历史遗留脏键
    eng.clear_faults()
    assert set(eng.mask) == set(robot.leg_ids)
    assert all(eng.mask.values())


def test_horizontal_move_word_not_misparsed():
    """M1：“横移”不再被当成前进输出。"""
    from srobot.speech.intent import IntentParser

    it = IntentParser().parse("横移")
    assert it.action == "unknown", (it.action, it.direction)
    it = IntentParser().parse("往左走")
    assert it.action == "move" and it.direction == "left"


def test_http_413_closes_keepalive():
    """M4：413 后必须关闭连接，避免残留 body 被当成下一请求。"""
    from srobot import web

    w = load_world()
    httpd = web.serve(w, "127.0.0.1", 0, token="tok")
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    time.sleep(0.2)
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        conn.putrequest("POST", "/api/cmd")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", "70000")
        conn.putheader("X-Auth-Token", "tok")
        # 只发请求头：服务端按 Content-Length 直接拒绝，不必等 body。
        # 旧写法先灌 70 KB body，服务端不读就 close，内核会用 RST 丢弃未读数据，
        # 客户端 getresponse() 会偶发 ConnectionAbortedError（WinError 10053）。
        conn.endheaders()
        r1 = conn.getresponse()
        assert r1.status == 413
        try:
            r1.read()
        except (ConnectionError, OSError):
            pass
        try:
            conn.send(b"{" + b" " * 70000 + b"}")   # 补发 body：连接已关，失败属预期
        except Exception:
            pass
        try:
            conn.request("GET", "/api/state", headers={"X-Auth-Token": "tok"})
            r2 = conn.getresponse()
            status = r2.status
            r2.read()
        except Exception:
            status = None                          # 连接被服务端关闭是预期结果
        assert status is None or status == 413, \
            "413 后同一连接不应再解析出请求，实际 status=%r" % (status,)
        conn.close()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_web_server_close_releases_socket():
    """M5：shutdown 只是停循环，server_close 才释放监听 socket。"""
    from srobot import web

    httpd = web.serve(load_world(), "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    time.sleep(0.1)
    httpd.shutdown()
    assert httpd.socket.fileno() != -1, "shutdown 不应关闭 socket（调用方需 server_close）"
    httpd.server_close()
    assert httpd.socket.fileno() == -1


def test_color_detector_colors_config_wired():
    """第 3 节：perception.yaml 的 colors 必须真正传给 ColorBlobDetector（white 才生效）。"""
    from srobot.perception.detector import make_detector

    det = make_detector({"perception": {"backend": "color", "colors": ["white"]}})
    assert det.colors == ["white"]


def test_taskconfig_default_matches_gait():
    """第 3 节：TaskConfig 默认值应与 gait.yaml 单一真源一致（删 task.yaml 也不冲突）。"""
    from srobot.control.task import TaskConfig

    assert TaskConfig().max_vx == 0.085


def test_onnx_yolov5_objectness_applied():
    """第 3 节：(N, 5+nc) 布局第 5 列是 objectness，不能被当成类别分数。"""
    out = np.zeros((1, 100, 85), np.float32)
    out[0, 50, :4] = (160.0, 160.0, 40.0, 80.0)
    out[0, 50, 4] = 0.9                            # objectness
    out[0, 50, 5 + 39] = 0.8                       # bottle 类别分
    det = _fake_onnx(out, ["bottle"])
    img = Image.new("RGB", (320, 320), (30, 30, 30))
    res = det.detect(img)
    assert res and res[0].cls_name == "bottle"
    assert abs(res[0].conf - 0.72) < 0.05, res[0].conf


