# ArxivDigest-Pro

arXiv 论文日报 + AI 评审 + 分享评论系统。

## 结构
- `ArxivDigest-Pro/` 电脑端 / 手机端（独立前端，共用后端）
- `comment-service/` 云端共享评论服务（FastAPI + SQLite + Docker）

## 本地运行
```bash
cd ArxivDigest-Pro
pip3 install -r requirements.txt
python3 src/desktop_app.py
```

## 打包 macOS App
```bash
cd ArxivDigest-Pro && bash build_mac_app.sh
```

## 部署评论服务
```bash
cd comment-service && docker compose up -d --build
```
