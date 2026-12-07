"""A reported URL is stored without its #fragment.

Secret and secret-request links carry their bearer token in the fragment
(`/s#<token>`, `/r#<token>`). The SPA's 404 beacon posted vue-router's
`fullPath`, fragment included, and the beacon cut only the query, so a secret
link opened at a path the router does not match (a site URL saved with a path,
a mangled link) stored the live token in error_log - browsable, exported,
backed up (audit 2026-12-06, B5-02 / F1-05). The SPA stops sending it; the
server drops it whatever a client sends. A CSP report's URIs get the same.

A link mangled on its way (a mail client or chat app re-encoding it) carries the
`#` or `?` percent-encoded, so `%23` and `%3F` cut too. And behind a site URL
saved with a path, the mailed `/files/d/<token>` and
`/files/reset-password/<token>` match no route either: a token route's segment
is collapsed wherever it sits in the path, not only at its start.
"""

from __future__ import annotations

import pytest

LIVE = "LiveSecretTok3n_0123456789abcdef"


@pytest.fixture
def events(monkeypatch):
    from app.services import error_log, job_queue, rate_limit

    captured: list[dict] = []
    monkeypatch.setattr(job_queue, "enqueue", lambda name, **kw: captured.append(kw.get("event")))
    monkeypatch.setattr(error_log, "log_enabled_cached", lambda: True)
    monkeypatch.setattr(error_log, "capture_4xx_enabled_cached", lambda: True)
    monkeypatch.setattr(rate_limit, "check_ip_allowed", lambda *a, **kw: True)
    return captured


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reported", "stored"),
    [
        (f"/files/s#{LIVE}", "/files/s"),
        (f"/files/r#{LIVE}", "/files/r"),
        (f"/s3#{LIVE}", "/s3"),
        (f"/s/x#{LIVE}?utm=1", "/s/x"),
        (f"/nope?q=1#{LIVE}", "/nope"),
        (f"/files/s%23{LIVE}", "/files/s"),
        (f"/files/r%23{LIVE}", "/files/r"),
        (f"/nope%3Ft={LIVE}", "/nope"),
        (f"/nope%3ft={LIVE}", "/nope"),
        (f"/files/d/{LIVE}", "/files/d/:token"),
        (f"/files/reset-password/{LIVE}/x", "/files/reset-password/:token"),
    ],
)
async def test_the_404_beacon_stores_no_fragment(client, events, reported, stored):
    resp = await client.post("/api/telemetry/page-404", json={"path": reported})

    assert resp.status_code == 204
    assert events, "the beacon enqueued nothing - the gates are not open"
    assert events[0]["path"] == stored


@pytest.mark.asyncio
async def test_a_csp_report_stores_no_fragment(client, events):
    body = {
        "csp-report": {
            "document-uri": f"https://files.example/files/s#{LIVE}",
            "blocked-uri": f"https://files.example/files/r#{LIVE}",
            "effective-directive": "img-src",
        }
    }

    resp = await client.post("/api/telemetry/csp-report", json=body, headers={"content-type": "application/csp-report"})

    assert resp.status_code == 204
    assert events, "the sink enqueued nothing - the gate is not open"
    assert events[0]["path"] == "/files/s"
    assert LIVE not in events[0]["message"]
    assert "https://files.example/files/r" in events[0]["message"]


@pytest.mark.asyncio
async def test_a_csp_report_behind_a_site_path_stores_no_token(client, events):
    body = {
        "csp-report": {
            "document-uri": f"https://files.example/files/d/{LIVE}",
            "blocked-uri": f"https://files.example/files/reset-password/{LIVE}",
            "effective-directive": "img-src",
        }
    }

    resp = await client.post("/api/telemetry/csp-report", json=body, headers={"content-type": "application/csp-report"})

    assert resp.status_code == 204
    assert events, "the sink enqueued nothing - the gate is not open"
    assert events[0]["path"] == "/files/d/:token"
    assert LIVE not in events[0]["message"]
    assert "https://files.example/files/reset-password/:token" in events[0]["message"]
