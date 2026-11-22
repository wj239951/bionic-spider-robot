# -*- coding: utf-8 -*-
"""生成答辩 PPT（16:9，深色主题）+ 每页讲稿（写入备注）。"""
import os

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.util import Cm, Inches, Pt

BASE = os.path.dirname(os.path.abspath(__file__))
FIG = os.path.join(BASE, "figures")
OUT = os.path.join(BASE, "答辩PPT-仿生八足蜘蛛机器人.pptx")

BG = RGBColor(0x0B, 0x12, 0x20)
PANEL = RGBColor(0x11, 0x1B, 0x2C)
FG = RGBColor(0xD6, 0xE2, 0xF0)
DIM = RGBColor(0x8B, 0xA0, 0xBB)
ACCENT = RGBColor(0x4F, 0xC3, 0xF7)
WARN = RGBColor(0xF5, 0xB8, 0x42)
GOOD = RGBColor(0x4A, 0xDE, 0x80)
NAVY = RGBColor(0x1F, 0x3A, 0x5F)

prs = Presentation()
prs.slide_width = Inches(13.333)
prs.slide_height = Inches(7.5)
BLANK = prs.slide_layouts[6]
W, H = prs.slide_width, prs.slide_height


def slide():
    s = prs.slides.add_slide(BLANK)
    bg = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, W, H)
    bg.fill.solid()
    bg.fill.fore_color.rgb = BG
    bg.line.fill.background()
    bg.shadow.inherit = False
    return s


def text(s, x, y, w, h, content, size=18, color=FG, bold=False, align=PP_ALIGN.LEFT,
         anchor=MSO_ANCHOR.TOP, spacing=1.15):
    tb = s.shapes.add_textbox(x, y, w, h)
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    tf.margin_left = 0
    tf.margin_right = 0
    tf.margin_top = 0
    tf.margin_bottom = 0
    lines = content.split("\n") if isinstance(content, str) else content
    for i, line in enumerate(lines):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = align
        p.line_spacing = spacing
        r = p.add_run()
        r.text = line
        r.font.size = Pt(size)
        r.font.bold = bold
        r.font.color.rgb = color
        r.font.name = "Microsoft YaHei"
    return tb


def bullets(s, x, y, w, h, items, size=17, color=FG, gap=10):
    tb = s.shapes.add_textbox(x, y, w, h)
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = 0
    tf.margin_top = 0
    for i, (head, body) in enumerate(items):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.line_spacing = 1.3
        p.space_after = Pt(gap)
        r0 = p.add_run()
        r0.text = "▸ "
        r0.font.size = Pt(size)
        r0.font.color.rgb = ACCENT
        r0.font.bold = True
        if head:
            r1 = p.add_run()
            r1.text = head
            r1.font.size = Pt(size)
            r1.font.bold = True
            r1.font.color.rgb = FG
        r2 = p.add_run()
        r2.text = body
        r2.font.size = Pt(size)
        r2.font.color.rgb = FG if not head else DIM
    return tb


def page_title(s, title, kicker=""):
    if kicker:
        text(s, Cm(1.6), Cm(1.0), Cm(20), Cm(0.9), kicker, 12, ACCENT, True)
    text(s, Cm(1.6), Cm(1.5), Cm(24), Cm(1.4), title, 30, FG, True)
    line = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, Cm(1.6), Cm(3.05), Cm(2.4), Pt(3))
    line.fill.solid()
    line.fill.fore_color.rgb = ACCENT
    line.line.fill.background()


def notes(s, txt):
    s.notes_slide.notes_text_frame.text = txt


def figure_card(s, path, x, y, w, pad=Cm(0.45)):
    from PIL import Image as _Img
    iw, ih = _Img.open(path).size
    h = int(w * ih / iw)
    card = s.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, x - pad, y - pad, w + pad * 2, h + pad * 2)
    card.fill.solid()
    card.fill.fore_color.rgb = RGBColor(0xF7, 0xF9, 0xFC)
    card.line.color.rgb = RGBColor(0xD6, 0xDC, 0xE4)
    card.shadow.inherit = False
    return s.shapes.add_picture(path, x, y, width=w)


def picture(s, path, x, y, w=None, h=None):
    if w:
        return s.shapes.add_picture(path, x, y, width=w)
    return s.shapes.add_picture(path, x, y, height=h)


