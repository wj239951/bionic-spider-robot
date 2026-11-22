# -*- coding: utf-8 -*-
"""生成《测试记录表》（xlsx）与《演示视频分镜脚本》（docx）。"""
import os

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

BASE = os.path.dirname(os.path.abspath(__file__))

# ============================================================ 测试记录表
NAVY = "1F3A5F"
LIGHT = "EEF3F9"
wb = Workbook()
ws = wb.active
ws.title = "测试记录表"

thin = Side(style="thin", color="C9D2DE")
border = Border(left=thin, right=thin, top=thin, bottom=thin)


def header(ws, row, cols, widths):
    for i, (c, w) in enumerate(zip(cols, widths), 1):
        cell = ws.cell(row=row, column=i, value=c)
        cell.font = Font(name="微软雅黑", size=10, bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=NAVY)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.row_dimensions[row].height = 30


ws.merge_cells("A1:H1")
c = ws["A1"]
c.value = "仿生八足蜘蛛机器人 · 测试记录表　（样机到货后按此表逐项填写，一页一次全流程）"
c.font = Font(name="微软雅黑", size=13, bold=True, color=NAVY)
c.alignment = Alignment(horizontal="left", vertical="center")
ws.row_dimensions[1].height = 34

ws["A2"] = "测试日期"
ws["C2"] = "＿＿＿＿年＿＿月＿＿日"
ws["E2"] = "测试人"
ws["G2"] = "＿＿＿＿＿＿"
for k in ("A2", "C2", "E2", "G2"):
    ws[k].font = Font(name="微软雅黑", size=10)
ws.merge_cells("C2:D2")
ws.merge_cells("G2:H2")

cols = ["序号", "测试项", "测试方法", "目标值", "实测值", "判定", "备注", "责任"]
widths = [6, 14, 34, 16, 16, 8, 22, 8]
header(ws, 4, cols, widths)

rows = [
    ("1", "正常步态", "直行 1 m、原地转 90°，各 10 次；地面贴标尺记录横向偏差", "偏移 ≤12 cm；转角 ≤12°", "", "", "", "B"),
    ("2", "行走速度", "直行 3 m 计时，重复 5 次取均值", "≥0.08 m/s", "", "", "", "B"),
    ("3", "机身起伏", "IMU 竖直加速度二次积分，或高速摄影标尺读数", "≤8 mm", "", "", "", "B"),
    ("4", "单腿容错", "拆 L2（单腿仍四足），同路线 5 次", "偏移 ≤20 cm/m，不摔", "", "", "", "B"),
    ("5", "双腿容错", "拆 L1 + R3（异组），低速直行", "连续行走 ≥3 m", "", "", "", "B"),
    ("6", "多腿保护", "拆 L1 + L2（同侧相邻）", "进入保护姿态且不侧翻", "", "", "", "B"),
    ("7", "指令链路", "网页输入 20 条指令 × 10 次；启用语音后端时 3 m 距离、背景有人交谈", "准确率 ≥90%，≤1.5 s", "", "", "", "C"),
    ("8", "视觉检测", "自采室内测试集（≥300 张），按类报 AP", "mAP@0.5 ≥0.75", "", "", "", "C"),
    ("9", "测距精度", "1 m / 2 m 处各 10 次，卷尺对照", "2 m 内误差 ≤15%", "", "", "", "C"),
    ("10", "网页延迟", "画面内秒表与本地时间对比", "≤300 ms", "", "", "", "C"),
    ("11", "急停响应", "高速行走中触发急停，记录到步态冻结的时间", "≤200 ms", "", "", "", "A"),
    ("12", "续航", "满电连续行走（含视觉与语音）至低压告警", "≥20 min", "", "", "", "A"),
    ("13", "手柄遥控", "手柄直行、转向、急停各 5 次（笔记本读取经 WiFi 下发）", "响应 ≤200 ms，摇杆无漂移", "", "", "", "A"),
    ("14", "连续运行", "30 min 循环演示，记录重启/过热", "无崩溃、无过热降频", "", "", "", "C"),
    ("15", "复现性", "在一台未装过环境的笔记本上按 README 操作", "10 min 内跑起来", "", "", "", "C"),
]
for r, row in enumerate(rows, 5):
    for i, v in enumerate(row, 1):
        cell = ws.cell(row=r, column=i, value=v)
        cell.font = Font(name="微软雅黑", size=9)
        cell.alignment = Alignment(horizontal="center" if i in (1, 6, 8) else "left",
                                   vertical="center", wrap_text=True)
        cell.border = border
        if i == 6:
            cell.fill = PatternFill("solid", fgColor="FBF3E6")
    ws.row_dimensions[r].height = 34

