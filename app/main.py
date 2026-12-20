from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin, urlparse

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .bot_handlers import handle_telegram_update
from .config import BASE_DIR, settings
from .database import Database
from .mtproto_streamer import MTProtoStreamer, MTProtoStreamError, parse_range_header
from .security import (
    AuthError,
    SlidingWindowRateLimiter,
    build_bunny_signed_embed_url,
    create_playback_token,
    create_session_token,
    hash_ip,
    verify_playback_token,
    verify_session_token,
    verify_telegram_init_data,
)
from .telegram_api import TelegramAPIError, TelegramClient

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("miniapp")

DEMO_USER_ID = 999000111
FRONTEND_DIR = BASE_DIR / "frontend"

db = Database(settings.database_path)
if settings.demo_mode:
    db.seed_demo_data(DEMO_USER_ID)

tg = TelegramClient(settings.bot_token, cache_ttl_seconds=settings.channel_cache_ttl_seconds)
mtproto = MTProtoStreamer(
    api_id=settings.telegram_api_id,
    api_hash=settings.telegram_api_hash,
    bot_token=settings.bot_token,
    session_path=settings.mtproto_session_path,
)
limiter = SlidingWindowRateLimiter()

app = FastAPI(title="ShieldLearn — Anti-Piracy Telegram Lecture Mini App", version="1.0.0")


@app.on_event("shutdown")
async def _shutdown_mtproto() -> None:
    await mtproto.close()


# ---------------- Security Headers Middleware ----------------


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-XSS-Protection", "1; mode=block")
    # Allow Telegram WebApp framing + Bunny Stream iframe inside player
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self' https://telegram.org https://*.telegram.org https://cdn.jsdelivr.net; "
        "script-src 'self' 'unsafe-inline' https://telegram.org https://cdn.jsdelivr.net; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com data:; "
        "img-src 'self' data: https:; "
        "media-src 'self' blob: data:; "
        "connect-src 'self' https:; "
        "frame-src 'self' blob: https://iframe.mediadelivery.net; "
        "frame-ancestors 'self' https://web.telegram.org https://webk.telegram.org https://webz.telegram.org https://*.telegram.org;",
    )
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
        response.headers["Pragma"] = "no-cache"
    return response


# ---------------- Helpers ----------------


def get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _is_admin(user_id: int) -> bool:
    if user_id in settings.admin_ids:
        return True
    # Only in local DEMO_MODE allow demo user to preview admin panel
    if settings.demo_mode and user_id == DEMO_USER_ID:
        return True
    return False


