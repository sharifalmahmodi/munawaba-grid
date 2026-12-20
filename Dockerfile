FROM python:3.12-slim
WORKDIR /app
COPY . .
RUN pip install --no-cache-dir . && useradd -m munawaba && mkdir -p /data && chown munawaba /data
USER munawaba
EXPOSE 8765
CMD ["munawaba", "serve", "--db", "/data/munawaba.db", "--host", "0.0.0.0", "--port", "8765"]
