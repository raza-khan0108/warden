# syntax=docker/dockerfile:1
FROM python:3.12-slim
WORKDIR /app

# Resilient to slow or flaky networks: long timeout, many retries, a persistent pip cache
# (BuildKit cache mount, survives between builds), and an overridable index (mirror/proxy):
#   docker compose build --build-arg PIP_INDEX_URL=https://mirror.example/simple backend
ARG PIP_INDEX_URL=https://pypi.org/simple
ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_DEFAULT_TIMEOUT=120 \
    PIP_RETRIES=10 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Requirements layer comes before the source copy so code edits never reinstall dependencies.
COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --retries 10 --timeout 120 -r requirements.txt

COPY . .
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
