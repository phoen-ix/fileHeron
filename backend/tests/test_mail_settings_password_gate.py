"""A stored mail password goes only where it already goes, unless it is typed again.

The connection-test routes refused to send the stored SMTP/IMAP secret to a
server other than the saved one without a step-up (`services/mail_test_gate.py`).
The settings PUTs did not: saving `host=mx.attacker.tld` with the password left
blank kept the stored secret, and the next test without an override, the next
queued mail or the five-minute IMAP poll then logged in there with it - in
cleartext with `tls_mode=none` (audit 2026-12-06, B4-01). A save that moves the
target now answers 422 MAIL_PASSWORD_REQUIRED unless it carries the password.
IMAP under "use my outgoing email login" cannot carry it (the form's password is
not stored there), so that save asks for the ADMIN's own password instead - the
test gate's step-up, 403 STEP_UP_REQUIRED.

Every refusal leaves an audit row naming the target: get_db rolled the refused
save back, the trace included, so a hijacked session's attempt to point the
stored secret elsewhere left nothing behind.

The test gate itself compared host, port and user only, so re-testing the saved
server with TLS switched off (or certificate checks off) sent the secret over a
weaker transport with no prompt.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.models.audit_log import AuditEventType, AuditLog
from app.models.user import UserRole
from app.services import rate_limit
from app.services import settings as s

_SPA_EN = Path(__file__).resolve().parents[2] / "frontend" / "src" / "i18n" / "locales" / "en.json"
# Bound at import, before conftest's autouse fixture stubs the throttle per test.
_REAL_CHECK_USER = rate_limit.check_user_allowed

PW = "Pass12345678!"
SMTP_SECRET = "the-orgs-real-smtp-password"
IMAP_SECRET = "the-orgs-real-imap-password"

_SMTP_SAVED = {
    "host": "mail.corp.local",
    "port": 587,
    "user": "postmaster@corp.local",
    "tls_mode": "starttls",
}
_IMAP_SAVED = {
    "enabled": True,
    "use_smtp_credentials": False,
    "host": "imap.corp.local",
    "port": 993,
    "user": "inbox@corp.local",
    "password": None,
    "tls_mode": "implicit",
    "mailbox": "INBOX",
    "post_fetch_action": "mark_read",
    "move_folder": "fileHeron/Processed",
    "notify_mode": "off",
    "require_known_sender": True,
    "tls_insecure": False,
}


async def _admin(make_user, login_as):
    make_user(email="mailgate@test.local", role=UserRole.admin, password=PW)
    token, _ = await login_as("mailgate@test.local", PW)
    return {"Authorization": f"Bearer {token}"}


def _persist(db, pairs):
    for key, value in pairs:
        s.set_value(db, key=key, value=value, actor=None)
    db.commit()


def _persist_smtp(db, *, password=SMTP_SECRET):
    _persist(
        db,
        [
            (s.Keys.SMTP_HOST, _SMTP_SAVED["host"]),
            (s.Keys.SMTP_PORT, str(_SMTP_SAVED["port"])),
            (s.Keys.SMTP_USER, _SMTP_SAVED["user"]),
            (s.Keys.SMTP_PASSWORD, password),
            (s.Keys.SMTP_TLS_MODE, _SMTP_SAVED["tls_mode"]),
            (s.Keys.SMTP_FROM_EMAIL, "files@corp.example"),
        ],
    )


def _persist_imap(db):
    _persist(
        db,
        [
            (s.Keys.IMAP_USE_SMTP_CREDENTIALS, "false"),
            (s.Keys.IMAP_HOST, _IMAP_SAVED["host"]),
            (s.Keys.IMAP_PORT, str(_IMAP_SAVED["port"])),
            (s.Keys.IMAP_USER, _IMAP_SAVED["user"]),
            (s.Keys.IMAP_PASSWORD, IMAP_SECRET),
            (s.Keys.IMAP_TLS_MODE, _IMAP_SAVED["tls_mode"]),
        ],
    )


def _stored(db, key):
    db.expire_all()
    return s.get(db, key)


def _rows(db, event: AuditEventType) -> list[dict]:
    db.expire_all()
    return [r.extra for r in db.query(AuditLog).filter(AuditLog.event_type == event.value).order_by(AuditLog.id)]


def _refused(resp, status: int, code: str) -> None:
    """The answer, and the same words the SPA shows for its code."""
    assert resp.status_code == status, resp.text
    assert resp.json()["code"] == code
    assert resp.json()["error"] == json.loads(_SPA_EN.read_text(encoding="utf-8"))["errors"][code]


# --- SMTP PUT ----------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"host": "mx.attacker.tld"},
        {"port": 2525},
        {"user": "someone-else@corp.local"},
        {"tls_mode": "none"},
        {"host": "mx.attacker.tld", "port": 2525, "tls_mode": "none"},
    ],
    ids=["host", "port", "user", "tls-off", "all"],
)
async def test_smtp_save_that_moves_the_stored_password_needs_it_again(make_user, db, client, login_as, change):
    headers = await _admin(make_user, login_as)
    _persist_smtp(db)

    resp = await client.put("/api/admin/settings/email", json=change, headers=headers)

    _refused(resp, 422, "MAIL_PASSWORD_REQUIRED")
    # Nothing of the refused save is kept.
    assert _stored(db, s.Keys.SMTP_HOST) == _SMTP_SAVED["host"]
    assert _stored(db, s.Keys.SMTP_PORT) == str(_SMTP_SAVED["port"])
    assert _stored(db, s.Keys.SMTP_USER) == _SMTP_SAVED["user"]
    assert _stored(db, s.Keys.SMTP_TLS_MODE) == _SMTP_SAVED["tls_mode"]
    # ... except the trace of the attempt, naming where it pointed.
    [row] = _rows(db, AuditEventType.smtp_config_changed)
    target = {**_SMTP_SAVED, **change}
    assert row == {
        "host": target["host"],
        "port": target["port"],
        "tls_mode": target["tls_mode"],
        "outcome": "refused_password_required",
    }


@pytest.mark.asyncio
async def test_smtp_save_that_moves_the_target_records_the_new_one(make_user, db, client, login_as):
    headers = await _admin(make_user, login_as)
    _persist_smtp(db)

    resp = await client.put(
        "/api/admin/settings/email",
        json={"host": "mail.newprovider.example", "password": "typed-now"},
        headers=headers,
    )

    assert resp.status_code == 200, resp.text
    [row] = _rows(db, AuditEventType.smtp_config_changed)
    assert (row["host"], row["port"], row["tls_mode"]) == ("mail.newprovider.example", 587, "starttls")
    assert "typed-now" not in json.dumps(row)


@pytest.mark.asyncio
async def test_the_refused_smtp_save_cannot_be_followed_by_a_test_that_leaks(
    make_user, db, client, login_as, monkeypatch
):
    """The chain from the finding: save the new host, then test with no override.
    The test then targets the SAVED server, which the refused save left alone."""
    captured: dict = {}

    async def _fake_send(_msg, **kwargs):
        captured.update(kwargs)

    import aiosmtplib

    monkeypatch.setattr(aiosmtplib, "send", _fake_send)
    headers = await _admin(make_user, login_as)
    _persist_smtp(db)

    put = await client.put(
        "/api/admin/settings/email",
        json={"host": "mx.attacker.tld", "port": 2525, "tls_mode": "none"},
        headers=headers,
    )
    test = await client.post("/api/admin/settings/email/test", json={"to": "ops@example.com"}, headers=headers)

    assert put.status_code == 422, put.text
    assert test.status_code == 200, test.text
    assert captured["hostname"] == _SMTP_SAVED["host"]


@pytest.mark.asyncio
async def test_smtp_save_with_the_password_typed_again_moves_the_target(make_user, db, client, login_as):
    headers = await _admin(make_user, login_as)
    _persist_smtp(db)

    resp = await client.put(
        "/api/admin/settings/email",
        json={"host": "mail.newprovider.example", "port": 465, "tls_mode": "implicit", "password": "typed-now"},
        headers=headers,
    )

    assert resp.status_code == 200, resp.text
    assert _stored(db, s.Keys.SMTP_HOST) == "mail.newprovider.example"
    assert _stored(db, s.Keys.SMTP_PASSWORD) == "typed-now"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"from_name": "Files"},
        {"helo_hostname": "mx.corp.example"},
        # The SPA omits `port` while the field is empty and sends the saved values
        # back unchanged; neither is a new target.
        {**_SMTP_SAVED},
        {"host": _SMTP_SAVED["host"], "user": _SMTP_SAVED["user"], "tls_mode": _SMTP_SAVED["tls_mode"]},
    ],
    ids=["from-name", "helo", "same-target", "port-omitted"],
)
async def test_smtp_save_that_keeps_the_target_needs_no_password(make_user, db, client, login_as, change):
    headers = await _admin(make_user, login_as)
    _persist_smtp(db)

    resp = await client.put("/api/admin/settings/email", json=change, headers=headers)

    assert resp.status_code == 200, resp.text
    assert _stored(db, s.Keys.SMTP_PASSWORD) == SMTP_SECRET


@pytest.mark.asyncio
async def test_switching_smtp_tls_on_is_not_a_new_target(make_user, db, client, login_as):
    """A stronger transport to the same server exposes nothing new."""
    headers = await _admin(make_user, login_as)
    _persist_smtp(db)
    _persist(db, [(s.Keys.SMTP_TLS_MODE, "none")])

    resp = await client.put("/api/admin/settings/email", json={"tls_mode": "starttls"}, headers=headers)

    assert resp.status_code == 200, resp.text
    assert _stored(db, s.Keys.SMTP_TLS_MODE) == "starttls"


@pytest.mark.asyncio
async def test_smtp_save_with_no_stored_password_needs_none(make_user, db, client, login_as):
    headers = await _admin(make_user, login_as)
    _persist_smtp(db, password=None)

    resp = await client.put("/api/admin/settings/email", json={"host": "relay.corp.local"}, headers=headers)

    assert resp.status_code == 200, resp.text
    assert _stored(db, s.Keys.SMTP_HOST) == "relay.corp.local"


# --- IMAP PUT ----------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"host": "imap.attacker.tld"},
        {"port": 143},
        {"user": "someone-else@corp.local"},
        {"tls_mode": "none"},
        {"tls_insecure": True},
    ],
    ids=["host", "port", "user", "tls-off", "cert-checks-off"],
)
async def test_imap_save_that_moves_the_stored_password_needs_it_again(make_user, db, client, login_as, change):
    headers = await _admin(make_user, login_as)
    _persist_imap(db)

    resp = await client.put("/api/admin/settings/imap", json={**_IMAP_SAVED, **change}, headers=headers)

    _refused(resp, 422, "MAIL_PASSWORD_REQUIRED")
    assert _stored(db, s.Keys.IMAP_HOST) == _IMAP_SAVED["host"]
    assert _stored(db, s.Keys.IMAP_TLS_INSECURE) is None
    [row] = _rows(db, AuditEventType.imap_config_changed)
    target = {**_IMAP_SAVED, **change}
    assert row == {
        "host": target["host"],
        "port": target["port"],
        "tls_mode": target["tls_mode"],
        "tls_insecure": target["tls_insecure"],
        "outcome": "refused_password_required",
    }


# --- IMAP under "use my outgoing email login": the admin's own password ------

_SMTP_LOGIN_TO_A_NEW_HOST = {**_IMAP_SAVED, "use_smtp_credentials": True, "host": "imap.attacker.tld"}


@pytest.mark.asyncio
async def test_the_smtp_login_to_a_new_imap_host_needs_a_step_up(make_user, db, client, login_as):
    """The finding's IMAP chain: `use_smtp_credentials` reuses the SMTP login,
    so a new IMAP host would receive the SMTP password. The form cannot carry
    it - a password sent under that setting is not stored - so the save asks
    for the admin's own password, as the connection test does."""
    headers = await _admin(make_user, login_as)
    _persist_smtp(db)
    _persist(db, [(s.Keys.IMAP_HOST, "imap.corp.local")])

    resp = await client.put(
        "/api/admin/settings/imap", json={**_SMTP_LOGIN_TO_A_NEW_HOST, "password": SMTP_SECRET}, headers=headers
    )

    _refused(resp, 403, "STEP_UP_REQUIRED")
    assert _stored(db, s.Keys.IMAP_HOST) == "imap.corp.local"
    [row] = _rows(db, AuditEventType.imap_config_changed)
    assert (row["host"], row["outcome"]) == ("imap.attacker.tld", "refused_step_up_required")


