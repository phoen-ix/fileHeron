"""A settings save resets its process cache only AFTER the commit.

The scan guard's block cache (15 s) and the error log's capture flags (60 s)
refresh from a NEW session, which cannot see an uncommitted write. Both
`update_settings` reset the cache themselves, before the router's commit, so a
request refreshing in that gap re-read the old rows and kept them for a whole
TTL: an admin who switched the guard off watched it keep blocking - the very
thing the reset exists to prevent. The other scan-guard writers (block, release,
allow) always reset after their commit.

Asserted on the order of events in the request, not on timing: every reset must
come after a commit that followed the last settings write.
"""

from __future__ import annotations

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.models.app_setting import AppSetting
from app.models.user import UserRole
from app.services import error_log as error_log_svc
from app.services import scan_guard as guard_svc

_PW = "Pass12345678!"

_SCAN_GUARD = {
    "enabled": False,
    "signal_probe_path": True,
    "signal_api_404": False,
    "signal_auth_failure": False,
    "escalation": True,
    "network_escalation": False,
    "threshold": 3,
    "window_sec": 3600,
    "block_minutes": 60,
    "max_block_minutes": 1440,
    "min_distinct_paths": 15,
    "network_threshold": 3,
    "network_lookback_hours": 168,
    "max_new_blocks_per_min": 60,
}
_ERROR_ALERTS = {
    "enabled": False,
    "source_http_5xx": True,
    "source_http_4xx": False,
    "recipients_mode": "admins",
    "custom_recipients": [],
    "cooldown_minutes": 15,
    "max_per_hour": 20,
    "log_enabled": True,
    "capture_4xx": True,
    "http_4xx_codes": [404],
    "retention_days": 90,
}


@pytest.mark.parametrize(
    ("module", "path", "body"),
    [
        (guard_svc, "/api/admin/scan-guard", _SCAN_GUARD),
        (error_log_svc, "/api/admin/settings/error-alerts", _ERROR_ALERTS),
        (error_log_svc, "/api/admin/settings/advanced", {"updates": {"error_log.scan_capture_per_min": 30}}),
    ],
    ids=["scan-guard", "error-alerts", "advanced"],
)
@pytest.mark.asyncio
async def test_the_cache_is_reset_after_the_save_commits(make_user, client, login_as, monkeypatch, module, path, body):
    make_user(email="admin@test.local", role=UserRole.admin, password=_PW)
    token, _ = await login_as("admin@test.local", _PW)

    events: list[str] = []
    real_reset = module.reset_cache

    def _spy_reset() -> None:
        events.append("reset")
        real_reset()

    def _on_flush(session, _ctx) -> None:
        if any(isinstance(o, AppSetting) for o in (*session.new, *session.dirty, *session.deleted)):
            events.append("write")

    def _on_commit(_session) -> None:
        events.append("commit")

    monkeypatch.setattr(module, "reset_cache", _spy_reset)
    event.listen(Session, "after_flush", _on_flush)
    event.listen(Session, "after_commit", _on_commit)
    try:
        resp = await client.put(path, json=body, headers={"Authorization": f"Bearer {token}"})
    finally:
        event.remove(Session, "after_flush", _on_flush)
        event.remove(Session, "after_commit", _on_commit)

    assert resp.status_code == 200, resp.text
    assert "write" in events and "reset" in events, events
    for i, name in enumerate(events):
        if name != "reset":
            continue
        last_write = max(j for j in range(i) if events[j] == "write") if "write" in events[:i] else -1
        assert "commit" in events[last_write + 1 : i], f"the cache was reset before the save committed: {events}"
