# The API image. Build from the repository root so the layout matches the source tree (the app
# finds config/ and migrations/ relative to its own files):
#   docker build -f apps/api/Dockerfile -t synapse-api .
FROM python:3.13-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
# onnxruntime's official builds send usage events to Microsoft unless this is set before it starts.
ENV ORT_DISABLE_TELEMETRY=1
WORKDIR /app/apps/api
COPY apps/api/pyproject.toml apps/api/uv.lock apps/api/README.md ./
RUN uv sync --locked --no-dev --no-install-project
# Bake the embedding model into the image: the app loads it with no network.
COPY apps/api/synapse/platform/embedder.py /tmp/embedder_warmup/embedder.py
RUN .venv/bin/python -c "import sys; sys.path.insert(0, '/tmp/embedder_warmup'); import embedder; embedder.warm_up('/opt/models')"
# Install the project itself (non-editable), so its console script (synapse) lands in .venv/bin.
COPY apps/api/synapse ./synapse
RUN uv sync --locked --no-dev --no-editable

FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH="/app/apps/api/.venv/bin:$PATH" \
    PYTHONPATH=/app/apps/api
# Nothing in this image reports to Microsoft: onnxruntime's telemetry is off for every service.
ENV ORT_DISABLE_TELEMETRY=1
RUN useradd --system --uid 10001 --no-create-home synapse \
    && mkdir -p /var/lib/synapse/exports && chown synapse /var/lib/synapse/exports
WORKDIR /app/apps/api
COPY --from=build /app/apps/api/.venv ./.venv
COPY --from=build /opt/models /opt/models
ENV EMBEDDING_CACHE_DIR=/opt/models
COPY apps/api/alembic.ini ./
COPY apps/api/migrations ./migrations
COPY apps/api/synapse ./synapse
COPY config /app/config
USER synapse
EXPOSE 8000
# Railway sets PORT; 8000 elsewhere. The platform health check calls /readyz.
CMD ["sh", "-c", "exec uvicorn --factory synapse.http.app:create_app --host 0.0.0.0 --port ${PORT:-8000}"]
