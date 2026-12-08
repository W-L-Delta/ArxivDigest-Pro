<div align="center">

# ArxivDigest-Pro

**本地优先的 arXiv 论文发现 · 硬核反拼接筛选 · 创作与跨端协同工作台**

[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Backend-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Platform](https://img.shields.io/badge/Platform-macOS%20%7C%20Windows%20%7C%20iOS%20%7C%20Android-lightgrey)]()
[![License](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![PRs](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)]()
由 [@xiaoxiaoLee424](https://github.com/xiaoxiaoLee424) 和 [@Hawaii-xwy](https://github.com/Hawaii-xwy) 共同发起并开发。

</div>

---

## 我们为什么做这个

科研人每天面对海量 arXiv 新论文，但从**找论文 → 筛水文 → 记笔记 → 组会汇报**这条路总是割裂的：

- 网页端密密麻麻看不下去，刷十篇有一半是"工程拼接怪"
- 通勤时用手机刷到好论文，回到电脑却同步不了
- 开题想查 idea 有没有撞车、组会要出海报和讲论文，得在七八个工具之间来回切

于是我们从「自动爬论文」这个最朴素的想法出发，一步步打通了**筛选 → 阅读 → 创作 → 跨端协同**的完整链路。

> **ArxivDigest-Pro** 是一套面向科研人员的 **Local-First** 论文发现、硬核反拼接筛选与创作工作台。

---

## 功能一览

### 🖥️ PC / 手机双端独立空间玻璃工作台

一套 FastAPI 后端，配合**完全独立**的 PC 端与手机端 PWA。

| | PC 端 | 手机端 |
|---|---|---|
| 形态 | 可打包 Win / Mac 桌面客户端 | PWA，适配 iOS 灵动岛与安卓安全区 |
| 壁纸 | 6 套动态粒子壁纸 | visionOS 风格**动态视频背景** + 4 套静态壁纸 |
| 自定义壁纸 | ✅ 独立存储，不影响手机 | ✅ 独立存储，不影响 PC |
| 其他 | 放大镜开机动画、可拖动贴边的互动桌宠 | 同左 |

### 🎬 5 种沉浸式刷论文模式

| 模式 | 说明 |
|---|---|
| **抖音模式** | 竖屏无限刷论文，双击点赞收藏 |
| **探探模式** | 左滑跳过，右滑加入「24 小时待精读清单」 |
| **卡片速刷** | 精准检索 + 无限翻页 |
| **星河模式** | Paperscape 风格的论文宇宙可视化星图 |
| **摸鱼小游戏** | arXiv vs snarXiv 猜真假论文，刷累了测测学术直觉 |

### 🧪 AI 通用版 / 数学特化版 双模式 + 硬核「反拼接」打分

**AI 通用版**
- 聚合 arXiv 与 Hugging Face 实时论文流
- 用自然语言直接修改研究方向配置
- 两阶段深度筛选引擎，**工程拼接类论文强制打分 < 3.0 淘汰**
- 生成每日「精读日报」与「被拒日志」
- 自动提取 PDF、开源代码库、模型权重链接

**数学特化版**
- 接入 arXiv 与 Hexagon Math 预印本
- 数学证明级深度评审
- 内置离线 KaTeX 公式渲染，断网也能看复杂公式

### 🎨 科研创作与调研工具箱

- **学术海报工坊** — 一键生成三栏排版学术海报 PDF
- **解说视频工坊** — 自动提取论文配图，调用 ffmpeg 剪辑解说视频
- **新点子查重实验室** — 中英文 Idea，联动 arXiv + Semantic Scholar 做语义查重
- **全网热榜** — 融合 Hugging Face Daily Papers 与 Emergent Mind

### 🔗 跨网连手机、实时协同与定时推送

- **跨网连手机** — 内置 Cloudflare / Tailscale / ngrok 隧道，出门用 4G/5G 扫码直连家里电脑，手机可遥控抓取论文、一键打开本地 PDF
- **实时笔记 & 收藏** — 24h 待精读清单 + 永久收藏，手机与电脑双向同步
- **评论区** — 默认本机私密记录；另附轻量云端共享评论服务（Docker 一键部署），可与同门共享讨论
- **定时日报** — 每天早 8 点自动运行，支持 SMTP 邮件（带 PDF 附件）、Gmail OAuth、飞书、钉钉、免配置本机收件箱

### 🔒 本地优先、隐私安全、零门槛

- 默认**仅监听本机**
- 开启公网隧道强制口令登录 + 可撤销随机 Token
- 敏感设置仅限本机访问
- **不填大模型 API Key 也能启动**，海报 / 视频 / 查重自动降级为基础模式


---


---

## 界面预览

<div align="center">

### 🖥️ 电脑端 · 空间玻璃工作台

<img src="docs/screenshots/desktop.png" width="900" alt="电脑端工作台" />

<br/><br/>

### 📱 手机端 · PWA 沉浸式入口

<table><tr>
<td align="center"><img src="docs/screenshots/mobile.jpg" width="290" alt="手机端主页" /><br/><sub>手机端主页</sub></td>
<td align="center"><img src="docs/screenshots/splash.jpg" width="290" alt="手机端开机动画" /><br/><sub>放大镜开机动画</sub></td>
</tr></table>

</div>

---

## 快速开始

```bash
git clone https://github.com/xiaoxiaoLee424/ArxivDigest-Pro.git
cd ArxivDigest-Pro/ArxivDigest-Pro

pip3 install -r requirements.txt
python3 src/desktop_app.py        # 桌面窗口启动
# 或
bash Start_Web_Dashboard.command  # 浏览器模式
```

### 打包桌面客户端（macOS）

```bash
cd ArxivDigest-Pro && bash build_mac_app.sh
# 产物：dist/ArxivDigest-Pro.app
```

### 部署云端共享评论服务（可选）

```bash
cd comment-service
docker compose up -d --build        # 记得替换 Caddyfile 里的域名
```

---

## 项目结构

```
ArxivDigest-Pro/
├── src/
│   ├── desktop_ui.html    # PC 端独立前端
│   ├── mobile_ui.html     # 手机端独立前端（PWA）
│   ├── web_dashboard.py   # FastAPI 统一后端
│   ├── desktop_app.py     # 桌面窗口启动器
│   ├── relevancy.py       # 反拼接硬核打分引擎
│   ├── paper_analyzer.py  # AI / 数学双模式深度评审
│   ├── media_studio.py    # 海报 PDF 与解说视频
│   ├── live_feed.py       # arXiv + HF + Hexagon 论文流
│   └── ...
├── assets/                # 壁纸 / 背景视频 / 离线 KaTeX
├── config.yaml            # AI 通用版配置
└── config.math.yaml       # 数学特化版配置

comment-service/           # 云端共享评论服务（FastAPI + SQLite + Docker）
```

---

## 配置说明

所有密钥都放在 `.env`（**不会进入版本库**）：

```bash
cp ArxivDigest-Pro/.env.template ArxivDigest-Pro/.env
# 填入 OPENAI_API_KEY / OPENAI_BASE_URL / SMTP_* 等
```

支持任何 **OpenAI 兼容接口**（OpenAI、Gemini、DeepSeek、本地 vLLM 均可）。

---

## 参与贡献

项目还在持续打磨中，欢迎 **Star** ⭐、提 Issue、发 PR。

- 发现 bug → 提 [Issue](https://github.com/xiaoxiaoLee424/ArxivDigest-Pro/issues)
- 想加功能 → 先开 Issue 讨论，避免重复劳动
- 提交代码 → Fork + PR，附上改动说明

---

<div align="center">

**如果这个项目帮你省下了一点读水文的时间，欢迎点个 Star ⭐**

</div>
