"""Phase 3 self-update: GitHub releases polling caches into app_settings,
the admin /system/status endpoint reads it, and update_available flips
when the cached `latest_version` differs from the running VERSION."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager

import httpx
import pytest

from app.services import release_check as rc
from app.services import settings as settings_svc
from app.utils.http_fetch import ResponseTooLargeError


class _StubResponse:
    headers: dict[str, str] = {}

    def __init__(self, payload: dict, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                "stub",
                request=None,
                response=None,  # type: ignore[arg-type]
            )

    def json(self):
        return self._payload

    async def aiter_bytes(self):
        yield json.dumps(self._payload).encode()


class _GetStub:
    """The fetch streams (utils/http_fetch.py); these stubs answer a `get`, so
    `stream` hands that answer back as the streamed response."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return None

    @asynccontextmanager
    async def stream(self, method, url, **kw):
        assert method == "GET"
        yield await self.get(url, **kw)


class _StubClient(_GetStub):
    def __init__(self, response: _StubResponse | Exception):
        self._response = response

    async def get(self, *_a, **_kw):
        if isinstance(self._response, Exception):
            raise self._response
        return self._response


@pytest.mark.asyncio
async def test_release_check_caches_on_success(db, monkeypatch):
    payload = {
        "tag_name": "v0.2.0",
        "name": "Server v0.2.0",
        "published_at": "2026-05-16T10:00:00Z",
        "body": "## Changes\n- something",
        "html_url": "https://github.com/phoen-ix/fileHeron/releases/tag/v0.2.0",
    }
    monkeypatch.setattr(rc.httpx, "AsyncClient", lambda **_kw: _StubClient(_StubResponse(payload)))
    result = await rc.release_check.__wrapped__(None)  # bypass @track_cron for unit
    assert result["ok"] is True
    assert result["latest_version"] == "v0.2.0"

    cached = rc.read_cached(db)
    assert cached["latest_version"] == "v0.2.0"
    assert cached["latest_body"] == "## Changes\n- something"
    assert cached["latest_url"].endswith("/v0.2.0")
    assert cached["last_check_at"]  # ISO timestamp
    assert cached["last_check_error"] is None


@pytest.mark.asyncio
async def test_run_check_filters_client_tags_from_list(db, monkeypatch):
    """v1.1.8: GitHub /releases returns a list ordered newest-first.
    When the most recent entries are desktop-client tags (client-v*),
    the check must skip them and pick the most recent vX.Y.Z entry."""
    payload = [
        {
            "tag_name": "client-v0.8.0",
            "html_url": "https://github.com/phoen-ix/fileHeron/releases/tag/client-v0.8.0",
            "body": "client release notes",
            "published_at": "2026-05-25T11:10:23Z",
        },
        {
            "tag_name": "client-v0.7.2",
            "html_url": "https://github.com/phoen-ix/fileHeron/releases/tag/client-v0.7.2",
            "body": "client release notes",
            "published_at": "2026-05-24T10:00:00Z",
        },
        {
            "tag_name": "v1.1.7",
            "html_url": "https://github.com/phoen-ix/fileHeron/releases/tag/v1.1.7",
            "body": "## v1.1.7\n- backend fix",
            "published_at": "2026-05-16T10:00:00Z",
        },
        {
            "tag_name": "v1.1.6",
            "html_url": "https://github.com/phoen-ix/fileHeron/releases/tag/v1.1.6",
            "body": "older backend",
            "published_at": "2026-05-01T08:00:00Z",
        },
    ]
    monkeypatch.setattr(rc.httpx, "AsyncClient", lambda **_kw: _StubClient(_StubResponse(payload)))
    result = await rc.run_check(db, manual=True)
    assert result["ok"] is True
    assert result["latest_version"] == "v1.1.7"

    cached = rc.read_cached(db)
    assert cached["latest_version"] == "v1.1.7"
    assert cached["latest_body"] == "## v1.1.7\n- backend fix"
    assert cached["latest_url"].endswith("/v1.1.7")
    assert cached["last_check_error"] is None


@pytest.mark.asyncio
async def test_run_check_no_backend_release_writes_error(db, monkeypatch):
    """When the GitHub response contains only client-v* tags (e.g. a
    fresh fork that's only published desktop builds, or per_page=30
    doesn't reach the most recent backend tag), record a clean error
    and DO NOT overwrite any previously-cached good version."""
    # Prime the cache with a known-good prior version so we can prove
    # the failure path doesn't clobber it.
    settings_svc.set_value(db, key=rc.CacheKeys.LATEST_VERSION, value="v1.1.6", actor=None)
    db.commit()

    payload = [
        {"tag_name": "client-v0.8.0", "html_url": "x", "body": "", "published_at": ""},
        {"tag_name": "client-v0.7.2", "html_url": "x", "body": "", "published_at": ""},
    ]
    monkeypatch.setattr(rc.httpx, "AsyncClient", lambda **_kw: _StubClient(_StubResponse(payload)))
    result = await rc.run_check(db, manual=True)
    assert result["ok"] is False
    assert "no backend release" in result["error"]

    cached = rc.read_cached(db)
    # Prior good value preserved - _write_cache(version=None) doesn't
    # overwrite the kv.
    assert cached["latest_version"] == "v1.1.6"
    assert cached["last_check_error"] and "no backend release" in cached["last_check_error"]
    # last_success_at must NOT advance - failures should retry next hour.
    assert cached["last_success_at"] is None


