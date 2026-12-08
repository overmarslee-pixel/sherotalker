# -*- coding: utf-8 -*-
"""
SheroTalker · 本地文字转语音
模型：Kokoro v1.1-zh，全部推理在本机完成，运行阶段不联网、不上传任何文字。

数据目录：~/Library/Application Support/SheroTalker/
  models/    语音模型（首次安装时下载）
  history/   历史生成的 MP3
  logs/      运行日志
"""
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from pathlib import Path
from urllib.parse import urlparse

from flask import Flask, request, Response, send_file, jsonify

APP_NAME = "SheroTalker"

DATA = Path(os.environ.get("SHEROTALKER_HOME") or (Path.home() / "Library" / "Application Support" / APP_NAME))
MODELS = DATA / "models"
HISTORY = DATA / "history"
LOGS = DATA / "logs"
HISTORY_FILE = HISTORY / "index.json"

for d in (DATA, MODELS, HISTORY, LOGS):
    d.mkdir(parents=True, exist_ok=True)
HISTORY_FILE.touch(exist_ok=True)

MODEL_FILES = {
    # 文件名: (下载地址, 最小合法体积)
    "kokoro-v1.1-zh.fp16.onnx": (
        "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/kokoro-v1.1-zh.fp16.onnx",
        150 * 1024 * 1024,
    ),
    "voices-v1.1-zh.bin": (
        "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/voices-v1.1-zh.bin",
        50 * 1024 * 1024,
    ),
}

# 四个音色（展示名 -> 模型内部音色 ID）
# 这些音色是 Kokoro v1.1-zh 模型自带的合成声线，不是真人声音克隆。
VOICES = {
    "narrator": ("叙述", "zf_079"),
    "bright": ("明亮", "zf_047"),
    "soft": ("柔和", "zf_027"),
    "deep": ("沉稳", "zf_001"),
}
DEFAULT_VOICE = "narrator"

CHUNK_SECONDS = 60        # 每累计 60 秒音频就先编码落盘，避免长文本吃满内存
SENTENCE_PAUSE = 0.18     # 句间停顿（秒）
MAX_CHARS = 200000        # 单次最多字符数，防止误贴超长内容把机器拖死
SPEED_MIN = 0.7           # 语速下限：低于 0.7 中文音质明显发闷
SPEED_MAX = 1.4           # 语速上限：高于 1.4 咬字开始糊
                          # 这两个值同时喂给接口校验、前端滑块和 README，改一处即三处对齐

app = Flask(__name__)
_engine = None
_engine_lock = threading.Lock()
_synth_lock = threading.Lock()   # 同一时刻只允许一个合成任务（CPU/内存考虑）

# 任务表：job_id -> {state, done, total, error, item}
JOBS = {}
JOBS_LOCK = threading.Lock()


# ---------- 模型 ----------

def missing_models():
    """返回缺失或体积异常的模型文件列表。"""
    bad = []
    for name, (url, min_size) in MODEL_FILES.items():
        p = MODELS / name
        if not p.exists() or p.stat().st_size < min_size:
            bad.append((name, url, min_size))
    return bad


def download_models(items):
    """下载/重下缺失或损坏的模型文件，失败自动重试 2 次。"""
    import urllib.request
    for name, url, _min in items:
        target = MODELS / name
        for attempt in range(3):
            try:
                print(f"下载 {name}（第 {attempt + 1} 次尝试）……", flush=True)
                tmp = target.with_suffix(target.suffix + ".part")
                urllib.request.urlretrieve(url, str(tmp))
                tmp.replace(target)
                print(f"{name} 完成", flush=True)
                break
            except Exception as e:
                print(f"{name} 失败：{e}", flush=True)
                time.sleep(2)
        else:
            raise RuntimeError(f"{name} 下载失败，请检查网络后重试")


def get_engine():
    """懒加载推理引擎（首次约 2-5 秒）。"""
    global _engine
    if _engine is not None:
        return _engine
    with _engine_lock:
        if _engine is not None:
            return _engine
        from misaki import zh as zh_g2p
        from kokoro_onnx import Kokoro

        # misaki 0.7+ 的 ZHG2P 不带参数；旧版（misaki-fork）需要 version="1.1"
        try:
            g2p = zh_g2p.ZHG2P(version="1.1")
        except TypeError:
            g2p = zh_g2p.ZHG2P()

        kokoro = Kokoro(
            str(MODELS / "kokoro-v1.1-zh.fp16.onnx"),
            str(MODELS / "voices-v1.1-zh.bin"),
        )
        _engine = (g2p, kokoro)
        return _engine