@pytest.mark.asyncio
async def test_a_wrong_step_up_password_saves_nothing(make_user, db, client, login_as):
    """The step-up commits its own failure row before it answers - which must
    not carry the refused save's writes with it."""
    headers = await _admin(make_user, login_as)
    _persist_smtp(db)
    _persist(db, [(s.Keys.IMAP_HOST, "imap.corp.local")])

    resp = await client.put(
        "/api/admin/settings/imap", json={**_SMTP_LOGIN_TO_A_NEW_HOST, "confirm_password": "not-it"}, headers=headers
    )

    assert resp.status_code == 403, resp.text
    assert resp.json()["code"] == "INVALID_PASSWORD"
    assert _stored(db, s.Keys.IMAP_HOST) == "imap.corp.local"
    assert _stored(db, s.Keys.IMAP_USE_SMTP_CREDENTIALS) is None
    [row] = _rows(db, AuditEventType.imap_config_changed)
    assert (row["host"], row["outcome"]) == ("imap.attacker.tld", "refused_invalid_password")
    assert len(_rows(db, AuditEventType.step_up_failed)) == 1


class _Counter:
    """The step-up throttle's own Redis calls, in memory."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    def incr(self, key):
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    def expire(self, key, ttl, nx=False):
        return True


@pytest.mark.asyncio
async def test_the_step_up_on_the_imap_save_is_throttled_per_user(make_user, db, client, login_as, monkeypatch):
    from app.services import settings_registry

    monkeypatch.setattr(rate_limit, "check_user_allowed", _REAL_CHECK_USER)
    counter = _Counter()
    monkeypatch.setattr(rate_limit, "get_redis", lambda: counter)
    headers = await _admin(make_user, login_as)
    _persist_smtp(db)
    _persist(db, [(s.Keys.IMAP_HOST, "imap.corp.local")])
    limit = int(settings_registry.effective(db, settings_registry.K.LOCKOUT_THRESHOLD))
    guess = {**_SMTP_LOGIN_TO_A_NEW_HOST, "confirm_password": "not-it"}

    codes = [
        (await client.put("/api/admin/settings/imap", json=guess, headers=headers)).status_code
        for _ in range(limit + 1)
    ]

    assert codes == [403] * limit + [429], codes
    assert _rows(db, AuditEventType.imap_config_changed)[-1]["outcome"] == "refused_rate_limited"
    assert _stored(db, s.Keys.IMAP_HOST) == "imap.corp.local"


@pytest.mark.asyncio
async def test_the_admins_password_moves_the_smtp_login(make_user, db, client, login_as):
    headers = await _admin(make_user, login_as)
    _persist_smtp(db)
    _persist(db, [(s.Keys.IMAP_HOST, "imap.corp.local")])

    resp = await client.put(
        "/api/admin/settings/imap", json={**_SMTP_LOGIN_TO_A_NEW_HOST, "confirm_password": PW}, headers=headers
    )

    assert resp.status_code == 200, resp.text
    assert _stored(db, s.Keys.IMAP_HOST) == "imap.attacker.tld"
    assert _stored(db, s.Keys.IMAP_USE_SMTP_CREDENTIALS) == "true"
    [row] = _rows(db, AuditEventType.imap_config_changed)
    assert (row["host"], row["outcome"]) == ("imap.attacker.tld", "allowed_after_step_up")


@pytest.mark.asyncio
async def test_switching_imap_to_the_smtp_login_needs_a_step_up(make_user, db, client, login_as):
    """Same server and user, different secret: an IMAP login set up with a
    password the caller chose must not quietly start carrying the SMTP one - a
    session could save a host it controls with a password of its own, then
    switch that host to the SMTP login."""
    headers = await _admin(make_user, login_as)
    _persist_smtp(db)
    _persist_imap(db)
    _persist(db, [(s.Keys.IMAP_USER, _SMTP_SAVED["user"])])
    switch = {**_IMAP_SAVED, "use_smtp_credentials": True}

    refused = await client.put("/api/admin/settings/imap", json=switch, headers=headers)
    _refused(refused, 403, "STEP_UP_REQUIRED")
    assert _stored(db, s.Keys.IMAP_USE_SMTP_CREDENTIALS) == "false"

    confirmed = await client.put("/api/admin/settings/imap", json={**switch, "confirm_password": PW}, headers=headers)
    assert confirmed.status_code == 200, confirmed.text
    assert _stored(db, s.Keys.IMAP_USE_SMTP_CREDENTIALS) == "true"


@pytest.mark.asyncio
async def test_imap_save_with_the_password_typed_again_moves_the_target(make_user, db, client, login_as):
    headers = await _admin(make_user, login_as)
    _persist_imap(db)

    resp = await client.put(
        "/api/admin/settings/imap",
        json={**_IMAP_SAVED, "host": "imap.newprovider.example", "password": "typed-now"},
        headers=headers,
    )

    assert resp.status_code == 200, resp.text
    assert _stored(db, s.Keys.IMAP_HOST) == "imap.newprovider.example"
    assert _stored(db, s.Keys.IMAP_PASSWORD) == "typed-now"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [{}, {"mailbox": "Archive"}, {"post_fetch_action": "move", "move_folder": "Done"}, {"enabled": False}],
    ids=["same", "mailbox", "action", "disable"],
)
async def test_imap_save_that_keeps_the_target_needs_no_password(make_user, db, client, login_as, change):
    headers = await _admin(make_user, login_as)
    _persist_imap(db)

    resp = await client.put("/api/admin/settings/imap", json={**_IMAP_SAVED, **change}, headers=headers)

    assert resp.status_code == 200, resp.text
    assert _stored(db, s.Keys.IMAP_PASSWORD) == IMAP_SECRET


@pytest.mark.asyncio
async def test_turning_imap_certificate_checks_back_on_needs_no_password(make_user, db, client, login_as):
    headers = await _admin(make_user, login_as)
    _persist_imap(db)
    _persist(db, [(s.Keys.IMAP_TLS_INSECURE, "true")])

    resp = await client.put("/api/admin/settings/imap", json={**_IMAP_SAVED, "tls_insecure": False}, headers=headers)

    assert resp.status_code == 200, resp.text
    assert _stored(db, s.Keys.IMAP_TLS_INSECURE) == "false"


# --- the connection-test gate compares the transport too ---------------------


@pytest.mark.asyncio
async def test_smtp_test_of_the_saved_server_without_tls_needs_step_up(make_user, db, client, login_as, monkeypatch):
    captured: dict = {}

    async def _fake_send(_msg, **kwargs):
        captured.update(kwargs)

    import aiosmtplib

    monkeypatch.setattr(aiosmtplib, "send", _fake_send)
    headers = await _admin(make_user, login_as)
    _persist_smtp(db)

    resp = await client.post(
        "/api/admin/settings/email/test",
        json={"to": "ops@example.com", "override": {**_SMTP_SAVED, "tls_mode": "none", "password": None}},
        headers=headers,
    )

    assert resp.status_code == 403, resp.text
    assert resp.json()["code"] == "STEP_UP_REQUIRED"
    assert not captured, "no connection may be attempted"


@pytest.mark.asyncio
async def test_imap_test_of_the_saved_server_without_cert_checks_needs_step_up(
    make_user, db, client, login_as, monkeypatch
):
    seen: dict = {}

    def _fake(_db, override=None):
        seen["override"] = override
        return {"ok": True, "error": None, "hint": None, "folders": ["INBOX"]}

    from app.services import imap_poll

    monkeypatch.setattr(imap_poll, "test_connection", _fake)
    headers = await _admin(make_user, login_as)
    _persist_imap(db)

    resp = await client.post(
        "/api/admin/settings/imap/test",
        json={
            "host": _IMAP_SAVED["host"],
            "port": _IMAP_SAVED["port"],
            "user": _IMAP_SAVED["user"],
            "password": None,
            "tls_mode": _IMAP_SAVED["tls_mode"],
            "mailbox": "INBOX",
            "tls_insecure": True,
        },
        headers=headers,
    )

    assert resp.status_code == 403, resp.text
    assert resp.json()["code"] == "STEP_UP_REQUIRED"
    assert "override" not in seen, "no connection may be attempted"
