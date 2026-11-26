# -*- coding: utf-8 -*-
"""仿真世界：把步态引擎、相机、感知、任务状态机、渲染与遥测串起来。

线程模型（与设计方案 3.2 节一致）：
    sim 线程：固定 dt 推进步态 → 定时取相机帧 → 感知 → 状态机 → 再推进
    web 线程：只读遥测、只写指令（加锁），绝不阻塞控制回路

2026-11 并发重构（评审 P0-9/P0-10）：
    锁只保护共享状态快照；相机取帧 / 感知推理 / 云端 HTTP / 记忆落盘 / JPEG 编码
    全部移到锁外。旧实现整个 _advance() 持锁做阻塞 I/O，一次云超时（8 s）会连带
    冻结 /api/state、/api/cmd（含急停）与状态屏回调。
"""
from __future__ import annotations

import io
import math
import threading
import time
from dataclasses import dataclass
from typing import Dict, List, Optional

from PIL import Image

from . import render
from .control.task import Mode, TaskConfig, TaskState
from .gait import Command, GaitConfig, GaitEngine
from .hal.camera import CameraParams, SceneObject, SyntheticCamera, UsbCamera, make_camera
from .legs import Robot
from .memory.people import PeopleMemory
from .perception import IoUTracker, MonocularRanger, PerceptionPipeline, Target
from .perception.detector import ColorBlobDetector, Detection, make_detector
from .perception.face import Face, FaceRecognizer, NullFaceDetector, make_face_detector
from .perception.router import RemoteTargetSource, TargetRouter
from .plan import PlanRouter, PlanRunner
from .speech.asr import TextAsr, make_asr
from .speech.mic import make_mic
from .speech.tts import make_tts  # noqa: F401  (兼容旧路径)
from .cloud.api import make_cloud

from .log import get_logger

try:  # 舵机桥是可选件：没接真机时传 None 即可
    from .hal.servo_bridge import ServoBridge  # noqa: F401
except Exception:  # pragma: no cover - 防御性
    ServoBridge = None  # type: ignore

_log = get_logger("sim")


class FrameHub:
    """最新一帧的发布/订阅，MJPEG 用它推流。"""

    def __init__(self):
        self._cond = threading.Condition()
        self._jpeg: Optional[bytes] = None
        self._seq = 0
        self._closed = False

    def publish(self, jpeg: bytes) -> None:
        with self._cond:
            self._jpeg = jpeg
            self._seq += 1
            self._cond.notify_all()

    def wait(self, last_seq: int, timeout: float = 1.0):
        with self._cond:
            if self._seq == last_seq and not self._closed:
                self._cond.wait(timeout)
            return self._seq, self._jpeg

    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()


