# AI 创作工作台 v2.0 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将 web-article-generator 从双栏草稿预览器重构为三板块 AI 创作工作台（生文案 + 生图 + 排版三合一）。

**Architecture:** Flask 后端改造（新增 DeepSeek API 调用 + article-illustrator driver.mjs 编排 + writeback），前端 index.html 从双栏 overlay 式改为三板块固定布局，纯原生 HTML/CSS/JS，零新增运行时依赖。

**Tech Stack:** Python 3 / Flask / DeepSeek API / article-illustrator driver.mjs (Node) / marked.js (CDN) / 原生 HTML/CSS/JS

**Design doc:** `docs/2026-06-07-ai-workbench-v2-design.md`

---

## 文件结构（目标态）

```
web-article-generator/
  server.py                     # Flask 后端（改造）
  index.html                    # 三板块前端（改造）
  .env                          # DEEPSEEK_API_KEY + APIMART_API_KEY
  .gitignore                    # 新增
  articles/                     # 草稿目录（不变）
  images/                       # 已采用配图（不变）
  snapshots/                    # 新增：快照目录
  candidates/                   # 新增：生图候选暂存
  docs/
    2026-06-07-ai-workbench-v2-design.md
    superpowers/plans/
      2026-06-07-ai-workbench-v2.md
```

---

## 阶段 0：项目基础设施

### Task 0：Git 初始化 + .env 模板

**Files:**
- Create: `web-article-generator/.env.example`
- Create: `web-article-generator/.gitignore`
- Create: `web-article-generator/.env`

- [ ] **Step 1: 初始化 git**

```bash
cd /Users/john/AI_xcp/web-article-generator
git init
```

- [ ] **Step 2: 写 .gitignore**

```bash
cat > /Users/john/AI_xcp/web-article-generator/.gitignore << 'EOF'
.env
__pycache__/
*.pyc
.snapshots/
candidates/
snapshots/
.DS_Store
*.snapshot.md
EOF
```

- [ ] **Step 3: 写 .env.example**

```bash
cat > /Users/john/AI_xcp/web-article-generator/.env.example << 'EOF'
DEEPSEEK_API_KEY=sk-your-deepseek-key
APIMART_API_KEY=your-apimart-key
EOF
```

- [ ] **Step 4: 让用户填入真实 key，写 .env**

向用户说明：需要填入 `DEEPSEEK_API_KEY` 和 `APIMART_API_KEY`。等用户确认 key 已就位后继续。

- [ ] **Step 5: 创建新目录**

```bash
mkdir -p /Users/john/AI_xcp/web-article-generator/snapshots
mkdir -p /Users/john/AI_xcp/web-article-generator/candidates
```

- [ ] **Step 6: 提交**

```bash
cd /Users/john/AI_xcp/web-article-generator
git add .gitignore .env.example
git commit -m "chore: init git, add .env.example and .gitignore"
```

---

## 阶段 1：后端核心 API

### Task 1：server.py 加载 .env + DeepSeek 配置

**Files:**
- Modify: `web-article-generator/server.py`

从现在 `server.py` 的头部开始改造。在 import 区域后、Flask app 创建前，增加 `.env` 加载和 DeepSeek 配置。

- [ ] **Step 1: 在现有 import 区域追加 dotenv 加载**

在现有 `import` 块末尾（`from flask import ...` 之后）加入：

```python
# ── 加载 .env ──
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
```

`BASE_DIR` 已在现有代码中定义（`BASE_DIR = Path(__file__).parent`）。

- [ ] **Step 2: 在现有 `STYLE_SUFFIX` 常量旁边增加生文案 system prompt**

```python
TEXT_SYSTEM_PROMPT = (
    "你是专业中文内容创作者，擅长撰写公众号、博客和小红书风格的文章。"
    "输出纯 Markdown 格式，H1 标题 + H2/H3 章节结构，内容充实。"
    "文章正文里不要插入图片 Markdown 语法。"
)
```

- [ ] **Step 3: 提交**

```bash
cd /Users/john/AI_xcp/web-article-generator
git add server.py
git commit -m "feat: load .env, add DeepSeek config and system prompt"
```

---

### Task 2：新增 POST /api/generate-text

**Files:**
- Modify: `web-article-generator/server.py`

在旧 `api_generate_article` 函数之前新增。文本生成为同步 HTTP 调用（DeepSeek API 通常 3-10 秒返回），但用 SSE 报告进度。

- [ ] **Step 1: 在前端新增路由函数**

在 `_jobs: dict = {}` 行之后、`_emit` 函数之后，新增文本生成 worker 和路由：

```python
# ── 生文案 worker ──
def _generate_text_worker(job_id: str, topic: str, style: str, requirements: str = ""):
    """后台线程：调 DeepSeek API 生文案"""
    _emit(job_id, type="step", step="text", status="running",
          message="✏️ 正在生成文案...")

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

        resp = requests.post(
            DEEPSEEK_API_URL,
            headers={
                "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=120,
        )

        if resp.status_code != 200:
            _emit(job_id, type="error",
                  message=f"DeepSeek API 返回 {resp.status_code}: {resp.text[:200]}")
            return

        data = resp.json()
        article_md = data["choices"][0]["message"]["content"].strip()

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

        filepath.write_text(article_md, encoding="utf-8")

        _jobs[job_id]["filename"] = filename
        _jobs[job_id]["article_slug"] = slug
        _emit(job_id, type="step", step="text", status="done",
              message=f"✅ 文案生成完成（约 {len(article_md)} 字）")
        _emit(job_id, type="done", filename=filename, slug=slug)

    except Exception as e:
        _emit(job_id, type="error", message=f"文案生成失败: {e}")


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
```

- [ ] **Step 2: 确认 `requests` 可用**

参考项目 server.py 开头没有 import requests。检查是否可用，若需要则安装：

```bash
cd /Users/john/AI_xcp/web-article-generator
python3 -c "import requests; print('OK')" 2>&1 || pip3 install requests
```

如果已有虚拟环境 `.venv-hf`，先激活再检查。

- [ ] **Step 3: 提交**

```bash
cd /Users/john/AI_xcp/web-article-generator
git add server.py
git commit -m "feat: add POST /api/generate-text with DeepSeek API"
```

---

### Task 3：新增 POST /api/generate-images

**Files:**
- Modify: `web-article-generator/server.py`

编排 article-illustrator skill 的 driver.mjs。流程：
1. `driver.mjs anchors` 定锚点
2. DeepSeek API 为每个锚点写插画 prompt
3. `driver.mjs generate` 生图 → candidates/

