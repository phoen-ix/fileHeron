"""A readable address for a public link, and how often a link was downloaded.

Owner's decisions D-008 (2026-12-26/27): the sender may give a link a name, so
that its address reads `/d/preisliste-2027`; lowercase letters, digits and
hyphens, 3 to 60, capitals lowered and umlauts written out; the random address
keeps working; a name whose link has ended may be used again. And F-016: a link
without a limit - the usual newsletter link - showed no download count at all.
"""

from __future__ import annotations

import pytest

from app.middleware.errors import AppError
from app.models.public_link import PublicLink
from app.models.share import ShareState
from app.services import public_link as public_link_svc

from ._visibility_world import ADMIN, CLIENT, EMPLOYEE, World, ticketed


@pytest.fixture
def world(db, client, monkeypatch, tmp_path) -> World:
    w = World(db, client, monkeypatch, tmp_path)
    w.person("admin", ADMIN)
    w.person("sender", EMPLOYEE)
    w.person("colleague", EMPLOYEE)
    w.person("client", CLIENT)
    return w


@pytest.mark.parametrize(
    ("typed", "name"),
    [
        ("Preisliste März", "preisliste-maerz"),
        ("  Preisliste_2027  ", "preisliste-2027"),
        ("GRÖSSE & Maße!", "groesse-masse"),
        ("abc", "abc"),
        ("a" * 60, "a" * 60),
    ],
)
def test_a_name_is_lowered_and_written_out(typed, name):
    assert public_link_svc.normalize_slug(typed) == name


@pytest.mark.parametrize("typed", ["ab", "--", "ä", "a" * 61, "日本語"])
def test_a_name_that_leaves_fewer_than_three_or_more_than_sixty_characters_is_refused(typed):
    with pytest.raises(AppError) as refused:
        public_link_svc.normalize_slug(typed)
    assert (refused.value.status_code, refused.value.code) == (400, "LINK_NAME_INVALID")


async def _named(w: World, who: str, share, name: str | None, **body):
    payload = {"slug_clear": True} if name is None else {"slug": name}
    return await w.http.patch(f"/api/shares/{share.id}/public-link", json={**payload, **body}, headers=w.as_(who))


@pytest.mark.asyncio
async def test_both_addresses_open_the_same_link_and_the_owner_reads_both(world):
    w = world
    share = w.share(w["sender"], to=(w["client"],), subject="Preisliste")
    w.file(share, "preise.txt", b"die preise")
    token = w.link(share)

    r = await _named(w, "sender", share, "Preisliste 2027")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["slug"] == "preisliste-2027"
    assert body["named_url"].endswith("/d/preisliste-2027")
    assert body["url"].endswith(f"/d/{token}")
    for address in (token, "preisliste-2027"):
        page = await w.get(None, f"/api/public/{address}")
        assert page.status_code == 200, address
        assert [f["original_filename"] for f in page.json()["files"]] == ["preise.txt"]
    # A name nobody gave leads nowhere.
    assert (await w.get(None, "/api/public/preisliste-2028")).status_code == 404

    cleared = await _named(w, "sender", share, None)
    assert (cleared.json()["slug"], cleared.json()["named_url"]) == (None, None)
    assert (await w.get(None, "/api/public/preisliste-2027")).status_code == 404
    assert (await w.get(None, f"/api/public/{token}")).status_code == 200


@pytest.mark.asyncio
async def test_a_name_is_given_when_the_link_is_made_too(world):
    w = world
    share = w.share(w["sender"], to=(w["client"],))
    w.file(share)

    r = await w.post("sender", f"/api/shares/{share.id}/public-link", json={"slug": "Rundbrief Jänner"})

    assert r.status_code == 201, r.text
    assert r.json()["named_url"].endswith("/d/rundbrief-jaenner")
    assert (await w.get(None, "/api/public/rundbrief-jaenner")).status_code == 200


