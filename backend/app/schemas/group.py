"""Group schemas (Phase 4)."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from .common import APIBaseModel


class CreateGroupRequest(APIBaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=4000)
    members_see_uploads: bool = False


class UpdateGroupRequest(APIBaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=4000)
    members_see_uploads: bool | None = None


class GroupMemberItem(APIBaseModel):
    user_id: int
    display_name: str
    email: str
    role: str
    joined_at: datetime


class GroupResponse(APIBaseModel):
    id: int
    name: str
    description: str | None
    members_see_uploads: bool
    created_at: datetime
    created_by_id: int
    # None to a client: how many people a group holds is the company's business
    # (a client in "All clients" read the size of the customer base off it).
    member_count: int | None


class GroupDetailResponse(GroupResponse):
    members: list[GroupMemberItem]


class GroupListResponse(APIBaseModel):
    items: list[GroupResponse]


class AddGroupMembersRequest(APIBaseModel):
    user_ids: list[int] = Field(..., min_length=1, max_length=1000)
