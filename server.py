"""
Web 文章生成器 · 本地服务器 v2

GET  /                              → 预览器界面
GET  /api/articles                  → 文章列表
GET  /api/images?article={stem}     → 指定文章的配图列表
GET  /api/article/<name>            → 文章内容（自动剥离内嵌图片）
GET  /images/<article>/<filename>   → 配图静态文件

POST /api/generate-article          → 启动生成任务，返回 {job_id}
GET  /api/generate-progress/<id>    → SSE 进度流
"""

import os, json, re, subprocess, threading, time, uuid, pty, shutil
from pathlib import Path
from flask import Flask, jsonify, send_file, send_from_directory, request, abort, Response
import requests

# ⚠️ DEPRECATED: v1.0 Claude CLI 模式
CLAUDE_BIN = Path.home() / ".local/bin/claude"
CLAUDE_ENV  = {**os.environ, "HTTPS_PROXY": "http://127.0.0.1:7890",
               "HTTP_PROXY": "http://127.0.0.1:7890"}

app = Flask(__name__, static_folder=None)

BASE_DIR   = Path(__file__).parent
ARTICLES   = BASE_DIR / "articles"
IMAGES     = BASE_DIR / "images"
INDEX_HTML = BASE_DIR / "index.html"

# ⚠️ DEPRECATED: v1.0 图片生成脚本
SKILL_SCRIPT = Path("/Users/yihan_guo/Desktop/vibe coding实操/写作自动生图的skill/scripts/generate_images.py")

STYLE_SUFFIX = (
    "Style: hand-drawn manga illustration, warm and cozy color palette, "
    "friendly and heartwarming atmosphere, clean layout with a clear subject, "
    "landscape or square composition, suitable for WeChat and Xiaohongshu article illustration"
)

# ── v2.0: 加载 .env ──
def _load_dotenv():
    """极简 .env 解析（不引入 python-dotenv 依赖）"""
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v

_load_dotenv()

DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
DEEPSEEK_API_URL = "https://api.deepseek.com/v1/chat/completions"
DEEPSEEK_MODEL = "deepseek-chat"

# ── article-illustrator driver ──
DRIVER_MJS = Path.home() / ".claude/plugins/local-marketplace/plugins/article-illustrator/skills/article-illustrator/driver.mjs"

# ── v2.0: 生文案 system prompt ──
TEXT_SYSTEM_PROMPT = (
    "你是专业中文内容创作者，擅长撰写公众号、博客和小红书风格的文章。"
    "输出纯 Markdown 格式，H1 标题 + H2/H3 章节结构，内容充实。"
    "文章正文里不要插入图片 Markdown 语法。"
)

# ─────────────────────────────────────────
# 工具函数
# ─────────────────────────────────────────
def make_slug(name: str) -> str:
    """文章名 → 安全的文件夹名（保留中文和字母数字）"""
    slug = re.sub(r'[^\w一-鿿]', '_', name)
    return slug.strip('_') or "article"

def get_article_image_dir(stem: str) -> Path:
    """返回文章对应的图片子目录（可能用原名或 slug）"""
    # 先尝试精确匹配
    direct = IMAGES / stem
    if direct.exists():
        return direct
    # 再尝试 slug
    slugged = IMAGES / make_slug(stem)
    if slugged.exists():
        return slugged
    return direct  # 不存在时返回精确路径（create 时用）

# ─────────────────────────────────────────
# 静态页面
# ─────────────────────────────────────────
@app.route("/")
def index():
    return send_file(INDEX_HTML)

# ─────────────────────────────────────────
# 图片静态文件（支持子目录）
# ─────────────────────────────────────────
@app.route("/images/<path:rel_path>")
def serve_image(rel_path):
    full = IMAGES / rel_path
    if not full.exists():
        abort(404)
    return send_from_directory(full.parent, full.name)