def kpi(s, x, y, w, num, label, color=ACCENT):
    box = s.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, x, y, w, Cm(2.6))
    box.fill.solid()
    box.fill.fore_color.rgb = PANEL
    box.line.color.rgb = NAVY
    box.line.width = Pt(1)
    box.shadow.inherit = False
    text(s, x + Cm(0.3), y + Cm(0.22), w - Cm(0.5), Cm(1.0), num, 21, color, True)
    text(s, x + Cm(0.3), y + Cm(1.45), w - Cm(0.6), Cm(1.0), label, 11, DIM)


# ---------------------------------------------------------------- 01 封面
s = slide()
text(s, Cm(1.8), Cm(4.4), Cm(4), Cm(0.8), "2026 · 东软教育杯 · 人工智能应用", 12, ACCENT, True)
text(s, Cm(1.8), Cm(5.2), Cm(20), Cm(2.2), "仿生八足蜘蛛机器人", 54, FG, True)
text(s, Cm(1.8), Cm(7.6), Cm(22), Cm(1.2),
     "会爬、会看、听得懂话；拆掉一两条腿，还能继续走。", 22, DIM)
kpi(s, Cm(1.8), Cm(10.2), Cm(6.2), "8 腿 / 16 舵机", "2 自由度 + 被动膝，3D 打印样机")
kpi(s, Cm(8.4), Cm(10.2), Cm(6.2), "0.083 m/s", "交替四足，机身起伏 4.3 mm")
kpi(s, Cm(15.0), Cm(10.2), Cm(6.2), "58 项测试", "步态 / 容错 / 感知 / 意图全部通过")
notes(s, "开场 20 秒。\n"
         "各位评委好，我们的作品是仿生八足蜘蛛机器人。\n"
         "一句话概括：它是一台能在室内自主爬行、听懂语音指令去找东西的八足机器人，"
         "最大的特点不是八条腿，而是——拆掉一两条腿，它还能走。\n"
         "接下来用九分钟讲清楚三件事：为什么做、怎么做、做到了什么程度。")

# ---------------------------------------------------------------- 02 问题
s = slide()
page_title(s, "多足机器人落地，卡在三件事上", "01 / 问题")
bullets(s, Cm(1.8), Cm(4.0), Cm(16), Cm(8), [
    ("交互门槛高：", "必须依赖手柄与屏幕，现场演示要先培训操作者。"),
    ("“腿越多越脆弱”：", "任意一条腿失效就整机停摆——冗余变成了负担，而不是能力。"),
    ("感知与运动割裂：", "识别结果停在屏幕上，没有真正进入运动决策，机器人还是“盲走”。"),
], size=19, gap=18)
box = s.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Cm(18.5), Cm(4.0), Cm(8.2), Cm(6.4))
box.fill.solid()
box.fill.fore_color.rgb = PANEL
box.line.color.rgb = NAVY
box.shadow.inherit = False
text(s, Cm(19.2), Cm(4.4), Cm(6.8), Cm(1.0), "我们的选择", 14, ACCENT, True)
text(s, Cm(19.2), Cm(5.5), Cm(6.8), Cm(4.6),
     "不做“更快的轮子”，\n做一条别人没走通的路：\n\n把八条腿的冗余，\n真正变成容错能力。", 18, FG, False, spacing=1.4)
notes(s, "55 秒。\n"
         "多足机器人现在很热，但真正落地时有三个坎：操作门槛高、单点故障就趴窝、感知和运动是两张皮。\n"
         "第三个尤其普遍——很多作品摄像头认得出东西，但机器人不知道该往哪走。\n"
         "我们的判断是：与其做一台更快的轮式车，不如把“八条腿”这件事做出别人没有的价值，"
         "也就是把冗余变成容错。")

# ---------------------------------------------------------------- 03 四件事
s = slide()
page_title(s, "它做四件事，每件都有数字", "02 / 作品")
cards = [("走", "交替四足步态", "占空比 0.60\n任何时刻 ≥4 足着地\n0.083 m/s"),
         ("听", "离线指令理解", "18 条指令全对\n含 ASR 错字兜底\n回执 ≤1.5 s"),
         ("看", "检测 + 测距", "1.28 m 目标\n误差 7%\n跟踪 ID 稳定"),
         ("扛", "断腿容错", "单腿仍四足\n双腿自动降波状\n不可行则趴下")]
