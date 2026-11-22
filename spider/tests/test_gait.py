# -*- coding: utf-8 -*-
"""单元测试：几何、腿运动学、步态、容错、稳定性。

可直接运行：  python tests/test_gait.py
也可用 pytest： pytest tests/test_gait.py -q
"""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from srobot import config, gait, geom, legs

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load():
    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    return legs.build_robot(rc), gait.GaitConfig.from_dict(gc)


# ---------------------------------------------------------------- 几何
def test_convex_hull_square():
    pts = [(0, 0), (1, 0), (1, 1), (0, 1), (0.5, 0.5)]
    h = geom.convex_hull(pts)
    assert len(h) == 4, h
    assert abs(geom.polygon_area(h) - 1.0) < 1e-9


def test_margin_inside_outside():
    square = [(0, 0), (2, 0), (2, 2), (0, 2)]
    assert geom.polygon_margin((1, 1), square) > 0.9
    assert geom.polygon_margin((3, 1), square) < 0


# ---------------------------------------------------------------- 运动学
def test_ik_fk_roundtrip():
    robot, _ = load()
    L0 = robot.legs[0].eff_len(robot.legs[0].delta_nominal)
    # 目标点按名义腿长给，保证在可达范围内（缩放后仍成立）
    cands = [(0.60 * L0, 0.15 * L0, -0.60 * L0),
             (0.40 * L0, -0.25 * L0, -0.70 * L0),
             (0.75 * L0, 0.35 * L0, -0.50 * L0)]
    for leg in robot.legs:
        for tgt in cands:
            js = leg.ik(*tgt)
            f = leg.fk(js.theta1, js.theta2, js.delta)
            err = math.dist(f, tgt)
            assert err < 1e-9, (leg.id, tgt, f, err)


def test_ik_reports_sag_when_unreachable():
    robot, _ = load()
    leg = robot.legs[0]
    js = leg.ik(leg.l_max * 1.8, 0.0, -leg.l_max * 0.4)     # 远超腿长
    assert abs(js.sag) > 1e-3 or not js.reachable


def test_effective_length_range():
    robot, _ = load()
    leg = robot.legs[0]
    assert leg.l_min < leg.l_max
    assert abs(leg.eff_len(leg.delta_min) - leg.l_max) < 1e-9
    assert abs(leg.eff_len(leg.delta_max) - leg.l_min) < 1e-9


# ---------------------------------------------------------------- 步态
def test_alternating_tetrapod_support():
    """交替四足：占空比 0.6、两组相差半周期 → 常态 4 足支撑，换腿窗口 8 足支撑。"""
    robot, cfg = load()
    eng = gait.GaitEngine(robot, cfg)
    counts = []
    for i in range(int(2.0 / 0.005)):
        eng.step(0.005, gait.Command(vx=0.08))
        if i < 20:          # 跳过起步瞬间（相位尚未推进，全部腿仍标记为支撑）
            continue
        n = sum(1 for r in eng.legs.values() if r.state == "stance")
        counts.append(n)
    assert min(counts) >= 4, min(counts)       # 任何时刻都不少于 4 足
    assert max(counts) <= 8, max(counts)       # 换腿窗口最多 8 足
    assert 4 in counts and 8 in counts, (min(counts), max(counts))


def test_no_foot_slip_in_stance():
    robot, cfg = load()
    eng = gait.GaitEngine(robot, cfg)
    prev, prev_state = {}, {}
    worst = 0.0
    for _ in range(int(3.0 / 0.005)):
        eng.step(0.005, gait.Command(vx=0.08))
        for lid, rt in eng.legs.items():
            if rt.state == "stance" and prev_state.get(lid) == "stance":
                worst = max(worst, math.dist(rt.foot[:2], prev[lid][:2]))
            prev[lid], prev_state[lid] = rt.foot, rt.state
    assert worst < 1e-9, worst


def test_speed_matches_command():
    robot, cfg = load()
    eng = gait.GaitEngine(robot, cfg)
    cmd_v = min(0.09, cfg.max_vx)
    for _ in range(int(4.0 / 0.005)):
        eng.step(0.005, gait.Command(vx=cmd_v))
    v = math.hypot(eng.body[0], eng.body[1]) / 4.0
    assert cmd_v * 0.95 < v < cmd_v * 1.05, v


