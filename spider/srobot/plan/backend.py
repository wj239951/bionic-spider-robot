# -*- coding: utf-8 -*-
"""模型后端：开发机 Transformers+LoRA / Pi llama-server（GGUF）。

设计取舍：
- 模块顶层不 import torch/transformers/peft —— 只在 `start()` 里按需导入，
  项目默认（plan.enabled=false）和 Pi 侧（走 llama-server）都不需要这些包；
- `infer()` 只负责“把文本变成字符串”，超时/异步/熔断由 router 统一处理；
- 后端崩溃只会把 health 置 False，绝不让异常冒泡进 sim 主循环。
"""
from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional


class _DeadlineCriteria:
    """transformers 的“按墙钟截止”停止条件。

    超时语义必须真实存在：旧实现把 `timeout` 参数收下就丢了，generate 会一直跑到
    192 token；router 那边只能弃结果，worker 仍占着单线程 executor。
    这里不改模型、不改权重，只控制解码何时停。
    """

    def __init__(self, deadline: float) -> None:
        self.deadline = deadline
        self.hit = False

    def __call__(self, input_ids, scores, **kwargs) -> bool:  # noqa: ANN001
        if time.monotonic() >= self.deadline:
            self.hit = True
            return True
        return False


class BaseBackend:
    name = "none"
    health = False

    def __init__(self) -> None:
        self.last_error = ""
        self.calls = 0
        self.infer_ms = 0.0
        self.warmup_ms = 0.0
        self.warmup_ok: Optional[bool] = None
        self._t0 = 0.0

    def start(self) -> None:  # pragma: no cover - 由子类实现
        raise NotImplementedError

    def stop(self) -> None:
        pass

    def infer(self, text: str, timeout: float = 4.0) -> str:  # pragma: no cover
        raise NotImplementedError

    def stats(self) -> Dict[str, Any]:
        return {"backend": self.name, "health": bool(self.health),
                "calls": self.calls, "last_ms": round(self.infer_ms, 1),
                "warmup_ms": round(self.warmup_ms, 1),
                "warmup_ok": self.warmup_ok,
                "last_error": self.last_error}


class NullBackend(BaseBackend):
    """未配置/配置非法：永远不可用，router 直接回 clarify。"""

    name = "none"

    def __init__(self, reason: str = "未配置模型后端") -> None:
        super().__init__()
        self.last_error = reason

    def start(self) -> None:
        self.health = False

    def infer(self, text: str, timeout: float = 4.0) -> str:
        raise RuntimeError(self.last_error or "模型后端不可用")


