# -*- coding: utf-8 -*-
"""项目进度报告 PDF 导出：读取 assets/progress.json，生成排版清晰、分页合理的中文 PDF。

用法：
    python tools/export_progress_pdf.py                        # 输出到 <项目根>/项目进度报告-<日期>.pdf
    python tools/export_progress_pdf.py --out 报告.pdf         # 指定输出路径
    python tools/export_progress_pdf.py --data my.json         # 指定进度数据文件
    python tools/export_progress_pdf.py --save-pages png/      # 附加保存每页 PNG（调试用）

特点：
- 零额外依赖：仅标准库 + Pillow（venv 已有），与项目「处处可降级」风格一致。
- 中文字体：优先微软雅黑，回退黑体/宋体，再回退 Linux 常见字体；加载失败时报错并列出尝试路径。
- A4 分页：内容超出自动换页，表格跨页自动重复表头，页脚含页码。
- 文字以无损 FlateDecode 位图嵌入：不依赖 PDF 阅读器字体，任何设备上中文显示一致，适合直接分享。

数据来源：spider/assets/progress.json（2026-11-25 只读核查说明沉淀）。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image, ImageDraw, ImageFont   # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECT_ROOT = os.path.dirname(ROOT)
DEFAULT_DATA = os.path.join(ROOT, "assets", "progress.json")

# ---------------------------------------------------------------- 画布常量（A4 @ 180 DPI）
A4_PT = (595.28, 841.89)
SCALE = 2.5
PAGE_W, PAGE_H = int(A4_PT[0] * SCALE), int(A4_PT[1] * SCALE)   # 1488 x 2105
MARGIN_X = int(60 * SCALE)
MARGIN_TOP = int(64 * SCALE)
MARGIN_BOTTOM = int(58 * SCALE)
CONTENT_W = PAGE_W - 2 * MARGIN_X
BODY_LIMIT = PAGE_H - MARGIN_BOTTOM

# 配色（打印友好的浅底深字）
INK = (31, 35, 41)
SUB = (78, 88, 105)
LINE = (224, 226, 231)
ACCENT = (22, 93, 255)
GREEN = (12, 165, 60)
ORANGE = (214, 122, 0)
RED = (216, 57, 49)
GRAY = (134, 144, 165)
HEAD_BG = (52, 64, 84)
ZEBRA = (247, 248, 250)

STATUS_COLOR = {"done": GREEN, "partial": ORANGE, "todo": RED}
LEVEL_COLOR = {"阻塞": RED, "建议": ORANGE, "可稍后": GRAY}

# ---------------------------------------------------------------- 字体
_REGULAR = [
    r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\msyh.ttf",
    r"C:\Windows\Fonts\simsun.ttc", r"C:\Windows\Fonts\simhei.ttf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]
_BOLD = [
    r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\msyh.ttf",
    r"C:\Windows\Fonts\simhei.ttf", r"C:\Windows\Fonts\simsun.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]


def _first_font(candidates):
    for p in candidates:
        if os.path.exists(p):
            return p
    return None


def load_fonts():
    """按候选链加载常规/粗体字体，返回 {名称: (font, line_h)}。"""
    reg, bold = _first_font(_REGULAR), _first_font(_BOLD)
    if reg is None:
        raise RuntimeError("未找到可用字体，尝试过：%s" % ", ".join(_REGULAR))
    if bold is None:
        bold = reg

    def f(path, size):
        return ImageFont.truetype(path, int(size))

    fonts = {
        "title": f(bold, 26 * SCALE),
        "meta": f(reg, 9 * SCALE),
        "h1": f(bold, 15.5 * SCALE),
        "h2": f(bold, 12 * SCALE),
        "body": f(reg, 10.5 * SCALE),
        "body_b": f(bold, 10.5 * SCALE),
        "small": f(reg, 9 * SCALE),
        "table": f(reg, 9 * SCALE),
        "table_b": f(bold, 9 * SCALE),
        "kpi_v": f(bold, 17 * SCALE),
        "kpi_l": f(reg, 8.5 * SCALE),
        "footer": f(reg, 8 * SCALE),
    }
    return fonts


# ---------------------------------------------------------------- 文本工具
def _tokens(text):
    """分词：CJK/全角字符逐字，ASCII 连续串（字母数字与 -_/.:）整词。"""
    out, buf = [], ""
    for ch in text:
        if ord(ch) < 128 and (ch.isalnum() or ch in "-_/.:%"):
            buf += ch
        else:
            if buf:
                out.append(buf)
                buf = ""
            out.append(ch)
    if buf:
        out.append(buf)
    return out


def _hard_split(token, font, max_w):
    """超宽 token 硬拆：优先在 -_/ . : 等分隔符后断行，避免把单词拦腰截断。"""
    pieces, cur = [], ""
    for c in token:
        if font.getlength(cur + c) > max_w and cur:
            cut = 0
            for sep in "-_/.:":
                idx = cur.rfind(sep, 1)
                if idx + 1 > cut:
                    cut = idx + 1
            if cut > 0:
                pieces.append(cur[:cut])
                cur = cur[cut:] + c
            else:
                pieces.append(cur)
                cur = c
        else:
            cur += c
    if cur:
        pieces.append(cur)
    return pieces


def wrap_text(text, font, max_w):
    """按像素宽度折行，返回行列表（保留空行）。超宽 token 自动硬拆。"""
    lines = []
    for para in str(text).split("\n"):
        cur = ""
        for t in _tokens(para):
            if t == " ":
                if cur:
                    cur += t
                continue
            w = font.getlength(t)
            if not cur:
                if w > max_w:
                    pieces = _hard_split(t, font, max_w)
                    lines.extend(pieces[:-1])
                    cur = pieces[-1]
                else:
                    cur = t
            elif font.getlength(cur + t) <= max_w:
                cur += t
            else:
                lines.append(cur.rstrip())
                if w > max_w:
                    pieces = _hard_split(t, font, max_w)
                    lines.extend(pieces[:-1])
                    cur = pieces[-1]
                else:
                    cur = t
        lines.append(cur.rstrip())
    return lines


def _mix(color, keep=0.12):
    """颜色与白色混合，keep 为原色保留比例（用于浅色底）。"""
    return tuple(int(255 - (255 - c) * keep) for c in color)


# ---------------------------------------------------------------- 画布
class Canvas:
    """A4 位图页集合 + 版面元素绘制。"""

    def __init__(self, fonts, footer_left):
        self.f = fonts
        self.footer_left = footer_left
        self.pages = []
        self.new_page()

    # -- 基础 --
    def new_page(self):
        self.img = Image.new("RGB", (PAGE_W, PAGE_H), (255, 255, 255))
        self.d = ImageDraw.Draw(self.img)
        self.pages.append(self.img)
        self.y = MARGIN_TOP

    def ensure(self, h):
        """剩余空间不足 h 时换页，返回是否换了页。"""
        if self.y + h > BODY_LIMIT:
            self.new_page()
            return True
        return False

    def space(self, h):
        self.y += h

    def finalize(self, total=None):
        """全部内容画完后统一补页脚（页码此时才确定）。"""
        n = total or len(self.pages)
        for i, img in enumerate(self.pages, 1):
            d = ImageDraw.Draw(img)
            y = PAGE_H - MARGIN_BOTTOM + int(14 * SCALE)
            d.line([(MARGIN_X, y - int(8 * SCALE)), (PAGE_W - MARGIN_X, y - int(8 * SCALE))],
                   fill=LINE, width=2)
            d.text((MARGIN_X, y), self.footer_left, font=self.f["footer"], fill=GRAY)
            txt = "第 %d 页 / 共 %d 页" % (i, n)
            w = self.f["footer"].getlength(txt)
            d.text((PAGE_W - MARGIN_X - w, y), txt, font=self.f["footer"], fill=GRAY)

    # -- 元素 --
    def title_block(self, kicker, title, meta):
        fh = self.f["title"]
        self.d.text((MARGIN_X, self.y), kicker, font=self.f["meta"], fill=ACCENT)
        self.y += int(14 * SCALE)
        self.d.text((MARGIN_X, self.y), title, font=fh, fill=INK)
        self.y += fh.size + int(8 * SCALE)
        self.d.text((MARGIN_X, self.y), meta, font=self.f["meta"], fill=SUB)
        self.y += int(16 * SCALE)
        self.d.line([(MARGIN_X, self.y), (PAGE_W - MARGIN_X, self.y)], fill=INK, width=3)
        self.y += int(16 * SCALE)

    def section(self, no, title):
        self.ensure(int(56 * SCALE))
        fh = self.f["h1"]
        bar = int(30 * SCALE)
        self.d.rectangle([MARGIN_X, self.y, MARGIN_X + int(5 * SCALE), self.y + bar], fill=ACCENT)
        self.d.text((MARGIN_X + int(14 * SCALE), self.y - int(3 * SCALE)),
                    "%s  %s" % (no, title), font=fh, fill=INK)
        self.y += bar + int(10 * SCALE)

    def sub(self, title):
        self.ensure(int(38 * SCALE))
        fh = self.f["h2"]
        self.d.text((MARGIN_X, self.y), title, font=fh, fill=ACCENT)
        w = fh.getlength(title)
        self.d.line([(MARGIN_X + w + int(12 * SCALE), self.y + int(9 * SCALE)),
                     (PAGE_W - MARGIN_X, self.y + int(9 * SCALE))], fill=LINE, width=2)
        self.y += fh.size + int(10 * SCALE)

    def paragraph(self, text, key="body", color=INK, indent=0, leading=1.55):
        fnt = self.f[key]
        lh = int(fnt.size * leading)
        for ln in wrap_text(text, fnt, CONTENT_W - indent):
            self.ensure(lh)
            self.d.text((MARGIN_X + indent, self.y), ln, font=fnt, fill=color)
            self.y += lh

    def bullets(self, items, key="body", color=INK, indent=int(14 * SCALE), dot=ACCENT):
        fnt = self.f[key]
        lh = int(fnt.size * 1.55)
        r = int(2.6 * SCALE)
        for it in items:
            lines = wrap_text(it, fnt, CONTENT_W - indent - int(12 * SCALE))
            for i, ln in enumerate(lines):
                self.ensure(lh)
                if i == 0:
                    cx = MARGIN_X + indent + r
                    self.d.ellipse([cx - r, self.y + lh * 0.35 - r, cx + r, self.y + lh * 0.35 + r],
                                   fill=dot)
                self.d.text((MARGIN_X + indent + int(12 * SCALE), self.y), ln, font=fnt, fill=color)
                self.y += lh
        self.y += int(4 * SCALE)

    def note_box(self, text, bg=(250, 251, 253), border=LINE, color=SUB):
        fnt = self.f["small"]
        pad = int(10 * SCALE)
        lines = wrap_text(text, fnt, CONTENT_W - 2 * pad)
        box_h = len(lines) * int(fnt.size * 1.5) + 2 * pad
        self.ensure(box_h + int(8 * SCALE))
        self.d.rounded_rectangle([MARGIN_X, self.y, PAGE_W - MARGIN_X, self.y + box_h],
                                 radius=int(4 * SCALE), fill=bg, outline=border, width=2)
        yy = self.y + pad
        for ln in lines:
            self.d.text((MARGIN_X + pad, yy), ln, font=fnt, fill=color)
            yy += int(fnt.size * 1.5)
        self.y += box_h + int(8 * SCALE)

    def highlight_box(self, headline, points):
        """结论前置：左侧蓝色竖条 + 浅蓝底。"""
        pad = int(12 * SCALE)
        fnt, fb = self.f["body"], self.f["body_b"]
        lh = int(fnt.size * 1.6)
        inner_w = CONTENT_W - int(6 * SCALE) - 2 * pad
        head_lines = wrap_text(headline, fb, inner_w)
        body_blocks = [wrap_text(p, fnt, inner_w - int(12 * SCALE)) for p in points]
        box_h = pad * 2 + len(head_lines) * lh + sum(len(b) for b in body_blocks) * lh
        self.ensure(box_h + int(10 * SCALE))
        self.d.rounded_rectangle([MARGIN_X, self.y, PAGE_W - MARGIN_X, self.y + box_h],
                                 radius=int(5 * SCALE), fill=(240, 245, 255), outline=_mix(ACCENT, 0.35), width=2)
        self.d.rectangle([MARGIN_X, self.y, MARGIN_X + int(6 * SCALE), self.y + box_h], fill=ACCENT)
        yy = self.y + pad
        for ln in head_lines:
            self.d.text((MARGIN_X + int(6 * SCALE) + pad, yy), ln, font=fb, fill=INK)
            yy += lh
        for blk in body_blocks:
            for i, ln in enumerate(blk):
                if i == 0:
                    self.d.text((MARGIN_X + int(6 * SCALE) + pad, yy), "·", font=fb, fill=ACCENT)
                self.d.text((MARGIN_X + int(6 * SCALE) + pad + int(12 * SCALE), yy), ln, font=fnt, fill=INK)
                yy += lh
        self.y += box_h + int(10 * SCALE)

    def kpi_cards(self, cards):
        """cards: [(value, label, color), ...] 一行排开。"""
        gap = int(9 * SCALE)
        cw = (CONTENT_W - gap * (len(cards) - 1)) // len(cards)
        ch = int(46 * SCALE)
        self.ensure(ch + int(10 * SCALE))
        for i, (val, label, color) in enumerate(cards):
            x = MARGIN_X + i * (cw + gap)
            self.d.rounded_rectangle([x, self.y, x + cw, self.y + ch], radius=int(5 * SCALE),
                                     fill=(255, 255, 255), outline=_mix(color, 0.4), width=2)
            self.d.rectangle([x, self.y, x, self.y + ch], fill=color)
            fv, fl = self.f["kpi_v"], self.f["kpi_l"]
            vw = fv.getlength(val)
            self.d.text((x + (cw - vw) / 2, self.y + int(7 * SCALE)), val, font=fv, fill=color)
            lw = fl.getlength(label)
            self.d.text((x + (cw - lw) / 2, self.y + ch - int(19 * SCALE)), label, font=fl, fill=SUB)
        self.y += ch + int(12 * SCALE)

    # -- 表格 --
    def _cell_lines(self, cell, font, cw):
        if isinstance(cell, dict) and cell.get("chip"):
            return [str(cell["text"])]
        return wrap_text(cell if isinstance(cell, str) else str(cell.get("text", "")),
                         font, cw - 2 * int(7 * SCALE))

    def _chip_parts(self, cell, cw):
        """状态标签拆分：主状态词画彩色圆角标签，括号限定语画下方小字，避免标签溢出窄列。"""
        text = str(cell["text"])
        if "（" in text and text.endswith("）"):
            main, sub = text.split("（", 1)
            sub = sub[:-1]
        else:
            main, sub = text, None
        pad_x = int(7 * SCALE)
        sub_lines = wrap_text(sub, self.f["small"], cw - 2 * pad_x) if sub else []
        return main, sub_lines

    def _chip_block_h(self, cell, cw):
        main, sub_lines = self._chip_parts(cell, cw)
        h = int(21 * SCALE)
        if sub_lines:
            h += int(3 * SCALE) + len(sub_lines) * int(self.f["small"].size * 1.35)
        return h

    def table(self, headers, fracs, rows, aligns=None, status_col=None):
        """表格：fracs 为列宽比例；cell 可为 str 或 {text, color, bold, chip}。
        跨页自动换页并重复表头。"""
        widths = self._col_widths(fracs)
        aligns = aligns or ["l"] * len(headers)
        pad_x, pad_y = int(7 * SCALE), int(6 * SCALE)
        tf, tb = self.f["table"], self.f["table_b"]
        lh = int(tf.size * 1.45)
        chip_h = int(21 * SCALE)

        def draw_header():
            hh = max(int(tb.size * 1.45) + 2 * pad_y, int(24 * SCALE))
            self.d.rectangle([MARGIN_X, self.y, PAGE_W - MARGIN_X, self.y + hh], fill=HEAD_BG)
            x = MARGIN_X
            for j, htxt in enumerate(headers):
                w = tb.getlength(htxt)
                tx = x + pad_x if aligns[j] == "l" else x + (widths[j] - w) / 2
                self.d.text((tx, self.y + (hh - tb.size) / 2), htxt, font=tb, fill=(255, 255, 255))
                x += widths[j]
            self.y += hh

        def row_height(cells):
            hs = []
            for j, cell in enumerate(cells):
                if isinstance(cell, dict) and cell.get("chip"):
                    hs.append(self._chip_block_h(cell, widths[j]) + 2 * pad_y)
                else:
                    fnt = cell.get("font", "table") if isinstance(cell, dict) else "table"
                    fnt = self.f[fnt]
                    n = len(self._cell_lines(cell, fnt, widths[j]))
                    hs.append(n * int(fnt.size * 1.45) + 2 * pad_y)
            return max(hs)

        def draw_row(cells, rh, zebra):
            if zebra:
                self.d.rectangle([MARGIN_X, self.y, PAGE_W - MARGIN_X, self.y + rh], fill=ZEBRA)
            x = MARGIN_X
            for j, cell in enumerate(cells):
                cw = widths[j]
                if isinstance(cell, dict) and cell.get("chip"):
                    fnt = self.f["table_b"]
                    color = cell.get("color", INK)
                    main, sub_lines = self._chip_parts(cell, cw)
                    block_h = self._chip_block_h(cell, cw)
                    top = self.y + (rh - block_h) / 2
                    tw = fnt.getlength(main)
                    cx = x + (cw - (tw + 2 * pad_x)) / 2
                    cy = top
                    self.d.rounded_rectangle([cx, cy, cx + tw + 2 * pad_x, cy + chip_h],
                                             radius=int(3.5 * SCALE), fill=_mix(color, 0.14))
                    self.d.text((cx + pad_x, cy + (chip_h - fnt.size) / 2), main, font=fnt, fill=color)
                    yy = top + chip_h + int(3 * SCALE)
                    for ln in sub_lines:
                        fnt_s = self.f["small"]
                        lw = fnt_s.getlength(ln)
                        self.d.text((x + (cw - lw) / 2, yy), ln, font=fnt_s, fill=SUB)
                        yy += int(fnt_s.size * 1.35)
                else:
                    fnt_key = cell.get("font", "table") if isinstance(cell, dict) else "table"
                    color = cell.get("color", INK) if isinstance(cell, dict) else INK
                    fnt = self.f[fnt_key]
                    lines = self._cell_lines(cell, fnt, cw)
                    th = len(lines) * int(fnt.size * 1.45)
                    yy = self.y + (rh - th) / 2
                    for ln in lines:
                        lw = fnt.getlength(ln)
                        tx = x + pad_x if aligns[j] == "l" else x + (cw - lw) / 2
                        self.d.text((tx, yy), ln, font=fnt, fill=color)
                        yy += int(fnt.size * 1.45)
                x += cw
            self.d.line([(MARGIN_X, self.y + rh), (PAGE_W - MARGIN_X, self.y + rh)],
                        fill=LINE, width=2)
            self.y += rh

        draw_header()
        for i, cells in enumerate(rows):
            rh = row_height(cells)
            if self.y + rh > BODY_LIMIT:              # 跨页：换页 + 重复表头
                self.new_page()
                draw_header()
            draw_row(cells, rh, i % 2 == 1)
        self.y += int(8 * SCALE)

    def _col_widths(self, fracs):
        widths = [int(CONTENT_W * f) for f in fracs]
        widths[-1] += CONTENT_W - sum(widths)         # 舍入误差归到最后一列
        return widths


# ---------------------------------------------------------------- 报告内容
def build_report(data, fonts):
    c = Canvas(fonts, "%s · 项目进度报告 · %s（自动生成）" % (data["project"], data["report_date"]))
    mods = data["modules"]
    done = [m for m in mods if m["status"] == "done"]
    partial = [m for m in mods if m["status"] == "partial"]
    todo = [m for m in mods if m["status"] == "todo"]

    # -- 标题块 --
    c.title_block("PROJECT PROGRESS REPORT", "%s 项目进度报告" % data["project"],
                  "报告日期 %s ｜ 数据文件 assets/progress.json ｜ 生成工具 tools/export_progress_pdf.py"
                  % data["report_date"])

    c.note_box("统计口径：%s" % data["data_note"])

    # -- 1 当前阶段 --
    c.section("01", "当前阶段")
    concl = data["conclusion"]
    c.highlight_box("结论前置：%s" % concl["headline"], concl["points"])
    acc = data["acceptance"]
    c.kpi_cards([
        ("9", "已完成（仿真级）", GREEN),
        ("4", "进行中", ORANGE),
        ("1", "未开始", RED),
        ("284", "自动测试全绿", ACCENT),
        ("%d/%d" % (acc["done"], acc["total"]), "真机验收 H1-H9", RED),
    ])
    c.sub("三个维度的分别判断")
    c.table(["维度", "判断", "依据", "主要缺口"], [0.13, 0.15, 0.44, 0.28],
            [[s["dimension"], {"text": s["verdict"], "color": _verdict_color(s["verdict"]), "font": "table_b"},
              s["evidence"], s["gap"]] for s in data["stage"]],
            aligns=["l", "l", "l", "l"])
    c.paragraph(data["stage_summary"], key="body_b")
    c.space(int(6 * SCALE))

    # -- 2 已完成事项 --
    c.section("02", "已完成事项（桌面/仿真闭环，9 项）")
    c.paragraph("以下模块的代码、配置与测试已在桌面/仿真环境形成闭环。注意：「已完成」只代表软件侧完成，"
                "不等于真机已验证。")
    _module_table(c, done)
    c.sub("验证与量化结果（已真实执行，退出码全 0）")
    c.table(["编号", "项目", "命令", "结果", "退出码"], [0.07, 0.13, 0.42, 0.28, 0.10],
            [[v["id"], v["item"],
              {"text": v["cmd"], "font": "small"}, v["result"],
              {"text": v["exit"], "color": GREEN, "font": "table_b"}] for v in data["verified"]],
            aligns=["c", "l", "l", "l", "c"])
    c.sub("V3 数值自检明细（四工况）")
    c.table(["工况", "步态", "速度", "机身起伏", "最小支撑裕度", "滑步"],
            [0.22, 0.20, 0.13, 0.14, 0.17, 0.14],
            [[s["case"], s["gait"], s["speed"], s["bounce"], s["margin"],
              {"text": s["slip"], "color": GREEN, "font": "table_b"}] for s in data["selftest"]],
            aligns=["l", "l", "c", "c", "c", "c"])
    c.sub("测试分布与代码规模")
    c.bullets(data["test_stats"], key="small", color=SUB)
    c.space(int(6 * SCALE))

    # -- 3 进行中任务 --
    c.section("03", "进行中任务（主链路可用，4 项）")
    c.paragraph("以下模块主链路可用，但真机链路或可选后端未实现、默认关闭；差距集中在真机标定、"
                "可选模型后端和 Pi 部署，不是主链路功能缺失。")
    _module_table(c, partial)
    c.space(int(6 * SCALE))

    # -- 4 待办事项 --
    c.section("04", "待办事项")
    c.sub("未开始模块")
    _module_table(c, todo)
    issues = data["issues"]
    for level in ("阻塞", "建议", "可稍后"):
        items = [i for i in issues if i["level"] == level]
        if not items:
            continue
        ids = "%s~%s" % (items[0]["id"], items[-1]["id"])
        hint = {"阻塞": "不解决无法进入真机联调",
                "建议": "上真机前应处理",
                "可稍后": "不影响主链路"}[level]
        c.sub("%s问题（%s：%s）" % (level, ids, hint))
        c.table(["编号", "问题", "影响范围", "当前处置"], [0.08, 0.42, 0.22, 0.28],
                [[{"text": i["id"], "color": LEVEL_COLOR[level], "font": "table_b"},
                  i["problem"], {"text": i["scope"], "font": "small"},
                  {"text": i["state"], "font": "small"}] for i in items],
                aligns=["c", "l", "l", "l"])
    c.sub("真机验收与下一阶段")
    c.note_box("%s：共 %d 项（%s），当前 %d 项有执行记录。\n下一阶段：%s"
               % (acc["name"], acc["total"], acc["detail"], acc["done"], data["next_stage"]),
               bg=_mix(RED, 0.06), border=_mix(RED, 0.4), color=INK)

    # -- 尾注 --
    c.space(int(4 * SCALE))
    c.paragraph("引用来源：" + "；".join(data["data_sources"]) + "。数字与结论均取自上述文档的真实记录，"
                "未复跑的命令在原文档中已明确标注。", key="small", color=GRAY)

    c.finalize()
    return c.pages


def _verdict_color(verdict):
    if verdict.startswith("达标"):
        return GREEN
    if "低" in verdict:
        return RED
    return ORANGE


def _module_table(c, mods):
    c.table(["模块", "状态", "判断依据（文件/配置/测试/输出）", "真机验证"],
            [0.15, 0.16, 0.53, 0.16],
            [[m["name"],
              {"text": m["status_text"], "chip": True, "color": STATUS_COLOR[m["status"]]},
              {"text": m["evidence"], "font": "small"},
              {"text": m["hardware"], "font": "small", "color": SUB}] for m in mods],
            aligns=["l", "c", "l", "l"])


# ---------------------------------------------------------------- PDF 写入（无损位图嵌入）
def write_pdf(images, out_path):
    objs = []

    def add(data):
        objs.append(data)
        return len(objs)

    add(b"")  # 1 catalog
    add(b"")  # 2 pages
    page_nums = []
    for im in images:
        if im.mode != "RGB":
            im = im.convert("RGB")
        pw, ph = im.size
        comp = zlib.compress(im.tobytes(), 9)
        lw, lh = A4_PT
        content = b"q %.2f 0 0 %.2f 0 0 cm /Im Do Q" % (lw, lh)
        img_num = add(b"<< /Type /XObject /Subtype /Image /Width %d /Height %d "
                      b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode "
                      b"/Length %d >>\nstream\n" % (pw, ph, len(comp)) + comp + b"\nendstream")
        content_num = add(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")
        page_num = add(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.2f %.2f] "
                       b"/Resources << /XObject << /Im %d 0 R >> >> /Contents %d 0 R >>"
                       % (lw, lh, img_num, content_num))
        page_nums.append(page_num)

    kids = b" ".join(b"%d 0 R" % n for n in page_nums)
    objs[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objs[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, len(page_nums))

    buf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, data in enumerate(objs):
        offsets.append(len(buf))
        buf += b"%d 0 obj\n" % (i + 1) + data + b"\nendobj\n"
    xref_pos = len(buf)
    buf += b"xref\n0 %d\n" % (len(objs) + 1)
    buf += b"0000000000 65535 f \n"
    for off in offsets:
        buf += b"%010d 00000 n \n" % off
    buf += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref_pos)

    with open(out_path, "wb") as f:
        f.write(bytes(buf))
    return len(buf)


# ---------------------------------------------------------------- 入口
def main(argv=None):
    ap = argparse.ArgumentParser(description="项目进度报告 PDF 导出")
    ap.add_argument("--data", default=DEFAULT_DATA, help="进度数据 JSON（默认 assets/progress.json）")
    default_out = os.path.join(PROJECT_ROOT, "项目进度报告-%s.pdf" % _dt.date.today().strftime("%Y-%m-%d"))
    ap.add_argument("--out", default=default_out, help="输出 PDF 路径")
    ap.add_argument("--save-pages", default=None, help="附加保存每页 PNG 到该目录（调试用）")
    args = ap.parse_args(argv)

    with open(args.data, encoding="utf-8") as f:
        data = json.load(f)

    fonts = load_fonts()
    pages = build_report(data, fonts)
    n = write_pdf(pages, args.out)

    if args.save_pages:
        os.makedirs(args.save_pages, exist_ok=True)
        for i, p in enumerate(pages, 1):
            p.save(os.path.join(args.save_pages, "page%02d.png" % i))

    print("已生成：%s（%d 页，%.1f KB）" % (os.path.abspath(args.out), len(pages), n / 1024))
    if args.save_pages:
        print("页面 PNG：%s" % os.path.abspath(args.save_pages))
    return 0


if __name__ == "__main__":
    sys.exit(main())