for i, (tag, title, body) in enumerate(cards):
    x = Cm(1.8 + i * 5.9)
    box = s.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, x, Cm(3.9), Cm(5.4), Cm(7.4))
    box.fill.solid()
    box.fill.fore_color.rgb = PANEL
    box.line.color.rgb = NAVY
    box.shadow.inherit = False
    text(s, x + Cm(0.5), Cm(4.2), Cm(2), Cm(1.4), tag, 34, ACCENT, True)
    text(s, x + Cm(0.5), Cm(5.7), Cm(4.4), Cm(0.9), title, 15, FG, True)
    text(s, x + Cm(0.5), Cm(6.8), Cm(4.4), Cm(4.0), body, 13, DIM, spacing=1.35)
notes(s, "60 秒。\n"
         "四件事：走、听、看、扛。每一件都给了数字，这些数字后面会讲怎么测出来的。\n"
         "重点是第四件——扛。走路谁都会做，但“拆了腿还能走”才是我们的差异化。")

# ---------------------------------------------------------------- 04 架构
s = slide()
page_title(s, "五层架构，仿真与真机共用一套逻辑", "03 / 架构")
figure_card(s, os.path.join(FIG, "fig_arch.png"), Cm(3.1), Cm(3.75), Cm(23.2))
notes(s, "60 秒。\n"
         "系统分五层：交互、决策、感知、运动、执行。右侧是三层共用的东西——硬件抽象层、配置和日志。\n"
         "硬件抽象层是关键：相机、舵机总线都有“仿真实现”和“真机实现”，上层代码一行不改。\n"
         "所以评审拿一台笔记本就能复现，不需要我们的机器人。这也是我们能说“可复现”的底气。")

# ---------------------------------------------------------------- 05 运动学
s = slide()
page_title(s, "2 个舵机怎么管住一只脚？——把耦合算清楚", "04 / 关键技术 ①")
text(s, Cm(1.8), Cm(3.5), Cm(14.5), Cm(1.0), "L(δ) = √(a² + b² + 2ab·cos δ)", 22, ACCENT, True)
text(s, Cm(1.8), Cm(4.6), Cm(14.5), Cm(1.0), "θ₁ = atan2(dy,dx) − φ　　θ₂ = atan2(−z,r) − α(δ)", 16, DIM)
bullets(s, Cm(1.8), Cm(6.0), Cm(14.8), Cm(6), [
    ("", "股节 + 胫节 + 被动膝角，共 2 个主动自由度。"),
    ("", "膝角超出行程时，逆解返回 sag（毫米）——这就是真机上的足端误差。"),
    ("", "躯干高度不是常数，由支撑腿几何决定：z = √(L₀² − r²)。"),
], size=17, gap=14)
picture(s, os.path.join(FIG, "shot_fault.png"), Cm(17.4), Cm(3.2), w=Cm(10.0))
notes(s, "70 秒。\n"
         "很多人问：2 个舵机怎么把脚放到三维空间里？答案是放不到——足端被约束在以髋为球心的球面上。\n"
         "我们把这件事算清楚了：股节、胫节加一个被动膝角，等效腿长随膝角变化。膝角不够时，"
         "逆解会返回一个毫米级的 sag，这个量就是真机上你看到的误差。\n"
         "由此得到一条硬约束：机身不能做矮。站高 55 毫米时走路起伏 4.3 毫米，"
         "降到 30 毫米起伏就超过 13 毫米、变成蹦跳——这是结构尺寸的物理边界，不是调参能解决的。")

# ---------------------------------------------------------------- 06 容错
s = slide()
page_title(s, "断腿容错：用判据决定降级，而不是拍脑袋", "05 / 关键技术 ②")
figure_card(s, os.path.join(FIG, "fig_fault.png"), Cm(2.3), Cm(3.85), Cm(28.0))
text(s, Cm(1.8), Cm(15.0), Cm(28), Cm(2.4),
     "判据：支撑多边形是否包含重心投影 → 静态裕度 → 试跑两圈的最小裕度 → 四足 / 波状 / 保护，三级降级",
     15, WARN, True)
notes(s, "90 秒，核心卖点。\n"
         "发现一条腿坏了：网页上点一下标记，或者电流超限自动标记。\n"
         "然后把这条腿从相位表里摘掉，同组腿的支撑时长按比例延长，躯干重心往剩余支撑侧偏。\n"
         "但**不是所有腿都能拆**。我们用的是可计算判据：支撑多边形还包不包含重心。"
         "先算静态裕度，再让同构引擎试跑两圈取真实最小值，据此分三级："
         "还能四足就继续；不行就切波状步态，同一时刻只抬一条腿；连波状都撑不住，就趴下保护。")

