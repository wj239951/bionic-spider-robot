# 仿生八足蜘蛛机器人 · 软件部分

> 参赛作品《基于视觉识别与语音交互的仿生八足蜘蛛机器人系统》的软件实现。
> 当前状态：**步态、容错、感知、指令意图、任务状态机、舵机标定、手柄映射全部可运行**，
> 284 项自动测试全绿；无第三方依赖即可跑完整演示（numpy + Pillow）。

## 30 秒跑起来

本机已经建好 `.venv` 并装齐核心依赖（Python 3.14.6）。直接用 `run.cmd`：

```bat
run.cmd --selftest       数值自检 + 环境报告（10 秒出结果）
run.cmd --web            浏览器打开 http://127.0.0.1:8000（默认只绑本机）
run.cmd --web --host 0.0.0.0 --token abc123   局域网/手机访问（建议带 token）
run.cmd --gif assets\demo.gif            录“拆腿容错”演示
run.cmd --gif-dual assets\demo_voice.gif 录“语音找物”双画面演示
```

不想用 run.cmd 就手动激活：

```bash
.venv\Scripts\activate
python run_sim.py --selftest
python tools/calibrate.py --mock
pytest tests/ -q
```

换一台机器重建环境：

```bash
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

> 依赖分两档：核心只要 `numpy` + `pillow`；`pyyaml` / `onnxruntime` / `opencv-python` / `sherpa-onnx` 装了自动启用
> 对应后端，没装就退回内置实现（YAML 极简解析、颜色检测、文字输入），**任何一档都能跑完整演示**。
> 手柄桥接需要 `pygame`（Python 3.14 上装 `pygame-ce`，提供同名 `pygame` 模块）。

网页控制台里有：等距仿真画面、机器人第一人称画面（带检测框）、WASD 遥控、
点腿号“拆腿”、指令输入框（文字通道，含一键示例）、急停。
急停为锁存：解除需点“解除急停”（或手柄 B 键）；“复位”只重建机身与故障，不解急停。

遥测 `/api/state` 新增 `health`（ok/degraded/failed）与 `errors`（最近错误列表）：
渲染、相机、感知、ASR 任何一环降级都能在网页/接口里看见，不会出现“线程死了页面还正常”。
默认只监听 `127.0.0.1`；局域网演示用 `--host 0.0.0.0`，并建议加 `--token`（见上）。

## 已验证的数字

`python run_sim.py --selftest` 输出（本机实测）：

| 情况 | 步态 | 速度 | 机身起伏 | 最小支撑裕度 | 滑步 |
|---|---|---|---|---|---|
| 正常 | 交替四足 | 0.083 m/s | 4.3 mm | 35.3 mm | 0 |
| 拆 1 条腿（L2） | 交替四足 | 0.072 m/s | 5.5 mm | 13.3 mm | 0 |
| 同组拆 2 条（L1+L3） | 波状（自动降级） | 0.059 m/s | 6.2 mm | 15.4 mm | 0 |
| 异组拆 2 条（L1+R3） | 波状（自动降级） | 0.059 m/s | 5.1 mm | 24.5 mm | 0 |

- **容错能力矩阵**见 [`assets/容错能力矩阵.md`](assets/容错能力矩阵.md)：8 种单腿失效全部可走（L1/L4/R2 降到波状，L1 临界），
  28 种双腿组合里 3 种保持四足、24 种降到波状、**1 种（L1+L2）必须趴下**。
- **感知链路**：仿真相机 → 颜色连通域检测 → IoU+中心距跟踪 → 单目测距。
  1.28 m 处的红瓶子，测距误差 <10%，跟踪 ID 跨帧稳定。
- **语音意图**：18 条中文指令（含 ASR 错字“向钱走”）全部解析正确。

## 模块

```
spider/
├─ run_sim.py                入口：--web / --gif / --gif-dual / --selftest
├─ configs/
│   ├─ robot.yaml            整机几何（髋位、腿长、站高、分组）
│   ├─ gait.yaml             步态参数（周期、占空比、步幅、容错增益）
│   ├─ plan.yaml             离线 NL→Plan（默认 enabled: false / mode: shadow）
│   ├─ plan_system_prompt.txt 与数据集逐字一致的 system prompt 副本
│   └─ servo.yaml            16 路舵机标定结果（由 calibrate.py 生成）
├─ srobot/
│   ├─ config.py             极简 YAML（无 PyYAML 时自动回退）
│   ├─ geom.py               凸包 / 点在多边形内 / 带符号距离
│   ├─ legs.py               单腿运动学（正解、逆解、膝角、弹簧规格）
│   ├─ gait.py               步态引擎（相位、足端轨迹、容错、稳定性）
│   ├─ render.py             等距渲染 + 检测框叠加
│   ├─ sim.py                仿真世界（线程、感知调度、遥测、双路视频）
│   ├─ web.py                网页控制台（标准库 http.server + MJPEG）
│   ├─ hal/
│   │   ├─ camera.py         仿真相机 / USB 相机（针孔投影）
│   │   ├─ servo.py          PCA9685 / Mock 舵机总线
│   │   └─ gamepad.py        手柄映射（Xbox 布局，死区 + 二次曲线）
│   ├─ perception/
│   │   ├─ detector.py       颜色连通域检测器 / YOLOv8n-ONNX 检测器
│   │   ├─ router.py         四级降级路由（远程→本地 ONNX→颜色→无视觉）
│   │   └─ __init__.py       跟踪、单目测距、感知流水线
│   ├─ speech/
│   │   ├─ intent.py         动作+目标+颜色槽位解析，编辑距离兜底
│   │   ├─ asr.py            sherpa-onnx / 文字输入降级
│   │   └─ tts.py            piper / 静音降级
│   ├─ plan/                 规则优先、模型兜底的 NL→Plan（默认不加载模型）
│   │   ├─ schema.py         数据集契约移植 + 项目限幅
│   │   ├─ backend.py        Transformers+LoRA / llama-server / Null
│   │   ├─ runner.py         plan→Command 开环执行、取消、estop 抢占
│   │   └─ router.py         安全旁路→规则→异步模型→clarify
│   └─ control/task.py       任务状态机、指令—视觉确认闭环（卷线状态保留但默认关闭）
├─ tools/
│   ├─ fault_matrix.py       生成容错能力矩阵
│   ├─ calibrate.py          16 路舵机自动标定（支持 --mock）
│   ├─ gamepad.py            手柄 HTTP 桥接（pygame 读取 → /api/cmd）
│   ├─ replay_plans.py       v13 gold plan 回放（不加载模型）
│   └─ remote_detector.py    笔记本远程检测协处理（UDP 回传目标）
├─ tests/                    284 项自动测试
└─ assets/                   演示 GIF、能力矩阵
```

## 三个关键设计决定（与 v2.0 方案不同的地方）

**1. 腿的模型：2 主动自由度 + 1 个被动膝角。**
方案 6.1 既给刚性定长解 `θ2 = arctan(−z/r)`，又说“足端到髋的距离由被动弹簧自适应”，二者不能同时成立。
本实现按后者建模：`L(δ) = √(a²+b²+2ab·cosδ)`，先由目标点求所需 `L`，再解 `δ`，
最后 `θ2 = atan2(−z, r) − α(δ)`。超出膝角行程时 `ik()` 会返回 `sag`（毫米），
这就是真机上会看到的足端误差。

**2. 机身高度不是常数，由支撑腿几何决定。**
单连杆腿的足端被约束在以髋为球心的球面上，`z = √(L₀²−r²)`。
站高 55 mm、半径 57.9 mm 时，25 mm 步幅下起伏只有 **4.3 mm**；把站高降到 30 mm 就涨到 13 mm 以上。
**机身做矮会让走路变成蹦跳**——这是结构尺寸的硬约束。

**3. 步态切换用“支撑多边形是否包含重心”判据。**
拆腿后不是简单删相位：
① 算两组各自的多边形裕度（静态）；② 让同构引擎试跑两圈取真实最小裕度（动态）；
③ 不过就切波状步态；④ 连波状都不行就进保护姿态。
结果就是上面那张矩阵——和“拆 1~2 条腿仍能走”的宣传语不完全一致，答辩要按矩阵讲。

## 语音与感知怎么演示

1. 网页里点“找红瓶子”或打字“去找红色的瓶子”；
2. 意图解析成 `(SEEK, bottle, red)`，状态机切 SEEK；
3. 相机画面里出现检测框，状态机按偏角转向、按距离前进；
4. 距离到 0.6 m 停下并回执“找到了”；
5. 若同时看到两个同色目标，会先反问“是左边那个吗？”，回答“是/不是”切换候选。

识别后端在 `srobot/speech/asr.py`：装了 `sherpa-onnx` 并接入麦克风采集（向 `feed()` 送 16 kHz PCM）即为语音通道；
默认走文字输入。检测后端同理：`perception.backend: onnx` + 模型路径即可换成 YOLOv8n。

### 整机自主（不接笔记本）

麦克风采集环在 `srobot/speech/mic.py`：`arecord` 读 16 kHz 裸流 → 按 100 ms 分帧 →
能量 VAD（预卷 300 ms、拖尾 500 ms）→ `asr.feed()`。`mic.vad: false` 时没有“拖尾结束”信号，
改为按 `end_window_ms`（默认 3000 ms）切句后再整句上传（HttpAsr 靠这个信号发请求）。
零新依赖；缺 `arecord` 或缺模型时自动退回文字通道并打印原因，不会崩。
开关在 `configs/speech.yaml` 的 `mic.enabled`，
或命令行 `run_sim.py --web --speech`；遥测 `speech.mic` 段能看到电平、喂块数、是否在说话。

完整自主链路：

```
USB 相机 → OnnxDetector(YOLOv8n) 或颜色阈值 ─┐
USB 麦 → arecord → EnergyVad → sherpa 流式中文 → 意图解析 ─┴→ 任务机 → 步态 50 Hz → PCA9685
```

`configs/perception.yaml` 选检测器（`color` 零依赖 / `onnx` 本地推理），`configs/speech.yaml` 选 ASR 与麦克风。
笔记本只剩"开浏览器看遥测"这一可选角色。

### 离线 NL→Plan（规则优先、模型兜底）

规则 `IntentParser` 命中时直接执行；只有返回 `unknown` 才异步问模型。急停/刹车/别动/危险/断电
等安全词与规则命中一样永不经过模型；模型给出的 `estop` 只是一次额外请求，仍走
`SimWorld._set_estop`（task/eng/舵机回中），不替代任何既有安全链。

- **默认关闭**：`configs/plan.yaml` 是 `enabled: false`、`mode: shadow`，非紧急指令行为与
  接入前一致；语音急停/刹车/危险/断电等安全词仍直接触发 `_set_estop`（不经模型）；
- **开关**：`--plan-mode off|shadow|enforce`（shadow 只记录不执行）
  与 `--plan-backend transformers|llama_server`；
- **二次校验**：数据集 `validate_output` 移植 + 项目限幅（vx≤0.085、vy≤0.05、wz≤0.90、
  distance≤0.5、angle≤180、estop 仅单步、终态动作只能末步），非法一律回 clarify，不裁剪执行；
- **不阻塞控制回路**：单 worker 线程池异步推理，`poll()` 不取 `SimWorld.lock`，超时 4 s 丢弃
  并回 clarify；同一时刻只允许 1 个推理在途，失败熔断后回纯规则；
- **模型设置与评测一致**：贪心解码、`enable_thinking=False`、`max_new_tokens=192`，
  system prompt 为 `configs/plan_system_prompt.txt`（与数据集逐字一致）；
- **回放**：`python tools/replay_plans.py` 用 v13 的 175 条 gold plan 验证 Runner 可执行率，
  不加载模型、不写临时文件。

当前交付为 P0 + P1（模块/单测/回放 + shadow）；`enforce` 代码路径已实现但默认不启用。
Pi 5 上的 TTFT/RSS/温度、真实 I2C 与 GGUF 量化精度仍需实机复测。

### 让机器人开口（TTS）

`srobot/speech/tts.py` 提供四个后端，`backend: auto` 会按 **piper → sherpa → edge → espeak** 挑第一个能用的，
全都不可用时退回 `null`（只把话显示在网页上）。任何一层报错都自动往下落，不影响动作。

- **piper**（推荐）：本地神经 TTS，中文一句话 0.2–0.5 s，离线可用
- **sherpa**：和识别共用 `sherpa-onnx` 包，全离线
- **edge-tts**：在线、免 key、音色最自然，但断网失效
- **espeak-ng**：几 MB，"机器人腔"，永远能响

`say()` 只入队**立刻返回**，合成和播放都在独立线程 —— 步态是 50 Hz 的，TTS 阻塞会直接让腿卡顿。
队列默认只留 2 句，多了丢最旧的（宁可少说，不能卡步）。遥测 `speech.tts` 段能看到播放数、丢弃数、错误。



## 感知降级（四级）

现场最怕“某个环节挂了整机不动”。视觉走一条四级降级链，谁挂了自动滑到下一档，
当前档位实时显示在网页“感知档位”一栏：

| 档位 | 用什么 | 触发条件 | 帧率参考 |
|---|---|---|---|
| ① 远程模型 | 笔记本跑 YOLOv8n，UDP 回传目标 | 收到数据且 1.2 s 内持续 | 30+ fps（笔记本 GPU） |
| ② 本地模型 | 树莓派跑 ONNX | 模型存在且未失败 | 较低（Zero 2W 建议走远程） |
| ③ 本地颜色 | 颜色连通域（零依赖） | 永远可用 | 20+ fps |
| ④ 无视觉 | 目标列表为空 | 上面全挂 | — |

用法（两行）：

```bat
run.cmd --web --remote-port 9101
python tools\remote_detector.py --robot http://<机器人IP>:8000 --port 9101
```
笔记本这边一停，机器人 1.2 秒内自动退回本地颜色检测；恢复后自动切回远程。
遥控、语音、步态各自也有降级：语音 sherpa→文字→按钮，步态 四足→波状→保护。

## 手柄遥控

两种读法，映射完全一致（Xbox 布局：左摇杆前进/横移、右摇杆转向，A 急停、B 解除、X 恢复故障腿）：

```bat
rem 笔记本（Windows/macOS/树莓派桌面）：pygame 读取，需 pygame 或 pygame-ce
python tools\gamepad.py --list
python tools\gamepad.py --robot http://<机器人IP>:8000