def _sign_proxy_part(
    target_url: str,
    user_id: int,
    session_id: str,
    lecture_id: int,
    exp: int,
) -> str:
    payload = {
        "u": target_url,
        "uid": user_id,
        "sid": session_id,
        "lid": lecture_id,
        "exp": exp,
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    sig = hmac.new(settings.app_secret.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).rstrip(b"=").decode("ascii")
    return f"{b64}.{sig_b64}"


def _verify_proxy_part(part_token: str) -> Dict[str, Any]:
    if "." not in part_token:
        raise AuthError("Invalid part token")
    b64, sig_b64 = part_token.split(".", 1)
    expected = hmac.new(settings.app_secret.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).digest()
    expected_b64 = base64.urlsafe_b64encode(expected).rstrip(b"=").decode("ascii")
    if not hmac.compare_digest(expected_b64, sig_b64):
        raise AuthError("Invalid part signature")
    pad = "=" * (-len(b64) % 4)
    payload = json.loads(base64.urlsafe_b64decode(b64 + pad).decode("utf-8"))
    if int(time.time()) > int(payload.get("exp", 0)):
        raise AuthError("Part token expired")
    return payload


def _rewrite_hls_playlist(
    playlist_text: str,
    base_url: str,
    playback_token: str,
    user_id: int,
    session_id: str,
    lecture_id: int,
    exp: int,
) -> str:
    """Rewrite every segment, sub-playlist, and key URI inside an M3U8 to signed proxy URLs."""
    uri_attr_pattern = re.compile(r'URI="([^"]+)"')

    def wrap(raw_uri: str) -> str:
        resolved = urljoin(base_url, raw_uri.strip())
        part_tok = _sign_proxy_part(resolved, user_id, session_id, lecture_id, exp)
        return f"/api/stream/{playback_token}/part?p={part_tok}"

    out_lines: List[str] = []
    for line in playlist_text.splitlines():
        stripped = line.strip()
        if not stripped:
            out_lines.append(line)
        elif stripped.startswith("#"):
            # Rewrite URI="..." attributes inside #EXT-X-KEY, #EXT-X-MEDIA, #EXT-X-MAP
            new_line = uri_attr_pattern.sub(lambda m: f'URI="{wrap(m.group(1))}"', line)
            out_lines.append(new_line)
        else:
            out_lines.append(wrap(stripped))
    return "\n".join(out_lines) + "\n"


def _is_safe_http_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


async def check_channel_status(user_id: int) -> Dict[str, Any]:
    if not settings.required_channel_id:
        return {"configured": False, "is_member": False, "status": "not_configured"}
    if not tg.configured:
        return {"configured": True, "is_member": False, "status": "bot_not_configured"}
    try:
        allowed, status = await tg.is_channel_member(settings.required_channel_id, user_id)
        return {"configured": True, "is_member": allowed, "status": status}
    except TelegramAPIError as exc:
        logger.warning("getChatMember failed for %s: %s", user_id, exc)
        return {"configured": True, "is_member": False, "status": "check_failed"}


async def user_can_access_course(user_id: int, course: Dict[str, Any]) -> Dict[str, Any]:
    if _is_admin(user_id):
        return {"allowed": True, "reason": "admin"}

    has_db = db.has_active_enrollment(user_id, int(course["id"]))
    mode = settings.access_mode

    if not course.get("requires_channel", 1):
        if has_db or mode == "channel":
            return {"allowed": True, "reason": "enrolled" if has_db else "open_course"}
        return {"allowed": has_db, "reason": "enrolled" if has_db else "enrollment_required"}

    if mode == "db":
        return {"allowed": has_db, "reason": "enrolled" if has_db else "enrollment_required"}

    ch = await check_channel_status(user_id)
    in_channel = bool(ch["is_member"])

    if mode == "channel":
        return {"allowed": in_channel, "reason": "channel_member" if in_channel else "channel_required"}

    # hybrid (default): either active DB enrollment OR channel membership unlocks the course
    if has_db:
        return {"allowed": True, "reason": "enrolled"}
    if in_channel:
        return {"allowed": True, "reason": "channel_member"}
    return {"allowed": False, "reason": "access_required"}


async def get_current_session(
    request: Request,
    authorization: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    token: Optional[str] = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required")

    try:
        payload = verify_session_token(token, settings.app_secret)
    except AuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    user_id = int(payload["uid"])
    session_id = str(payload["sid"])
    user = db.get_user(user_id)
    if not user:
        raise HTTPException(status_code=401, detail="User session not found")

    if user.get("is_banned"):
        raise HTTPException(status_code=403, detail="Account banned due to security policy violation")

    if settings.enforce_single_session and user.get("active_session_id") != session_id:
        db.log_event(
            user_id,
            "session_mismatch",
            ip_addr=get_client_ip(request),
            user_agent=request.headers.get("user-agent", ""),
            details={"reason": "logged_in_on_another_device"},
        )
        raise HTTPException(
            status_code=401,
            detail="Logged in from another device/session. Account sharing is blocked.",
        )

    return {
        "user": user,
        "user_id": user_id,
        "session_id": session_id,
        "is_admin": _is_admin(user_id),
        "ip": get_client_ip(request),
        "ua": request.headers.get("user-agent", ""),
    }


def require_admin(session: Dict[str, Any] = Depends(get_current_session)) -> Dict[str, Any]:
    if not session["is_admin"]:
        raise HTTPException(status_code=403, detail="Admin access required")
    return session


# ---------------- Request Models ----------------


class TelegramAuthRequest(BaseModel):
    init_data: str = Field(..., min_length=1)


class ProgressRequest(BaseModel):
    position_seconds: int = Field(ge=0, default=0)
    duration_seconds: int = Field(ge=0, default=0)
    completed: bool = False


class SecurityEventRequest(BaseModel):
    event: str = Field(..., max_length=64)
    lecture_id: Optional[int] = None
    details: Dict[str, Any] = Field(default_factory=dict)


class CourseCreateRequest(BaseModel):
    title: str = Field(..., min_length=2, max_length=120)
    description: str = Field(default="", max_length=500)
    subject_tag: str = Field(default="General", max_length=40)
    badge: str = Field(default="", max_length=24)
    requires_channel: bool = True
    sort_order: int = 0


class LectureCreateRequest(BaseModel):
    course_id: int
    chapter: str = Field(default="Module 1", max_length=100)
    title: str = Field(..., min_length=2, max_length=160)
    description: str = Field(default="", max_length=500)
    kind: str = Field(..., pattern="^(video|pdf)$")
    source_type: str = Field(
        ...,
        pattern="^(hls_url|mp4_url|bunny_stream|telegram_message|pdf_url|pdf_telegram)$",
    )
    source_ref: str = Field(..., min_length=1, max_length=1000)
    duration_seconds: int = Field(ge=0, default=0)
    is_free_preview: bool = False
    sort_order: int = 0


class EnrollmentRequest(BaseModel):
    user_id: int
    course_id: int
    days_valid: Optional[int] = Field(default=30, ge=1, le=3650)
    note: str = Field(default="", max_length=200)


class BanRequest(BaseModel):
    reason: str = Field(default="Piracy / link sharing detected", max_length=240)
    ban_in_channel: bool = True


class InviteLinkRequest(BaseModel):
    course_id: Optional[int] = None
    intended_user_id: Optional[int] = None
    creates_join_request: bool = True
    member_limit: int = Field(default=1, ge=1, le=100)
    expire_hours: int = Field(default=24, ge=1, le=720)


# ---------------- Public Config & Auth ----------------


@app.get("/api/config")
async def public_config():
    return {
        "app_name": "ShieldLearn",
        "demo_mode": settings.demo_mode,
        "access_mode": settings.access_mode,
        "telegram_configured": settings.telegram_configured,
        "mtproto_streaming": mtproto.configured,
        "channel_configured": bool(settings.required_channel_id),
        "bot_username": settings.bot_username,
        "playback_ttl_seconds": settings.playback_token_ttl_seconds,
        "enforce_single_session": settings.enforce_single_session,
    }


@app.post("/api/auth/telegram")
async def auth_telegram(body: TelegramAuthRequest, request: Request):
    ip = get_client_ip(request)
    ua = request.headers.get("user-agent", "")
    if not limiter.allow(f"auth:{ip}", limit=20, window_seconds=60):
        raise HTTPException(status_code=429, detail="Too many login attempts. Please wait.")

    try:
        verified = verify_telegram_init_data(
            body.init_data,
            settings.bot_token,
            max_age_seconds=settings.init_data_max_age_seconds,
        )
    except AuthError as exc:
        db.log_event(None, "auth_failed", ip_addr=ip, user_agent=ua, details={"error": str(exc)})
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    tg_user = verified["user"]
    user_id = int(tg_user["id"])
    existing = db.get_user(user_id)
    if existing and existing.get("is_banned"):
        db.log_event(user_id, "auth_failed", ip_addr=ip, user_agent=ua, details={"error": "banned"})
        raise HTTPException(status_code=403, detail="Aapka account ban kar diya gaya hai.")

    ip_h = hash_ip(ip, settings.app_secret)
    user_row = db.upsert_user_session(
        user_id=user_id,
        username=str(tg_user.get("username", "")),
        first_name=str(tg_user.get("first_name", "")),
        last_name=str(tg_user.get("last_name", "")),
        ip_hash=ip_h,
    )
    is_admin = _is_admin(user_id)
    token = create_session_token(
        user_id=user_id,
        session_id=user_row["active_session_id"],
        is_admin=is_admin,
        secret=settings.app_secret,
        ttl_seconds=settings.session_ttl_seconds,
    )
    db.log_event(user_id, "login_telegram", ip_addr=ip, user_agent=ua)
    return {
        "token": token,
        "user": {
            "user_id": user_id,
            "username": user_row["username"],
            "first_name": user_row["first_name"],
            "last_name": user_row["last_name"],
            "is_admin": is_admin,
            "demo": False,
        },
    }


@app.post("/api/auth/demo")
async def auth_demo(request: Request):
    """Local browser testing endpoint — strictly disabled when DEMO_MODE=false."""
    if not settings.demo_mode:
        raise HTTPException(status_code=404, detail="Not found")

    ip = get_client_ip(request)
    ua = request.headers.get("user-agent", "")
    ip_h = hash_ip(ip, settings.app_secret)
    user_row = db.upsert_user_session(
        user_id=DEMO_USER_ID,
        username="demo_student",
        first_name="Demo",
        last_name="Student",
        ip_hash=ip_h,
    )
    token = create_session_token(
        user_id=DEMO_USER_ID,
        session_id=user_row["active_session_id"],
        is_admin=True,
        secret=settings.app_secret,
        ttl_seconds=settings.session_ttl_seconds,
    )
    db.log_event(DEMO_USER_ID, "login_demo", ip_addr=ip, user_agent=ua)
    return {
        "token": token,
        "user": {
            "user_id": DEMO_USER_ID,
            "username": "demo_student",
            "first_name": "Demo",
            "last_name": "Student",
            "is_admin": True,
            "demo": True,
        },
    }


# ---------------- Student Endpoints ----------------


@app.get("/api/me")
async def get_me(session: Dict[str, Any] = Depends(get_current_session)):
    uid = session["user_id"]
    ch = await check_channel_status(uid)
    enrollments = db.list_user_enrollments(uid)
    return {
        "user_id": uid,
        "username": session["user"]["username"],
        "first_name": session["user"]["first_name"],
        "last_name": session["user"]["last_name"],
        "is_admin": session["is_admin"],
        "channel": ch,
        "enrollments": enrollments,
        "security": {
            "single_session": settings.enforce_single_session,
            "strict_ip_binding": settings.strict_ip_binding,
            "playback_ttl_seconds": settings.playback_token_ttl_seconds,
        },
    }


@app.get("/api/courses")
async def list_courses(session: Dict[str, Any] = Depends(get_current_session)):
    uid = session["user_id"]
    courses = db.list_courses(active_only=True)
    result: List[Dict[str, Any]] = []
    for c in courses:
        access = await user_can_access_course(uid, c)
        item = dict(c)
        item["has_access"] = access["allowed"]
        item["access_reason"] = access["reason"]
        result.append(item)
    return {"courses": result}


@app.get("/api/courses/{course_id}")
async def get_course_detail(course_id: int, session: Dict[str, Any] = Depends(get_current_session)):
    course = db.get_course(course_id)
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")

    uid = session["user_id"]
    access = await user_can_access_course(uid, course)
    lectures = db.list_lectures_for_course(course_id, user_id=uid, include_source=False)

    for lec in lectures:
        lec["locked"] = not (access["allowed"] or lec.get("is_free_preview"))

    return {
        "course": course,
        "has_access": access["allowed"],
        "access_reason": access["reason"],
        "lectures": lectures,
    }


@app.post("/api/lectures/{lecture_id}/access")
async def request_lecture_access(
    lecture_id: int,
    request: Request,
    session: Dict[str, Any] = Depends(get_current_session),
):
    uid = session["user_id"]
    ip = session["ip"]
    ua = session["ua"]

    if not limiter.allow(f"play:{uid}", limit=25, window_seconds=60):
        db.log_event(uid, "rate_limited", lecture_id=lecture_id, ip_addr=ip, user_agent=ua)
        raise HTTPException(status_code=429, detail="Bahut jaldi-jaldi lectures request kiye gaye. Thoda wait karein.")

    lecture = db.get_lecture(lecture_id)
    if not lecture:
        raise HTTPException(status_code=404, detail="Lecture not found")

    course = db.get_course(int(lecture["course_id"]))
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")

    access = await user_can_access_course(uid, course)
    if not access["allowed"] and not lecture.get("is_free_preview"):
        db.log_event(uid, "access_denied", lecture_id=lecture_id, ip_addr=ip, user_agent=ua)
        raise HTTPException(status_code=403, detail="Is lecture ke liye active batch enrollment ya channel membership zaroori hai.")

    source_type = lecture["source_type"]
    source_ref = lecture["source_ref"].strip()
    watermark_text = f"ID:{uid}  @{session['user']['username'] or 'student'}"

    # Option A: Telegram Private Storage Channel
    # Prefer direct in-app byte-range streaming via MTProto (supports up to 2 GB right inside the player!)
    if source_type in {"telegram_message", "pdf_telegram"}:
        if not settings.storage_channel_id or not tg.configured:
            raise HTTPException(
                status_code=503,
                detail="STORAGE_CHANNEL_ID ya BOT_TOKEN configure nahi hai.",
            )
        try:
            msg_id = int(source_ref)
        except ValueError as exc:
            raise HTTPException(status_code=500, detail="Invalid Telegram message_id in lecture config") from exc

        if mtproto.configured:
            ip_h = hash_ip(ip, settings.app_secret)
            playback_token = create_playback_token(
                user_id=uid,
                session_id=session["session_id"],
                lecture_id=lecture_id,
                ip_hash=ip_h,
                secret=settings.app_secret,
                ttl_seconds=settings.playback_token_ttl_seconds,
            )
            db.log_event(
                uid,
                "lecture_play",
                lecture_id=lecture_id,
                ip_addr=ip,
                user_agent=ua,
                details={"source_type": source_type, "via": "mtproto"},
            )
            return {
                "mode": "pdf_url" if source_type == "pdf_telegram" else "mp4_url",
                "stream_url": f"/api/stream/{playback_token}",
                "expires_in": settings.playback_token_ttl_seconds,
                "lecture": {
                    "id": lecture["id"],
                    "title": lecture["title"],
                    "description": lecture["description"],
                    "kind": lecture["kind"],
                    "duration_seconds": lecture["duration_seconds"],
                },
                "watermark": watermark_text,
            }

        # Fallback if MTProto credentials are not set: protected copyMessage to Telegram chat
        caption = (
            f"📚 <b>{lecture['title']}</b>\n"
            f"🔒 Protected copy for ID <code>{uid}</code> — Forwarding/Saving disabled."
        )
        try:
            await tg.copy_message_protected(
                to_chat_id=uid,
                from_chat_id=settings.storage_channel_id,
                message_id=msg_id,
                caption=caption,
            )
        except TelegramAPIError as exc:
            raise HTTPException(status_code=502, detail=f"Telegram delivery failed: {exc}") from exc

        db.log_event(
            uid,
            "lecture_sent_tg",
            lecture_id=lecture_id,
            ip_addr=ip,
            user_agent=ua,
            details={"source_type": source_type},
        )
        return {
            "mode": "telegram_sent",
            "message": "Protected lecture/PDF aapke Telegram Bot chat me bhej diya gaya hai (forward/save disabled).",
            "lecture": {"id": lecture["id"], "title": lecture["title"], "kind": lecture["kind"]},
            "watermark": watermark_text,
        }

    # Option B: Bunny Stream Token-Authenticated Embed
    if source_type == "bunny_stream":
        if not settings.bunny_stream_library_id or not settings.bunny_stream_token_key:
            raise HTTPException(
                status_code=503,
                detail="BUNNY_STREAM_LIBRARY_ID / BUNNY_STREAM_TOKEN_KEY configure nahi hain.",
            )
        embed_url = build_bunny_signed_embed_url(
            library_id=settings.bunny_stream_library_id,
            video_id=source_ref,
            token_key=settings.bunny_stream_token_key,
            ttl_seconds=settings.playback_token_ttl_seconds,
        )
        db.log_event(
            uid,
            "lecture_play",
            lecture_id=lecture_id,
            ip_addr=ip,
            user_agent=ua,
            details={"source_type": source_type},
        )
        return {
            "mode": "bunny_embed",
            "embed_url": embed_url,
            "expires_in": settings.playback_token_ttl_seconds,
            "lecture": {
                "id": lecture["id"],
                "title": lecture["title"],
                "description": lecture["description"],
                "kind": lecture["kind"],
            },
            "watermark": watermark_text,
        }

    # Option C: Backend-Proxied Signed Stream (HLS / MP4 / PDF) — Zero Raw URL Exposure
    if not _is_safe_http_url(source_ref):
        raise HTTPException(status_code=500, detail="Lecture media URL is invalid")

    ip_h = hash_ip(ip, settings.app_secret)
    playback_token = create_playback_token(
        user_id=uid,
        session_id=session["session_id"],
        lecture_id=lecture_id,
        ip_hash=ip_h,
        secret=settings.app_secret,
        ttl_seconds=settings.playback_token_ttl_seconds,
    )
    db.log_event(
        uid,
        "lecture_play",
        lecture_id=lecture_id,
        ip_addr=ip,
        user_agent=ua,
        details={"source_type": source_type},
    )
    return {
        "mode": source_type,  # hls_url | mp4_url | pdf_url
        "stream_url": f"/api/stream/{playback_token}",
        "expires_in": settings.playback_token_ttl_seconds,
        "lecture": {
            "id": lecture["id"],
            "title": lecture["title"],
            "description": lecture["description"],
            "kind": lecture["kind"],
            "duration_seconds": lecture["duration_seconds"],
        },
        "watermark": watermark_text,
    }


def _validate_stream_access(token: str, request: Request) -> Dict[str, Any]:
    try:
        payload = verify_playback_token(token, settings.app_secret)
    except AuthError as exc:
        raise HTTPException(status_code=403, detail=f"Playback link invalid or expired: {exc}") from exc

    uid = int(payload["uid"])
    sid = str(payload["sid"])
    ip = get_client_ip(request)
    ua = request.headers.get("user-agent", "")
    user = db.get_user(uid)
    if not user or user.get("is_banned"):
        raise HTTPException(status_code=403, detail="Access revoked")

    if settings.enforce_single_session and user.get("active_session_id") != sid:
        db.log_event(uid, "session_mismatch", lecture_id=int(payload["lid"]), ip_addr=ip, user_agent=ua)
        raise HTTPException(status_code=403, detail="Playback stopped: session replaced by another device")

    if settings.strict_ip_binding:
        current_ip_h = hash_ip(ip, settings.app_secret)
        if not hmac.compare_digest(current_ip_h, str(payload.get("iph", ""))):
            db.log_event(uid, "ip_mismatch", lecture_id=int(payload["lid"]), ip_addr=ip, user_agent=ua)
            raise HTTPException(status_code=403, detail="IP mismatch detected. Link sharing is blocked.")

    return payload


async def _proxy_remote_stream(
    target_url: str,
    request: Request,
    token: str,
    payload: Dict[str, Any],
    force_hls_rewrite: bool = False,
):
    if not _is_safe_http_url(target_url):
        raise HTTPException(status_code=400, detail="Unsupported upstream URL")

    upstream_headers: Dict[str, str] = {}
    range_header = request.headers.get("range")
    if range_header:
        upstream_headers["Range"] = range_header

    is_m3u8 = force_hls_rewrite or urlparse(target_url).path.lower().endswith(".m3u8")
    if is_m3u8:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            resp = await client.get(target_url, headers=upstream_headers)
        if resp.status_code >= 400:
            raise HTTPException(status_code=502, detail="Upstream media server error")
        rewritten = _rewrite_hls_playlist(
            playlist_text=resp.text,
            base_url=str(resp.url),
            playback_token=token,
            user_id=int(payload["uid"]),
            session_id=str(payload["sid"]),
            lecture_id=int(payload["lid"]),
            exp=int(payload["exp"]),
        )
        return Response(
            content=rewritten,
            media_type="application/vnd.apple.mpegurl",
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate, private",
                "Pragma": "no-cache",
                "X-Content-Type-Options": "nosniff",
            },
        )

    client = httpx.AsyncClient(timeout=60.0, follow_redirects=True)
    req = client.build_request("GET", target_url, headers=upstream_headers)
    upstream_resp = await client.send(req, stream=True)
    if upstream_resp.status_code >= 400:
        await upstream_resp.aclose()
        await client.aclose()
        raise HTTPException(status_code=502, detail="Upstream media fetch failed")

    ct = upstream_resp.headers.get("content-type", "application/octet-stream")
    if "mpegurl" in ct.lower():
        raw_bytes = await upstream_resp.aread()
        await upstream_resp.aclose()
        await client.aclose()
        rewritten = _rewrite_hls_playlist(
            playlist_text=raw_bytes.decode("utf-8", errors="replace"),
            base_url=str(upstream_resp.url),
            playback_token=token,
            user_id=int(payload["uid"]),
            session_id=str(payload["sid"]),
            lecture_id=int(payload["lid"]),
            exp=int(payload["exp"]),
        )
        return Response(
            content=rewritten,
            media_type="application/vnd.apple.mpegurl",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate, private"},
        )

    resp_headers: Dict[str, str] = {
        "Cache-Control": "no-store, no-cache, must-revalidate, private",
        "Pragma": "no-cache",
        "Content-Disposition": "inline",
        "X-Content-Type-Options": "nosniff",
    }
    for h in ("content-length", "content-range", "accept-ranges"):
        if h in upstream_resp.headers:
            resp_headers[h.title()] = upstream_resp.headers[h]

    async def body_iter():
        try:
            async for chunk in upstream_resp.aiter_bytes(chunk_size=65536):
                yield chunk
        finally:
            await upstream_resp.aclose()
            await client.aclose()

    return StreamingResponse(
        body_iter(),
        status_code=upstream_resp.status_code,
        media_type=ct,
        headers=resp_headers,
    )


@app.get("/api/stream/{token}")
async def stream_lecture(token: str, request: Request):
    payload = _validate_stream_access(token, request)
    lecture = db.get_lecture(int(payload["lid"]))
    if not lecture:
        raise HTTPException(status_code=404, detail="Lecture not found")

    if lecture["source_type"] in {"telegram_message", "pdf_telegram"}:
        if not mtproto.configured or not settings.storage_channel_id:
            raise HTTPException(status_code=503, detail="MTProto streaming is not configured")
        try:
            msg_id = int(str(lecture["source_ref"]).strip())
        except ValueError as exc:
            raise HTTPException(status_code=500, detail="Invalid Telegram message_id") from exc

        try:
            meta = await mtproto.get_media_meta(settings.storage_channel_id, msg_id)
        except MTProtoStreamError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("MTProto get_media_meta failed")
            raise HTTPException(status_code=502, detail="Could not fetch media from Telegram channel") from exc

        total_size = int(meta["size"])
        try:
            start, end, is_partial = parse_range_header(request.headers.get("range"), total_size)
        except ValueError as exc:
            raise HTTPException(
                status_code=416,
                detail=str(exc),
                headers={"Content-Range": f"bytes */{total_size}"},
            ) from exc

        content_length = end - start + 1
        media_type = meta["mime_type"] or ("application/pdf" if lecture["kind"] == "pdf" else "video/mp4")
        if lecture["kind"] == "video" and not media_type.startswith("video/"):
            media_type = "video/mp4"

        resp_headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(content_length),
            "Content-Disposition": "inline",
            "Cache-Control": "no-store, no-cache, must-revalidate, private",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
        }
        status_code = 200
        if is_partial:
            status_code = 206
            resp_headers["Content-Range"] = f"bytes {start}-{end}/{total_size}"

        return StreamingResponse(
            mtproto.iter_range(settings.storage_channel_id, msg_id, start, end),
            status_code=status_code,
            media_type=media_type,
            headers=resp_headers,
        )

    return await _proxy_remote_stream(
        target_url=lecture["source_ref"],
        request=request,
        token=token,
        payload=payload,
        force_hls_rewrite=lecture["source_type"] == "hls_url",
    )


