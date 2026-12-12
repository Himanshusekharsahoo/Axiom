# Multi-stage production-ready Dockerfile for Storm AI Backend
FROM python:3.12-slim AS builder

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY constraints.txt requirements-backend.txt ./
RUN pip install --upgrade pip && \
    pip install -r requirements-backend.txt --constraint constraints.txt

FROM python:3.12-slim AS runtime

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/venv/bin:$PATH"

# Create non-root user
RUN useradd -m -u 1000 -s /bin/bash storm && \
    mkdir -p /var/lib/axiom/documents /var/lib/axiom/artifacts /var/lib/axiom/jobs && \
    chown -R storm:storm /var/lib/axiom

COPY --from=builder /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app

USER storm

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
