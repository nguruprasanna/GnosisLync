# GnosisLync — API + Studio web app in one image.
#   docker compose up -d            (see compose.yaml and docs/user-guide/installation.md)
# Commands: serve (default) | migrate | create-admin <username> | shell
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv

COPY --from=ghcr.io/astral-sh/uv:0.12.20 /uv /usr/local/bin/uv

WORKDIR /app
# Dependencies first (cached layer)
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project && rm /usr/local/bin/uv

COPY gnosis ./gnosis
COPY services ./services
COPY db ./db
COPY roles ./roles
COPY docs/user-guide ./docs/user-guide
COPY alembic.ini ./
COPY deploy/container/entrypoint.sh /usr/local/bin/gnosis-entrypoint

ENV PATH=/opt/venv/bin:$PATH \
    PYTHONPATH=/app:/app/services \
    GNOSIS_DATA_DIR=/data \
    GNOSIS_ROLES_DIR=/app/roles

RUN useradd --system --uid 10001 --home /data gnosis \
 && mkdir -p /data && chown gnosis:gnosis /data \
 && chmod 0755 /usr/local/bin/gnosis-entrypoint
USER gnosis
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4).status == 200 else 1)"
ENTRYPOINT ["gnosis-entrypoint"]
CMD ["serve"]