@pytest.mark.asyncio
async def test_run_check_legacy_single_object_response_still_works(db, monkeypatch):
    """Admins overriding ``updates.api_url`` to a fork's
    ``/releases/latest`` get a single dict back, not a list. The
    auto-detect wraps it in a one-element list so the filter still
    finds the (single) backend tag. Backwards-compat path."""
    payload = {
        "tag_name": "v1.1.8",
        "html_url": "https://example.com/fork/releases/tag/v1.1.8",
        "body": "fork-specific notes",
        "published_at": "2026-05-25T12:00:00Z",
    }
    monkeypatch.setattr(rc.httpx, "AsyncClient", lambda **_kw: _StubClient(_StubResponse(payload)))
    settings_svc.set_value(
        db,
        key=settings_svc.Keys.UPDATES_API_URL,
        value="https://example.com/fork/releases/latest",
        actor=None,
    )
    db.commit()

    result = await rc.run_check(db, manual=True)
    assert result["ok"] is True
    assert result["latest_version"] == "v1.1.8"

    cached = rc.read_cached(db)
    assert cached["latest_version"] == "v1.1.8"
    assert cached["latest_body"] == "fork-specific notes"


@pytest.mark.asyncio
async def test_release_check_records_upstream_failure(db, monkeypatch):
    monkeypatch.setattr(
        rc.httpx,
        "AsyncClient",
        lambda **_kw: _StubClient(httpx.ConnectError("network down")),
    )
    result = await rc.release_check.__wrapped__(None)
    assert result["ok"] is False
    assert "network down" in result["error"]

    cached = rc.read_cached(db)
    # No version overwrite on failure - last successful version stays.
    # (here there was no prior version, so it remains None.)
    assert cached["latest_version"] is None
    assert cached["last_check_error"]
    assert cached["last_check_at"]  # always set, even on failure


@pytest.mark.asyncio
async def test_url_override_is_used(db, monkeypatch):
    """When the admin sets `updates.api_url`, the cron + on-demand both
    GET that URL instead of the default upstream."""
    captured: dict[str, str] = {}

    class _CapturingClient(_GetStub):
        async def get(self, url, **_kw):
            captured["url"] = url
            return _StubResponse(
                {
                    "tag_name": "v9.9.9",
                    "html_url": "https://example.com/r",
                    "body": "x",
                    "published_at": "2026-05-16T10:00:00Z",
                }
            )

    monkeypatch.setattr(rc.httpx, "AsyncClient", lambda **_kw: _CapturingClient())
    settings_svc.set_value(
        db,
        key=settings_svc.Keys.UPDATES_API_URL,
        value="https://example.com/fork/releases/latest",
        actor=None,
    )
    db.commit()

    await rc.run_check(db, manual=True)
    assert captured["url"] == "https://example.com/fork/releases/latest"


# NOTE (v1.28.0): release_check no longer self-gates on check_mode or a 24h
# "too_soon" guard - cadence/enable is owned by the cron scheduler + dispatcher
# (see test_cron_schedule / test_cron_dispatch). The old manual-mode and
# too_soon tests were removed; the cache-timer behaviour below still holds.


@pytest.mark.asyncio
async def test_failure_does_not_advance_success_timer(db, monkeypatch):
    """A failed check writes last_check_at but NOT last_success_at, so
    the next hourly tick still tries again instead of waiting 24h."""
    import httpx

    monkeypatch.setattr(
        rc.httpx,
        "AsyncClient",
        lambda **_kw: _StubClient(httpx.ConnectError("upstream down")),
    )

    # First attempt fails.
    r1 = await rc.run_check(db, manual=False)
    assert r1["ok"] is False
    assert settings_svc.get(db, rc.CacheKeys.LAST_CHECK_AT)  # was set
    assert settings_svc.get(db, rc.CacheKeys.LAST_SUCCESS_AT) is None  # was NOT

    # Second attempt: should still run (not too_soon), still fails.
    r2 = await rc.run_check(db, manual=False)
    assert r2["ok"] is False
    # _too_soon would have returned True if it read last_check_at.


