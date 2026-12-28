"""Admin file-history schemas (post-Phase 10)."""

from __future__ import annotations

from datetime import datetime

from .common import APIBaseModel


class FileUploaderRef(APIBaseModel):
    id: int
    display_name: str
    email: str
    role: str


class FileRecipientsBrief(APIBaseModel):
    """Who the file's share went to: the first person, the first group and how
    many more. The page words it in its reader's language."""

    user_name: str | None = None
    user_role: str | None = None
    group_name: str | None = None
    more: int = 0


class AdminFileItem(APIBaseModel):
    file_id: str
    filename: str
    # The folder it was uploaded from, e.g. `Photos/2026`; null = top level.
    relative_dir: str | None = None
    size_bytes: int
    state: str
    share_id: str
    share_subject: str | None
    share_state: str
    uploader: FileUploaderRef
    recipients: FileRecipientsBrief
    # The same as one English line, kept for readers of the API.
    recipients_summary: str
    uploaded_at: datetime
    last_downloaded_at: datetime | None
    download_count: int
    # True when bytes are still on disk + counting quota but the parent
    # share is terminal (revoked/deleted) - reclaimable to free quota.
    is_orphaned: bool = False


class AdminFileListResponse(APIBaseModel):
    items: list[AdminFileItem]
    total: int
    page: int
    page_size: int
