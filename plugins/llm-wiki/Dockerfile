# Remote LLM Wiki server: MCP over streamable HTTP plus the hooks' REST endpoints.
# Build context: plugins/llm-wiki. Mount wiki checkouts and config; state persists under /data.
FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.8 /uv /usr/local/bin/uv
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN UV_PROJECT_ENVIRONMENT=/app/.venv uv sync --frozen --no-dev --no-install-project
COPY mcp ./mcp
COPY hooks ./hooks
COPY skills ./skills

RUN useradd --uid 10001 --create-home wiki && mkdir -p /data && chown wiki /data
USER 10001
# LLM_WIKI_HTTP_TOKEN must be provided (at least 16 characters).
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    XDG_STATE_HOME=/data/state \
    XDG_CONFIG_HOME=/data/config \
    LLM_WIKI_REGISTRY=/data/config/llm-wiki/wikis.json
EXPOSE 8765
ENTRYPOINT ["python", "/app/mcp/server.py", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8765"]
