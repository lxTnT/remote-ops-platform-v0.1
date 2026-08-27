FROM python:3.12-alpine

COPY source/gateway/app/poc/companion.py /app/companion.py

USER 0:0
ENTRYPOINT ["python", "/app/companion.py"]
