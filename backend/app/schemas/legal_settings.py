"""Schemas for admin-editable legal pages (imprint + privacy), per locale."""

from __future__ import annotations

from pydantic import Field, field_validator

from ..models.app_setting import TEXT_MAX_BYTES
from ..services import richtext
from .common import APIBaseModel

# Generous cap - legal texts can be long, but bound it to keep the kv row sane.
_MAX = 50_000


class LegalDoc(APIBaseModel):
    enabled: bool = False
    en: str = ""
    de: str = ""


class LegalSettingsResponse(APIBaseModel):
    imprint: LegalDoc
    privacy: LegalDoc


class LegalDocUpdate(APIBaseModel):
    enabled: bool
    en: str = Field(default="", max_length=_MAX)
    de: str = Field(default="", max_length=_MAX)

    @field_validator("en", "de")
    @classmethod
    def _fits_its_column(cls, v: str) -> str:
        # Measured as stored: the sanitiser adds a `rel` to every link.
        stored = len(richtext.sanitize_html(v).encode())
        if stored > TEXT_MAX_BYTES:
            raise ValueError(f"the page is {stored} bytes as stored; at most {TEXT_MAX_BYTES} fit")
        return v


class UpdateLegalSettingsRequest(APIBaseModel):
    imprint: LegalDocUpdate
    privacy: LegalDocUpdate


class LegalContentResponse(APIBaseModel):
    """Public per-kind content: sanitised HTML for both locales."""

    enabled: bool
    html_en: str = ""
    html_de: str = ""
