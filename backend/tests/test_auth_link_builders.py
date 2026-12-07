"""One builder per one-time-link path, and the forced reset on the reset TTL.

`/confirm-email-change/<token>` was built in email.py twice and in the admin
users router twice, `/register/<token>` in email.py and the admin invites
router; only the reset link had a builder. Rename the SPA route and one copy is
updated - an admin's out-of-band link then 404s - and `mail_log` masking only
works on the canonical paths. `force_password_reset` likewise wrote its own
`timedelta(hours=1)` beside `auth.PASSWORD_RESET_TTL` (audit 2026-12, B6-19).
"""

from __future__ import annotations

import ast
import re
from datetime import timedelta
from pathlib import Path

import pytest

from app.services import email as email_svc
from app.services import mail_log

_REPO = Path(__file__).resolve().parents[2]
_APP = _REPO / "backend" / "app"
_ROUTER = _REPO / "frontend" / "src" / "router" / "index.ts"
TOKEN = "UkVBTC1MSVZFLVRPS0VO"

BUILDERS = (
    email_svc.password_reset_url,
    email_svc.verify_email_url,
    email_svc.register_url,
    email_svc.confirm_email_change_url,
    email_svc.cancel_email_change_url,
)


def _spa_token_routes() -> set[str]:
    return set(re.findall(r"path:\s*'(/[a-z-]+)/:token'", _ROUTER.read_text(encoding="utf-8")))


@pytest.mark.parametrize("build", BUILDERS, ids=lambda b: b.__name__)
def test_each_link_opens_an_spa_page_and_is_masked_in_the_mail_log(build):
    url = build("https://files.example.com", TOKEN)
    page, token = url.removeprefix("https://files.example.com").rsplit("/", 1)
    assert token == TOKEN
    assert page in _spa_token_routes(), f"{url} names no SPA /:token route"
    masked, redacted = mail_log.mask_sensitive(f"Open {url} to continue.")
    assert redacted and TOKEN not in (masked or "")


def test_no_link_path_is_spelled_out_beside_its_builder():
    """Every f-string that writes one of these paths sits in its builder."""
    paths = {build("", "x").rsplit("/", 1)[0] + "/" for build in BUILDERS}
    owners = {b.__name__ for b in BUILDERS}
    found = []
    for py in sorted(_APP.rglob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(fn):
                if not isinstance(node, ast.JoinedStr):
                    continue
                text = "".join(v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
                if any(p in text for p in paths) and not (py.stem == "email" and fn.name in owners):
                    found.append(f"{py.relative_to(_APP)}::{fn.name}")
    assert found == [], f"build these links with services/email.py's builders: {found}"
    # Not vacuous: the builders themselves are f-strings this scan sees.
    assert email_svc.register_url("", "x") == "/register/x"


def test_a_forced_reset_lives_as_long_as_a_requested_one(db, make_user, monkeypatch):
    from app.models.user import UserRole
    from app.services import auth as auth_svc
    from app.services import user_management as um_svc
    from app.utils.timeutil import utc_now

    admin = make_user(email="adm@test.local", role=UserRole.admin)
    target = make_user(email="t@test.local", role=UserRole.client)
    monkeypatch.setattr(auth_svc, "PASSWORD_RESET_TTL", timedelta(hours=5))

    before = utc_now()
    forced = um_svc.force_password_reset(db, actor=admin, target=target)

    assert timedelta(hours=5) <= forced.expires_at - before <= timedelta(hours=5, minutes=1)