# ─────────────────────────────────────────
# API: 文章列表
# ─────────────────────────────────────────
@app.route("/api/articles")
def api_articles():
    result = []
    for f in sorted(ARTICLES.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True):
        img_dir = get_article_image_dir(f.stem)
        img_count = len(list(img_dir.glob("*.jpg"))) if img_dir.exists() else 0
        result.append({
            "filename": f.name,
            "name": f.stem,
            "modified": f.stat().st_mtime,
            "image_count": img_count,
        })
    return jsonify(result)

# ─────────────────────────────────────────
# API: 文章内容
# ─────────────────────────────────────────
@app.route("/api/article/<name>")
def api_article(name):
    import urllib.parse
    decoded = urllib.parse.unquote(name)

    path = None
    for f in ARTICLES.glob("*.md"):
        if f.stem == decoded or f.name == decoded or f.stem == name or f.name == name:
            path = f
            break

    if not path:
        abort(404)

    content = path.read_text(encoding="utf-8")

    # 剥离内嵌图片 Markdown（图片由前端 JS 从 /api/images 注入，避免重复）
    content = re.sub(
        r'\n?!\[[^\]]*\]\([^)]+\.(?:jpg|jpeg|png|gif|webp)\)\n?',
        '\n', content
    )

    return jsonify({"name": path.stem, "content": content})

# ─────────────────────────────────────────
# API: 指定文章的图片列表
# ─────────────────────────────────────────
@app.route("/api/images")
def api_images():
    article = request.args.get("article", "")
    import urllib.parse
    article = urllib.parse.unquote(article)

    if article:
        img_dir = get_article_image_dir(article)
    else:
        img_dir = IMAGES

    if not img_dir.exists():
        return jsonify([])

    result = []
    for f in sorted(img_dir.glob("*.jpg")):
        m = re.search(r'_(\d+)_', f.name)
        idx = int(m.group(1)) if m else len(result) + 1
        # URL path relative to /images/
        rel = f.relative_to(IMAGES)
        result.append({
            "index": idx,
            "url": "/images/" + str(rel).replace("\\", "/"),
            "filename": f.name,
        })
    result.sort(key=lambda x: x["index"])
    return jsonify(result)

# ─────────────────────────────────────────
# 生成任务管理
# ─────────────────────────────────────────
_jobs: dict = {}   # job_id → {"events": [], "done": False}

def _emit(job_id: str, **kwargs):
    _jobs[job_id]["events"].append(kwargs)

# ANSI / 控制码清洗（Claude CLI 在 TTY 模式下会输出大量 ANSI 码）
_ANSI_RE = re.compile(
    r'\x1b'              # ESC
    r'(?:'
    # 顺序很关键：长模式先匹配，防止 Fe 短模式提前消耗开头
    r'\[[0-?]*[ -/]*[@-~]'   # 1. CSI 序列: ESC [ ... final byte
    r'|\][^\x07\x1b]*\x07'   # 2. OSC 序列: ESC ] ... BEL  （必须在 Fe 之前，因为 ] 在 Fe 范围内）
    r'|\([0-9A-Za-z]'         # 3. 字符集切换: ESC ( B  （( 不在 Fe 范围内，但顺序无影响）
    r'|[0-9A-Za-z]'           # 4. 单字符序列: ESC 7 ESC 8 等（数字不在 Fe 范围内，提前处理）
    r'|[@-Z\\-_]'             # 5. 其余 2 字符 Fe 序列（兜底）
    r')'
)

def _clean_chunk(raw: bytes) -> str:
    """解码 PTY 输出，去除 ANSI 码和不可见控制字符，保留 \\n \\t。"""
    text = raw.decode("utf-8", errors="replace")
    text = _ANSI_RE.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "")
    # 去掉剩余不可见控制字符（\x00-\x1f 中排除 \n \t）
    text = "".join(c for c in text if c in "\n\t" or ord(c) >= 0x20)
    return text