@pytest.mark.asyncio
async def test_success_advances_both_timers(db, monkeypatch):
    """A successful check advances both last_check_at AND last_success_at."""
    monkeypatch.setattr(
        rc.httpx,
        "AsyncClient",
        lambda **_kw: _StubClient(
            _StubResponse(
                {
                    "tag_name": "v9.9.9",
                    "html_url": "https://example.com/r",
                    "body": "",
                    "published_at": "",
                }
            )
        ),
    )

    r1 = await rc.run_check(db, manual=False)
    assert r1["ok"] is True
    assert settings_svc.get(db, rc.CacheKeys.LAST_CHECK_AT)
    assert settings_svc.get(db, rc.CacheKeys.LAST_SUCCESS_AT)


@pytest.mark.asyncio
async def test_manual_run_always_fetches(db, monkeypatch):
    """Cadence moved to the cron scheduler in v1.28.0; run_check has had no
    mode gate and no 24h guard since, whatever its docstring said."""
    called = {"n": 0}

    class _Stub(_GetStub):
        async def get(self, *_a, **_kw):
            called["n"] += 1
            return _StubResponse(
                {
                    "tag_name": "v0.0.1",
                    "html_url": "x",
                    "body": "",
                    "published_at": "",
                }
            )

    monkeypatch.setattr(rc.httpx, "AsyncClient", lambda **_kw: _Stub())
    from datetime import datetime, timezone

    settings_svc.set_value(
        db,
        key=rc.CacheKeys.LAST_CHECK_AT,
        value=datetime.now(tz=timezone.utc).replace(tzinfo=None).isoformat(),
        actor=None,
    )
    db.commit()

    result = await rc.run_check(db, manual=True)
    assert result["ok"] is True
    assert result["latest_version"] == "v0.0.1"
    assert called["n"] == 1


@pytest.mark.asyncio
async def test_new_version_dispatches_to_all_admins_once(db, make_user, monkeypatch):
    """First sighting of a new tag → notification rows for every
    non-disabled admin. Second sighting of the SAME tag → zero
    additional rows (dedup via `release.notified_version`)."""
    from app.models.notification import Notification, NotificationCategory
    from app.models.user import UserRole

    a1 = make_user(email="adm1@test.local", role=UserRole.admin)
    a2 = make_user(email="adm2@test.local", role=UserRole.admin)
    _client = make_user(email="cli@test.local")  # not admin → no notification

    monkeypatch.setattr(
        rc.httpx,
        "AsyncClient",
        lambda **_kw: _StubClient(
            _StubResponse(
                {
                    "tag_name": "v99.99.99",
                    "html_url": "https://example.com/r",
                    "body": "",
                    "published_at": "",
                }
            )
        ),
    )
    r1 = await rc.run_check(db, manual=True)
    assert r1["admins_notified"] == 2

    notifs = db.query(Notification).filter(Notification.category == NotificationCategory.release_available).all()
    assert {n.user_id for n in notifs} == {a1.id, a2.id}

    # Second poll with the same tag → no new notifications.
    r2 = await rc.run_check(db, manual=True)
    assert r2["admins_notified"] == 0
    notifs2 = db.query(Notification).filter(Notification.category == NotificationCategory.release_available).all()
    assert len(notifs2) == 2  # unchanged


@pytest.mark.asyncio
async def test_no_notification_when_target_equals_running(db, make_user, monkeypatch):
    """If the upstream `latest` matches the running VERSION, skip the
    notification fan-out - you don't notify admins about their own
    deployed version."""
    from app import version as version_mod
    from app.models.notification import Notification, NotificationCategory
    from app.models.user import UserRole

    make_user(email="adm@test.local", role=UserRole.admin)

    # v1.1.8: pin both the running version and the upstream tag to a
    # v-prefixed value so the backend-tag regex accepts it. The pattern
    # is ``v\d+\.\d+\.\d+`` with NO ``^`` - anchoring comes from the
    # ``fullmatch`` at each call site. The test's placeholder
    # ``0.0.0-dev`` wouldn't match.
    monkeypatch.setattr(version_mod, "VERSION", "v1.1.7")
    monkeypatch.setattr(
        rc.httpx,
        "AsyncClient",
        lambda **_kw: _StubClient(
            _StubResponse(
                {
                    "tag_name": "v1.1.7",
                    "html_url": "https://example.com/r",
                    "body": "",
                    "published_at": "",
                }
            )
        ),
    )
    r = await rc.run_check(db, manual=True)
    assert r["admins_notified"] == 0
    n = db.query(Notification).filter(Notification.category == NotificationCategory.release_available).count()
    assert n == 0


