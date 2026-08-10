FROM python:3.12-slim

ARG SOURCE_COMMIT=unknown
LABEL org.opencontainers.image.revision="$SOURCE_COMMIT" \
      com.remoteops.build.mode="online"

WORKDIR /workspace/backend

COPY backend/pyproject.toml ./
COPY backend/app ./app
COPY backend/alembic.ini ./alembic.ini
COPY backend/alembic ./alembic
COPY deploy/p2-003/scripts/app-entrypoint.sh /usr/local/bin/remote-ops-app-entrypoint
COPY deploy/p2-003/scripts/runtime-env.sh /usr/local/bin/remote-ops-runtime-env

RUN apt-get update \
    && apt-get install --no-install-recommends -y ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --no-cache-dir . \
    && chmod 0555 /usr/local/bin/remote-ops-app-entrypoint /usr/local/bin/remote-ops-runtime-env

ENTRYPOINT ["/usr/local/bin/remote-ops-app-entrypoint"]
