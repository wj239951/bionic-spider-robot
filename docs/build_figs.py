# -*- coding: utf-8 -*-
"""生成设计方案 v2.2 的三张插图：总体架构、断腿容错链路、指令处理流程。

用 Pillow 画矢量风格的框图，2 倍超采样后缩小，保证打印清晰。
"""
from __future__ import annotations

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "spider"))
from PIL import Image, ImageDraw, ImageFilter  # noqa: E402

from srobot.render import font  # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "figures")
NAVY = (31, 58, 95)
INK = (28, 34, 44)
GREY = (110, 120, 134)
LIGHT = (238, 243, 249)
ACCENT = (79, 168, 224)
WARN = (196, 106, 38)
GOOD = (46, 130, 88)
WHITE = (255, 255, 255)


def canvas(w, h, scale=2):
    return Image.new("RGB", (w * scale, h * scale), WHITE), scale


def rr(d, box, r, fill, outline, width=2):
    d.rounded_rectangle(box, radius=r, fill=fill, outline=outline, width=width)


def text_center(d, box, s, size, color=INK, bold=False):
    f = font(size)
    bb = d.multiline_textbbox((0, 0), s, font=f, spacing=4, align="center")
    w, h = bb[2] - bb[0], bb[3] - bb[1]
    x = box[0] + (box[2] - box[0] - w) / 2 - bb[0]
    y = box[1] + (box[3] - box[1] - h) / 2 - bb[1]
    d.multiline_text((x, y), s, font=f, fill=color, spacing=4, align="center")


def text_fit(d, box, s, max_size, min_size=8, color=INK, bold=False):
    """自动缩字号，保证不溢出框。"""
    bw = box[2] - box[0] - 10
    bh = box[3] - box[1] - 8
    size = max_size
    while size > min_size:
        f = font(size)
        bb = d.multiline_textbbox((0, 0), s, font=f, spacing=3, align="center")
        if bb[2] - bb[0] <= bw and bb[3] - bb[1] <= bh:
            break
        size -= 1
    text_center(d, box, s, size, color, bold)


def arrow(d, p0, p1, color=GREY, width=3, head=10, dashed=False):
    if dashed:
        total = math.dist(p0, p1)
        n = max(2, int(total / 14))
        for i in range(n):
            a = (p0[0] + (p1[0] - p0[0]) * i / n, p0[1] + (p1[1] - p0[1]) * i / n)
            b = (p0[0] + (p1[0] - p0[0]) * (i + 0.55) / n, p0[1] + (p1[1] - p0[1]) * (i + 0.55) / n)
            d.line([a, b], fill=color, width=width)
    else:
        d.line([p0, p1], fill=color, width=width)
    ang = math.atan2(p1[1] - p0[1], p1[0] - p0[0])
    for s in (-0.42, 0.42):
        d.line([p1, (p1[0] - head * math.cos(ang + s), p1[1] - head * math.sin(ang + s))],
               fill=color, width=width)