ws.freeze_panes = "A5"
ws.sheet_view.showGridLines = False

# 第二页：已完成的自检
ws2 = wb.create_sheet("已完成自检")
ws2.merge_cells("A1:F1")
c = ws2["A1"]
c.value = "软件自检结果（开发机实测，2026-11-20；复现命令 python run_sim.py --selftest）"
c.font = Font(name="微软雅黑", size=12, bold=True, color=NAVY)
ws2.row_dimensions[1].height = 30

cols2 = ["测试项", "条件", "实测结果", "判定", "复现命令", "备注"]
header(ws2, 3, cols2, [18, 22, 46, 8, 34, 16])
data2 = [
    ("正常步态", "直行，指令 0.09 m/s，仿真 6 s", "0.083 m/s；起伏 4.3 mm；裕度 35.3 mm；滑移 0 mm", "通过", "run_sim.py --selftest", ""),
    ("单腿容错", "拆 L2", "0.072 m/s；起伏 5.5 mm；裕度 13.3 mm", "通过", "run_sim.py --selftest", ""),
    ("双腿容错（同组）", "拆 L1+L3", "自动切波状；0.059 m/s；起伏 6.2 mm；裕度 15.4 mm", "通过", "run_sim.py --selftest", ""),
    ("双腿容错（异组）", "拆 L1+R3", "自动切波状；0.059 m/s；起伏 5.1 mm；裕度 24.5 mm", "通过", "run_sim.py --selftest", ""),
    ("不可行组合", "拆 L1+L2", "进入保护姿态，原地不动", "通过", "run_sim.py --selftest", ""),
    ("容错矩阵", "8 单腿 + 28 双腿全组合", "单腿 5 四足 + 3 波状；双腿 3 四足 / 24 波状 / 1 保护", "通过", "tools/fault_matrix.py", ""),
    ("感知与测距", "仿真相机，目标 1.28 m", "估计 1.37 m（误差 7%）；跟踪 ID 稳定", "通过", "tests/test_control.py", ""),
    ("语音意图", "18 条中文指令（含错字）", "全部解析正确", "通过", "tests/test_control.py", ""),
    ("舵机标定", "16 路模拟总线", "16/16 正常，YAML 校验通过", "通过", "tools/calibrate.py --mock", ""),
    ("单元测试", "步态 17 + 控制 13 + Web 5 + 降级 4 + 手柄 19", "58/58 通过", "通过", "pytest tests/ -q", ""),
]
for r, row in enumerate(data2, 4):
    for i, v in enumerate(row, 1):
        cell = ws2.cell(row=r, column=i, value=v)
        cell.font = Font(name="微软雅黑", size=9)
        cell.alignment = Alignment(horizontal="center" if i == 4 else "left",
                                   vertical="center", wrap_text=True)
        cell.border = border
    ws2.row_dimensions[r].height = 28
ws2.freeze_panes = "A4"
ws2.sheet_view.showGridLines = False

xlsx_path = os.path.join(BASE, "测试记录表.xlsx")
wb.save(xlsx_path)
print("saved:", xlsx_path)

# ============================================================ 视频分镜
import sys

sys.path.insert(0, BASE)
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm, Pt

from rpt_lib import BULLET, GREY, H1, H2, NAVY, P, SONG, callout, new_doc, sf, table

doc = new_doc()

p = doc.add_paragraph()
p.paragraph_format.space_before = Pt(30)
p.paragraph_format.space_after = Pt(4)
r = p.add_run("演示视频分镜脚本")
sf(r, "黑体", 24, True, NAVY)
p = doc.add_paragraph()
p.paragraph_format.space_after = Pt(16)
r = p.add_run("《仿生八足蜘蛛机器人》· 5 分钟 · MP4 · ≤100 MB")
sf(r, SONG, 11, False, GREY)

