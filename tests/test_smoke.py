"""
Self-contained security & API smoke tests for ShieldLearn.
Runs with zero external network calls needed.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.bot_handlers import handle_telegram_update
from app.config import Settings
from app.database import Database
from app.main import _rewrite_hls_playlist, _verify_proxy_part
from app.security import (
    AuthError,
    build_bunny_signed_embed_url,
    create_playback_token,
    create_session_token,
    hash_ip,
    verify_playback_token,
    verify_session_token,
    verify_telegram_init_data,
)


def make_init_data(bot_token: str, user: dict, auth_date: int | None = None) -> str:
    payload = {
        "auth_date": str(auth_date if auth_date is not None else int(time.time())),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps(user, separators=(",", ":")),
    }
    check_str = "\n".join(f"{k}={payload[k]}" for k in sorted(payload.keys()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(secret_key, check_str.encode("utf-8"), hashlib.sha256).hexdigest()
    payload["hash"] = sig
    return urlencode(payload)


def run_tests() -> None:
    bot_token = "123456:ABC-DEF-TEST-TOKEN"
    app_secret = "super-secret-test-key-1234567890"
    user = {"id": 424242, "first_name": "Aman", "username": "aman_study"}

    # 1. Valid initData succeeds
    valid_init = make_init_data(bot_token, user)
    verified = verify_telegram_init_data(valid_init, bot_token)
    assert verified["user"]["id"] == 424242, "Valid initData user mismatch"

    # 2. Tampered initData fails
    tampered = valid_init.replace("Aman", "Hacker")
    try:
        verify_telegram_init_data(tampered, bot_token)
        raise AssertionError("Tampered initData should have failed")
    except AuthError:
        pass

    # 3. Expired initData fails (replay attack prevention)
    old_init = make_init_data(bot_token, user, auth_date=int(time.time()) - 90000)
    try:
        verify_telegram_init_data(old_init, bot_token, max_age_seconds=3600)
        raise AssertionError("Expired initData should have failed")
    except AuthError:
        pass

    # 4. Session token sign/verify & expiry
    sess_tok = create_session_token(424242, "sid-abc", False, app_secret, ttl_seconds=60)
    sess_payload = verify_session_token(sess_tok, app_secret)
    assert sess_payload["uid"] == 424242 and sess_payload["sid"] == "sid-abc"

    expired_sess = create_session_token(424242, "sid-abc", False, app_secret, ttl_seconds=-1)
    try:
        verify_session_token(expired_sess, app_secret)
        raise AssertionError("Expired session token should fail")
    except AuthError:
        pass

    # 5. Playback token sign/verify & wrong-type rejection
    iph = hash_ip("127.0.0.1", app_secret)
    play_tok = create_playback_token(424242, "sid-abc", 7, iph, app_secret, ttl_seconds=120)
    play_payload = verify_playback_token(play_tok, app_secret)
    assert play_payload["lid"] == 7
    try:
        verify_session_token(play_tok, app_secret)
        raise AssertionError("Playback token must not verify as session token")
    except AuthError:
        pass

    # 6. Bunny Stream signed embed URL format
    bunny_url = build_bunny_signed_embed_url("12345", "vid-xyz", "bunnykey", ttl_seconds=180)
    assert bunny_url.startswith("https://iframe.mediadelivery.net/embed/12345/vid-xyz?")
    assert "token=" in bunny_url and "expires=" in bunny_url

    # 7. HLS playlist rewriting hides all raw URLs and signs every segment/key URI
    sample_m3u8 = (
        "#EXTM3U\n"
        "#EXT-X-VERSION:3\n"
        '#EXT-X-KEY:METHOD=AES-128,URI="secret.key"\n'
        "#EXTINF:6.0,\n"
        "seg_001.ts\n"
        "#EXTINF:6.0,\n"
        "https://cdn.example.com/private/seg_002.ts\n"
    )
    rewritten = _rewrite_hls_playlist(
        playlist_text=sample_m3u8,
        base_url="https://cdn.example.com/private/index.m3u8",
        playback_token=play_tok,
        user_id=424242,
        session_id="sid-abc",
        lecture_id=7,
        exp=int(time.time()) + 120,
    )
    assert "cdn.example.com" not in rewritten, "Raw CDN domain must not leak in rewritten M3U8"
    assert "secret.key" not in rewritten, "Raw key URI must not leak in rewritten M3U8"
    assert rewritten.count(f"/api/stream/{play_tok}/part?p=") == 3

    # 8. Database single-session lock, enrollment expiry, ban, audit logs
    with tempfile.TemporaryDirectory() as tmp:
        db = Database(Path(tmp) / "test.db")
        db.seed_demo_data(demo_user_id=999000111)
        u1 = db.upsert_user_session(424242, "aman", "Aman", "", iph)
        sid1 = u1["active_session_id"]
        # Second login replaces active session (single-device lock)
        u2 = db.upsert_user_session(424242, "aman", "Aman", "", iph)
        assert u2["active_session_id"] != sid1

        courses = db.list_courses()
        assert len(courses) >= 2
        cid = courses[0]["id"]
        db.grant_enrollment(424242, cid, days_valid=30, granted_by=1, note="UPI test")
        assert db.has_active_enrollment(424242, cid)

        # Ban clears active session immediately
        db.set_user_ban(424242, True, "piracy test")
        banned = db.get_user(424242)
        assert banned["is_banned"] == 1 and banned["active_session_id"] == ""

        db.log_event(424242, "security_alert", details={"test": True})
        assert len(db.list_audit_logs(10)) >= 1
        stats = db.get_stats()
        assert stats["banned_users"] == 1 and stats["security_alerts_24h"] >= 1

        # 9. Storage channel auto-sync (video, PDF, edit deduplication, ignore other chats)
        class DummyTG:
            def __init__(self):
                self.sent = []

            async def send_message(self, chat_id, text, reply_markup=None):
                self.sent.append((chat_id, text))

        test_settings = Settings(
            bot_token="123456:TEST",
            bot_username="test_bot",
            app_secret=app_secret,
            webhook_secret="wh",
            admin_ids={100000001},
            storage_channel_id=-1001234567890,
            required_channel_id=None,
            access_mode="hybrid",
            public_app_url="https://example.com",
            database_path=Path(tmp) / "test.db",
            demo_mode=False,
        )
        dummy_tg = DummyTG()

        # Ignored: post from different channel
        asyncio.run(handle_telegram_update({
            "channel_post": {
                "chat": {"id": -100999999, "title": "Other"},
                "message_id": 10,
                "video": {"duration": 120, "file_name": "other.mp4"},
            }
        }, test_settings, db, dummy_tg))
        assert len(dummy_tg.sent) == 0

        # Auto-sync video with Batch/Chapter caption
        asyncio.run(handle_telegram_update({
            "channel_post": {
                "chat": {"id": -1001234567890, "title": "Storage"},
                "message_id": 21,
                "video": {"duration": 300, "file_name": "lec1.mp4"},
                "caption": "Batch: Polity 2026\nChapter: Preamble\n01. Intro Lecture\nFull explanation.",
            }
        }, test_settings, db, dummy_tg))
        lec = db.find_lecture_by_source("telegram_message", "21")
        assert lec is not None and lec["title"] == "01. Intro Lecture" and lec["chapter"] == "Preamble"
        assert len(dummy_tg.sent) == 1

        # Auto-sync PDF document with default course fallback
        asyncio.run(handle_telegram_update({
            "channel_post": {
                "chat": {"id": -1001234567890, "title": "Storage"},
                "message_id": 22,
                "document": {"mime_type": "application/pdf", "file_name": "Polity_Notes.pdf"},
            }
        }, test_settings, db, dummy_tg))
        pdf_lec = db.find_lecture_by_source("pdf_telegram", "22")
        assert pdf_lec is not None and pdf_lec["kind"] == "pdf" and pdf_lec["title"] == "Polity Notes"
        assert len(dummy_tg.sent) == 2

        # Edited channel post updates existing lecture instead of duplicating
        before_count = db.get_stats()["total_lectures"]
        asyncio.run(handle_telegram_update({
            "edited_channel_post": {
                "chat": {"id": -1001234567890, "title": "Storage"},
                "message_id": 21,
                "video": {"duration": 305, "file_name": "lec1.mp4"},
                "caption": "Batch: Polity 2026\nChapter: Preamble\n01. Intro Lecture (Updated)",
            }
        }, test_settings, db, dummy_tg))
        assert db.get_stats()["total_lectures"] == before_count
        assert db.find_lecture_by_source("telegram_message", "21")["title"] == "01. Intro Lecture (Updated)"

    print("ALL 9 SECURITY, DB & AUTO-SYNC TESTS PASSED!")


if __name__ == "__main__":
    run_tests()
