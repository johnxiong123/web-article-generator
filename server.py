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

# ── job 清理 ──
def _cleanup_old_jobs():
    """清理超过 10 分钟未活动的 job"""
    now = time.time()
    stale = [jid for jid, j in list(_jobs.items())
             if j.get("done") and now - j.get("_updated", 0) > 600]
    for jid in stale:
        del _jobs[jid]

def _touch_job(job_id):
    if job_id in _jobs:
        _jobs[job_id]["_updated"] = time.time()

def _cleanup_snapshots(snap_dir, keep=20):
    """只保留最近 N 个快照"""
    snaps = sorted(snap_dir.glob("*.snapshot.md"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in snaps[keep:]:
        old.unlink(missing_ok=True)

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
        img_count = len(list(img_dir.glob("*.jpg")) + list(img_dir.glob("*.png"))) if img_dir.exists() else 0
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

    # ?raw=1 返回原文（编辑模式用）
    if request.args.get("raw") == "1":
        orig = path.read_text(encoding="utf-8")
        return jsonify({"name": path.stem, "content": orig})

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
    for f in sorted(list(img_dir.glob("*.jpg")) + list(img_dir.glob("*.png"))):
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

# ═══════════════════════════════════════════
# v2.0: 生文案
# ═══════════════════════════════════════════

def _generate_text_worker(job_id: str, topic: str, style: str, requirements: str = ""):
    """后台线程：调 DeepSeek API 生文案（含重试 + 响应校验）"""
    _emit(job_id, type="step", step="text", status="running",
          message="✏️ 正在生成文案...")
    _touch_job(job_id)

    try:
        user_content = f"主题：{topic}"
        if requirements:
            user_content += f"\n要求：{requirements}"
        if style:
            user_content += f"\n风格：{style}"

        payload = {
            "model": DEEPSEEK_MODEL,
            "messages": [
                {"role": "system", "content": TEXT_SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
            "stream": False,
            "temperature": 0.8,
            "max_tokens": 4096,
        }

        article_md = ""
        max_retries = 2
        for attempt in range(max_retries + 1):
            if attempt > 0:
                _emit(job_id, type="step", step="text", status="running",
                      message=f"✏️ 重试第 {attempt} 次...")
            try:
                resp = requests.post(
                    DEEPSEEK_API_URL,
                    headers={
                        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                    timeout=120,
                )

                if resp.status_code == 429:
                    if attempt < max_retries:
                        time.sleep(3)
                        continue
                    _emit(job_id, type="error", message="DeepSeek API 限流，请稍后重试")
                    return

                if resp.status_code != 200:
                    _emit(job_id, type="error",
                          message=f"DeepSeek API 返回 {resp.status_code}: {resp.text[:200]}")
                    return

                data = resp.json()
                choices = data.get("choices")
                if not choices or not isinstance(choices, list) or len(choices) == 0:
                    _emit(job_id, type="error", message="DeepSeek 返回了空内容，请重试")
                    return

                msg = choices[0].get("message", {})
                article_md = (msg.get("content") or "").strip()

                if not article_md:
                    if attempt < max_retries:
                        time.sleep(2)
                        continue
                    _emit(job_id, type="error", message="DeepSeek 返回了空白文章，请尝试换个主题")
                    return

                break  # success

            except requests.exceptions.Timeout:
                if attempt < max_retries:
                    continue
                _emit(job_id, type="error", message="DeepSeek API 超时，请稍后重试")
                return

        if not article_md:
            return

        # 保存草稿
        slug = make_slug(topic[:40])
        filename = f"{slug}.md"
        filepath = ARTICLES / filename

        # 快照（如果已有同名文件）
        if filepath.exists():
            snap_dir = BASE_DIR / "snapshots"
            snap_dir.mkdir(exist_ok=True)
            stamp = int(time.time() * 1000)
            snap_path = snap_dir / f"{slug}.{stamp}.snapshot.md"
            snap_path.write_text(filepath.read_text(encoding="utf-8"), encoding="utf-8")
            _cleanup_snapshots(snap_dir, keep=20)

        filepath.write_text(article_md, encoding="utf-8")

        _jobs[job_id]["filename"] = filename
        _jobs[job_id]["article_slug"] = slug
        _emit(job_id, type="step", step="text", status="done",
              message=f"✅ 文案生成完成（约 {len(article_md)} 字）")
        _emit(job_id, type="done", filename=filename, slug=slug)

    except Exception as e:
        _emit(job_id, type="error", message=f"文案生成失败: {e}")
    finally:
        _jobs[job_id]["done"] = True
        _touch_job(job_id)
        _cleanup_old_jobs()


@app.route("/api/generate-text", methods=["POST"])
def api_generate_text():
    data = request.get_json(force=True, silent=True) or {}
    topic = data.get("topic", "").strip()
    style = data.get("style", "").strip()
    requirements = data.get("requirements", "").strip()

    if not topic:
        return jsonify({"ok": False, "message": "请输入文章主题"}), 400
    if not DEEPSEEK_API_KEY:
        return jsonify({"ok": False, "message": "未配置 DEEPSEEK_API_KEY，请在 .env 中设置"}), 500

    job_id = str(uuid.uuid4())[:8]
    _jobs[job_id] = {"events": [], "done": False, "filename": None}

    threading.Thread(
        target=_generate_text_worker,
        args=(job_id, topic, style, requirements),
        daemon=True,
    ).start()
    return jsonify({"ok": True, "job_id": job_id})


# ═══════════════════════════════════════════
# v2.0: 生图
# ═══════════════════════════════════════════

def _generate_images_worker(job_id: str, article_slug: str, position: str, count: int = 3):
    """后台线程：编排 driver.mjs 生配图"""
    _emit(job_id, type="step", step="images", status="running",
          message="🖼️ 正在分析文章锚点...")
    _touch_job(job_id)

    # Pre-flight: Node 和 driver.mjs 是否可用
    if not shutil.which("node"):
        _emit(job_id, type="error", message="未找到 Node.js，请先安装 Node.js（https://nodejs.org）")
        return
    if not DRIVER_MJS.exists():
        _emit(job_id, type="error", message=f"配图驱动脚本未找到: {DRIVER_MJS}")
        return

    try:
        article_path = None
        for f in ARTICLES.glob("*.md"):
            if f.stem == article_slug or make_slug(f.stem) == article_slug:
                article_path = f
                break
        # fallback: exact match on filename
        if not article_path:
            cand = ARTICLES / f"{article_slug}.md"
            if cand.exists():
                article_path = cand

        if not article_path or not article_path.exists():
            _emit(job_id, type="error", message=f"文章文件未找到: {article_slug}")
            return

        out_dir = BASE_DIR / "candidates" / article_path.stem
        out_dir.mkdir(parents=True, exist_ok=True)

        # Step 1: 定锚点
        anchors_result = subprocess.run(
            ["node", str(DRIVER_MJS), "anchors", "--article", str(article_path)],
            capture_output=True, text=True, timeout=30,
        )
        if anchors_result.returncode != 0:
            _emit(job_id, type="error",
                  message=f"锚点分析失败: {anchors_result.stderr[:200]}")
            return

        anchors_data = json.loads(anchors_result.stdout)
        anchor_items = anchors_data.get("anchors", [])

        if not anchor_items:
            _emit(job_id, type="error", message="未能分析出文章锚点")
            return

        _emit(job_id, type="step", step="images", status="running",
              message=f"🎨 为 {len(anchor_items)} 个锚点生成插画 prompt...")

        # Step 2: 用 DeepSeek 为每个锚点写插画 prompt
        anchor_texts = "\n\n".join(
            f"锚点{i+1}（{a['zone']}，文章第{a['paragraphIndex']}段）:\n{a['anchorText']}"
            for i, a in enumerate(anchor_items)
        )

        prompt_payload = {
            "model": DEEPSEEK_MODEL,
            "messages": [
                {"role": "system", "content": (
                    "你是专业插画描述师。根据文章段落内容，为每个锚点写一段生动的插画英文 prompt（20-40词）。"
                    "描述画面场景、风格、色调，不要包含文字/水印要求。"
                    "输出纯 JSON 数组，格式：[{\"name\":\"front\",\"prompt\":\"...\"}]，name 为 front/middle/end。"
                )},
                {"role": "user", "content": f"文章主题：{article_slug}\n\n各锚点段落:\n{anchor_texts}"},
            ],
            "stream": False,
            "temperature": 0.9,
            "max_tokens": 1024,
        }

        prompt_resp = requests.post(
            DEEPSEEK_API_URL,
            headers={
                "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
                "Content-Type": "application/json",
            },
            json=prompt_payload,
            timeout=60,
        )

        if prompt_resp.status_code != 200:
            _emit(job_id, type="error",
                  message=f"生成插画 prompt 失败: {prompt_resp.status_code}")
            return

        prompt_text = prompt_resp.json()["choices"][0]["message"]["content"].strip()
        # 提取 JSON（可能包在 ``` 里）
        if "```" in prompt_text:
            parts = prompt_text.split("```")
            prompt_text = parts[1] if len(parts) > 1 else prompt_text
            if prompt_text.startswith("json"):
                prompt_text = prompt_text[4:]
            prompt_text = prompt_text.strip()

        items = json.loads(prompt_text)
        if isinstance(items, dict) and "items" in items:
            items = items["items"]

        # Step 3: 组装 spec.json
        import tempfile
        spec = {
            "model": "gemini-3-pro-image-preview",
            "size": "16:9",
            "resolution": "2K",
            "items": items,
        }
        tmp_spec = Path(tempfile.mktemp(suffix=".json"))
        tmp_spec.write_text(json.dumps(spec, ensure_ascii=False))

        _emit(job_id, type="step", step="images", status="running",
              message="🖼️ AI 配图生成中（约 60 秒）...")

        # Step 4: 调 driver.mjs generate
        env_path = BASE_DIR / ".env"
        gen_result = subprocess.run(
            [
                "node", str(DRIVER_MJS), "generate",
                "--spec", str(tmp_spec),
                "--out", str(out_dir),
                "--env", str(env_path),
            ],
            capture_output=True, text=True, timeout=360,
        )
        tmp_spec.unlink(missing_ok=True)

        if gen_result.returncode in (0, 2):
            manifest_data = json.loads(gen_result.stdout)
            manifest = manifest_data.get("manifest", [])
            completed = [m for m in manifest if m["status"] == "completed"]
            failed = [m for m in manifest if m["status"] != "completed"]

            _emit(job_id, type="step", step="images", status="done",
                  message=f"✅ 配图生成完成：{len(completed)} 张成功"
                          + (f"，{len(failed)} 张失败" if failed else ""))
            _emit(job_id, type="done", slug=article_slug,
                  candidates=len(completed))
        else:
            _emit(job_id, type="step", step="images", status="error",
                  message=f"⚠️ 配图生成失败: {gen_result.stderr[:200]}")

    except Exception as e:
        _emit(job_id, type="error", message=f"配图生成失败: {e}")
    finally:
        _jobs[job_id]["done"] = True
        _touch_job(job_id)
        _cleanup_old_jobs()


@app.route("/api/generate-images", methods=["POST"])
def api_generate_images():
    data = request.get_json(force=True, silent=True) or {}
    article_slug = data.get("article", "").strip()
    position = data.get("position", "all")
    count = data.get("count", 3)

    if not article_slug:
        return jsonify({"ok": False, "message": "请指定文章"}), 400

    job_id = str(uuid.uuid4())[:8]
    _jobs[job_id] = {"events": [], "done": False}

    threading.Thread(
        target=_generate_images_worker,
        args=(job_id, article_slug, position, count),
        daemon=True,
    ).start()
    return jsonify({"ok": True, "job_id": job_id})


# ═══════════════════════════════════════════
# v2.0: 统一 SSE 进度
# ═══════════════════════════════════════════

@app.route("/api/progress")
def api_progress():
    job_id = request.args.get("job_id", "")
    if not job_id:
        return jsonify({"error": "missing job_id"}), 400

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
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ═══════════════════════════════════════════
# v2.0: 候选图列表
# ═══════════════════════════════════════════

@app.route("/api/candidates")
def api_candidates():
    article = request.args.get("article", "")
    # strip .md suffix if present
    if article.endswith(".md"):
        article = article[:-3]
    candidates_dir = BASE_DIR / "candidates"

    if article:
        # try exact match first
        article_dir = candidates_dir / article
        if article_dir.exists():
            candidates_dir = article_dir
        else:
            # try stem match (handle slug differences)
            for d in candidates_dir.iterdir():
                if d.is_dir() and (d.name == article or d.name == make_slug(article)):
                    candidates_dir = d
                    break

    if not candidates_dir.exists():
        return jsonify([])

    result = []
    for f in sorted(candidates_dir.glob("*.png")):
        rel = f.relative_to(BASE_DIR)
        result.append({
            "filename": f.name,
            "name": f.stem,
            "url": "/" + str(rel).replace("\\", "/"),
        })
    return jsonify(result)


@app.route("/candidates/<path:rel_path>")
def serve_candidate(rel_path):
    full = BASE_DIR / "candidates" / rel_path
    if not full.exists():
        abort(404)
    return send_from_directory(full.parent, full.name)


# ═══════════════════════════════════════════
# v2.0: 拖拽写回
# ═══════════════════════════════════════════

@app.route("/api/writeback", methods=["POST"])
def api_writeback():
    data = request.get_json(force=True, silent=True) or {}
    article = data.get("article", "").strip()
    op = data.get("op", "insert")
    image_name = data.get("imageName", "").strip()
    after_index = data.get("afterBlockIndex", 0)
    raw_content = data.get("rawContent", "")

    if not article:
        return jsonify({"ok": False, "message": "缺少文章参数"}), 400

    # 定位文章文件
    article_path = None
    for f in ARTICLES.glob("*.md"):
        if f.stem == article or f.name == article:
            article_path = f
            break
    if not article_path:
        return jsonify({"ok": False, "message": "文章未找到"}), 404

    original = article_path.read_text(encoding="utf-8")

    # 快照
    snap_dir = BASE_DIR / "snapshots"
    snap_dir.mkdir(exist_ok=True)
    stamp = int(time.time() * 1000)
    snap_path = snap_dir / f"{article_path.stem}.{stamp}.snapshot.md"
    snap_path.write_text(original, encoding="utf-8")

    # Raw content save (direct write)
    if op == "raw":
        article_path.write_text(raw_content, encoding="utf-8")
        return jsonify({"ok": True, "snapshot": snap_path.name})

    if not image_name:
        return jsonify({"ok": False, "message": "缺少 imageName 参数"}), 400

    # 按空行切块
    blocks = [b.strip() for b in original.split("\n\n") if b.strip()]
    marker = f"[图:{image_name}]"

    if op == "insert":
        at = max(0, min(after_index + 1, len(blocks)))
        blocks.insert(at, marker)
    elif op == "move":
        # Find current position of the marker
        try:
            cur_idx = blocks.index(marker)
        except ValueError:
            cur_idx = -1
        blocks = [b for b in blocks if b != marker]
        if after_index == -2 and cur_idx > 0:
            # Move up one position
            at = cur_idx - 1
        elif after_index == -3 and cur_idx >= 0 and cur_idx < len(blocks):
            # Move down one position
            at = cur_idx + 1
        else:
            at = max(0, min(after_index + 1, len(blocks)))
        blocks.insert(at, marker)
    elif op == "remove":
        blocks = [b for b in blocks if b != marker]

    new_text = "\n\n".join(blocks)
    article_path.write_text(new_text, encoding="utf-8")

    # 把候选图复制到 images/
    candidates_dir = BASE_DIR / "candidates" / article_path.stem
    images_dir = get_article_image_dir(article_path.stem)
    images_dir.mkdir(parents=True, exist_ok=True)

    if candidates_dir.exists():
        for cand_file in candidates_dir.glob(f"{image_name}*.png"):
            dest = images_dir / cand_file.name
            if not dest.exists():
                shutil.copy2(cand_file, dest)

    return jsonify({"ok": True, "snapshot": snap_path.name})


# ═══════════════════════════════════════════
# v2.0: 删除文章
# ═══════════════════════════════════════════

@app.route("/api/article/<name>", methods=["DELETE"])
def api_delete_article(name):
    import urllib.parse
    decoded = urllib.parse.unquote(name)
    if decoded.endswith(".md"):
        decoded = decoded[:-3]

    path = None
    for f in ARTICLES.glob("*.md"):
        if f.stem == decoded or f.name == decoded:
            path = f
            break
    if not path:
        return jsonify({"ok": False, "message": "文章未找到"}), 404

    # 快照（删除前最后一份）
    original = path.read_text(encoding="utf-8")
    snap_dir = BASE_DIR / "snapshots"
    snap_dir.mkdir(exist_ok=True)
    stamp = int(time.time() * 1000)
    snap_path = snap_dir / f"{path.stem}.{stamp}.deleted.snapshot.md"
    snap_path.write_text(original, encoding="utf-8")

    path.unlink()
    return jsonify({"ok": True, "name": path.stem})


# ═══════════════════════════════════════════
# v2.0: API 设置（读/写 .env）
# ═══════════════════════════════════════════

def _mask_key(key: str) -> str:
    """遮掩 API key，只显示首尾字符"""
    key = (key or "").strip()
    if not key:
        return ""
    if len(key) <= 8:
        return key[:2] + "***"
    return key[:3] + "*" * (len(key) - 7) + key[-4:]


def _write_dotenv(updates: dict) -> None:
    """更新 .env 文件中的 key=value（不存在则追加）"""
    env_path = BASE_DIR / ".env"
    lines = []
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()

    updated_keys = set()
    new_lines = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            new_lines.append(line)
            continue
        k, _, _ = stripped.partition("=")
        k = k.strip()
        if k in updates:
            new_lines.append(f"{k}={updates[k]}")
            updated_keys.add(k)
        else:
            new_lines.append(line)

    # 追加未更新过的新 key
    for k, v in updates.items():
        if k not in updated_keys:
            new_lines.append(f"{k}={v}")

    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


@app.route("/api/settings", methods=["GET", "POST"])
def api_settings():
    global DEEPSEEK_API_KEY

    if request.method == "GET":
        deepseek_key = os.environ.get("DEEPSEEK_API_KEY", "")
        apimart_key = os.environ.get("APIMART_API_KEY", "")
        return jsonify({
            "deepseek_configured": bool(deepseek_key),
            "apimart_configured": bool(apimart_key),
            "deepseek_masked": _mask_key(deepseek_key),
            "apimart_masked": _mask_key(apimart_key),
        })

    # POST: 保存设置
    data = request.get_json(force=True, silent=True) or {}
    updates = {}

    # DeepSeek key
    new_ds = (data.get("deepseek_api_key") or "").strip()
    if new_ds:
        updates["DEEPSEEK_API_KEY"] = new_ds

    # APIMart key
    new_am = (data.get("apimart_api_key") or "").strip()
    if new_am:
        updates["APIMART_API_KEY"] = new_am

    if not updates:
        return jsonify({"ok": False, "message": "没有需要更新的设置"}), 400

    try:
        _write_dotenv(updates)
    except Exception as e:
        return jsonify({"ok": False, "message": f"写入 .env 失败: {e}"}), 500

    # 更新运行时变量
    if "DEEPSEEK_API_KEY" in updates:
        os.environ["DEEPSEEK_API_KEY"] = updates["DEEPSEEK_API_KEY"]
        DEEPSEEK_API_KEY = updates["DEEPSEEK_API_KEY"]
    if "APIMART_API_KEY" in updates:
        os.environ["APIMART_API_KEY"] = updates["APIMART_API_KEY"]

    return jsonify({"ok": True, "message": "设置已保存，立即生效"})


# ═══════════════════════════════════════════
# v1.0 旧路由（保留兼容）
# ═══════════════════════════════════════════

# ⚠️ DEPRECATED: 使用 POST /api/generate-text + POST /api/generate-images 替代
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

# ⚠️ DEPRECATED: 使用 GET /api/progress?job_id=x 替代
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
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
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