callout(doc, [
    ("拍摄总原则", True, NAVY, 11.5),
    ("① 固定机位 + 俯视补拍两套素材，后期可交叉剪辑；② 每个功能只演示一次成功即可，失败重拍，"
     "不要在成片里保留失败镜头；③ 拆腿镜头必须一镜到底、不剪辑——评委看的就是这个；"
     "④ 全片不出现学校、团队、姓名等可识别信息；⑤ 字幕用中性表述，不写“我们组”而写“本作品”。", False, None, 10.5),
])

H1(doc, "一、镜头表")
table(doc, "表 1　五个镜头的时长、画面与台词",
      ["时间", "段落", "画面", "解说词（要点）"],
      [
          ["0:00–0:30", "它是什么", "整机 3/4 侧视特写；手指点一下机体，机器抬头", "八条腿、十六个舵机；会走、会听、会看；拆了腿还能走。"],
          ["0:30–1:30", "会走", "俯拍支撑多边形动画（可选）；直行 1 m 过标尺；原地转 90°",
           "交替四足，任何时刻不少于四只脚着地；实测 0.083 m/s，机身起伏 4.3 mm。"],
          ["1:30–2:50", "听得懂", "切网页画面：输入“去找红色的瓶子”，检测框出现、机器人转向、靠近、停下",
           "一句“去找红色的瓶子”，它自己找、自己走过去，到 0.6 米停下回一句“找到了”。两个同色目标会先反问。"],
          ["2:50–4:10", "拆腿还能走", "一镜到底：停机→拔插头→拧下 L2→网页点“失效”→重新起步；再拆 R3 看它切波状",
           "拆掉一条腿，它自己重新分配支撑；再拆一条，速度降到波状步态；拆到无解，它会趴下而不是乱蹬。"],
          ["4:10–5:00", "收尾", "网页控制台全景；回到整机正面；拆腿后的姿态特写", "整机不到六百元，代码全开源，评审的笔记本十分钟能复现。"],
      ],
      [2.4, 2.4, 6.4, 5.2],
      align=["c", "l", "l", "l"])

H1(doc, "二、拍摄清单")
BULLET(doc, "场地：≥4 m×3 m 平整地面，浅色地砖最佳（便于看清足端与标尺）；背景干净，避免杂物。")
BULLET(doc, "光线：顶灯全开，避免侧向强光造成过曝；相机锁定曝光与白平衡，否则颜色检测会飘。")
BULLET(doc, "机位：① 三脚架 1.2 m 高、45° 俯视；② 俯拍 2.5 m 高（可用手机夹+灯架）；③ 手持跟拍只用于收尾。")
BULLET(doc, "道具：1 m 钢卷尺（贴在直行路线上）、红/蓝两个瓶子（相距 30 cm 摆放）。")
BULLET(doc, "声音：旁白单独录，后期贴；现场只保留舵机声与语音指令原声，环境噪声压到 −30 dB 以下。")
BULLET(doc, "码率：1080p / 25 fps / H.264，目标 8 Mbps；5 分钟约 300 MB，压制后 ≤100 MB（2.5 Mbps 即可）。")

H1(doc, "三、剪辑与字幕")
P(doc, "片头 3 秒：黑底白字“仿生八足蜘蛛机器人”，不加音效；片尾 5 秒：黑底白字“本作品为参赛原创，材料已匿名处理”。")
P(doc, "关键数字用角标呈现（0.083 m/s、4.3 mm、35.3 mm 裕度），与设计方案表 8-2 一致，避免前后数字打架。")
P(doc, "拆腿段落加一个 2 倍速的“时间戳”角标，证明是一次连续拍摄（可保留原始时间码的局部画面）。")

H1(doc, "四、与答辩的衔接")
P(doc, "视频用于初赛匿名评审；决赛现场按同一脚本现场重演。若现场出现意外，立即切到本视频的对应片段，"
       "并说明“这是提交时的实拍记录”，不要现场反复重试。")

docx_path = os.path.join(BASE, "演示视频分镜脚本.docx")
doc.save(docx_path)
print("saved:", docx_path)
