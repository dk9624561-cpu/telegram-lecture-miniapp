"""
Optional Telegram Bot Long-Polling runner for local testing (no HTTPS webhook needed).
Run alongside FastAPI server:
    python bot_polling.py
"""
from __future__ import annotations

import asyncio
import logging

import httpx

from app.bot_handlers import handle_telegram_update
from app.config import settings
from app.database import Database
from app.telegram_api import TelegramClient

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("miniapp.polling")


async def run_polling() -> None:
    if not settings.telegram_configured:
        raise SystemExit("BOT_TOKEN is not configured in .env. Please update .env first.")

    db = Database(settings.database_path)
    tg = TelegramClient(settings.bot_token, cache_ttl_seconds=settings.channel_cache_ttl_seconds)
    base_url = f"https://api.telegram.org/bot{settings.bot_token}"
    offset = 0

    logger.info("Starting Telegram long-polling bot...")
    async with httpx.AsyncClient(timeout=40.0) as client:
        # Remove any old webhook so polling works cleanly
        await client.post(f"{base_url}/deleteWebhook")
        while True:
            try:
                resp = await client.get(
                    f"{base_url}/getUpdates",
                    params={
                        "offset": offset,
                        "timeout": 25,
                        "allowed_updates": '["message","chat_join_request","chat_member","channel_post","edited_channel_post"]',
                    },
                )
                data = resp.json()
                if not data.get("ok"):
                    logger.warning("getUpdates error: %s", data)
                    await asyncio.sleep(3)
                    continue

                for upd in data.get("result", []):
                    offset = int(upd["update_id"]) + 1
                    try:
                        await handle_telegram_update(upd, settings, db, tg)
                    except Exception:
                        logger.exception("Failed handling update %s", upd.get("update_id"))
            except (httpx.HTTPError, asyncio.TimeoutError) as exc:
                logger.warning("Network hiccup during polling: %s", exc)
                await asyncio.sleep(2)


if __name__ == "__main__":
    asyncio.run(run_polling())
