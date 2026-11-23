# -*- coding: utf-8 -*-
"""仿生八足蜘蛛机器人 · 控制与仿真包。

模块划分：
    gait / legs / geom   运动学与步态
    sim / web / render   SimWorld、网页控制台、渲染
    hal                  相机、舵机、总线、状态屏、手柄
    perception           检测、跟踪、测距、人脸
    speech               ASR / TTS / VAD / 意图
    control              任务状态机
    memory               人物记忆
    cloud                云端兜底（意图 / ASR）
"""
__version__ = "2.2.0"
