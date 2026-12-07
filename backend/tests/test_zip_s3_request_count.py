"""A bulk ZIP asks the object store about its members in bulk (audit B2-11).

`downloadable_files` checked every member with its own S3 HEAD, one after the
other: a 5,000-file folder share paid 5,000 sequential requests before the ZIP
URL was minted, again before the archive's first byte and again on every Range
resume - minutes, holding a threadpool worker, until a proxy gave up. The check
itself stays (a member that fails to open mid-stream corrupts the archive); it
is now one listing page per 1,000 members, and the two pre-flights stop at the
first member present.
"""

from __future__ import annotations

import logging
import random

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from app.models.file import File, FileState
from app.models.share import Share, ShareKind, ShareState
from app.models.user import UserRole
from app.services import file as file_svc
from app.services import storage_backend as sb

_BUCKET = "fh-zip-count"
PW = "Pass12345678!"


@pytest.fixture
def s3(monkeypatch):
    for key, value in {
        "STORAGE_BACKEND": "s3",
        "S3_BUCKET": _BUCKET,
        "S3_REGION": "us-east-1",
        "S3_ACCESS_KEY_ID": "test",
        "S3_SECRET_ACCESS_KEY": "test",
        "S3_KEY_PREFIX": "",
    }.items():
        monkeypatch.setattr(f"app.config.settings.{key}", value)
    sb.reset_storage_backend_cache()
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=_BUCKET)
        yield client
    sb.reset_storage_backend_cache()


def _count_requests(monkeypatch) -> dict[str, int]:
    backend = sb.get_storage_backend()
    calls = {"head_object": 0, "list_objects_v2": 0}
    for name in calls:
        real = getattr(backend._s3, name)

        def spy(*a, _real=real, _name=name, **kw):
            calls[_name] += 1
            return _real(*a, **kw)

        monkeypatch.setattr(backend._s3, name, spy)
    return calls


@pytest.fixture
def share(db, make_user, s3):
    """40 members on the store, one row whose object is gone, and other objects
    around them in the bucket."""
    owner = make_user(email="owner@test.local", role=UserRole.employee, password=PW)
    sh = Share(created_by_id=owner.id, kind=ShareKind.outbound, state=ShareState.active)
    db.add(sh)
    db.flush()
    backend = sb.get_storage_backend()
    for i in range(20):
        s3.put_object(Bucket=_BUCKET, Key=backend.generate_locator(f"noise-{i:02d}"), Body=b"x")
    present: list[str] = []
    for i in range(41):
        fid = f"00000000-0000-0000-0000-{i:012d}"
        locator = backend.generate_locator(fid)
        if i != 7:
            s3.put_object(Bucket=_BUCKET, Key=locator, Body=b"member %d" % i)
            present.append(fid)
        db.add(
            File(
                id=fid,
                share_id=sh.id,
                original_filename=f"f{i}.txt",
                mime_type="text/plain",
                size_bytes=len(b"member %d" % i),
                storage_path=locator,
                state=FileState.clean,
                uploaded_by_id=owner.id,
            )
        )
    db.commit()
    return sh, present


def test_the_archive_asks_once_for_the_whole_share(db, share, monkeypatch):
    sh, present = share
    calls = _count_requests(monkeypatch)
    files = file_svc.downloadable_files(db, sh.id)
    assert [f.id for f in files] == present, "the missing member must still be left out"
    assert calls == {"head_object": 0, "list_objects_v2": 1}


def test_the_preflight_stops_at_the_first_member(db, share, monkeypatch):
    sh, _present = share
    calls = _count_requests(monkeypatch)
    assert file_svc.has_downloadable_files(db, sh.id) is True
    assert calls == {"head_object": 1, "list_objects_v2": 0}


def test_the_preflight_still_refuses_a_share_whose_bytes_are_all_gone(db, share, s3):
    sh, _present = share
    for f in db.query(File).filter(File.share_id == sh.id):
        s3.delete_object(Bucket=_BUCKET, Key=f.storage_path)
    assert file_svc.has_downloadable_files(db, sh.id) is False
    assert file_svc.downloadable_files(db, sh.id) == []