- [ ] **Step 1: 在 server.py 头部增加 driver.mjs 路径常量**

```python
DRIVER_MJS = Path(
    "/Users/john/.claude/plugins/local-marketplace/plugins/article-illustrator/"
    "skills/article-illustrator/driver.mjs"
)
```

- [ ] **Step 2: 新增生图 worker 和路由**

在 `_generate_text_worker` 函数之后、`api_generate_text` 路由之后：

```python
# ── 生图 worker ──
def _generate_images_worker(job_id: str, article_slug: str, position: str, count: int = 3):
    """后台线程：编排 driver.mjs 生配图"""
    _emit(job_id, type="step", step="images", status="running",
          message="🖼️ 正在分析文章锚点...")

    try:
        article_path = ARTICLES / f"{article_slug}.md"
        if not article_path.exists():
            # 尝试 slug
            for f in ARTICLES.glob("*.md"):
                if make_slug(f.stem) == article_slug:
                    article_path = f
                    break

        if not article_path.exists():
            _emit(job_id, type="error", message="文章文件未找到")
            return

        out_dir = BASE_DIR / "candidates" / article_slug
        out_dir.mkdir(parents=True, exist_ok=True)

        # Step 1: 定锚点
        anchors_result = subprocess.run(
            ["node", str(DRIVER_MJS), "anchors", "--article", str(article_path)],
            capture_output=True, text=True, timeout=30,
        )
        if anchors_result.returncode != 0:
            _emit(job_id, type="error",
                  message=f"锚点分析失败: {anchors_result.stderr}")
            return

        anchors_data = json.loads(anchors_result.stdout)
        anchor_items = anchors_data.get("anchors", [])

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
                    "输出纯 JSON 数组，格式：[{name, prompt}]，name 为 front/middle/end。"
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
            prompt_text = prompt_text.split("```")[1]
            if prompt_text.startswith("json"):
                prompt_text = prompt_text[4:]
        items = json.loads(prompt_text)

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

        if gen_result.returncode == 0 or gen_result.returncode == 2:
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
```

- [ ] **Step 3: 在文件顶部新增 `import requests`**

参考项目没有 `import requests`，需要在 import 区域加入：

```python
import requests
```

- [ ] **Step 4: 提交**

```bash
cd /Users/john/AI_xcp/web-article-generator
git add server.py
git commit -m "feat: add POST /api/generate-images via article-illustrator driver"
```

---

### Task 4：SSE 进度 + candidates 列表 + writeback 路由

**Files:**
- Modify: `web-article-generator/server.py`

统一 SSE 进度路由、候选图列表、拖拽写回（含快照 + 移图）。在现有 `api_generate_progress` 之后新增。

- [ ] **Step 1: 改造 SSE 进度路由**

把旧的 `GET /api/generate-progress/<job_id>` 改为新的统一路由 `GET /api/progress?job_id=x`：

```python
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
```

- [ ] **Step 2: 新增 candidates 列表路由**

```python
@app.route("/api/candidates")
def api_candidates():
    article = request.args.get("article", "")
    candidates_dir = BASE_DIR / "candidates" / article if article else BASE_DIR / "candidates"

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
```

- [ ] **Step 3: 新增 writeback 路由（拖拽写回）**

```python
@app.route("/api/writeback", methods=["POST"])
def api_writeback():
    data = request.get_json(force=True, silent=True) or {}
    article = data.get("article", "").strip()
    op = data.get("op", "insert")
    image_name = data.get("imageName", "").strip()
    after_index = data.get("afterBlockIndex", 0)

    if not article or not image_name:
        return jsonify({"ok": False, "message": "缺少参数"}), 400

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

    # 按空行切块
    blocks = [b.strip() for b in original.split("\n\n") if b.strip()]
    marker = f"[图:{image_name}]"

    if op == "insert":
        at = max(0, min(after_index + 1, len(blocks)))
        blocks.insert(at, marker)
    elif op == "move":
        blocks = [b for b in blocks if b != marker]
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

    # 尝试从 candidates 找到同名 png
    for cand_file in candidates_dir.glob(f"{image_name}*.png") if candidates_dir.exists() else []:
        import shutil
        dest = images_dir / cand_file.name
        if not dest.exists():
            shutil.copy2(cand_file, dest)

    return jsonify({"ok": True, "snapshot": snap_path.name})
```

- [ ] **Step 4: 新增 writeback 顶部需要 `import shutil`**

server.py 头部还没有 import shutil，加到 `import uuid` 附近。

- [ ] **Step 5: 新增 candidates 静态文件路由**

已有的 `GET /images/<path>` 只服务于 `IMAGES` 目录。新增类似路由让 candidates 也能被前端访问：

```python
@app.route("/candidates/<path:rel_path>")
def serve_candidate(rel_path):
    full = BASE_DIR / "candidates" / rel_path
    if not full.exists():
        abort(404)
    return send_from_directory(full.parent, full.name)
```

- [ ] **Step 6: 提交**

```bash
cd /Users/john/AI_xcp/web-article-generator
git add server.py
git commit -m "feat: add SSE progress, candidates list, writeback with snapshots"
```

---

### Task 5：清理旧路由

**Files:**
- Modify: `web-article-generator/server.py`

移除已被新路由取代的旧代码。保留旧的 `api_generate_article` 和 `api_generate_progress` 向后兼容一个提交周期，加一行注释标记 deprecated。

- [ ] **Step 1: 标记旧路由为 deprecated**

在旧的 `api_generate_article` 函数上方加注释：

```python
# ⚠️ DEPRECATED: 使用 POST /api/generate-text + POST /api/generate-images 替代
```

同样处理旧的 `api_generate_progress`。

旧的 `_generate_worker`、`_stream_claude_pty`、`_clean_chunk`、`CLAUDE_BIN`、`CLAUDE_ENV` 等 Claude CLI 相关代码保留不动（作为参考），用注释标记 `# ⚠️ DEPRECATED: v1.0 Claude CLI 模式`。

- [ ] **Step 2: 提交**

```bash
cd /Users/john/AI_xcp/web-article-generator
git add server.py
git commit -m "refactor: mark v1.0 Claude CLI routes as deprecated"
```

---

## 阶段 2：前端三板块重构

### Task 6：三板块 HTML 骨架

**Files:**
- Modify: `web-article-generator/index.html`

将现有双栏 + overlay 布局改为三板块固定布局。保留顶栏和状态栏，内部全部重写。

- [ ] **Step 1: 改写 HTML body 结构**

