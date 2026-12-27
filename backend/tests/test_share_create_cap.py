"""How many shares one account may create in 15 minutes.

The cap was 60, fixed in the code and the same for an API token: a company
that lets another system send through a token stopped after the first 60 of
300 invoices at month's end, and no setting or doc named the number. It is the
admin's now (`sharing.create_limit`), a request made with an API token has its
own, higher cap (`sharing.create_limit_api_token`) and its own count, and the
refusal says the number.
"""

from __future__ import annotations

import pytest

from app.models.user import UserRole
from app.services import api_token as api_token_svc
from app.services import settings as settings_svc
from app.services import settings_registry

K = settings_svc.Keys


def test_the_defaults_are_sixty_for_a_person_and_six_hundred_for_a_token(db):
    assert settings_registry.effective(db, K.SHARE_CREATE_LIMIT) == 60
    assert settings_registry.effective(db, K.SHARE_CREATE_LIMIT_API_TOKEN) == 600


async def _send(client, headers, to: int):
    return await client.post(
        "/api/shares",
        headers=headers,
        json={"kind": "outbound", "recipients": {"user_ids": [to], "group_ids": []}, "expires_at": None},
    )


@pytest.fixture
def counting(monkeypatch):
    """conftest switches the limiter off for every test; this one is about it.
    Count as production does when Redis is away (`_local_allow` on the real
    bucket key), from an empty window."""
    from app.services import rate_limit

    monkeypatch.setattr(rate_limit, "_local_windows", {})
    monkeypatch.setattr(
        rate_limit,
        "check_ip_allowed",
        lambda bucket, ip, limit, window_sec: rate_limit._local_allow(
            rate_limit._bucket_key(bucket, ip), limit, window_sec
        ),
    )


@pytest.mark.asyncio
async def test_the_cap_is_the_admins_and_a_token_counts_on_its_own(client, db, make_user, login_as, counting):
    sender = make_user(email="emp@test.local", role=UserRole.employee, password="Pass12345678!")
    to = make_user(email="cl@test.local", role=UserRole.client).id
    settings_svc.set_value(db, key=K.SHARE_CREATE_LIMIT, value="2", actor=None)
    settings_svc.set_value(db, key=K.SHARE_CREATE_LIMIT_API_TOKEN, value="3", actor=None)
    db.commit()
    session_token, _ = await login_as("emp@test.local", "Pass12345678!")
    by_hand = {"Authorization": f"Bearer {session_token}"}
    _record, api_token = api_token_svc.create_token(db, owner=sender, name="invoices")
    db.commit()
    by_token = {"Authorization": f"Bearer {api_token}"}

    assert [(await _send(client, by_hand, to)).status_code for _ in range(3)] == [201, 201, 429]
    # The person's sending is used up; their automation's is untouched.
    assert [(await _send(client, by_token, to)).status_code for _ in range(4)] == [201, 201, 201, 429]

    refused = (await _send(client, by_token, to)).json()
    assert refused["code"] == "RATE_LIMITED"
    assert refused["details"] == {"limit": 3, "window_sec": 900}
    assert "3" in refused["error"]
