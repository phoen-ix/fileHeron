"""Home page, login MOTD, and the update-check settings.

Split out of the 1,581-line `routers/admin/settings.py` (v2.13.x). Pure
move: no route path, body, or behaviour changed. The clusters had no
cross-references to each other - every private helper was already used
only inside its own section.
"""

from __future__ import annotations

from functools import partial
from typing import cast

import anyio.from_thread
from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from ....dependencies import get_current_admin, get_db
from ....middleware.errors import AppError
from ....models.audit_log import AuditEventType
from ....models.user import User
from ....schemas.home_page_settings import (
    HomePageSettingsResponse,
    UpdateHomePageSettingsRequest,
)
from ....schemas.motd_settings import (
    MotdSettingsResponse,
    UpdateMotdSettingsRequest,
)
from ....schemas.updates_settings import (
    AutoUpdateScope,
    AutoUpdateSettingsResponse,
    UpdateAutoUpdateSettingsRequest,
    UpdatesSettingsResponse,
    UpdateUpdatesSettingsRequest,
)
from ....services import auto_update as auto_update_svc
from ....services import release_check as release_check_svc
from ....services import settings as settings_svc
from ....services.audit import record_audit_event

router = APIRouter()


# ---- Home page -------------------------------------------------------------


@router.get("/settings/home-page", response_model=HomePageSettingsResponse)
def get_home_page_settings(
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
) -> HomePageSettingsResponse:
    enabled = settings_svc.get_bool(db, settings_svc.Keys.HOME_PAGE_ENABLED, default=True)
    return HomePageSettingsResponse(enabled=enabled)


@router.get("/settings/motd", response_model=MotdSettingsResponse)
def get_motd_settings(
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
) -> MotdSettingsResponse:
    return MotdSettingsResponse(
        enabled=settings_svc.get_bool(db, settings_svc.Keys.MOTD_ENABLED, default=False),
        text=settings_svc.get(db, settings_svc.Keys.MOTD_TEXT) or "",
    )


@router.get("/settings/updates", response_model=UpdatesSettingsResponse)
def get_updates_settings(
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
) -> UpdatesSettingsResponse:
    """Admin-editable update-check settings: where to poll + how often.

    The fallback is `release_check.DEFAULT_UPDATES_API_URL` - the SAME constant
    the check itself uses. This route used to hold its own copy, left pointing
    at `/releases/latest` when v1.1.8 moved the check to the list endpoint; the
    SPA prefills its input from this response, so opening the page and pressing
    Save persisted an endpoint the check can never resolve a backend release
    from. Never reintroduce a local default here.
    """
    return UpdatesSettingsResponse(
        api_url=settings_svc.get(db, settings_svc.Keys.UPDATES_API_URL) or release_check_svc.DEFAULT_UPDATES_API_URL,
    )


