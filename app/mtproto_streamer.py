"""
Fast MTProto (Telethon) byte-range streamer for playing full-length videos (up to 2 GB)
and PDFs directly from a private Telegram storage channel inside the Mini App player.

Optimizations:
- 1 MB chunk size (max Telegram MTProto limit)
- 4x concurrent GetFileRequest sliding-window prefetch (3x+ faster initial load & seek)
- Persistent disk head cache (first 16 MB per file) so MP4 moov atoms & durations load instantaneously
"""
from __future__ import annotations

import asyncio
import logging
import mimetypes
import time
from pathlib import Path
from typing import Any, AsyncIterator, Dict, Optional, Tuple

logger = logging.getLogger("miniapp.mtproto")

# 1 MB chunk size (maximum allowed by Telegram MTProto, multiple of 4096)
DEFAULT_CHUNK_SIZE = 1024 * 1024
PARALLEL_CHUNKS = 4
HEAD_CACHE_BYTES = 16 * 1024 * 1024  # First 16 MB covers MP4 moov atoms even on 4-hour lectures
META_CACHE_TTL_SECONDS = 900  # 15 minutes


class MTProtoStreamError(RuntimeError):
    """Raised when a Telegram channel file cannot be streamed via MTProto."""


def parse_range_header(range_header: Optional[str], total_size: int) -> Tuple[int, int, bool]:
    """
    Parse an HTTP Range header into (start, end, is_partial).
    Always returns an inclusive [start, end] byte range within [0, total_size - 1].
    """
    if total_size <= 0:
        return 0, 0, False
    if not range_header or not range_header.strip().lower().startswith("bytes="):
        return 0, total_size - 1, False

    spec = range_header.strip()[6:].split(",", 1)[0].strip()
    if "-" not in spec:
        return 0, total_size - 1, False

    start_str, end_str = spec.split("-", 1)
    start_str = start_str.strip()
    end_str = end_str.strip()

    try:
        if not start_str and end_str:
            suffix = int(end_str)
            if suffix <= 0:
                return 0, total_size - 1, False
            start = max(0, total_size - suffix)
            end = total_size - 1
            return start, end, True

        start = int(start_str) if start_str else 0
        end = int(end_str) if end_str else total_size - 1
    except ValueError:
        return 0, total_size - 1, False

    if start < 0 or start >= total_size:
        raise ValueError("Requested range not satisfiable")
    end = min(end, total_size - 1)
    if end < start:
        raise ValueError("Requested range not satisfiable")
    return start, end, True


