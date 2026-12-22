FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HF_HOME=/model-cache \
    USE_TF=0

WORKDIR /app
COPY . .

RUN python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --no-cache-dir ".[production]" \
    && useradd --create-home --uid 10001 app \
    && mkdir -p /model-cache \
    && chown -R app:app /app /model-cache

USER app
EXPOSE 8000

CMD ["uvicorn", "search_ui.production:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--proxy-headers"]
