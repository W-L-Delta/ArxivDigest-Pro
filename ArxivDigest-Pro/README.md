# ArxivDigest-Pro（v3 · 独立双端架构 · AI 通用标准版 + 数学特化版）

ArxivDigest-Pro 是一套面向科研人员的本地优先（Local-First）论文发现、硬核反拼接筛选与创作工作台。v3 采用 **一套 FastAPI 后端 + 两套完全独立的 PC / 手机前端** 架构：

- **独立 PC 端 (`src/desktop_ui.html` → `/desktop`)**：面向 1440×900 及以上大屏设计，内置 6 套动态壁纸与空间玻璃卡片，支持独立桌面 App（`pywebview`）或浏览器访问。
- **独立手机端 (`src/mobile_ui.html` → `/mobile`)**：专为手机 PWA 设计，适配 iOS 灵动岛与安卓安全区，内置 visionOS 动态视频背景 + 4 套静态壁纸 + 遥控电脑抓取与打开本地 PDF。
- **AI / 数学双模式切换**：默认 `mode: "standard"`（arXiv + Hugging Face + 反拼接打分），可一键切换 `mode: "math"`（arXiv + Hexagon Math + 数学证明深度评审），两套配置与分析缓存互不干扰。
- **离线 KaTeX 公式渲染**：内置 KaTeX 0.16.11 及全套字体，断网亦可流畅渲染复杂数学公式。
- **安全加固**：默认仅绑定 `127.0.0.1`；跨网公网隧道强制口令登录与可撤销随机 Session Token；敏感配置接口仅允许本机直接访问；无大模型 API Key 时自动降级为基础模式并明确提示。

## 快速启动

```bash
pip install -r requirements.txt
copy .env.template .env   # macOS / Linux 使用: cp .env.template .env

# 1. 启动电脑桌面 App（默认 1440x900，自动打开 /desktop）
python src/desktop_app.py

# 2. 启动 Web 后端（浏览器访问 /desktop，手机扫码访问 /mobile）
python src/web_dashboard.py

# 3. 启用 Cloudflare 公网隧道（首次自动下载 cloudflared）
python src/web_dashboard.py --tunnel cloudflared

# 4. 以数学特化版配置启动
python src/web_dashboard.py --config config.math.yaml
```

> 仅「解说视频」功能依赖本机安装 `ffmpeg`（Windows: `winget install Gyan.FFmpeg` · macOS: `brew install ffmpeg` · Linux: `sudo apt install ffmpeg`）。

## 运行自动化测试

```bash
python -m unittest discover -s tests -v
```

## 打包桌面应用

- Windows：双击或在终端运行 `build_win_exe.bat`
- macOS：运行 `chmod +x build_mac_app.sh && ./build_mac_app.sh`
