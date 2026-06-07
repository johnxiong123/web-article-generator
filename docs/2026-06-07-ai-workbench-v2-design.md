# AI 创作工作台 v2.0 设计文档

> 基于 web-article-generator（Flask + 原生 HTML/JS/CSS）重构为三板块 AI 创作工作台。
> 对应 PRD：`/Users/john/AI_xcp/AI文案生成/本地草稿预览工具-PRD.md`

## 1. 架构概览

```
web-article-generator/
  server.py                     # Flask 后端（改造）
  index.html                    # 三板块前端（改造）
  .env                          # DEEPSEEK_API_KEY + APIMART_API_KEY
  articles/                     # 草稿目录
  images/                       # 已采用配图（按文章分子目录）
  snapshots/                    # 快照 *.snapshot.md
  candidates/                   # 生图候选暂存（按文章分子目录）
```

**数据流：**
```
左控制台 → 生文案 → DeepSeek API → 草稿写入 articles/ → 中预览刷新
左控制台 → 生图   → driver.mjs   → 候选图 candidates/ → 右待选区展示
右待选区 → 拖拽   → POST /api/writeback → 草稿写入[图:xxx] + 图移入 images/ → 中预览刷新
```

## 2. 后端 API

### 保留路由
| 方法 | 路由 | 说明 |
|------|------|------|
| GET | `/` | 返回 index.html |
| GET | `/api/articles` | 文章列表 |
| GET | `/api/article/<name>` | 文章 markdown 内容（剥离内嵌图片） |
| GET | `/api/images?article=<s>` | 指定文章 images/ 下的配图列表 |
| GET | `/images/<path>` | 图片静态文件 |

### 新增路由
| 方法 | 路由 | 说明 |
|------|------|------|
| POST | `/api/generate-text` | 调 DeepSeek API 生文案，写入草稿，返回 SSE job_id |
| POST | `/api/generate-images` | 调 driver.mjs 生配图，结果落 candidates/，返回 SSE job_id |
| GET | `/api/progress?job_id=x` | SSE 进度流（文本/图片共用） |
| GET | `/api/candidates?article=s` | 列出 candidates/{article}/ 下候选图 |
| POST | `/api/writeback` | 拖拽写回：快照 + 插入 [图:xxx] + 移动候选图到 images/ |
| POST | `/api/regenerate-image` | 重生成：单张或整轮 |

### 移除路由
- `POST /api/generate-article` — 拆分为 generate-text + generate-images
- `GET /api/generate-progress/<id>` — 合并为 `/api/progress`

### DeepSeek API 调用

```
POST https://api.deepseek.com/v1/chat/completions
Headers: Authorization: Bearer $DEEPSEEK_API_KEY
Body: {
  model: "deepseek-chat",
  messages: [
    { role: "system", content: "你是专业中文内容创作者..." },
    { role: "user", content: "主题：{topic}\n要求：{requirements}\n风格：{style}" }
  ],
  stream: false,
  temperature: 0.8
}
```

### article-illustrator driver 调用

```bash
# 第1步：分析锚点
node driver.mjs anchors --article articles/{slug}.md
# → 返回 3 个锚点 { zone, paragraphIndex, anchorText }

# 第2步：用 DeepSeek 为每个锚点写插画 prompt（后端代码完成）

# 第3步：生成图片
node driver.mjs generate --spec /tmp/spec.json --out candidates/{slug}/ --env .env
# → 产出 candidates/{slug}/front.png middle.png end.png
```

### writeback 接口

```
POST /api/writeback
Body: {
  "article": "文章名",
  "op": "insert",           // insert | move | remove
  "imageName": "候选1",
  "afterBlockIndex": 3      // 插入到第3个内容块之后
}
行为：
  1. 读 articles/{article}.md
  2. 写 snapshots/{article}.{timestamp}.snapshot.md
  3. 在 afterBlockIndex 后插入 [图:imageName]
  4. 把 candidate 图复制到 images/{article}/
  5. 写回草稿，触发 SSE 刷新
```

## 3. 前端布局

### 三板块结构

```
┌─ Top Bar ──────────────────────────────────────────────────┐
│ ✎ AI 创作工作台          主题切换          工作文件夹选择   │
├──────────────┬──────────────────────────┬───────────────────┤
│ 左: 控制台    │  中: 预览·排版            │  右: 生图待选区    │
│ 280px        │  flex:1                  │  280px            │
│              │                          │                   │
│ ✍ 生文案     │  # 文章标题               │  本轮提示词: xxx   │
│  主题        │  正文段落...               │  ┌───┐┌───┐      │
│  要求        │                          │  │候1││候2│      │
│  风格        │  ╔══[图:封面]══╗          │  └───┘└───┘      │
│ [▶ 生成文案] │  ║ ▓封面.png▓ ║          │  ┌───┐┌───┐      │
│ ─────────── │  ╚═待确认位置═╝          │  │候3││候4│      │
│ 🖼 生图      │                          │  └───┘└───┘      │
│  依据        │  接着的段落...             │  [⟳重生成][✓采用]│
│  位置        │                          │                   │
│  数量        │                          │                   │
│ [▶ 生成配图] │                          │                   │
├──────────────┴──────────────────────────┴───────────────────┤
│ ⟳ 保存自动刷新 ON · 当前草稿: xxx.md                         │
└─────────────────────────────────────────────────────────────┘
```