将 body 内 `<div class="app">` 的内部替换为三板块结构。保留顶栏的 logo、视图按钮、主题切换，去掉 `生成新文章` 按钮（改为左面板固定按钮），不放 overlay 生成面板。

具体改写内容（从当前 `index.html` 第 374 行 `<div class="app">` 开始）：

```html
<div class="app">
  <!-- Top Bar -->
  <header class="topbar">
    <div class="topbar-left">
      <div class="topbar-logo"><span>✎</span> AI 创作工作台</div>
    </div>
    <div class="topbar-center">
      <button class="view-btn active" data-view="desktop">桌面</button>
      <button class="view-btn" data-view="mobile">手机模拟</button>
    </div>
    <div class="topbar-right">
      <button class="theme-toggle" id="themeToggle" title="切换暗色调">☾</button>
    </div>
  </header>

  <!-- Three-Panel Main -->
  <div class="main-layout" id="mainLayout">
    <!-- Left: Console -->
    <aside class="panel panel-left" id="panelLeft">
      <div class="panel-scroll">
        <!-- 生文案 -->
        <div class="console-section">
          <div class="console-section-title">✍️ 生文案</div>
          <div class="console-field">
            <label>文章主题</label>
            <textarea id="textTopic" placeholder="例如：2026年 AI 产品经理入门指南" rows="2"></textarea>
          </div>
          <div class="console-field">
            <label>内容要求（选填）</label>
            <textarea id="textRequirements" placeholder="例如：800字、口语化、面向初学者" rows="2"></textarea>
          </div>
          <div class="console-field">
            <label>风格</label>
            <select id="textStyle">
              <option value="科普">科普</option>
              <option value="实用干货">实用干货</option>
              <option value="轻松幽默">轻松幽默</option>
              <option value="小红书">小红书</option>
              <option value="深度解读">深度解读</option>
            </select>
          </div>
          <button class="console-btn" id="btnGenerateText" onclick="generateText()">▶ 生成文案</button>
          <div class="console-status" id="textStatus"></div>
        </div>

        <div class="console-divider"></div>

        <!-- 生图 -->
        <div class="console-section" id="imageSection">
          <div class="console-section-title">🖼️ 生配图</div>
          <div class="console-field">
            <label>依据文章</label>
            <select id="imageArticle">
              <option value="">-- 请先生成文案 --</option>
            </select>
          </div>
          <div class="console-field">
            <label>配图位置</label>
            <div class="checkbox-group">
              <label class="checkbox-label"><input type="checkbox" value="front" checked> 开头</label>
              <label class="checkbox-label"><input type="checkbox" value="middle" checked> 中段</label>
              <label class="checkbox-label"><input type="checkbox" value="end" checked> 结尾</label>
            </div>
          </div>
          <div class="console-field">
            <label>数量</label>
            <select id="imageCount">
              <option value="3">3 张</option>
              <option value="4">4 张</option>
              <option value="6">6 张</option>
            </select>
          </div>
          <button class="console-btn" id="btnGenerateImages" onclick="generateImages()" disabled>▶ 生成配图</button>
          <div class="console-status" id="imageStatus"></div>
        </div>
      </div>
    </aside>

    <!-- Resizer L-M -->
    <div class="resizer" id="resizerL"></div>

    <!-- Middle: Preview -->
    <main class="panel panel-center" id="panelCenter">
      <div class="content-scroll" id="contentArea">
        <div class="empty-state">
          <div class="empty-icon">📝</div>
          <div class="empty-title">还没有文章</div>
          <div class="empty-desc">在左侧控制台输入主题，点击「生成文案」开始创作</div>
        </div>
      </div>
    </main>

    <!-- Resizer M-R -->
    <div class="resizer" id="resizerR"></div>

    <!-- Right: Candidates -->
    <aside class="panel panel-right" id="panelRight">
      <div class="panel-scroll">
        <div class="candidates-header">
          <div class="console-section-title">🖼️ 生图待选区</div>
          <div class="candidates-prompt" id="candidatesPrompt">暂无候选图</div>
        </div>
        <div class="candidates-grid" id="candidatesGrid">
          <div class="candidates-empty">生成配图后将出现在这里<br>拖拽图片到左侧预览区即可排版</div>
        </div>
        <button class="console-btn secondary" id="btnRegenerate" onclick="regenerateImages()" style="display:none">⟳ 全部重生成</button>
      </div>
    </aside>
  </div>

  <!-- Status Bar -->
  <div class="statusbar">
    <span id="statusFile">未选择文章</span>
    <span id="statusImages"></span>
    <span id="statusRefresh">⟳ 自动刷新: ON</span>
  </div>
</div>
```

- [ ] **Step 2: 保留 mobile overlay（不删）**

移动端模拟的 overlay 结构保持不变。

- [ ] **Step 3: 提交**

```bash
cd /Users/john/AI_xcp/web-article-generator
git add index.html
git commit -m "feat: restructure HTML to three-panel layout"
```

---

### Task 7：CSS 样式重写

**Files:**
- Modify: `web-article-generator/index.html`

替换 `<style>` 块内的 CSS，匹配三板块布局。保留参考项目的温润质感，换蓝紫色调。

- [ ] **Step 1: 替换 CSS :root 变量**

```css
:root {
  --bg: #f8f7fc;
  --sidebar-bg: #fafafd;
  --card-bg: #ffffff;
  --text: #2d2d38;
  --text-secondary: #8888a0;
  --accent: #5b7fff;
  --accent-light: rgba(91,127,255,.08);
  --accent-hover: #4a6eef;
  --border: #e8e6f0;
  --shadow: 0 2px 8px rgba(91,127,255,.08);
  --radius: 12px;
  --font-body: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  --font-title: "Georgia", "Noto Serif SC", "Songti SC", serif;
  --content-max: 720px;
}

[data-theme="dark"] {
  --bg: #16162a;
  --sidebar-bg: #1e1e38;
  --card-bg: #24243e;
  --text: #e4e4e8;
  --text-secondary: #8888a0;
  --accent: #7b93ff;
  --accent-light: rgba(123,147,255,.12);
  --accent-hover: #6a82ee;
  --border: #33335a;
  --shadow: 0 2px 8px rgba(0,0,0,.3);
}
```

- [ ] **Step 2: 替换布局 CSS**

