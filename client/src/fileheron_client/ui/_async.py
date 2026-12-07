"""Thread-safe UI update primitive for the CustomTkinter migration.

v0.4.0 / v0.4.3 attempted this with worker threads calling
``root.after(0, callback)`` directly. That broke sign-in on Windows:
``root.after()`` goes through ``tk.call`` which acquires Tcl's
interpreter lock, but the main thread sitting in ``wait_window()`` or
``mainloop()`` holds that lock - the worker either deadlocks waiting
for it or the scheduled callback never gets serviced.

v0.4.4 switches to the canonical Tk-threading pattern:

- Worker threads NEVER touch any Tk API. They put ``(callback, args)``
  tuples on a thread-safe ``queue.Queue``.
- The Tk main thread polls that queue every 50 ms via ``after()``.
  Pending callbacks run on the main thread inside the normal event
  loop, so widget mutations are legal.

``init_async(root)`` must be called once on the main thread after the
root is built; it kicks off the polling loop."""

from __future__ import annotations

import logging
import queue
import sys
import threading
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Optional

from ..api.client import SessionExpiredError

_log = logging.getLogger("fileheron_client.ui._async")

# Set once by AppController. When a worker raises SessionExpiredError we route
# it here (marshaled to the main thread) instead of the per-call on_failed, so
# every panel bounces back to login without special-casing it individually.
#
# The handler answers whether it DID anything. It returns False when there is
# no signed-in screen to tear down - a 401 during sign-in itself, e.g. a revoked
# API token typed into the login overlay - and the failure then goes to the
# call's own ``on_failed`` after all, so the overlay can show the server's
# reason instead of spinning forever. A handler that returns None is treated as
# having handled it (the pre-2026-09 contract).
_session_expired_handler: Optional[Callable[[], Optional[bool]]] = None
# The root whose poll loop is running, so init_async can be idempotent.
_polling_root: Any = None


def set_session_expired_handler(fn: Optional[Callable[[], Optional[bool]]]) -> None:
    global _session_expired_handler
    _session_expired_handler = fn


def _handle_session_expired(exc: Exception, on_failed: Optional[Callable[[Exception], None]]) -> None:
    """Main-thread half of _route_failure for a dead session."""
    handler = _session_expired_handler
    handled = handler() if handler is not None else False
    if handled is False and on_failed is not None:
        on_failed(exc)


def _route_failure(exc: Exception, on_failed: Optional[Callable[[Exception], None]]) -> None:
    """Marshal a worker-thread failure onto the main-thread queue. A dead
    session is intercepted and sent to the global handler; everything else
    goes to the call's own ``on_failed``."""
    if isinstance(exc, SessionExpiredError) and _session_expired_handler is not None:
        _enqueue(_handle_session_expired, (exc, on_failed))
        return
    if on_failed is not None:
        _enqueue(on_failed, (exc,))


# Module-global queue. Workers push (callback, args) tuples; the main-
# thread poller in init_async drains them. Simpler than wiring a queue
# per call site, and there's only ever one Tk main loop.
_result_q: "queue.Queue[tuple[Callable[..., Any], tuple]]" = queue.Queue()

_POLL_INTERVAL_MS = 50


def init_async(root) -> None:
    """Wire the main-thread polling loop. Idempotent per root: a second call
    for the same root does nothing. (The docstring said so before it was
    true - each call started another poll loop, audit 2026-11-08.)"""
    global _polling_root
    if _polling_root is root:
        return
    _polling_root = root

    def _poll() -> None:
        try:
            while True:
                callback, args = _result_q.get_nowait()
                try:
                    callback(*args)
                except Exception:
                    # Don't let one bad callback stall the whole queue. Caught
                    # here, the exception never reaches Tk's own handler, and
                    # with diagnostics off (the default) the logger is silent,
                    # so hand it to that handler explicitly: __main__ installs
                    # one that writes crash.log, the only post-mortem of the
                    # console-less .exe.
                    _log.exception("async callback failed")
                    _report(root, *sys.exc_info())
        except queue.Empty:
            pass
        try:
            root.after(_POLL_INTERVAL_MS, _poll)
        except RuntimeError:
            # Root was destroyed; stop polling.
            pass

    # Schedule first poll one tick out so init_async can be called
    # immediately after root construction, before any UI is built.
    root.after(_POLL_INTERVAL_MS, _poll)