def test_body_height_tracks_leg_geometry():
    """机身高度应落在由腿长决定的合理区间，且起伏很小。"""
    robot, cfg = load()
    eng = gait.GaitEngine(robot, cfg)
    zs = []
    for _ in range(int(4.0 / 0.005)):
        eng.step(0.005, gait.Command(vx=0.09))
        zs.append(eng.body_z)
    stand = robot.stand_height
    assert 0.55 * stand < min(zs) and max(zs) < 1.45 * stand
    assert (max(zs) - min(zs)) < 0.012, (max(zs) - min(zs))


# ---------------------------------------------------------------- 容错
def test_single_fault_keeps_walking():
    robot, cfg = load()
    eng = gait.GaitEngine(robot, cfg)
    eng.set_fault("L2", True)
    for _ in range(int(4.0 / 0.005)):
        eng.step(0.005, gait.Command(vx=0.09))
        assert eng.margin > -0.002, eng.margin
    v = math.hypot(eng.body[0], eng.body[1]) / 4.0
    assert v > 0.03, v
    assert eng.legs["L2"].state == "fault"


def test_same_group_pair_switches_to_wave():
    robot, cfg = load()
    eng = gait.GaitEngine(robot, cfg)
    eng.set_fault("L1", True)
    eng.set_fault("L3", True)
    assert eng.mode == "wave", eng.mode
    assert eng.duty > 0.8


def test_hopeless_pair_goes_protect():
    """同侧相邻两条腿失效：连波状都撑不住，必须趴下。"""
    robot, cfg = load()
    eng = gait.GaitEngine(robot, cfg)
    eng.set_fault("L1", True)
    eng.set_fault("L2", True)
    assert eng.mode == "protect", eng.mode
    p0 = tuple(eng.body[:2])
    for _ in range(200):
        eng.step(0.005, gait.Command(vx=0.09))
    moved = math.dist(p0, tuple(eng.body[:2]))
    assert moved < 1e-6, moved


def test_clear_faults_restores_tetrapod():
    robot, cfg = load()
    eng = gait.GaitEngine(robot, cfg)
    eng.set_fault("L1", True)
    eng.set_fault("L3", True)
    assert eng.mode == "wave"
    eng.clear_faults()
    assert eng.mode == "tetrapod"


# ---------------------------------------------------------------- 安全
def test_estop_blocks_motion():
    robot, cfg = load()
    eng = gait.GaitEngine(robot, cfg)
    eng.set_estop(True)
    p0 = tuple(eng.body[:2])
    for _ in range(200):
        eng.step(0.005, gait.Command(vx=0.09, wz=0.4))
    assert math.dist(p0, tuple(eng.body[:2])) < 1e-9


def test_stride_limiter_caps_speed():
    robot, cfg = load()
    eng = gait.GaitEngine(robot, cfg)
    for _ in range(int(3.0 / 0.005)):
        eng.step(0.005, gait.Command(vx=5.0))     # 远超上限
    v = math.hypot(eng.body[0], eng.body[1]) / 3.0
    vmax = cfg.stride_max / (cfg.duty * cfg.cycle)
    assert v <= vmax * 1.05, (v, vmax)


def test_turn_in_place():
    """原地转向：只给角速度，2 秒应转过约 wz*2 弧度（对应网页左转/右转按钮）。"""
    robot, cfg = load()
    eng = gait.GaitEngine(robot, cfg)
    wz = 0.5
    n = int(2.0 / 0.005)
    for _ in range(n):
        eng.step(0.005, gait.Command(vx=0.0, vy=0.0, wz=wz))
    assert abs(eng.body[2] - wz * 0.005 * n) < 0.02, eng.body[2]
    # 位置不应漂移太多（原地转）
    assert math.hypot(eng.body[0], eng.body[1]) < 0.05, (eng.body[0], eng.body[1])
    # 转完仍然稳定
    assert eng.margin > 0.005, eng.margin


def test_limit_stops():
    """急停必须挡住包括转向在内的一切指令。"""
    robot, cfg = load()
    eng = gait.GaitEngine(robot, cfg)
    eng.set_estop(True)
    for _ in range(100):
        eng.step(0.005, gait.Command(wz=0.5))
    assert abs(eng.body[2]) < 1e-9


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
    raise SystemExit(run_all())
