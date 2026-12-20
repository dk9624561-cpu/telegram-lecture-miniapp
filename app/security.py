from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections import defaultdict, deque
from typing import Any, Deque, Dict, Optional
from urllib.parse import parse_qsl, urlencode


class AuthError(ValueError):
    """Raised when Telegram initData or signed token validation fails."""


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def hash_ip(ip_address: str, secret: str) -> str:
    normalized = (ip_address or "unknown").strip()
    return hmac.new(secret.encode("utf-8"), normalized.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def verify_telegram_init_data(
    init_data: str,
    bot_token: str,
    max_age_seconds: int = 86400,
) -> Dict[str, Any]:
    """
    Validate Telegram Mini App `window.Telegram.WebApp.initData` strictly using
    Telegram's documented HMAC-SHA256 verification scheme:
      secret_key = HMAC_SHA256("WebAppData", bot_token)
      check_hash = HMAC_SHA256(secret_key, data_check_string)
    """
    if not init_data or not init_data.strip():
        raise AuthError("Missing Telegram initData")
    if not bot_token:
        raise AuthError("BOT_TOKEN is not configured on the server")

    pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=False)
    data: Dict[str, str] = {}
    for key, value in pairs:
        if key in data:
            raise AuthError("Duplicate parameter in initData")
        data[key] = value

    received_hash = data.pop("hash", None)
    if not received_hash:
        raise AuthError("Missing hash in initData")

    data_check_string = "\n".join(f"{k}={data[k]}" for k in sorted(data.keys()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected_hash, received_hash):
        raise AuthError("Invalid Telegram initData signature")

    auth_date_raw = data.get("auth_date")
    if not auth_date_raw or not auth_date_raw.isdigit():
        raise AuthError("Missing or invalid auth_date in initData")

    auth_date = int(auth_date_raw)
    now = int(time.time())
    if auth_date > now + 300:
        raise AuthError("initData auth_date is in the future")
    if now - auth_date > max_age_seconds:
        raise AuthError("Telegram session expired. Please reopen the Mini App.")

    user_raw = data.get("user")
    if not user_raw:
        raise AuthError("Missing user payload in initData")

    try:
        user = json.loads(user_raw)
    except json.JSONDecodeError as exc:
        raise AuthError("Malformed user JSON in initData") from exc

    if not isinstance(user, dict) or not isinstance(user.get("id"), int):
        raise AuthError("Invalid Telegram user object")

    return {
        "user": user,
        "auth_date": auth_date,
        "query_id": data.get("query_id"),
        "start_param": data.get("start_param"),
    }


def _sign_token(payload: Dict[str, Any], secret: str) -> str:
    payload_bytes = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    encoded_payload = _b64url_encode(payload_bytes)
    sig = hmac.new(secret.encode("utf-8"), encoded_payload.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded_payload}.{_b64url_encode(sig)}"


def _verify_token(token: str, secret: str, expected_typ: str) -> Dict[str, Any]:
    if not token or "." not in token:
        raise AuthError("Invalid token format")
    parts = token.split(".")
    if len(parts) != 2:
        raise AuthError("Malformed token")

    encoded_payload, encoded_sig = parts
    expected_sig = hmac.new(
        secret.encode("utf-8"),
        encoded_payload.encode("ascii"),
        hashlib.sha256,
    ).digest()
    expected_sig_b64 = _b64url_encode(expected_sig)

    if not hmac.compare_digest(expected_sig_b64, encoded_sig):
        raise AuthError("Invalid token signature")

    try:
        payload = json.loads(_b64url_decode(encoded_payload).decode("utf-8"))
    except Exception as exc:
        raise AuthError("Invalid token payload") from exc

    if not isinstance(payload, dict) or payload.get("typ") != expected_typ:
        raise AuthError("Wrong token type")

    exp = payload.get("exp")
    if not isinstance(exp, int) or int(time.time()) > exp:
        raise AuthError("Token expired")

    return payload


def create_session_token(
    user_id: int,
    session_id: str,
    is_admin: bool,
    secret: str,
    ttl_seconds: int,
) -> str:
    now = int(time.time())
    payload = {
        "typ": "sess",
        "uid": user_id,
        "sid": session_id,
        "adm": bool(is_admin),
        "iat": now,
        "exp": now + ttl_seconds,
    }
    return _sign_token(payload, secret)


def verify_session_token(token: str, secret: str) -> Dict[str, Any]:
    return _verify_token(token, secret, "sess")


def create_playback_token(
    user_id: int,
    session_id: str,
    lecture_id: int,
    ip_hash: str,
    secret: str,
    ttl_seconds: int,
) -> str:
    now = int(time.time())
    payload = {
        "typ": "play",
        "uid": user_id,
        "sid": session_id,
        "lid": lecture_id,
        "iph": ip_hash,
        "jti": secrets.token_hex(6),
        "iat": now,
        "exp": now + ttl_seconds,
    }
    return _sign_token(payload, secret)


def verify_playback_token(token: str, secret: str) -> Dict[str, Any]:
    return _verify_token(token, secret, "play")


def build_bunny_signed_embed_url(
    library_id: str,
    video_id: str,
    token_key: str,
    ttl_seconds: int = 180,
) -> str:
    """
    Build a Bunny Stream token-authenticated embed URL.
    Signature format: SHA256(token_security_key + video_id + expiration_timestamp)
    """
    expires = int(time.time()) + ttl_seconds
    raw = f"{token_key}{video_id}{expires}".encode("utf-8")
    token = hashlib.sha256(raw).hexdigest()
    query = urlencode(
        {
            "token": token,
            "expires": expires,
            "autoplay": "true",
            "preload": "true",
            "responsive": "true",
        }
    )
    return f"https://iframe.mediadelivery.net/embed/{library_id}/{video_id}?{query}"


class SlidingWindowRateLimiter:
    """Simple in-memory rate limiter to slow down scraping & link-abuse."""

    def __init__(self) -> None:
        self._events: Dict[str, Deque[float]] = defaultdict(deque)

    def allow(self, key: str, limit: int, window_seconds: int) -> bool:
        now = time.monotonic()
        bucket = self._events[key]
        cutoff = now - window_seconds
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= limit:
            return False
        bucket.append(now)
        return True
