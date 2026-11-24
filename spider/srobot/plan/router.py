# -*- coding: utf-8 -*-
"""PlanRouter：安全旁路 → 规则 → 模型（异步）→ 云端（可选）→ clarify。

硬约束（方案 §1.3/§1.4/§3）：
- 安全关键词与规则命中永不经过模型；
- 推理在 `ThreadPoolExecutor(max_workers=1)` 里跑，sim 线程只 submit/poll，
  `poll()` 不取 SimWorld.lock，超时 4 s 丢弃结果并回 clarify；
- 同一时刻只允许 1 个推理在途；熔断（窗口内失败 ≥ N）后模型自动停用；
- 模型输出必须过 schema + 项目限幅，非法一律 clarify，绝不“裁剪后执行”。
"""
from __future__ import annotations

import json
import re
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..speech.intent import ACTIONS as INTENT_ACTIONS
from ..speech.intent import COLORS, TARGETS, IntentParser, from_cloud
from .backend import BaseBackend, NullBackend, make_backend
from .runner import PlanRunner
from .schema import (PROJECT_LIMITS, PROJECT_ROOT, load_system_prompt,
                     parse_plan_json, validate_output, validate_project_plan)

DEFAULT_SAFETY = ["急停", "刹车", "立即停", "别动", "危险", "断电", "emergency"]
DEFAULT_EMERGENCY = ["急停", "刹车", "立即停", "危险", "断电", "emergency"]
STOP_WORDS = ("停下", "停止", "站住")

# 多动作切分：连接词/顿号只用于“判断是不是多步”，不用于逐段规则解析
# （逐段解析属事项一的规则分段改造，本阶段只做路由预判）。
_SEQ_CONNECTORS = ("先", "再", "然后", "接着", "最后", "随后", "之后", "并且", "同时")
_SEQ_SPLIT = re.compile("|".join(_SEQ_CONNECTORS) + r"|[，,、；;]")


