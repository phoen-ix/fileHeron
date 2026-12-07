"""SSE (Server-Sent Events) over Redis pubsub.

Each user gets their own pubsub channel `fh:sse:<user_id>`. Producers
(notification dispatcher) call `publish(user_id, event)`. Consumers
(GET /api/notifications/stream) hold an HTTP connection and forward
events as SSE frames until either the client disconnects or 60 seconds
elapse, after which the client is expected to reconnect.

Why 60s and not infinite: SSE behind reverse proxies (Traefik) often
hits idle timeouts that close the connection unpredictably. A
deterministic 60s window means the client knows when to reconnect and
never has to guess.

The event ID is the notifications.id BIGINT, exposed as the SSE
`Last-Event-Id` header. On reconnect the client sends it back; the
server emits any rows newer than that ID before going back to live
streaming.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from time import monotonic

import redis.asyncio as aioredis

from ..config import settings

logger = logging.getLogger("fileheron.sse")

CONNECTION_TTL_SEC = 60.0
KEEPALIVE_SEC = 15.0

# Per-worker cap on concurrent SSE connections per user. Without it, an
# authenticated user could open hundreds of streams (each holds a Redis
# pubsub subscription + an HTTP connection) and exhaust FDs / memory
# (audit finding M4). A handful of tabs is the legitimate ceiling; the
# 60s TTL recycles connections so this is per live connection, not per
# lifetime. Bounded per worker → bounded per worker's resources.
MAX_STREAMS_PER_USER = 5
# Per user, when each held slot was taken (monotonic seconds).
_active_streams: dict[int, list[float]] = {}

# The /admin/system stream is a second, independent long-lived connection an
# admin can hold, so it gets its own budget rather than eating into the bell's
# - and rather than being uncapped, which is what it was.
_active_admin_streams: dict[int, list[float]] = {}

# A slot is freed in the stream body's `finally`, and a body Starlette never
# starts - the client went away between auth and the response start: a tab
# closed or reloaded, logout's `es.close()` - never runs it. Five such leaks
# and that user's stream answered 429 until the process restarted. A stream
# ends CONNECTION_TTL_SEC after it starts, so a slot older than this (margin
# for the start and the catch-up replay) is a leak and stops counting.
_SLOT_LIFETIME_SEC = CONNECTION_TTL_SEC + 30.0


def _try_acquire(counter: dict[int, list[float]], user_id: int) -> bool:
    now = monotonic()
    slots = [t for t in counter.get(user_id, ()) if now - t < _SLOT_LIFETIME_SEC]
    counter[user_id] = slots
    if len(slots) >= MAX_STREAMS_PER_USER:
        return False
    slots.append(now)
    return True


def _release(counter: dict[int, list[float]], user_id: int) -> None:
    slots = counter.get(user_id)
    if slots:
        slots.pop(0)
    if not slots:
        counter.pop(user_id, None)


def try_acquire_user_stream(user_id: int) -> bool:
    """Reserve a stream slot for the user on this worker. Returns False
    when the user is already at MAX_STREAMS_PER_USER (caller → 429)."""
    return _try_acquire(_active_streams, user_id)


def release_user_stream(user_id: int) -> None:
    _release(_active_streams, user_id)


def try_acquire_admin_stream(user_id: int) -> bool:
    """Same cap, separate budget, for the /admin/system event stream."""
    return _try_acquire(_active_admin_streams, user_id)


def release_admin_stream(user_id: int) -> None:
    _release(_active_admin_streams, user_id)


def _channel(user_id: int) -> str:
    return f"fh:sse:{user_id}"


# Shared admin channel - every admin watching /admin/system subscribes
# to the same Redis pubsub key. Producers (cron_tracker on success
# and failure, ops_alert dispatch) publish here so the view auto-
# refreshes without polling.
_ADMIN_CHANNEL = "fh:sse:admin-system"


def _redis() -> aioredis.Redis:
    # Only the CONNECT is bounded: the same client backs the pubsub streams,
    # whose reads legitimately block for the whole 60 s connection cycle, so a
    # socket read timeout here would tear every SSE stream down.
    return aioredis.Redis(
        host=settings.REDIS_HOST,
        port=settings.REDIS_PORT,
        decode_responses=True,
        socket_connect_timeout=2,
    )


# Strong references for the fire-and-forget tasks the sync publishers
# schedule from inside a running loop. asyncio doesn't keep a reference to tasks created
# via `loop.create_task()`, so the GC could collect one mid-execution
# and inject GeneratorExit into the running coroutine. We park the
# task here and discard on completion.
_pending_publish_tasks: set[asyncio.Task] = set()


def _track_publish_task(task: asyncio.Task) -> None:
    _pending_publish_tasks.add(task)
    task.add_done_callback(_pending_publish_tasks.discard)


async def publish(user_id: int, event: dict) -> None:
    """Fire-and-forget push to a user's channel. No-op if no listener
    (Redis pubsub doesn't queue)."""
    payload = json.dumps(event)
    r = _redis()
    try:
        await r.publish(_channel(user_id), payload)
    finally:
        await r.aclose()


async def publish_many(events: list[tuple[int, dict]]) -> None:
    """Push a whole notification fan-out over ONE connection and one pipeline.

    `publish` opens and closes a client per event; a share to twenty people
    published twenty times, each with its own connection (and, from a sync
    route, its own event loop) - the per-recipient cost `job_queue.enqueue_many`
    removed for the emails of the same fan-out (audit 2026-07-30, dos-15)."""
    if not events:
        return
    r = _redis()
    try:
        pipe = r.pipeline(transaction=False)
        for user_id, event in events:
            pipe.publish(_channel(user_id), json.dumps(event))
        await pipe.execute()
    finally:
        await r.aclose()


def _run_or_schedule(make_coro, what: str) -> None:
    """Run a publish coroutine to completion when there is no event loop (a
    threadpool route, the worker's sync code), or schedule it as a tracked task
    when there is one. Failures are logged on BOTH paths, never raised - the
    in-app rows are the record. The admin publisher was a copy of this without
    the done-callback, so a failed publish from a running loop vanished
    (audit 2026-11-08)."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is None:
        try:
            asyncio.run(make_coro())
        except Exception:
            logger.warning("%s", what, exc_info=True)
        return
    try:
        task = loop.create_task(make_coro())
        _track_publish_task(task)

        def _on_done(t: asyncio.Task) -> None:
            if not t.cancelled() and t.exception() is not None:
                logger.warning("%s: %s", what, t.exception())

        task.add_done_callback(_on_done)
    except Exception:
        logger.warning("%s (loop variant)", what, exc_info=True)


def publish_many_sync(events: list[tuple[int, dict]]) -> None:
    """The sync publisher for a batch: one event loop and one connection when called
    from the threadpool, one tracked task when a loop is already running."""
    if not events:
        return
    _run_or_schedule(lambda: publish_many(events), f"SSE batch publish failed ({len(events)} events)")


async def publish_admin(event: dict) -> None:
    """Fan-out to admins watching the system view. Fire-and-forget."""
    payload = json.dumps(event)
    r = _redis()
    try:
        await r.publish(_ADMIN_CHANNEL, payload)
    finally:
        await r.aclose()


def publish_admin_sync(event: dict) -> None:
    """Sync wrapper for the admin channel, the same shape as `publish_many_sync`."""
    _run_or_schedule(lambda: publish_admin(event), "admin SSE publish failed")


async def stream_admin_events() -> AsyncIterator[bytes]:
    """SSE generator for `/api/admin/system/stream`. Same 60s TTL +
    keepalive shape as `stream_for_user`, just on the shared admin
    channel. Each frame is an `event:` line + a `data:` JSON line; the
    admin SPA reacts by re-fetching `getSystemStatus()` rather than
    reconstructing the table from incremental events."""
    r = _redis()
    pubsub = r.pubsub()
    await pubsub.subscribe(_ADMIN_CHANNEL)

    deadline = asyncio.get_running_loop().time() + CONNECTION_TTL_SEC
    try:
        while True:
            now = asyncio.get_running_loop().time()
            if now >= deadline:
                yield b": close\n\n"
                return
            timeout = max(0.5, min(KEEPALIVE_SEC, deadline - now))
            msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=timeout)
            if msg is None:
                yield b": keepalive\n\n"
                continue
            data = msg.get("data")
            if not isinstance(data, str):
                continue
            try:
                event = json.loads(data)
            except json.JSONDecodeError:
                continue
            line = f"event: {event.get('event', 'admin')}\n"
            payload = event.get("data") or event
            line += f"data: {json.dumps(payload, separators=(',', ':'))}\n\n"
            yield line.encode("utf-8")
    finally:
        try:
            await pubsub.unsubscribe(_ADMIN_CHANNEL)
            await pubsub.aclose()
        except Exception:
            pass
        await r.aclose()


_CATCHUP_MAX = 100  # cap the reconnect replay so a long gap can't flood one stream


def _catchup_frames(user_id: int, last_event_id: int) -> list[tuple[bytes, int]]:
    """Notifications newer than `last_event_id` for this user, as (frame, id) pairs
    in the same shape the live loop emits. Own short-lived session (the request db
    was already released at auth). Best-effort - never raises into the stream."""
    from ..database import SessionLocal
    from ..models.notification import Notification, of_a_known_category

    out: list[tuple[bytes, int]] = []
    # SessionLocal() is INSIDE the try: it sat outside, so the one failure mode
    # the docstring promises to absorb - "never raises into the stream" - was the
    # one that propagated. A raise here does not merely skip the replay, it kills
    # a live SSE connection.
    cdb = None
    try:
        cdb = SessionLocal()
        rows = (
            cdb.query(Notification)
            .filter(Notification.user_id == user_id, Notification.id > last_event_id, of_a_known_category())
            .order_by(Notification.id.asc())
            .limit(_CATCHUP_MAX)
            .all()
        )
        for n in rows:
            payload = {
                "id": n.id,
                "category": n.category.value,
                "link_url": n.link_url,
                "created_at": n.created_at.isoformat() if n.created_at else None,
                "payload": n.payload_json,
            }
            frame = (
                f"event: notification\nid: {n.id}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"
            ).encode()
            out.append((frame, n.id))
    except Exception:
        logger.warning("SSE: catch-up replay failed for user=%s", user_id, exc_info=True)
    finally:
        if cdb is not None:
            cdb.close()
    return out


async def stream_for_user(user_id: int, last_event_id: int | None = None) -> AsyncIterator[bytes]:
    """Async generator producing SSE frames. Yields:
    - any notifications newer than `last_event_id` (reconnect catch-up), replayed
      id-tagged before the live loop
    - one keepalive comment every KEEPALIVE_SEC even if no events
    - a real `data:` frame per published event
    Closes after CONNECTION_TTL_SEC."""
    r = _redis()
    pubsub = r.pubsub()
    # Subscribe BEFORE the catch-up query so an event published during it is
    # buffered by pubsub and delivered by the live loop (deduped via seen_max).
    await pubsub.subscribe(_channel(user_id))

    seen_max = last_event_id or 0
    deadline = asyncio.get_running_loop().time() + CONNECTION_TTL_SEC

    # Everything after the subscribe is inside the try: the catch-up replay
    # yields, and a client that drops during it closes the generator right
    # there - which used to skip the finally below and leak the pubsub and
    # the connection for the life of the process (audit 2026-11-08).
    try:
        if last_event_id is not None:
            for frame, fid in _catchup_frames(user_id, last_event_id):
                seen_max = max(seen_max, fid)
                yield frame

        while True:
            now = asyncio.get_running_loop().time()
            if now >= deadline:
                # Tell the client to reconnect (default per the spec is
                # 3000ms - we leave that as-is).
                yield b": close\n\n"
                return
            timeout = max(0.5, min(KEEPALIVE_SEC, deadline - now))
            msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=timeout)
            if msg is None:
                # Keepalive comment - keeps proxies from killing the connection.
                yield b": keepalive\n\n"
                continue

            data = msg.get("data")
            if not isinstance(data, str):
                continue
            try:
                event = json.loads(data)
            except json.JSONDecodeError:
                logger.warning("SSE: dropped malformed pubsub payload")
                continue

            event_id = event.get("id")
            if event_id is not None:
                if int(event_id) <= seen_max:
                    continue  # already replayed during catch-up
                seen_max = max(seen_max, int(event_id))
            payload = event.get("data") or event
            line = f"event: {event.get('event', 'notification')}\n"
            if event_id is not None:
                line += f"id: {event_id}\n"
            line += f"data: {json.dumps(payload, separators=(',', ':'))}\n\n"
            yield line.encode("utf-8")
    finally:
        try:
            await pubsub.unsubscribe(_channel(user_id))
            await pubsub.aclose()
        except Exception:
            pass
        await r.aclose()
