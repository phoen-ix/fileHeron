"""Where Save all puts each file of a share, free of Tk.

A folder share (server v2.26.0) carries each file's folder in `relative_dir`
and keeps `original_filename` a bare leaf. Save all flattened it, so a project
folder's a/README.md and b/README.md arrived as README.md and README (1).md
with nothing to say which was which. The folders are recreated under the
chosen directory now: every segment is reduced like a server-supplied name,
the result must stay inside that directory, and names are de-duplicated per
folder exactly as they are at the top level.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from ..api import download_checkpoint as dlckpt
from ..models import FileInShareResponse
from ..safe_path import safe_download_leaf, safe_join


@dataclass(frozen=True)
class Planned:
    file_id: str
    dest: Path
    # Continue this client's own partial there instead of starting again.
    resume: bool


def folder_for(base: Path, relative_dir: Optional[str]) -> Path:
    """The folder under ``base`` for a file uploaded from ``relative_dir``.

    Each segment goes through ``safe_download_leaf``, so no separator, drive
    colon, device name, bidi control or trailing dot survives it, and an empty
    or all-dots segment is dropped (the server refuses those too). Raises
    ``ValueError`` if the result is not inside ``base`` - an existing link
    pointing elsewhere, say - or if a file already holds a folder's name."""
    folder = base
    for raw in (relative_dir or "").replace("\\", "/").split("/"):
        if raw.strip(". "):
            folder = folder / safe_download_leaf(raw)
            if folder.exists() and not folder.is_dir():
                raise ValueError(f"a file holds the folder name {folder.name!r}")
    base_r = base.resolve()
    folder_r = folder.resolve()
    if folder_r != base_r and base_r not in folder_r.parents:
        raise ValueError(f"unsafe folder {relative_dir!r}")
    return folder


def plan(
    base: Path,
    files: Iterable[FileInShareResponse],
    *,
    pending: Iterable[Path] = (),
    recorded: Optional[dict[str, dict]] = None,
) -> tuple[list[Planned], list[str]]:
    """``(planned, rejected names)`` for saving ``files`` under ``base``.

    ``pending`` are the destinations of downloads this process has queued
    (nothing on disk yet), ``recorded`` the downloads registry: only a partial
    it records for that file in that folder is continued
    (``download_checkpoint.partials_by_file``). A name, or a folder, the
    system cannot use is rejected for that file alone - one bad name must not
    abandon the rest of the batch."""
    pending = list(pending)
    recorded = recorded or {}
    used: dict[Path, set[str]] = {}
    partials: dict[Path, dict[str, Path]] = {}

    def _used(folder: Path) -> set[str]:
        if folder not in used:
            used[folder] = dlckpt.names_in_use(folder, pending)
        return used[folder]

    placed: list[tuple[FileInShareResponse, Optional[Path]]] = []
    for f in files:
        try:
            folder: Optional[Path] = folder_for(base, f.relative_dir)
        except ValueError, OSError:
            folder = None
        placed.append((f, folder))
        # A folder's name is taken in its parent before any file is named, so
        # a top-level file called like a folder becomes "name (1)" instead of
        # colliding with the directory.
        child = folder
        while child is not None and child != base:
            _used(child.parent).add(child.name.lower())
            child = child.parent

    planned: list[Planned] = []
    rejected: list[str] = []
    for f, folder in placed:
        shown = f"{f.relative_dir.strip('/')}/{f.original_filename}" if f.relative_dir else f.original_filename
        if folder is None:
            rejected.append(shown)
            continue
        if folder not in partials:
            partials[folder] = dlckpt.partials_by_file(folder, recorded)
        mine = partials[folder].get(f.id)
        if mine is not None:
            planned.append(Planned(f.id, mine, True))
            continue
        try:
            dest = safe_join(folder, f.original_filename, _used(folder))
        except ValueError, OSError:
            rejected.append(shown)
            continue
        planned.append(Planned(f.id, dest, False))
    return planned, rejected