def _plan_section(cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    c = cfg or {}
    return dict(c.get("plan") or c)


def _as_float(v: Any, default: float) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _as_int(v: Any, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


@dataclass
class PlanConfig:
    enabled: bool = False
    mode: str = "shadow"
    backend: str = "llama_server"
    base_model: str = ""
    adapter: str = ""
    server_url: str = "http://127.0.0.1:8080"
    system_prompt: str = "configs/plan_system_prompt.txt"
    timeout_s: float = 4.0
    max_new_tokens: int = 192
    temperature: float = 0.0
    max_input_chars: int = 200
    max_steps: int = 4
    max_step_s: float = 5.0
    min_interval_s: float = 2.0
    safety_bypass_keywords: List[str] = field(default_factory=lambda: list(DEFAULT_SAFETY))
    emergency_keywords: List[str] = field(default_factory=lambda: list(DEFAULT_EMERGENCY))
    speed_map: Dict[str, float] = field(
        default_factory=lambda: {"slow": 0.6, "normal": 1.0, "fast": 1.4})
    circuit_fail_threshold: int = 5
    circuit_window_s: float = 600.0
    telemetry: bool = True
    audit_log: str = "logs/plan_audit.jsonl"
    # ---- 工程手段（不涉及训练）----
    max_stale: int = 2          # 超时/急停后在途推理的“弃用名额”：占满才继续报 busy
    multi_action_route: bool = True   # 规则只吃到首动作时，改走模型
    cache_plans: bool = True    # 同文本已校验计划直接复用
    cache_size: int = 32
    filler_text: str = ""        # 推理超过 filler_delay_s 仍无结果时的填充语；空=不说
    filler_delay_s: float = 0.8
    warmup: bool = True          # 后端加载后做一次 1-token 预热
    cache_prompt: bool = True    # llama-server 前缀缓存（system prompt 固定）
    json_mode: bool = False      # llama-server 强制 JSON 对象（约束解码的轻量版）
    config_error: str = ""

    @property
    def active(self) -> bool:
        return bool(self.enabled) and self.mode in ("shadow", "enforce")

    @staticmethod
    def from_dict(d: Optional[Dict[str, Any]]) -> "PlanConfig":
        c = _plan_section(d)
        mode = str(c.get("mode") or "shadow").strip().lower()
        err = ""
        if mode not in ("off", "shadow", "enforce"):
            err = "mode 非法：%r，已按 off 处理" % mode
            mode = "off"
        c_ = PlanConfig(
            enabled=bool(c.get("enabled", False)),
            mode=mode,
            backend=str(c.get("backend") or "llama_server").strip().lower(),
            base_model=str(c.get("base_model") or ""),
            adapter=str(c.get("adapter") or ""),
            server_url=str(c.get("server_url") or "http://127.0.0.1:8080"),
            system_prompt=str(c.get("system_prompt") or "configs/plan_system_prompt.txt"),
            # 下限 0.5s：0/负数会让 router 在第一次 poll 就判超时并一路熔断
            timeout_s=max(0.5, _as_float(c.get("timeout_s"), 4.0)),
            max_new_tokens=_as_int(c.get("max_new_tokens"), 192),
            temperature=_as_float(c.get("temperature"), 0.0),
            max_input_chars=_as_int(c.get("max_input_chars"), 200),
            max_steps=_as_int(c.get("max_steps"), 4),
            max_step_s=_as_float(c.get("max_step_s"), 5.0),
            min_interval_s=_as_float(c.get("min_interval_s"), 2.0),
            circuit_fail_threshold=_as_int(c.get("circuit_fail_threshold"), 5),
            circuit_window_s=_as_float(c.get("circuit_window_s"), 600.0),
            telemetry=bool(c.get("telemetry", True)),
            audit_log=str(c.get("audit_log") or ""),
            max_stale=max(0, _as_int(c.get("max_stale"), 2)),
            multi_action_route=bool(c.get("multi_action_route", True)),
            cache_plans=bool(c.get("cache_plans", True)),
            cache_size=max(0, _as_int(c.get("cache_size"), 32)),
            filler_text=str(c.get("filler_text") or ""),
            filler_delay_s=max(0.0, _as_float(c.get("filler_delay_s"), 0.8)),
            warmup=bool(c.get("warmup", True)),
            cache_prompt=bool(c.get("cache_prompt", True)),
            json_mode=bool(c.get("json_mode", False)),
            config_error=err,
        )
        if isinstance(c.get("safety_bypass_keywords"), list):
            c_.safety_bypass_keywords = [str(x) for x in c["safety_bypass_keywords"]]
        if isinstance(c.get("emergency_keywords"), list):
            c_.emergency_keywords = [str(x) for x in c["emergency_keywords"]]
        if isinstance(c.get("speed_map"), dict):
            c_.speed_map = {str(k): _as_float(v, 1.0) for k, v in c["speed_map"].items()}
        return c_


@dataclass
class _Inflight:
    """一次在途推理的完整记录。

    超时/急停后这条记录会从“当前在途”移到 `_stale`：slot 立即释放，
    后续指令不再被判 busy；结果晚到时只记 `model_late`，绝不执行。
    """

    fut: Future
    text: str
    t0: float
    deadline: float
    gen: int = 0                 # 提交时的代际；与 PlanRouter._gen 不符即作废
    timed_out: bool = False
    dropped: bool = False
    reason: str = ""
    filler_said: bool = False
    late_counted: bool = False   # model_late 是否已计过（保证一次请求只计一次）


class PlanRouter:
    def __init__(self, cfg: Optional[Dict[str, Any]] = None,
                 backend: Optional[BaseBackend] = None,
                 runner: Optional[PlanRunner] = None) -> None:
        self._raw = _plan_section(cfg)
        self.cfg = PlanConfig.from_dict(cfg)
        # 必须与 SimWorld.plan_runner 共享同一个实例，否则模型计划会入队到
        # router 内部 runner，而 _advance() 推进的是世界持有的 runner（永不执行）。
        self.runner = runner if runner is not None else PlanRunner(cfg)
        self._parser = IntentParser()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="plan")
        self.backend: Optional[BaseBackend] = backend
        self._started = False
        self._stopped = False

        # 保护 _inflight/_stale 的读改写：_detach 可能来自 Web 线程（急停/复位），
        # _drain_stale 在 sim 线程；无锁时整体重绑会吞掉并发 append 的记录。
        self._lock = threading.RLock()
        self._inflight: Optional[_Inflight] = None
        self._stale: List[_Inflight] = []
        # 代际计数：每次提交/丢弃自增。poll 回填结果时若发现记录属于旧代际，
        # 说明“置空 _inflight → enqueue”的窗口期内发生过急停/新指令，结果必须丢弃。
        self._gen = 0
        self._last_submit = 0.0
        self._cache: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()

        self._fail_times: deque = deque()
        self._latencies: deque = deque(maxlen=50)
        self.circuit_open = False
        self.last_error = self.cfg.config_error
        self.last_source = "none"
        self.last_plan: Optional[Dict[str, Any]] = None
        self.last_reply = ""
        self.audit_errors = 0
        self.counters: Dict[str, int] = {
            "requests": 0, "rule_hit": 0, "cloud_used": 0, "model_requests": 0,
            "model_used": 0, "model_timeout": 0, "model_error": 0, "model_late": 0,
            "schema_fail": 0, "clarify": 0, "reject": 0, "safety_bypass": 0,
            "rate_limited": 0, "busy": 0, "exec_rejected": 0, "shadow_plans": 0,
            "multi_action": 0, "rule_truncated": 0, "cache_hit": 0, "filler": 0,
        }

    # ---------------------------------------------------------------- 生命周期
    def start(self) -> None:
        """非阻塞；默认 enabled=false 时完全不加载模型。"""
        if self._started or self._stopped or not self.cfg.active:
            return
        self._started = True
        if self.backend is not None:
            if not getattr(self.backend, "health", False):
                try:
                    self.backend.start()
                except Exception as exc:
                    self.last_error = "后端启动失败：%s" % exc
            return
        threading.Thread(target=self._load_backend, name="plan-backend",
                         daemon=True).start()

    def _load_backend(self) -> None:
        try:
            prompt = load_system_prompt(str(self._prompt_path()))
            self.backend = make_backend(self.cfg.__dict__, prompt)
            self.backend.start()
            if not self.backend.health:
                self.last_error = self.backend.last_error or "后端健康检查失败"
        except Exception as exc:
            self.backend = NullBackend("后端初始化失败：%s" % exc)
            self.last_error = str(exc)
            self._record_fail("backend: %s" % exc)

    def _prompt_path(self) -> Path:
        p = Path(self.cfg.system_prompt)
        return p if p.is_absolute() else (PROJECT_ROOT / p)

    def stop(self) -> None:
        self._stopped = True
        self._inflight = None
        self._stale = []
        self._cache.clear()
        self._executor.shutdown(wait=False, cancel_futures=True)
        if self.backend is not None:
            try:
                self.backend.stop()
            except Exception:
                pass

    def on_estop(self) -> None:
        """急停是独立链路：只丢弃在途模型结果，不影响 _set_estop 本身。"""
        self.drop_pending("estop")
        self.last_source = "safety"

    def drop_pending(self, reason: str = "") -> None:
        """丢弃在途推理并**立即释放 slot**（急停/复位时用）。

        旧实现只置标志位，`_pending` 要等 worker 自己跑完才清；这期间的
        下一条指令会被 `_model_gate` 当 busy 拒掉。现在移到 `_stale` 跟踪，
        结果晚到只记 `model_late`。

        代际自增放在最前面：即使此刻 `_inflight` 已被 `poll` 置空（结果正在
        校验/回填），这条结果也已作废，窗口期内的急停/新指令不会输给旧计划。
        """
        with self._lock:
            self._gen += 1
            rec = self._inflight
            if rec is None:
                return
            self._detach(rec, reason or "drop")

    # ---------------------------------------------------------------- 入口
    def handle_text(self, text: str, world) -> None:
        """sim 线程调用，必须快速返回：规则/安全同步处理，模型只 submit。"""
        text = str(text or "").strip()
        if not text:
            return
        self.counters["requests"] += 1
        low = text.lower()

        # 急停类安全词是独立安全链：不依赖 plan.enabled，也永不经过模型。
        # 非紧急安全词（如“别动”）仍交给规则解析，保持既有 stop 语义。
        if self._hit(low, self.cfg.emergency_keywords):
            self.counters["safety_bypass"] += 1
            self.last_source = "safety"
            self.runner.cancel("safety")
            self._safety_estop(world)
            return

        if not self.cfg.active:
            # 回滚语义：plan 关闭时非紧急指令与接入前一致（规则 → 云端 → unknown）
            self._rule_first(text, world, allow_cloud=True)
            return

        if self._hit(low, self.cfg.safety_bypass_keywords) or self._hit(low, STOP_WORDS):
            self.counters["safety_bypass"] += 1
            self.last_source = "safety"
            self.runner.cancel("safety")
            # 新指令要立即停：旧推理就算晚到也不能再入队执行
            self.drop_pending("superseded")
            self._rule_first(text, world, allow_cloud=False)
            self.last_source = "safety"
            return

        it = self._parser.parse(text)
        if it.action != "unknown":
            shadow_submitted = False
            if self._multi_action(text):
                self.counters["multi_action"] += 1
                if self.cfg.mode == "enforce":
                    # 多动作句是走模型的主力，同文本先查缓存，避免重复推理
                    if self._try_cached(text, world):
                        return
                    if self._model_gate(text, world)[0]:
                        # 多动作不进规则（规则只取最长一个动作，会丢步）
                        self._submit(text)
                        return
                # shadow 或模型不可用时保持旧行为：先跑规则首动作，同时记一笔
                self.counters["rule_truncated"] += 1
                if self.cfg.mode != "enforce" and self._model_gate(text, world)[0]:
                    self._submit(text)      # 影子：只记录，不执行
                    shadow_submitted = True
            if not shadow_submitted:
                # 规则动作会立即执行：先丢在途推理，旧计划晚到不得覆盖它
                self.drop_pending("superseded")
            self.counters["rule_hit"] += 1
            self.last_source = "rule"
            self.runner.cancel("rule")
            with world.lock:
                world.task.on_intent(it)
            return

        if self._try_cached(text, world):
            return

        ok, reason = self._model_gate(text, world)
        if ok:
            self._submit(text)
            return
        if reason in ("backend", "circuit") and self._cloud_fallback(text, world):
            return
        # 让用户能分清“系统忙”和“没听清”，不要一律回“没听清”
        if reason == "busy":
            self._clarify(world, "我还在执行上一条指令，请稍等再说")
        elif reason == "rate":
            self._clarify(world, "说得有点快，请慢一点再说")
        else:
            self._clarify(world, "没听清，请再说一遍")

    # ---------------------------------------------------------------- 多动作预判
    def _multi_action(self, text: str) -> bool:
        """判断“一句话里含多个动作”。

        只做路由预判（多动作→交给模型），**不**逐段调 IntentParser 拼计划；
        后者属于规则分段改造（事项一），本阶段不做。
        安全词/停止词在更早的分支已拦截，不会进这里。
        """
        if not self.cfg.multi_action_route:
            return False
        # 只去空白，保留逗号/顿号/分号：它们是切分多动作的唯一线索
        t = re.sub(r"\s+", "", str(text or "").lower())
        if not t:
            return False
        parts = [p for p in _SEQ_SPLIT.split(t) if p]
        if len(parts) < 2:
            return False
        hits = 0
        for p in parts:
            if any(a in p for _en, alts in INTENT_ACTIONS for a in alts):
                hits += 1
        return hits >= 2

    # ---------------------------------------------------------------- 规则/安全
    @staticmethod
    def _hit(low: str, words) -> bool:
        return any(str(w).lower() in low for w in words if str(w))

    def _safety_estop(self, world) -> None:
        task = getattr(world, "task", None)
        if bool(getattr(task, "estop", False)):
            self._say(world, "急停中，请先解除急停")
            return
        try:
            world._set_estop(True)      # task/eng/舵机回中 + 保持窗口，均由既有链路负责
        except Exception as exc:
            self.last_error = "safety_estop: %s" % exc
            self._say(world, "急停失败，请用硬件急停")

    def _rule_first(self, text: str, world, allow_cloud: bool) -> None:
        it = self._parser.parse(text)
        source = "rule" if it.action != "unknown" else ""
        if not source and allow_cloud and self._cloud_fallback(text, world):
            return
        if source:
            self.counters["rule_hit"] += 1
        else:
            self.counters["clarify"] += 1
            source = "clarify"
        self.last_source = source
        with world.lock:
            world.task.on_intent(it)

    def _cloud_fallback(self, text: str, world) -> bool:
        cloud = getattr(world, "cloud", None)
        try:
            if cloud is None or not cloud.llm_ready():
                return False
            obj = cloud.parse_intent(text, vocab={"target": list(TARGETS),
                                                  "color": list(COLORS)})
            if not obj:
                return False
            it = from_cloud(text, obj)
        except Exception as exc:
            self.last_error = "cloud: %s" % exc
            return False
        self.counters["cloud_used"] += 1
        self.last_source = "cloud"
        with world.lock:
            world.task.on_intent(it)
        return True

    # ---------------------------------------------------------------- 模型
    def _model_gate(self, text: str, world) -> Tuple[bool, str]:
        self._drain_stale()
        if self._stopped:
            return False, "stopped"
        if self.backend is None or not getattr(self.backend, "health", False):
            return False, "backend"
        if self.circuit_open:
            return False, "circuit"
        if self._inflight is not None:
            self.counters["busy"] += 1
            return False, "busy"
        if len(self._stale) >= max(1, int(self.cfg.max_stale)):
            # 放弃的在途任务堆满：不再接新活，避免队列无限堆积
            self.counters["busy"] += 1
            return False, "busy"
        if len(text) > self.cfg.max_input_chars:
            return False, "long"
        if not any(ch.isalnum() for ch in text):
            return False, "noise"
        task = getattr(world, "task", None)
        if bool(getattr(task, "estop", False)) or \
                str(getattr(task, "mode", "")).endswith("PROTECT") or \
                getattr(world, "health", "ok") == "failed":
            return False, "state"
        if self.runner.active:
            return False, "busy"
        now = time.time()
        if now - self._last_submit < self.cfg.min_interval_s:
            self.counters["rate_limited"] += 1
            return False, "rate"
        return True, ""

    def _submit(self, text: str) -> None:
        t0 = time.time()
        deadline = t0 + self.cfg.timeout_s
        with self._lock:
            self._gen += 1                          # 新指令开启新代际
            fut = self._executor.submit(self._infer, text, deadline)
            self._inflight = _Inflight(fut=fut, text=text, t0=t0,
                                       deadline=deadline, gen=self._gen)
        self._last_submit = t0
        self.counters["model_requests"] += 1
        self.last_source = "model_pending"

    def _infer(self, text: str, deadline: float) -> str:
        if self.backend is None:
            raise RuntimeError("模型后端不可用")
        # 排队（前面还有 stale 推理）耗掉的时间不再计入本次预算
        budget = max(0.2, deadline - time.time())
        return self.backend.infer(text, timeout=budget)

    def poll(self, world) -> None:
        """每次 _advance 调用；不取 SimWorld.lock，不做阻塞 I/O。

        超时只“放弃结果”，不再占着 `_pending`：记录移入 `_stale` 后 slot 立即可用，
        下一条指令不会再因“超时了但还没跑完”被判 busy。
        """
        self._drain_stale()
        rec = self._inflight
        if rec is None:
            return
        now = time.time()
        if not rec.fut.done():
            self._maybe_filler(rec, now, world)
            if rec.dropped:
                return          # 已急停/复位：不再因超时补一条 clarify
            if now > rec.deadline and not rec.timed_out:
                rec.timed_out = True
                self.counters["model_timeout"] += 1
                self._record_fail("timeout")
                self._clarify(world, "没听清，请再说一遍（模型超时）")
                self._detach(rec, "timeout")
            return

        with self._lock:
            if rec is self._inflight:
                self._inflight = None
        try:
            raw = rec.fut.result()
        except TimeoutError:
            if self._is_late(rec):
                self._mark_late(rec)
                return
            # 后端自己按 deadline 停了解码：与 router 超时同语义，不记成“模型不可用”
            self.counters["model_timeout"] += 1
            self._record_fail("timeout")
            self._clarify(world, "没听清，请再说一遍（模型超时）")
            return
        except Exception as exc:
            if self._is_late(rec):
                self._mark_late(rec)
                return
            self.counters["model_error"] += 1
            self._record_fail("infer: %s" % exc)
            self._clarify(world, "没听清，请再说一遍（模型不可用）")
            return

        latency = now - rec.t0
        self._latencies.append(latency)
        if self._is_late(rec):
            self._mark_late(rec)
            return

        obj = parse_plan_json(raw)
        if obj is None:
            self.counters["schema_fail"] += 1
            self._record_fail("bad_json")
            self._clarify(world, "没听清，请换一种说法")
            self._audit(raw, None, ["bad_json"], latency, False, text=rec.text)
            return

        errs = validate_output(obj)
        if not errs and obj.get("type") == "plan":
            errs = validate_project_plan(obj, self.cfg.max_steps)
        if errs:
            self.counters["schema_fail"] += 1
            self._record_fail("schema: %s" % errs[0])
            self._clarify(world, "这个计划我不能执行，请换一种说法")
            self._audit(raw, obj, errs, latency, False, text=rec.text)
            return

        typ = obj["type"]
        if typ == "clarify":
            self.counters["clarify"] += 1
            self.last_source = "clarify"
            self._say(world, "我没听清，请具体说：" + _safe_message(obj.get("message"), "请再说一次"))
            self._audit(raw, obj, [], latency, False, text=rec.text)
            return
        if typ == "reject":
            self.counters["reject"] += 1
            self.last_source = "reject"
            self._say(world, "这个我做不了：" + _safe_message(obj.get("message"), "做不到"))
            self._audit(raw, obj, [], latency, False, text=rec.text)
            return

        # typ == plan
        if self._is_late(rec):
            # 校验期间（slot 已清空、结果尚未回填）发生过急停/新指令：旧结果作废
            self._mark_late(rec)
            return
        self.counters["model_used"] += 1
        self.last_plan = _plan_summary(obj)
        if self.cfg.mode == "shadow":
            self.counters["shadow_plans"] += 1
            self.last_source = "model_shadow"
            self.last_plan["executable"] = not self.runner.precheck(obj, world)
            self._audit(raw, obj, [], latency, False, text=rec.text)
            return
        exec_errs = self.runner.enqueue(obj, world, t0=rec.t0)
        if exec_errs:
            self.counters["exec_rejected"] += 1
            self._record_fail("exec: %s" % exec_errs[0])
            self._clarify(world, "这个计划当前不能执行")
            self._audit(raw, obj, exec_errs, latency, False, text=rec.text)
            return
        self.last_source = "model"
        self._cache_put(rec.text, obj)
        self._audit(raw, obj, [], latency, True, text=rec.text)

    # ---------------------------------------------------------------- 在途回收
    def _detach(self, rec: _Inflight, reason: str) -> None:
        """把在途记录移出当前 slot（不取消线程，只放弃结果）。"""
        with self._lock:
            rec.dropped = True
            rec.reason = reason
            if rec is self._inflight:
                self._inflight = None
            if rec not in self._stale:
                self._stale.append(rec)

    def _drain_stale(self) -> None:
        """回收已完成的放弃任务：只记 model_late，结果一律不执行。"""
        with self._lock:
            if not self._stale:
                return
            keep: List[_Inflight] = []
            for rec in self._stale:
                if not rec.fut.done():
                    keep.append(rec)
                    continue
                if not rec.late_counted:
                    rec.late_counted = True
                    self.counters["model_late"] += 1
                try:
                    rec.fut.result()
                except BaseException:
                    pass
            self._stale = keep

    def _is_late(self, rec: "_Inflight") -> bool:
        """结果是否已作废：超时/急停丢弃，或记录属于被 supersede 的旧代际。"""
        return rec.timed_out or rec.dropped or rec.gen != self._gen

    def _mark_late(self, rec: "_Inflight") -> None:
        """记一次“晚到/作废”结果；先按同一对象从 _stale 摘除，保证只计一次。"""
        with self._lock:
            self._stale = [r for r in self._stale if r is not rec]
            if rec.late_counted:
                return
            rec.late_counted = True
            self.counters["model_late"] += 1

    def _maybe_filler(self, rec: _Inflight, now: float, world) -> None:
        """推理超过阈值仍无结果时补一句填充语（可配，空字符串=关闭）。"""
        if rec.filler_said or not self.cfg.filler_text:
            return
        if now - rec.t0 < self.cfg.filler_delay_s:
            return
        rec.filler_said = True
        self.counters["filler"] += 1
        self._say(world, self.cfg.filler_text)

    # ---------------------------------------------------------------- 结果缓存
    @staticmethod
    def _cache_key(text: str) -> str:
        return " ".join(str(text or "").lower().split())

    def _cache_get(self, text: str) -> Optional[Dict[str, Any]]:
        if not self.cfg.cache_plans or int(self.cfg.cache_size) <= 0:
            return None
        key = self._cache_key(text)
        obj = self._cache.get(key)
        if obj is not None:
            self._cache.move_to_end(key)
        return obj

    def _cache_put(self, text: str, obj: Dict[str, Any]) -> None:
        size = int(self.cfg.cache_size)
        if not self.cfg.cache_plans or not text or size <= 0:
            return              # cache_size: 0 = 关闭缓存（不再被 max(1, …) 抬成 1）
        key = self._cache_key(text)
        self._cache[key] = obj
        self._cache.move_to_end(key)
        while len(self._cache) > size:
            self._cache.popitem(last=False)

    def _try_cached(self, text: str, world) -> bool:
        """缓存命中后按 precheck 校验并执行；返回 True 表示本条已处理。

        淘汰判据是“计划在当前世界下不可执行”，不是“上一份还没跑完”：
        后者只是忙，条目保留，下次还能命中。
        """
        if self.cfg.mode != "enforce":
            return False
        cached = self._cache_get(text)
        if cached is None:
            return False
        if self.runner.precheck(cached, world):
            self._cache.pop(self._cache_key(text), None)
            return False
        if self.runner.enqueue(cached, world, t0=time.time()):
            # 合法但上一份还在跑：保留缓存，交给 _model_gate 按 busy 处理
            return False
        # 计划已入队：丢弃可能还在途的旧推理，避免晚到结果覆盖新计划
        self.drop_pending("superseded")
        self.counters["cache_hit"] += 1
        self.last_source = "cache"
        self.last_plan = _plan_summary(cached)
        self._audit("", cached, [], 0.0, True, text=text, cached=True)
        return True

    # ---------------------------------------------------------------- 辅助
    def _clarify(self, world, text: str) -> None:
        self.counters["clarify"] += 1
        self.last_source = "clarify"
        self._say(world, text)

    def _say(self, world, text: str) -> None:
        self.last_reply = text
        try:
            with world.lock:
                world.task.say(text)
        except Exception:
            pass

    def _record_fail(self, reason: str) -> None:
        self.last_error = reason
        now = time.time()
        self._fail_times.append(now)
        window = max(1.0, self.cfg.circuit_window_s)
        while self._fail_times and now - self._fail_times[0] > window:
            self._fail_times.popleft()
        if len(self._fail_times) >= max(1, self.cfg.circuit_fail_threshold):
            self.circuit_open = True
            self.last_error = reason + "；熔断已打开，回退纯规则"

    def _audit(self, raw: Any, obj: Optional[Dict[str, Any]], errs: List[str],
               latency: float, executed: bool, text: str = "",
               cached: bool = False) -> None:
        if not self.cfg.audit_log:
            return
        try:
            p = Path(self.cfg.audit_log)
            if not p.is_absolute():
                p = PROJECT_ROOT / p
            p.parent.mkdir(parents=True, exist_ok=True)
            rec = {"ts": round(time.time(), 3), "mode": self.cfg.mode,
                   "text": str(text or "")[:120], "latency_ms": round(latency * 1000, 1),
                   "raw_chars": len(raw) if isinstance(raw, str) else 0,
                   "type": (obj or {}).get("type") if isinstance(obj, dict) else None,
                   "errors": errs[:3], "executed": bool(executed),
                   "cached": bool(cached)}
            with p.open("a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            self.audit_errors += 1

    def telemetry(self) -> Dict[str, Any]:
        lat = sorted(self._latencies)
        p50 = lat[len(lat) // 2] if lat else 0.0
        p95 = lat[min(len(lat) - 1, int(len(lat) * 0.95))] if lat else 0.0
        st = dict(self.counters)
        st.update({
            "enabled": bool(self.cfg.enabled),
            "mode": self.cfg.mode,
            "active": self.cfg.active,
            "backend": self.cfg.backend,
            "health": bool(self.backend is not None
                           and getattr(self.backend, "health", False)),
            "circuit_open": self.circuit_open,
            "pending": self._inflight is not None,
            "stale": len(self._stale),
            "cache_size": len(self._cache),
            "last_source": self.last_source,
            "last_reply": self.last_reply,
            "last_plan": self.last_plan,
            "last_error": self.last_error,
            "last_tfa_ms": self.runner.last_tfa_ms,
            "last_ttc_ms": self.runner.last_ttc_ms,
            "latency_p50_ms": round(p50 * 1000, 1),
            "latency_p95_ms": round(p95 * 1000, 1),
            "estop_suggested": self.runner.stats["estop_suggested"],
            "plan_executed": self.runner.stats["plans_started"],
            "exec_fail": self.runner.stats["exec_fail"],
            "limits": dict(PROJECT_LIMITS),
            "runner": self.runner.telemetry(),
        })
        if self.backend is not None:
            try:
                st["backend_stats"] = self.backend.stats()
            except Exception:
                st["backend_stats"] = None
        return st


def _safe_message(msg: Any, fallback: str) -> str:
    """模型话术落进 TTS 前过滤：只留常用字/标点，截断 30 字。"""
    s = str(msg or "")
    out = []
    for ch in s:
        if ch in "\r\n\t`<>{}[]\\|$":
            out.append(" ")
        elif ch.isalnum() or ch in "，。！？、；：,.!?;:（）() “”\"'—-":
            out.append(ch)
    text = "".join(out).strip()
    text = " ".join(text.split())
    return text[:30] or fallback


def _plan_summary(plan: Dict[str, Any]) -> Dict[str, Any]:
    steps = plan.get("steps") or []
    return {"type": "plan", "ops": [s.get("op") for s in steps if isinstance(s, dict)],
            "n_steps": len(steps)}