### 生图面板依赖

- 初始状态：生图面板灰色禁用，提示「请先生成文案」
- 文案生成完成 → 生图面板自动激活
- 已有文章 + 配图不足：两个面板都可用

### 三栏比例

左右栏默认 280px，中间自适应，分隔线可拖拽调整宽度。

## 4. 中预览 · 占位渲染

`[图:xxx]` 语法处理（纯前端，marked.js 不感知）：

1. marked.js 渲染 markdown → HTML，`[图:封面]` 变成 `<p>[图:封面]</p>`
2. JS 扫描 HTML，正则匹配 `[图:xxx]` 段落
3. 匹配到 → 替换为 `<figure class="img-placeholder" data-name="xxx">`
4. 通过 `/api/images` 解析该文章图片，匹配文件名
5. 匹配到 → 渲染 `<img src="/images/{article}/xxx.jpg">` + 黄色虚线高亮框 + "待确认位置"标签
6. 未匹配 → 渲染红色虚线框 + "⚠ 图片缺失：未找到「xxx」"

### 高亮框样式

```css
.img-placeholder {
  border: 2px dashed #f0b400;
  background: #fffbe6;
  border-radius: 8px;
  padding: 8px;
  text-align: center;
}
.img-placeholder figcaption {
  color: #b8860b;
  font-size: 13px;
  margin-top: 4px;
}
.img-missing {
  border: 2px dashed #e74c3c;
  background: #fdecea;
  color: #c0392b;
  border-radius: 8px;
  padding: 12px;
}
```

## 5. 拖拽交互

### 流程

```
右待选区候选图 dragstart → 记录 imageName
  │
拖过中预览区 dragover → 段落间蓝色插入线（3px 高）
  │
松手 drop → POST /api/writeback
  → 后端：快照 + 插入[图:xxx] + 移图到 images/
  → SSE 推送 → 中预览自动刷新
```

### 插入线定位

遍历预览区顶层 block 元素，判断鼠标 Y 是否超过该元素中线，插入线出现在该元素之后。

### 蓝色插入线样式

```css
.drop-line {
  height: 3px;
  background: #2d8cf0;
  margin: 4px 0;
  border-radius: 2px;
}
```

## 6. 视觉设计

保留参考项目的温润质感，换配色区分 v2.0：

| 变量 | v1.0 参考 | v2.0 |
|------|----------|------|
| 主色调 | `#e8734a` 橙红 | `#5b7fff` 蓝紫 |
| 背景 | `#f5f4f0` 暖灰 | `#f8f7fc` 冷白 |
| 卡片 | `#ffffff` | `#ffffff` |
| 侧栏背景 | `#ffffff` | `#fafafd` |
| 圆角 | `10px` | `12px`（更柔和） |
| 按钮形状 | 圆角矩形 | 全圆角（`border-radius: 20px`） |
| 阴影 | `0 1px 3px rgba(0,0,0,.06)` | `0 2px 8px rgba(91,127,255,.08)` |

## 7. 快照机制

任何写回草稿前自动快照：

```
articles/xxx.md                          ← 当前草稿
snapshots/xxx.1717760000123.snapshot.md  ← 写入前快照（时间戳）
```

- 快照目录 `snapshots/` 与被快照文章同名 + 时间戳
- 快照不可自动恢复（本期不做 UI），用户可手动从 snapshots 目录找回

## 8. 候选图生命周期

```
driver.mjs generate
  → candidates/{article}/front.png, middle.png, end.png
  → 右待选区展示缩略图网格
  → 用户「采用」: 标记为已采用（视觉高亮）
  → 用户拖入预览: 图片复制到 images/{article}/，candidates 保留原文件
  → 用户「重生成」: 本轮候选中不满意的重新调用 driver.mjs
```

## 9. 错误处理

| 场景 | 处理 |
|------|------|
| DeepSeek API 调用失败 | 控制台显示错误 + 日志，允许重试，不破坏已有草稿 |
| driver.mjs 执行失败 | 控制台显示错误 + stderr，允许重试 |
| APIMART_API_KEY 缺失 | 控制台提示配置 .env |
| 占位找不到图 | 中预览显示红色虚线框 + "图片缺失" |
| 网络中断 | SSE 断连后前端显示重连提示 |

## 10. 验收对照 PRD

- [ ] 三板块界面正确加载，比例可调
- [ ] 左·生文案：填参数点生成 → DeepSeek API → 结果写入草稿 → 中预览刷新
- [ ] 左·生图依赖生文案（先生成文案才能生图）
- [ ] 左·生图：点生成 → driver.mjs → 右待选区出现候选图
- [ ] 生成过程有 loading/进度/SSE 流，失败有报错可重试
- [ ] 右·候选可挑选「采用」，可整轮重生成
- [ ] 从右侧拖候选图到中预览段落间 → 草稿写入 `[图:xxx]` → 刷新
- [ ] `[图:xxx]` 在中预览渲染为真实图 + 黄色高亮框 + "待确认位置"
- [ ] 任何写回前生成 `*.snapshot.md` 快照
- [ ] 占位找不到图时显示"图片缺失"
