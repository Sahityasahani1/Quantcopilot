# syntax=docker/dockerfile:1
# Build context: repository root (see docker-compose.yml / CI). This keeps the
# stateless API gateway free of PyTorch while still shipping the three light
# ml_service modules it imports (options math, portfolio risk, audit cache).
FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential curl \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/app ./app
COPY backend/alembic.ini ./alembic.ini
COPY backend/alembic ./alembic
COPY ml_service/__init__.py ./ml_service/__init__.py
COPY ml_service/ai_audit_service.py ./ml_service/ai_audit_service.py
COPY ml_service/options_math.py ./ml_service/options_math.py
COPY ml_service/portfolio_risk.py ./ml_service/portfolio_risk.py

RUN useradd --create-home --uid 10001 appuser \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/health/live || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
