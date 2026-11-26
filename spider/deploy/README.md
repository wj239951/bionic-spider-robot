# 树莓派 5 联网与"脱离外部依赖"部署说明

> 结论先说：**笔记本可以不接，路由器也可以不需要，云 API 也可以关掉。** 三个层次的依赖可以分别切断。

---

## 一、联网的三种方式（按"独立性"排序）

### 方式 A：接路由器（最稳，答辩/调试首选）

Pi 5 自带 **802.11ac 双频 WiFi + 千兆网口**，不需要任何 USB 网卡。

```bash
# 有屏幕键盘的一次性配置
sudo raspi-config        # System Options → Wireless LAN → 输 SSID/密码
# 或者用 NetworkManager（Bookworm 默认）
sudo nmcli device wifi connect "你的WiFi名" password "密码"
```

有线更省事：网线插上自动 DHCP。

### 方式 B：手机开热点（无路由器场合）

机器人连手机热点，手机浏览器打开 `http://<Pi的IP>:8000` 看遥测。适合户外演示。

### 方式 C：机器人自己当热点（**完全不依赖任何外部网络**）

Pi 5 广播自己的 WiFi，手机/笔记本直连它：

```bash
# NetworkManager 一行开热点（Bookworm）
# 不要使用 12345678；先生成强密码替换 <强密码>
sudo nmcli device wifi hotspot ifname wlan0 ssid spider password "<强密码>"
# 连上后浏览器打开 http://10.42.0.1:8000/?token=<强随机令牌>
```

要做成开机自动开热点：

```bash
sudo nmcli connection add type wifi ifname wlan0 con-name spider-ap autoconnect yes \
     ssid spider wifi-sec.key-mgmt wpa-psk wifi-sec.psk "<强密码>" \
     ipv4.method shared ipv4.addresses 10.42.0.1/24
```

> 这种方式下**没有任何外部设备参与**：机器人自己发 WiFi、自己跑网页服务、自己决策。

### 不知道 IP 怎么办

装 `avahi-daemon`（Bookworm 自带）后，用主机名访问，不用查 IP：

```
http://raspberrypi.local:8000
```

---

## 二、能脱离到什么程度：三层依赖分别看

| 层次 | 能不能不要 | 怎么做 | 代价 |
|---|---|---|---|
| **笔记本** | ✅ 已经不需要 | 决策/步态/网页服务全在 Pi 上；手机只是遥控器 | 无 |
| **路由器/互联网** | ✅ 可以不要 | 用上面「方式 C」自己开热点；或直接 HDMI 接屏用 | 无 |
| **云 API** | ✅ 可以不要 | `speech.yaml` 的 `cloud.enabled: false`，ASR 用 sherpa、TTS 用 piper、视觉用本地 onnx | 识别准确率略降、YOLO 帧率低一些 |

### 完全离线配置（三行）

```yaml
# configs/speech.yaml
asr:  { backend: sherpa-onnx, model_dir: models/sherpa-onnx-streaming-zipformer-bilingual-zh-en }
tts:  { backend: piper, piper_model: models/piper/zh_CN-huayan-medium.onnx }
cloud: { enabled: false }
```

```yaml
# configs/perception.yaml
detector: { backend: onnx, model: models/yolov8n.onnx, input_size: 320 }
```

### 本地 vs 云 的能力差（Pi 5 4 GB，估算值需实测）

| 环节 | 全本地 | 走云 | 差在哪 |
|---|---|---|---|
| 语音识别 | sherpa 流式，错字略多 | Whisper 类，明显更准 | 准确率 / 方言 |
| 自然语言 | 规则匹配（18 条指令） | 大模型，能听懂绕弯的话 | 泛化能力 |
| 语音合成 | piper，自然度中等 | edge-tts，接近真人 | 音色 |
| 视觉 | YOLOv8n 320，约 22 ms/帧 | 云视觉 300–800 ms/次 | 延迟反而云更慢 |

**推荐做法**：平时全本地跑（断网也能演示），把云当"听不懂时的第二意见"——现在的代码就是这个顺序（先规则，规则认不出才问云端）。

---

## 三、开机自启（不用笔记本、不用手动敲命令）

```bash
sudo cp deploy/robot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now robot
journalctl -u robot -f          # 看日志
```

服务里已包含：等网络就绪、失败自动重启、工作目录与虚拟环境固定。

---

## 四、常驻 NL→Plan 推理服务（llama-server，可选）

> **未验证**：以下命令属于部署步骤，本仓库的开发机没有安装 `llama-server`，
> 也没有 Pi 上的实测数据；请先在目标机上用 `/health` 和一条真实指令确认。

`plan.enabled: false`（默认）时完全不需要这一节。要开启模型兜底时：

### 4.1 模型格式

`transformers` 后端读 HF 目录（`base_model` + `adapter`）；`llama_server` 后端读
**GGUF 单文件**，需要用 llama.cpp 的 `convert_hf_to_gguf.py` 转换并量化（Q4_K_M 是
速度/体积的常用折中）。这一步只是格式转换与量化，**不涉及训练/微调**。

