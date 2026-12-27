# syntax=docker/dockerfile:1

# ---- 1) Build Vue 3 frontend ----
FROM node:20-alpine AS frontend
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---- 2) Python FastAPI server ----
FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    EMOTE_WORKSPACE=/workspace

WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements-server.txt ./
RUN pip install --no-cache-dir -r requirements-server.txt

COPY emote_danmaku ./emote_danmaku
COPY backend ./backend
COPY run_from_config.py shift_xml.py config.json ./
COPY --from=frontend /build/frontend/dist ./frontend/dist

RUN useradd -m -u 10001 emote \
    && mkdir -p /workspace \
    && chown -R emote:emote /workspace /app
USER emote

EXPOSE 8000
VOLUME ["/workspace"]
ENTRYPOINT ["python", "-m", "backend"]
CMD ["--host", "0.0.0.0", "--port", "8000", "--workspace", "/workspace", "--mode", "server"]
