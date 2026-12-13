FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy \
    GWMP_CONFIG_DIR=/config \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev

RUN useradd --uid 1000 --create-home app && mkdir -p /config && chown app /config
USER app
VOLUME ["/config"]
EXPOSE 8000
ENTRYPOINT ["gwmp"]
CMD ["serve", "--transport", "http", "--host", "0.0.0.0", "--port", "8000"]
