ARG PYTHON_BASE_IMAGE=python@sha256:d09d15e60962ca365d1cd544a48773bac9d33f2fb1b00f2aa0deec78ade7dc31
FROM ${PYTHON_BASE_IMAGE}

# BuildKit uses SOURCE_DATE_EPOCH for the image config Created timestamp.  A
# fixed epoch is part of the package reproducibility contract; keep this ARG
# immediately after FROM so the build arg is consumed by the image stage.
ARG SOURCE_DATE_EPOCH=315532800

COPY source/gateway/app/poc/companion.py /app/companion.py

# prepare.sh pre-creates lease directories owned by this configured UID/GID;
# the companion only writes inside those directories and its audit file.
USER 1000:1000
ENTRYPOINT ["python", "/app/companion.py"]
