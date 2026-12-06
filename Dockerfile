FROM node:22-bookworm-slim AS ui
WORKDIR /build
COPY frontend/package*.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends espeak-ng && rm -rf /var/lib/apt/lists/*
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app:/app/mcp-servers PORT=8080
WORKDIR /app
COPY requirements.txt requirements-runtime.lock ./
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt -c requirements-runtime.lock
COPY backend ./backend
COPY mcp-servers/vylkor_mcp ./mcp-servers/vylkor_mcp
COPY --from=ui /build/dist ./frontend/dist
USER 65532:65532
CMD ["sh","-c","exec python -m uvicorn backend.main:app --host 0.0.0.0 --port \"${PORT:-8080}\" --no-access-log"]
