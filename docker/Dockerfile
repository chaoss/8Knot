# syntax=docker/dockerfile:1

# ---- Build stage: full image (compilers, headers), used only to install packages
FROM registry.access.redhat.com/ubi9/python-312:latest AS build

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/app-root/ \
    UV_PYTHON_DOWNLOADS=never

# Copied (not bind-mounted: SELinux on Podman blocks reading those) into this throwaway stage only,
# outside /opt/app-root so they aren't carried into the runtime image.
WORKDIR /tmp/build/
COPY pyproject.toml uv.lock ./
# uv is mounted only for this step. The cache mount keeps downloaded packages between builds.
RUN --mount=from=ghcr.io/astral-sh/uv:0.9.5,source=/uv,target=/bin/uv \
    --mount=type=cache,target=/opt/app-root/src/.cache/uv,uid=1001 \
    uv sync --python=/opt/app-root/bin/python --locked --no-install-project --no-dev

# ---- Runtime stage: minimal UBI with only the Python runtime
FROM registry.access.redhat.com/ubi9/python-312-minimal:latest

COPY --from=build --chown=1001:0 /opt/app-root/ /opt/app-root/
COPY ./8Knot/ /opt/app-root/src/

ENV PATH="/opt/app-root/bin:$PATH"
# Polars runs single-threaded: Celery forks workers, and each runs one chart at a time
ENV POLARS_MAX_THREADS=1

WORKDIR /opt/app-root/src

# Description of how to choose the number of workers and threads.
# common wisdom is (2*CPU)+1 workers:
# https://medium.com/building-the-system/gunicorn-3-means-of-concurrency-efbb547674b7
# this is a microservice - above may not apply
CMD [ "gunicorn", "--bind", ":8080", "app:server", "--workers", "1", "--threads", "2" ]