# ---------- 合成 ----------

def split_sentences(text):
    """按中文标点切句，保留标点。"""
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    parts = re.split(r"(?<=[。！？!?；;…\n])", text)
    return [p.strip() for p in parts if p.strip()]


def _new_encoder(sr):
    import lameenc
    enc = lameenc.Encoder()
    enc.set_bit_rate(64)
    enc.set_in_sample_rate(sr)
    enc.set_channels(1)
    enc.set_quality(2)
    return enc


def synthesize(text, voice_id, speed, on_progress=None):
    """逐句合成，按块编码，最终得到一个完整 MP3。返回 (mp3_bytes, 时长秒, 句数)。"""
    import numpy as np

    g2p, kokoro = get_engine()
    sents = split_sentences(text)
    if not sents:
        raise ValueError("没有可合成的文字")

    total = len(sents)
    encoder = None
    sr = None
    pending = []
    pending_len = 0
    sink = io.BytesIO()
    total_samples = 0
    done = 0

    def flush_chunk():
        nonlocal pending, pending_len
        if pending and pending_len:
            block = np.concatenate(pending)
            pcm = (np.clip(block, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
            sink.write(bytes(encoder.encode(pcm)))
            pending = []
            pending_len = 0

    for i, sent in enumerate(sents):
        try:
            ph_out = g2p(sent)
        except Exception:
            continue
        # 新版 misaki 返回字符串，旧版返回 (phonemes, tokens)
        phonemes = (ph_out[0] if isinstance(ph_out, (tuple, list)) else ph_out) or ""
        if not phonemes.strip():
            continue
        samples, this_sr = kokoro.create(phonemes, voice=voice_id, speed=speed, is_phonemes=True)
        if encoder is None:
            sr = int(this_sr)
            encoder = _new_encoder(sr)
        pending.append(samples)
        pending_len += len(samples)
        pause = np.zeros(int(sr * SENTENCE_PAUSE), dtype=np.float32)
        pending.append(pause)
        pending_len += len(pause)
        total_samples += len(samples) + len(pause)
        done += 1

        if pending_len >= sr * CHUNK_SECONDS:
            flush_chunk()
        if on_progress:
            on_progress(done, total)

    if encoder is None or not total_samples:
        raise ValueError("合成失败：没有生成有效音频")

    flush_chunk()
    sink.write(bytes(encoder.flush()))
    return sink.getvalue(), total_samples / sr, done


# ---------- 历史 ----------

def load_history():
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8") or "[]")
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_history(items):
    HISTORY_FILE.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------- 任务 ----------

def run_job(job_id, text, vkey, speed):
    nickname, voice_id = VOICES[vkey]

    def on_progress(done, total):
        with JOBS_LOCK:
            if job_id in JOBS:
                JOBS[job_id]["done"] = done
                JOBS[job_id]["total"] = total

    try:
        with _synth_lock:
            mp3, duration, sent_count = synthesize(text, voice_id, speed, on_progress)

        ts = int(time.time() * 1000)
        filename = f"{ts}.mp3"
        (HISTORY / filename).write_bytes(mp3)
        item = {
            "id": filename,
            "time": time.strftime("%Y-%m-%d %H:%M", time.localtime(ts / 1000)),
            "voice": nickname,
            "voice_key": vkey,
            "chars": len(text),
            "sentences": sent_count,
            "duration": round(duration, 1),
            "preview": text[:40] + ("……" if len(text) > 40 else ""),
        }
        items = load_history()
        items.insert(0, item)
        save_history(items)
        with JOBS_LOCK:
            job = JOBS.get(job_id)
            if job is None:
                # 任务记录已不在表里（正常不会发生，gc 已跳过 running）。
                # 此时音频其实已经写进 history，说清楚比静默 KeyError 好排查。
                print(f"任务 {job_id} 记录已失效，音频已写入 {filename}", flush=True)
            else:
                job.update({"state": "done", "item": item})
    except Exception as e:
        with JOBS_LOCK:
            if job_id in JOBS:
                JOBS[job_id].update({"state": "error", "error": str(e)})


def gc_jobs():
    """清掉 10 分钟前的任务记录。

    正在跑的任务一律不回收：它结束时还要往自己这条记录里写 done/error，
    提前 pop 会让合成结束时抛 KeyError，前端永远等不到结果。
    """
    cutoff = time.time() - 600
    with JOBS_LOCK:
        for k in [k for k, v in JOBS.items()
                  if v.get("state") != "running" and v.get("_ts", 0) < cutoff]:
            JOBS.pop(k, None)


# ---------- 接口 ----------

def _reject_foreign():
    """拒绝跨站调用：本机页面来的请求返回 None，其余返回 403 响应。

    判据一：必须带自定义头 X-SheroTalker: 1。自定义头会迫使浏览器先发
    OPTIONS 预检，而本服务不回应任何 CORS 头，预检必然失败；普通 HTML
    表单又设不了自定义头。判据二：Origin 若存在必须是回环地址（同源
    POST 现代浏览器也会带 Origin），双保险。
    """
    if request.headers.get("X-SheroTalker") != "1":
        return jsonify({"error": "非法请求来源"}), 403
    origin = request.headers.get("Origin")
    if origin:
        host = (urlparse(origin).hostname or "").lower()
        if host not in ("127.0.0.1", "localhost", "::1"):
            return jsonify({"error": "非法请求来源"}), 403
    return None


@app.route("/api/health")
def api_health():
    return jsonify({"ok": True, "app": APP_NAME, "models_missing": [m[0] for m in missing_models()],
                    "voices": {k: v[0] for k, v in VOICES.items()}})


@app.route("/api/tts", methods=["POST"])
def api_tts():
    d = request.get_json(force=True, silent=True) or {}
    text = (d.get("text") or "").strip()
    vkey = d.get("voice") or DEFAULT_VOICE
    try:
        speed = float(d.get("speed") or 1.0)
    except (TypeError, ValueError):
        speed = 1.0

    if not text:
        return jsonify({"error": "请先输入文字"}), 400
    if len(text) > MAX_CHARS:
        return jsonify({"error": f"文字过长（{len(text)} 字），单次上限 {MAX_CHARS} 字，请分段处理"}), 400
    if vkey not in VOICES:
        return jsonify({"error": "未知音色"}), 400
    if not SPEED_MIN <= speed <= SPEED_MAX:
        return jsonify({"error": f"语速需在 {SPEED_MIN} 到 {SPEED_MAX} 之间"}), 400
    miss = missing_models()
    if miss:
        return jsonify({"error": "模型文件缺失或损坏，请重新双击「首次安装」"}), 503

    gc_jobs()
    job_id = uuid.uuid4().hex[:12]
    with JOBS_LOCK:
        JOBS[job_id] = {"state": "running", "done": 0, "total": len(split_sentences(text)), "_ts": time.time()}
    threading.Thread(target=run_job, args=(job_id, text, vkey, speed), daemon=True).start()
    return jsonify({"job": job_id})


@app.route("/api/progress/<job_id>")
def api_progress(job_id):
    with JOBS_LOCK:
        j = JOBS.get(job_id)
        if not j:
            return jsonify({"state": "unknown"}), 404
        return jsonify({k: v for k, v in j.items() if not k.startswith("_")})


@app.route("/api/history", methods=["GET"])
def api_history():
    return jsonify(load_history())


@app.route("/api/history/<name>", methods=["DELETE"])
def api_history_delete(name):
    if not re.fullmatch(r"\d+\.mp3", name):
        return jsonify({"error": "无效文件名"}), 400
    items = [x for x in load_history() if x.get("id") != name]
    save_history(items)
    p = HISTORY / name
    try:
        if p.exists():
            p.unlink()
    except OSError:
        pass
    return jsonify({"ok": True})


@app.route("/api/audio/<name>", methods=["GET"])
def api_audio(name):
    if not re.fullmatch(r"\d+\.mp3", name):
        return jsonify({"error": "无效文件名"}), 400
    p = HISTORY / name
    if not p.exists():
        return jsonify({"error": "文件不存在"}), 404
    return send_file(str(p), mimetype="audio/mpeg", conditional=True)


@app.route("/api/reveal", methods=["POST"])
def api_reveal():
    """在访达里打开数据目录。"""
    denied = _reject_foreign()
    if denied:
        return denied
    try:
        # 不拼 shell 字符串：路径里有引号、空格都照常工作
        subprocess.run(["open", str(HISTORY)], check=False)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/quit", methods=["POST"])
def api_quit():
    """停止本地服务（等同于退出 SheroTalker）。"""
    denied = _reject_foreign()
    if denied:
        return denied

    def _shutdown():
        time.sleep(0.5)
        print("收到退出指令，服务停止。", flush=True)
        os._exit(0)
    threading.Thread(target=_shutdown, daemon=True).start()
    return jsonify({"ok": True})


@app.route("/")
def index():
    voice_opts = "\n".join(
        f'<option value="{k}"{" selected" if k == DEFAULT_VOICE else ""}>{n}</option>'
        for k, (n, _) in VOICES.items()
    )
    return (PAGE.replace("{{VOICE_OPTIONS}}", voice_opts)
                .replace("{{SPEED_MIN}}", str(SPEED_MIN))
                .replace("{{SPEED_MAX}}", str(SPEED_MAX)))


# ---------- 界面 ----------

PAGE = r'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>SheroTalker · 本地文字转语音</title>
<style>
  * { margin:0; padding:0; box-sizing:border-box; }
  body { background:#F4F2ED; color:#232323; padding:32px 16px 64px;
         font-family:-apple-system,"PingFang SC","Helvetica Neue",sans-serif;
         -webkit-font-smoothing:antialiased; }
  .wrap { max-width:640px; margin:0 auto; }

  .head { display:flex; align-items:baseline; gap:10px; margin-bottom:4px; }
  h1 { font-size:20px; font-weight:600; letter-spacing:.2px; }
  .badge { font-size:11px; color:#3E5C76; border:1px solid #CBD5DD;
           border-radius:3px; padding:2px 6px; }
  .sub { font-size:13px; color:#7A7A72; line-height:1.7; margin-bottom:24px; }

  .card { background:#fff; border:1px solid #E4E0D5; border-radius:8px;
          padding:18px 20px; margin-bottom:12px; }
  label { display:block; font-size:13px; color:#7A7A72; margin-bottom:8px; }
  textarea { width:100%; min-height:150px; border:1px solid #E4E0D5; border-radius:6px;
             padding:12px; font-size:15px; line-height:1.75; resize:vertical;
             font-family:inherit; background:#fff; color:#232323; }
  textarea:focus { outline:none; border-color:#3E5C76; }

  .row { display:flex; gap:14px; flex-wrap:wrap; }
  .row > div { flex:1; min-width:190px; }
  select { width:100%; border:1px solid #E4E0D5; border-radius:6px; padding:10px 12px;
           font-size:14px; background:#fff; color:#232323; }
  select:focus { outline:none; border-color:#3E5C76; }

  .slider { display:flex; align-items:center; gap:12px; padding-top:4px; }
  .slider input[type=range] { flex:1; accent-color:#3E5C76; }
  .slider .val { font-size:13px; color:#3E5C76; width:46px; text-align:right;
                 font-variant-numeric:tabular-nums; }

  .filebtn { display:inline-block; padding:8px 14px; border:1px solid #E4E0D5;
             border-radius:5px; font-size:13px; color:#3E5C76; cursor:pointer;
             margin-top:10px; background:#fff; }
  .filebtn:hover { border-color:#3E5C76; }
  .note { font-size:12px; color:#9A9A90; line-height:1.7; margin-top:8px; }

  button.go { width:100%; padding:13px; border:none; border-radius:6px; background:#3E5C76;
              color:#fff; font-size:15px; letter-spacing:.3px; cursor:pointer;
              transition:background .15s; }
  button.go:hover { background:#334C62; }
  button.go:disabled { background:#B6C2CB; cursor:default; }

  .state { margin-top:12px; font-size:13px; min-height:20px; display:none;
           align-items:center; gap:8px; }
  .state.show { display:flex; }
  .state .dot { width:7px; height:7px; border-radius:50%; flex:none; }
  .s-idle .dot { background:#B7B7AC; }
  .s-idle { color:#8E8E84; }
  .s-wait .dot { background:#B08A3A; }
  .s-wait { color:#8A6A2A; }
  .s-ok .dot { background:#3E5C76; }
  .s-ok { color:#3E5C76; }
  .s-err .dot { background:#A8402F; }
  .s-err { color:#A8402F; }

  .bar { height:2px; background:#EDEAE1; margin-top:10px; border-radius:2px;
         overflow:hidden; display:none; }
  .bar.show { display:block; }
  .bar i { display:block; height:100%; width:0; background:#3E5C76;
           transition:width .3s ease; }

  .result { margin-top:12px; display:none; }
  audio { width:100%; height:40px; }
  .dlrow { display:flex; align-items:center; gap:12px; margin-top:12px; }

  .his-title { display:flex; align-items:center; justify-content:space-between; }
  .his { display:flex; align-items:center; gap:12px; padding:12px 0;
         border-bottom:1px solid #F1EEE5; }
  .his:last-child { border-bottom:none; }
  .his .info { flex:1; min-width:0; }
  .his .txt { font-size:14px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .his .meta { font-size:12px; color:#9A9A90; margin-top:4px;
               font-variant-numeric:tabular-nums; }
  .his audio { width:110px; height:32px; flex:none; }
  .his button { border:none; background:none; color:#A8402F; font-size:12px;
                cursor:pointer; padding:4px 6px; flex:none; }
  .empty { font-size:13px; color:#9A9A90; padding:10px 0; }
  .foot { font-size:12px; color:#A5A59C; text-align:center; margin-top:28px; }
  .foot a { color:#A5A59C; text-decoration:underline; text-underline-offset:2px; }
  .foot a:hover { color:#3E5C76; }
</style>
</head>
<body>
<div class="wrap">
  <div class="head">
    <h1>SheroTalker</h1>
    <span class="badge">本地合成 · 不联网</span>
  </div>
  <p class="sub">文字只在这台电脑上转换成语音，不上传任何服务器。长文本自动按句合成，最终得到一个完整 MP3。</p>

  <div class="card">
    <label>文字内容</label>
    <textarea id="text" placeholder="粘贴文字，或导入 TXT 文件……"></textarea>
    <label class="filebtn" for="file">导入 TXT 文件</label>
    <input type="file" id="file" accept=".txt,text/plain" style="display:none" onchange="loadFile()">
    <div class="note" id="counter">0 字</div>
  </div>

  <div class="card">
    <div class="row">
      <div>
        <label>音色</label>
        <select id="voice">
{{VOICE_OPTIONS}}
        </select>
      </div>
      <div>
        <label>语速</label>
        <div class="slider">
          <input type="range" id="speed" min="{{SPEED_MIN}}" max="{{SPEED_MAX}}" step="0.05" value="1.0">
          <span class="val" id="speedVal">1.00x</span>
        </div>
      </div>
    </div>
  </div>

  <button class="go" id="go" onclick="run()">生成语音</button>
  <div class="bar" id="bar"><i id="barFill"></i></div>
  <div class="state" id="state"><span class="dot"></span><span id="stateText"></span></div>

  <div class="result" id="result">
    <div class="card">
      <audio id="player" controls></audio>
      <div class="dlrow">
        <a id="dl" class="filebtn" download="语音.mp3">下载 MP3</a>
        <span class="note" id="resultMeta"></span>
      </div>
    </div>
  </div>

  <div class="card" style="margin-top:24px">
    <div class="his-title">
      <label style="margin:0">历史记录</label>
      <button class="filebtn" style="margin:0;padding:4px 10px;font-size:12px"
              onclick="reveal()">打开文件夹</button>
    </div>
    <div id="history" style="margin-top:8px"></div>
  </div>

  <p class="foot">服务只在本机运行 · <a href="#" onclick="quitApp();return false;">退出 SheroTalker</a></p>
</div>

<script>
const $ = id => document.getElementById(id);
let busy = false;

$('speed').oninput = e => $('speedVal').textContent = (+e.target.value).toFixed(2) + 'x';
$('text').oninput = e => $('counter').textContent = e.target.value.length + ' 字';

function setState(kind, text) {
  const s = $('state');
  s.className = 'state show s-' + kind;
  $('stateText').textContent = text;
}
function clearState() { $('state').className = 'state'; }
function setBar(ratio) {
  const b = $('bar');
  if (ratio === null) { b.className = 'bar'; $('barFill').style.width = '0'; return; }
  b.className = 'bar show';
  $('barFill').style.width = Math.min(100, ratio * 100) + '%';
}

function loadFile() {
  const f = $('file').files[0];
  if (!f) return;
  const r = new FileReader();
  r.onload = e => { $('text').value = e.target.result; $('text').oninput({target: $('text')}); };
  r.readAsText(f, 'UTF-8');
}

function fmtDur(s) {
  if (!s) return '';
  const m = Math.floor(s / 60), sec = Math.round(s % 60);
  return m ? `${m}分${sec}秒` : `${sec}秒`;
}

function renderHistory(items) {
  const box = $('history');
  if (!items || !items.length) { box.innerHTML = '<div class="empty">还没有生成过语音</div>'; return; }
  box.innerHTML = items.map(x => `
    <div class="his">
      <div class="info">
        <div class="txt">${escapeHtml(x.preview || '')}</div>
        <div class="meta">${x.time} · ${x.voice} · ${fmtDur(x.duration)} · ${x.chars} 字</div>
      </div>
      <audio controls preload="none" src="/api/audio/${x.id}"></audio>
      <button onclick="del('${x.id}')">删除</button>
    </div>`).join('');
}
function escapeHtml(s) {
  return s.replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

async function refreshHistory() {
  try {
    const r = await fetch('/api/history');
    renderHistory(await r.json());
  } catch (e) {}
}

async function del(id) {
  if (!confirm('删除这条记录？音频文件也会一起删除。')) return;
  await fetch('/api/history/' + id, {method:'DELETE'});
  refreshHistory();
}

const LOCAL_HEADER = {'X-SheroTalker': '1'};

async function reveal() {
  try { await fetch('/api/reveal', {method:'POST', headers: LOCAL_HEADER}); } catch (e) {}
}

async function quitApp() {
  if (!confirm('退出 SheroTalker？服务会停止，本页随后失效。')) return;
  try { await fetch('/api/quit', {method:'POST', headers: LOCAL_HEADER}); } catch (e) {}
  document.body.innerHTML =
    '<p style="max-width:640px;margin:0 auto;padding:64px 16px;text-align:center;' +
    'font-size:14px;line-height:1.9;color:#7A7A72">SheroTalker 已退出。<br>' +
    '下次双击应用图标即可重新启动。</p>';
}

async function run() {
  if (busy) return;
  const text = $('text').value.trim();
  if (!text) { setState('err', '请先输入文字'); return; }

  busy = true;
  const btn = $('go');
  btn.disabled = true; btn.textContent = '正在合成……';
  $('result').style.display = 'none';
  setState('wait', '正在准备引擎……');
  setBar(0);

  try {
    const r = await fetch('/api/tts', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({text, voice: $('voice').value, speed: +$('speed').value})
    });
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));

    const job = j.job;
    let item = null;
    while (true) {
      await new Promise(res => setTimeout(res, 500));
      const pr = await fetch('/api/progress/' + job);
      const p = await pr.json();
      if (p.state === 'done') { item = p.item; break; }
      if (p.state === 'error') throw new Error(p.error || '合成失败');
      if (p.state === 'unknown') throw new Error('任务丢失，请重试');
      const total = p.total || 0, done = p.done || 0;
      setBar(total ? done / total : 0);
      setState('wait', total ? `正在合成 · 已完成 ${done} / ${total} 句` : '正在合成……');
    }

    setBar(1);
    const src = '/api/audio/' + item.id;
    $('player').src = src;
    $('dl').href = src;
    $('dl').download = 'SheroTalker_' + item.id;
    $('resultMeta').textContent = `${item.voice} · ${fmtDur(item.duration)} · ${item.chars} 字`;
    $('result').style.display = 'block';
    setState('ok', '已完成，可以试听或下载');
    refreshHistory();
  } catch (e) {
    setBar(null);
    setState('err', e.message);
  }

  busy = false;
  btn.disabled = false; btn.textContent = '生成语音';
}

refreshHistory();
setState('idle', '就绪 · 粘贴文字或导入 TXT，然后点「生成语音」');
</script>
</body>
</html>'''


if __name__ == "__main__":
    print(f"{APP_NAME} 启动中……  数据目录：{DATA}", flush=True)

    if "--download-models" in sys.argv:
        miss = missing_models()
        if miss:
            print("开始下载模型……", flush=True)
            download_models(miss)
        else:
            print("模型已齐全，无需下载。", flush=True)
        sys.exit(0)

    miss = missing_models()
    if miss:
        # 启动阶段不自动下载：210MB 会让启动器等超时，用户也看不到进度
        print("模型文件缺失：" + "、".join(m[0] for m in miss), flush=True)
        print("请先运行「首次安装」下载模型。", flush=True)
        sys.exit(2)

    port = int(os.environ.get("SHEROTALKER_PORT", "8520"))
    url = f"http://127.0.0.1:{port}"
    print(f"服务已启动 → {url}", flush=True)
    if os.environ.get("SHEROTALKER_NO_BROWSER") != "1":
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