@pytest.mark.asyncio
async def test_a_name_in_use_is_refused_and_one_whose_link_has_ended_is_taken_over(world):
    w = world
    first = w.share(w["sender"], to=(w["client"],), subject="Liste 2026")
    w.file(first, "2026.txt", b"old")
    w.link(first)
    second = w.share(w["colleague"], to=(w["client"],), subject="Liste 2027")
    w.file(second, "2027.txt", b"new")
    w.link(second)
    assert (await _named(w, "sender", first, "preisliste")).status_code == 200

    taken = await _named(w, "colleague", second, "Preisliste")
    assert (taken.status_code, taken.json()["code"]) == (409, "LINK_NAME_TAKEN")

    # Last year's share ends; this year's list takes the address over.
    first.state = ShareState.expired
    w.db.commit()
    assert (await _named(w, "colleague", second, "Preisliste")).status_code == 200
    page = await w.get(None, "/api/public/preisliste")
    assert [f["original_filename"] for f in page.json()["files"]] == ["2027.txt"]
    w.db.expire_all()
    assert w.db.query(PublicLink).filter(PublicLink.share_id == first.id).one().slug is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("who", "status"), [("sender", 200), ("admin", 200), ("colleague", 403), ("client", 403)])
async def test_only_the_links_owner_and_an_admin_name_it(world, who, status):
    w = world
    share = w.share(w["sender"], to=(w["client"],))
    w.file(share)
    w.link(share)
    assert (await _named(w, who, share, "angebot-muster")).status_code == status


@pytest.mark.asyncio
async def test_a_name_cannot_stand_in_for_another_links_random_address(world):
    """The token is looked up first, so nothing a sender can type shadows a
    link someone else was handed."""
    w = world
    theirs = w.share(w["colleague"], to=(w["client"],))
    w.file(theirs, "theirs.txt", b"theirs")
    token = w.link(theirs)
    mine = w.share(w["sender"], to=(w["client"],))
    w.file(mine, "mine.txt", b"mine")
    w.link(mine)
    w.db.query(PublicLink).filter(PublicLink.share_id == mine.id).update({"slug": token[:60].lower()})
    w.db.commit()

    page = await w.get(None, f"/api/public/{token}")

    assert [f["original_filename"] for f in page.json()["files"]] == ["theirs.txt"]


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [None, 5])
async def test_every_download_is_counted_with_or_without_a_limit(world, limit):
    w = world
    share = w.share(w["sender"], to=(w["client"],))
    file = w.file(share, "rundbrief.txt", b"news")
    token = w.link(share, limit=limit)

    async def count() -> int:
        return (await w.get("sender", f"/api/shares/{share.id}/public-link")).json()["download_count"]

    assert await count() == 0
    # Opening the page is not a download.
    await w.get(None, f"/api/public/{token}")
    assert await count() == 0
    for _ in range(3):
        assert (await w.http.get(ticketed(w.db, token, file.id))).status_code == 200
    assert await count() == 3


# ---------------------------------------------------------------------------
# What "Download all" saves as
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("subject", "saved_as"),
    [
        ("Preisliste 2027", "Preisliste 2027"),
        ("Angebot: Müller/Huber <final>?", "Angebot- Müller-Huber -final"),
        ("  a\tb\nc  ", "a-b-c"),
        ("  two   spaces ", "two spaces"),
        ("...", None),
        (None, None),
        ("x" * 300, "x" * 100),
    ],
)
def test_the_archive_is_named_after_the_subject_and_is_a_file_name_everywhere(subject, saved_as):
    from types import SimpleNamespace

    from app.services import zip_stream

    share = SimpleNamespace(subject=subject, id="d0ec8837-0000-0000-0000-000000000000")
    assert zip_stream.archive_name_for(share) == (saved_as or "share-d0ec8837")


@pytest.mark.asyncio
async def test_a_visitor_who_downloads_everything_gets_a_file_named_after_the_share(world):
    w = world
    share = w.share(w["sender"], to=(w["client"],), subject="Preisliste März")
    w.file(share, "a.txt", b"a")
    token = w.link(share)

    r = await w.http.get(ticketed(w.db, token))

    assert r.status_code == 200
    disposition = r.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="Preisliste Mrz.zip"')
    assert "filename*=UTF-8''Preisliste%20M%C3%A4rz.zip" in disposition