# ---------------------------------------------------------------- 图 3-1 架构
def fig_arch():
    W, H, S = 980, 680, 2
    img, S = canvas(W, H)
    d = ImageDraw.Draw(img)
    d.scale = None

    def X(v):
        return int(v * S)

    # 背景
    d.rectangle([0, 0, W * S, H * S], fill=WHITE)
    layers = [
        ("交互层", ["指令输入\n文字 / sherpa-onnx", "回执\n字幕 / piper 语音", "网页遥控\n摇杆 · 指令 · 急停"], (230, 240, 251)),
        ("决策层", ["意图解析\n动作 + 目标 + 颜色", "任务状态机\n含断腿降级与确认闭环", "安全仲裁\n急停 · 倾角 · 裕度"], (219, 232, 248)),
        ("感知层", ["相机 480×320", "检测\nYOLOv8n / 颜色块", "跟踪 + 单目测距"], (207, 224, 244)),
        ("运动层", ["步态相位生成\n交替四足 / 波状", "单腿逆运动学\nL(δ)=√(a²+b²+2ab·cosδ)", "容错重构\n掩码 · 重心 · 降速"], (196, 216, 240)),
        ("执行层", ["16 路舵机 (PCA9685)", "电源管理\n2S 锂电 · 5V 降压"], (184, 208, 236)),
    ]
    top = 78
    band_h = 96
    gap = 16
    left, right = 40, 660
    for i, (name, boxes, fill) in enumerate(layers):
        y0 = top + i * (band_h + gap)
        rr(d, [X(left - 12), X(y0), X(left + 46), X(y0 + band_h)], 8 * S, NAVY, NAVY, 2 * S)
        text_fit(d, [X(left - 10), X(y0), X(left + 50), X(y0 + band_h)], name, 14 * S, 10 * S, WHITE, True)
        n = len(boxes)
        bw = (right - left - 56 - (n - 1) * 12) / n
        for k, b in enumerate(boxes):
            bx = left + 56 + k * (bw + 12)
            rr(d, [X(bx), X(y0 + 8), X(bx + bw), X(y0 + band_h - 8)], 7 * S, WHITE, NAVY, 2 * S)
            text_fit(d, [X(bx), X(y0 + 8), X(bx + bw), X(y0 + band_h - 8)], b, 13 * S, 9 * S, INK)
        if i < len(layers) - 1:
            arrow(d, (X(left + 300), X(y0 + band_h)), (X(left + 300), X(y0 + band_h + gap - 2)),
                  ACCENT, 3 * S, 9 * S)

    # 右侧公共设施
    rx0, rx1 = 690, 940
    items = [("硬件抽象层 HAL", "仿真 / 真机 / 台架\n一套上层逻辑"),
             ("配置 YAML", "步态·标定·阈值\n改参数不改代码"),
             ("日志与回放", "帧率·延迟·电流\n故障腿·裕度")]
    yy = top
    for t, sub in items:
        rr(d, [X(rx0), X(yy), X(rx1), X(yy + 112)], 8 * S, (246, 248, 251), GREY, 2 * S)
        text_center(d, [X(rx0), X(yy + 10), X(rx1), X(yy + 46)], t, 14 * S, NAVY, True)
        text_center(d, [X(rx0), X(yy + 48), X(rx1), X(yy + 104)], sub, 12 * S, GREY)
        yy += 128
    d.line([X(668), X(top + 40), X(668), X(top + band_h * 5 + gap * 4)], fill=GREY, width=2 * S)

    # 标题
    text_center(d, [X(0), X(18), X(W), X(58)], "图 3-1　系统总体架构（五层 + 公共设施）", 17 * S, NAVY, True)
    img = img.crop((0, 46 * S, W * S, H * S)).resize((W, H - 46), Image.LANCZOS)
    img.save(os.path.join(OUT, "fig_arch.png"), dpi=(300, 300))
    print("fig_arch.png")


# ---------------------------------------------------------------- 图 4-1 容错链路
def fig_fault():
    W, H, S = 990, 410, 2
    img, _ = canvas(W, H)
    d = ImageDraw.Draw(img)
    steps = [
        ("① 失效判定", "网页手动标记（主）\nINA226 电流超限（辅）"),
        ("② 腿掩码", "mask 置 0\n该路 PWM 置零、机械收腿"),
        ("③ 相位重构", "组内摘除\n同组支撑时长按比例延长"),
        ("④ 重心补偿", "向剩余支撑多边形形心偏移\n上限 40 mm"),
        ("⑤ 降速", "步幅 ×0.85\n周期 ×1.25"),
        ("⑥ 稳定性判据", "试跑两圈取最小裕度\n<10 mm 切波状"),
    ]
    bw, bh = 128, 96
    x0, y0 = 24, 96
    gapx = 18
    for i, (t, sub) in enumerate(steps):
        x = x0 + i * (bw + gapx)
        rr(d, [x * S, y0 * S, (x + bw) * S, (y0 + bh) * S], 8 * S, (232, 240, 250), NAVY, 2 * S)
        text_center(d, [x * S, y0 * S, (x + bw) * S, (y0 + 30) * S], t, 13 * S, NAVY, True)
        text_center(d, [x * S, (y0 + 28) * S, (x + bw) * S, (y0 + bh) * S], sub, 10 * S, INK)
        if i < len(steps) - 1:
            arrow(d, ((x + bw) * S, (y0 + bh / 2) * S), ((x + bw + gapx - 2) * S, (y0 + bh / 2) * S),
                  ACCENT, 3 * S, 8 * S)
    # 分支
    bx = x0 + 5 * (bw + gapx) + 10
    rr(d, [(bx) * S, (y0 + 130) * S, (bx + 150) * S, (y0 + 210) * S], 8 * S, (253, 238, 232), WARN, 2 * S)
    text_center(d, [bx * S, (y0 + 136) * S, (bx + 150) * S, (y0 + 168) * S], "保护姿态", 13 * S, WARN, True)
    text_center(d, [bx * S, (y0 + 164) * S, (bx + 150) * S, (y0 + 206) * S], "原地趴下 + 告警回执\n等待人工处理",
                10 * S, INK)
    arrow(d, ((bx + 60) * S, (y0 + bh) * S), ((bx + 60) * S, (y0 + 126) * S), WARN, 3 * S, 8 * S)

    rr(d, [40 * S, (y0 + 128) * S, 470 * S, (y0 + 208) * S], 8 * S, (238, 247, 241), GOOD, 2 * S)
    text_center(d, [46 * S, (y0 + 134) * S, 464 * S, (y0 + 166) * S], "继续行走", 13 * S, GOOD, True)
    text_center(d, [46 * S, (y0 + 162) * S, 464 * S, (y0 + 204) * S],
                "实测：拆 1 条腿 0.072 m/s、裕度 13.3 mm；\n拆 2 条（同组）自动切波状 0.059 m/s、裕度 15.4 mm", 10 * S, INK)
    arrow(d, ((x0 + 2 * (bw + gapx) + 60) * S, (y0 + bh) * S), ((x0 + 2 * (bw + gapx) + 60) * S, (y0 + 124) * S),
          GOOD, 3 * S, 8 * S)
    text_center(d, [0, 16 * S, W * S, 56 * S], "图 4-1　断腿容错处理链路", 17 * S, NAVY, True)
    img = img.crop((0, 46 * S, W * S, H * S)).resize((W, H - 46), Image.LANCZOS)
    img.save(os.path.join(OUT, "fig_fault.png"), dpi=(300, 300))
    print("fig_fault.png")