@pytest.mark.asyncio
async def test_mint_and_download_cost_two_requests_not_two_per_member(client, login_as, db, share, monkeypatch):
    sh, present = share
    token, _ = await login_as("owner@test.local", PW)
    calls = _count_requests(monkeypatch)
    minted = await client.get(f"/api/files/{sh.id}/download-zip-url", headers={"Authorization": f"Bearer {token}"})
    assert minted.status_code == 200, minted.text
    resp = await client.get(minted.json()["url"])
    assert resp.status_code == 200 and resp.content[:2] == b"PK"
    assert calls == {"head_object": 1, "list_objects_v2": 1}


def test_bulk_presence_agrees_with_a_head_per_key_and_never_asks_more(s3, monkeypatch):
    """Small pages, so the listing pages and jumps: keys across several
    prefixes, wanted keys present and absent, before, between and after
    everything in the bucket."""
    backend = sb.get_storage_backend()
    monkeypatch.setattr(sb.S3Backend, "_LIST_PAGE_KEYS", 3)
    rng = random.Random(20261207)
    stored = [
        f"{p}/{rng.getrandbits(64):016x}.bin" for p in ("2026/05", "2026/06", "quarantine/s", "zz") for _ in range(15)
    ]
    for key in stored:
        s3.put_object(Bucket=_BUCKET, Key=key, Body=b"x")
    absent = ["0000.bin", "2026/05/0.bin", "2026/055.bin", "2026/06/fffffffffffffffff.bin", "zzz/after.bin"]
    calls = _count_requests(monkeypatch)
    for _ in range(25):
        wanted = rng.sample(stored, rng.randint(1, 12)) + rng.sample(absent, rng.randint(0, 3))
        calls["list_objects_v2"] = 0
        assert backend.existing(wanted) == set(wanted) & set(stored)
        assert calls["list_objects_v2"] <= len(set(wanted))
    assert calls["head_object"] == 0


def test_a_store_that_refuses_listing_falls_back_to_a_head_each(s3, monkeypatch, caplog):
    backend = sb.get_storage_backend()
    for key in ("a/1.bin", "a/2.bin"):
        s3.put_object(Bucket=_BUCKET, Key=key, Body=b"x")

    asked = []

    def _denied(**_kw):
        asked.append(_kw)
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "no s3:ListBucket"}}, "ListObjectsV2")

    monkeypatch.setattr(backend._s3, "list_objects_v2", _denied)
    with caplog.at_level(logging.WARNING, logger=sb.logger.name):
        assert backend.existing(["a/1.bin", "a/2.bin", "a/3.bin"]) == {"a/1.bin", "a/2.bin"}
        # Every later archive: straight to the HEADs, without asking or warning again.
        assert backend.existing(["a/1.bin", "a/3.bin"]) == {"a/1.bin"}
    assert len(asked) == 1
    assert len(caplog.records) == 1 and "s3:ListBucket" in caplog.records[0].getMessage()


def test_a_store_that_ignores_start_after_falls_back_instead_of_looping(s3, monkeypatch):
    backend = sb.get_storage_backend()
    monkeypatch.setattr(sb.S3Backend, "_LIST_PAGE_KEYS", 2)
    keys = [f"b/{i}.bin" for i in range(6)]
    for key in keys:
        s3.put_object(Bucket=_BUCKET, Key=key, Body=b"x")
    real = backend._s3.list_objects_v2
    pages = []

    def _ignores_start_after(**kw):
        kw.pop("StartAfter", None)
        pages.append(kw)
        assert len(pages) < 10, "the listing loops"
        return real(**kw)

    monkeypatch.setattr(backend._s3, "list_objects_v2", _ignores_start_after)
    assert backend.existing([*keys[3:], "b/9.bin"]) == set(keys[3:])