```css
* { margin:0; padding:0; box-sizing:border-box; }
html, body { height:100%; }
body {
  font-family: var(--font-body);
  background: var(--bg);
  color: var(--text);
  transition: background .3s, color .3s;
}

/* ===== Layout ===== */
.app { display:flex; flex-direction:column; height:100vh; }

/* Top Bar */
.topbar {
  display:flex; align-items:center; justify-content:space-between;
  padding: 0 20px; height: 50px; min-height: 50px;
  background: var(--sidebar-bg);
  border-bottom: 1px solid var(--border);
  z-index: 10;
}
.topbar-left { display:flex; align-items:center; gap:10px; }
.topbar-logo { font-size:17px; font-weight:700; }
.topbar-logo span { color: var(--accent); }
.topbar-center { display:flex; gap:4px; background: var(--bg); border-radius:20px; padding:3px; }
.view-btn {
  border:none; background:transparent; color:var(--text-secondary);
  padding:5px 14px; border-radius:18px; cursor:pointer;
  font-size:12px; font-family:var(--font-body); transition:all .2s;
}
.view-btn.active { background:var(--card-bg); color:var(--text); box-shadow:var(--shadow); }
.view-btn:hover:not(.active) { color:var(--text); }
.topbar-right { display:flex; align-items:center; gap:12px; }
.theme-toggle {
  width:34px; height:34px; border-radius:50%; border:1px solid var(--border);
  background:var(--card-bg); cursor:pointer; font-size:15px;
  display:flex; align-items:center; justify-content:center; transition:all .2s;
}
.theme-toggle:hover { border-color:var(--accent); }

/* ===== Three-Panel Main ===== */
.main-layout { display:flex; flex:1; overflow:hidden; }

/* Panels */
.panel { overflow-y:auto; }
.panel-left { width: 280px; min-width: 220px; background: var(--sidebar-bg); border-right: 1px solid var(--border); }
.panel-center { flex:1; background: var(--bg); }
.panel-right { width: 280px; min-width: 220px; background: var(--sidebar-bg); border-left: 1px solid var(--border); }

.panel-scroll { padding: 18px; }

/* Resizer */
.resizer {
  width: 4px; cursor: col-resize;
  background: transparent;
  transition: background .15s;
  z-index: 5;
}
.resizer:hover, .resizer.active { background: var(--accent); }

/* ===== Console (Left Panel) ===== */
.console-section {
  margin-bottom: 18px;
}
.console-section-title {
  font-size: 14px; font-weight: 700;
  margin-bottom: 12px; color: var(--text);
}
.console-field {
  margin-bottom: 12px;
}
.console-field label {
  display: block; font-size: 11px; font-weight: 600;
  color: var(--text-secondary); margin-bottom: 5px;
  text-transform: uppercase; letter-spacing: .4px;
}
.console-field textarea, .console-field select, .console-field input {
  width:100%; padding:9px 12px; border:1px solid var(--border);
  border-radius: 8px; background:var(--bg); color:var(--text);
  font-size:13px; font-family:var(--font-body); resize:none;
  transition:border-color .15s;
}
.console-field textarea:focus, .console-field select:focus, .console-field input:focus {
  outline:none; border-color:var(--accent);
}
.console-field select { cursor:pointer; }
.checkbox-group { display:flex; gap:12px; }
.checkbox-label {
  font-size:12px; color:var(--text-secondary); cursor:pointer;
  display:flex; align-items:center; gap:4px;
}

.console-btn {
  width:100%; padding:11px; border:none; border-radius:20px;
  background:var(--accent); color:#fff;
  font-size:14px; font-weight:600; font-family:var(--font-body);
  cursor:pointer; transition:opacity .15s, transform .15s;
  margin-top:4px;
}
.console-btn:hover { opacity:.9; }
.console-btn:active { transform:scale(.98); }
.console-btn:disabled {
  opacity:.4; cursor:not-allowed;
  background: var(--border); color: var(--text-secondary);
}
.console-btn.secondary {
  background: transparent; color: var(--accent);
  border: 1px solid var(--accent);
}
.console-btn.secondary:hover { background: var(--accent-light); }

.console-divider {
  height:1px; background:var(--border); margin:18px 0;
}

.console-status {
  margin-top:10px; font-size:12px; color: var(--text-secondary);
  line-height: 1.6;
}
.console-status.error { color: #e74c3c; }
.console-status.success { color: #4caf50; }
.console-status .spinner {
  display:inline-block; width:12px; height:12px;
  border:2px solid var(--border);
  border-top-color:var(--accent); border-radius:50%;
  animation:spin .6s linear infinite;
  vertical-align:middle; margin-right:6px;
}
@keyframes spin { to { transform:rotate(360deg); } }

/* ===== Content (Middle Panel) ===== */
.content-scroll { padding:40px 48px 80px; min-height:100%; }
.content-center { max-width:var(--content-max); margin:0 auto; }

/* Article body (继承 v1.0 样式，略调) */
.article-body { line-height:1.9; font-size:16px; color:var(--text); }
.article-body h1 {
  font-family: var(--font-title);
  font-size: 28px; font-weight:700; line-height:1.4;
  margin-bottom: 28px; text-align:center;
}
.article-body h2 {
  font-family:var(--font-title); font-size:20px; font-weight:700;
  margin: 36px 0 16px; padding-bottom:8px;
  border-bottom:1px solid var(--border);
}
.article-body h3 { font-size:17px; font-weight:600; margin:28px 0 12px; }
.article-body p { margin: 16px 0; }
.article-body blockquote {
  margin:20px 0; padding:16px 20px; border-left:4px solid var(--accent);
  background:var(--accent-light); border-radius:0 8px 8px 0;
  color:var(--text); font-style:italic;
}
.article-body strong { color:var(--accent); font-weight:600; }
.article-body ul, .article-body ol { margin:12px 0; padding-left:24px; }
.article-body li { margin:6px 0; }
.article-body code { background:var(--bg); padding:2px 6px; border-radius:4px; font-size:14px; }
.article-body pre { background:var(--bg); padding:16px; border-radius:8px; overflow-x:auto; margin:16px 0; }
.article-body table { width:100%; border-collapse:collapse; margin:16px 0; font-size:14px; }
.article-body th, .article-body td { padding:10px 14px; border:1px solid var(--border); text-align:left; }
.article-body th { background:var(--bg); font-weight:600; }
.article-body a { color:var(--accent); }

/* ===== Placeholder highlight ===== */
.img-placeholder {
  margin: 16px 0; padding: 8px;
  border: 2px dashed #f0b400;
  background: #fffbe6;
  border-radius: var(--radius);
  text-align: center;
  position: relative;
}
.img-placeholder img { max-width:100%; border-radius:6px; }
.img-placeholder figcaption {
  color: #b8860b; font-size: 13px; margin-top: 6px;
  display: flex; align-items: center; justify-content: center; gap: 6px;
}
.img-placeholder figcaption .tag {
  background: #f0b400; color: #fff; font-size: 11px;
  padding: 2px 8px; border-radius: 4px; font-weight: 600;
}
.img-missing {
  margin: 16px 0; padding: 14px;
  border: 2px dashed #e74c3c;
  background: #fdecea; color: #c0392b;
  border-radius: var(--radius);
  text-align: center; font-size: 14px;
}

/* Drop zone indicator */
.drop-line {
  height: 3px; background: var(--accent);
  margin: 8px 0; border-radius: 2px;
  animation: dropPulse .8s ease-in-out infinite;
}
@keyframes dropPulse { 0%,100%{opacity:1} 50%{opacity:.3} }

/* Paragraph droppable highlight */
.paragraph-drop-target { outline: 2px dashed var(--accent); outline-offset: 4px; border-radius:4px; }

/* ===== Candidates (Right Panel) ===== */
.candidates-header { margin-bottom: 14px; }
.candidates-prompt {
  font-size: 12px; color: var(--text-secondary);
  margin-top: 4px; line-height: 1.5;
}
.candidates-grid {
  display: grid; grid-template-columns: 1fr 1fr;
  gap: 10px; margin-bottom: 16px;
}
.candidates-empty {
  grid-column: 1 / -1;
  text-align: center; padding: 40px 16px;
  font-size: 13px; color: var(--text-secondary);
  line-height: 1.8;
}
.candidate-card {
  border-radius: var(--radius); overflow: hidden;
  background: var(--card-bg); border: 1px solid var(--border);
  cursor: grab; transition: box-shadow .15s, transform .15s;
}
.candidate-card:hover { box-shadow: var(--shadow); transform: translateY(-1px); }
.candidate-card:active { cursor: grabbing; }
.candidate-card.adopted { border-color: var(--accent); box-shadow: 0 0 0 2px var(--accent-light); }
.candidate-card img { width:100%; display:block; aspect-ratio:16/9; object-fit:cover; }
.candidate-card-bar {
  display:flex; align-items:center; justify-content:space-between;
  padding:8px 10px; font-size:11px; color:var(--text-secondary);
}
.candidate-card-bar .adopt-btn {
  border:1px solid var(--border); background:var(--card-bg);
  padding:3px 8px; border-radius:12px; cursor:pointer;
  font-size:11px; color:var(--accent); transition:all .15s;
  font-family:var(--font-body);
}
.candidate-card-bar .adopt-btn:hover { background:var(--accent); color:#fff; border-color:var(--accent); }
.candidate-card-bar .adopt-btn.adopted { background:var(--accent); color:#fff; border-color:var(--accent); }

/* ===== Status Bar ===== */
.statusbar {
  display:flex; align-items:center; gap:16px;
  padding:0 20px; height:30px; min-height:30px;
  background:var(--sidebar-bg); border-top:1px solid var(--border);
  font-size:11px; color:var(--text-secondary);
}

/* ===== Empty State ===== */
.empty-state {
  display:flex; flex-direction:column; align-items:center; justify-content:center;
  height:100%; text-align:center; padding:40px;
}
.empty-icon { font-size:64px; margin-bottom:20px; opacity:.5; }
.empty-title { font-size:20px; font-weight:600; margin-bottom:8px; }
.empty-desc { font-size:14px; color:var(--text-secondary); line-height:1.7; max-width:360px; }

/* ===== Mobile Overlay (保留) ===== */
.mobile-overlay {
  display:none; position:fixed; inset:0; z-index:100;
  background:rgba(0,0,0,.6); backdrop-filter:blur(4px);
  align-items:center; justify-content:center;
}
.mobile-overlay.show { display:flex; }
.phone-frame {
  width:375px; height:740px; border-radius:40px;
  background:var(--sidebar-bg); box-shadow:0 20px 60px rgba(0,0,0,.3);
  display:flex; flex-direction:column; overflow:hidden;
  position:relative; border:8px solid #1a1a1a;
}
.phone-notch { width:160px; height:28px; background:#1a1a1a; border-radius:0 0 18px 18px; margin:0 auto; position:relative; z-index:2; }
.phone-screen { flex:1; overflow-y:auto; padding:20px 16px 40px; background:var(--bg); }
.phone-screen .article-body { font-size:15px; }
.phone-close {
  position:absolute; top:14px; right:14px;
  width:32px; height:32px; border-radius:50%;
  background:rgba(0,0,0,.15); border:none;
  color:#fff; cursor:pointer; font-size:16px;
  display:flex; align-items:center; justify-content:center;
  z-index:10; backdrop-filter:blur(4px);
}

/* ===== Utility ===== */
.fade-in { animation:fadeIn .3s ease; }
@keyframes fadeIn { from { opacity:0; transform:translateY(8px); } to { opacity:1; transform:none; } }
::-webkit-scrollbar { width:5px; }
::-webkit-scrollbar-track { background:transparent; }
::-webkit-scrollbar-thumb { background:var(--border); border-radius:3px; }
::-webkit-scrollbar-thumb:hover { background:var(--text-secondary); }

.loading { text-align:center; padding:60px; color:var(--text-secondary); font-size:14px; }
.loading::after {
  content:''; display:inline-block;
  width:20px; height:20px; border:2px solid var(--border);
  border-top-color:var(--accent); border-radius:50%;
  animation:spin .6s linear infinite; margin-left:8px; vertical-align:middle;
}

@media (max-width: 768px) {
  .panel-left, .panel-right { display:none; }
  .content-scroll { padding:20px 16px 40px; }
  .resizer { display:none; }
}
```