@pytest.mark.asyncio
async def test_system_status_flags_update_available(client, db, make_user, login_as, monkeypatch):
    admin = make_user(email="admin@test.local", role="admin")  # type: ignore[arg-type]
    # The role enum needs UserRole.admin; the factory accepts the enum but
    # also a string via Pydantic's strict mode. Use the enum to be safe.
    from app.models.user import UserRole

    admin.role = UserRole.admin
    db.add(admin)
    db.commit()

    token, cookies = await login_as("admin@test.local", "TestPassword123!")
    headers = {"Authorization": f"Bearer {token}"}
    # httpx 0.28+ deprecates per-request cookies=; AsyncClient's jar
    # already holds fh_refresh from login_as, so the kwarg was redundant.
    _ = cookies

    # No cache yet → update_available should be False whatever the running
    # version is (the test runner's image bakes its own VERSION).
    r = await client.get("/api/admin/system/status", headers=headers)
    assert r.status_code == 200, r.text
    v = r.json()["version"]
    running = v["running"]
    assert running  # any non-empty value the image was built with
    assert v["latest"] is None
    assert v["update_available"] is False

    # Prime the cache with a release NEWER than anything running, re-hit. (This
    # used f"v999.{running}", which is not a release tag at all - the cache only
    # ever holds tags that passed RELEASE_TAG_RE.)
    fake_latest = "v999.0.0"
    settings_svc.set_value(db, key=rc.CacheKeys.LATEST_VERSION, value=fake_latest, actor=None)
    settings_svc.set_value(db, key=rc.CacheKeys.LAST_CHECK_AT, value="2026-05-16T10:00:00", actor=None)
    db.commit()

    r = await client.get("/api/admin/system/status", headers=headers)
    v = r.json()["version"]
    assert v["latest"] == fake_latest
    assert v["update_available"] is True


def test_html_release_url_for_tag_default_repo(db):
    # The default configured URL targets api.github.com/repos/phoen-ix/fileHeron.
    assert rc.html_release_url_for_tag(db, "v1.2.4") == "https://github.com/phoen-ix/fileHeron/releases/tag/v1.2.4"


def test_html_release_url_for_tag_respects_configured_repo(db):
    settings_svc.set_value(
        db,
        key=settings_svc.Keys.UPDATES_API_URL,
        value="https://api.github.com/repos/acme/widgets/releases/latest",
        actor=None,
    )
    db.commit()
    assert rc.html_release_url_for_tag(db, "v2.0.0") == "https://github.com/acme/widgets/releases/tag/v2.0.0"


def test_html_release_url_for_tag_none_for_dev_or_missing(db):
    # The source-tree placeholder isn't a vX.Y.Z tag → no link.
    assert rc.html_release_url_for_tag(db, "0.0.0-dev") is None
    assert rc.html_release_url_for_tag(db, None) is None


def test_html_release_url_for_tag_none_for_non_github_mirror(db):
    settings_svc.set_value(
        db,
        key=settings_svc.Keys.UPDATES_API_URL,
        value="https://git.internal.example/api/v3/repos/acme/widgets/releases",
        actor=None,
    )
    db.commit()
    assert rc.html_release_url_for_tag(db, "v1.0.0") is None


def test_html_release_url_for_tag_none_for_a_suffixed_tag(db):
    """The three RELEASE_TAG_RE call sites must agree. This one used ``match``,
    so it minted a changelog link for a tag the update endpoint refuses."""
    assert rc.html_release_url_for_tag(db, "v1.2.3-rc1") is None


# --- which failure was it? ---------------------------------------------------
#
# `_select_backend_release` returns None for two unrelated faults. Reporting
# them with one message cost a real diagnosis on 2026-08-17: GitHub's list
# endpoint answered 200 with `[]` and the product said "no backend release
# (vX.Y.Z) in GitHub response", which reads as a claim about the repo's tags.


@pytest.mark.asyncio
async def test_an_empty_release_list_is_reported_as_an_upstream_fault(db, monkeypatch):
    settings_svc.set_value(db, key=rc.CacheKeys.LATEST_VERSION, value="v2.13.4", actor=None)
    db.commit()
    monkeypatch.setattr(rc.httpx, "AsyncClient", lambda **_kw: _StubClient(_StubResponse([])))

    result = await rc.run_check(db, manual=True)
    assert result["ok"] is False
    assert "0 releases" in result["error"]
    # Must NOT blame the repo's tags: that is the other fault.
    assert "no backend release" not in result["error"]

    cached = rc.read_cached(db)
    assert cached["latest_version"] == "v2.13.4"
    assert cached["last_success_at"] is None


