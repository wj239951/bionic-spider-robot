# Pi 真机验证清单：llama-server 常驻 / 预热耗时 / 超时释放

> 适用：树莓派 5 + `llama-server`（GGUF）+ `plan.yaml` 的 `backend: llama_server`。
>
> **本清单尚未在真机执行**：文中阈值只给判读方法，不给“应该等于多少”的承诺。
> 命令里的 `<TOKEN>` 换成 `deploy/robot.service` 中 `SROBOT_WEB_TOKEN` 的值；
> 路径按实际部署调整，本项目的真机目录约定为 `/home/pi/BISAI/spider`。

---

## 前置检查（一次性，缺一不可）

| 项 | 检查命令 | 通过标准 |
|---|---|---|
| GGUF 已就位 | `ls -lh /home/pi/BISAI/spider/models/*.gguf` | 文件存在、大小合理 |
| llama-server 可执行 | `/home/pi/llama.cpp/llama-server --version` | 能打印版本 |
| 机器人代码与 venv | `cd /home/pi/BISAI/spider && .venv/bin/python -c "import srobot"` | 无报错 |
| plan 默认关闭 | `grep -E "^  (enabled|mode|server_url|timeout_s|min_interval_s|max_stale):" configs/plan.yaml` | `enabled: false`、`timeout_s: 4.0`、`min_interval_s: 2.0`、`max_stale: 2` |
| 端口未被占用 | `ss -ltnp \| grep 8080` | 无输出（或只有本清单启动的 llama-server） |
| 内存余量 | `free -m` | 至少留 1 GB 给系统与网页服务 |

> 没有 GGUF 时先在笔记本转换/量化再拷入；本清单**不含**转换步骤。

---

## 步骤 1｜服务端先独立跑通（不接机器人）

先前台启动，能直接看日志：

```bash
cd /home/pi/BISAI/spider
/home/pi/llama.cpp/llama-server \
  -m /home/pi/BISAI/spider/models/qwen3-0.6b.Q4_K_M.gguf \
  --host 127.0.0.1 --port 8080 -c 2048 -np 1 -t 4
```

> 内存紧时追加 `--cache-type-k q8_0 --cache-type-v q8_0`（与 `deploy/README.md` 4.2 一致，可选）。

另开终端验证健康与一次真实推理：

```bash
curl -s http://127.0.0.1:8080/health

time curl -s http://127.0.0.1:8080/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"先左转再往前走"}],"max_tokens":64,"temperature":0,"stream":false}' \
  | python3 -c 'import json,sys; o=json.load(sys.stdin); print(o["choices"][0]["message"]["content"]); print(o.get("timings"))'
```

**通过标准**
- `/health` 返回 `{"status":"ok"}`；
- 返回内容是 JSON（不是散文）；
- `timings` 里有 `prompt_ms`、`predicted_ms`、`predicted_per_second`。

**记下**：这次总耗时、`predicted_ms`、`predicted_per_second`，后面判读超时要用。

**不通过**：启动日志会直接报 GGUF 不匹配或 `-c` 不足；先解决再继续。

完成后 `Ctrl+C` 停掉前台进程。

---

## 步骤 2｜常驻与自恢复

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
sleep 5
systemctl is-enabled llama-plan
systemctl is-active llama-plan
curl -s http://127.0.0.1:8080/health
```

**验证自恢复**（别只看 `active`）：

```bash
sudo pkill -9 -f llama-server
sleep 6
systemctl is-active llama-plan
```

**验证开机自启**（这一步才算“常驻”）：

```bash
sudo reboot
# 重新登录后
curl -s http://127.0.0.1:8080/health
```

**通过标准**：`enabled` + `active`；`pkill` 后 6 秒内自动回到 `active`；重启后 `/health` 正常。

**不通过**：`journalctl -u llama-plan -n 50 --no-pager`。
- 模型路径错 → 日志有 `failed to load model`；
- 端口占用 → `address already in use`；
- 被 OOM killer 杀 → 日志有 `signal=KILL`，需要降 `-c` 或换更小量化。

---

## 步骤 3｜接入机器人 + 预热耗时

先只开 `shadow`：模型会被调用，但计划**不执行**，不会动腿。

```bash
cd /home/pi/BISAI/spider
.venv/bin/python run_sim.py --web --host 0.0.0.0 --port 8000 \
  --token "<TOKEN>" --plan-mode shadow --plan-backend llama_server --quiet-ip
```

后端是异步线程加载的，启动后立刻查会是 `null`，每 2 秒查一次、最多 30 秒：

```bash
for i in $(seq 1 15); do
  curl -s "http://127.0.0.1:8000/api/state?token=<TOKEN>" | python3 -c '
