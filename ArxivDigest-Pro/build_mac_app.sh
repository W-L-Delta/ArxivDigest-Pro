#!/bin/bash
# 在 Mac 上打包成可双击的 ArxivDigest-Pro.app（含独立 PC + 手机双端前端）
# 用法：bash build_mac_app.sh   ->  产物在 dist/ArxivDigest-Pro.app
set -e
cd "$(dirname "$0")"

python3 -m pip install -r requirements.txt pyinstaller

# 关键参数（缺一个就会白屏/找不到配置/没有壁纸）：
#   --paths ./src                      让 src/ 下的模块被打包
#   --add-data src/desktop_ui.html     独立 PC 端前端（6 套动态壁纸 + 大屏工作台）
#   --add-data src/mobile_ui.html      独立手机端前端（动态视频 + 4 套静态壁纸 + PWA）
#   --add-data assets                  壁纸 / 视频背景 / 本地 KaTeX
#   --add-data config.math.yaml        数学版配置（AI/数学双配置切换需要）
rm -rf build dist ArxivDigest-Pro.spec
python3 -m PyInstaller --noconfirm --clean --windowed --name "ArxivDigest-Pro" \
  --paths ./src \
  --add-data "src/desktop_ui.html:src" \
  --add-data "src/mobile_ui.html:src" \
  --add-data "assets:assets" \
  --icon "assets/app_icon.icns" \
  --add-data "announcements.json:." \
  --add-data "prompts:prompts" \
  --add-data "config.yaml:." \
  --add-data "config.math.yaml:." \
  --add-data ".env.template:." \
  src/desktop_app.py

xattr -cr "dist/ArxivDigest-Pro.app"
echo "构建完成：dist/ArxivDigest-Pro.app"