def _stream_claude_pty(prompt: str, job_id: str) -> str:
    """通过伪终端（PTY）运行 claude --print，实时流式转发输出到 SSE。

    直接用 PIPE 时 Claude CLI 会全缓冲，要等进程结束才 flush。
    PTY 让 CLI 认为在写终端，触发行缓冲/即时 flush。
    """
    master_fd, slave_fd = pty.openpty()
    proc = subprocess.Popen(
        [str(CLAUDE_BIN), "--print"],
        stdin=subprocess.PIPE,
        stdout=slave_fd,
        stderr=slave_fd,        # stderr 也走同一 PTY，避免乱序
        env=CLAUDE_ENV
    )
    os.close(slave_fd)          # 父进程不需要 slave 端
    proc.stdin.write(prompt.encode("utf-8"))
    proc.stdin.close()

    full_text = ""
    kill_t = threading.Timer(300, proc.kill)
    kill_t.start()
    try:
        while True:
            try:
                raw = os.read(master_fd, 512)
            except OSError:
                break           # slave 端关闭时 read 会抛 EIO
            if not raw:
                break
            chunk = _clean_chunk(raw)
            if chunk:
                full_text += chunk
                _emit(job_id, type="stream", content=chunk)
        proc.wait()
        kill_t.cancel()
    except Exception:
        proc.kill()
        kill_t.cancel()
        raise
    finally:
        try:
            os.close(master_fd)
        except OSError:
            pass

    if proc.returncode == -9:
        raise RuntimeError("Claude CLI 超时（300 秒）")
    return full_text

def _generate_worker(job_id: str, topic: str, style: str):
    """后台线程：生成文章 + 配图"""
    _emit(job_id, type="step", step=1, status="running",
          message="✏️ 正在生成文章文案...")

    try:
        prompt = f"""你是专业中文内容创作者，请为以下主题写一篇高质量文章，并在结尾附上3个配图场景描述。

主题：{topic}
{f'风格/语气：{style}' if style else ''}

文章要求：
- Markdown 格式，H1 标题 + H2/H3 章节结构
- 内容充实，1500-2500 字
- 文章正文里不要插入图片

完成正文后，另起一行写 ---IMAGE_PROMPTS--- 然后直接输出（不要代码块）：
{{"image_prompts":[
  {{"index":1,"label":"开头","scene":"英文20-40词，描述文章开头最有画面感的场景"}},
  {{"index":2,"label":"中段","scene":"英文20-40词，描述文章中段最有画面感的场景"}},
  {{"index":3,"label":"结尾","scene":"英文20-40词，描述文章结尾最有画面感的场景"}}
]}}

重要：只输出文章正文和配图JSON，不要在末尾加TL;DR总结或其他补充说明。"""

        # ── PTY 流式调用 Claude CLI ──
        full_text = _stream_claude_pty(prompt, job_id)

        # 剥离 Claude Code 自动追加的 TL;DR 尾巴（--- 后接 > 块引用）
        full_text = re.sub(r'\n+---+\n+>.*$', '', full_text, flags=re.DOTALL).strip()

        # ── 拆分文章正文 与 图片 prompts ──
        if "---IMAGE_PROMPTS---" in full_text:
            article_md, prompts_raw = full_text.split("---IMAGE_PROMPTS---", 1)
        else:
            article_md = full_text
            prompts_raw = ""

        article_md = article_md.strip()
        word_count = len(article_md)

        # ── 保存文章 ──
        slug = make_slug(topic[:40])
        filename = f"{slug}.md"
        filepath = ARTICLES / filename
        filepath.write_text(article_md, encoding="utf-8")

        _jobs[job_id]["filename"] = filename
        _jobs[job_id]["article_slug"] = slug
        _emit(job_id, type="step", step=1, status="done",
              message=f"✅ 文案生成完成（约 {word_count} 字）")

        # ── 解析图片 prompts ──
        _emit(job_id, type="step", step=2, status="running",
              message="🎨 提炼配图场景描述...")

        prompts = []
        if prompts_raw.strip():
            try:
                data = json.loads(prompts_raw.strip())
                for p in data.get("image_prompts", []):
                    prompts.append(f"{p['scene']} {STYLE_SUFFIX}")
            except Exception:
                pass

        if len(prompts) < 3:
            # Fallback
            prompts = [
                f"A person engaged with {topic[:50]}, warm cozy atmosphere, desk lamp lighting. {STYLE_SUFFIX}",
                f"A focused professional working on {topic[:50]}, notes and ideas around. {STYLE_SUFFIX}",
                f"A determined person looking forward confidently about {topic[:50]}, bright horizon. {STYLE_SUFFIX}",
            ]

        _emit(job_id, type="step", step=2, status="done",
              message="✅ 配图场景提炼完成")

        # ── 生成图片 ──
        _emit(job_id, type="step", step=3, status="running",
              message="🖼️ AI 配图生成中（约 60 秒）...")

        img_dir = IMAGES / slug
        img_dir.mkdir(parents=True, exist_ok=True)

        import tempfile
        tmp = Path(tempfile.mktemp(suffix=".json"))
        tmp.write_text(json.dumps({"prompts": prompts}, ensure_ascii=False))

        result = subprocess.run(
            ["python3", str(SKILL_SCRIPT), str(tmp), str(img_dir)],
            capture_output=True, text=True, timeout=360
        )
        tmp.unlink(missing_ok=True)

        if result.returncode == 0:
            img_count = len(list(img_dir.glob("*.jpg")))
            _emit(job_id, type="step", step=3, status="done",
                  message=f"✅ {img_count} 张配图生成完成！")
            _emit(job_id, type="done", filename=filename, slug=slug)
        else:
            _emit(job_id, type="step", step=3, status="error",
                  message=f"⚠️ 配图生成失败（文章已保存）")
            _emit(job_id, type="done", filename=filename, slug=slug, warn="images_failed")

    except Exception as e:
        _emit(job_id, type="error", message=str(e))

    finally:
        _jobs[job_id]["done"] = True