import json,sys
p=json.load(sys.stdin)["plan"]; b=p.get("backend_stats") or {}
print("health",p["health"],"warmup_ok",b.get("warmup_ok"),
      "warmup_ms",b.get("warmup_ms"),"pending",p["pending"],
      "cache",p["cache_size"])'
  sleep 2
done
```

发一条规则认不出的句子，看预热后的首条延迟：

```bash
curl -s -X POST "http://127.0.0.1:8000/api/cmd?token=<TOKEN>" \
  -H 'Content-Type: application/json' -d '{"voice":"朝前移动大约二十厘米"}'
sleep 4
curl -s "http://127.0.0.1:8000/api/state?token=<TOKEN>" | python3 -c '
import json,sys
p=json.load(sys.stdin)["plan"]; b=p.get("backend_stats") or {}
print("source",p["last_source"],"latency_p50_ms",p["latency_p50_ms"],
      "last_tfa_ms",p["last_tfa_ms"],"cache_hit",p["cache_hit"],
      "calls",b.get("calls"),"last_ms",b.get("last_ms"))'
```

**判读**
- `warmup_ms` 是**客户端**一次 1-token 往返（含线程池/KV 拉起），不等于服务端加载模型的时间；后者看 `systemctl show -p ActiveEnterTimestamp llama-plan` 与日志里模型加载完成的时间差。
- 首条 `last_ms` 若与 `warmup_ms` 量级相近，说明预热没起作用（检查 `warmup: true` 是否被覆盖）。
- `warmup_ok=false` 时看 `backend_stats.last_error`：常见是 `-c` 太小，或旧版服务端不接受 `chat_template_kwargs`。
- 同一句再说一次，若 `cache_hit` 增加，说明结果缓存生效（这一步与预热无关，但顺手可验）。
- 若 `source=clarify` 且 `model_timeout` 增加，说明 4 s 内没解码完（多步句更常见），
  **不是预热失败**；把 `timeout_s` 临时调大（如 15）再测首条耗时。

---

## 步骤 4｜超时释放（两个键必须改）

`timeout_s` 与 `min_interval_s` **没有 CLI 参数**，只能改 YAML。先备份：

```bash
cd /home/pi/BISAI/spider
cp configs/plan.yaml /tmp/plan.yaml.bak
sed -i 's/^  timeout_s:.*/  timeout_s: 0.5/; s/^  min_interval_s:.*/  min_interval_s: 0.0/' configs/plan.yaml
grep -E "^  (timeout_s|min_interval_s|max_stale):" configs/plan.yaml
```

> **为什么必须改 `min_interval_s`**：默认 2.0 s，第二条会被 `rate_limited` 拦掉，
> 看不到 `busy`/`model_requests` 的变化，容易误判成“释放没生效”。

重启机器人（仍然 `shadow`），连发两条**不同**文本：

```bash
curl -s -X POST "http://127.0.0.1:8000/api/cmd?token=<TOKEN>" \
  -H 'Content-Type: application/json' -d '{"voice":"朝前移动大约二十厘米"}'
sleep 1
curl -s -X POST "http://127.0.0.1:8000/api/cmd?token=<TOKEN>" \
  -H 'Content-Type: application/json' -d '{"voice":"朝前移动大约三十厘米"}'
sleep 5
curl -s "http://127.0.0.1:8000/api/state?token=<TOKEN>" | python3 -c '
import json,sys
p=json.load(sys.stdin)["plan"]; b=p.get("backend_stats") or {}
print("req",p["model_requests"],"timeout",p["model_timeout"],"busy",p["busy"],
      "rate",p["rate_limited"],"error",p["model_error"],"stale",p["stale"],
      "pending",p["pending"],"last_ms",b.get("last_ms"),
      "latency_p50_ms",p["latency_p50_ms"])'
```

**通过标准（客户端侧）**
- `model_timeout = 1`，`model_error = 0`，`rate_limited = 0`；
- `model_requests = 2` 且 `busy` 不增加 → slot 已释放，第二条真的提交了；
- `pending` 最终为 `false`。

**不要断言 `stale`**：llama-server 的 urllib timeout 与 router 的 deadline 都是 0.5 s，
谁先到取决于轮询时机。后端先抛 `TimeoutError` 时不走 `_stale`；router 先判超时才进 `_stale`。
两种都算释放成功，以 `pending=false` + `busy` 不增为准。

**服务端是否真的放手**（决定第二条会不会排队）：

```bash
journalctl -u llama-plan -f            # 发第二条前后盯着
top -H -p $(pgrep -f llama-server)     # 看是否仍持续满载
```

| 观察 | 结论 | 处理 |
|---|---|---|
| 客户端 0.5 s 后日志出现中止/释放，第二条 `last_ms` 接近正常 | 服务端会取消断开的解码 | 现状可用 |
| 日志无动静，第二条 `last_ms` ≈ 第一条剩余解码时间 | 服务端仍在跑旧请求，`-np 1` 下第二条排队 | 短期 `-np 2`；或 `timeout_s` 调大于典型解码时间；或降 `max_new_tokens` |
| 第二条 `busy` 增加 | `max_stale` 占满（默认 2） | 只发 2 条；要连发就把 `max_stale` 调到 4 |

**避坑**：`filler_delay_s: 0.8`，`timeout_s: 0.5` 时不会触发填充语；若把 `timeout_s`
改回大于 0.8 s，会先听到「我看看」，那不是模型返回。

---

## 步骤 5｜收尾与恢复现场

```bash
cd /home/pi/BISAI/spider
cp /tmp/plan.yaml.bak configs/plan.yaml
grep -E "^  (enabled|timeout_s|min_interval_s|max_stale):" configs/plan.yaml
# 期望：false / 4.0 / 2.0 / 2

