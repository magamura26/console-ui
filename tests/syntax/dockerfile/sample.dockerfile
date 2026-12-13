# syntax=docker/dockerfile:1.4
# Multi-stage build for a small web service
ARG BASE_TAG=3.12-slim
ARG UID=1000 GID=1000

FROM --platform=linux/amd64 python:${BASE_TAG} AS builder
LABEL maintainer="dev@example.com" \
      org.opencontainers.image.version=1.2.3
ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    APP_HOME=/srv/app
WORKDIR $APP_HOME
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && \
    # a comment inside a continued instruction
    apt-get clean; \
    echo "built in $APP_HOME" > /tmp/stamp ; echo 'single $quoted' | cat
COPY --chown=${UID}:${GID} . .

from alpine:3.19
run echo "lower case instructions" "unterminated string
EXPOSE 8080/tcp 9090
ONBUILD RUN echo "child build"
USER nobody
VOLUME ["/data", "/logs"]
HEALTHCHECK --interval=30s --timeout=3s \
  CMD curl -f http://localhost:8080/health || exit 1
COPY --from=builder /srv/app /srv/app
ENV GREETING="hello \"world\"" NAME=demo
ENTRYPOINT ["python", "-m", "app"]
CMD ["--port", "8080"]
SHELL ["/bin/bash", "-c"]
STOPSIGNAL SIGTERM