# ─────────────────────────────────────────
# API: 启动生成任务
# ─────────────────────────────────────────
@app.route("/api/generate-article", methods=["POST"])
def api_generate_article():
    data = request.get_json(force=True, silent=True) or {}
    topic = data.get("topic", "").strip()
    style = data.get("style", "").strip()

    if not topic:
        return jsonify({"ok": False, "message": "请输入文章主题"}), 400

    job_id = str(uuid.uuid4())[:8]
    _jobs[job_id] = {"events": [], "done": False, "filename": None}

    threading.Thread(target=_generate_worker, args=(job_id, topic, style), daemon=True).start()
    return jsonify({"ok": True, "job_id": job_id})

# ─────────────────────────────────────────
# API: SSE 进度流
# ─────────────────────────────────────────
@app.route("/api/generate-progress/<job_id>")
def api_generate_progress(job_id):
    def event_stream():
        sent = 0
        while True:
            job = _jobs.get(job_id)
            if not job:
                yield f"data: {json.dumps({'type':'error','message':'任务不存在'})}\n\n"
                return
            events = job["events"]
            while sent < len(events):
                yield f"data: {json.dumps(events[sent], ensure_ascii=False)}\n\n"
                sent += 1
            if job["done"]:
                return
            time.sleep(0.3)

    return Response(
        event_stream(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )

# ─────────────────────────────────────────
# CORS
# ─────────────────────────────────────────
@app.after_request
def add_cors(r):
    r.headers["Access-Control-Allow-Origin"] = "*"
    return r

if __name__ == "__main__":
    print("=" * 50)
    print("🚀 Web 文章生成器已启动")
    print("   打开浏览器访问: http://localhost:5050")
    print("=" * 50)
    app.run(port=5050, debug=False)
