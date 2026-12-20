from __future__ import annotations

import time
from typing import Any, Dict, Optional, Tuple

import httpx


class TelegramAPIError(RuntimeError):
    """Raised when Telegram Bot API returns an error."""


class TelegramClient:
    def __init__(self, bot_token: str, cache_ttl_seconds: int = 120) -> None:
        self.bot_token = bot_token
        self.base_url = f"https://api.telegram.org/bot{bot_token}"
        self.cache_ttl_seconds = cache_ttl_seconds
        self._member_cache: Dict[Tuple[int, int], Tuple[float, bool, str]] = {}

    @property
    def configured(self) -> bool:
        return bool(self.bot_token and not self.bot_token.startswith("123456789:REPLACE"))

    async def call(self, method: str, payload: Dict[str, Any]) -> Any:
        if not self.configured:
            raise TelegramAPIError("BOT_TOKEN is not configured")
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(f"{self.base_url}/{method}", json=payload)
        data = resp.json()
        if not data.get("ok"):
            desc = data.get("description", "Telegram API error")
            raise TelegramAPIError(f"{method}: {desc}")
        return data.get("result")

    def invalidate_member_cache(self, chat_id: int, user_id: int) -> None:
        self._member_cache.pop((chat_id, user_id), None)

    async def is_channel_member(
        self,
        chat_id: int,
        user_id: int,
        force_refresh: bool = False,
    ) -> Tuple[bool, str]:
        cache_key = (chat_id, user_id)
        now = time.monotonic()
        if not force_refresh and cache_key in self._member_cache:
            expires, allowed, status = self._member_cache[cache_key]
            if now < expires:
                return allowed, status

        result = await self.call("getChatMember", {"chat_id": chat_id, "user_id": user_id})
        status = str(result.get("status", "left"))
        allowed = status in {"creator", "administrator", "member"}
        if status == "restricted" and result.get("is_member"):
            allowed = True
        self._member_cache[cache_key] = (now + self.cache_ttl_seconds, allowed, status)
        return allowed, status

    async def create_chat_invite_link(
        self,
        chat_id: int,
        name: str = "Lecture Access",
        member_limit: Optional[int] = 1,
        creates_join_request: bool = False,
        expire_seconds: Optional[int] = 86400,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "name": name[:32],
            "creates_join_request": bool(creates_join_request),
        }
        # Telegram does not allow member_limit when creates_join_request=True
        if not creates_join_request and member_limit:
            payload["member_limit"] = member_limit
        if expire_seconds and expire_seconds > 0:
            payload["expire_date"] = int(time.time()) + expire_seconds
        return await self.call("createChatInviteLink", payload)

    async def approve_join_request(self, chat_id: int, user_id: int) -> bool:
        result = await self.call(
            "approveChatJoinRequest",
            {"chat_id": chat_id, "user_id": user_id},
        )
        self.invalidate_member_cache(chat_id, user_id)
        return bool(result)

    async def decline_join_request(self, chat_id: int, user_id: int) -> bool:
        result = await self.call(
            "declineChatJoinRequest",
            {"chat_id": chat_id, "user_id": user_id},
        )
        self.invalidate_member_cache(chat_id, user_id)
        return bool(result)

    async def ban_member(self, chat_id: int, user_id: int, revoke_messages: bool = False) -> bool:
        result = await self.call(
            "banChatMember",
            {
                "chat_id": chat_id,
                "user_id": user_id,
                "revoke_messages": revoke_messages,
            },
        )
        self.invalidate_member_cache(chat_id, user_id)
        return bool(result)

    async def kick_member(self, chat_id: int, user_id: int) -> bool:
        """Ban then unban so an expired user leaves now but can rejoin after renewal."""
        await self.ban_member(chat_id, user_id)
        await self.call(
            "unbanChatMember",
            {"chat_id": chat_id, "user_id": user_id, "only_if_banned": True},
        )
        self.invalidate_member_cache(chat_id, user_id)
        return True

    async def copy_message_protected(
        self,
        to_chat_id: int,
        from_chat_id: int,
        message_id: int,
        caption: Optional[str] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "chat_id": to_chat_id,
            "from_chat_id": from_chat_id,
            "message_id": message_id,
            "protect_content": True,  # Disables forward/save/copy inside Telegram
        }
        if caption is not None:
            payload["caption"] = caption[:1024]
        return await self.call("copyMessage", payload)

    async def send_message(
        self,
        chat_id: int,
        text: str,
        reply_markup: Optional[Dict[str, Any]] = None,
        protect_content: bool = False,
        parse_mode: str = "HTML",
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "protect_content": protect_content,
            "disable_web_page_preview": True,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        return await self.call("sendMessage", payload)

    async def set_webhook(self, url: str, secret_token: Optional[str] = None) -> bool:
        payload: Dict[str, Any] = {
            "url": url,
            "allowed_updates": ["message", "chat_join_request", "chat_member"],
        }
        if secret_token:
            payload["secret_token"] = secret_token
        return bool(await self.call("setWebhook", payload))
