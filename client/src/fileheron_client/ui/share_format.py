"""How shares and their files read in the UI, free of Tk.

The list panel and the share page share these, and the Linux test leg can
reach them. The pills showed the server's raw values - `pending_approval`,
`ready_unscanned` - in English on a German desktop, and the list's state
filter could not select a share awaiting approval or a rejected one, so under
the default Active filter such a share was simply missing from the Outbox.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable, Optional

from ..formatters import format_datetime, format_expiry, format_size
from ..i18n import t
from ..models import FileInShareResponse, ShareListItem, ShareRecipientRef
from ..safe_path import strip_bidi_controls

# Server state -> (i18n key, pill tone). Every state the backend defines
# (ShareState / FileState, pinned against backend/app/models by the client
# tests); the tone is a `PillLabel` colour key.
_SHARE_STATES = {
    "active": ("share_list.state_active", "active"),
    "pending_approval": ("share_list.state_pending_approval", "pending"),
    "rejected": ("share_list.state_rejected", "revoked"),
    "expired": ("share_list.state_expired", "expired"),
    "revoked": ("share_list.state_revoked", "revoked"),
    "deleted": ("share_list.state_deleted", "deleted"),
    "failed": ("share_list.state_failed", "failed"),
}
_FILE_STATES = {
    "uploading": ("share_detail.file_state_uploading", "warn"),
    "ready_unscanned": ("share_detail.file_state_ready_unscanned", "ready_unscanned"),
    "clean": ("share_detail.file_state_clean", "clean"),
    "infected": ("share_detail.file_state_infected", "infected"),
    "deleted": ("share_detail.file_state_deleted", "deleted"),
}

# The Inbox/Outbox state filter, (label key, server value) in menu order; ""
# is any state. The lists open on the first entry.
STATE_FILTERS: list[tuple[str, str]] = [
    (_SHARE_STATES["active"][0], "active"),
    ("share_list.state_any", ""),
    *((key, state) for state, (key, _tone) in _SHARE_STATES.items() if state != "active"),
]


def share_state(state: str) -> tuple[str, str]:
    """(label, pill tone) for a share's state."""
    key, tone = _SHARE_STATES.get(state, ("", state))
    return (t(key) if key else state), tone


def file_pill(f: FileInShareResponse) -> tuple[str, str]:
    """(label, pill tone) for a file row. A file still in four-eyes review, or
    released without a real AV verdict (too large for clamd - `clean` then
    means "no verdict"), says so instead of its state."""
    if f.approval_state == "pending_review":
        return t("share_detail.file_pending_review"), "pending"
    if f.av_unscanned:
        return t("share_detail.file_unscanned"), "warn"
    key, tone = _FILE_STATES.get(f.state, ("", f.state))
    return (t(key) if key else f.state), tone


def subject_text(subject: Optional[str]) -> str:
    return subject or t("share_list.no_subject")


def file_label(f: FileInShareResponse) -> str:
    """The name a file row shows: under its folder for a folder share, so two
    README.md from different folders are not two identical rows. Shown as it
    will be saved: a bidi override could otherwise make an .exe read as a .pdf
    (safe_path._BIDI_CONTROLS)."""
    name = strip_bidi_controls(f.original_filename)
    folder = strip_bidi_controls(f.relative_dir or "").strip("/")
    return f"{folder}/{name}" if folder else name


def recipient_text(rec: ShareRecipientRef) -> str:
    """An inbound share's synthetic recipient is the company; its label is the
    server's English placeholder."""
    return t("share_list.party_company") if rec.kind == "company" else rec.label


def list_cells(item: ShareListItem, box: str) -> tuple[str, ...]:
    """The text cells of an Inbox (sender) / Outbox (recipients) row, in
    column order; the state pill follows them (`share_state`)."""
    if box == "inbox":
        party = item.sender.display_name if item.sender else t("share_list.unknown")
    else:
        party = ", ".join(recipient_text(rec) for rec in item.recipients) or t("share_list.no_party")
    return (
        subject_text(item.effective_subject),
        party,
        str(item.file_count),
        format_size(item.total_size_bytes),
        format_datetime(item.created_at),
        format_expiry(item.expires_at),
    )