- [ ] **Step 2: 确认 body 的 `data-theme` 属性**

检查 `<body>` 标签保留 `data-theme="light"` 属性。

- [ ] **Step 3: 提交**

```bash
cd /Users/john/AI_xcp/web-article-generator
git add index.html
git commit -m "feat: rewrite CSS for three-panel layout with blue-purple theme"
```

---

### Task 8：JS 基础状态 + 文章列表 + 预览渲染

**Files:**
- Modify: `web-article-generator/index.html`

替换 `<script>` 块内的 JS。先实现基础：状态管理、文章列表渲染、预览渲染（含 `[图:xxx]` 占位高亮）。

- [ ] **Step 1: 替换 script 块（第一版：状态 + 列表 + 预览 + 占位）**

```javascript
/* ===== State ===== */
const state = {
  articles: [],
  images: [],
  candidates: [],
  currentArticle: null,
  theme: 'light',
};

/* ===== API ===== */
async function api(url, opts) {
  const res = await fetch(url, opts);
  return res.json();
}

/* ===== Init ===== */
async function init() {
  const articles = await api('/api/articles');
  state.articles = articles;
  state.images = [];
  state.candidates = [];
  renderArticleSelect();
  updateImagePanelState();
  if (articles.length > 0) selectArticle(articles[0].filename);
}

/* ===== Left Panel: Article Select ===== */
function renderArticleSelect() {
  const sel = document.getElementById('imageArticle');
  const current = state.currentArticle;
  sel.innerHTML = state.articles.length === 0
    ? '<option value="">-- 请先生成文案 --</option>'
    : state.articles.map(a =>
        `<option value="${a.name}" ${a.name === current ? 'selected' : ''}>${a.name}</option>`
      ).join('');
}

function updateImagePanelState() {
  const btn = document.getElementById('btnGenerateImages');
  const sel = document.getElementById('imageArticle');
  if (state.articles.length === 0) {
    btn.disabled = true;
    btn.title = '请先生成文案';
  } else {
    btn.disabled = false;
    btn.title = '';
  }
}

/* ===== Middle Panel: Select & Preview ===== */
async function selectArticle(name) {
  state.currentArticle = name;
  renderArticleSelect();
  const contentEl = document.getElementById('contentArea');
  contentEl.innerHTML = '<div class="loading">加载中</div>';

  try {
    const stem = name;
    const [data, images, candidates] = await Promise.all([
      api(`/api/article/${encodeURIComponent(stem)}`),
      api(`/api/images?article=${encodeURIComponent(stem)}`),
      api(`/api/candidates?article=${encodeURIComponent(stem)}`),
    ]);
    state.images = images;
    state.candidates = candidates;
    renderArticle(data.content);
    renderCandidates();
    updateStatus(data.name);
  } catch(e) {
    contentEl.innerHTML = `<div class="empty-state"><div class="empty-icon">⚠️</div><div class="empty-title">加载失败</div></div>`;
  }
}

function renderArticle(markdown) {
  const html = marked.parse(markdown);
  const contentEl = document.getElementById('contentArea');
  contentEl.innerHTML = `<div class="content-center fade-in"><div class="article-body" id="articleBody">${html}</div></div>`;

  // 处理 [图:xxx] 占位标记
  processPlaceholders();
}

function processPlaceholders() {
  const body = document.getElementById('articleBody');
  if (!body) return;

  // 遍历所有 <p> 寻找 [图:xxx]
  const walker = document.createTreeWalker(body, NodeFilter.SHOW_ELEMENT);
  const toReplace = [];
  while (walker.nextNode()) {
    const el = walker.currentNode;
    if (el.tagName === 'P') {
      const match = el.textContent.trim().match(/^\[图:([^\]]+)\]$/);
      if (match) {
        toReplace.push({ el, name: match[1] });
      }
    }
  }

  for (const { el, name } of toReplace) {
    const fig = document.createElement('figure');
    fig.className = 'img-placeholder';
    fig.dataset.name = name;

    // 在 images 列表中找匹配
    const imgInfo = state.images.find(i =>
      i.filename && i.filename.replace(/\.[^.]+$/, '') === name
    );

    if (imgInfo) {
      fig.innerHTML = `
        <img src="${imgInfo.url}" alt="${name}" loading="lazy">
        <figcaption>
          <span class="tag">待确认位置</span>
          <span>${name}</span>
        </figcaption>`;
    } else {
      fig.className = 'img-missing';
      fig.innerHTML = `⚠️ 图片缺失：未找到「${name}」<br><small>请确认文件名或重新生成</small>`;
    }

    el.replaceWith(fig);
  }
}

/* ===== Right Panel: Candidates ===== */
function renderCandidates() {
  const grid = document.getElementById('candidatesGrid');
  const promptEl = document.getElementById('candidatesPrompt');
  const regenBtn = document.getElementById('btnRegenerate');

  if (state.candidates.length === 0) {
    grid.innerHTML = '<div class="candidates-empty">暂无候选图<br><small>生成配图后将出现在这里</small></div>';
    promptEl.textContent = '暂无候选图';
    regenBtn.style.display = 'none';
    return;
  }

  promptEl.textContent = `共 ${state.candidates.length} 张候选图 · 拖到左侧预览区排版`;
  regenBtn.style.display = 'block';

  grid.innerHTML = state.candidates.map(c => `
    <div class="candidate-card" draggable="true"
         data-name="${c.name}" data-url="${c.url}"
         ondragstart="onCandidateDragStart(event)"
         ondragend="onCandidateDragEnd(event)">
      <img src="${c.url}" alt="${c.name}" loading="lazy">
      <div class="candidate-card-bar">
        <span>${c.name}</span>
        <button class="adopt-btn" onclick="event.stopPropagation();">✓ 采用</button>
      </div>
    </div>
  `).join('');
}

/* ===== Drag from Right to Middle ===== */
let dragImageName = null;

function onCandidateDragStart(e) {
  dragImageName = e.currentTarget.dataset.name;
  e.dataTransfer.effectAllowed = 'copy';
  e.dataTransfer.setData('text/plain', dragImageName);
}

function onCandidateDragEnd(e) {
  dragImageName = null;
}

/* Setup drop zone on preview */
function setupDropZone() {
  const preview = document.getElementById('contentArea');
  const dropLine = document.createElement('div');
  dropLine.className = 'drop-line';
  dropLine.id = 'dropLine';

  preview.addEventListener('dragover', (e) => {
    e.preventDefault();
    e.dataTransfer.dropEffect = 'copy';
    const body = document.getElementById('articleBody');
    if (!body) return;

    const children = [...body.children].filter(el => el.id !== 'dropLine');
    let after = null;
    for (const el of children) {
      const r = el.getBoundingClientRect();
      if (e.clientY > r.top + r.height / 2) after = el;
    }
    const line = document.getElementById('dropLine') || dropLine;
    if (after) after.after(line);
    else body.prepend(line);
  });

  preview.addEventListener('dragleave', (e) => {
    if (!preview.contains(e.relatedTarget)) {
      document.getElementById('dropLine')?.remove();
    }
  });

  preview.addEventListener('drop', async (e) => {
    e.preventDefault();
    document.getElementById('dropLine')?.remove();
    if (!dragImageName || !state.currentArticle) return;

    const body = document.getElementById('articleBody');
    if (!body) return;
    const blocks = [...body.children].filter(el => el.id !== 'dropLine');
    const line = document.getElementById('dropLine');
    const afterIndex = line ? blocks.indexOf(line.previousElementSibling) : blocks.length - 1;

    const res = await api('/api/writeback', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        article: state.currentArticle,
        op: 'insert',
        imageName: dragImageName,
        afterBlockIndex: afterIndex,
      }),
    });

    if (res.ok) {
      // 重新加载以刷新预览
      selectArticle(state.currentArticle);
    }
    dragImageName = null;
  });
}

/* ===== Status Bar ===== */
function updateStatus(name) {
  document.getElementById('statusFile').textContent = `📄 ${name}`;
  document.getElementById('statusImages').textContent = state.images.length > 0 ? `🖼 ${state.images.length}张配图` : '';
}

/* ===== Theme ===== */
function toggleTheme() {
  state.theme = state.theme === 'light' ? 'dark' : 'light';
  document.body.dataset.theme = state.theme;
  document.getElementById('themeToggle').textContent = state.theme === 'light' ? '☾' : '☀';
}

/* ===== Mobile View ===== */
function openMobile() {
  document.getElementById('phoneScreen').innerHTML = document.getElementById('contentArea').innerHTML;
  document.getElementById('mobileOverlay').classList.add('show');
}
function closeMobile() {
  document.getElementById('mobileOverlay').classList.remove('show');
}

/* ===== Resizer ===== */
function setupResizers() {
  document.querySelectorAll('.resizer').forEach(resizer => {
    resizer.addEventListener('mousedown', (e) => {
      e.preventDefault();
      resizer.classList.add('active');
      const isLeft = resizer.id === 'resizerL';
      const panel = isLeft
        ? document.getElementById('panelLeft')
        : document.getElementById('panelRight');

      const startX = e.clientX;
      const startWidth = panel.offsetWidth;

      function onMove(ev) {
        const delta = isLeft ? ev.clientX - startX : startX - ev.clientX;
        const newWidth = Math.max(200, Math.min(500, startWidth + delta));
        panel.style.width = newWidth + 'px';
      }

      function onUp() {
        resizer.classList.remove('active');
        document.removeEventListener('mousemove', onMove);
        document.removeEventListener('mouseup', onUp);
      }

      document.addEventListener('mousemove', onMove);
      document.addEventListener('mouseup', onUp);
    });
  });
}

/* ===== Event Bindings ===== */
document.querySelectorAll('.view-btn').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.view-btn').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    if (btn.dataset.view === 'mobile') openMobile();
    else closeMobile();
  });
});
document.getElementById('themeToggle').addEventListener('click', toggleTheme);
document.getElementById('phoneClose').addEventListener('click', closeMobile);
document.getElementById('mobileOverlay').addEventListener('click', e => {
  if (e.target === e.currentTarget) closeMobile();
});
document.getElementById('imageArticle').addEventListener('change', function() {
  if (this.value) selectArticle(this.value);
});

/* ===== Start ===== */
setupResizers();
setupDropZone();
init();
```

