# -*- coding: utf-8 -*-
"""生成《3D 打印与装配说明》。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm, Pt

from rpt_lib import BULLET, GREY, H1, H2, NAVY, P, SONG, callout, new_doc, sf, table

BASE = os.path.dirname(os.path.abspath(__file__))
PREV = os.path.join(BASE, "cad", "preview")
OUT = os.path.join(BASE, "3D打印与装配说明.docx")

doc = new_doc()


def figure(path, caption, width=14.0):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(6)
    p.paragraph_format.space_after = Pt(2)
    p.paragraph_format.keep_with_next = True
    p.add_run().add_picture(path, width=Cm(width))
    c = doc.add_paragraph()
    c.alignment = WD_ALIGN_PARAGRAPH.CENTER
    c.paragraph_format.space_after = Pt(8)
    r = c.add_run(caption)
    sf(r, SONG, 10, False, GREY)


p = doc.add_paragraph()
p.paragraph_format.space_before = Pt(26)
p.paragraph_format.space_after = Pt(4)
r = p.add_run("3D 打印与装配说明")
sf(r, "黑体", 24, True, NAVY)
p = doc.add_paragraph()
p.paragraph_format.space_after = Pt(14)
r = p.add_run("仿生八足蜘蛛机器人 · 结构件 v1（2026-11）")
sf(r, SONG, 11, False, GREY)

callout(doc, [
    ("这份文件解决三件事", True, NAVY, 11.5),
    ("① STL 从哪来、怎么打印；② 6 种零件怎么装成一台能站的样机；③ 尺寸与代码里的几何参数怎么对应——"
     "改参数后重跑脚本即可重新出图，不用手工改模型。", False, None, 10.5),
])

H1(doc, "一、零件清单")
P(doc, "全部 STL 位于 cad/stl/，为毫米单位、底面贴热床（z = 0）。"
       "所有零件自检为闭合流形（每条边恰被两个三角形反向共用），可直接导入切片软件。")
table(doc, "表 1　零件清单与用量",
      ["文件名", "名称", "数量", "体积 mm³", "估重 g", "备注"],
      [
          ["base_plate.stl", "底盘 120×70×3", "1", "24 931", "29", "8 处舵机支架位 + 4 处电控位"],
          ["femur.stl", "大腿 59×12×4", "8", "2 796", "23", "股节，轴孔距 45 mm"],
          ["tibia.stl", "小腿 59×10×4", "8", "2 324", "19", "胫节，轴孔距 45 mm"],
          ["horn_adapter.stl", "舵盘转接 26×14×3", "8", "1 011", "10", "4×M2 贴舵盘 + 1×M2 接大腿"],
          ["foot.stl", "足端 16×11×3", "8", "501", "5", "底面贴 1 mm 硅胶"],
          ["tray.stl", "电控托盘 90×50×2.5", "1", "11 205", "14", "Pi Zero 2W + PCA9685 + 电池"],
          ["合计", "—", "34 件", "89 192", "约 100", "含支撑与失败余量按 ×1.15 备料 ≈ 115 g"],
      ],
      [4.2, 4.6, 1.6, 2.4, 1.8, 5.4],
      note="估重按 2 mm 壁厚 + 40% 填充估算；实际以切片软件为准。",
      align=["l", "l", "c", "c", "c", "l"], first_col_bold=True)

H1(doc, "二、打印参数")
table(doc, "表 2　建议切片参数",
      ["项目", "建议值", "说明"],
      [
          ["材料", "PLA（首选）/ PETG", "PLA 刚度好、尺寸稳定；PETG 更耐摔，但孔位需放大 0.1 mm"],
          ["层高", "0.20 mm", "首层 0.25 mm"],
          ["壁数 / 顶底", "3 壁 / 4 层顶底", "受力件不要用 2 壁"],
          ["填充", "40%（网格或立方体）", "底盘与腿可 50%"],
          ["支撑", "无需", "所有零件平放，孔为竖直通孔，不需要支撑"],
          ["打印方向", "板面贴床（z=0 朝下）", "孔轴竖直，保证孔径精度"],
          ["热床", "60 ℃ / 涂胶", "大平面件防翘边；底盘建议加 5 mm brim"],
      ],
      [3.4, 6.0, 7.0],
      align=["l", "l", "l"], first_col_bold=True)

P(doc, "打印后处理：全部孔为 Ø2.4 mm 的 M2 通孔，用 2.4 mm 钻头手工过一遍去除老鼠耳；"
       "孔口毛刺必须清掉，否则装配时螺丝会把层间撑裂。")

H1(doc, "三、尺寸与代码参数的对应")
P(doc, "结构件的关键尺寸不是随手定的，而是与 configs/robot.yaml 一一对应。下表是换算关系，改参数后按公式重出图即可。")
table(doc, "表 3　几何参数对照",
      ["部位", "代码参数", "数值", "结构件上的体现"],
      [
          ["机身长度", "body.half_length = 0.060", "120 mm", "底盘 120 mm（髋位在两端边缘）"],
          ["机身宽度", "body.half_width = 0.035", "70 mm", "底盘 70 mm"],
          ["髋位（前后）", "hips.x = ±0.052 / ±0.018", "±52 / ±18 mm", "底盘上 8 组 M2 孔的中心线"],
          ["髋位（左右）", "hips.y = ±0.027 / ±0.030", "±27 / ±30 mm", "支架孔位就取髋位本身（孔距小，不需要内移）"],
          ["股节长", "leg.femur = 0.045", "45 mm", "femur.stl 件长 59、轴孔距 45（孔距必须等于该参数）"],
          ["胫节长", "leg.tibia = 0.045", "45 mm", "tibia.stl 件长 59、轴孔距 45（孔距必须等于该参数）"],
          ["板厚", "—", "2.5–4 mm", "底盘 3 mm、腿 4 mm、托盘 2.5 mm"],
      ],
      [2.6, 6.2, 3.2, 5.4],
      note="注：腿的轴孔距 45 mm 必须等于 leg.femur / leg.tibia 参数；件长 59 mm，两端各留 7 mm 端头，保证孔边有 5 mm 以上的肉。",
      align=["l", "l", "c", "l"], first_col_bold=True)

H1(doc, "四、装配步骤")
P(doc, "按顺序装，不要跳步。第 2 步（舵机回中）如果放到后面做，八个舵盘会全部装歪，只能拆了重来。")

steps = [
    ("① 清孔与试装", "所有 M2 通孔（Ø2.4）过一遍钻头；先干装一遍大腿-小腿-足端，确认能自由转动再上螺丝。", "10 分钟"),
    ("② 舵机回中", "用标定脚本把 16 路全部打到 1500 µs（或舵机测试仪），再压舵盘。压盘前确认输出轴能自由回中。", "20 分钟"),
    ("③ 装支架", "标准 U 型支架固定在舵机两侧（M2×6 自攻或原配螺丝），共 8 套。", "30 分钟"),
    ("④ 支架上盘", "8 套支架用 M2×8 螺丝 + 尼龙锁紧螺母固定到底盘对应孔位，螺丝从下往上穿，螺母在上。", "30 分钟"),
    ("⑤ 装转接", "horn_adapter 用 4 颗 M2×6 自攻固定在舵盘上（孔距 10 mm 对角）；中心孔对准舵盘轴。", "20 分钟"),
    ("⑥ 组腿", "大腿-小腿-足端用 M2×10 螺栓 + 尼龙锁紧螺母连接，拧到“能转动但无轴向窜动”，不要拧死。", "40 分钟"),
    ("⑦ 上腿", "把组好的腿压到舵盘转接上（M2×8 穿过转接 (10,0) 孔锁到腿的端孔），8 条腿同法。", "30 分钟"),
    ("⑧ 电控托盘", "托盘用 M2 铜柱架在底盘上；树莓派与 PCA9685 用 M2.5 自攻或扎带固定（托盘孔为通用位，孔距不匹配时用扎带）。", "20 分钟"),
    ("⑨ 标定", "python tools/calibrate.py --pca9685，生成 configs/servo.yaml。", "15 分钟"),
    ("⑩ 站立调试", "先给 30% 幅度让腿慢速摆到站立位，观察是否有腿反向或干涉；再逐步加大。", "1 小时"),
]
table(doc, "表 4　装配顺序",
      ["步骤", "内容", "预计"],
      [[s[0], s[1], s[2]] for s in steps],
      [3.0, 11.4, 2.0],
      align=["l", "l", "c"], first_col_bold=True)

figure(os.path.join(PREV, "base_plate.png"), "图 1　底盘：20 个 M2 通孔（Ø2.4），8 处支架位（x = ±52 / ±18，y = ±27 / ±30，每处 2 孔、孔距 10）")
figure(os.path.join(PREV, "femur.png"), "图 2　大腿：两端 Ø2.4 轴孔，孔距 45 mm")

H1(doc, "五、装配要点与常见问题")
BULLET(doc, "**螺丝长度**：M2×6 用于 3 mm 板 + 螺母余量；M2×8 用于支架上盘；M2×10 用于腿部关节（4+4 mm 板厚 + 螺母）。"
            "螺丝过长会顶到舵机外壳。")
BULLET(doc, "**尼龙锁紧螺母**：所有转动关节必须用尼龙螺母或加螺纹胶，普通螺母走两步就松。")
BULLET(doc, "**孔位对不上**：先对照表 3 的髋位坐标（x = ±52 / ±18，y = ±27 / ±30）。底盘孔位关于中心对称，"
            "装反主要体现在腿的编号顺序上——按 L1→L4、R1→R4 从前到后装。")
BULLET(doc, "**舵机装反**：标定脚本扫端点时如果某一路行程特别小或电流立刻超限，多半是舵机方向反了，"
            "把该路 inverted 改成 true 重新标定，不要拆机。")
BULLET(doc, "**腿装反**：所有腿的“长边朝外、足端朝下”。装反的腿在站立时会顶到相邻腿。")
BULLET(doc, "**底盘翘边**：大平面件建议加 brim；翘边会让 8 个支架不共面，站立时四足受力不均。")

H1(doc, "六、改参数后怎么重新出图")
P(doc, "结构件由 docs/cad/build_cad.py 参数化生成，几何参数直接写在脚本里并与 configs/robot.yaml 对齐。"
       "改动站高、腿长或髋位后，执行：")
P(doc, "python docs/cad/build_cad.py", indent=False)
P(doc, "即可重新生成全部 STL 与预览图，并自动做流形自检、输出零件清单与耗材估算。"
       "如果换用其他舵机，只需改 build_cad.py 里 base_plate 的支架孔距与 horn_adapter 的四个 M2 舵盘孔位，"
       "其余零件不变。注意 MG90S 与 SG90 外形兼容但齿材不同：务必用金属齿的 MG90S，塑料齿一摔就崩。")

doc.save(OUT)
print("saved:", OUT)