# ---------------------------------------------------------------- 07 数据
s = slide()
page_title(s, "实测数据：能走多快、能拆几条、稳不稳", "06 / 结果")
rows = [("正常", "交替四足", "0.083 m/s", "4.3 mm", "35.3 mm"),
        ("拆 1 条（L2）", "交替四足", "0.072 m/s", "5.5 mm", "13.3 mm"),
        ("拆 2 条同组", "波状", "0.059 m/s", "6.2 mm", "15.4 mm"),
        ("拆 2 条异组", "波状", "0.059 m/s", "5.1 mm", "24.5 mm")]
tbl = s.shapes.add_table(len(rows) + 1, 5, Cm(1.5), Cm(3.4), Cm(18.4), Cm(6.0)).table
for _c, _w in zip(tbl.columns, (Cm(5.4), Cm(3.2), Cm(3.8), Cm(3.2), Cm(3.2))):
    _c.width = _w
heads = ["情况", "步态", "速度", "机身起伏", "支撑裕度"]
for j, h in enumerate(heads):
    c = tbl.cell(0, j)
    c.text = h
    c.fill.solid()
    c.fill.fore_color.rgb = NAVY
    for p in c.text_frame.paragraphs:
        p.runs[0].font.size = Pt(13)
        p.runs[0].font.bold = True
        p.runs[0].font.color.rgb = FG
for i, row in enumerate(rows, 1):
    for j, v in enumerate(row):
        c = tbl.cell(i, j)
        c.text = v
        c.fill.solid()
        c.fill.fore_color.rgb = PANEL if i % 2 else RGBColor(0x16, 0x22, 0x36)
        for p in c.text_frame.paragraphs:
            p.runs[0].font.size = Pt(13)
            p.runs[0].font.color.rgb = FG if j else ACCENT
text(s, Cm(21.0), Cm(3.4), Cm(7.4), Cm(1.2), "28 种双腿组合", 14, DIM, True)
text(s, Cm(21.0), Cm(4.3), Cm(7.4), Cm(5.6),
     "3 种仍交替四足\n24 种降为波状\n1 种（L1+L2）必须趴下", 15, FG, spacing=1.5)
text(s, Cm(1.8), Cm(8.6), Cm(28), Cm(2.2),
     "同一套判据跑 33 种失效组合，结果可复现：python run_sim.py --selftest", 13, DIM)
notes(s, "50 秒。\n"
         "这张表是仿真跑出来的，不是估的。正常 0.083 米每秒，机身起伏 4.3 毫米；拆一条腿还有 0.072。\n"
         "右边是 28 种双腿组合的完整结果：3 种还能四足，24 种降到波状，只有 1 种必须趴下——"
         "同侧相邻的两条腿，支撑退化成一条线，面积为零，静态稳定在数学上就不成立。\n"
         "所以我们答辩时不会说“任意拆两条都能走”，而是给这张表。")

# ---------------------------------------------------------------- 08 语音视觉
s = slide()
page_title(s, "一句指令，它自己找过去", "07 / 交互闭环")
picture(s, os.path.join(FIG, "shot_voice.png"), Cm(1.6), Cm(3.3), w=Cm(19.4))
text(s, Cm(21.6), Cm(3.4), Cm(8), Cm(1.0), "链路", 14, ACCENT, True)
text(s, Cm(21.6), Cm(4.3), Cm(8), Cm(6),
     "指令 → 槽位解析\n→ (SEEK, bottle, red)\n→ 检测 + 测距\n→ 视觉伺服\n→ 到 0.6 m 停下", 14, FG, spacing=1.4)
text(s, Cm(21.6), Cm(9.6), Cm(8), Cm(3.4),
     "两个同色目标时\n先反问确认，\n再执行。", 13, WARN)
notes(s, "70 秒。\n"
         "左边是仿真视角，右边是机器人第一人称。在控制台输入“去找红色的瓶子”（文字通道，语音识别后端可插拔），"
         "它解析成寻找红色瓶子，相机里出现检测框，按偏角转向、按距离前进，到 0.6 米停下并回一句“找到了”。\n"
         "如果同时看到两个红瓶子，它会先问“是左边那个吗”——这就是指令从命令通道变成对话通道。")