- [ ] **Step 2: 确保 `<script src="https://cdn.jsdelivr.net/npm/marked/marked.min.js">` 仍在 HTML head 中**

- [ ] **Step 3: 提交**

```bash
cd /Users/john/AI_xcp/web-article-generator
git add index.html
git commit -m "feat: add JS state, article list, preview with [图:xxx] rendering"
```

---

## 阶段 3：生成流程 + SSE

### Task 9：生文案前端流程 + SSE 进度

**Files:**
- Modify: `web-article-generator/index.html`

在 `<script>` 中追加生文案生成逻辑（调用 `/api/generate-text` + SSE 进度监听 + 完成后刷新列表）。

- [ ] **Step 1: 在 script 中追加 generateText 函数**

```javascript
/* ===== Generate Text ===== */
let currentTextJob = null;

async function generateText() {
  const topic = document.getElementById('textTopic').value.trim();
  const requirements = document.getElementById('textRequirements').value.trim();
  const style = document.getElementById('textStyle').value;

  if (!topic) {
    document.getElementById('textTopic').style.borderColor = '#e74c3c';
    setTimeout(() => document.getElementById('textTopic').style.borderColor = '', 1500);
    return;
  }

  const btn = document.getElementById('btnGenerateText');
  const statusEl = document.getElementById('textStatus');
  btn.disabled = true;
  btn.textContent = '⏳ 生成中...';
  statusEl.innerHTML = '<span class="spinner"></span>正在连接 DeepSeek...';
  statusEl.className = 'console-status';

  try {
    const res = await api('/api/generate-text', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ topic, style, requirements }),
    });
    if (!res.ok) {
      statusEl.innerHTML = `❌ ${res.message}`;
      statusEl.className = 'console-status error';
      btn.disabled = false;
      btn.textContent = '▶ 重试';
      return;
    }
    currentTextJob = res.job_id;
    listenProgress(res.job_id, 'text');
  } catch(e) {
    statusEl.innerHTML = `❌ 网络错误: ${e.message}`;
    statusEl.className = 'console-status error';
    btn.disabled = false;
    btn.textContent = '▶ 重试';
  }
}

function listenProgress(jobId, type) {
  const es = new EventSource(`/api/progress?job_id=${jobId}`);
  const statusEl = type === 'text'
    ? document.getElementById('textStatus')
    : document.getElementById('imageStatus');
  const btn = type === 'text'
    ? document.getElementById('btnGenerateText')
    : document.getElementById('btnGenerateImages');

  es.onmessage = (e) => {
    const msg = JSON.parse(e.data);

    if (msg.type === 'step') {
      const icon = msg.status === 'running' ? '⏳' : msg.status === 'done' ? '✅' : '❌';
      statusEl.innerHTML = `${icon} ${msg.message}`;
      statusEl.className = `console-status ${msg.status === 'error' ? 'error' : msg.status === 'done' ? 'success' : ''}`;
    }

    if (msg.type === 'done') {
      es.close();
      btn.disabled = false;
      btn.textContent = type === 'text' ? '▶ 生成文案' : '▶ 生成配图';

      if (type === 'text') {
        statusEl.innerHTML = '✅ 文案生成完成！';
        statusEl.className = 'console-status success';
        // 刷新文章列表并自动选中
        refreshArticlesAndSelect(msg.filename || msg.slug);
      } else {
        statusEl.innerHTML = '✅ 配图生成完成！';
        statusEl.className = 'console-status success';
        // 刷新候选图
        if (state.currentArticle) selectArticle(state.currentArticle);
      }
    }

    if (msg.type === 'error') {
      es.close();
      statusEl.innerHTML = `❌ ${msg.message}`;
      statusEl.className = 'console-status error';
      btn.disabled = false;
      btn.textContent = '▶ 重试';
    }
  };

  es.onerror = () => {
    es.close();
    statusEl.innerHTML = '❌ 连接中断，请重试';
    statusEl.className = 'console-status error';
    btn.disabled = false;
    btn.textContent = '▶ 重试';
  };
}

async function refreshArticlesAndSelect(slug) {
  const articles = await api('/api/articles');
  state.articles = articles;
  renderArticleSelect();
  updateImagePanelState();

  if (slug && articles.length > 0) {
    // 尝试匹配 slug
    const match = articles.find(a => a.name === slug || a.filename.includes(slug));
    if (match) selectArticle(match.filename);
    else selectArticle(articles[0].filename);
  }
}
```