@pytest.mark.asyncio
async def test_a_non_matching_response_names_the_count_and_newest_tag(db, monkeypatch):
    """The `/releases/latest` override handing back a `client-v*` tag - the
    permanent version of this failure. The message has to carry the evidence
    that separates it from an upstream blip."""
    settings_svc.set_value(
        db,
        key=settings_svc.Keys.UPDATES_API_URL,
        value="https://api.github.com/repos/phoen-ix/fileHeron/releases/latest",
        actor=None,
    )
    db.commit()
    monkeypatch.setattr(
        rc.httpx,
        "AsyncClient",
        lambda **_kw: _StubClient(
            _StubResponse(
                {
                    "tag_name": "client-v1.4.4",
                    "html_url": "https://github.com/.../client-v1.4.4",
                    "body": "",
                    "published_at": "",
                }
            )
        ),
    )

    result = await rc.run_check(db, manual=True)
    assert result["ok"] is False
    assert "no backend release" in result["error"]
    assert "client-v1.4.4" in result["error"]
    assert "1 release(s)" in result["error"]


def test_a_payload_that_is_not_a_release_list_carries_no_candidates():
    """`_candidates` is what lets the two faults be told apart, so the shapes
    that must read as "nothing came back" are pinned here."""
    assert rc._candidates([]) == []
    assert rc._candidates(None) == []
    assert rc._candidates(["not-a-dict", 7]) == []
    assert rc._candidates({"tag_name": "v1.0.0"}) == [{"tag_name": "v1.0.0"}]
    assert len(rc._candidates([{"a": 1}, "junk", {"b": 2}])) == 2


# --- what went wrong upstream? -----------------------------------------------
#
# `f"{type(e).__name__}: {str(e)[:200]}"` was the whole message. httpx timeout
# exceptions stringify EMPTY, so the admin page showed a bare "ReadTimeout: " -
# seen in production 2026-08-17.


@pytest.mark.parametrize(
    "exc",
    [
        httpx.ReadTimeout(""),
        httpx.ConnectTimeout(""),
        httpx.PoolTimeout(""),
    ],
)
def test_a_timeout_names_the_budget_instead_of_trailing_a_colon(exc):
    msg = rc._describe_upstream_error(exc)
    assert str(rc._HTTP_TIMEOUT_SEC) in msg
    assert type(exc).__name__ in msg
    assert not msg.rstrip().endswith(":")


def test_every_upstream_error_message_says_something_after_the_colon():
    """The actual defect was a message whose informative half was empty. Pinned
    generically so a new branch cannot reintroduce it."""
    cases = [
        httpx.ReadTimeout(""),
        httpx.ConnectError(""),
        httpx.ConnectError("Name or service not known"),
        httpx.HTTPStatusError("stub", request=None, response=None),  # type: ignore[arg-type]
        ValueError(""),
        RuntimeError("boom"),
        ResponseTooLargeError(8 * 1024 * 1024),
    ]
    for exc in cases:
        msg = rc._describe_upstream_error(exc)
        assert msg, f"{type(exc).__name__} produced no message at all"
        head, _, tail = msg.partition(":")
        assert head.strip(), msg
        if _:
            assert tail.strip(), f"nothing after the colon for {type(exc).__name__}: {msg!r}"


def test_a_403_says_whether_the_rate_limit_is_the_reason():
    """403 is the one that decides between "wait" and "fix your config", and
    GitHub answers the question in a header."""
    limited = httpx.Response(403, headers={"x-ratelimit-remaining": "0"}, request=httpx.Request("GET", "https://x/y"))
    msg = rc._describe_upstream_error(httpx.HTTPStatusError("f", request=limited.request, response=limited))
    assert "403" in msg and "rate limit exhausted" in msg

    plain = httpx.Response(403, headers={"x-ratelimit-remaining": "57"}, request=httpx.Request("GET", "https://x/y"))
    msg2 = rc._describe_upstream_error(httpx.HTTPStatusError("f", request=plain.request, response=plain))
    assert "403" in msg2 and "rate limit exhausted" not in msg2


def test_a_404_points_at_the_setting_that_causes_it():
    resp = httpx.Response(404, request=httpx.Request("GET", "https://x/y"))
    msg = rc._describe_upstream_error(httpx.HTTPStatusError("f", request=resp.request, response=resp))
    assert "404" in msg and "updates.api_url" in msg


def test_the_ssrf_guard_refusal_keeps_its_own_code():
    """`assert_public_http_url` raises inside the try, so its AppError was
    flattened to "AppError: ..." and the code - the actionable part - was lost."""
    from app.middleware.errors import AppError

    msg = rc._describe_upstream_error(AppError(400, "URL_BLOCKED", "Host resolves to a non-routable address."))
    assert msg.startswith("URL_BLOCKED:")
    assert "non-routable" in msg


@pytest.mark.asyncio
async def test_a_timeout_reaches_the_cache_in_readable_form(db, monkeypatch):
    """End to end: the string an admin actually sees on the version card."""
    monkeypatch.setattr(rc.httpx, "AsyncClient", lambda **_kw: _StubClient(httpx.ReadTimeout("")))
    result = await rc.run_check(db, manual=True)
    assert result["ok"] is False
    assert result["error"] == rc.read_cached(db)["last_check_error"]
    assert "did not respond within" in result["error"]
    assert result["error"] != "ReadTimeout: "


