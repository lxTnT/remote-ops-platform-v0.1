FROM python:3.12-slim

ARG SOURCE_COMMIT=unknown
LABEL org.opencontainers.image.revision="$SOURCE_COMMIT" \
      com.remoteops.build.mode="online"

WORKDIR /workspace/backend

COPY backend/pyproject.toml ./
COPY backend/ldap-dependencies.lock ./
COPY backend/ldap-wheelhouse ./ldap-wheelhouse
COPY backend/app ./app
COPY backend/alembic.ini ./alembic.ini
COPY backend/alembic ./alembic
COPY deploy/p2-003/scripts/app-entrypoint.sh /usr/local/bin/remote-ops-app-entrypoint
COPY deploy/p2-003/scripts/runtime-env.sh /usr/local/bin/remote-ops-runtime-env
COPY deploy/p2-003/scripts/fe012-21-contract-preflight.sh /usr/local/bin/fe012-21-contract-preflight

RUN apt-get update \
    && apt-get install --no-install-recommends -y ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --no-cache-dir --no-index --no-deps --require-hashes --find-links ./ldap-wheelhouse -r ldap-dependencies.lock \
    && python -m pip install --no-cache-dir . \
    && chmod 0555 /usr/local/bin/remote-ops-app-entrypoint /usr/local/bin/remote-ops-runtime-env /usr/local/bin/fe012-21-contract-preflight

ENTRYPOINT ["/usr/local/bin/remote-ops-app-entrypoint"]
