# syntax=docker/dockerfile:1.7
# Aegis API gateway image. Runs from the source tree because the engine resolves
# aegis/ontology and policies/ relative to the package directory.
# Wolfi provides glibc for native Python wheels, including Z3.
FROM cgr.dev/chainguard/wolfi-base@sha256:cfff18f50a493b2187d38f35387a4ba2c906ecbc9fc80c3434fdb526837ed063 AS runtime
RUN apk upgrade --no-cache && apk add --no-cache python-3.14 libstdc++ ca-certificates

FROM runtime AS deps
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN apk add --no-cache git py3.14-pip
WORKDIR /src
COPY pyproject.toml LICENSE README.md ./
COPY aegis ./aegis
# Install dependencies only; the application itself runs from /app.
RUN python3.14 -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip setuptools wheel \
    && /opt/venv/bin/pip install ".[openai-agents]" \
    && /opt/venv/bin/pip uninstall -y aegis-governance

FROM runtime
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONPATH=/app \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
COPY --from=deps /opt/venv /opt/venv
WORKDIR /app
COPY alembic.ini ./
COPY aegis ./aegis
COPY policies ./policies
COPY scripts ./scripts
USER nonroot
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=3s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2)"
# Only Caddy can reach this port, so forwarded headers from it are trusted.
CMD ["uvicorn", "aegis.api.app:app", "--host", "0.0.0.0", "--port", "8080", \
     "--proxy-headers", "--forwarded-allow-ips", "*", "--no-server-header"]
