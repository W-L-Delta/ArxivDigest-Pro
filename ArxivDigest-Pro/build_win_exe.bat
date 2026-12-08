@echo off
setlocal
cd /d "%~dp0"
python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 (
  echo [ERROR] 依赖安装失败，请检查 Python / pip 环境。
  pause
  exit /b 1
)
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist
if exist ArxivDigest-Pro.spec del /q ArxivDigest-Pro.spec
python -m PyInstaller --noconfirm --clean --windowed --name "ArxivDigest-Pro" ^
  --paths ".\src" ^
  --add-data "src\desktop_ui.html;src" ^
  --add-data "src\mobile_ui.html;src" ^
  --add-data "assets;assets" ^
  --icon "assets\app_icon.ico" ^
  --add-data "announcements.json;." ^
  --add-data "prompts;prompts" ^
  --add-data "config.yaml;." ^
  --add-data "config.math.yaml;." ^
  --add-data ".env.template;." ^
  src\desktop_app.py
if errorlevel 1 (
  echo [ERROR] PyInstaller 打包失败，请查看上方日志。
  pause
  exit /b 1
)
echo 构建完成：dist\ArxivDigest-Pro\ArxivDigest-Pro.exe
pause