def _report(root, exc_type, exc, tb) -> None:
    """Tk's callback-exception handler; never raises into the poll loop."""
    try:
        root.report_callback_exception(exc_type, exc, tb)
    except Exception:
        pass


def _enqueue(callback: Callable[..., Any], args: tuple) -> None:
    """Put a callback on the main-thread queue. Drop silently on full
    queue (never happens with the default unbounded queue, but the
    paranoia keeps this safe under future refactors)."""
    try:
        _result_q.put_nowait((callback, args))
    except queue.Full:
        _log.warning("async result queue full; dropping callback %s", callback)


def run_in_background(
    root,
    fn: Callable[[], Any],
    *,
    on_done: Optional[Callable[[Any], None]] = None,
    on_failed: Optional[Callable[[Exception], None]] = None,
) -> threading.Thread:
    """Run ``fn`` in a daemon thread. On completion, queue ``on_done``
    or ``on_failed`` for the next main-thread poll.

    ``root`` is accepted but unused in v0.4.4 (the queue is module-
    scoped) - kept in the signature so call sites don't need to change."""

    def _runner() -> None:
        try:
            result = fn()
        except Exception as exc:
            _route_failure(exc, on_failed)
            return
        if on_done is not None:
            _enqueue(on_done, (result,))

    t = threading.Thread(target=_runner, daemon=True)
    t.start()
    return t


def run_with_progress(
    root,
    fn: Callable[[Callable[[int, int], None]], Any],
    *,
    on_progress: Optional[Callable[[int, int], None]] = None,
    on_done: Optional[Callable[[Any], None]] = None,
    on_failed: Optional[Callable[[Exception], None]] = None,
) -> threading.Thread:
    """Run ``fn(_tick)`` in a daemon thread. Progress ticks marshal
    onto the main thread via the same queue. ``on_done`` /
    ``on_failed`` behave identically to ``run_in_background``.

    Progress is **coalesced**: a fast producer (e.g. a multi-GB segmented
    download reading 1 MiB chunks across several threads) would otherwise
    enqueue thousands of callbacks, and the main-thread poller drains the
    queue until empty - so it would never return to the Tk event loop and the
    UI would freeze until the transfer finished. We keep only the latest
    (done, total) with at most one flush queued, capping redraws to ~the poll
    rate while always delivering the final value."""
    state: dict[str, Any] = {"latest": None, "pending": False}
    state_lock = threading.Lock()

    def _flush() -> None:
        with state_lock:
            latest = state["latest"]
            state["pending"] = False
        if latest is not None and on_progress is not None:
            on_progress(*latest)

    def _tick(done: int, total: int) -> None:
        if on_progress is None:
            return
        with state_lock:
            state["latest"] = (done, total)
            if state["pending"]:
                return  # a flush is already queued; it'll pick up this value
            state["pending"] = True
        _enqueue(_flush, ())

    def _runner() -> None:
        try:
            result = fn(_tick)
        except Exception as exc:
            _route_failure(exc, on_failed)
            return
        if on_done is not None:
            _enqueue(on_done, (result,))

    t = threading.Thread(target=_runner, daemon=True)
    t.start()
    return t


# How often a worker queued for a transfer slot looks at its stop request.
SLOT_POLL_SECONDS = 0.25


@contextmanager
def transfer_slot(slots: threading.Semaphore, raise_if_stopped: Callable[[], None]) -> Iterator[None]:
    """Hold one of ``slots`` for the block, waiting for it in short steps and
    calling ``raise_if_stopped`` before each.

    A plain ``with slots:`` blocked until a running transfer let go, so a
    Pause or Cancel on a queued download said "Cancelling..." with every button
    disabled for as long as the two transfers ahead took - hours, for large
    files - and then took a slot only to stop; a sign-out left queued uploads
    waiting to start into a session that no longer existed. A transfer stopped
    while queued now ends at once, and never takes a slot."""
    raise_if_stopped()
    while not slots.acquire(timeout=SLOT_POLL_SECONDS):
        raise_if_stopped()
    try:
        yield
    finally:
        slots.release()
