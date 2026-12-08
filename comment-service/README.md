# ArxivDigest-Pro 共享评论区服务

一个单文件 FastAPI + SQLite 服务，跑在你的海外 VPS 上，给多个 App 提供**共享评论**。

## 1. 买服务器 & 域名

| 项 | 建议 | 说明 |
|---|---|---|
| VPS | 1 核 1G、20G 硬盘 | 香港/新加坡/日本延迟低（30~80ms） |
| 系统 | Ubuntu 22.04 / 24.04 | 其他也行 |
| 域名 | 一个子域名即可，如 `comments.你的域名.com` | |

> 海外 VPS 不需要 ICP 备案。但**公开评论仍需你自己做内容管理**（见第 5 节）。

## 2. DNS 解析

在域名服务商处加一条 A 记录：

```
comments.你的域名.com  →  A  →  你的 VPS 公网 IP
```

等 1~10 分钟生效（`ping comments.你的域名.com` 能看到 IP 即可）。

## 3. 部署（5 条命令）

```bash
# 首次登录服务器
ssh root@你的VPS_IP

# 装 Docker（Ubuntu 一键脚本）
curl -fsSL https://get.docker.com | sh

# 上传代码（在你本地执行，把本目录上传到服务器）
#   scp -r comment-service root@你的VPS_IP:/opt/
# 或者 git clone 你自己的仓库

cd /opt/comment-service

# 配置
cp .env.example .env
nano .env                 # 改 COMMENT_ADMIN_TOKEN 为一串随机字符
nano Caddyfile            # 把 comments.example.com 换成你的真实域名

# 启动（Caddy 会自动申请 HTTPS 证书）
docker compose up -d
docker compose logs -f caddy   # 看到 certificate obtained 就成功了
```

验证：

```bash
curl https://comments.你的域名.com/api/v1/health
# {"ok":true,"comments":0,"time":"..."}
```

## 4. App 端怎么接

在 App 的 `.env` 里加一行即可（App 会自动把评论区切到服务器）：

```
COMMENT_API_BASE=https://comments.你的域名.com
```

没配这一行时，评论区行为不变（只存本机）。

## 5. 内容管理（重要）

- **举报**：任意用户对某条评论举报，**满 3 次自动隐藏**待审
- **人工审核**：用管理令牌操作
  ```bash
  # 查看待审/被隐藏
  curl -H "x-admin-token: 你的令牌" https://comments.你的域名.com/api/v1/admin/pending
  # 恢复
  curl -X POST -H "x-admin-token: 你的令牌" \
    "https://comments.你的域名.com/api/v1/admin/comments/12/status?status=normal"
  # 删除
  curl -X DELETE -H "x-admin-token: 你的令牌" \
    https://comments.你的域名.com/api/v1/admin/comments/12
  ```
- **敏感词**：`.env` 里 `COMMENT_BLOCK_WORDS=词1,词2`，命中直接拒绝发布
- **限流**：同设备 60 秒最多 3 条（改 `app.py` 里的 RATE_MAX_POSTS）
- **日志**：数据库保留 `ip` 与 `created_at`，建议至少保留 6 个月
- **备份**：`data/comments.db` 就是全部数据，定时复制即可：
  ```bash
  # 每天 3 点备份
  (crontab -l; echo "0 3 * * * cp /opt/comment-service/data/comments.db /opt/backup/comments-\$(date +\%F).db") | crontab -
  ```

## 6. 接口一览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/health` | 健康检查 |
| GET | `/api/v1/topics?edition=ai` | 标签列表（ai / math） |
| GET | `/api/v1/comments?paper_id=&topic=&sort=new\|hot&page=1` | 评论列表 |
| POST | `/api/v1/comments` | 发评论 `{paper_id, paper_title, edition, topic, nickname, content, device_id}` |
| POST | `/api/v1/comments/{id}/like` | 点赞/取消 `{device_id}` |
| POST | `/api/v1/comments/{id}/report` | 举报 `{reason, device_id}` |
| GET | `/api/v1/admin/pending` | 待审列表（需令牌） |
| POST | `/api/v1/admin/comments/{id}/status?status=normal\|hidden\|deleted` | 改状态（需令牌） |

交互式文档：`https://comments.你的域名.com/docs`

## 7. 本地先跑通（不买服务器也能试）

```bash
cd comment-service
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
COMMENT_DB=./comments.db .venv/bin/uvicorn app:app --port 8100
curl http://127.0.0.1:8100/api/v1/health
```