- [ ] **Step 2: 提交**

```bash
cd /Users/john/AI_xcp/web-article-generator
git add index.html
git commit -m "feat: add text generation frontend with SSE progress"
```

---

### Task 10：生图前端流程

**Files:**
- Modify: `web-article-generator/index.html`

在 `<script>` 中追加生图生成逻辑。

- [ ] **Step 1: 在 script 中追加 generateImages 和 regenerateImages 函数**

```javascript
/* ===== Generate Images ===== */
async function generateImages() {
  const article = document.getElementById('imageArticle').value;
  if (!article) {
    alert('请先生成文案');
    return;
  }

  // 收集选中的位置
  const positions = [...document.querySelectorAll('#imageSection input[type=checkbox]:checked')]
    .map(cb => cb.value);
  const count = parseInt(document.getElementById('imageCount').value);

  const btn = document.getElementById('btnGenerateImages');
  const statusEl = document.getElementById('imageStatus');
  btn.disabled = true;
  btn.textContent = '⏳ 生成中...';
  statusEl.innerHTML = '<span class="spinner"></span>正在分析文章锚点...';
  statusEl.className = 'console-status';

  try {
    const res = await api('/api/generate-images', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ article, position: positions.join(','), count }),
    });
    if (!res.ok) {
      statusEl.innerHTML = `❌ ${res.message}`;
      statusEl.className = 'console-status error';
      btn.disabled = false;
      btn.textContent = '▶ 重试';
      return;
    }
    listenProgress(res.job_id, 'images');
  } catch(e) {
    statusEl.innerHTML = `❌ 网络错误: ${e.message}`;
    statusEl.className = 'console-status error';
    btn.disabled = false;
    btn.textContent = '▶ 重试';
  }
}

async function regenerateImages() {
  if (!state.currentArticle) return;
  const btn = document.getElementById('btnRegenerate');
  btn.textContent = '⏳ 重生成中...';
  btn.disabled = true;
  // 复用 generateImages 逻辑
  document.getElementById('imageArticle').value = state.currentArticle;
  await generateImages();
  btn.textContent = '⟳ 全部重生成';
  btn.disabled = false;
}
```