class MTProtoStreamer:
    def __init__(
        self,
        api_id: Optional[int],
        api_hash: str,
        bot_token: str,
        session_path: Path,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        parallel_chunks: int = PARALLEL_CHUNKS,
        head_cache_bytes: int = HEAD_CACHE_BYTES,
    ) -> None:
        self.api_id = api_id
        self.api_hash = api_hash
        self.bot_token = bot_token
        self.session_path = Path(session_path)
        self.chunk_size = chunk_size
        self.parallel_chunks = max(1, parallel_chunks)
        self.head_cache_bytes = head_cache_bytes
        self.cache_dir = self.session_path.parent / "stream_cache"
        self._client: Any = None
        self._lock = asyncio.Lock()
        self._meta_cache: Dict[Tuple[int, int], Tuple[float, Dict[str, Any]]] = {}
        self._warm_locks: Dict[Tuple[int, int], asyncio.Lock] = {}

    @property
    def configured(self) -> bool:
        return bool(self.api_id and self.api_hash and self.bot_token)

    def _head_cache_path(self, chat_id: int, message_id: int) -> Path:
        safe_chat = str(int(chat_id)).replace("-", "m")
        return self.cache_dir / f"{safe_chat}_{int(message_id)}.head"

    async def ensure_connected(self) -> Any:
        if not self.configured:
            raise MTProtoStreamError("MTProto API credentials are not configured.")

        if self._client is not None and self._client.is_connected():
            return self._client

        async with self._lock:
            if self._client is not None and self._client.is_connected():
                return self._client

            try:
                from telethon import TelegramClient
            except ImportError as exc:
                raise MTProtoStreamError("Telethon is not installed.") from exc

            self.session_path.parent.mkdir(parents=True, exist_ok=True)
            client = TelegramClient(
                str(self.session_path),
                int(self.api_id),  # type: ignore[arg-type]
                self.api_hash,
                request_retries=3,
                connection_retries=3,
                retry_delay=1,
            )
            await client.start(bot_token=self.bot_token)
            self._client = client
            logger.info("MTProto bot streaming client connected (session=%s)", self.session_path.name)
            return self._client

    async def close(self) -> None:
        async with self._lock:
            if self._client is not None:
                try:
                    await self._client.disconnect()
                except Exception:
                    pass
                self._client = None

    async def get_media_meta(self, chat_id: int, message_id: int) -> Dict[str, Any]:
        key = (int(chat_id), int(message_id))
        now = time.monotonic()
        cached = self._meta_cache.get(key)
        if cached and (now - cached[0]) < META_CACHE_TTL_SECONDS:
            return cached[1]

        from telethon import utils

        client = await self.ensure_connected()
        msg = await client.get_messages(int(chat_id), ids=int(message_id))
        if not msg or not getattr(msg, "file", None):
            raise MTProtoStreamError(f"Message {message_id} not found or contains no streamable media.")

        doc = getattr(msg, "document", None) or getattr(msg, "video", None)
        if doc is None:
            raise MTProtoStreamError(f"Message {message_id} has unsupported media type.")

        file_obj = msg.file
        size = int(getattr(file_obj, "size", 0) or getattr(doc, "size", 0) or 0)
        if size <= 0:
            raise MTProtoStreamError(f"Message {message_id} has invalid file size.")

        file_name = str(getattr(file_obj, "name", "") or f"lecture_{message_id}")
        mime_type = str(getattr(file_obj, "mime_type", "") or "").strip().lower()
        if not mime_type:
            guessed, _ = mimetypes.guess_type(file_name)
            mime_type = guessed or "application/octet-stream"

        dc_id, input_location = utils.get_input_location(doc)
        meta = {
            "media": doc,
            "input_location": input_location,
            "dc_id": dc_id,
            "size": size,
            "mime_type": mime_type,
            "file_name": file_name,
            "duration": int(getattr(file_obj, "duration", 0) or 0),
        }
        self._meta_cache[key] = (now, meta)
        return meta

    async def _fetch_chunk(self, client: Any, meta: Dict[str, Any], offset: int) -> bytes:
        from telethon.errors import FileReferenceExpiredError
        from telethon.tl.functions.upload import GetFileRequest

        req = GetFileRequest(
            location=meta["input_location"],
            offset=offset,
            limit=self.chunk_size,
            precise=True,
        )
        try:
            res = await client(req)
            return bytes(res.bytes)
        except FileReferenceExpiredError:
            raise

    async def _fetch_chunk_with_refresh(
        self,
        chat_id: int,
        message_id: int,
        meta: Dict[str, Any],
        offset: int,
    ) -> Tuple[bytes, Dict[str, Any]]:
        from telethon.errors import FileReferenceExpiredError

        client = await self.ensure_connected()
        try:
            data = await self._fetch_chunk(client, meta, offset)
            return data, meta
        except FileReferenceExpiredError:
            self._meta_cache.pop((int(chat_id), int(message_id)), None)
            new_meta = await self.get_media_meta(chat_id, message_id)
            data = await self._fetch_chunk(client, new_meta, offset)
            return data, new_meta

    async def warm_head_cache(self, chat_id: int, message_id: int) -> Optional[Path]:
        """Download and cache the first HEAD_CACHE_BYTES (covers MP4 moov atom) for instant startup."""
        meta = await self.get_media_meta(chat_id, message_id)
        target_size = min(meta["size"], self.head_cache_bytes)
        cache_path = self._head_cache_path(chat_id, message_id)
        if cache_path.exists() and cache_path.stat().st_size >= target_size:
            return cache_path

        key = (int(chat_id), int(message_id))
        lock = self._warm_locks.setdefault(key, asyncio.Lock())
        async with lock:
            if cache_path.exists() and cache_path.stat().st_size >= target_size:
                return cache_path

            self.cache_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = cache_path.with_suffix(".head.tmp")
            offsets = list(range(0, target_size, self.chunk_size))
            written = 0
            with tmp_path.open("wb") as fh:
                for i in range(0, len(offsets), self.parallel_chunks):
                    batch = offsets[i : i + self.parallel_chunks]
                    results = await asyncio.gather(
                        *[self._fetch_chunk_with_refresh(chat_id, message_id, meta, off) for off in batch]
                    )
                    for chunk, new_meta in results:
                        meta = new_meta
                        if not chunk:
                            break
                        need = target_size - written
                        if need <= 0:
                            break
                        fh.write(chunk[:need])
                        written += min(len(chunk), need)
            if written >= target_size:
                tmp_path.replace(cache_path)
                logger.info(
                    "Warmed head cache for chat=%s msg=%s (%0.2f MB)",
                    chat_id,
                    message_id,
                    written / 1024 / 1024,
                )
                return cache_path
            try:
                tmp_path.unlink()
            except OSError:
                pass
            return None

    async def iter_range(
        self,
        chat_id: int,
        message_id: int,
        start: int,
        end: int,
    ) -> AsyncIterator[bytes]:
        meta = await self.get_media_meta(chat_id, message_id)
        total_size = int(meta["size"])
        start = max(0, start)
        end = min(end, total_size - 1)
        pos = start

        # 1. Serve instantly from disk head cache if available (covers moov atom & initial playback!)
        cache_path = self._head_cache_path(chat_id, message_id)
        if pos < self.head_cache_bytes and cache_path.exists():
            cached_len = cache_path.stat().st_size
            if pos < cached_len:
                serve_end = min(end, cached_len - 1)
                with cache_path.open("rb") as fh:
                    fh.seek(pos)
                    left = serve_end - pos + 1
                    while left > 0:
                        block = fh.read(min(256 * 1024, left))
                        if not block:
                            break
                        yield block
                        pos += len(block)
                        left -= len(block)
                if pos > end:
                    return

        # 2. Stream remaining bytes from Telegram using parallel sliding-window GetFileRequest
        aligned_offset = (pos // self.chunk_size) * self.chunk_size
        skip = pos - aligned_offset
        remaining = end - pos + 1

        # Build sliding window of concurrent chunk fetch tasks
        next_offset = aligned_offset
        in_flight: list[asyncio.Task[Tuple[bytes, Dict[str, Any]]]] = []

        def _schedule() -> None:
            nonlocal next_offset
            while len(in_flight) < self.parallel_chunks and next_offset < total_size:
                if next_offset > end:
                    break
                task = asyncio.create_task(
                    self._fetch_chunk_with_refresh(chat_id, message_id, meta, next_offset)
                )
                in_flight.append(task)
                next_offset += self.chunk_size

        try:
            _schedule()
            while in_flight and remaining > 0:
                task = in_flight.pop(0)
                chunk, meta = await task
                _schedule()
                if not chunk:
                    break
                if skip > 0:
                    if len(chunk) <= skip:
                        skip -= len(chunk)
                        continue
                    chunk = chunk[skip:]
                    skip = 0
                if len(chunk) > remaining:
                    yield chunk[:remaining]
                    break
                yield chunk
                remaining -= len(chunk)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("MTProto stream error for chat=%s msg=%s: %s", chat_id, message_id, exc)
            self._meta_cache.pop((int(chat_id), int(message_id)), None)
            raise
        finally:
            for t in in_flight:
                if not t.done():
                    t.cancel()
            if in_flight:
                await asyncio.gather(*in_flight, return_exceptions=True)