class TransformersBackend(BaseBackend):
    """开发机路径：Qwen3-0.6B + PEFT LoRA，bf16（有 CUDA）/fp32（CPU）。"""

    name = "transformers"

    def __init__(self, base_model: str, adapter: str, system_prompt: str,
                 max_new_tokens: int = 192, temperature: float = 0.0,
                 warmup: bool = True) -> None:
        super().__init__()
        self.base_model = base_model
        self.adapter = adapter
        self.system_prompt = system_prompt
        self.max_new_tokens = int(max_new_tokens)
        self.temperature = float(temperature)
        self.warmup = bool(warmup)
        self.truncated = 0          # 触到 max_new_tokens 的推理次数（观测输出是否被截断）
        self._torch = None
        self._tok = None
        self._model = None
        self._stop_list = None

    def start(self) -> None:
        try:
            import torch  # noqa: F401
            from transformers import (AutoModelForCausalLM, AutoTokenizer,
                                      StoppingCriteriaList)
            from peft import PeftModel
        except Exception as exc:
            self.health = False
            self.last_error = "缺少 transformers/peft/torch：%s" % exc
            return
        try:
            self._torch = torch
            self._stop_list = StoppingCriteriaList
            cuda = bool(torch.cuda.is_available())
            dtype = torch.bfloat16 if cuda else torch.float32
            self._tok = AutoTokenizer.from_pretrained(self.adapter or self.base_model,
                                                      trust_remote_code=False)
            base = AutoModelForCausalLM.from_pretrained(
                self.base_model, torch_dtype=dtype,
                device_map="auto" if cuda else None, trust_remote_code=False)
            self._model = PeftModel.from_pretrained(base, self.adapter) if self.adapter else base
            if not cuda:
                self._model = self._model.to("cpu")
            self._model.eval()
            self.health = True
            self.last_error = ""
        except Exception as exc:
            self.health = False
            self.last_error = "模型加载失败：%s" % exc
            self._model = None
            return
        if self.warmup:
            self._warmup()

    def _warmup(self) -> None:
        """加载后先跑 1 个 token：把算子初始化成本从“第一条真实指令”里拿掉。

        走与 infer 相同的 chat 模板，顺便把模板渲染/特殊 token 也预热一遍。
        """
        t0 = time.time()
        try:
            enc = self._tok(self._prompt("前进"), return_tensors="pt").to(self._model.device)
            self._model.generate(**enc, max_new_tokens=1, do_sample=False,
                                 num_beams=1, pad_token_id=self._tok.eos_token_id)
            self.warmup_ok = True
        except Exception as exc:
            self.warmup_ok = False
            self.last_error = "预热失败：%s" % exc
        self.warmup_ms = (time.time() - t0) * 1000.0

    def stop(self) -> None:
        self._model = None
        self._tok = None
        self.health = False
        try:
            if self._torch is not None and self._torch.cuda.is_available():
                self._torch.cuda.empty_cache()
        except Exception:
            pass

    def _prompt(self, text: str) -> str:
        msgs = [{"role": "system", "content": self.system_prompt},
                {"role": "user", "content": text}]
        try:
            return self._tok.apply_chat_template(
                msgs, tokenize=False, add_generation_prompt=True, enable_thinking=False)
        except TypeError:
            # 老版本 tokenizer 不认识 enable_thinking：仍按无思考模板渲染
            return self._tok.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True)

    def infer(self, text: str, timeout: float = 4.0) -> str:
        if not self.health or self._model is None or self._tok is None:
            raise RuntimeError(self.last_error or "模型未就绪")
        torch = self._torch
        t0 = time.time()
        self.calls += 1
        prompt = self._prompt(text)
        inputs = self._tok(prompt, return_tensors="pt").to(self._model.device)
        kwargs: Dict[str, Any] = {}
        crit = None
        if timeout and timeout > 0 and self._stop_list is not None:
            crit = _DeadlineCriteria(time.monotonic() + float(timeout))
            kwargs["stopping_criteria"] = self._stop_list([crit])
        gen = self._model.generate(
            **inputs, max_new_tokens=self.max_new_tokens, do_sample=False,
            num_beams=1, pad_token_id=self._tok.eos_token_id, **kwargs)
        new_tokens = gen[0][inputs["input_ids"].shape[-1]:]
        if len(new_tokens) >= self.max_new_tokens:
            self.truncated += 1
        self.infer_ms = (time.time() - t0) * 1000.0
        del torch  # 只借用局部名，避免在模块级持有引用
        if crit is not None and crit.hit:
            raise TimeoutError("推理超过 %.2fs，已停止解码" % float(timeout))
        return self._tok.decode(new_tokens, skip_special_tokens=True).strip()

    def stats(self) -> Dict[str, Any]:
        st = super().stats()
        st["truncated"] = int(getattr(self, "truncated", 0))
        return st


