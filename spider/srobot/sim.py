# -*- coding: utf-8 -*-
"""仿真世界：把步态引擎、相机、感知、任务状态机、渲染与遥测串起来。

线程模型（与设计方案 3.2 节一致）：
    sim 线程：固定 dt 推进步态 → 定时取相机帧 → 感知 → 状态机 → 再推进
    web 线程：只读遥测、只写指令（加锁），绝不阻塞控制回路
"""
from __future__ import annotations

import io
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
from .perception import IoUTracker, MonocularRanger, PerceptionPipeline, Target
from .perception.detector import Detection
from .perception.router import RemoteTargetSource, TargetRouter
from .perception.detector import ColorBlobDetector, make_detector
from .speech.asr import TextAsr, make_asr
from .cloud.api import make_cloud
from .memory.people import PeopleMemory
from .perception.face import Face, FaceRecognizer, NullFaceDetector, make_face_detector
from .speech.mic import make_mic
from .speech.tts import make_tts  # noqa: F401  (兼容旧路径)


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

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()


class SimWorld:
    def __init__(self, robot: Robot, gcfg: GaitConfig, size=(760, 560),
                 task_cfg: Optional[TaskConfig] = None,
                 objects: Optional[List[SceneObject]] = None,
                 remote_port: Optional[int] = None,
                 perception_cfg: Optional[Dict] = None,
                 speech_cfg: Optional[Dict] = None,
                 face_cfg: Optional[Dict] = None,
                 face_detector=None,
                 camera_cfg: Optional[Dict] = None):
        self.robot = robot
        self.gcfg = gcfg
        self.size = size
        self.eng = GaitEngine(robot, gcfg)
        self.hub = FrameHub()
        self.hub_cam = FrameHub()
        self.lock = threading.RLock()
        self.joy = Command()
        self.running = False
        self.fps = 20.0
        self._thread: Optional[threading.Thread] = None
        self._frames = 0
        self._t0 = time.time()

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
        self.frame: Optional[Image.Image] = None
        self.targets: List[Target] = []

        # ---- 感知链路（带降级）----
        self.detector = make_detector((perception_cfg or {}).get("detector", {}))
        self.pipeline = PerceptionPipeline(
            detector=self.detector,
            tracker=IoUTracker(),
            ranger=MonocularRanger(self.cam_params.fy, img_h=self.cam_params.height),
            cx=self.cam_params.cx,
        )
        self.remote: Optional[RemoteTargetSource] = None
        if remote_port:
            try:
                self.remote = RemoteTargetSource(int(remote_port))
            except OSError:
                self.remote = None
        self.router = TargetRouter(lambda f: self.pipeline.process(f), remote=self.remote)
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
        self.last_reply = ""

    # ---------------------------------------------------------------- 内部
    def _pose(self):
        return (self.eng.body[0], self.eng.body[1], self.eng.body[2])

    def _perceive(self) -> None:
        self.frame = self.camera.render()
        self.targets = self.router.get(self.frame)
        if self.router.level == 3:
            self._dets = list(self.pipeline.last_dets)
        else:
            # 远程/ONNX 目标直接画框，字段对齐 Detection
            self._dets = [Detection(t.cls_name, t.conf, t.box, t.color) for t in self.targets]
        self._perceive_faces()

    def _face_frame(self):
        """人脸用的画面：配了 camera_index 就开第二颗相机，否则用主画面。

        打不开/读失败都自动退回主画面——不能因为多接一颗相机把功能弄没了。
        """
        idx = self._face_cap_idx
        if idx is None and not self._face_cam_src:
            return self.frame
        # CSI 路线：用 picamera2 单独开一颗（不能走 cv2）
        if self._face_cam_src == "csi":
            if self._face_cam is None:
                try:
                    from .hal.camera import CameraParams, CsiCamera

                    self._face_cam = CsiCamera(CameraParams(), int(idx or 1),
                                               af=bool(self.face_cfg.get("af", True)))
                except Exception:
                    self._face_cam_src = ""       # 永久退回主画面
                    return self.frame
            return self._face_cam.read()
        try:
            import cv2  # type: ignore

            if self._face_cap is None:
                cap = cv2.VideoCapture(int(idx))
                if not cap.isOpened():
                    self._face_cap_idx = None      # 永久退回，别每帧重试
                    return self.frame
                self._face_cap = cap
            ok, frame = self._face_cap.read()
            return frame if ok else self.frame
        except Exception:
            self._face_cap_idx = None
            return self.frame

    def _perceive_faces(self) -> None:
        """人脸检测限频（默认 1 Hz）：比找物慢没关系，认得人就够。

        任何异常都吞掉——人脸是加分项，不能因为它把主循环带崩。
        """
        if isinstance(self.face_det, NullFaceDetector) or self.frame is None:
            self.faces = []
            return
        now = time.time()
        interval = float(self.face_cfg.get("interval", 1.0))
        if now - self._face_t < interval:
            return
        self._face_t = now
        src = self._face_frame()
        if src is None:
            self.faces = []
            return
        try:
            import numpy as np  # type: ignore

            if hasattr(src, "convert"):                       # PIL（主画面）
                frame = np.array(src.convert("RGB"))[:, :, ::-1]
            else:                                            # 第二颗相机给的是 BGR
                frame = src
            faces = self.face_det.detect(frame) or []
            if self.recognizer is not None and faces:
                faces = self.recognizer.annotate(frame, faces)
            self._remember(faces)
            self.faces = faces
            self._maybe_greet(faces)
        except Exception:
            self.faces = []

    def _remember(self, faces: List[Face]) -> None:
        """把这次看到的每张带特征的脸交给记忆库：见过的更新，没见过的建档。"""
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
    def apply(self, payload: Dict) -> Dict:
        with self.lock:
            if "vx" in payload:
                self.joy.vx = float(payload["vx"])
            if "vy" in payload:
                self.joy.vy = float(payload["vy"])
            if "wz" in payload:
                self.joy.wz = float(payload["wz"])
            if payload.get("joy_stop"):
                self.joy = Command()
            if payload.get("estop") is True:
                self.task.set_estop(True)
                self.eng.set_estop(True)
                self.joy = Command()
            elif payload.get("estop") is False:
                self.task.set_estop(False)
                self.eng.set_estop(False)
            if "fault" in payload and payload["fault"]:
                lid = str(payload["fault"])
                cur = self.eng.mask.get(lid, True)
                self.eng.set_fault(lid, cur)
            if payload.get("clear_faults"):
                self.eng.clear_faults()
            if payload.get("reset") is True:
                self.eng = GaitEngine(self.robot, self.gcfg)
                self.task = TaskState(self.task.cfg, self.pipeline)
                self.joy = Command()
            if "voice" in payload:
                text = str(payload["voice"]).strip()
                if text:
                    self.asr.push(text)
            return {"ok": True, "estop": self.eng.estop}

    def state(self) -> Dict:
        with self.lock:
            tel = self.eng.telemetry()
            tel["fps"] = round(self._frames / max(1e-3, time.time() - self._t0), 1)
            tel["mask"] = dict(self.eng.mask)
            tel["task"] = self.task.telemetry()
            tel["targets"] = [t.as_dict() for t in self.targets]
            tel["reply"] = self.last_reply
            tel["cam"] = {"source": self.camera.name, "w": self.cam_params.width,
                          "h": self.cam_params.height}
            tel["perception"] = self.router.telemetry()
            tel["faces"] = [f.as_dict() for f in self.faces]
            tel["face"] = {"detector": self.face_det.name,
                           "recognizer": self.recognizer.stats() if self.recognizer else None,
                           "memory": self.memory.stats() if self.memory is not None else None}
            tel["speech"] = {"asr": self.asr.name,
                             "tts": self.tts.stats(),
                             "mic": self.mic.stats() if self.mic is not None else None,
                             "cloud": self.cloud.stats()}
            return tel

    # ---------------------------------------------------------------- 主循环
    def start(self) -> None:
        if self.mic is not None:
            if not self.mic.start():
                print("[语音] 采集环未启动：%s（整机照常运行，走文字通道）"
                      % (self.mic.error or "未知原因"), flush=True)
            else:
                print("[语音] 麦克风已接入：%s @ %d Hz，ASR=%s"
                      % (self.mic.device, self.mic.rate, self.asr.name), flush=True)
        self.running = True
        self._thread = threading.Thread(target=self._loop, name="sim", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.running = False
        if self.mic is not None:
            self.mic.stop()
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
        self.hub.close()
        self.hub_cam.close()

    def _advance(self, elapsed: float) -> None:
        """推进一个时间片：语音 → 感知（限频）→ 任务 → 步态。"""
        dt = 0.005
        with self.lock:
            self._acc = getattr(self, "_acc", 0.0) + elapsed
            self._perceive_acc = getattr(self, "_perceive_acc", 0.0) + elapsed

            text = self.asr.poll()
            if text:
                from .speech.intent import IntentParser, from_cloud

                # 先走规则解析（零延迟、离线可用）；规则认不出再问大模型。
                # 云端失败时 from_cloud 不会被调用，行为与以前完全一致。
                it = IntentParser().parse(text)
                if it.action == "unknown" and self.cloud.llm_ready():
                    obj = self.cloud.parse_intent(text)
                    if obj:
                        it = from_cloud(text, obj)
                reply = self.task.on_intent(it)
                # 去重：状态机也会把同一句推进 task.speech，下面那段还会再念一次。
                # 两条路共用一个 _last_spoken 标记，保证一句话只说一遍。
                if reply and reply != getattr(self, "_last_spoken", None):
                    self._last_spoken = reply
                    self.last_reply = reply
                    self.tts.say(reply)

            if self._perceive_acc >= 0.12:
                self._perceive_acc = 0.0
                self._perceive()
                if self.frame is not None:
                    self.hub_cam.publish(self._jpeg(self._cam_view()))

            n = 0
            while self._acc >= dt and n < 40:
                cmd = self.task.step(dt, self.joy, self.targets)
                if self.task.mode == Mode.DESCEND:
                    cmd = Command()
                self.eng.step(dt, cmd)
                self._acc -= dt
                n += 1

            # 状态机自己也会说话（“找到了”“没找到”），同步到遥测与 TTS
            if self.task.speech and self.task.speech[-1] != getattr(self, "_last_spoken", None):
                self._last_spoken = self.task.speech[-1]
                self.last_reply = self._last_spoken
                self.tts.say(self._last_spoken)

    def _loop(self) -> None:
        last = time.time()
        frame_dt = 1.0 / self.fps
        shot = 0.0
        while self.running:
            now = time.time()
            elapsed = min(now - last, 0.1)
            last = now
            self._advance(elapsed)
            shot += elapsed
            if shot >= frame_dt:
                shot = 0.0
                with self.lock:
                    img = render.render(self.eng, self.robot, size=self.size)
                self.hub.publish(self._jpeg(img))
                self._frames += 1
            else:
                time.sleep(0.002)
        self._t0 = time.time()
        self._frames = 0

    # ---------------------------------------------------------------- 画面
    @staticmethod
    def _jpeg(img: Image.Image, quality: int = 82) -> bytes:
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        return buf.getvalue()

    def _cam_view(self) -> Image.Image:
        img = (self.frame or Image.new("RGB", (self.cam_params.width, self.cam_params.height))).copy()
        img = render.overlay_detections(img, self._dets)
        return img