rem 树莓派无桌面：直接读 /dev/input/js0，零依赖（仅标准库）
python tools/gamepad.py --js0 --robot http://127.0.0.1:8000
python tools/gamepad.py --js0 --calibrate     rem 打印原始 js 轴号/键号
```

`--js0` 走 `srobot/hal/gamepad.py` 的 `Js0Reader`：解析 Linux `js_event`（8 字节），
默认按 xpad 轴号重映射（右摇杆 X 在 js 轴 3）；别的驱动可用 `--axis-map 0:0,1:1,2:2,3:3` 纠正。
解析逻辑（`JsState`）有 9 项合成字节单测，不需要真实手柄；真机设备读取需在树莓派上验证。

## 舵机接入（真机）

树莓派上 PCA9685 的接线与部署见 `deploy/README.md`。软件侧三步：

1. **启用**：`configs/servo.yaml` 的 `servo.enabled` 必须是 `true`，且必须写
   `backend: pca9685`；只写 `enabled` 不写 `backend` 会回落到 MockBus（启动日志有 warning），
   现象同样是“仿真在动、舵机完全不动”。
2. **标定**：`python tools/calibrate.py --pca9685 --i2c 1`。PCA9685 **没有电流采样**，
   脚本不会假装扫到了机械限位——它写 700–2300 µs 的保守值并以退出码 2 结束。
   真机必须人工小幅微调 `min_us/max_us`，再 `python tools/calibrate.py --check` 确认。
3. **反装**：某一路装反了用 `--invert 1,3`（按通道号）重新生成，写进 `inverted: true`，
   运行期 `servo_bridge` 会取反角度。

`--mock` 生成的 620–2380 只是仿真产物，**不要直接拿去驱动真舵机**：行程偏宽会顶住机械限位、
持续堵转发热。急停时序（`safety.estop_ms=200`）与真实行程都必须在真机上复测。

### 模型文件路径

配置里的 `models/...` 会在启动时锚到项目根（`run_sim.py` 的 `_resolve_models`、
`tools/face_enroll.py` 的 `_abs_models`），所以从任意 CWD 启动都能找到模型；
自己写脚本直接调 `SimWorld` 时仍需保证 CWD 在 `spider/`，或传绝对路径。

## 参数怎么调

改 `configs/` 里的 YAML，不用动代码：

| 参数 | 含义 | 现在 | 调大的后果 |
|---|---|---|---|
| `cycle` | 步态周期 | 0.50 s | 越慢越稳，速度线性下降 |
| `duty` | 支撑相占比 | 0.60 | 越接近 1 越稳、越慢；0.5 会失去四足支撑 |
| `stride_max` | 单步步幅 | 25 mm | 越大越快，机身起伏按平方增长 |
| `stand_height` | 站高 | 55 mm | 越高起伏越小，但重心越高 |
| `fault_*` | 失效降速系数 | 0.85 / 1.25 | 越大越保守 |

速度上限不是拍脑袋：`v = stride_max / (duty × cycle)` = 25/(0.6×0.50) ≈ 0.083 m/s。
想更快只有三条路——加步幅（受膝角与起伏限制）、加频率（受舵机速度限制）、换腿结构。

## 已知限制（别在答辩时被问住）

1. 仿真是**运动学**的：假设足端能精确到位、被动膝角能提供规划所需的腿长。真机上有几毫米误差与机身俯仰摆动。
2. 仿真相机按针孔模型把场景物体投影成像素，检测器吃的是真像素，但它毕竟不是真实光照与纹理；
   换真机时把 `camera.source` 改成 `usb` 即可，上层不动。树莓派 CSI 排线相机需以 `libcamerify` 兼容层启动，或改用 USB 相机。
3. 0.083 m/s 已接近这套腿长/站高的上限，1 米约 12 秒——演示场地按 2×3 米准备，别承诺“跑得快”。
4. 颜色检测器只认 4 种高饱和色；换成 YOLOv8n 后类别才真正打开。
5. 真机舵机链路只做了桌面可验证的部分（50 Hz 抽稀、限位夹紧、急停回中）；真实行程、堵转电流、
   200 ms 急停时序与 systemd 下 `arecord` 释放都需要在树莓派上复测，见 `deploy/README.md` 的排查表。