@router.put("/settings/updates", response_model=UpdatesSettingsResponse)
def update_updates_settings(
    payload: UpdateUpdatesSettingsRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> UpdatesSettingsResponse:
    """Admin-only PUT. URL must be http(s)://; mode is validated by the schema.

    No password, so a NEW url switches automatic updates off: what this URL
    answers is what they would install (auto_update.switch_off_for_new_source).
    It also drops what the previous URL answered (release_check.forget_source),
    or a forged source set and switched back left its release to install."""
    if not (payload.api_url.startswith("http://") or payload.api_url.startswith("https://")):
        raise AppError(400, "INVALID_URL", "api_url must start with http:// or https://")
    # The same address policy the release check applies on every fetch, at
    # SAVE time too: a loopback or cloud-metadata URL used to be accepted here
    # and only refused on the next check, so the admin saw "Saved" and then a
    # failing release check (audit 2026-11-08). A host that does not resolve
    # right now is kept - it is re-checked at use, and an internal mirror may
    # simply be unreachable from where the admin is saving.
    from ....utils.net import assert_public_http_url

    try:
        assert_public_http_url(payload.api_url, allow_private=True, require_https=False)
    except AppError as e:
        if e.details.get("reason") != "unresolved":
            raise
    previous = settings_svc.get(db, settings_svc.Keys.UPDATES_API_URL) or release_check_svc.DEFAULT_UPDATES_API_URL
    settings_svc.set_value(
        db,
        key=settings_svc.Keys.UPDATES_API_URL,
        value=payload.api_url,
        actor=admin,
    )
    if payload.api_url != previous:
        auto_update_svc.switch_off_for_new_source(db, actor=admin, request=request)
        release_check_svc.forget_source(db)
    record_audit_event(
        db,
        event_type=AuditEventType.updates_settings_changed,
        actor_user_id=admin.id,
        target_type="settings",
        target_id="updates",
        metadata={"url_changed": True},
        request=request,
    )
    db.commit()
    return UpdatesSettingsResponse(api_url=payload.api_url)


def _auto_update_response(db: Session) -> AutoUpdateSettingsResponse:
    s = auto_update_svc.get_settings(db)
    return AutoUpdateSettingsResponse(
        enabled=s.enabled,
        scope=cast(AutoUpdateScope, s.scope),  # get_settings only yields SCOPES
        min_age_hours=s.min_age_hours,
        channel=s.channel,
        skipped_tag=auto_update_svc.skipped_tag(db),
    )


@router.get("/settings/auto-update", response_model=AutoUpdateSettingsResponse)
def get_auto_update_settings(
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
) -> AutoUpdateSettingsResponse:
    return _auto_update_response(db)


@router.put("/settings/auto-update", response_model=AutoUpdateSettingsResponse)
def update_auto_update_settings(
    payload: UpdateAutoUpdateSettingsRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> AutoUpdateSettingsResponse:
    """Automatic updates install releases with nobody entering a password, so
    turning them on - or changing scope, wait or channel while they are on - is
    itself step-up gated, like the Update button. Turning them off is not. These
    keys are deliberately not registry tunables: /settings/advanced has no
    step-up. A channel change re-runs the release check at once, so the offered
    release follows the new channel.

    A plain `def`, so the step-up, the writes and the commit run in the
    threadpool rather than on the event loop; only the (async) re-check is
    handed back to the loop."""
    current = auto_update_svc.get_settings(db)
    enabled = current.enabled if payload.enabled is None else payload.enabled
    scope = current.scope if payload.scope is None else payload.scope
    min_age = current.min_age_hours if payload.min_age_hours is None else payload.min_age_hours
    channel = current.channel if payload.channel is None else payload.channel
    changed = (enabled, scope, min_age, channel) != (
        current.enabled,
        current.scope,
        current.min_age_hours,
        current.channel,
    )
    if enabled and changed:
        from ....services.step_up import verify_password_or_403

        verify_password_or_403(db, admin, payload.password or "", request=request)
    if changed:
        keys = settings_svc.Keys
        for key, value in (
            (keys.UPDATES_AUTO_ENABLED, "true" if enabled else "false"),
            (keys.UPDATES_AUTO_SCOPE, scope),
            (keys.UPDATES_AUTO_MIN_AGE_HOURS, str(min_age)),
            (keys.UPDATES_CHANNEL, channel),
        ):
            settings_svc.set_value(db, key=key, value=value, actor=admin)
        record_audit_event(
            db,
            event_type=AuditEventType.updates_settings_changed,
            actor_user_id=admin.id,
            target_type="settings",
            target_id="auto_update",
            metadata={
                "auto_update": {"enabled": enabled, "scope": scope, "min_age_hours": min_age, "channel": channel}
            },
            request=request,
        )
        db.commit()
    if channel != current.channel:
        anyio.from_thread.run(partial(release_check_svc.run_check, db, manual=True))
    return _auto_update_response(db)


@router.put("/settings/motd", response_model=MotdSettingsResponse)
def update_motd_settings(
    payload: UpdateMotdSettingsRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> MotdSettingsResponse:
    settings_svc.set_value(
        db,
        key=settings_svc.Keys.MOTD_ENABLED,
        value="true" if payload.enabled else "false",
        actor=admin,
    )
    settings_svc.set_value(
        db,
        key=settings_svc.Keys.MOTD_TEXT,
        value=payload.text or None,
        actor=admin,
    )
    record_audit_event(
        db,
        event_type=AuditEventType.motd_changed,
        actor_user_id=admin.id,
        target_type="settings",
        target_id="motd",
        metadata={"enabled": payload.enabled, "text_length": len(payload.text)},
        request=request,
    )
    db.commit()
    return MotdSettingsResponse(enabled=payload.enabled, text=payload.text)


@router.put("/settings/home-page", response_model=HomePageSettingsResponse)
def update_home_page_settings(
    payload: UpdateHomePageSettingsRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> HomePageSettingsResponse:
    settings_svc.set_value(
        db,
        key=settings_svc.Keys.HOME_PAGE_ENABLED,
        value="true" if payload.enabled else "false",
        actor=admin,
    )
    record_audit_event(
        db,
        event_type=AuditEventType.home_page_toggled,
        actor_user_id=admin.id,
        target_type="settings",
        target_id="home_page",
        metadata={"enabled": payload.enabled},
        request=request,
    )
    db.commit()
    return HomePageSettingsResponse(enabled=payload.enabled)