sudo systemctl stop llama-plan
sudo systemctl disable llama-plan
```

回滚到纯规则：`--plan-mode off` 或 `enabled: false`。
llama-server 停掉后 router 会 `health=False` 直接走 clarify；走路、急停、手柄不受影响。

---

## 实测记录表模板

### A. 环境

| 字段 | 实测 | 备注 |
|---|---|---|
| 日期 / 执行人 |  |  |
| Pi 型号 / 内存 |  | 4 GB 或 8 GB 影响 `-c` 与量化选择 |
| 系统版本 |  | `cat /etc/os-release` |
| llama.cpp 版本 |  | `llama-server --version` |
| GGUF 文件 / 量化 |  | 如 Q4_K_M |
| 启动参数 |  | `-c` / `-np` / `-t` / KV 量化 |

### B. 常驻

| 项 | 结果 | 证据 |
|---|---|---|
| 服务端冷启动到 `/health` 可用（秒） |  | `ActiveEnterTimestamp` 与日志时间差 |
| `systemctl is-enabled` |  |  |
| `pkill -9` 后自动恢复（秒） |  |  |
| 整机重启后 `/health` |  |  |

### C. 预热

| 项 | 结果 | 备注 |
|---|---|---|
| `warmup_ok` |  | true/false |
| `warmup_ms` |  | 客户端 1-token 往返 |
| 首条真实指令 `last_ms` |  | 与 `warmup_ms` 对比 |
| 首条 `latency_p50_ms` |  | 模型总耗时 |
| `warmup_ok=false` 时的 `last_error` |  |  |

### D. 超时释放

| 项 | 期望 | 实测 |
|---|---|---|
| `timeout_s` / `min_interval_s` | 0.5 / 0.0 |  |
| `model_timeout` | 1 |  |
| `model_error` | 0 |  |
| `rate_limited` | 0 |  |
| `model_requests` | 2 |  |
| `busy` 增量 | 0 |  |
| `pending`（最终） | false |  |
| `stale` | 0 或 1（不作判据） |  |
| 第一条 `last_ms` | — |  |
| 第二条 `last_ms` | — | 明显大于第一条 = 服务端排队 |
| 服务端日志是否出现中止/释放 | — | 摘录一行 |
| 是否需要 `-np 2` | — | 是/否 |

### E. 结论

| 项 | 结论 | 后续动作 |
|---|---|---|
| 常驻可用 |  |  |
| 预热有效 |  |  |
| 超时释放（客户端） |  |  |
| 超时释放（服务端） |  |  |
| 建议上线模式 | shadow / enforce |  |

---

## 与配置项的对应关系

| `configs/plan.yaml` | 作用 | 回滚 |
|---|---|---|
| `backend: llama_server` + `server_url` | 指向常驻服务 | 改 `transformers` 或 `enabled: false` |
| `warmup: true` | 启动后 1-token 预热 | 改 `false` |
| `cache_prompt: true` | 请求体带 `cache_prompt`，复用固定 system prompt 的 prefill | 改 `false` |
| `json_mode: false` | 请求体带 `response_format: json_object` | 改 `true` 开启；本地 schema 校验始终生效 |
| `max_stale: 2` | 超时后允许几个“已放弃但还在跑”的推理 | 改 `0` 退回旧语义 |
| `filler_text` / `filler_delay_s` | 推理慢时先补一句话 | `filler_text: ""` 关闭 |

---

## 相关命令速查

```bash
# 服务端
systemctl status llama-plan
journalctl -u llama-plan -f
curl -s http://127.0.0.1:8080/health

# 机器人
systemctl status robot
journalctl -u robot -f
curl -s "http://127.0.0.1:8000/api/state?token=<TOKEN>" | python3 -m json.tool | less

# 审计日志（每条指令一行，含 latency_ms / executed / cached）
tail -f /home/pi/BISAI/spider/logs/plan_audit.jsonl
```
