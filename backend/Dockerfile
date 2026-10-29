FROM python:3.12-slim

WORKDIR /workspace/backend

COPY backend/pyproject.toml ./
COPY backend/ldap-dependencies.lock ./
COPY backend/ldap-wheelhouse ./ldap-wheelhouse
COPY backend/app ./app
COPY backend/alembic.ini ./alembic.ini
COPY backend/alembic ./alembic
COPY backend/tests ./tests
COPY deploy/dev/docker-compose.yml /workspace/deploy/dev/docker-compose.yml

RUN apt-get update \
    && apt-get install --no-install-recommends -y ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --no-cache-dir --no-index --no-deps --require-hashes --find-links ./ldap-wheelhouse -r ldap-dependencies.lock \
    && python -m pip install --no-cache-dir '.[dev]'

ENTRYPOINT []
