FROM python:3.12-alpine@sha256:d09d15e60962ca365d1cd544a48773bac9d33f2fb1b00f2aa0deec78ade7dc31

COPY source/gateway/app/poc/companion.py /app/companion.py

# prepare.sh pre-creates lease directories owned by this configured UID/GID;
# the companion only writes inside those directories and its audit file.
USER 1000:1000
ENTRYPOINT ["python", "/app/companion.py"]
