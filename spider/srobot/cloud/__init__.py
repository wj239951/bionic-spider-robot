# -*- coding: utf-8 -*-
"""云能力包（可选加速档）：语音识别、大模型意图解析。

放这里而不是塞进 speech/ 的原因：它同时被 speech（ASR）和 control（意图）用到，
且是整个系统里唯一的“外部依赖”，单独一层才好做降级和关闭。
"""
from .api import CloudApi, make_cloud, wav_bytes  # noqa: F401
