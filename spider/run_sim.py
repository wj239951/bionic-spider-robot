#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""八足蜘蛛机器人 · 仿真入口

用法：
    python run_sim.py --web            # 起网页控制台（默认 8000 端口）
    python run_sim.py --web --port 8080
    python run_sim.py --gif assets/demo.gif   # 录一段演示 GIF（含拆腿重构）
    python run_sim.py --selftest       # 数值自检，不开界面
"""
from __future__ import annotations

import argparse
import os
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from srobot import config, gait, legs, render
from srobot.log import get_logger
from srobot.sim import SimWorld

ROOT = os.path.dirname(os.path.abspath(__file__))
_log = get_logger("run")

# 主步态覆盖（--gait wave 时注入 GaitConfig.primary）。
# 不写进 configs/gait.yaml：那份配置同时是单元测试的夹具，改它会让
# “清故障后恢复四足”这类断言失效。这里做成显式运行时开关，回滚就是 --gait auto。
GAIT_PRIMARY = None


def load():
    rc = config.load(os.path.join(ROOT, "configs", "robot.yaml"))
    gc = config.load(os.path.join(ROOT, "configs", "gait.yaml"))
    if GAIT_PRIMARY:
        gc.setdefault("gait", {})["primary"] = GAIT_PRIMARY
    return legs.build_robot(rc), gait.GaitConfig.from_dict(gc)


def _resolve_models(cfg):
    """把 models/... 锚到项目根：从任何 CWD 启动都能找到模型（配置里写的是相对路径）。"""
    if not isinstance(cfg, dict):
        return cfg
    for key, value in list(cfg.items()):
        if isinstance(value, str) and value.replace("\\", "/").startswith("models/"):
            cfg[key] = os.path.join(ROOT, *value.replace("\\", "/").split("/"))
        elif isinstance(value, dict):
            _resolve_models(value)
    return cfg


def load_side_cfg(name: str) -> dict:
    """读 configs/<name>.yaml；文件不存在就返回空字典（老配置照样能跑）。"""
    path = os.path.join(ROOT, "configs", name + ".yaml")
    if not os.path.exists(path):
        return {}
    return _resolve_models(config.load(path) or {})


def _install_sigterm() -> None:
    """systemd stop 发 SIGTERM：转成 SystemExit，让 finally 里的 camera/servo/端口释放生效。"""
    def _bye(_signum, _frame):
        raise SystemExit(0)

    try:
        signal.signal(signal.SIGTERM, _bye)
    except (AttributeError, ValueError, OSError):
        pass            # Windows/非主线程：没这个语义就跳过


def apply_speech_flag(cfg: dict, force) -> dict:
    """--speech / --no-speech 覆盖配置文件里的 mic.enabled。"""
    if force is None:
        return cfg
    cfg = dict(cfg or {})
    mic = dict(cfg.get("mic") or {})
    mic["enabled"] = bool(force)
    cfg["mic"] = mic
    return cfg


def apply_plan_flag(cfg: dict, mode, backend) -> dict:
    """--plan-mode / --plan-backend 覆盖 plan.yaml。

    `--plan-mode off` 同时把 enabled 置 false，等价于一键回滚到纯规则；
    设为 shadow/enforce 则显式启用（配置文件默认仍为 enabled: false）。
    """
    cfg = dict(cfg or {})
    plan = dict(cfg.get("plan") or {})
    if mode is not None:
        plan["mode"] = str(mode)
        plan["enabled"] = str(mode) != "off"
    if backend is not None:
        plan["backend"] = str(backend)
    if plan:
        cfg["plan"] = plan
    return cfg


def env_report() -> None:
    """打印运行时环境与各可选后端的启用状态，方便排查“为什么没走真模型”。"""
    import platform

    print("运行环境")
    print("  Python %s (%s)" % (platform.python_version(), platform.system()))
    for mod, label in (("numpy", "数值计算"), ("PIL", "渲染"),
                       ("yaml", "YAML 配置"), ("onnxruntime", "检测推理"),
                       ("cv2", "USB 相机"), ("sherpa_onnx", "离线语音")):
        try:
            m = __import__(mod)
            ver = getattr(m, "__version__", "")
            print("  %-12s %-8s %s" % (mod, ver, "启用（%s）" % label))
        except Exception:
            print("  %-12s %-8s 未安装 → 该功能走降级实现" % (mod, "-"))
    print("  YAML 解析：%s" % ("PyYAML" if _has_yaml() else "内置极简解析"))


def _has_yaml() -> bool:
    try:
        import yaml  # noqa: F401

        return True
    except Exception:
        return False


def selftest() -> int:
    env_report()
    print()
    robot, cfg = load()
    L0 = robot.legs[0].eff_len(robot.legs[0].delta_nominal)
    print("整机：%d 腿 / %d 舵机　质量 %.1f kg" % (len(robot.legs), 2 * len(robot.legs), robot.mass))
    print("名义腿长 L0 = %.1f mm　站立半径 r0 = %.1f mm　站高 %.0f mm"
          % (L0 * 1000, robot.nominal_radius() * 1000, robot.stand_height * 1000))
    sp = robot.spring_spec(cfg.stride_max, robot.stand_height)
    print("步幅 %.0f mm 时足端扫过半径 %.1f..%.1f mm"
          % (cfg.stride_max * 1000,
             (robot.nominal_radius() - cfg.stride_max / 2) * 1000,
             (robot.nominal_radius() + cfg.stride_max / 2) * 1000))
    ok = True
    for label, faults in (("正常", ()), ("拆 1 条腿", ("L2",)),
                          ("同组拆 2 条腿", ("L1", "L3")),
                          ("异组拆 2 条腿", ("L1", "R3"))):
        robot, cfg = load()
        eng = gait.GaitEngine(robot, cfg)
        for f in faults:
            eng.set_fault(f, True)
        dt = 0.005
        zs, ms, slips = [], [], 0.0
        prev = {}
        prev_state = {}
        for _ in range(int(6.0 / dt)):
            eng.step(dt, gait.Command(vx=0.09))
            zs.append(eng.body_z)
            ms.append(eng.margin)
            for lid, rt in eng.legs.items():
                if rt.state == "stance" and prev_state.get(lid) == "stance" and lid in prev:
                    slips = max(slips, ((rt.foot[0] - prev[lid][0]) ** 2 +
                                        (rt.foot[1] - prev[lid][1]) ** 2) ** 0.5)
                prev[lid] = rt.foot
                prev_state[lid] = rt.state
        v = (eng.body[0] ** 2 + eng.body[1] ** 2) ** 0.5 / 6.0
        good = (min(ms) > cfg.min_margin) and (slips < 1e-6) and (v > 0.02)
        ok = ok and good
        print("  %-10s 模式=%-8s 速度 %.3f m/s  起伏 %.1f mm  最小裕度 %.1f mm  滑移 %.3f mm  %s"
              % (label, eng.mode, v, (max(zs) - min(zs)) * 1000, min(ms) * 1000,
                 slips * 1000, "通过" if good else "不通过"))
    print("自检", "通过" if ok else "存在不通过项")
    return 0 if ok else 1


SCRIPT = [
    (0.0, {"vx": 0.09, "vy": 0.0, "wz": 0.0}),
    (3.0, {"vx": 0.05, "vy": 0.0, "wz": 0.45}),
    (4.2, {"vx": 0.09, "vy": 0.0, "wz": 0.0}),
    (6.0, {"fault": "L2"}),
    (6.0, {"vx": 0.07}),
    (9.0, {"fault": "R3"}),
    (9.0, {"vx": 0.05}),
    (12.0, {"clear_faults": True}),
    (12.0, {"vx": 0.09}),
]


def record_gif(path: str, seconds: float, size=(760, 560), fps: float = 12.0):
    from PIL import Image
    robot, cfg = load()
    eng = gait.GaitEngine(robot, cfg)
    dt = 0.005
    step_per_frame = int(round((1.0 / fps) / dt))
    frames = []
    n_frames = int(seconds * fps)
    si = 0
    cur = {}                       # 脚本为空时下面 cur.get 不能未定义
    for fi in range(n_frames):
        t = fi / fps
        while si < len(SCRIPT) and SCRIPT[si][0] <= t:
            payload = SCRIPT[si][1]
            if "fault" in payload:
                eng.set_fault(payload["fault"], eng.mask.get(payload["fault"], True))
            elif "clear_faults" in payload:
                eng.clear_faults()
            else:
                cur = payload
            si += 1
        cmd = gait.Command(vx=cur.get("vx", 0.0), vy=cur.get("vy", 0.0), wz=cur.get("wz", 0.0))
        for _ in range(step_per_frame):
            eng.step(dt, cmd)
        img = render.render(eng, robot, size=size)
        frames.append(img.convert("P", palette=Image.ADAPTIVE, colors=128))
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    frames[0].save(path, save_all=True, append_images=frames[1:],
                   duration=int(1000 / fps), loop=0, optimize=True)
    print("已生成 %s（%d 帧，%d 秒）" % (path, len(frames), seconds))


def record_dual_gif(path: str, seconds: float = 12.0, fps: float = 10.0):
    """录制“仿真视角 + 机器人视角”双画面的演示：语音找物 → 靠近 → 停止。"""
    from PIL import Image, ImageDraw

    from srobot.hal.camera import SceneObject
    from srobot.render import font
    from srobot.sim import SimWorld

    robot, cfg = load()
    world = SimWorld(robot, cfg, size=(720, 530))
    world.objects = [SceneObject("bottle", "red", 1.05, 0.32),
                     SceneObject("bottle", "blue", 1.60, -0.42)]
    world.camera.objects = world.objects

    script = [(0.30, "去找红色的瓶子")]
    si = 0
    frames = []
    dt = 1.0 / fps
    for fi in range(int(seconds * fps)):
        t = fi * dt
        while si < len(script) and script[si][0] <= t:
            world.apply({"voice": script[si][1]})
            si += 1
        world._advance(dt)

        sim = render.render(world.eng, world.robot, size=(720, 530))
        cam = world._cam_view().resize((420, 280))
        canvas = Image.new("RGB", (1180, 620), (11, 18, 32))
        canvas.paste(sim, (10, 10))
        canvas.paste(cam, (745, 10))
        d = ImageDraw.Draw(canvas)
        f14, f16, f12 = font(14), font(16), font(12)
        x0 = 745
        y = 300
        tel = world.task.telemetry()
        rows = [("任务状态", tel["mode"]),
                ("语音回执", (world.last_reply or "—")[:22]),
                ("识别目标", ("；".join("%s %s %.1fm" % (t.cls_name, t.color,
                                                        t.distance or 0) for t in world.targets)) or "无"),
                ("步态", {"tetrapod": "交替四足", "wave": "波状", "protect": "保护"}.get(world.eng.mode, world.eng.mode)),
                ("支撑裕度", "%.1f mm" % (world.eng.margin * 1000))]
        for k, v in rows:
            d.text((x0, y), "%s：%s" % (k, v), font=f12, fill=(160, 180, 205))
            y += 22
        d.text((x0, y + 6), "语音：“去找红色的瓶子”", font=f14, fill=(120, 220, 160))
        d.text((14, 548), "仿真视角（绿=支撑多边形，红圈=重心，蓝=摆动腿，橙=支撑腿）",
               font=f12, fill=(140, 160, 184))
        frames.append(canvas.convert("P", palette=Image.ADAPTIVE, colors=128))

    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    frames[0].save(path, save_all=True, append_images=frames[1:],
                   duration=int(1000 / fps), loop=0, optimize=True)
    print("已生成 %s（%d 帧，%.0f 秒）" % (path, len(frames), seconds))


def main() -> int:
    from srobot.log import setup

    setup()
    _install_sigterm()
    ap = argparse.ArgumentParser(description="八足蜘蛛机器人仿真")
    ap.add_argument("--web", action="store_true", help="启动网页控制台")
    ap.add_argument("--port", type=int, default=8000)
    # 默认只绑本机：真机接舵机后，同网段任何人都能 POST /api/cmd 是重大风险（评审 P1-10）。
    ap.add_argument("--host", default="127.0.0.1",
                    help="监听地址（默认仅本机；局域网演示显式用 --host 0.0.0.0）")
    ap.add_argument("--token", default=None,
                    help="可选访问令牌：开启后 /api/* 与 MJPEG 需带 X-Auth-Token 或 ?token=")
    ap.add_argument("--gif", default=None, help="录制演示 GIF 到指定路径")
    ap.add_argument("--gif-dual", default=None, help="录制“仿真+机器人视角”双画面 GIF（语音找物）")
    ap.add_argument("--seconds", type=float, default=13.0)
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--gait", choices=("auto", "wave"), default=None,
                    help="主步态：auto=（默认）按裕度自动选，四足优先；"
                         "wave=强制波状（8 腿依次抬，支撑 6–7 足，扭矩需求约降 43%%）")
    ap.add_argument("--remote-port", type=int, default=None,
                    help="接收笔记本检测结果的 UDP 端口（降级链第一档）")
    ap.add_argument("--remote-host", default=os.environ.get("SROBOT_REMOTE_HOST", "127.0.0.1"),
                    help="远程 UDP 监听地址；默认仅回环，局域网需显式指定并配置 secret")
    ap.add_argument("--remote-secret", default=os.environ.get("SROBOT_REMOTE_SECRET", ""),
                    help="远程 UDP 的 HMAC 共享密钥（非回环监听必填）")
    ap.add_argument("--speech", dest="speech", action="store_true", default=None,
                    help="强制启用麦克风采集（覆盖 configs/speech.yaml 里的 mic.enabled）")
    ap.add_argument("--no-speech", dest="speech", action="store_false",
                    help="强制关闭麦克风，只走网页文字通道")
    ap.add_argument("--plan-mode", choices=("off", "shadow", "enforce"), default=None,
                    help="离线 NL→Plan：off=纯规则，shadow=只记录不执行，enforce=执行")
    ap.add_argument("--plan-backend", choices=("transformers", "llama_server"), default=None,
                    help="模型后端：开发机 transformers，Pi 用 llama_server")
    ap.add_argument("--display", action="store_true", default=None,
                    help="启用 I2C 状态屏（0.96 英寸 SSD1306）")
    ap.add_argument("--quiet-ip", action="store_true",
                    help="启动时不念自己的 IP（默认会念，方便没屏幕时找地址）")
    args = ap.parse_args()

    global GAIT_PRIMARY
    GAIT_PRIMARY = args.gait

    # 对局域网开放时必须显式提供强随机 token；否则失败关闭，不能只告警继续跑。
    if args.web and args.host not in ("127.0.0.1", "localhost", "::1"):
        if not args.token:
            print("[安全] 非回环监听但未设置 token，拒绝启动", flush=True)
            return 2
        if args.token == "change-me-before-use":
            print("[安全] token 仍是部署单元默认占位串，拒绝启动", flush=True)
            return 2
    if (args.remote_port and args.remote_host not in
            ("127.0.0.1", "localhost", "::1") and not args.remote_secret):
        print("[安全] 远程 UDP 非回环监听必须配置 --remote-secret，拒绝启动", flush=True)
        return 2

    if args.selftest:
        return selftest()
    if args.gif_dual:
        record_dual_gif(args.gif_dual, args.seconds)
        return 0
    if args.gif:
        record_gif(args.gif, args.seconds)
        return 0
    if args.web:
        from srobot import web
        from srobot.control.task import TaskConfig
        from srobot.hal.servo_bridge import make_servo_bridge

        robot, cfg = load()
        task_side = load_side_cfg("task")
        servo_cfg = load_side_cfg("servo")
        plan_side = apply_plan_flag(load_side_cfg("plan"), args.plan_mode, args.plan_backend)
        bridge = None
        if servo_cfg:
            try:
                bridge = make_servo_bridge(servo_cfg)   # 需 servo.enabled: true；无硬件自动用 MockBus
            except Exception as exc:
                # PCA9685 起不来时不能让整个控制台起不来：仿真仍然可看
                print("[舵机] 未接入：%s（仿真照常运行，不输出到真机）" % exc, flush=True)
        world = SimWorld(robot, cfg, remote_port=args.remote_port,
                         remote_host=args.remote_host,
                         remote_secret=args.remote_secret,
                         task_cfg=TaskConfig.from_dict(task_side) if task_side else None,
                         perception_cfg=load_side_cfg("perception"),
                         speech_cfg=apply_speech_flag(load_side_cfg("speech"), args.speech),
                         face_cfg=load_side_cfg("face"),
                         camera_cfg=load_side_cfg("camera"),
                         servo_bridge=bridge,
                         plan_cfg=plan_side)
        world.start()
        if world.plan_router.cfg.active:
            print("[计划] 已启用：mode=%s backend=%s（模型异步，不占 SimWorld.lock）"
                  % (world.plan_router.cfg.mode, world.plan_router.cfg.backend), flush=True)
        else:
            print("[计划] 未启用：纯规则模式（plan.enabled=false 或 --plan-mode off）", flush=True)
        httpd = web.serve_forever(world, args.host, args.port, token=args.token)
        print("控制台已启动： http://127.0.0.1:%d  （--host 0.0.0.0 时局域网可访问）" % args.port, flush=True)
        if args.remote_port:
            print("感知降级已启用：监听 UDP %s:%d（笔记本端跑 tools/remote_detector.py）"
                  % (args.remote_host, args.remote_port), flush=True)
        dcfg = load_side_cfg("display")
        if args.display is not None:
            dcfg = dict(dcfg or {})
            dcfg["enabled"] = bool(args.display)
        disp = None
        if (dcfg or {}).get("enabled"):
            from srobot.hal.display import make_display

            disp = make_display(world.state, dcfg)
            if disp is None:
                print("[状态屏] 没找到 I2C 总线（没装 smbus2？），已跳过", flush=True)
            else:
                disp.log("启动完成")
                disp.start()
                print("[状态屏] 已启用 %s" % disp.stats(), flush=True)

        if not args.quiet_ip:
            from srobot import netinfo

            msg = netinfo.announce(args.port)
            print("[联网] " + msg, flush=True)
            world.tts.say(msg)          # 有喇叭就念出来，没有就只留字幕
        print("按 Ctrl+C 退出", flush=True)
        try:
            while True:
                import time
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            if disp is not None:
                disp.stop()
            world.stop()
            try:
                httpd.shutdown()
            except Exception as exc:
                _log.warning("HTTP shutdown 失败：%s", exc)
            try:
                httpd.server_close()      # 释放监听端口（评审 M5；shutdown 不关 socket）
            except Exception as exc:
                _log.warning("HTTP server_close 失败（端口可能未释放）：%s", exc)
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
