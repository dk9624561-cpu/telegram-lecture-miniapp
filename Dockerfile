FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000 \
    BOT_USERNAME=Dhiraj_67_bot \
    ADMIN_IDS=8711649755 \
    STORAGE_CHANNEL_ID=-1005786052428 \
    TELEGRAM_API_ID=38231062 \
    ACCESS_MODE=hybrid \
    INIT_DATA_MAX_AGE_SECONDS=86400 \
    SESSION_TTL_SECONDS=43200 \
    PLAYBACK_TOKEN_TTL_SECONDS=1800 \
    CHANNEL_CACHE_TTL_SECONDS=120 \
    STRICT_IP_BINDING=false \
    ENFORCE_SINGLE_SESSION=true \
    DATABASE_PATH=data/miniapp.db \
    DEMO_MODE=false

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY frontend ./frontend
COPY bot_polling.py .

RUN mkdir -p /app/data/stream_cache

EXPOSE 8000

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
