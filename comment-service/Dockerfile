FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# 拷贝全部服务端文件（app.py / ingest.py / ui.html 等）
COPY app.py ingest.py ui.html ./
ENV COMMENT_DB=/data/comments.db
VOLUME ["/data"]
EXPOSE 8100
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8100", "--proxy-headers", "--forwarded-allow-ips", "*"]
