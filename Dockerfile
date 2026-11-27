# One image for both services. LAKE_SERVE picks which one starts:
#   agent  the AgentCore Runtime contract, POST /invocations and GET /ping on 8080
#   mcp    the MCP server, streamable HTTP on 8000 at /mcp
#
# AgentCore Runtime runs linux/arm64 images. Build for it with:
#   docker buildx build --platform linux/arm64 -t <ecr-repository>:<tag> .

FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

# Dependencies first, from the lock file, so this layer is rebuilt only when they change.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim
RUN useradd --system --uid 10001 --create-home lake
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
# The policy and the semantic layer ship in the image: a change to either is a release.
COPY governance ./governance
COPY semantic ./semantic
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    LAKE_POLICY_FILE=/app/governance/policy.yaml \
    LAKE_SEMANTIC_DIR=/app/semantic \
    LAKE_SERVE=agent
USER lake
EXPOSE 8080 8000
CMD ["python", "-m", "ask_the_lake"]
