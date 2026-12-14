ARG BASE=python:3.14-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e
FROM ${BASE} AS dependencies
COPY demo/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: --target /packages -r /tmp/requirements.txt
FROM ${BASE}
WORKDIR /app
ENV PYTHONPATH=/packages:/app PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 IOT_MONITOR=1
COPY --from=dependencies /packages /packages
COPY src/medical_iot /app/medical_iot
COPY demo/probe.py /app/probe.py
USER 10001
