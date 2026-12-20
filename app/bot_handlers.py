from __future__ import annotations

import html
import logging
import re
import time
from typing import Any, Dict, Optional

from .config import Settings
from .database import Database
from .telegram_api import TelegramAPIError, TelegramClient

logger = logging.getLogger("miniapp.bot")


async def handle_telegram_update(
    update: Dict[str, Any],
    settings: Settings,
    db: Database,
    tg: TelegramClient,
) -> None:
    """Process Bot API updates from either Webhook or Long Polling."""
    # 1. Auto-handle private channel join requests (Anti-Link-Sharing!)
    join_req = update.get("chat_join_request")
    if join_req:
        await _handle_join_request(join_req, settings, db, tg)
        return

    # 2. Auto-sync lectures posted/edited in the private Storage Channel
    channel_post = update.get("channel_post") or update.get("edited_channel_post")
    if channel_post:
        is_edit = "edited_channel_post" in update
        await _handle_storage_channel_post(channel_post, settings, db, tg, is_edit=is_edit)
        return

    # 3. Keep channel membership cache fresh on member status changes
    chat_member = update.get("chat_member")
    if chat_member:
        chat_id = chat_member.get("chat", {}).get("id")
        new_user = chat_member.get("new_chat_member", {}).get("user", {})
        user_id = new_user.get("id")
        if chat_id and user_id:
            tg.invalidate_member_cache(int(chat_id), int(user_id))
        return

    # 3. Text commands in private chat
    message = update.get("message")
    if not message:
        return

    chat = message.get("chat", {})
    if chat.get("type") != "private":
        return

    sender = message.get("from", {})
    user_id = sender.get("id")
    if not user_id:
        return

    text = (message.get("text") or "").strip()
    if not text.startswith("/"):
        return

    parts = text.split()
    cmd = parts[0].split("@")[0].lower()
    args = parts[1:]
    is_admin = user_id in settings.admin_ids

    if cmd == "/start" or cmd == "/app":
        kb: Optional[Dict[str, Any]] = None
        if settings.public_app_url.startswith("https://"):
            kb = {
                "inline_keyboard": [
                    [
                        {
                            "text": "📚 Open Protected Lectures",
                            "web_app": {"url": settings.public_app_url},
                        }
                    ]
                ]
            }
        greeting = (
            f"👋 Namaste <b>{sender.get('first_name', 'Student')}</b>!\n\n"
            "Ye <b>Anti-Piracy Lecture Portal</b> hai.\n"
            "• Aapka Telegram ID: <code>" + str(user_id) + "</code>\n"
            "• Lectures watermarked & session-locked hote hain.\n"
            "• Account ya link share karne par access automatically block ho sakta hai."
        )
        if not kb:
            greeting += "\n\n⚠️ Admin ne abhi HTTPS <code>PUBLIC_APP_URL</code> configure nahi kiya hai."
        await tg.send_message(user_id, greeting, reply_markup=kb)
        return

    if cmd == "/myid":
        await tg.send_message(
            user_id,
            f"🆔 Aapki Telegram User ID: <code>{user_id}</code>",
        )
        return

    # ---------------- Admin-Only Commands ----------------
    if not is_admin:
        if cmd in {"/grant", "/revoke", "/invite", "/ban", "/unban", "/stats"}:
            await tg.send_message(user_id, "⛔ Ye command sirf Admin ke liye hai.")
        return

    if cmd == "/help":
        await tg.send_message(
            user_id,
            "<b>🛠 Admin Commands</b>\n"
            "• <code>/grant &lt;user_id&gt; &lt;course_id&gt; [days]</code> — Batch access do\n"
            "• <code>/revoke &lt;user_id&gt; &lt;course_id&gt;</code> — Batch access hatao\n"
            "• <code>/invite [course_id] [user_id]</code> — One-time join-request link banao\n"
            "• <code>/ban &lt;user_id&gt; [reason]</code> — Leaker ko DB + Channel se ban karo\n"
            "• <code>/unban &lt;user_id&gt;</code> — Ban hatao\n"
            "• <code>/stats</code> — Quick portal stats",
        )
        return

    if cmd == "/stats":
        st = db.get_stats()
        await tg.send_message(
            user_id,
            "<b>📊 Portal Stats</b>\n"
            f"• Users: <b>{st['total_users']}</b> (Banned: <b>{st['banned_users']}</b>)\n"
            f"• Courses: <b>{st['total_courses']}</b> | Lectures: <b>{st['total_lectures']}</b>\n"
            f"• Active Enrollments: <b>{st['active_enrollments']}</b>\n"
            f"• Security Alerts (24h): <b>{st['security_alerts_24h']}</b>",
        )
        return

    if cmd == "/grant":
        if len(args) < 2:
            await tg.send_message(user_id, "Usage: <code>/grant &lt;user_id&gt; &lt;course_id&gt; [days=30]</code>")
            return
        try:
            target_uid = int(args[0])
            course_id = int(args[1])
            days = int(args[2]) if len(args) >= 3 else 30
        except ValueError:
            await tg.send_message(user_id, "❌ Invalid numbers. Example: <code>/grant 123456789 1 30</code>")
            return
        if not db.get_course(course_id):
            await tg.send_message(user_id, f"❌ Course ID {course_id} nahi mila.")
            return
        db.grant_enrollment(target_uid, course_id, days, user_id, note="Granted via bot")
        db.log_event(
            user_id,
            "enrollment_granted",
            details={"target_user_id": target_uid, "course_id": course_id, "days": days},
        )
        await tg.send_message(
            user_id,
            f"✅ Access granted!\nUser: <code>{target_uid}</code>\nCourse ID: <code>{course_id}</code>\nDays: <b>{days}</b>",
        )
        return

    if cmd == "/revoke":
        if len(args) < 2:
            await tg.send_message(user_id, "Usage: <code>/revoke &lt;user_id&gt; &lt;course_id&gt;</code>")
            return
        try:
            target_uid = int(args[0])
            course_id = int(args[1])
        except ValueError:
            await tg.send_message(user_id, "❌ Invalid numbers.")
            return
        removed = db.revoke_enrollment(target_uid, course_id)
        db.revoke_user_session(target_uid)
        db.log_event(
            user_id,
            "enrollment_revoked",
            details={"target_user_id": target_uid, "course_id": course_id, "removed": removed},
        )
        if settings.required_channel_id and not db.has_any_active_enrollment(target_uid):
            try:
                await tg.kick_member(settings.required_channel_id, target_uid)
            except TelegramAPIError as exc:
                logger.warning("Could not kick revoked user %s: %s", target_uid, exc)
        await tg.send_message(
            user_id,
            f"🚫 Access revoked for <code>{target_uid}</code> on course <code>{course_id}</code>.",
        )
        return

    if cmd == "/invite":
        if not settings.required_channel_id:
            await tg.send_message(user_id, "❌ <code>REQUIRED_CHANNEL_ID</code> set nahi hai.")
            return
        course_id = int(args[0]) if len(args) >= 1 and args[0].isdigit() else None
        target_uid = int(args[1]) if len(args) >= 2 and args[1].isdigit() else None
        try:
            res = await tg.create_chat_invite_link(
                settings.required_channel_id,
                name=f"Batch-{course_id or 'all'}-{target_uid or 'req'}",
                member_limit=None,
                creates_join_request=True,
                expire_seconds=86400,
            )
            link = res["invite_link"]
            db.record_invite_link(
                invite_link=link,
                course_id=course_id,
                intended_user_id=target_uid,
                member_limit=None,
                creates_join_request=True,
                expires_at=int(time.time()) + 86400,
                created_by=user_id,
            )
            await tg.send_message(
                user_id,
                "🔐 <b>Protected Join-Request Link (24h valid):</b>\n"
                f"{link}\n\n"
                "Sirf wahi user approve hoga jiske paas active enrollment hai (ya ban nahi hai).",
            )
        except TelegramAPIError as exc:
            await tg.send_message(user_id, f"❌ Invite link error: {exc}")
        return

    if cmd == "/ban":
        if not args or not args[0].isdigit():
            await tg.send_message(user_id, "Usage: <code>/ban &lt;user_id&gt; [reason]</code>")
            return
        target_uid = int(args[0])
        reason = " ".join(args[1:]) or "Piracy / link sharing policy violation"
        db.set_user_ban(target_uid, True, reason)
        db.log_event(
            user_id,
            "user_banned",
            details={"target_user_id": target_uid, "reason": reason},
        )
        channel_note = ""
        if settings.required_channel_id:
            try:
                await tg.ban_member(settings.required_channel_id, target_uid)
                channel_note = "\n✅ Private channel se bhi ban kar diya gaya."
            except TelegramAPIError as exc:
                channel_note = f"\n⚠️ Channel ban failed: {exc}"
        await tg.send_message(
            user_id,
            f"⛔ User <code>{target_uid}</code> permanently banned.{channel_note}",
        )
        return

    if cmd == "/unban":
        if not args or not args[0].isdigit():
            await tg.send_message(user_id, "Usage: <code>/unban &lt;user_id&gt;</code>")
            return
        target_uid = int(args[0])
        db.set_user_ban(target_uid, False, "")
        await tg.send_message(user_id, f"✅ User <code>{target_uid}</code> unbanned in DB.")