# --- can the cron go red? ----------------------------------------------------


@pytest.mark.asyncio
async def test_a_scheduled_failure_counts_and_a_manual_one_does_not(db, monkeypatch):
    """An operator watching an outage presses "Check now" repeatedly. Those
    clicks are not evidence that the check is broken, and must not push it over
    the threshold."""
    monkeypatch.setattr(
        rc.httpx,
        "AsyncClient",
        lambda **_kw: _StubClient(httpx.ConnectError("upstream down")),
    )

    await rc.run_check(db, manual=False)
    assert settings_svc.get_int(db, rc.CacheKeys.CONSECUTIVE_FAILURES, 0) == 1

    for _ in range(5):
        await rc.run_check(db, manual=True)
    assert settings_svc.get_int(db, rc.CacheKeys.CONSECUTIVE_FAILURES, 0) == 1

    await rc.run_check(db, manual=False)
    assert settings_svc.get_int(db, rc.CacheKeys.CONSECUTIVE_FAILURES, 0) == 2


@pytest.mark.asyncio
async def test_a_success_resets_the_failure_counter(db, monkeypatch):
    settings_svc.set_value(db, key=rc.CacheKeys.CONSECUTIVE_FAILURES, value="7", actor=None)
    db.commit()
    monkeypatch.setattr(
        rc.httpx,
        "AsyncClient",
        lambda **_kw: _StubClient(
            _StubResponse(
                {
                    "tag_name": "v9.9.9",
                    "html_url": "https://example.com/r",
                    "body": "",
                    "published_at": "",
                }
            )
        ),
    )

    result = await rc.run_check(db, manual=False)
    assert result["ok"] is True
    assert settings_svc.get_int(db, rc.CacheKeys.CONSECUTIVE_FAILURES, 0) == 0


@pytest.mark.asyncio
async def test_one_failing_tick_is_not_persistent_and_two_are(db, monkeypatch):
    """The signal `track_cron` reads. One bad tick stays quiet; the second
    reports failure. Asserted against the real threshold constant, because the
    number is the invariant - re-deriving it here would pin nothing."""
    monkeypatch.setattr(
        rc.httpx,
        "AsyncClient",
        lambda **_kw: _StubClient(httpx.ConnectError("upstream down")),
    )

    for tick in range(1, rc._PERSISTENT_FAILURE_TICKS):
        result = await rc.release_check.__wrapped__(None)
        assert rc.CRON_FAILED_KEY not in result, f"tick {tick} should stay quiet"

    result = await rc.release_check.__wrapped__(None)
    assert result[rc.CRON_FAILED_KEY] is True
    assert result["ok"] is False


# --- audit 2026-09-24: an update is an UPGRADE -------------------------------


def test_is_newer_orders_versions_not_strings():
    assert rc.is_newer("v2.10.0", "v2.9.9")
    assert not rc.is_newer("v2.17.1", "v2.17.2")
    assert not rc.is_newer("v2.17.2", "v2.17.2")
    # A dev build has no order: any release differs from it (the old reading).
    assert rc.is_newer("v2.17.2", "0.0.0-dev")
    assert not rc.is_newer("v2.18.0-rc1", "v2.0.0")
    assert not rc.is_newer(None, "v2.0.0")


@pytest.mark.asyncio
async def test_the_highest_version_wins_not_the_first_listed(db, monkeypatch):
    """GitHub lists releases by creation date. A backport published after a
    newer release comes FIRST, and "the first match" offered it as the update."""
    monkeypatch.setattr(
        rc.httpx,
        "AsyncClient",
        lambda **_kw: _StubClient(
            _StubResponse(
                [  # type: ignore[arg-type]
                    {"tag_name": "v2.16.3", "html_url": "u1", "body": "", "published_at": ""},
                    {"tag_name": "client-v1.4.6", "html_url": "c", "body": "", "published_at": ""},
                    {"tag_name": "v2.17.2", "html_url": "u2", "body": "", "published_at": ""},
                    {"tag_name": "v2.18.0", "html_url": "u3", "body": "", "published_at": "", "prerelease": True},
                ]
            )
        ),
    )
    r = await rc.run_check(db, manual=True)
    assert r["latest_version"] == "v2.17.2"


@pytest.mark.asyncio
async def test_no_notification_for_an_older_release(db, make_user, monkeypatch):
    from app import version as version_mod
    from app.models.user import UserRole

    make_user(email="adm@test.local", role=UserRole.admin)
    monkeypatch.setattr(version_mod, "VERSION", "v2.17.2")
    monkeypatch.setattr(
        rc.httpx,
        "AsyncClient",
        lambda **_kw: _StubClient(
            _StubResponse({"tag_name": "v2.17.1", "html_url": "u", "body": "", "published_at": ""})
        ),
    )
    r = await rc.run_check(db, manual=True)
    assert r["admins_notified"] == 0


