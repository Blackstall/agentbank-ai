# ---------- stage 1: React frontend ----------
FROM node:20-alpine AS frontend
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---------- stage 2: API + agents + static UI ----------
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AGENTBANK_STATE_DIR=/tmp/agentbank-state \
    LLM_PROVIDER=auto \
    PORT=8000

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY agentbank/ agentbank/
COPY api/ api/
COPY knowledge_base/ knowledge_base/
COPY eval/ eval/
COPY --from=frontend /build/dist frontend/dist

# The synthetic bank is generated at build time (deterministic), so the container starts quickly.
RUN python -m agentbank.data_gen && useradd -m -u 1000 appuser && mkdir -p /tmp/agentbank-state && chown -R appuser /tmp/agentbank-state
USER appuser

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
  CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8000\")}/api/health')" || exit 1

CMD ["sh", "-c", "uvicorn api.main:app --host 0.0.0.0 --port ${PORT}"]
