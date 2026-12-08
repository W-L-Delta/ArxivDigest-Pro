# ArxivDigest-Pro · 合并版完整包（v3 独立双端重构稳定版）

打包日期：2026-12-08  
本版本基于 v2 全面重构，严格落实 **PC 端与移动端独立前端分离**、**全部 P0/P1/P2 缺陷修复** 与 **安全加固**，并已通过全量静态检查与自动化回归测试。

---

## 一、v3 核心架构升级（双端独立，共用后端）

| 端 | 独立前端文件 | 路由入口 | 壁纸与视口特性 |
|---|---|---|---|
| **电脑版 (Desktop)** | `ArxivDigest-Pro/src/desktop_ui.html` | `GET /desktop`（桌面 App 固定打开） | 1440×900+ 大屏空间玻璃布局，**6 套动态壁纸**（森林萤火 / 赛博流光 / 星空星轨 / 暮樱飘雪 / 红枫雨幕 / 极冰极光）+ 独立自定义壁纸 (`adp_desktop_custom_wp`) |
| **手机版 (Mobile)** | `ArxivDigest-Pro/src/mobile_ui.html` | `GET /mobile`（二维码 / PWA `start_url` 固定指向） | 原生 `100dvh` + `env(safe-area-inset-*)` 灵动岛与安卓安全区适配，**visionOS 动态视频背景** + **4 套静态壁纸** + 独立自定义壁纸 (`adp_mobile_custom_wp`) |
| **自动分发入口** | 后端按 User-Agent 智能路由 | `GET /` | 手机 UA 自动分发 `/mobile`，桌面与 iPad 平板自动分发 `/desktop`；双端顶栏均提供「切换到手机版 / 切换到电脑版」独立跳转链接 |

> 已彻底移除旧版合并文件 `src/spatial_ui.html`，修改电脑端样式/壁纸/脚本绝不会影响手机端，反之亦然。

---

## 二、包内目录结构

```text
ArxivDigest-Pro/
  src/
    desktop_ui.html          独立 PC 端前端（6 套动态壁纸 + 全部 15 模块）
    mobile_ui.html           独立移动端 PWA 前端（动态视频 + 4 套静态壁纸 + 遥控电脑）
    web_dashboard.py         FastAPI 统一后端（/desktop、/mobile、/api/*、安全鉴权）
    desktop_app.py           独立桌面窗口启动器（默认 1440×900，自动寻空闲端口）
    paper_analyzer.py        AI / 数学双模式深度解析与模式隔离缓存
    relevancy.py             反拼接硬核打分引擎（工程拼接强制 < 3.0 淘汰）
    media_studio.py          三栏学术海报 PDF 与 ffmpeg 解说视频工坊
    live_feed.py             arXiv + Hugging Face + Hexagon 无限翻页论文流
    social_buzz.py           Hugging Face Daily Papers + Emergent Mind 热榜融合
    idea_checker.py          中英文新点子查重（arXiv + Semantic Scholar）
    notifier.py              SMTP 邮件推送（附件总大小预算控制）+ 免配置本机收件箱
    remote_tunnel.py         Cloudflare / Tailscale / ngrok 公网隧道状态机
  assets/                    壁纸图片 + bg_video2.mp4 + 离线 KaTeX 0.16.11
  config.yaml                AI 通用标准版配置（mode: standard）
  config.math.yaml           数学特化版配置（mode: math）
  build_win_exe.bat          Windows 打包脚本（含双端 HTML 与错误码检查）
  build_mac_app.sh           macOS 打包脚本（含双端 HTML 与全部 assets）
  tests/                     自动化单测与 v3 全量回归测试集

comment-service/             云端共享评论服务（FastAPI + SQLite + Docker，已安全加固）
deploy-comments.sh           服务器安全升级部署脚本（保留已有 .env 与 Caddyfile）
```

---

## 三、v3 重点修复清单摘要

1. **前端与双端体验**：
   - 彻底拆分 `desktop_ui.html` 与 `mobile_ui.html`，修复手机壁纸与 PC 壁纸互相覆盖、iPad 掉入 398px 窄框、自定义壁纸被背景视频遮挡问题。
   - 修复探探模式（PaperSwipe）左右按钮失效与手势中断卡死；卡片流检索与实时流状态隔离；公式截断前安全闭合 `$`；星河模式 `AbortController` 与事件解绑；本机笔记关闭前自动防丢落盘；抽屉打开/切后台自动暂停 60fps 动效与背景视频。
2. **后端核心逻辑与防拼接**：
   - 修复自定义 `--config` 路径与 AI/数学双模式切换时找不到预设文件或串写 `config.yaml` 的问题。
   - 统一 `relevancy.py` 与 `paper_analyzer.py` 反拼接强制规则（工程拼接怪 `< 3.0` 分淘汰），分析缓存按 `mode:paper_id` 隔离。
   - 修复 `media_studio.py` 解说视频配图坐标计算（`fig_box` 曾导致缩略图仅 1×1 像素）、混音 `anullsrc` 静音轨补齐及 Windows 子进程无黑框/超时保护。
   - 修复 `download_paper_pdf` 对 `hexagon:` 冒号 ID 的 Windows 文件名非法字符问题。
   - 修复 `notifier.py` 附件累积总大小超限被拒收、`send_via_local` 标题 XSS 转义，以及 `.env.template` 占位符密钥被误用。
   - 修复 `idea_checker.py` 双上游均失败时误报「0 分低风险」问题；修复 `snarxiv_game.py` 空论文池返回伪题目问题。
3. **安全与运维加固**：
   - 默认监听 `127.0.0.1`；远程会话改用随机可撤销 Token，支持 `POST /api/logout` 立即注销；高危管理接口（`.env`、隧道、口令、Gmail 配置）严格限制仅本机直接访问。
   - Gmail OAuth 增加 CSRF `state` 校验；`--no-scheduler` 不再启动后台调度线程；`remote_tunnel.py` 引入代际锁避免旧线程覆盖新隧道状态。
   - `comment-service` 拒绝弱默认 `ADMIN_TOKEN`、改为 Header 鉴权、修复匿名同步覆盖标题与重复举报绕过。

---

## 四、打包必需参数（Windows / macOS）

打包脚本 `build_win_exe.bat` 与 `build_mac_app.sh` 已全部内置以下必需参数：

| 参数 | 作用 |
|---|---|
| `--noconfirm --clean --paths ./src` | 干净构建并正确解析 `src/` 模块 |
| `--add-data src/desktop_ui.html` + `--add-data src/mobile_ui.html` | 同时打包独立 PC 端与手机端前端 |
| `--add-data assets` | 打包全部壁纸、动态视频与离线 KaTeX 字体 |
| `--add-data config.yaml` + `--add-data config.math.yaml` | 支持 AI / 数学双模式无缝切换 |

> 本包不含真实密钥（`.env` 已剔除）。首次使用请复制 `.env.template` 为 `.env` 按需填写；不填大模型 API Key 亦可直接启动并在海报/视频/点子查重中自动降级为基础版。


## v3 品牌整合版

- 电脑及手机工作台使用新 Logo，手机主屏幕和 Windows / macOS 打包脚本使用对应图标。
- 首次进入工作台时播放放大镜开机动画，可跳过，或从桌宠菜单重播。
- 桌宠支持拖动贴边、单击打开快捷菜单、双击打开后台设置。更新公告与已读状态由两端共用的后端同步。
- 公告默认读取内置的 announcements.json，供离线使用。发布正式线上公告清单后，可用 ANNOUNCEMENT_URLS 配置 HTTPS 地址。
