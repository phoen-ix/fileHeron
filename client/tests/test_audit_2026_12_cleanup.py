"""Desktop-client cleanup findings of the 2026-12 audit (Tier 3).

Runs on the Linux leg: nothing here imports a Tk widget. What a view decides
lives in tkinter-free helpers (ui/row_pool.py, ui/share_format.py), tested by
behaviour; the wiring in the views is checked structurally.
"""

from __future__ import annotations

import ast
import pathlib
from datetime import datetime, timezone

import pytest

from fileheron_client import i18n
from fileheron_client.formatters import set_display_timezone
from fileheron_client.models import ShareListItem

SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "fileheron_client"


def _method(rel: str, cls: str, name: str) -> ast.FunctionDef:
    tree = ast.parse((SRC / rel).read_text(encoding="utf-8"))
    klass = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == cls)
    return next(n for n in klass.body if isinstance(n, ast.FunctionDef) and n.name == name)


def _calls(node: ast.AST) -> list[str]:
    return [ast.unparse(c) for c in ast.walk(node) if isinstance(c, ast.Call)]


@pytest.fixture(autouse=True)
def english():
    i18n.set_locale("en")


@pytest.fixture
def utc_display():
    set_display_timezone("UTC")
    try:
        yield
    finally:
        set_display_timezone(None)


# --------------------------------------------------------------------------
# C1-15 / C2-22: one refresh path
# --------------------------------------------------------------------------


def test_only_the_api_client_refreshes():
    """api.auth.refresh rotated the shared refresh cookie outside ApiClient's
    single-flight lock; nothing called it, but the first caller would have
    raced the transfer workers' refreshes into TOKEN_REUSE, which revokes
    every session the user has. Generic over the package: the route is named
    in code (not a docstring) by api/client.py alone."""
    named = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docstrings = {
            id(n.body[0].value)
            for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and n.body
            and isinstance(n.body[0], ast.Expr)
            and isinstance(n.body[0].value, ast.Constant)
        }
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and "/api/auth/refresh" in node.value
                and id(node) not in docstrings
            ):
                named.append(path.relative_to(SRC).as_posix())
    assert named == ["api/client.py"]


# --------------------------------------------------------------------------
# C2-22: a lapsed public-link lock no longer reads as locked
# --------------------------------------------------------------------------

_NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


def test_a_lapsed_lock_is_not_shown(utc_display):
    """The server keeps locked_until after the lock lapses, and the share page
    showed "LOCKED" for any value: a link locked once read locked for good."""
    from fileheron_client.ui.share_format import public_link_facts

    assert public_link_facts({"locked_until": "2026-12-07T11:59:00"}, now=_NOW) == []
    assert public_link_facts({"locked_until": "2026-12-07T12:30:00"}, now=_NOW) == [
        "Locked until 2026-12-07 12:30 (too many password attempts)"
    ]
    assert public_link_facts({"locked_until": "2026-12-07T12:30:00+00:00"}, now=_NOW) == [
        "Locked until 2026-12-07 12:30 (too many password attempts)"
    ]


def test_the_other_link_facts_and_no_revoked_one(utc_display):
    """The route returns only the live link, so the "REVOKED" branch could
    never run; it is gone with its locale key."""
    from fileheron_client.ui.share_format import public_link_facts

    pl = {
        "has_password": True,
        "download_limit": 5,
        "downloads_remaining": 2,
        "notify_on_download": True,
        "locked_until": None,
        "revoked_at": "2026-12-01T00:00:00",
    }
    assert public_link_facts(pl, now=_NOW) == ["Password protected", "Downloads: 2/5", "Notifies on download"]
    assert not i18n.has("share_detail.pl_revoked")
    render = _method("ui/share_detail_view.py", "ShareDetailView", "_render_public_link")
    assert "public_link_facts(pl)" in _calls(render)


# --------------------------------------------------------------------------
# C2-23: a refresh refills the rows it has
# --------------------------------------------------------------------------


def test_a_refresh_builds_only_the_rows_the_list_lacks():
    """Every refresh and every switch to Inbox/Outbox destroyed each row and
    built it again: seven CTk widgets a share, ~1,400 for a page of 200."""
    from fileheron_client.ui.row_pool import RowPool

    built: list[int] = []
    filled: list[tuple[int, object]] = []
    hidden: list[int] = []

    class Row:
        def __init__(self, index: int) -> None:
            built.append(index)
            self.index = index

        def fill(self, entry: object) -> None:
            filled.append((self.index, entry))

        def hide(self) -> None:
            hidden.append(self.index)

    pool = RowPool(Row)
    pool.show([f"a{i}" for i in range(200)])
    assert built == list(range(200))
    pool.show([f"b{i}" for i in range(200)])
    assert len(built) == 200, "the second refresh built rows again"
    assert filled[-200:] == [(i, f"b{i}") for i in range(200)]
    pool.show(["c0", "c1", "c2"])
    assert (len(built), hidden) == (200, list(range(3, 200)))
    hidden.clear()
    pool.show(["d0", "d1"])
    assert hidden == [2], "only a row on screen is hidden"
    pool.show([f"e{i}" for i in range(250)])
    assert built == list(range(250))
    assert filled[-250:] == [(i, f"e{i}") for i in range(250)]


def test_the_share_list_renders_through_the_pool():
    render = _method("ui/share_list_panel.py", "ShareListPanel", "_render")
    calls = _calls(render)
    assert calls and calls[0].startswith("self._row_pool.show(")
    assert not [c for c in calls if "destroy" in c or "CTkLabel(" in c or "PillLabel(" in c]
    fill = _method("ui/share_list_panel.py", "_ShareRow", "fill")
    assert not [c for c in _calls(fill) if "CTkLabel(" in c or "PillLabel(" in c]
    hide = _method("ui/share_list_panel.py", "_ShareRow", "hide")
    assert _calls(hide) == ["widget.grid_forget()"]


def _item(**over) -> ShareListItem:
    body = {
        "id": "s1",
        "kind": "outbound",
        "state": "pending_approval",
        "effective_subject": "Q4",
        "created_at": "2026-12-01T09:30:00",
        "expires_at": None,
        "created_by_id": 1,
        "file_count": 3,
        "total_size_bytes": 1536,
        "sender": {"id": 3, "display_name": "Anna", "email": "anna@example.com"},
        "recipients": [{"kind": "user", "id": 4, "label": "Carl"}, {"kind": "company", "id": 0, "label": "Company"}],
    }
    return ShareListItem.model_validate({**body, **over})


def test_a_row_reads_as_it_did(utc_display):
    from fileheron_client.ui.share_format import list_cells

    assert list_cells(_item(), "inbox") == ("Q4", "Anna", "3", "1.5 KB", "2026-12-01 09:30", "Never")
    assert list_cells(_item(), "outbox")[1] == "Carl, Company"
    assert list_cells(_item(sender=None), "inbox")[1] == "(unknown)"
    assert list_cells(_item(recipients=[]), "outbox")[1] == "(none)"
