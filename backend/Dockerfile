FROM python:3.12-slim

WORKDIR /workspace/backend

COPY backend/pyproject.toml ./
COPY backend/app ./app
COPY backend/alembic.ini ./alembic.ini
COPY backend/alembic ./alembic
COPY backend/tests ./tests
COPY deploy/dev/docker-compose.yml /workspace/deploy/dev/docker-compose.yml

RUN python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --no-cache-dir '.[dev]'

ENTRYPOINT []