# ---------------------------------------------------------------- 09 工程
s = slide()
page_title(s, "工程上做对的两件事：零依赖与可验证", "08 / 工程规范")
bullets(s, Cm(1.8), Cm(3.8), Cm(14.5), Cm(8), [
    ("零依赖：", "核心系统只装 numpy 和 Pillow，评审笔记本十分钟跑起来。"),
    ("判据化：", "每个能力都有对应函数——支撑裕度、膝角行程、可达性、置信度，运行时能打印。"),
    ("可复现：", "一条命令 --selftest 输出全部关键指标；--gif 直接生成演示素材。"),
], size=18, gap=18)
kpi(s, Cm(17.4), Cm(3.8), Cm(5.0), "5 174", "行 Python（32 个文件）")
kpi(s, Cm(22.8), Cm(3.8), Cm(5.0), "58", "项自动测试，全绿")
kpi(s, Cm(17.4), Cm(7.0), Cm(5.0), "0", "个第三方框架依赖")
kpi(s, Cm(22.8), Cm(7.0), Cm(5.0), "16", "路舵机自动标定")
notes(s, "45 秒。\n"
         "工程上有两点想强调。第一是零依赖：核心系统只要 numpy 和 Pillow，"
         "评审的笔记本上不用装任何框架，十分钟内能跑起来。\n"
         "第二是“判据化”：文档里写的每一个能力，代码里都有对应函数，运行时能打印出来。"
         "我们不用形容词描述性能，用数字。\n"
         "58 项自动测试，覆盖步态、容错、感知、意图和标定。")

# ---------------------------------------------------------------- 10 视频
s = slide()
page_title(s, "5 分钟演示视频：五个镜头讲完", "09 / 材料")
shots = [("0:00–0:30", "它是什么", "整机特写 + 一句话定位"),
         ("0:30–1:30", "会走", "直行 1 m、转向、俯视支撑多边形"),
         ("1:30–2:50", "听得懂", "语音指令 → 找红瓶子 → 停下回执"),
         ("2:50–4:10", "拆腿还能走", "现场拆 L2 → 重新起步 → 拆 R3 降波状"),
         ("4:10–5:00", "收尾", "网页控制台全景 + 一句话定位")]
for i, (t, h, d) in enumerate(shots):
    y = Cm(3.4 + i * 1.72)
    text(s, Cm(1.8), y, Cm(5.2), Cm(0.9), t, 14, ACCENT, True)
    text(s, Cm(7.2), y, Cm(6.4), Cm(0.9), h, 16, FG, True)
    text(s, Cm(13.6), y, Cm(15), Cm(0.9), d, 14, DIM)
text(s, Cm(1.8), Cm(12.4), Cm(28), Cm(2.0),
     "拍摄要点：固定机位 + 俯视补拍；拆腿镜头一镜到底不剪辑；每个功能只演示一次成功即可，失败重拍。",
     12, WARN)
notes(s, "40 秒。\n"
         "视频按五个镜头走，严格控制在五分钟、一百兆以内。\n"
         "最关键的是第三个镜头：拆腿。一定一镜到底，不剪辑——评委看的就是“真的拆了还能走”。\n"
         "吐丝垂降这个功能我们主动砍掉了：整机吊在单线上，线或锚点失效就是砸机，而它对容错这个核心卖点没有贡献。"
         "省下的两天全投在容错调试上。")

# ---------------------------------------------------------------- 11 收尾
s = slide()
text(s, Cm(1.8), Cm(4.2), Cm(28), Cm(1.2), "答辩可能被问的三件事，我们先回答", 14, ACCENT, True)
bullets(s, Cm(1.8), Cm(5.4), Cm(29), Cm(7), [
    ("和宇树的四足比优势在哪？", "不比性能，比可解释、可复现、可拆解：整机不到六百元，代码全开源，容错算法能一行行看懂。"),
    ("12 天做出来的东西可靠吗？", "不给形容词，给数据：连续运行时长、1 m 直行偏移、拆腿成功次数，全部实测记录。"),
    ("拆两条腿真的都能走？", "不能。28 种组合里 3 种保持四足、24 种降波状、1 种必须趴下——这张表我们放在文档里。"),
], size=16, gap=16)
notes(s, "40 秒。\n"
         "最后三句话。\n"
         "第一，我们不跟商业四足比性能，比的是能不能被一个学生复现、能不能讲清楚每一行。\n"
         "第二，可靠性用数据说话，不用形容词。\n"
         "第三，我们不夸大——拆两条腿不是都能走，我们把边界写进了文档。\n"
         "谢谢各位评委。")

prs.core_properties.title = "仿生八足蜘蛛机器人 · 答辩演示"
prs.core_properties.author = "项目组"
prs.core_properties.subject = "东软教育杯 人工智能应用赛道"
prs.save(OUT)
print("saved:", OUT, "slides:", len(prs.slides))
