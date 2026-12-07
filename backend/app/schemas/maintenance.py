"""Admin maintenance-mode settings schemas (v1.34.0)."""

from __future__ import annotations

from pydantic import Field

from .common import APIBaseModel

# The banner's length, as the SPA's field caps it (`maxlength`).
MESSAGE_MAX = 280


class MaintenanceSettingsResponse(APIBaseModel):
    """Returned by GET/PUT /api/admin/settings/maintenance."""

    enabled: bool
    message: str
    active_uploads: int
    active_downloads: int


class UpdateMaintenanceSettingsRequest(APIBaseModel):
    enabled: bool
    message: str | None = Field(default=None, max_length=MESSAGE_MAX)
