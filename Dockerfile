# syntax=docker/dockerfile:1
FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PLAYWRIGHT_BROWSERS_PATH=/opt/playwright
WORKDIR /app

COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --timeout 60 --retries 8 -r requirements.txt
RUN PLAYWRIGHT_DOWNLOAD_CONNECTION_TIMEOUT=120000 python -m playwright install --with-deps --only-shell chromium \
    && useradd --create-home --uid 10001 agent

COPY app ./app
COPY output/output.json ./output/output.json
USER agent
EXPOSE 10000

CMD ["sh", "-c", "exec uvicorn app.web:app --host 0.0.0.0 --port ${PORT:-10000} --workers 1 --limit-concurrency 32 --timeout-keep-alive 5 --timeout-graceful-shutdown 15"]
