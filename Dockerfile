# syntax=docker/dockerfile:1

# Container image of kube-triage-agent. The builder stage creates the virtual environment
# with uv, and the final stage copies only that environment onto a slim Python base, so
# the image contains neither uv, the source tree, nor build caches. Both stages name the
# Python base image in full so that Dependabot can update it.

FROM ghcr.io/astral-sh/uv:0.13.10 AS uv

FROM python:3.12.16-slim-trixie AS builder

COPY --from=uv /uv /usr/local/bin/uv

# Bytecode is compiled at build time because the root filesystem is read-only at run time.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv

WORKDIR /src

# The dependencies are installed before the source is copied, so that this layer is
# reused when only the source changes. Every optional LLM provider is included.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev --all-extras --no-install-project

COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --all-extras --no-editable


FROM python:3.12.16-slim-trixie

ARG VERSION=0.1.0
ARG REVISION=unknown
ARG CREATED=unknown

LABEL org.opencontainers.image.title="kube-triage-agent" \
      org.opencontainers.image.description="An AI agent that investigates Prometheus Alertmanager alerts from Kubernetes with read-only tools and reports a root cause analysis." \
      org.opencontainers.image.url="https://github.com/danlix2000/kube-triage-agent" \
      org.opencontainers.image.source="https://github.com/danlix2000/kube-triage-agent" \
      org.opencontainers.image.authors="danlix2000 (https://github.com/danlix2000)" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.created="${CREATED}"

# A numeric user lets Kubernetes verify runAsNonRoot without reading /etc/passwd.
RUN groupadd --system --gid 10001 kube-triage \
    && useradd --system --uid 10001 --gid 10001 --no-create-home \
        --home-dir /nonexistent --shell /usr/sbin/nologin kube-triage

COPY --from=builder /app/.venv /app/.venv

# Python writes no bytecode at run time, and HOME points to /tmp, the only writable path
# when the root filesystem is read-only. The Helm chart mounts an emptyDir volume there.
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    KUBE_TRIAGE_SERVER_HOST=0.0.0.0 \
    KUBE_TRIAGE_SERVER_PORT=8080

WORKDIR /app
USER 10001:10001
EXPOSE 8080

ENTRYPOINT ["kube-triage"]
CMD ["serve"]
