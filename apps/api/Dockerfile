# The API image. Build from the repository root so the layout matches the source tree (the app
# finds config/ and migrations/ relative to its own files):
#   docker build -f apps/api/Dockerfile -t synapse-api .
FROM python:3.13-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app/apps/api
COPY apps/api/pyproject.toml apps/api/uv.lock apps/api/README.md ./
RUN uv sync --locked --no-dev --no-install-project

FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH="/app/apps/api/.venv/bin:$PATH" \
    PYTHONPATH=/app/apps/api
RUN useradd --system --uid 10001 --no-create-home synapse
WORKDIR /app/apps/api
COPY --from=build /app/apps/api/.venv ./.venv
COPY apps/api/alembic.ini ./
COPY apps/api/migrations ./migrations
COPY apps/api/synapse ./synapse
COPY config /app/config
USER synapse
EXPOSE 8000
# Railway sets PORT; 8000 elsewhere. The platform health check calls /readyz.
CMD ["sh", "-c", "exec uvicorn --factory synapse.http.app:create_app --host 0.0.0.0 --port ${PORT:-8000}"]