- [ ] **Step 2: 提交**

```bash
cd /Users/john/AI_xcp/web-article-generator
git add index.html
git commit -m "feat: add image generation frontend with SSE progress"
```

---

## 阶段 4：冒烟测试

### Task 11：启动服务器验证核心流程

**Files:**
- (无新建文件)

- [ ] **Step 1: 启动 Flask 服务器**

```bash
cd /Users/john/AI_xcp/web-article-generator
python3 server.py
```

Expected: 打印 `🚀 Web 文章生成器已启动` 并监听 5050 端口。

- [ ] **Step 2: 浏览器打开 `http://localhost:5050`**

验证：
- [ ] 三板块界面正确加载
- [ ] 顶栏 logo 显示「AI 创作工作台」
- [ ] 左面板：生文案表单可用，生图面板禁用
- [ ] 中面板：空状态提示
- [ ] 右面板：空候选区提示
- [ ] 三栏分隔线可拖拽调整宽度

- [ ] **Step 3: 填主题点「生成文案」**

验证：
- [ ] 左面板显示 loading 状态
- [ ] 生成完成后中面板显示文章
- [ ] 生图面板自动激活
- [ ] 文章选择下拉列表出现该文章

- [ ] **Step 4: 点「生成配图」**

验证：
- [ ] 左面板显示进度（锚点分析 → 生成 prompt → 配图生成）
- [ ] 右面板候选区出现候选图缩略图

- [ ] **Step 5: 从右面板拖候选图到中间段落间**

验证：
- [ ] 拖拽时中间出现蓝色插入线
- [ ] 松手后文章刷新，对应位置出现 `[图:xxx]` 高亮框
- [ ] snapshots 目录生成快照文件

- [ ] **Step 6: Ctrl+C 关停服务器**

---

## Self-Review 对照设计文档

1. **Spec coverage:**
   - 三板块布局 → Task 6 (HTML) + Task 7 (CSS) ✅
   - 左·生文案 → Task 2 (backend) + Task 9 (frontend) ✅
   - 左·生图依赖 → Task 8 (updateImagePanelState) ✅
   - 左·生图 → Task 3 (backend) + Task 10 (frontend) ✅
   - 生成进度 → Task 4 (SSE) + Task 9 (frontend) ✅
   - 右·候选列表 → Task 4 (GET /api/candidates) + Task 8 (renderCandidates) ✅
   - 拖拽写回 → Task 4 (POST /api/writeback) + Task 8 (setupDropZone) ✅
   - [图:xxx] 占位高亮 → Task 8 (processPlaceholders) + Task 7 (CSS .img-placeholder) ✅
   - 快照 → Task 2 (generate-text) + Task 4 (writeback) ✅
   - 缺图提示 → Task 8 (processPlaceholders .img-missing) ✅

2. **Placeholder scan:** 无 TBD/TODO，所有步骤有完整代码。

3. **Type consistency:**
   - `_jobs` dict 的 key 字段（events, done, filename, article_slug, slug）在 Task 2/3/4 中一致 ✅
   - 前端 state 字段（articles, images, candidates, currentArticle）在 Task 8/9/10 中一致 ✅
   - `imageName` vs `image_name`：writeback API 用 `imageName`（前端 POST body），后端路由内用 `image_name` 取值。需修正后端字段名一致。
   - **修正：** Task 4 writeback 中 `data.get("imageName")` 改为与前端一致。

4. **修正 writeback 字段名不一致：**

Task 4 中 `image_name = data.get("imageName", "").strip()` 已经是 `imageName`，保持一致 ✅
