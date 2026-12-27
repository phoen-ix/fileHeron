"""Schemas for the /setup wizard."""

from __future__ import annotations

from typing import Literal, get_args
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator

from .auth import PASSWORD_MAX
from .common import APIBaseModel


class SetupStatusResponse(APIBaseModel):
    # True when no admin exists yet - SPA shows the wizard.
    required: bool
    # True when the wizard will demand SETUP_TOKEN; the SPA shows the field
    # when the URL did not carry it.
    token_required: bool = False


# The optional features the wizard offers to switch on. Each is one switch
# whose other settings have safe defaults; encryption at rest and automatic
# updates ask for the admin's password and stay on their own pages.
SetupFeature = Literal["secrets", "external_recipients", "share_approval", "passkey_signin"]
SETUP_FEATURES: tuple[str, ...] = get_args(SetupFeature)


class CompleteSetupRequest(APIBaseModel):
    # Loose validation here (basic format); the service normalises and
    # rejects duplicates. Matches the rest of the codebase, which doesn't
    # use Pydantic's strict EmailStr (rejects .local TLDs etc).
    email: str = Field(..., min_length=3, max_length=254, pattern=r".+@.+\..+")
    password: str = Field(..., min_length=12, max_length=PASSWORD_MAX)
    display_name: str = Field(..., min_length=1, max_length=120)
    setup_token: str | None = Field(default=None, max_length=256)
    # The language the wizard was shown in. The first admin was always created
    # `en`, so a German operator got English mail until they found the
    # setting; every later account then inherited that from its creator
    # (audit 2026-11-08). Optional: an older SPA sends nothing.
    locale: Literal["en", "de"] | None = None
    # What the wizard asks beside the account, all optional (an older SPA sends
    # none). A fresh install called itself "fileHeron" in every mail to the
    # company's clients, showed every time in UTC, and shipped Secrets and
    # recipients without an account switched off with nothing saying they exist.
    company_name: str | None = Field(default=None, max_length=120)
    timezone: str | None = Field(default=None, max_length=64)
    # The storage limit a new CLIENT account starts with, in GB (0 = none).
    # Left out, the default stands (`accounts.default_quota_client_gb`, 5).
    client_quota_gb: int | None = Field(default=None, ge=0, le=1_000_000)
    features: list[SetupFeature] = Field(default_factory=list, max_length=len(SETUP_FEATURES))

    @field_validator("timezone")
    @classmethod
    def _an_iana_zone(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return None
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as e:
            raise ValueError("not an IANA time zone name") from e
        return v


class CompleteSetupResponse(APIBaseModel):
    user_id: int
    email: str
