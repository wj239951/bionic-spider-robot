# 仿生八足蜘蛛机器人 · Bionic Octopod Spider Robot

一台 1/4 缩比、八腿十六舵机的小型仿生蜘蛛机器人：**能自己走、能看、能听、能认人、会说话**，
全部决策在本机完成，不依赖外部计算机。

```
步态仿真 + 容错      8 腿 / 16 舵机，拆掉两条腿仍能走（自动切波状步态）
视觉                 颜色检测 / YOLOv8n ONNX（本地）/ 远程协处理，四级降级
语音                 麦克风 → VAD → sherpa-onnx 流式中文（或云端 ASR）→ 意图解析
离线 NL→Plan        规则优先、模型兜底（默认关闭，shadow/enforce 可选）
人物记忆             给遇到的人建档（特征向量），认得"又见面了"
语音合成             piper / sherpa / edge-tts / espeak 四档降级
状态屏               1.3" OLED：任务、日志流、告警
```

![拆腿容错演示](spider/assets/demo.gif)

## 快速开始

```bash
# 只需要 numpy + pillow 就能跑起来（其余依赖装了自动启用）
pip install numpy pillow
python spider/run_sim.py --selftest        # 10 秒输出全部关键指标
python spider/run_sim.py --web             # 浏览器打开 127.0.0.1:8000
python -m pytest spider/tests -q           # 284 项自动测试
```

> 离线 NL→Plan 默认关闭；需要时用 `python spider/run_sim.py --web --plan-mode shadow`
> （只记录不执行）或 `enforce`（执行，需模型后端就绪）。详见 `spider/README.md`。

真机（树莓派 5）：

```bash
sudo apt install alsa-utils                # arecord / aplay
pip install -r spider/requirements.txt     # onnxruntime / opencv / sherpa-onnx 取消注释即可
python spider/run_sim.py --web --speech --display
```

## 实测指标（步态自检）

| 情况 | 步态 | 速度 | 起伏 | 最小稳定裕度 | 滑移 |
|---|---|---|---|---|---|
| 正常 | 交替四足 | 0.083 m/s | 4.3 mm | 35.3 mm | 0 |
| 拆 1 条腿（L2） | 交替四足 | 0.072 m/s | 5.5 mm | 13.3 mm | 0 |
| 同组拆 2 条腿 | 波状 | 0.059 m/s | 6.2 mm | 15.4 mm | 0 |
| 异组拆 2 条腿 | 波状 | 0.059 m/s | 5.1 mm | 24.5 mm | 0 |

28 种双腿组合全部扫过：3 组仍可四足、24 组降为波状、1 组（L1+L2）进入保护姿态。

## 目录结构

```
spider/
├─ run_sim.py            入口：--web / --gif / --selftest
├─ configs/              robot.yaml（几何）gait.yaml（步态）plan.yaml（NL→Plan）等
├─ srobot/
│  ├─ legs.py gait.py    单腿运动学、步态引擎、容错分级
│  ├─ sim.py web.py      仿真世界、网页控制台（MJPEG + 接口）
│  ├─ hal/               相机（合成/USB/CSI）、PCA9685 总线、手柄、状态屏
│  ├─ perception/        检测、跟踪、单目测距、降级路由、人脸
│  ├─ speech/            ASR、麦克风采集、意图解析、TTS
│  ├─ cloud/             云端 ASR / LLM 意图（可选加速档，失败自动退回本地）
│  ├─ memory/            人物记忆（在线聚类 + 持久化）
│  ├─ plan/              NL→Plan 契约、异步模型路由、开环执行与急停让路
│  └─ control/           任务状态机
├─ tools/                容错矩阵、舵机标定、手柄、视觉基准、人脸登记、plan 回放
├─ tests/                284 项测试
└─ deploy/               systemd 自启 + 联网/热点配置说明

docs/
├─ 设计方案-v2.2.docx    参赛设计文档（含审查报告 14 条修正）
├─ 答辩PPT.pptx          11 页，每页备注是逐字讲稿
├─ 可行性审查报告.pdf
├─ 3D打印与装配说明.docx
├─ build_*.py            文档由脚本生成（改内容改脚本，别手改 docx）
└─ cad/
   ├─ build_cad.py       零依赖"板 + 孔"生成器（当前交付件）
   ├─ build_cadquery.py  CadQuery 参数化重建（圆角/倒角/减重槽）
   └─ build_fit.py       按真实硬件尺寸建模（Pi 5 / PCA9685 / 相机 / 电池）

打印交付包/               整板 STL、单件 STL、排版图、现场打印单
```

## 设计要点

**接口先行**：相机、麦克风、舵机、手柄全部抽象成接口，仿真与真机可替换。
**处处可降级**：视觉四级、语音三档、TTS 四档、人物记忆可关 —— 任何一环缺失都只是"笨一点"，不是"瘫痪"。
**不写死数字**：结构件、文档、图表全部由脚本生成，改 `configs/*.yaml` 重跑即可。

## 文档

| 文件 | 内容 |
|---|---|
| [`docs/设计方案-仿生八足蜘蛛机器人系统-v2.2.docx`](docs/) | 完整设计方案（1/4 缩比版） |
| [`docs/答辩PPT-仿生八足蜘蛛机器人.pptx`](docs/) | 演示用，备注里是讲稿 |
| [`docs/3D打印与装配说明.docx`](docs/) | 零件清单、切片参数、10 步装配 |
| [`docs/测试记录表.xlsx`](docs/) | 15 项待测 + 10 项已完成自检 |
| [`采购清单-型号版.md`](采购清单-型号版.md) | 硬件型号与数量 |
| [`采购方案-第一批.md`](采购方案-第一批.md) | 分两批采购 + 到货验收流程 |
| [`恢复说明.md`](恢复说明.md) | 换机恢复记录、环境坑与对策 |
| [`docs/评审修复说明.md`](docs/评审修复说明.md) | 两份代码评审的修复清单、本地验证结果、实机联调待办 |

## 隐私

- 人脸相关功能**默认关闭**；开启后只在本机保存特征向量，不存照片，`models/people.json` 已被 `.gitignore` 排除。
- 云端 ASR / LLM 是可选项，默认 `enabled: false`；断网或未配置时全部走本地链路。

## 许可

MIT License（见 `LICENSE`）。如需更换请自行修改。