class LlamaServerBackend(BaseBackend):
    """Pi 路径：llama-server（GGUF Q4_K_M）的 OpenAI 兼容接口。"""

    name = "llama_server"

    def __init__(self, server_url: str, system_prompt: str,
                 max_new_tokens: int = 192, temperature: float = 0.0,
                 warmup: bool = True, cache_prompt: bool = True,
                 json_mode: bool = False) -> None:
        super().__init__()
        self.server_url = (server_url or "http://127.0.0.1:8080").rstrip("/")
        self.system_prompt = system_prompt
        self.max_new_tokens = int(max_new_tokens)
        self.temperature = float(temperature)
        self.warmup = bool(warmup)
        self.cache_prompt = bool(cache_prompt)
        self.json_mode = bool(json_mode)

    def _get(self, path: str, timeout: float) -> bool:
        try:
            with urllib.request.urlopen(self.server_url + path, timeout=timeout) as r:
                return 200 <= int(getattr(r, "status", 200)) < 300
        except Exception:
            return False

    def _post(self, body: Dict[str, Any], timeout: float) -> str:
        req = urllib.request.Request(
            self.server_url + "/v1/chat/completions",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                obj = json.loads(r.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, ValueError) as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (socket.timeout, TimeoutError)) or \
                    isinstance(exc, (socket.timeout, TimeoutError)):
                self.last_error = "推理超时：%.2fs" % timeout
                raise TimeoutError(self.last_error) from exc
            self.last_error = "推理失败：%s" % exc
            raise RuntimeError(self.last_error) from exc
        try:
            return str(obj["choices"][0]["message"]["content"] or "").strip()
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("llama-server 返回结构异常") from exc

    def start(self) -> None:
        ok = self._get("/health", 2.0)
        self.health = bool(ok)
        self.last_error = "" if ok else "llama-server 健康检查失败：%s" % self.server_url
        if self.health and self.warmup:
            self._warmup()

    def _warmup(self) -> None:
        """llama-server 常驻不代表已热：先发一条 1-token 请求把 KV/线程池拉起来。"""
        t0 = time.time()
        try:
            self._post({"messages": [{"role": "user", "content": "你好"}],
                        "temperature": 0.0, "max_tokens": 1, "stream": False},
                       timeout=30.0)
            self.warmup_ok = True
        except Exception as exc:
            self.warmup_ok = False
            self.last_error = "预热失败：%s" % exc
        self.warmup_ms = (time.time() - t0) * 1000.0

    def infer(self, text: str, timeout: float = 4.0) -> str:
        if not self.health:
            raise RuntimeError(self.last_error or "llama-server 不可用")
        body: Dict[str, Any] = {
            "messages": [{"role": "system", "content": self.system_prompt},
                         {"role": "user", "content": text}],
            "temperature": self.temperature,
            "max_tokens": self.max_new_tokens,
            "stream": False,
            # Qwen3 的聊天模板参数：llama-server 较新版本会透传，旧版本忽略
            "chat_template_kwargs": {"enable_thinking": False},
        }
        if self.cache_prompt:
            # system prompt 固定且请求前缀一致，开前缀缓存可免重复 prefill
            body["cache_prompt"] = True
        if self.json_mode:
            # 约束解码的轻量版：服务端保证是 JSON 对象，schema 仍由本地校验
            body["response_format"] = {"type": "json_object"}
        t0 = time.time()
        self.calls += 1
        out = self._post(body, timeout)
        self.infer_ms = (time.time() - t0) * 1000.0
        return out

    def stats(self) -> Dict[str, Any]:
        st = super().stats()
        # 现场排查用：确认这两个开关真的传到了服务端，而不是“配了没生效”
        st["cache_prompt"] = self.cache_prompt
        st["json_mode"] = self.json_mode
        return st


def make_backend(cfg: Optional[Dict[str, Any]], system_prompt: str) -> BaseBackend:
    """按 plan.yaml 的 backend 字段建后端；未知/缺失回落 NullBackend（永不执行）。"""
    c = dict(cfg or {})
    name = str(c.get("backend") or "llama_server").strip().lower()
    warmup = bool(c.get("warmup", True))
    if name == "transformers":
        return TransformersBackend(
            base_model=str(c.get("base_model") or ""),
            adapter=str(c.get("adapter") or ""),
            system_prompt=system_prompt,
            max_new_tokens=int(c.get("max_new_tokens") or 192),
            temperature=float(c.get("temperature") or 0.0),
            warmup=warmup)
    if name == "llama_server":
        return LlamaServerBackend(
            server_url=str(c.get("server_url") or "http://127.0.0.1:8080"),
            system_prompt=system_prompt,
            max_new_tokens=int(c.get("max_new_tokens") or 192),
            temperature=float(c.get("temperature") or 0.0),
            warmup=warmup,
            cache_prompt=bool(c.get("cache_prompt", True)),
            json_mode=bool(c.get("json_mode", False)))
    return NullBackend("未知后端：%s" % name)