@app.get("/api/stream/{token}/part")
async def stream_lecture_part(token: str, p: str, request: Request):
    payload = _validate_stream_access(token, request)
    try:
        part = _verify_proxy_part(p)
    except AuthError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    if int(part["uid"]) != int(payload["uid"]) or int(part["lid"]) != int(payload["lid"]):
        raise HTTPException(status_code=403, detail="Mismatched playback part token")

    return await _proxy_remote_stream(
        target_url=str(part["u"]),
        request=request,
        token=token,
        payload=payload,
    )


@app.post("/api/lectures/{lecture_id}/progress")
async def update_progress(
    lecture_id: int,
    body: ProgressRequest,
    session: Dict[str, Any] = Depends(get_current_session),
):
    if not db.get_lecture(lecture_id):
        raise HTTPException(status_code=404, detail="Lecture not found")
    db.save_progress(
        user_id=session["user_id"],
        lecture_id=lecture_id,
        position_seconds=body.position_seconds,
        duration_seconds=body.duration_seconds,
        completed=body.completed,
    )
    return {"ok": True}


@app.post("/api/security/event")
async def report_security_event(
    body: SecurityEventRequest,
    session: Dict[str, Any] = Depends(get_current_session),
):
    uid = session["user_id"]
    if not limiter.allow(f"sec:{uid}", limit=30, window_seconds=60):
        return {"ok": True, "throttled": True}
    db.log_event(
        uid,
        "security_alert",
        lecture_id=body.lecture_id,
        ip_addr=session["ip"],
        user_agent=session["ua"],
        details={"event": body.event, **body.details},
    )
    return {"ok": True}