class SimWorld:
    # 摇杆租约（deadman）：客户端在 payload 里带 ttl（秒）时启用——超过 ttl 没有
    # 新指令就强制清零。不带 ttl 的旧客户端保持“一次指令持续生效”的语义，
    # 因此网页/手柄可以自己选安全策略，而不破坏既有调用方。
    JOY_TTL_MAX = 10.0

    def __init__(self, robot: Robot, gcfg: GaitConfig, size=(760, 560),
                 task_cfg: Optional[TaskConfig] = None,
                 objects: Optional[List[SceneObject]] = None,
                 remote_port: Optional[int] = None,
                 remote_host: str = "127.0.0.1",
                 remote_secret: str = "",
                 perception_cfg: Optional[Dict] = None,
                 speech_cfg: Optional[Dict] = None,
                 face_cfg: Optional[Dict] = None,
                 face_detector=None,
                 camera_cfg: Optional[Dict] = None,
                 servo_bridge=None,
                 plan_cfg: Optional[Dict] = None):
        self.robot = robot
        self.gcfg = gcfg
        self.size = size
        self.eng = GaitEngine(robot, gcfg)
        self.hub = FrameHub()
        self.hub_cam = FrameHub()
        self.lock = threading.RLock()
        self.joy = Command()
        # 摇杆租约：joy_ttl==0 表示无租约（旧语义，指令持续生效）；
        # joy_ts 只在经 apply() 写入摇杆时打戳。
        self.joy_ts = 0.0
        self.joy_ttl = 0.0
        self.running = False
        self.fps = 20.0
        self._thread: Optional[threading.Thread] = None
        self._frames = 0
        self._t0 = time.time()

        # ---- 健康度与错误（评审 P0-10：死了必须看得出来）----
        self.health = "ok"              # ok / degraded / failed
        self.errors: List[str] = []
        self.render_errors = 0
        self.camera_misses = 0
        self.asr_error = ""
        self.servo = servo_bridge
        self._last_save = 0.0

        # ---- 场景与相机 ----
        self.objects = objects or [
            SceneObject("bottle", "red", 1.20, 0.45),
            SceneObject("bottle", "blue", 1.55, -0.35),
            SceneObject("box", "yellow", 2.10, 0.70, height=0.18, width=0.16),
        ]
        # 相机：synthetic（默认）/ usb / csi，由 configs/camera.yaml 决定。
        # 以前这里写死合成相机，导致"改 camera.source 就换真机"其实没生效。
        self.cam_params = CameraParams()
        cam_cfg = camera_cfg or {}
        self.cam_params = CameraParams.from_dict(cam_cfg) if cam_cfg else self.cam_params
        try:
            self.camera = make_camera(cam_cfg, self.objects, self._pose)
        except Exception:
            self.camera = SyntheticCamera(self.cam_params, self.objects, self._pose)
        requested = str(((cam_cfg or {}).get("camera") or (cam_cfg or {})).get(
            "source", "synthetic"))
        self.cam_fallback = str(getattr(self.camera, "name", "")) != requested
        self.frame: Optional[Image.Image] = None
        self.targets: List[Target] = []

        # ---- 感知链路（带降级）----
        self.detector = make_detector((perception_cfg or {}).get("detector", {}))
        self.pipeline = PerceptionPipeline(
            detector=self.detector,
            tracker=IoUTracker(),
            ranger=MonocularRanger(self.cam_params.fy, img_h=self.cam_params.height,
                                   fx=self.cam_params.fx),
            cx=self.cam_params.cx,
        )
        self.remote: Optional[RemoteTargetSource] = None
        if remote_port:
            try:
                self.remote = RemoteTargetSource(
                    int(remote_port), host=remote_host, secret=remote_secret)
            except (OSError, ValueError):
                self.remote = None
        # ONNX 后端时把 pipeline 作为 level-2 通道上报，否则遥测永远显示“本地颜色”
        onnx_fn = None
        if self.detector.__class__.__name__ == "OnnxDetector":
            onnx_fn = lambda f: self.pipeline.process(f)  # noqa: E731
        self.router = TargetRouter(lambda f: self.pipeline.process(f),
                                   remote=self.remote, onnx_fn=onnx_fn)
        self._dets = []

        # ---- 语音与任务 ----
        scfg = speech_cfg or {}
        self.cloud = make_cloud(scfg.get("cloud", {}))
        self.asr = make_asr(scfg.get("asr", {}), self.cloud)
        self.tts = make_tts(scfg.get("tts", {}))
        self.mic = make_mic(scfg.get("mic", {}), self.asr)
        self.speech_cfg = scfg

        # ---- 人脸（可选，缺 opencv 时检测器是 Null，不影响任何其他功能）----
        fcfg = face_cfg or {}
        self.face_cfg = fcfg
        self.face_det = face_detector or make_face_detector(fcfg)
        self.recognizer = FaceRecognizer(fcfg) if fcfg.get("enabled") else None
        self.faces: List[Face] = []
        self._face_t = 0.0
        self._greet_t = 0.0
        mcfg = dict(fcfg.get("memory") or {})
        if mcfg and mcfg.get("path"):
            mcfg.setdefault("match_threshold", float(fcfg.get("threshold", 0.62)))
        self._face_cap = None                 # 第二颗相机（可选，专供人脸）
        self._face_cap_idx = fcfg.get("camera_index")
        self._face_cam = None                 # CSI 相机实例（camera_source: csi 时用）
        self._face_cam_src = str(fcfg.get("camera_source") or "").lower()
        self.memory = PeopleMemory(**{k: v for k, v in mcfg.items()
                                      if k in ("path", "match_threshold", "merge_threshold",
                                               "max_people", "max_emb", "max_events",
                                               "save_thumb")}) if mcfg else None
        self._last_person = None
        self.task = TaskState(task_cfg or TaskConfig(), self.pipeline)
        # ---- 离线 NL→Plan（规则优先、模型兜底；默认 plan.enabled=false 完全不加载）----
        self.plan_runner = PlanRunner(plan_cfg)
        # 与 router 共享同一个 runner：模型计划入队后由 _advance() 推进
        self.plan_router = PlanRouter(plan_cfg, runner=self.plan_runner)
        self._margin_stopped = False
        # task.max_vx 与 gait.max_vx 都在限速：不一致时实际速度取更小值，启动时点名
        try:
            if abs(float(self.task.cfg.max_vx) - float(self.gcfg.max_vx)) > 1e-6:
                _log.warning("task.max_vx=%.3f 与 gait.max_vx=%.3f 不一致，实际速度取更小值",
                             float(self.task.cfg.max_vx), float(self.gcfg.max_vx))
        except (AttributeError, TypeError, ValueError):
            pass
        self.last_reply = ""
        # 急停保持时间来自 gait.yaml 的 safety.estop_ms（评审 M3：让该配置真正生效）
        if self.servo is not None and hasattr(self.servo, "estop_hold"):
            try:
                self.servo.estop_hold = float(self.gcfg.safety_estop_ms) / 1000.0
            except Exception:
                pass
        # 总线连续写失败时升级 health：桥自身只负责停发/关断，由这里汇总到遥测
        if self.servo is not None and hasattr(self.servo, "on_fault"):
            self.servo.on_fault = self._servo_fault
        # 倾角保护依赖 IMU 更新 eng.tilt_deg；当前没有 IMU 采样代码，该值恒为 0，
        # safety.max_tilt_deg 在真机上永远不会触发——必须在日志里说清楚，
        # 否则会误以为有一层“翻倒即急停”的保护。
        if self.servo is not None:
            _log.warning("倾角保护未接入：gait.tilt_deg 恒为 0（无 IMU 采样），"
                         "safety.max_tilt_deg=%.0f° 在真机不会触发",
                         float(getattr(self.gcfg, "safety_max_tilt_deg", 0.0)))

    # ---------------------------------------------------------------- 工具
    def _note_error(self, where: str, exc) -> None:
        msg = "%s: %s" % (where, exc)
        with self.lock:                      # 与 Web 线程读遥测互斥（评审第 3 节）
            self.errors.append(msg)
            del self.errors[:-20]
            if self.health == "ok":
                self.health = "degraded"
        _log.warning("%s", msg)

    def _set_estop(self, on: bool, center: bool = True) -> None:
        """急停单一入口：task / eng / 舵机三者同步（评审 P1-1 的单一真源）。

        内部加锁：既可能从 Web 线程（apply）进入，也可能从 sim 线程（安全联锁）进入。
        RLock 可重入，apply() 已在锁内时不会死锁。

        `center=False` 供 apply() 在退出临界区后统一回中：舵机 I2C 写入不进锁，
        否则总线卡死时会把 Web 线程（包括急停请求本身）一起拖住。
        """
        with self.lock:
            self.task.set_estop(bool(on))
            self.eng.set_estop(bool(on))
            if on:
                # 摇杆残余也必须清：语音/模型触发的急停（安全旁路）不经过
                # apply() 的清零分支，否则解除后会带着旧速度继续运动。
                self.joy = Command()
                self.joy_ts = 0.0
                self.joy_ttl = 0.0
        if on:
            # 模型计划/在途推理都让路；急停本身不依赖它们
            self.plan_runner.cancel("estop")
            self.plan_router.on_estop()
        if center and on:
            self._center_servo()

    def _center_servo(self) -> None:
        """所有舵机回中位（安全位）；失败只记错误，不影响急停本身。"""
        if self.servo is None:
            return
        try:
            self.servo.center()
        except Exception as exc:
            self._note_error("servo_estop", exc)

    def _servo_fault(self, msg: str) -> None:
        """舵机桥连续写失败（已主动停发）：升级 health，让遥测/网页能看出来。"""
        self._note_error("servo_fault", msg)

    def _pose(self):
        return (self.eng.body[0], self.eng.body[1], self.eng.body[2])

    # ---------------------------------------------------------------- 感知
    def _read_frame(self):
        """统一取帧：任何相机异常/空帧都退回上一帧，绝不杀主循环。"""
        try:
            img = self.camera.read()
        except Exception as exc:
            self._note_error("camera.read", exc)
            return self.frame
        if img is None:
            self.camera_misses += 1
            return self.frame
        return img

    def _perceive(self) -> None:
        frame = self._read_frame()
        if frame is None:
            return
        try:
            targets = self.router.get(frame)
        except Exception as exc:
            self._note_error("router", exc)
            targets = []
        if self.router.level == 3:
            dets = list(self.pipeline.last_dets)
        else:
            # 远程/ONNX 目标直接画框，字段对齐 Detection
            dets = [Detection(t.cls_name, t.conf, t.box, t.color) for t in targets]
        faces = self._face_pass(frame)
        with self.lock:
            self.frame = frame
            self.targets = targets
            self._dets = dets
            self.faces = faces
        try:
            self.hub_cam.publish(self._jpeg(self._cam_view(frame, dets)))
        except Exception as exc:
            self._note_error("cam_publish", exc)

    def _face_frame(self, base_frame):
        """人脸用的画面：配了 camera_index 就开第二颗相机，否则用主画面。

        2026-11 修复（P0-7）：整个函数（含 CSI read）包在 try 里，读失败退回主画面。
        """
        try:
            idx = self._face_cap_idx
            if idx is None and not self._face_cam_src:
                return base_frame
            # CSI 路线：用 picamera2 单独开一颗（不能走 cv2）
            if self._face_cam_src == "csi":
                if self._face_cam is None:
                    from .hal.camera import CameraParams, CsiCamera

                    self._face_cam = CsiCamera(CameraParams(), int(idx or 1),
                                               af=bool(self.face_cfg.get("af", True)))
                return self._face_cam.read()
            import cv2  # type: ignore

            if self._face_cap is None:
                cap = cv2.VideoCapture(int(idx))
                if not cap.isOpened():
                    self._face_cap_idx = None      # 永久退回，别每帧重试
                    return base_frame
                self._face_cap = cap
            ok, frame = self._face_cap.read()
            return frame if ok else base_frame
        except Exception as exc:
            self._note_error("face_frame", exc)
            self._face_cam = None
            self._face_cam_src = ""                # 永久退回主画面
            return base_frame

    def _face_pass(self, frame) -> List[Face]:
        """人脸检测限频（默认 1 Hz），任何异常都吞掉——人脸是加分项，不能带崩主循环。"""
        if isinstance(self.face_det, NullFaceDetector) or frame is None:
            return []
        now = time.time()
        interval = float(self.face_cfg.get("interval", 1.0))
        if now - self._face_t < interval:
            return self.faces
        self._face_t = now
        src = self._face_frame(frame)
        if src is None:
            return []
        try:
            import numpy as np  # type: ignore

            if hasattr(src, "convert"):                       # PIL（主画面）
                arr = np.array(src.convert("RGB"))[:, :, ::-1]
            else:                                            # 第二颗相机给的是 BGR
                arr = src
            faces = self.face_det.detect(arr) or []
            if self.recognizer is not None and faces:
                faces = self.recognizer.annotate(arr, faces)
            self._remember(faces)
            self._maybe_greet(faces)
            return faces
        except Exception as exc:
            self._note_error("faces", exc)
            return []

    # 兼容旧调用名
    def _perceive_faces(self) -> None:
        self.faces = self._face_pass(self.frame)

    def _remember(self, faces: List[Face]) -> None:
        """把这次看到的每张带特征的脸交给记忆库：见过的更新，没见过的建档。

        落盘改为「脏标记 + 10 s 节流」：旧实现每秒整份 JSON 落盘一次，
        树莓派上等于持续写 SD 卡（评审 P1-1 附带项）。
        """
        if self.memory is None:
            return
        try:
            for f in faces:
                if not f.emb:
                    continue
                person, is_new, sim = self.memory.observe(f.emb)
                f.name = person.name or person.label()
                f.dist = sim
                self._last_person = (person, is_new)
            if any(f.emb for f in faces):
                now = time.time()
                if now - self._last_save >= 10.0:
                    self._last_save = now
                    self.memory.save()
        except Exception as exc:
            if self.memory is not None:
                self.memory.error = "记忆写入失败: %s" % exc

    def _maybe_greet(self, faces: List[Face]) -> None:
        if not faces or not bool(self.face_cfg.get("greet", True)):
            return
        if self.task.mode is not Mode.IDLE:
            return
        now = time.time()
        if now - self._greet_t < float(self.face_cfg.get("greet_cooldown", 20.0)):
            return
        self._greet_t = now
        if self.memory is not None and self._last_person is not None:
            person, is_new = self._last_person
            self.tts.say(self.memory.greeting_for(person, is_new))
        else:
            who = next((f.name for f in faces if f.name), "")
            self.tts.say("你好%s，我是小蜘蛛" % (" " + who if who else ""))

    # ---------------------------------------------------------------- 指令
    @staticmethod
    def _finite(value, name: str) -> float:
        """控制指令必须是有限值：nan/inf/字符串直接拒绝（评审 P1-11）。"""
        try:
            x = float(value)
        except (TypeError, ValueError):
            # 统一成 ValueError，Web 层才能稳定回 400 而不是 500
            raise ValueError("%s 非法（不是数字）：%r" % (name, value))
        if not math.isfinite(x):
            raise ValueError("%s 非法（非有限值）：%r" % (name, value))
        return max(-1.0, min(1.0, x))

    def apply(self, payload: Dict) -> Dict:
        center_now = False
        try:
            with self.lock:
                # 手柄/网页的一次性动作：request 是旧协议字段（gamepad 已经在发），
                # 归一成下面的 estop/clear_faults/reset，否则真机上按键没有任何反应。
                req = str(payload.get("request") or "").strip().lower()
                if req in ("clear_estop", "clear_faults", "reset"):
                    payload = dict(payload)
                    key = "estop" if req == "clear_estop" else req
                    if payload.get(key) is None:
                        payload[key] = False if req == "clear_estop" else True
                # 可选租约：带 ttl 的客户端（网页/手柄）启用 deadman；
                # 不带则保持旧语义，避免破坏脚本/回归测试。
                if "ttl" in payload:
                    try:
                        self.joy_ttl = max(0.0, min(self.JOY_TTL_MAX, float(payload["ttl"])))
                    except (TypeError, ValueError):
                        self.joy_ttl = 0.0
                if "vx" in payload:
                    self.joy.vx = self._finite(payload["vx"], "vx")
                    self.joy_ts = time.time()
                if "vy" in payload:
                    self.joy.vy = self._finite(payload["vy"], "vy")
                    self.joy_ts = time.time()
                if "wz" in payload:
                    self.joy.wz = self._finite(payload["wz"], "wz")
                    self.joy_ts = time.time()
                if payload.get("joy_stop"):
                    self.joy = Command()
                    self.joy_ts = 0.0
                    self.joy_ttl = 0.0
                if payload.get("estop") is True:
                    self._set_estop(True, center=False)
                    center_now = True
                    self.joy = Command()
                    self.joy_ts = 0.0
                    self.joy_ttl = 0.0
                elif payload.get("estop") is False:
                    self._set_estop(False, center=False)
                if "fault" in payload and payload["fault"]:
                    lid = str(payload["fault"])
                    if lid not in self.robot.leg_ids:
                        raise ValueError("未知腿 ID: %r" % (lid,))
                    cur = self.eng.mask.get(lid, True)
                    self.eng.set_fault(lid, cur)
                if payload.get("clear_faults"):
                    self.eng.clear_faults()
                if payload.get("reset") is True:
                    # 复位不解除急停：旧实现重建引擎时丢了急停状态，等于静默解急停
                    estop = bool(self.eng.estop or self.task.estop)
                    self.eng = GaitEngine(self.robot, self.gcfg)
                    self.task = TaskState(self.task.cfg, self.pipeline)
                    self.joy = Command()
                    self.plan_runner.cancel("reset")
                    self.plan_router.drop_pending("reset")
                    if estop:
                        self._set_estop(True, center=False)
                        center_now = True
                if "voice" in payload:
                    text = str(payload["voice"]).strip()
                    if text:
                        self.asr.push(text)
                estop = bool(self.eng.estop)
        finally:
            if center_now:
                # 锁外做 I2C（急停请求不被总线拖住）；放 finally 里，
                # 同一请求后续字段校验抛错（如未知腿 ID）也不能吞掉回中。
                self._center_servo()
        with self.lock:
            health = self.health      # 回中失败会把 health 置 degraded，这里取最新值
        return {"ok": True, "estop": estop, "health": health}

    def state(self, redact_faces: bool = False, redact_sensitive: bool = False) -> Dict:
        with self.lock:
            tel = self.eng.telemetry()
            tel["fps"] = round(self._frames / max(1e-3, time.time() - self._t0), 1)
            tel["mask"] = dict(self.eng.mask)
            tel["task"] = self.task.telemetry()
            tel["targets"] = [t.as_dict() for t in self.targets]
            tel["reply"] = self.last_reply
            tel["cam"] = {"source": self.camera.name, "w": self.cam_params.width,
                          "h": self.cam_params.height,
                          "fallback": bool(self.cam_fallback),
                          "misses": self.camera_misses}
            tel["perception"] = self.router.telemetry()
            # HTTP 遥测按最小必要披露；本地测试/内部调用保留完整结构。
            if redact_faces:
                tel["faces"] = [{"box": list(f.box), "score": round(float(f.score), 3)}
                                for f in self.faces]
            else:
                tel["faces"] = [f.as_dict() for f in self.faces]
            tel["face"] = {"detector": self.face_det.name,
                           "recognizer": self.recognizer.stats() if self.recognizer else None,
                           "memory": self.memory.stats() if self.memory is not None else None}
            tel["speech"] = {"asr": self.asr.name,
                             "asr_error": self.asr_error,
                             "tts": self.tts.stats(),
                             "mic": self.mic.stats() if self.mic is not None else None,
                             "cloud": self.cloud.stats()}
            tel["health"] = self.health
            tel["margin_stopped"] = self._margin_stopped
            if redact_sensitive:
                tel["errors"] = ["internal error"] if self.errors else []
            else:
                tel["errors"] = list(self.errors[-5:])
            tel["servo"] = self.servo.stats() if self.servo is not None else None
            tel["plan"] = self.plan_router.telemetry()
            return tel

    # ---------------------------------------------------------------- 主循环
    def start(self) -> None:
        """启动 sim 线程（幂等：重复调用不会建出第二条控制回路）。"""
        if self.running or (self._thread is not None and self._thread.is_alive()):
            return
        if self.mic is not None:
            if not self.mic.start():
                print("[语音] 采集环未启动：%s（整机照常运行，走文字通道）"
                      % (self.mic.error or "未知原因"), flush=True)
            else:
                print("[语音] 麦克风已接入：%s @ %d Hz，ASR=%s"
                      % (self.mic.device, self.mic.rate, self.asr.name), flush=True)
        # 2026-11 修复（P0-3）：无论采集环是否起来都初始化 ASR 后端；
        # 旧实现全仓库从不调用 asr.start()，sherpa 语音识别恒为空。
        try:
            self.asr.start()
        except Exception as exc:
            self.asr_error = str(exc)
            self._note_error("asr.start", exc)
            print("[语音] ASR 启动失败，退回文字通道：%s" % exc, flush=True)
        self.plan_router.start()          # 默认 enabled=false：直接返回，不加载模型
        self._t0 = time.time()
        self._frames = 0
        self.running = True
        self._thread = threading.Thread(target=self._loop, name="sim", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """停止并释放线程/相机/远程/UDP/TTS/推流（旧实现只置标志位）。"""
        self.running = False
        for fn in ("stop",):
            for obj in (self.mic, self.tts):
                if obj is not None and hasattr(obj, fn):
                    try:
                        getattr(obj, fn)()
                    except Exception:
                        pass
        if hasattr(self.asr, "stop"):
            try:
                self.asr.stop()
            except Exception:
                pass
        if self._face_cam is not None:
            try:
                self._face_cam.close()
            except Exception:
                pass
            self._face_cam = None
        if self._face_cap is not None:
            try:
                self._face_cap.release()
            except Exception:
                pass
            self._face_cap = None
        if self.remote is not None:
            try:
                self.remote.close()
            except Exception:
                pass
            self.remote = None
        try:
            self.camera.close()
        except Exception:
            pass
        self.hub.close()
        self.hub_cam.close()
        th = self._thread
        self._thread = None
        if th is not None and th.is_alive():
            th.join(timeout=2.0)
        self.plan_router.stop()
        # 先等控制线程退出再关总线：避免 deinit 与正在进行的 set_pulse 抢 I2C
        bus = getattr(self.servo, "bus", None)
        if bus is not None and hasattr(bus, "close"):
            try:
                bus.close()
            except Exception:
                pass

    def _advance(self, elapsed: float) -> None:
        """推进一个时间片：语音 → 感知（限频）→ 任务 → 步态。

        锁只保护共享状态；相机/推理/云 HTTP/落盘/JPEG 在锁外。
        """
        dt = 0.005
        # ---- 语音：安全旁路 → 规则 → 模型（异步）→ 云端；模型在 sim 线程外跑 ----
        text = self.asr.poll()
        if text:
            self.plan_router.handle_text(text, self)
        self.plan_router.poll(self)

        # ---- 感知（限频，锁外）----
        self._perceive_acc = getattr(self, "_perceive_acc", 0.0) + elapsed
        if self._perceive_acc >= 0.12:
            self._perceive_acc = 0.0
            self._perceive()

        # ---- 任务 + 步态（锁内，只做短时计算）----
        with self.lock:
            # 摇杆租约到期：客户端带过 ttl 且超过 ttl 没有续租 → 停车。
            # 无租约（joy_ttl==0，旧客户端/脚本直接注入）不受影响。
            if (self.joy_ttl and self.joy_ts
                    and time.time() - self.joy_ts > self.joy_ttl):
                self.joy = Command()
                self.joy_ts = 0.0
                self.joy_ttl = 0.0
            self._acc = getattr(self, "_acc", 0.0) + elapsed
            n = 0
            plan_estop = False
            while self._acc >= dt and n < 40:
                # 计划计时执行优先；返回 None 时交回任务状态机（含摇杆优先）
                pcmd = (self.plan_runner.step(dt, self)
                        if self.plan_runner.active else None)
                if pcmd is not None:
                    cmd = pcmd
                else:
                    cmd = self.task.step(dt, self.joy, self.targets)
                if self.task.mode == Mode.DESCEND:
                    cmd = Command()
                self.eng.step(dt, cmd)
                if self.plan_runner.take_estop():
                    plan_estop = True
                self._acc -= dt
                n += 1
            new_speech = self.task.pop_new_speech()
            safety = self.eng.safety_check()
        # 模型 estop 只是另一个触发源：锁外统一走 _set_estop（含回中/保持窗口）
        if plan_estop:
            self._set_estop(True)
        # 舵机总线 I2C 写入也在锁外（评审第 3 节自查补充）：按本时间片推进的仿真步数
        # 一次性交给舵机桥抽稀，既保 50 Hz 又不把总线 I/O 塞进 Web 线程等待的临界区。
        if self.servo is not None:
            try:
                self.servo.apply(self.eng, dt * n)
            except Exception as exc:
                self._note_error("servo", exc)

        # ---- 安全联锁 / 语音回执（锁内只做状态快照；I2C/语音在锁外）----
        if safety == "tilt":
            self._set_estop(True)
            self._note_error("safety", "tilt %.1f° 超过上限，已急停" % self.eng.tilt_deg)
        elif safety == "margin_stop":
            # 步态层已经停车（gait.step），这里只把降级状态显式暴露给遥测
            with self.lock:
                was = self._margin_stopped
                self._margin_stopped = True
                if self.health == "ok":
                    self.health = "degraded"
            if not was:                   # 只记一次，避免 errors 被刷满
                self._note_error("safety", "支撑裕度低于 stop_margin，步态已自动停车")
        elif safety == "margin_low":
            with self.lock:               # 读-判-写同锁：Web 线程也会改 health
                if self.health == "ok":
                    self.health = "degraded"
        if safety != "margin_stop":
            with self.lock:               # state() 在锁内读该字段，写也必须成对出现
                if self._margin_stopped:
                    self._margin_stopped = False
        for line in new_speech:
            if line:
                self.last_reply = line
                self.tts.say(line)

    def _loop(self) -> None:
        last = time.time()
        frame_dt = 1.0 / self.fps
        shot = 0.0
        try:
            while self.running:
                now = time.time()
                elapsed = now - last
                last = now
                if elapsed > 0.5:              # 长时间卡顿：跳帧，而不是补几百步
                    elapsed = 0.0
                    self._acc = 0.0
                try:
                    self._advance(elapsed)
                except Exception as exc:          # 异常不许杀死控制回路
                    self._note_error("advance", exc)
                shot += elapsed
                if shot >= frame_dt:
                    shot = 0.0
                    # 渲染移出锁（评审第 3 节）：eng 只有 sim 线程写，渲染只读；
                    # 锁只保护 Web 线程读取的共享字段，5 ms 渲染不再阻塞 /api/state。
                    try:
                        img = render.render(self.eng, self.robot, size=self.size)
                        self.render_errors = 0
                    except Exception as exc:
                        self.render_errors += 1
                        self._note_error("render", exc)
                        img = self._render_error_image()
                    try:
                        self.hub.publish(self._jpeg(img))
                        self._frames += 1
                    except Exception as exc:
                        self._note_error("publish", exc)
                else:
                    time.sleep(0.002)
        except Exception as exc:                  # 兜底：线程异常要留痕
            self._note_error("loop", exc)
            with self.lock:                       # 与 state()/_note_error 的锁内读写成对
                self.health = "failed"            # 覆盖 _note_error 写的 degraded
        finally:
            self.running = False

    def _render_error_image(self) -> Image.Image:
        img = Image.new("RGB", self.size, (16, 22, 34))
        try:
            from PIL import ImageDraw

            ImageDraw.Draw(img).text((20, 20), "RENDER ERROR (see /api/state)",
                                     fill=(230, 120, 90))
        except Exception:
            pass
        return img

    # ---------------------------------------------------------------- 画面
    @staticmethod
    def _jpeg(img: Image.Image, quality: int = 82) -> bytes:
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        return buf.getvalue()

    def _cam_view(self, frame=None, dets=None) -> Image.Image:
        base = frame if frame is not None else self.frame
        if base is None:
            base = Image.new("RGB", (self.cam_params.width, self.cam_params.height))
        img = base.copy()
        return render.overlay_detections(img, dets if dets is not None else self._dets)
