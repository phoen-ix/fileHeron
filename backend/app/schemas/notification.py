"""Notification + preference schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from ..models.notification import NotificationCategory
from ..models.user_notification_preference import NotificationChannel
from .common import APIBaseModel


class PreferenceItem(APIBaseModel):
    category: NotificationCategory
    channel: NotificationChannel
    # Security-critical categories the user can view but not disable.
    locked: bool = False
    # False for operational alerts: changeable here, but never by a one-tap
    # unsubscribe from an email. Distinct from `locked`, which is read-only.
    one_click: bool = True
    # A category chosen per topic (ops_alert, by reason) has one item per
    # topic: which one, and the heading the list groups it under. Its key in
    # an update is `<category>:<topic>`.
    topic: str | None = None
    group: str | None = None

    @classmethod
    def from_row(cls, row) -> PreferenceItem:
        """The ONE way to serialise a `notification_prefs.PrefRow`.

        Two routes built this by hand - the token-authed manage page and the
        signed-in account page - so a field added for one was silently absent
        from the other, and both flags here decide whether an alert can be
        switched off. `test_both_preference_routes_serialise_the_same_row`
        pins them together."""
        return cls(
            category=row.category,
            channel=row.channel,
            locked=row.locked,
            one_click=row.one_click,
            topic=row.topic,
            group=row.group,
        )


class PreferencesResponse(APIBaseModel):
    items: list[PreferenceItem]


class UpdatePreferencesRequest(APIBaseModel):
    """Body shape: `{<category>: <channel>}`. We don't enumerate keys
    here - Pydantic's dict-keyed model would be awkward - so the router
    validates each pair after parse."""

    preferences: dict[str, str] = Field(default_factory=dict)


class SubscriptionContextResponse(APIBaseModel):
    """Token-authed manage page: who the link belongs to + their preferences."""

    display_name: str
    items: list[PreferenceItem]


class UnsubscribeRequest(APIBaseModel):
    category: str


class UnsubscribeResponse(APIBaseModel):
    items: list[PreferenceItem]
    # Prior channel of the just-unsubscribed category, so the UI can offer Undo.
    category: str
    previous_channel: NotificationChannel


class NotificationItem(APIBaseModel):
    id: int
    category: NotificationCategory
    payload: dict[str, Any]
    link_url: str | None
    created_at: datetime
    read_at: datetime | None


class NotificationListResponse(APIBaseModel):
    items: list[NotificationItem]
    unread_count: int
    page: int
    page_size: int
    total: int


class MarkReadResponse(APIBaseModel):
    ok: bool
    unread_count: int