def public_link_facts(pl: dict, now: Optional[datetime] = None) -> list[str]:
    """The facts line under a share's public link.

    The lock shows only while it holds, with its end: the server keeps
    `locked_until` after it lapses, so a link locked once read "LOCKED" for
    good. There is no "revoked" fact - the route returns only the live link."""
    facts: list[str] = []
    if pl.get("has_password"):
        facts.append(t("share_detail.pl_password_protected"))
    if pl.get("download_limit") is not None:
        facts.append(
            t("share_detail.pl_downloads", remaining=pl.get("downloads_remaining"), limit=pl["download_limit"])
        )
    if pl.get("notify_on_download"):
        facts.append(t("share_detail.pl_notifies"))
    try:
        locked = datetime.fromisoformat(pl.get("locked_until") or "")
    except TypeError, ValueError:
        locked = None
    if locked is not None:
        # The server sends naive UTC.
        locked = locked if locked.tzinfo else locked.replace(tzinfo=timezone.utc)
        if locked > (now or datetime.now(timezone.utc)):
            facts.append(t("share_detail.pl_locked", when=format_datetime(locked)))
    return facts


def party_options(items: Iterable[ShareListItem], box: str) -> dict[str, int]:
    """Label -> user id for the Sender (inbox) / Recipient (outbox) filter,
    from the parties on the current page, sorted by label.

    Keyed by person, not by name: the menu used to map each NAME to an id, so
    two colleagues called Anna Schmidt became two identical entries that both
    filtered on whichever was seen last - the other's shares could never be
    picked out. A name two people share carries the sender's email; a
    recipient reference has none, so those are numbered.
    """
    people: dict[int, tuple[str, str]] = {}
    for it in items:
        if box == "inbox":
            if it.sender is not None:
                people.setdefault(it.sender.id, (it.sender.display_name, it.sender.email))
        else:
            for rec in it.recipients:
                if rec.kind == "user":
                    people.setdefault(rec.id, (rec.label, ""))
    twins: dict[str, list[int]] = {}
    for uid, (name, _email) in sorted(people.items()):
        twins.setdefault(name, []).append(uid)
    options: dict[str, int] = {}
    for uid, (name, email) in people.items():
        same = twins[name]
        if len(same) == 1:
            label = name
        elif email:
            label = f"{name} ({email})"
        else:
            label = f"{name} ({same.index(uid) + 1})"
        options[label] = uid
    return dict(sorted(options.items(), key=lambda kv: kv[0].casefold()))


def merge_page(shown: list, fetched: list, page: int) -> list:
    """The list after one more page arrived: page 1 replaces it, a later page
    is appended - minus what the list already shows, since a share that
    arrived meanwhile moved every later one down by a row."""
    if page <= 1:
        return list(fetched)
    have = {item.id for item in shown}
    return [*shown, *(item for item in fetched if item.id not in have)]


def has_more(shown: int, total: int, fetched: int) -> bool:
    """Whether "Load more" has anything to load: the server counts more than
    the list shows, and the last request still brought something."""
    return fetched > 0 and shown < total


def server_says(verdict: bool | None, fallback: bool) -> bool:
    """A permission as the server decides it; `fallback` for a server too old
    to say (it sends no flag, and the rule it had is the fallback)."""
    return fallback if verdict is None else bool(verdict)


def client_kept_text(days: int) -> str:
    """What a client reads in place of the expiry fields: how long the company
    keeps the upload (the admin's setting; 0 = until someone ends it)."""
    if days <= 0:
        return t("upload.client_kept_until_ended")
    return t("upload.client_kept_day" if days == 1 else "upload.client_kept_days", n=days)