# ---------------- Admin Endpoints ----------------


@app.get("/api/admin/stats")
async def admin_stats(_: Dict[str, Any] = Depends(require_admin)):
    return db.get_stats()


@app.get("/api/admin/courses")
async def admin_list_courses(_: Dict[str, Any] = Depends(require_admin)):
    courses = db.list_courses(active_only=False)
    for c in courses:
        c["lectures"] = db.list_lectures_for_course(int(c["id"]), include_source=True)
    return {"courses": courses}


@app.post("/api/admin/courses")
async def admin_create_course(body: CourseCreateRequest, session: Dict[str, Any] = Depends(require_admin)):
    course = db.create_course(
        title=body.title.strip(),
        description=body.description.strip(),
        subject_tag=body.subject_tag.strip(),
        badge=body.badge.strip(),
        requires_channel=body.requires_channel,
        sort_order=body.sort_order,
    )
    db.log_event(session["user_id"], "course_created", details={"course_id": course["id"], "title": course["title"]})
    return {"course": course}


@app.delete("/api/admin/courses/{course_id}")
async def admin_delete_course(course_id: int, session: Dict[str, Any] = Depends(require_admin)):
    ok = db.delete_course(course_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Course not found")
    db.log_event(session["user_id"], "course_deleted", details={"course_id": course_id})
    return {"ok": True}


@app.post("/api/admin/lectures")
async def admin_create_lecture(body: LectureCreateRequest, session: Dict[str, Any] = Depends(require_admin)):
    if not db.get_course(body.course_id):
        raise HTTPException(status_code=404, detail="Course not found")
    if body.source_type in {"hls_url", "mp4_url", "pdf_url"} and not _is_safe_http_url(body.source_ref):
        raise HTTPException(status_code=400, detail="Valid http/https URL required for this source_type")
    if body.source_type in {"telegram_message", "pdf_telegram"} and not body.source_ref.strip().isdigit():
        raise HTTPException(status_code=400, detail="Numeric Telegram message_id required for telegram storage source")
    lecture = db.create_lecture(
        course_id=body.course_id,
        chapter=body.chapter.strip(),
        title=body.title.strip(),
        description=body.description.strip(),
        kind=body.kind,
        source_type=body.source_type,
        source_ref=body.source_ref.strip(),
        duration_seconds=body.duration_seconds,
        is_free_preview=body.is_free_preview,
        sort_order=body.sort_order,
    )
    db.log_event(
        session["user_id"],
        "lecture_created",
        lecture_id=lecture["id"],
        details={"course_id": body.course_id, "source_type": body.source_type},
    )
    return {"lecture": lecture}


@app.delete("/api/admin/lectures/{lecture_id}")
async def admin_delete_lecture(lecture_id: int, session: Dict[str, Any] = Depends(require_admin)):
    ok = db.delete_lecture(lecture_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Lecture not found")
    db.log_event(session["user_id"], "lecture_deleted", lecture_id=lecture_id)
    return {"ok": True}


@app.get("/api/admin/enrollments")
async def admin_list_enrollments(_: Dict[str, Any] = Depends(require_admin)):
    return {"enrollments": db.list_all_enrollments()}


@app.post("/api/admin/enrollments")
async def admin_grant_enrollment(body: EnrollmentRequest, session: Dict[str, Any] = Depends(require_admin)):
    if not db.get_course(body.course_id):
        raise HTTPException(status_code=404, detail="Course not found")
    enr = db.grant_enrollment(
        user_id=body.user_id,
        course_id=body.course_id,
        days_valid=body.days_valid,
        granted_by=session["user_id"],
        note=body.note.strip(),
    )
    db.log_event(
        session["user_id"],
        "enrollment_granted",
        details={"target_user_id": body.user_id, "course_id": body.course_id, "days": body.days_valid},
    )
    return {"enrollment": enr}


@app.delete("/api/admin/enrollments/{user_id}/{course_id}")
async def admin_revoke_enrollment(
    user_id: int,
    course_id: int,
    session: Dict[str, Any] = Depends(require_admin),
):
    removed = db.revoke_enrollment(user_id, course_id)
    db.revoke_user_session(user_id)
    db.log_event(
        session["user_id"],
        "enrollment_revoked",
        details={"target_user_id": user_id, "course_id": course_id, "removed": removed},
    )
    return {"ok": True, "removed": removed}


@app.post("/api/admin/users/{user_id}/ban")
async def admin_ban_user(
    user_id: int,
    body: BanRequest,
    session: Dict[str, Any] = Depends(require_admin),
):
    db.set_user_ban(user_id, True, body.reason)
    db.log_event(
        session["user_id"],
        "user_banned",
        details={"target_user_id": user_id, "reason": body.reason},
    )
    channel_banned = False
    if body.ban_in_channel and settings.required_channel_id and tg.configured:
        try:
            channel_banned = await tg.ban_member(settings.required_channel_id, user_id)
        except TelegramAPIError as exc:
            logger.warning("Channel ban failed for %s: %s", user_id, exc)
    return {"ok": True, "channel_banned": channel_banned}


@app.post("/api/admin/users/{user_id}/unban")
async def admin_unban_user(user_id: int, session: Dict[str, Any] = Depends(require_admin)):
    db.set_user_ban(user_id, False, "")
    db.log_event(session["user_id"], "user_unbanned", details={"target_user_id": user_id})
    return {"ok": True}


@app.post("/api/admin/invite-link")
async def admin_create_invite(body: InviteLinkRequest, session: Dict[str, Any] = Depends(require_admin)):
    if not settings.required_channel_id or not tg.configured:
        raise HTTPException(
            status_code=503,
            detail="Invite link ke liye BOT_TOKEN aur REQUIRED_CHANNEL_ID configure karein.",
        )
    expire_seconds = body.expire_hours * 3600
    try:
        res = await tg.create_chat_invite_link(
            chat_id=settings.required_channel_id,
            name=f"Batch-{body.course_id or 'all'}",
            member_limit=None if body.creates_join_request else body.member_limit,
            creates_join_request=body.creates_join_request,
            expire_seconds=expire_seconds,
        )
    except TelegramAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    link = res["invite_link"]
    db.record_invite_link(
        invite_link=link,
        course_id=body.course_id,
        intended_user_id=body.intended_user_id,
        member_limit=None if body.creates_join_request else body.member_limit,
        creates_join_request=body.creates_join_request,
        expires_at=int(time.time()) + expire_seconds,
        created_by=session["user_id"],
    )
    return {"invite_link": link, "creates_join_request": body.creates_join_request, "expires_in": expire_seconds}


@app.get("/api/admin/audit-logs")
async def admin_audit_logs(limit: int = 120, _: Dict[str, Any] = Depends(require_admin)):
    safe_limit = max(1, min(limit, 500))
    return {"logs": db.list_audit_logs(safe_limit)}


# ---------------- Telegram Bot Webhook ----------------


@app.post("/api/webhook/{webhook_secret}")
async def telegram_webhook(webhook_secret: str, request: Request):
    if not hmac.compare_digest(webhook_secret, settings.webhook_secret):
        raise HTTPException(status_code=403, detail="Invalid webhook secret")
    update = await request.json()
    try:
        await handle_telegram_update(update, settings, db, tg)
    except Exception:
        logger.exception("Error while handling Telegram update")
    return JSONResponse({"ok": True})


@app.get("/api/health")
async def health():
    return {"status": "ok", "demo_mode": settings.demo_mode}


# ---------------- Static Frontend ----------------


if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/")
async def serve_index():
    index_path = FRONTEND_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Frontend not found")
    return FileResponse(
        str(index_path),
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
        },
    )
