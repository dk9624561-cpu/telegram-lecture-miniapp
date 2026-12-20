from __future__ import annotations

import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT DEFAULT '',
                    first_name TEXT DEFAULT '',
                    last_name TEXT DEFAULT '',
                    is_banned INTEGER NOT NULL DEFAULT 0,
                    ban_reason TEXT DEFAULT '',
                    active_session_id TEXT DEFAULT '',
                    last_ip_hash TEXT DEFAULT '',
                    last_seen_at INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS courses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    subject_tag TEXT DEFAULT 'General',
                    badge TEXT DEFAULT '',
                    requires_channel INTEGER NOT NULL DEFAULT 1,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS lectures (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    course_id INTEGER NOT NULL,
                    chapter TEXT NOT NULL DEFAULT 'Module 1',
                    title TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    kind TEXT NOT NULL CHECK (kind IN ('video', 'pdf')),
                    source_type TEXT NOT NULL CHECK (
                        source_type IN (
                            'hls_url',
                            'mp4_url',
                            'bunny_stream',
                            'telegram_message',
                            'pdf_url',
                            'pdf_telegram'
                        )
                    ),
                    source_ref TEXT NOT NULL,
                    duration_seconds INTEGER NOT NULL DEFAULT 0,
                    is_free_preview INTEGER NOT NULL DEFAULT 0,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL,
                    FOREIGN KEY (course_id) REFERENCES courses(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS enrollments (
                    user_id INTEGER NOT NULL,
                    course_id INTEGER NOT NULL,
                    expires_at INTEGER,
                    granted_by INTEGER,
                    note TEXT DEFAULT '',
                    created_at INTEGER NOT NULL,
                    PRIMARY KEY (user_id, course_id),
                    FOREIGN KEY (course_id) REFERENCES courses(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS watch_progress (
                    user_id INTEGER NOT NULL,
                    lecture_id INTEGER NOT NULL,
                    position_seconds INTEGER NOT NULL DEFAULT 0,
                    duration_seconds INTEGER NOT NULL DEFAULT 0,
                    completed INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (user_id, lecture_id),
                    FOREIGN KEY (lecture_id) REFERENCES lectures(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS invite_links (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    invite_link TEXT NOT NULL,
                    course_id INTEGER,
                    intended_user_id INTEGER,
                    member_limit INTEGER,
                    creates_join_request INTEGER NOT NULL DEFAULT 0,
                    expires_at INTEGER,
                    created_by INTEGER,
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
                    event_type TEXT NOT NULL,
                    lecture_id INTEGER,
                    ip_addr TEXT DEFAULT '',
                    user_agent TEXT DEFAULT '',
                    details TEXT DEFAULT '{}',
                    created_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_lectures_course ON lectures(course_id, sort_order, id);
                CREATE INDEX IF NOT EXISTS idx_enrollments_user ON enrollments(user_id);
                CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_audit_user ON audit_logs(user_id, created_at DESC);
                """
            )

    def seed_demo_data(self, demo_user_id: int = 999000111) -> None:
        now = int(time.time())
        with self.connect() as conn:
            count = conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0]
            if count > 0:
                return

            cur = conn.execute(
                """
                INSERT INTO courses (title, description, subject_tag, badge, requires_channel, is_active, sort_order, created_at)
                VALUES (?, ?, ?, ?, ?, 1, 1, ?)
                """,
                (
                    "Full Stack Foundation Batch 2026",
                    "Anti-piracy demo batch with moving forensic watermark, short-lived playback tokens, single-session lock, and protected PDFs.",
                    "Demo Batch",
                    "PROTECTED",
                    0,
                    now,
                ),
            )
            course1_id = cur.lastrowid

            cur2 = conn.execute(
                """
                INSERT INTO courses (title, description, subject_tag, badge, requires_channel, is_active, sort_order, created_at)
                VALUES (?, ?, ?, ?, ?, 1, 2, ?)
                """,
                (
                    "GS Polity & Constitution Pro",
                    "Structured topic-wise lectures & protected revision PDFs. Configure private Telegram channel or Bunny Stream to lock real media.",
                    "Polity",
                    "PREMIUM",
                    1,
                    now,
                ),
            )
            course2_id = cur2.lastrowid

            sample_lectures = [
                (
                    course1_id,
                    "Chapter 1: Orientation & Security Demo",
                    "01. Adaptive HLS Demo (Watermarked Player)",
                    "Plays through our backend signed proxy endpoint /api/stream/{token} with zero exposed source URL.",
                    "video",
                    "hls_url",
                    "https://test-streams.mux.dev/x36xhzz/x36xhzz.m3u8",
                    596,
                    1,
                    1,
                    now,
                ),
                (
                    course1_id,
                    "Chapter 1: Orientation & Security Demo",
                    "02. MP4 Demo with Anti-Tab-Switch Shield",
                    "Switch tab or lose window focus while playing to see auto-pause, blur shield & audit logging.",
                    "video",
                    "mp4_url",
                    "https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/ForBiggerBlazes.mp4",
                    15,
                    1,
                    2,
                    now,
                ),
                (
                    course1_id,
                    "Chapter 2: Notes & Protected Delivery",
                    "03. Sample Revision Notes (PDF Proxy)",
                    "Delivered via short-lived signed token. In production use pdf_telegram for copyMessage + protect_content=True.",
                    "pdf",
                    "pdf_url",
                    "https://www.w3.org/WAI/ER/tests/xhtml/testfiles/resources/pdf/dummy.pdf",
                    0,
                    1,
                    3,
                    now,
                ),
                (
                    course2_id,
                    "Unit 1: Historical Background",
                    "01. Regulating Act 1773 to Charter Acts",
                    "Replace source_ref with your Bunny Stream video ID or private storage channel message ID.",
                    "video",
                    "hls_url",
                    "https://test-streams.mux.dev/x36xhzz/x36xhzz.m3u8",
                    2400,
                    0,
                    1,
                    now,
                ),
                (
                    course2_id,
                    "Unit 1: Historical Background",
                    "02. Preamble & Salient Features",
                    "Protected classroom lecture — requires active channel membership or DB enrollment.",
                    "video",
                    "mp4_url",
                    "https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/ForBiggerEscapes.mp4",
                    1800,
                    0,
                    2,
                    now,
                ),
            ]
            conn.executemany(
                """
                INSERT INTO lectures (
                    course_id, chapter, title, description, kind, source_type,
                    source_ref, duration_seconds, is_free_preview, sort_order, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                sample_lectures,
            )

            # Enroll demo user in both courses so local testing works immediately
            conn.execute(
                """
                INSERT OR IGNORE INTO enrollments (user_id, course_id, expires_at, granted_by, note, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (demo_user_id, course1_id, now + 30 * 86400, demo_user_id, "Demo auto-enrollment", now),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO enrollments (user_id, course_id, expires_at, granted_by, note, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (demo_user_id, course2_id, now + 30 * 86400, demo_user_id, "Demo auto-enrollment", now),
            )

    # ---------------- Users & Sessions ----------------

    def upsert_user_session(
        self,
        user_id: int,
        username: str,
        first_name: str,
        last_name: str,
        ip_hash: str,
    ) -> Dict[str, Any]:
        now = int(time.time())
        session_id = secrets.token_urlsafe(24)
        with self.connect() as conn:
            existing = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO users (
                        user_id, username, first_name, last_name, is_banned,
                        active_session_id, last_ip_hash, last_seen_at, created_at
                    )
                    VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?)
                    """,
                    (user_id, username, first_name, last_name, session_id, ip_hash, now, now),
                )
            else:
                conn.execute(
                    """
                    UPDATE users
                    SET username = ?, first_name = ?, last_name = ?,
                        active_session_id = ?, last_ip_hash = ?, last_seen_at = ?
                    WHERE user_id = ?
                    """,
                    (username, first_name, last_name, session_id, ip_hash, now, user_id),
                )
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
            return dict(row)

    def get_user(self, user_id: int) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
            return dict(row) if row else None

    def set_user_ban(self, user_id: int, is_banned: bool, reason: str = "") -> None:
        now = int(time.time())
        with self.connect() as conn:
            existing = conn.execute("SELECT user_id FROM users WHERE user_id = ?", (user_id,)).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE users
                    SET is_banned = ?, ban_reason = ?, active_session_id = CASE WHEN ? = 1 THEN '' ELSE active_session_id END,
                        last_seen_at = ?
                    WHERE user_id = ?
                    """,
                    (1 if is_banned else 0, reason, 1 if is_banned else 0, now, user_id),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO users (user_id, is_banned, ban_reason, active_session_id, last_seen_at, created_at)
                    VALUES (?, ?, ?, '', ?, ?)
                    """,
                    (user_id, 1 if is_banned else 0, reason, now, now),
                )

    def revoke_user_session(self, user_id: int) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE users SET active_session_id = '' WHERE user_id = ?", (user_id,))

    # ---------------- Courses & Lectures ----------------

    def list_courses(self, active_only: bool = True) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            if active_only:
                rows = conn.execute(
                    """
                    SELECT c.*,
                           (SELECT COUNT(*) FROM lectures l WHERE l.course_id = c.id) AS lecture_count,
                           (SELECT COUNT(*) FROM lectures l WHERE l.course_id = c.id AND l.kind = 'video') AS video_count,
                           (SELECT COUNT(*) FROM lectures l WHERE l.course_id = c.id AND l.kind = 'pdf') AS pdf_count
                    FROM courses c
                    WHERE c.is_active = 1
                    ORDER BY c.sort_order ASC, c.id DESC
                    """
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT c.*,
                           (SELECT COUNT(*) FROM lectures l WHERE l.course_id = c.id) AS lecture_count,
                           (SELECT COUNT(*) FROM lectures l WHERE l.course_id = c.id AND l.kind = 'video') AS video_count,
                           (SELECT COUNT(*) FROM lectures l WHERE l.course_id = c.id AND l.kind = 'pdf') AS pdf_count
                    FROM courses c
                    ORDER BY c.sort_order ASC, c.id DESC
                    """
                ).fetchall()
            return [dict(r) for r in rows]

    def get_course(self, course_id: int) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM courses WHERE id = ?", (course_id,)).fetchone()
            return dict(row) if row else None

    def create_course(
        self,
        title: str,
        description: str,
        subject_tag: str,
        badge: str,
        requires_channel: bool,
        sort_order: int = 0,
    ) -> Dict[str, Any]:
        now = int(time.time())
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO courses (title, description, subject_tag, badge, requires_channel, is_active, sort_order, created_at)
                VALUES (?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (title, description, subject_tag, badge, 1 if requires_channel else 0, sort_order, now),
            )
            row = conn.execute("SELECT * FROM courses WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def delete_course(self, course_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM courses WHERE id = ?", (course_id,))
            return cur.rowcount > 0

    def list_lectures_for_course(
        self,
        course_id: int,
        user_id: Optional[int] = None,
        include_source: bool = False,
    ) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT l.*,
                       COALESCE(wp.position_seconds, 0) AS position_seconds,
                       COALESCE(wp.completed, 0) AS completed
                FROM lectures l
                LEFT JOIN watch_progress wp
                  ON wp.lecture_id = l.id AND wp.user_id = ?
                WHERE l.course_id = ?
                ORDER BY l.sort_order ASC, l.id ASC
                """,
                (user_id or -1, course_id),
            ).fetchall()
            result: List[Dict[str, Any]] = []
            for r in rows:
                item = dict(r)
                if not include_source:
                    item.pop("source_ref", None)
                result.append(item)
            return result

    def get_lecture(self, lecture_id: int) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM lectures WHERE id = ?", (lecture_id,)).fetchone()
            return dict(row) if row else None

    def create_lecture(
        self,
        course_id: int,
        chapter: str,
        title: str,
        description: str,
        kind: str,
        source_type: str,
        source_ref: str,
        duration_seconds: int = 0,
        is_free_preview: bool = False,
        sort_order: int = 0,
    ) -> Dict[str, Any]:
        now = int(time.time())
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO lectures (
                    course_id, chapter, title, description, kind, source_type,
                    source_ref, duration_seconds, is_free_preview, sort_order, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    course_id,
                    chapter,
                    title,
                    description,
                    kind,
                    source_type,
                    source_ref,
                    duration_seconds,
                    1 if is_free_preview else 0,
                    sort_order,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM lectures WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def delete_lecture(self, lecture_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM lectures WHERE id = ?", (lecture_id,))
            return cur.rowcount > 0

    def find_course_by_title(self, title: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM courses WHERE LOWER(TRIM(title)) = LOWER(TRIM(?)) LIMIT 1",
                (title,),
            ).fetchone()
            return dict(row) if row else None

    def get_or_create_course_by_title(
        self,
        title: str,
        description: str = "Auto-synced lectures from private Telegram storage channel.",
        subject_tag: str = "Telegram",
        badge: str = "AUTO",
        requires_channel: bool = False,
    ) -> Dict[str, Any]:
        existing = self.find_course_by_title(title)
        if existing:
            return existing
        return self.create_course(
            title=title.strip(),
            description=description,
            subject_tag=subject_tag,
            badge=badge,
            requires_channel=requires_channel,
            sort_order=0,
        )

    def find_lecture_by_source(self, source_type: str, source_ref: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM lectures WHERE source_type = ? AND source_ref = ? LIMIT 1",
                (source_type, str(source_ref)),
            ).fetchone()
            return dict(row) if row else None

    def update_lecture_meta(
        self,
        lecture_id: int,
        title: Optional[str] = None,
        description: Optional[str] = None,
        chapter: Optional[str] = None,
        course_id: Optional[int] = None,
        duration_seconds: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        fields: List[str] = []
        values: List[Any] = []
        if title is not None:
            fields.append("title = ?")
            values.append(title)
        if description is not None:
            fields.append("description = ?")
            values.append(description)
        if chapter is not None:
            fields.append("chapter = ?")
            values.append(chapter)
        if course_id is not None:
            fields.append("course_id = ?")
            values.append(course_id)
        if duration_seconds is not None:
            fields.append("duration_seconds = ?")
            values.append(duration_seconds)
        if not fields:
            return self.get_lecture(lecture_id)
        values.append(lecture_id)
        with self.connect() as conn:
            conn.execute(f"UPDATE lectures SET {', '.join(fields)} WHERE id = ?", values)
            row = conn.execute("SELECT * FROM lectures WHERE id = ?", (lecture_id,)).fetchone()
            return dict(row) if row else None

    # ---------------- Enrollments & Access ----------------

    def grant_enrollment(
        self,
        user_id: int,
        course_id: int,
        days_valid: Optional[int],
        granted_by: Optional[int],
        note: str = "",
    ) -> Dict[str, Any]:
        now = int(time.time())
        expires_at = (now + days_valid * 86400) if days_valid and days_valid > 0 else None
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO enrollments (user_id, course_id, expires_at, granted_by, note, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, course_id) DO UPDATE SET
                    expires_at = excluded.expires_at,
                    granted_by = excluded.granted_by,
                    note = excluded.note
                """,
                (user_id, course_id, expires_at, granted_by, note, now),
            )
            row = conn.execute(
                "SELECT * FROM enrollments WHERE user_id = ? AND course_id = ?",
                (user_id, course_id),
            ).fetchone()
            return dict(row)

    def revoke_enrollment(self, user_id: int, course_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute(
                "DELETE FROM enrollments WHERE user_id = ? AND course_id = ?",
                (user_id, course_id),
            )
            return cur.rowcount > 0

    def has_active_enrollment(self, user_id: int, course_id: int) -> bool:
        now = int(time.time())
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT expires_at FROM enrollments
                WHERE user_id = ? AND course_id = ?
                """,
                (user_id, course_id),
            ).fetchone()
            if not row:
                return False
            exp = row["expires_at"]
            return exp is None or exp > now

    def has_any_active_enrollment(self, user_id: int) -> bool:
        now = int(time.time())
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM enrollments
                WHERE user_id = ? AND (expires_at IS NULL OR expires_at > ?)
                LIMIT 1
                """,
                (user_id, now),
            ).fetchone()
            return bool(row)

    def list_user_enrollments(self, user_id: int) -> List[Dict[str, Any]]:
        now = int(time.time())
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT e.*, c.title AS course_title
                FROM enrollments e
                JOIN courses c ON c.id = e.course_id
                WHERE e.user_id = ? AND (e.expires_at IS NULL OR e.expires_at > ?)
                ORDER BY e.created_at DESC
                """,
                (user_id, now),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_all_enrollments(self, limit: int = 200) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT e.*, c.title AS course_title,
                       u.username, u.first_name, u.is_banned
                FROM enrollments e
                JOIN courses c ON c.id = e.course_id
                LEFT JOIN users u ON u.user_id = e.user_id
                ORDER BY e.created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    # ---------------- Progress, Invites & Audit Logs ----------------

    def save_progress(
        self,
        user_id: int,
        lecture_id: int,
        position_seconds: int,
        duration_seconds: int,
        completed: bool,
    ) -> None:
        now = int(time.time())
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO watch_progress (user_id, lecture_id, position_seconds, duration_seconds, completed, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, lecture_id) DO UPDATE SET
                    position_seconds = excluded.position_seconds,
                    duration_seconds = MAX(watch_progress.duration_seconds, excluded.duration_seconds),
                    completed = MAX(watch_progress.completed, excluded.completed),
                    updated_at = excluded.updated_at
                """,
                (user_id, lecture_id, max(0, position_seconds), max(0, duration_seconds), 1 if completed else 0, now),
            )

    def record_invite_link(
        self,
        invite_link: str,
        course_id: Optional[int],
        intended_user_id: Optional[int],
        member_limit: Optional[int],
        creates_join_request: bool,
        expires_at: Optional[int],
        created_by: Optional[int],
    ) -> None:
        now = int(time.time())
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO invite_links (
                    invite_link, course_id, intended_user_id, member_limit,
                    creates_join_request, expires_at, created_by, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    invite_link,
                    course_id,
                    intended_user_id,
                    member_limit,
                    1 if creates_join_request else 0,
                    expires_at,
                    created_by,
                    now,
                ),
            )

    def log_event(
        self,
        user_id: Optional[int],
        event_type: str,
        lecture_id: Optional[int] = None,
        ip_addr: str = "",
        user_agent: str = "",
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        now = int(time.time())
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_logs (user_id, event_type, lecture_id, ip_addr, user_agent, details, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    event_type,
                    lecture_id,
                    (ip_addr or "")[:64],
                    (user_agent or "")[:240],
                    json.dumps(details or {}, ensure_ascii=False)[:1000],
                    now,
                ),
            )

    def list_audit_logs(self, limit: int = 120) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT a.*, u.username, u.first_name, l.title AS lecture_title
                FROM audit_logs a
                LEFT JOIN users u ON u.user_id = a.user_id
                LEFT JOIN lectures l ON l.id = a.lecture_id
                ORDER BY a.created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_stats(self) -> Dict[str, int]:
        now = int(time.time())
        with self.connect() as conn:
            total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            banned_users = conn.execute("SELECT COUNT(*) FROM users WHERE is_banned = 1").fetchone()[0]
            total_courses = conn.execute("SELECT COUNT(*) FROM courses WHERE is_active = 1").fetchone()[0]
            total_lectures = conn.execute("SELECT COUNT(*) FROM lectures").fetchone()[0]
            active_enrollments = conn.execute(
                "SELECT COUNT(*) FROM enrollments WHERE expires_at IS NULL OR expires_at > ?",
                (now,),
            ).fetchone()[0]
            security_alerts_24h = conn.execute(
                """
                SELECT COUNT(*) FROM audit_logs
                WHERE created_at > ? AND event_type IN (
                    'security_alert', 'session_mismatch', 'ip_mismatch', 'auth_failed', 'rate_limited', 'user_banned'
                )
                """,
                (now - 86400,),
            ).fetchone()[0]
            return {
                "total_users": total_users,
                "banned_users": banned_users,
                "total_courses": total_courses,
                "total_lectures": total_lectures,
                "active_enrollments": active_enrollments,
                "security_alerts_24h": security_alerts_24h,
            }