@pytest.mark.asyncio
async def test_a_lagging_cache_does_not_offer_a_downgrade(client, db, make_user, login_as, monkeypatch):
    """The host was upgraded (deploy.sh) before the daily check ran, so the
    cache still names the version it replaced."""
    from app import version as version_mod
    from app.models.user import UserRole

    make_user(email="admin@test.local", role=UserRole.admin)
    token, _cookies = await login_as("admin@test.local", "TestPassword123!")
    monkeypatch.setattr(version_mod, "VERSION", "v2.17.2")
    settings_svc.set_value(db, key=rc.CacheKeys.LATEST_VERSION, value="v2.17.1", actor=None)
    db.commit()

    r = await client.get("/api/admin/system/status", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    assert r.json()["version"]["update_available"] is False


# --- release channels: a tag is published as a pre-release first ------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("channel", "offered", "prerelease"), [("stable", "v2.17.2", False), ("testing", "v2.18.0", True)]
)
async def test_the_channel_decides_whether_a_pre_release_is_offered(db, monkeypatch, channel, offered, prerelease):
    settings_svc.set_value(db, key=settings_svc.Keys.UPDATES_CHANNEL, value=channel, actor=None)
    db.commit()
    payload = [
        {"tag_name": "v2.18.0", "html_url": "u3", "body": "", "published_at": "", "prerelease": True},
        {"tag_name": "v2.19.0", "html_url": "u4", "body": "", "published_at": "", "draft": True},
        {"tag_name": "v2.17.2", "html_url": "u2", "body": "", "published_at": ""},
        {"tag_name": "v2.16.3", "html_url": "u1", "body": "", "published_at": ""},
    ]
    monkeypatch.setattr(rc.httpx, "AsyncClient", lambda **_kw: _StubClient(_StubResponse(payload)))  # type: ignore[arg-type]

    r = await rc.run_check(db, manual=True)
    assert r["latest_version"] == offered
    cached = rc.read_cached(db)
    assert (cached["latest_version"], cached["latest_prerelease"]) == (offered, prerelease)


@pytest.mark.asyncio
async def test_on_stable_only_pre_releases_is_a_named_miss(db, monkeypatch):
    payload = [{"tag_name": "v2.18.0", "html_url": "u", "body": "", "published_at": "", "prerelease": True}]
    monkeypatch.setattr(rc.httpx, "AsyncClient", lambda **_kw: _StubClient(_StubResponse(payload)))  # type: ignore[arg-type]

    r = await rc.run_check(db, manual=True)
    assert r["ok"] is False
    assert "stable channel skips pre-releases" in r["error"]
    assert rc.read_cached(db)["latest_prerelease"] is False


# --- the release page link (B7-03) ------------------------------------------

_FORK_MIRROR = "https://mirror.example.test/releases"
_FORK_API = "https://api.github.com/repos/acme/widgets/releases"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "html_url", "kept"),
    [
        (None, "https://github.com/phoen-ix/fileHeron/releases/tag/v9.9.9", True),
        (None, "https://github.com/PHOEN-IX/fileheron/releases/tag/v9.9.9", True),
        (None, "javascript:alert(document.domain)", False),
        (None, "http://github.com/phoen-ix/fileHeron/releases/tag/v9.9.9", False),
        (None, "https://evil.example/phoen-ix/fileHeron/releases/tag/v9.9.9", False),
        (None, "https://github.com.evil.example/phoen-ix/fileHeron/releases/tag/v9.9.9", False),
        (None, "https://github.com/someone-else/fileHeron/releases/tag/v9.9.9", False),
        (None, "https://github.com/phoen-ix/fileHeron/issues/1", False),
        (_FORK_API, "https://github.com/acme/widgets/releases/tag/v9.9.9", True),
        (_FORK_API, "https://github.com/phoen-ix/fileHeron/releases/", False),
        (_FORK_MIRROR, "https://mirror.example.test/notes/v9.9.9", True),
        (_FORK_MIRROR, "javascript:alert(document.domain)", False),
        (_FORK_MIRROR, "data:text/html,<script>alert(1)</script>", False),
        (_FORK_MIRROR, None, False),
    ],
)
async def test_only_an_https_release_page_of_the_source_is_linked_and_mailed(
    db, make_user, monkeypatch, source, html_url, kept
):
    """The URL is saved without the password, and the `html_url` its answer
    carried was cached as is, linked on /admin/system and mailed to every admin
    as the "Release notes on GitHub" button: a link of the source's choosing in
    the product's own mail. Only https is kept, and from a GitHub API source only
    a page of that repository's releases."""
    from app import version as version_mod
    from app.models.notification import Notification, NotificationCategory
    from app.models.user import UserRole

    make_user(email="adm-link@test.local", role=UserRole.admin)
    monkeypatch.setattr(version_mod, "VERSION", "v1.0.0")
    if source:
        settings_svc.set_value(db, key=settings_svc.Keys.UPDATES_API_URL, value=source, actor=None)
        db.commit()

    async def fetch(_url):
        return [{"tag_name": "v9.9.9", "html_url": html_url, "body": "", "published_at": ""}]

    monkeypatch.setattr(rc, "_fetch_releases", fetch)
    assert (await rc.run_check(db, manual=True))["latest_version"] == "v9.9.9"
    assert rc.read_cached(db)["latest_url"] == (html_url if kept else None)
    (sent,) = db.query(Notification).filter(Notification.category == NotificationCategory.release_available).all()
    assert sent.payload_json["release_url"] == (html_url if kept else "")