async def _handle_join_request(
    join_req: Dict[str, Any],
    settings: Settings,
    db: Database,
    tg: TelegramClient,
) -> None:
    chat_id = int(join_req.get("chat", {}).get("id", 0))
    from_user = join_req.get("from", {})
    user_id = int(from_user.get("id", 0))
    if not chat_id or not user_id:
        return

    user_row = db.get_user(user_id)
    is_banned = bool(user_row and user_row.get("is_banned"))
    is_admin = user_id in settings.admin_ids
    has_enrollment = db.has_any_active_enrollment(user_id)

    if is_banned:
        await tg.decline_join_request(chat_id, user_id)
        db.log_event(user_id, "security_alert", details={"action": "join_declined_banned", "chat_id": chat_id})
        return

    if is_admin or has_enrollment:
        await tg.approve_join_request(chat_id, user_id)
        db.log_event(user_id, "join_approved", details={"chat_id": chat_id})
        try:
            await tg.send_message(
                user_id,
                "✅ Aapki channel join request approve ho gayi! Ab aap Mini App me lectures access kar sakte hain.",
            )
        except TelegramAPIError:
            pass
    else:
        await tg.decline_join_request(chat_id, user_id)
        db.log_event(user_id, "security_alert", details={"action": "join_declined_no_enrollment", "chat_id": chat_id})
        try:
            await tg.send_message(
                user_id,
                "⛔ Aapke account par abhi koi active batch enrollment nahi hai. Pehle Admin se access verify karwayein.",
            )
        except TelegramAPIError:
            pass


_VIDEO_EXTENSIONS = (".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v")


def _parse_channel_caption(
    caption: str,
    fallback_title: str,
    default_course_title: str,
) -> Dict[str, str]:
    """
    Parse optional `Batch: ...` and `Chapter: ...` lines from a storage channel caption.
    First remaining non-empty line becomes title; the rest becomes description.
    """
    course_title = default_course_title
    chapter = "Uploaded Lectures"
    remaining: list[str] = []

    for raw_line in (caption or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        batch_match = re.match(r"^(?:batch|course)\s*:\s*(.+)$", line, flags=re.I)
        if batch_match:
            course_title = batch_match.group(1).strip()[:120] or default_course_title
            continue
        chap_match = re.match(r"^(?:chapter|unit|module)\s*:\s*(.+)$", line, flags=re.I)
        if chap_match:
            chapter = chap_match.group(1).strip()[:100] or "Uploaded Lectures"
            continue
        remaining.append(line)

    title = (remaining[0] if remaining else fallback_title).strip()[:160]
    description = "\n".join(remaining[1:]).strip()[:500]
    return {
        "course_title": course_title,
        "chapter": chapter,
        "title": title or fallback_title,
        "description": description,
    }


async def _handle_storage_channel_post(
    post: Dict[str, Any],
    settings: Settings,
    db: Database,
    tg: TelegramClient,
    is_edit: bool = False,
) -> None:
    """Automatically register videos/PDFs posted to STORAGE_CHANNEL_ID as lectures."""
    if not settings.storage_channel_id:
        return

    chat = post.get("chat", {})
    chat_id = int(chat.get("id", 0) or 0)
    if chat_id != int(settings.storage_channel_id):
        return

    message_id = post.get("message_id")
    if not message_id:
        return

    kind: Optional[str] = None
    source_type: Optional[str] = None
    duration_seconds = 0
    file_name = ""

    video = post.get("video")
    document = post.get("document")
    if video:
        kind = "video"
        source_type = "telegram_message"
        duration_seconds = int(video.get("duration") or 0)
        file_name = str(video.get("file_name") or "")
    elif document:
        mime = str(document.get("mime_type") or "").lower()
        file_name = str(document.get("file_name") or "")
        fname_lower = file_name.lower()
        if mime == "application/pdf" or fname_lower.endswith(".pdf"):
            kind = "pdf"
            source_type = "pdf_telegram"
        elif mime.startswith("video/") or fname_lower.endswith(_VIDEO_EXTENSIONS):
            kind = "video"
            source_type = "telegram_message"
            duration_seconds = int(document.get("duration") or 0)

    if not kind or not source_type:
        return

    clean_file_title = re.sub(r"\.[^.]{1,6}$", "", file_name).replace("_", " ").strip()
    fallback_title = clean_file_title or (f"Lecture #{message_id}" if kind == "video" else f"Notes #{message_id}")
    channel_title = str(chat.get("title") or "Storage Channel").strip()
    default_course = f"{channel_title} — Telegram Lectures"

    parsed = _parse_channel_caption(
        caption=str(post.get("caption") or ""),
        fallback_title=fallback_title,
        default_course_title=default_course,
    )

    course = db.get_or_create_course_by_title(
        title=parsed["course_title"],
        description=f"Auto-synced lectures from private Telegram channel ({channel_title}).",
        subject_tag="Telegram",
        badge="AUTO",
        requires_channel=bool(settings.required_channel_id),
    )

    existing = db.find_lecture_by_source(source_type, str(message_id))
    if existing:
        updated = db.update_lecture_meta(
            lecture_id=int(existing["id"]),
            title=parsed["title"],
            description=parsed["description"],
            chapter=parsed["chapter"],
            course_id=int(course["id"]),
            duration_seconds=duration_seconds if duration_seconds > 0 else int(existing.get("duration_seconds") or 0),
        )
        db.log_event(
            None,
            "lecture_auto_updated",
            lecture_id=int(existing["id"]),
            details={"message_id": message_id, "course_id": int(course["id"]), "edit": is_edit},
        )
        logger.info("Auto-updated lecture id=%s from storage channel msg=%s", existing["id"], message_id)
        return

    lecture = db.create_lecture(
        course_id=int(course["id"]),
        chapter=parsed["chapter"],
        title=parsed["title"],
        description=parsed["description"],
        kind=kind,
        source_type=source_type,
        source_ref=str(message_id),
        duration_seconds=duration_seconds,
        is_free_preview=False,
        sort_order=int(message_id),
    )
    db.log_event(
        None,
        "lecture_auto_synced",
        lecture_id=int(lecture["id"]),
        details={"message_id": message_id, "course_id": int(course["id"]), "kind": kind},
    )
    logger.info("Auto-synced new lecture id=%s (%s) from storage channel msg=%s", lecture["id"], kind, message_id)

    icon = "🎬" if kind == "video" else "📄"
    notify_text = (
        f"✅ <b>New Lecture Auto-Synced!</b>\n"
        f"{icon} <b>{html.escape(parsed['title'])}</b>\n"
        f"• Batch: {html.escape(course['title'])} (ID: <code>{course['id']}</code>)\n"
        f"• Chapter: {html.escape(parsed['chapter'])}\n"
        f"• Lecture ID: <code>{lecture['id']}</code> | Msg ID: <code>{message_id}</code>"
    )
    for admin_id in settings.admin_ids:
        try:
            await tg.send_message(admin_id, notify_text)
        except TelegramAPIError as exc:
            logger.warning("Could not notify admin %s of auto-sync: %s", admin_id, exc)
