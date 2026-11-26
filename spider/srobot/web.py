# -*- coding: utf-8 -*-
"""网页控制台（仅用 Python 标准库，不依赖 FastAPI）。

为什么不用 FastAPI：12 天里“评审笔记本上打开就能跑”比框架优雅更重要。
树莓派 / Windows / macOS 都自带 http.server，零安装。接口与 FastAPI 版等价：
    GET  /            控制台页面
    GET  /stream      MJPEG 视频流
    GET  /api/state   遥测 JSON
    POST /api/cmd     控制指令 JSON
"""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import ssl
import subprocess
import tempfile
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .sim import SimWorld

_log = logging.getLogger("srobot.web")
_TOKEN_PLACEHOLDER = "change-me-before-use"


def _is_loopback(host: str) -> bool:
    host = str(host or "").strip().strip("[]")
    if host in ("localhost", "::1"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


PAGE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>八足蜘蛛机器人 · 控制台</title>
<style>
:root{--bg:#0b1220;--panel:#111b2c;--line:#22314a;--fg:#d6e2f0;--dim:#8ba0bb;
      --ok:#4fc3f7;--warn:#f5b842;--bad:#e25a30;--go:#38a169}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.6 "Microsoft YaHei",system-ui,sans-serif}
.wrap{display:flex;gap:16px;padding:16px;max-width:1460px;margin:0 auto;flex-wrap:wrap}
.left{flex:1 1 700px;min-width:560px}
.right{flex:0 0 400px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px;margin-bottom:12px}
h1{font-size:18px;margin:0 0 4px}
.sub{color:var(--dim);font-size:12px;margin-bottom:12px}
img{width:100%;border-radius:8px;display:block;background:#0e1626}
.cams{display:grid;grid-template-columns:1.35fr 1fr;gap:10px}
.row{display:flex;justify-content:space-between;padding:3px 0;border-bottom:1px dashed #1b2740}
.row:last-child{border:0}
.k{color:var(--dim)}
.v{font-variant-numeric:tabular-nums}
.legs{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;margin-top:6px}
.leg{padding:8px 0;text-align:center;border:1px solid var(--line);border-radius:8px;cursor:pointer;
     user-select:none;font-weight:700;letter-spacing:.5px;background:#0e1626}
.leg.stance{border-color:var(--warn);color:var(--warn)}
.leg.swing{border-color:var(--ok);color:var(--ok)}
.leg.fault{border-color:var(--bad);color:#fff;background:#3a1610}
.btns{display:flex;gap:8px;margin-top:10px;flex-wrap:wrap}
button{background:#16233a;color:var(--fg);border:1px solid var(--line);border-radius:8px;
       padding:9px 14px;cursor:pointer;font-size:13px}
button:hover{background:#1d2d48}
button.stop{background:#4a1410;border-color:#8a2a20;color:#ffd9d0}
button.resume{background:#123024;border-color:#1f6b45;color:#c9f7dd}
.pad{display:grid;grid-template-columns:repeat(3,56px);gap:6px;justify-content:center;margin:8px 0}
.pad button{height:48px;font-size:16px}
.tag{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px}
.hint{color:var(--dim);font-size:12px;margin-top:8px}
input[type=text]{flex:1;background:#0e1626;border:1px solid var(--line);border-radius:8px;
                 color:var(--fg);padding:9px 12px;font-size:14px}
.say{background:#0e1626;border-left:3px solid var(--go);border-radius:6px;padding:8px 10px;
     margin-top:8px;font-size:13px;min-height:36px}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
.chips button{padding:6px 10px;font-size:12px}
.cam-overlay{position:fixed;inset:0;background:rgba(3,8,18,.86);display:flex;
             align-items:center;justify-content:center;z-index:99;padding:16px}
.cam-overlay[hidden]{display:none}
.cam-box{position:relative;background:#0e1626;border:1px solid var(--line);
         border-radius:12px;padding:14px;max-width:94vw;max-height:92vh}
.cam-box img{width:auto;max-width:88vw;max-height:76vh;margin:0 auto;min-width:320px;min-height:240px}
</style></head><body>
<div class="wrap">
  <div class="left">
    <div class="card">
      <h1>八足蜘蛛机器人 · 控制台</h1>
      <div class="sub">左侧：等距仿真（绿=支撑多边形，红圈=重心，蓝=摆动腿，橙=支撑腿）｜右侧：机器人视角 + 检测框</div>
      <div class="cams">
        <img id="stream" src="/stream" onerror="retryStream(this)">
        <img id="streamcam" src="/stream_cam" onerror="retryStream(this)">
      </div>
      <div class="btns" style="margin-top:10px">
        <button id="camOpen">打开摄像头画面</button>
        <span class="hint" id="camState">真实摄像头（IMX219）按需抓拍，1 秒刷新</span>
      </div>
    </div>
    <div class="card">
      <div class="row"><span class="k">步态模式</span><span class="v" id="mode">—</span></div>
      <div class="row"><span class="k">任务状态</span><span class="v" id="task">—</span></div>
      <div class="row"><span class="k">解析来源</span><span class="v" id="source">—</span></div>
      <div class="row"><span class="k">速度</span><span class="v" id="speed">—</span></div>
      <div class="row"><span class="k">支撑裕度</span><span class="v" id="margin">—</span></div>
      <div class="row"><span class="k">识别目标</span><span class="v" id="targets">—</span></div>
      <div class="row"><span class="k">感知档位</span><span class="v" id="perc">—</span></div>
      <div class="row"><span class="k">渲染帧率</span><span class="v" id="fps">—</span></div>
      <div class="row"><span class="k">舵机桥</span><span class="v" id="servo">—</span></div>
      <div class="row"><span class="k">健康度</span><span class="v" id="health">—</span></div>
      <div class="row"><span class="k">指令通道</span><span class="v" id="tx">—</span></div>
      <div class="row"><span class="k">最近错误</span><span class="v" id="err">—</span></div>
    </div>
  </div>
  <div class="right">
    <div class="card">
      <div class="k" style="margin-bottom:6px">语音指令（离线识别不可用时可在这里打字）</div>
      <div style="display:flex;gap:8px">
        <input type="text" id="voice" placeholder="例：去找红色的瓶子" autocomplete="off">
        <button id="send">发送</button>
      </div>
      <div class="chips">
        <button data-say="往前走">往前走</button>
        <button data-say="左转">左转</button>
        <button data-say="跟着我">跟着我</button>
        <button data-say="去找红色的瓶子">找红瓶子</button>
        <button data-say="停">停</button>
        <button data-say="垂降">垂降</button>
      </div>
      <div class="say" id="say">等待指令…</div>
    </div>
    <div class="card">
      <div class="k" style="margin-bottom:6px">手动遥控（WASD 平移 · Q/E 转向）</div>
      <div class="pad">
        <span></span><button data-k="fwd">W</button><span></span>
        <button data-k="left">A</button><button data-k="stop">停</button><button data-k="right">D</button>
        <span></span><button data-k="back">S</button><span></span>
      </div>
      <div class="btns">
        <button data-k="tl">左转 Q</button><button data-k="tr">右转 E</button>
        <button class="stop" id="estop">急停</button>
        <button class="resume" id="clear_estop">解除急停</button>
        <button id="reset">复位</button>
      </div>
      <div class="hint">按住持续动作，松手即停；空格为停止。急停会锁存：需点“解除急停”才能再接受指令；“复位”只重建机身与故障，不解急停。</div>
    </div>
    <div class="card">
      <div class="k" style="margin-bottom:6px">断腿容错（点击切换：正常 / 失效）</div>
      <div class="legs" id="legs"></div>
      <div class="btns"><button id="clear">全部恢复</button></div>
    </div>
  </div>
</div>
<div id="camOverlay" class="cam-overlay" hidden>
  <div class="cam-box">
    <button class="stop" id="camClose" style="position:absolute;right:10px;top:10px;z-index:2">关闭</button>
    <img id="camBig" alt="摄像头画面">
    <div class="hint" id="camHint">正在获取真实摄像头画面…</div>
  </div>
</div>
<script>
const LEGS=["L1","L2","L3","L4","R1","R2","R3","R4"];
const legsEl=document.getElementById("legs");
LEGS.forEach(id=>{const d=document.createElement("div");d.className="leg";d.dataset.id=id;
  d.textContent=id;d.onclick=()=>post({fault:id});legsEl.appendChild(d);});
document.getElementById("clear").onclick=()=>post({clear_faults:true});
document.getElementById("estop").onclick=()=>post({estop:true});
document.getElementById("clear_estop").onclick=()=>post({estop:false});
document.getElementById("reset").onclick=()=>post({reset:true});
const voiceEl=document.getElementById("voice");
function sendVoice(t){ if(!t) return; post({voice:t}); document.getElementById("say").textContent="…"; }
document.getElementById("send").onclick=()=>{sendVoice(voiceEl.value.trim());voiceEl.value="";};
voiceEl.addEventListener("keydown",e=>{if(e.key==="Enter"){sendVoice(voiceEl.value.trim());voiceEl.value="";}});
document.querySelectorAll("[data-say]").forEach(b=>b.onclick=()=>sendVoice(b.dataset.say));
const keymap={w:"fwd",s:"back",a:"left",d:"right",q:"tl",e:"tr",arrowup:"fwd",arrowdown:"back",
  arrowleft:"left",arrowright:"right"," ":"stop"};
let held={};
function refresh(){
  const f=held.fwd||held.back, l=held.left||held.right;
  const t=(held.tl?1:0)+(held.tr?-1:0);
  post({vx:f?0.10*(held.fwd?1:-1):0, vy:l?0.06*(held.left?1:-1):0, wz:t*0.50});}
document.addEventListener("keydown",e=>{const k=keymap[e.key.toLowerCase()];
  if(!k)return;e.preventDefault();if(k==="stop"){held={};post({vx:0,vy:0,wz:0,joy_stop:true});return;}
  held[k]=true;refresh();});
document.addEventListener("keyup",e=>{const k=keymap[e.key.toLowerCase()];
  if(!k)return;if(k!=="stop"){held[k]=false;refresh();}});
document.querySelectorAll("[data-k]").forEach(b=>{const k=b.dataset.k;
  const on=e=>{e.preventDefault();if(k==="stop"){held={};post({vx:0,vy:0,wz:0,joy_stop:true});return;}
    held[k]=true;refresh();};
  const off=()=>{if(k!=="stop"){held[k]=false;refresh();}};
  b.addEventListener("mousedown",on);b.addEventListener("mouseup",off);
  b.addEventListener("mouseleave",off);b.addEventListener("touchstart",on);
  b.addEventListener("touchend",off);});
setInterval(()=>{if(Object.keys(held).some(k=>held[k]))refresh();},200);
function retryStream(img){setTimeout(()=>{img.src=img.src.split("?")[0]+"?t="+Date.now();},1200);}
const TOKEN=new URLSearchParams(location.search).get("token")||"";
function withToken(u){return TOKEN?u+(u.indexOf("?")>=0?"&":"?")+"token="+encodeURIComponent(TOKEN):u;}
let camTimer=null;
function camGrab(){
  const img=document.getElementById("camBig");
  const base=withToken("/camera");
  img.src=base+(base.indexOf("?")>=0?"&":"?")+"t="+Date.now();
  document.getElementById("camHint").textContent="真实摄像头画面（每 1 秒刷新）";
}
function camStop(){
  if(camTimer){clearInterval(camTimer);camTimer=null;}
  const img=document.getElementById("camBig");
  if(img) img.removeAttribute("src");
}
document.getElementById("camOpen").onclick=()=>{
  document.getElementById("camOverlay").hidden=false;
  camGrab();
  if(camTimer) clearInterval(camTimer);
  camTimer=setInterval(camGrab,1000);
};
document.getElementById("camClose").onclick=()=>{
  document.getElementById("camOverlay").hidden=true;
  camStop();
};
let txfail=0;
async function post(body){
  // 运动类指令带 0.5 s 租约：页面关闭/断网后机器人 0.5 s 内自动停
  // （不带 ttl 的旧客户端仍是“一次指令持续生效”，不受影响）
  if("vx" in body||"vy" in body||"wz" in body) body=Object.assign({},body,{ttl:0.5});
  try{
    const r=await fetch(withToken("/api/cmd"),{method:"POST",
      headers:{"Content-Type":"application/json","X-Auth-Token":TOKEN},
      body:JSON.stringify(body)});
    txfail=r.ok?0:txfail+1;
  }catch(e){txfail++;}
  const el=document.getElementById("tx");
  if(el) el.textContent=txfail?("失败 ×"+txfail+"（网络/令牌/被拒）"):"正常";
  if(txfail) console.warn("指令发送失败",body);
}
["stream","streamcam"].forEach(id=>{const el=document.getElementById(id);
  if(el) el.src=withToken(el.getAttribute("src"));});
async function tick(){
  try{const r=await fetch(withToken("/api/state"));const s=await r.json();
    document.getElementById("mode").textContent=s.mode==="wave"?"波状（降级）":(s.mode==="protect"?"保护姿态":"交替四足");
    document.getElementById("task").textContent=s.task.mode+(s.task.estop?" · 急停":"");
    if(s.plan){
      const src={rule:"规则",model:"模型",model_shadow:"模型（影子）",cloud:"云端",cache:"缓存",
                 clarify:"澄清",reject:"拒绝",safety:"安全旁路",model_pending:"模型推理中…"}[s.plan.last_source]||"—";
      const el=document.getElementById("source");
      // 进度/首动作耗时/缓存规模：直接看遥测，不用开调试日志
      const rn=s.plan.runner||{};
      const bits=[src];
      if(s.plan.active&&s.plan.mode) bits.push(s.plan.mode);
      if(rn.active&&rn.progress) bits.push(rn.progress);
      if(s.plan.last_tfa_ms) bits.push("首动作 "+(s.plan.last_tfa_ms/1000).toFixed(2)+"s");
      if(s.plan.cache_size) bits.push("缓存 "+s.plan.cache_size);
      el.textContent=bits.join(" · ");
      el.style.color=src==="模型"?"#4ade80":(src==="缓存"?"#7dd3fc":(src.indexOf("影子")>=0?"#f5b842":"#d6e2f0"));
    }
    document.getElementById("speed").textContent=(s.speed*1000).toFixed(0)+" mm/s";
    const m=document.getElementById("margin");
    m.textContent=s.margin_mm.toFixed(1)+" mm";
    m.style.color=s.margin_mm>10?"#4ade80":(s.margin_mm>0?"#f5b842":"#e25a30");
    const tg=s.targets.map(t=>`${t.cls}${t.color?"/"+t.color:""} ${t.dist?t.dist.toFixed(1)+"m":"?"}`).join("　");
    document.getElementById("targets").textContent=tg||"（无）";
    document.getElementById("fps").textContent=s.fps.toFixed(0);
    const sv=s.servo;
    document.getElementById("servo").textContent=sv
      ?("帧 "+sv.frames+" · 错 "+sv.errors+(sv.disabled?" · 已停发":""))
      :"未接入（Mock/无总线）";
    const he=document.getElementById("health");
    he.textContent=s.health||"—";
    he.style.color=s.health==="ok"?"#4ade80":(s.health==="degraded"?"#f5b842":"#e25a30");
    const er=s.errors||[];
    document.getElementById("err").textContent=er.length?er[er.length-1]:"—";
    if(s.perception){
      const lv=s.perception.level;
      const nm={1:"① 远程模型",2:"② 本地模型",3:"③ 本地颜色"}[lv]||"④ 无视觉";
      const el=document.getElementById("perc");
      el.textContent=nm; el.style.color=lv===1?"#4ade80":(lv===2?"#f5b842":"#8ba0bb");
    }
    if(s.reply) document.getElementById("say").textContent=s.reply;
    LEGS.forEach(id=>{const el=[...legsEl.children].find(c=>c.dataset.id===id);
      el.className="leg "+s.legs[id].state;});
  }catch(e){}
  setTimeout(tick,150);}
tick();
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    world: SimWorld = None  # type: ignore
    token: str = ""         # --token 启用后，/api/* 与 MJPEG 都需要正确 token
    _stream_lock = threading.Lock()
    _cam_lock = threading.Lock()
    _camera_sem = threading.BoundedSemaphore(1)
    _camera_cache = None    # (monotonic_ts, jpeg_bytes)
    active_streams = 0      # 并发 MJPEG 上限（评审 P2-6：避免每客户端无限推流）
    timeout = 10            # 请求头/请求体读取超时，缓解 Slowloris

    protocol_version = "HTTP/1.1"

    def setup(self):
        super().setup()
        try:
            self.connection.settimeout(self.timeout)
        except OSError:
            pass

    def log_message(self, fmt, *args):  # 记审计日志，但不记录 token
        try:
            msg = fmt % args
        except Exception:
            msg = str(fmt)
        if "token=" in msg:
            msg = msg.split("token=", 1)[0] + "token=<redacted>"
        _log.info("%s %s", self.client_address[0], msg[:300])

    # ---------------------------------------------------------------- 鉴权
    def _cookie_token(self) -> str:
        try:
            jar = SimpleCookie(self.headers.get("Cookie") or "")
            m = jar.get("spider_session")
            return m.value if m else ""
        except Exception:
            return ""

    def _token_matches(self, value: str) -> bool:
        tok = getattr(self.__class__, "token", "") or ""
        return bool(tok) and value == tok

    def _auth_ok(self, allow_query: bool = False) -> bool:
        tok = getattr(self.__class__, "token", "") or ""
        if not tok:
            return True
        if (self.headers.get("X-Auth-Token") or "") == tok:
            return True
        if self._cookie_token() == tok:
            return True
        if not allow_query:
            return False
        # 查询参数只用于一次性的页面引导；后续请求使用 HttpOnly Cookie。
        query = parse_qs(urlparse(self.path).query).get("token", [""])[0]
        return query == tok

    def _host_ok(self) -> bool:
        """拒绝域名 Host（缓解 DNS rebinding）；允许回环/任意 IP/显式白名单。"""
        raw = (self.headers.get("Host") or "").strip()
        if not raw:
            return False
        host = raw.rsplit(":", 1)[0].strip("[]") if not raw.startswith("[") else raw[1:raw.find("]")]
        allow = {x.strip().lower() for x in
                 os.environ.get("SROBOT_ALLOWED_HOSTS", "").split(",") if x.strip()}
        if host.lower() in allow or host.lower() == "localhost":
            return True
        if host.lower().endswith(".local"):
            return True
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            return False

    def _origin_ok(self) -> bool:
        origin = (self.headers.get("Origin") or "").strip().rstrip("/")
        if not origin:
            return True                 # 非浏览器客户端
        host = (self.headers.get("Host") or "").strip()
        return origin in ("http://" + host, "https://" + host)

    def _content_type_ok(self) -> bool:
        ctype = (self.headers.get("Content-Type") or "").lower().strip()
        # 没有 Content-Type 的旧脚本继续兼容；浏览器表单/文本请求会被拒绝。
        return (not ctype) or ctype.startswith("application/json")

    def _motion_requires_ttl(self, payload: Dict) -> bool:
        if _is_loopback(self.client_address[0]):
            return False
        if not any(k in payload for k in ("vx", "vy", "wz")):
            return False
        if "ttl" not in payload:
            return True
        try:
            return float(payload["ttl"]) <= 0
        except (TypeError, ValueError):
            return True

    def _unauthorized(self) -> None:
        self._fail(401, "unauthorized")

    def _fail(self, code: int, msg: str) -> None:
        """错误响应后关闭连接：HTTP/1.1 keep-alive 下未读的请求体会被当成下一请求行
        （实测 413 后同一连接 GET 变 414）。评审 M4。"""
        self.close_connection = True
        self._send(code, json.dumps({"error": msg}, ensure_ascii=False).encode("utf-8"))

    def handle_one_request(self):
        """HTTP/1.1 长连接下，浏览器关闭页面会让 readline 抛 ConnectionAbortedError。
        直接吞掉并结束该连接，避免每个标签页刷屏一段堆栈。"""
        try:
            super().handle_one_request()
        except (ConnectionError, OSError):
            self.close_connection = True

    def _send(self, code, body: bytes, ctype="application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # 基础安全响应头：禁止被第三方页面嵌入，并收紧 MIME/Referer。
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data:; "
                         "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                         "frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._host_ok():
            self._fail(400, "bad host")
            return
        path = urlparse(self.path).path
        # 一次性令牌只用于页面引导：校验通过后换成 HttpOnly/SameSite Cookie，
        # 后续图片/流/API 不再把 token 放在 URL 里。
        if path == "/" and (getattr(self.__class__, "token", "") or ""):
            q = parse_qs(urlparse(self.path).query).get("token", [""])[0]
            if q:
                if not self._token_matches(q):
                    self._unauthorized()
                    return
                jar = SimpleCookie()
                jar["spider_session"] = q
                jar["spider_session"]["httponly"] = True
                jar["spider_session"]["samesite"] = "Strict"
                jar["spider_session"]["path"] = "/"
                self.send_response(302)
                self.send_header("Location", "/")
                self.send_header("Set-Cookie", jar.output(header="").strip())
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
        if path == "/api/state" or path.startswith("/stream") or path in ("/snapshot", "/camera"):
            if not self._auth_ok(allow_query=False):
                self._unauthorized()
                return
        if path == "/":
            self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/api/state":
            self._send(200, json.dumps(
                self.world.state(redact_faces=True, redact_sensitive=True),
                ensure_ascii=False).encode("utf-8"))
        elif path == "/stream":
            self._stream(self.world.hub)
        elif path == "/stream_cam":
            self._stream(self.world.hub_cam)
        elif path == "/snapshot":
            seq, jpeg = self.world.hub_cam.wait(-1, timeout=1.0)
            if jpeg is None:
                self._send(503, b'{"error":"no frame"}')
            else:
                self._send(200, jpeg, "image/jpeg")
        elif path == "/camera":
            self._camera_snapshot()
        else:
            self._send(404, b'{"error":"not found"}')

    def do_POST(self):
        if not self._host_ok():
            self._fail(400, "bad host")
            return
        if not self._origin_ok():
            self._fail(403, "bad origin")
            return
        # 浏览器/非回环客户端强制 JSON；回环上的旧脚本保留无 Content-Type 兼容。
        if (self.headers.get("Origin") or
                not _is_loopback(self.client_address[0])) and not self._content_type_ok():
            self._fail(415, "unsupported media type")
            return
        path = urlparse(self.path).path
        if path != "/api/cmd":
            self._send(404, b'{"error":"not found"}')
            return
        # 控制请求只接受请求头令牌，避免 ?token= 出现在 URL/Referer 日志里。
        if not self._auth_ok(allow_query=False):
            self._unauthorized()
            return
        # 入参校验（评审 P1-11）：缺长度 / 坏 Content-Length / 超大 body / 坏 JSON
        # 都在这里拦住，绝不把异常抛进 http.server 的默认栈打印。
        raw_len = self.headers.get("Content-Length")
        if raw_len is None or not str(raw_len).strip():
            # 不支持 chunked：没有长度就不知道读多少，当 0 会把空对象当成指令执行
            self._fail(411, "length required")
            return
        try:
            n = int(raw_len)
        except (TypeError, ValueError):
            self._fail(400, "bad content-length")
            return
        if n < 0 or n > 65536:
            self._fail(413, "payload too large")
            return
        try:
            payload = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            if not isinstance(payload, dict):
                raise ValueError("payload must be object")
        except Exception:
            self._fail(400, "bad json")
            return
        # 远程客户端发运动指令必须带短期 TTL；本地脚本/回归测试保持旧兼容。
        if self._motion_requires_ttl(payload):
            self._fail(400, "ttl required for remote motion commands")
            return
        try:
            res = self.world.apply(payload)
        except ValueError as exc:
            self._fail(400, str(exc))
            return
        except Exception:
            _log.exception("internal error while applying command")
            self._fail(500, "internal error")
            return
        self._send(200, json.dumps(res, ensure_ascii=False).encode("utf-8"))

    def _capture_camera_jpeg(self):
        """用 rpicam-still 抓一张真实摄像头 JPEG（不依赖 picamera2 Python 包）。

        Pi 5 + IMX219 已验证可用；开发机没有该命令时返回 None，由调用方回退到
        /snapshot 的合成/CSI 帧，因此 Windows 上页面也不会坏。
        """
        exe = None
        for cand in ("/usr/bin/rpicam-still", "/usr/bin/libcamera-still"):
            if os.path.exists(cand):
                exe = cand
                break
        if exe is None:
            return None
        with self.__class__._cam_lock:
            fd, path = tempfile.mkstemp(prefix="spider_cam_", suffix=".jpg")
            os.close(fd)
            try:
                subprocess.run(
                    [exe, "-n", "-t", "200", "--width", "640", "--height", "480", "-o", path],
                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=8,
                )
                with open(path, "rb") as f:
                    data = f.read()
                return data or None
            except Exception:
                return None
            finally:
                try:
                    os.unlink(path)
                except OSError:
                    pass

    def _camera_snapshot(self):
        cls = self.__class__
        now = time.monotonic()
        cache = cls._camera_cache
        if cache and now - cache[0] <= 1.0:
            self._send(200, cache[1], "image/jpeg")
            return
        # 只允许一个真实抓拍在途；排队请求直接 503，避免线程/相机被拖垮。
        if not cls._camera_sem.acquire(blocking=False):
            self._fail(503, "camera busy")
            return
        try:
            data = self._capture_camera_jpeg()
            if data:
                cls._camera_cache = (time.monotonic(), data)
        finally:
            cls._camera_sem.release()
        if data:
            self._send(200, data, "image/jpeg")
            return
        seq, jpeg = self.world.hub_cam.wait(-1, timeout=1.0)
        if jpeg is None:
            self._fail(503, "camera unavailable")
        else:
            self._send(200, jpeg, "image/jpeg")

    def _stream(self, hub):
        cls = self.__class__
        with cls._stream_lock:
            if cls.active_streams >= 4:
                self._send(503, b'{"error":"too many streams"}')
                return
            cls.active_streams += 1
        try:
            self._stream_loop(hub)
        finally:
            with cls._stream_lock:
                cls.active_streams -= 1

    def _stream_loop(self, hub):
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        seq = -1
        try:
            while not hub.closed():
                seq, jpeg = hub.wait(seq, timeout=1.0)
                if hub.closed():
                    return
                if jpeg is None:
                    time.sleep(0.05)
                    continue
                self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n")
                self.wfile.write(("Content-Length: %d\r\n\r\n" % len(jpeg)).encode())
                self.wfile.write(jpeg)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            return


class QuietServer(ThreadingHTTPServer):
    """浏览器关页面/断网时，http.server 默认会把 WinError 10053 的整段堆栈打到控制台。
    那不是故障，但会把窗口刷满，看起来像崩了。这里把它静音，只保留真正的错误。"""

    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 16
    max_active_requests = 32

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._active = 0
        self._active_lock = threading.Lock()

    def process_request(self, request, client_address):
        with self._active_lock:
            if self._active >= self.max_active_requests:
                try:
                    request.sendall(
                        b"HTTP/1.1 503 Service Unavailable\r\n"
                        b"Content-Length: 0\r\nConnection: close\r\n\r\n")
                except OSError:
                    pass
                finally:
                    self.shutdown_request(request)
                return
            self._active += 1
        try:
            super().process_request(request, client_address)
        except Exception:
            with self._active_lock:
                self._active -= 1
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._active_lock:
                self._active -= 1

    def handle_error(self, request, client_address):  # noqa: D401
        import sys

        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, OSError)):
            return          # 连接被对端关闭：正常现象，不打印
        super().handle_error(request, client_address)


def serve(world: SimWorld, host="127.0.0.1", port=8000, token: str = "") -> ThreadingHTTPServer:
    if not _is_loopback(host) and (not token or token == _TOKEN_PLACEHOLDER):
        raise ValueError("非回环监听必须提供强随机 token，拒绝启动")
    handler = type("BoundHandler", (Handler,), {"world": world, "token": token or ""})
    httpd = QuietServer((host, port), handler)
    httpd.daemon_threads = True
    # 可选 TLS：设置证书/私钥后直接提供 HTTPS，不依赖明文反向代理。
    cert = os.environ.get("SROBOT_TLS_CERT", "")
    key = os.environ.get("SROBOT_TLS_KEY", "")
    if cert and key:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    return httpd


def serve_forever(world: SimWorld, host="127.0.0.1", port=8000,
                  token: str = "") -> ThreadingHTTPServer:
    httpd = serve(world, host, port, token=token)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd
