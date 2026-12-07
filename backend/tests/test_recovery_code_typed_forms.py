"""A recovery code is read the way a person types it (audit B1-12).

Codes are minted upper-case as XXXX-XXXX and were matched byte for byte, so a
printed code typed as `k7xq-2l9p` (mobile keyboards lower-case) or `K7XQ2L9P`
(people drop the dash) answered "invalid or already used" and counted toward
the login lock - five tries and the account was locked by its own owner, who
then concluded the codes were dead. Every route that takes one matches through
`totp._match_recovery_hash`, which canonicalises first.
"""

from __future__ import annotations

import pyotp
import pytest

from app.models.user import UserRole
from app.utils.crypto import canonical_recovery_code, new_recovery_code

PW = "LongCorrectHorse123!"


async def _enrolled(client, make_user, login_as, email: str) -> tuple[dict[str, str], list[str]]:
    make_user(email=email, role=UserRole.client, password=PW)
    token, _ = await login_as(email, PW)
    headers = {"Authorization": f"Bearer {token}"}
    setup = await client.post("/api/account/2fa/setup", headers=headers)
    assert setup.status_code == 200, setup.text
    enable = await client.post(
        "/api/account/2fa/enable",
        headers=headers,
        json={"code": pyotp.TOTP(setup.json()["secret_b32"]).now(), "password": PW},
    )
    assert enable.status_code == 200, enable.text
    return headers, enable.json()["recovery_codes"]


def _typed(code: str) -> list[str]:
    bare = code.replace("-", "")
    return [code.lower(), bare, bare.lower(), f" {code[:4]} {code[5:]} "]


@pytest.mark.parametrize("typed", _typed("K7XQ-2L9P"))
def test_every_typed_form_canonicalises_to_the_minted_one(typed):
    assert canonical_recovery_code(typed) == "K7XQ-2L9P"


def test_a_minted_code_is_already_canonical():
    for _ in range(20):
        code = new_recovery_code()
        assert canonical_recovery_code(code) == code


@pytest.mark.asyncio
@pytest.mark.parametrize("form", range(4))
async def test_login_with_a_code_typed_another_way(client, make_user, login_as, form):
    _headers, codes = await _enrolled(client, make_user, login_as, f"rc{form}@test.local")
    client.cookies.clear()

    r = await client.post(
        "/api/auth/login/recovery",
        json={"email": f"rc{form}@test.local", "password": PW, "recovery_code": _typed(codes[0])[form]},
    )

    assert r.status_code == 200, r.text
    assert r.json()["access_token"]


@pytest.mark.asyncio
async def test_a_code_typed_another_way_is_still_single_use(client, make_user, login_as):
    _headers, codes = await _enrolled(client, make_user, login_as, "once@test.local")
    client.cookies.clear()
    body = {"email": "once@test.local", "password": PW}

    first = await client.post("/api/auth/login/recovery", json={**body, "recovery_code": codes[0].lower()})
    again = await client.post("/api/auth/login/recovery", json={**body, "recovery_code": codes[0]})

    assert first.status_code == 200, first.text
    assert again.status_code == 401, again.text


@pytest.mark.asyncio
async def test_turning_2fa_off_with_a_lower_case_code_without_the_dash(client, make_user, login_as):
    headers, codes = await _enrolled(client, make_user, login_as, "off@test.local")

    r = await client.post(
        "/api/account/2fa/disable",
        headers=headers,
        json={"password": PW, "code_or_recovery": codes[1].replace("-", "").lower()},
    )

    assert r.status_code == 200, r.text
    status = await client.get("/api/account/2fa/status", headers=headers)
    assert status.json()["enabled"] is False