# --- an upstream answer is untrusted (audit B7-07) -----------------------------


@pytest.mark.asyncio
async def test_malformed_fields_are_dropped_and_the_check_does_not_raise(db, monkeypatch):
    """A mirror answered `body: 7` (TypeError at the clip), a dict or a 70 KB
    string for `published_at` (refused at the bind); `run_check` raised, so
    "Check now" and a channel save answered 500."""
    huge = "x" * 70_000
    payload = [
        {
            "tag_name": "v2.99.0",
            "body": 7,
            "published_at": {"a": 1},
            "html_url": "https://github.com/phoen-ix/fileHeron/releases/" + huge,
        },
        {"tag_name": "v2.98.0", "body": ["x"], "published_at": huge, "html_url": 5},
    ]
    monkeypatch.setattr(rc.httpx, "AsyncClient", lambda **_kw: _StubClient(_StubResponse(payload)))
    result = await rc.run_check(db, manual=True)
    assert result["ok"] is True
    assert result["latest_version"] == "v2.99.0"
    cached = rc.read_cached(db)
    assert cached["latest_body"] is None
    assert cached["latest_published_at"] is None
    assert cached["latest_url"] is None
    assert cached["last_check_error"] is None


@pytest.mark.parametrize(
    "tag",
    [
        "v1.2." + "9" * 5000,  # int() raises past 4300 digits
        "v1.2.٣",  # an Arabic-Indic digit that \d matched
        "v1234567890.0.0",
    ],
)
def test_a_tag_outside_the_ascii_bounded_shape_is_not_a_release(tag):
    assert rc.version_key(tag) is None
    assert rc.RELEASE_TAG_RE.fullmatch("v123456789.0.0")


@pytest.mark.asyncio
async def test_a_no_match_message_does_not_echo_an_unbounded_tag(db, monkeypatch):
    payload = [{"tag_name": "client-" + "x" * 70_000}, {"tag_name": {"not": "a string"}}]
    monkeypatch.setattr(rc.httpx, "AsyncClient", lambda **_kw: _StubClient(_StubResponse(payload)))
    result = await rc.run_check(db, manual=True)
    assert result["ok"] is False
    assert "(newest: ?)" in result["error"]
    assert len(rc.read_cached(db)["last_check_error"]) < 2000


@pytest.mark.asyncio
async def test_an_unforeseen_answer_shape_is_a_failed_check_not_a_raise(db, monkeypatch):
    def _boom(*_a, **_kw):
        raise TypeError("unforeseen")

    monkeypatch.setattr(rc, "_select_backend_release", _boom)
    monkeypatch.setattr(rc.httpx, "AsyncClient", lambda **_kw: _StubClient(_StubResponse([{"tag_name": "v1.0.0"}])))
    result = await rc.release_check.__wrapped__(None)
    assert result["ok"] is False
    assert result["error"] == "unreadable upstream answer - TypeError: unforeseen"
    assert rc.read_cached(db)["last_check_error"] == result["error"]


# --- B7-12: the release URL's DNS lookup stays off the event loop -----------------


@pytest.mark.asyncio
async def test_the_release_url_resolves_off_the_event_loop(monkeypatch):
    """The SSRF guard's getaddrinfo blocks for the resolver's whole timeout when
    DNS is down, and "Check now" and a channel save await `_fetch_releases` on
    the backend's one event loop: every download and API call stalled with it."""
    import asyncio
    import socket

    on_loop: list[bool] = []

    def _resolve(*_a, **_kw):
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))]

    async def _fetch(*_a, **_kw):
        return []

    monkeypatch.setattr("app.utils.net.socket.getaddrinfo", _resolve)
    monkeypatch.setattr(rc, "fetch_json_capped", _fetch)
    assert await rc._fetch_releases("https://releases.example/api") == []
    assert on_loop == [False]