### 4.2 常驻启动（前台验证用）

```bash
cd /home/pi/BISAI/spider
/home/pi/llama.cpp/llama-server \
  -m /home/pi/BISAI/spider/models/qwen3-0.6b.Q4_K_M.gguf \
  --host 127.0.0.1 --port 8080 -c 2048 -np 1 -t 4 \
  --cache-type-k q8_0 --cache-type-v q8_0
```

- `--host 127.0.0.1`：只监听本机，网页/局域网无法直接打到推理端口。
- `-np 1`：单并发，与 router 的“同一时刻 1 个在途推理”对齐；多并发会抢内存。
- `-c 2048`：system prompt + 用户句 + 192 token 输出的上限；不够会直接被服务端截断。
- `--cache-type-k/v q8_0`：KV cache 量化，省内存（如内存充足可去掉）。

### 4.3 开机自启（系统级单元）

与 `robot.service` 同级用系统级单元：**不要用 `systemctl --user`** —— Pi 未登录时
用户级单元不会启动（需要额外 `loginctl enable-linger`），开机自启容易“看着配了实际没跑”。

```bash
sudo tee /etc/systemd/system/llama-plan.service >/dev/null <<'EOF'
[Unit]
Description=llama-server for spider NL->Plan
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=pi
WorkingDirectory=/home/pi/BISAI/spider
ExecStart=/home/pi/llama.cpp/llama-server \
  -m /home/pi/BISAI/spider/models/qwen3-0.6b.Q4_K_M.gguf \
  --host 127.0.0.1 --port 8080 -c 2048 -np 1 -t 4
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now llama-plan
curl -s http://127.0.0.1:8080/health      # 期望返回 {"status":"ok"}
journalctl -u llama-plan -n 30 --no-pager
```

注意路径：本项目的真机目录是 `/home/pi/BISAI/spider`（见 `robot.service`），
模型放在该目录的 `models/` 下；若你的实际路径不同，三处（WorkingDirectory、
`-m`、`plan.yaml`）必须一起改。

### 4.4 与 `configs/plan.yaml` 的对应关系

| YAML | 作用 | 回滚 |
|---|---|---|
| `backend: llama_server` + `server_url` | 指向上面的常驻服务 | 改 `backend: transformers` 或 `enabled: false` |
| `warmup: true` | 启动后先发一条 1-token 请求，避免首条指令吃冷启动 | 改 `false` |
| `cache_prompt: true` | 请求体带 `cache_prompt: true`，复用固定 system prompt 的 prefill | 改 `false` |
| `json_mode: false` | 请求体带 `response_format: json_object`（服务端约束解码） | 改 `true` 开启；本地 schema 校验始终生效 |
| `max_stale: 2` | 超时后允许几个“已放弃但还在跑”的推理 | 改 `0` 退回旧语义 |
| `filler_text` / `filler_delay_s` | 推理慢时先补一句话（默认「我看看」） | `filler_text: ""` 关闭 |

**降级路径**：llama-server 挂掉时 `health=False`，router 直接走 clarify（规则/急停/手柄
不受影响）；把 `plan.enabled` 改回 `false` 或命令行加 `--plan-mode off` 即完全退回纯规则。

---

## 五、完全无屏幕时的排障

| 现象 | 先看什么 |
|---|---|
| 连不上网页 | `systemctl status robot`；`ss -ltnp \| grep 8000` |
| 没声音 | `aplay -l` 有没有声卡；`tts.backend` 是否配了能用的后端 |
| 语音没反应 | `arecord -l` 设备号；`speech.mic.device`；遥测里 `mic.level` 是否随说话跳动 |
| 舵机不动 | `i2cdetect -y 1` 看 PCA9685 地址（默认 0x40）；`servo.yaml` 里 `servo.enabled` 是否为 `true`、`servo.backend` 是否为 `pca9685`（缺省会回落 MockBus）；启动日志里有没有“servo.enabled 不是 true”或“未设置 servo.backend”的 warning |
| 舵机顶住/嗡嗡响 | `servo.yaml` 的 `min_us/max_us` 是不是 `--mock` 产物（700–2300 保守值或 620–2380 仿真值），真机需重跑 `tools/calibrate.py` 并人工核对 |
| 重启后麦克风被占 | `systemctl stop robot` 后 `pgrep arecord` 应为空；旧版不 wait/close 管道时会残留 |
| 模型总是“没听清” | `curl -s http://127.0.0.1:8080/health`；遥测 `plan.backend_stats.health` 与 `plan.backend_stats.last_error`；`plan.mode` 是否为 `enforce` |
| 首条指令特别慢 | 遥测 `plan.backend_stats.warmup_ms` 是否为空（未预热）；`warmup: true` |
| 输出被截断 | transformers 看 `plan.backend_stats.truncated`；llama-server 看 `-c` 是否够大 |
