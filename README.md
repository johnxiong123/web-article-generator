# AI 创作工作台 ✎

一键生成公众号/博客文章 + AI 配图的本地写作工具。

## 功能

- **✍️ 生文案** — 输入主题，调用 DeepSeek API 自动生成 Markdown 文章
- **🖼️ 生配图** — 智能分析文章锚点，为开头/中段/结尾生成插画
- **✏️ 编辑** — 自由编辑 Markdown 原文，支持插入图片标记
- **📱 预览** — 桌面视图 + 手机模拟视图
- **📄 导出** — 一键导出 PDF / PNG
- **🌗 主题** — 亮色 / 暗色模式切换
- **⚙️ 在线配置** — 在页面内直接设置 API Key，无需手动编辑文件

## 前置要求

- Python 3.9+
- Node.js（生配图功能需要）
- DeepSeek API Key（[获取地址](https://platform.deepseek.com)）
- APIMart API Key（生配图用，[获取地址](https://apimart.cn)）

## 快速开始

```bash
# 1. 克隆项目
git clone <repo-url>
cd web-article-generator

# 2. 安装依赖
pip install -r requirements.txt

# 3. 启动服务
python server.py

# 4. 打开浏览器
open http://localhost:5050
```

## 配置 API Key

两种方式任选：

### 方式一：页面内配置（推荐）
启动后在页面右上角点击 ⚙️ 按钮，输入你的 API Key 保存即可，立即生效。

### 方式二：手动创建 .env 文件
```bash
cp .env.example .env
# 编辑 .env 文件，填入你的 API Key
```

## 项目结构

```
.
├── server.py              # Flask 后端
├── index.html             # 前端界面（单文件）
├── generate_images.py     # 生图脚本（v1 兼容）
├── requirements.txt       # Python 依赖
├── .env.example           # 环境变量模板
├── articles/              # 生成的文章（Markdown）
├── images/                # 文章配图
├── candidates/            # 候选图（生图结果）
└── snapshots/             # 文章快照备份
```

## 技术栈

- 后端：Python / Flask
- 前端：原生 HTML + CSS + JS（marked.js 渲染 Markdown，html2canvas 导出 PNG）
- AI：DeepSeek Chat API（文案）+ APIMart（配图）

## License

MIT