# ---------------------------------------------------------------- 图 4-2 语音流程
def fig_voice():
    W, H, S = 980, 420, 2
    img, _ = canvas(W, H)
    d = ImageDraw.Draw(img)
    boxes = [
        ("文字 / 语音输入", 130),
        ("识别（可插拔）", 130),
        ("槽位解析", 120),
        ("可执行性校验", 140),
        ("状态机切换", 120),
        ("动作 + 回执", 130),
    ]
    y = 110
    x = 24
    prev = None
    for t, w in boxes:
        rr(d, [x * S, y * S, (x + w) * S, (y + 78) * S], 8 * S, (232, 240, 250), NAVY, 2 * S)
        text_center(d, [x * S, y * S, (x + w) * S, (y + 78) * S], t, 13 * S, NAVY, True)
        if prev is not None:
            arrow(d, [prev * S, (y + 39) * S], [(x - 3) * S, (y + 39) * S], ACCENT, 3 * S, 8 * S)
        prev = x + w
        x += w + 22

    # 反问分支
    rr(d, [420 * S, 236 * S, 620 * S, 322 * S], 8 * S, (253, 240, 232), WARN, 2 * S)
    text_center(d, [420 * S, 240 * S, 620 * S, 276 * S], "反问确认", 13 * S, WARN, True)
    text_center(d, [420 * S, 272 * S, 620 * S, 318 * S], "“我看到两个瓶子，\n是左边那个吗？”", 11 * S, INK)
    arrow(d, [455 * S, (y + 78) * S], [500 * S, 232 * S], WARN, 3 * S, 8 * S)
    arrow(d, [560 * S, 236 * S], [610 * S, (y + 78) * S], WARN, 3 * S, 8 * S)
    text_center(d, [610 * S, 190 * S, 780 * S, 224 * S], "确认 / 否定换候选\n4 s 超时按第一个执行", 10 * S, GREY)

    # 失败分支
    rr(d, [150 * S, 250 * S, 340 * S, 326 * S], 8 * S, (253, 238, 236), (170, 60, 50), 2 * S)
    text_center(d, [150 * S, 254 * S, 340 * S, 290 * S], "识别失败 / 低置信", 12 * S, (150, 50, 42), True)
    text_center(d, [150 * S, 284 * S, 340 * S, 322 * S], "追问一次 → 3 s 无回应切手动", 10 * S, INK)
    arrow(d, [210 * S, (y + 78) * S], [240 * S, 246 * S], (170, 60, 50), 3 * S, 8 * S)

    text_center(d, [0, 16 * S, W * S, 56 * S], "图 4-2　指令处理流程", 17 * S, NAVY, True)
    img = img.crop((0, 46 * S, W * S, H * S)).resize((W, H - 46), Image.LANCZOS)
    img.save(os.path.join(OUT, "fig_voice.png"), dpi=(300, 300))
    print("fig_voice.png")


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    fig_arch()
    fig_fault()
    fig_voice()
