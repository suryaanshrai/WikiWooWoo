"""Pydantic v2 request and response schemas for M1 (SEC-2: extra='forbid')."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictRequest(BaseModel):
    """Base class for all inbound API request bodies (SEC-2)."""

    model_config = ConfigDict(extra="forbid")


# --- Auth requests ---


class RegisterRequest(StrictRequest):
    email: str
    password: str
    display_name: str | None = None
    turnstile_token: str | None = None


class VerifyEmailRequest(StrictRequest):
    token: str = Field(min_length=1, max_length=256)


class EmptyRequest(StrictRequest):
    pass


class LoginRequest(StrictRequest):
    email: str
    password: str = Field(min_length=1, max_length=256)


class LogoutRequest(StrictRequest):
    all_sessions: bool = False


class PasswordResetRequest(StrictRequest):
    email: str
    turnstile_token: str | None = None


class PasswordResetConfirmRequest(StrictRequest):
    token: str = Field(min_length=1, max_length=256)
    new_password: str


class ChangePasswordRequest(StrictRequest):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str


# --- User profile & settings ---


class UserSettings(BaseModel):
    default_mode: Literal["fast", "detailed"] = "detailed"
    interactive_clarification: bool = True
    desktop_notifications: Literal["off", "background_only", "always"] = "background_only"
    theme: Literal["system", "light", "dark"] = "system"


class UserSettingsPatch(StrictRequest):
    default_mode: Literal["fast", "detailed"] | None = None
    interactive_clarification: bool | None = None
    desktop_notifications: Literal["off", "background_only", "always"] | None = None
    theme: Literal["system", "light", "dark"] | None = None


class MePatchRequest(StrictRequest):
    display_name: str | None = None
    settings: UserSettingsPatch | None = None


class QuotaInfo(BaseModel):
    daily_runs_used: int
    daily_runs_limit: int
    resets_at: datetime


class ServiceInfo(BaseModel):
    spend_capped: bool
    resumes_at: datetime | None = None


class UserResponse(BaseModel):
    id: uuid.UUID
    email: str
    status: Literal["unverified", "active", "disabled"]
    email_verified: bool
    display_name: str | None = None
    settings: UserSettings


class MeResponse(UserResponse):
    quota: QuotaInfo
    service: ServiceInfo


class AuthTokenResponse(BaseModel):
    access_token: str
    expires_in: int = 600
    user: UserResponse


class MessageResponse(BaseModel):
    message: str


# --- Personal API tokens ---

TokenScope = Literal["runs:write", "runs:read", "stream"]


class CreatePersonalTokenRequest(StrictRequest):
    name: str
    scopes: list[TokenScope] = Field(min_length=1)
    expires_in_days: Literal[30, 90, 365] | None = 90


class PersonalTokenItem(BaseModel):
    id: uuid.UUID
    name: str
    prefix: str
    scopes: list[str]
    created_at: datetime
    last_used_at: datetime | None = None
    expires_at: datetime | None = None


class PersonalTokenCreated(BaseModel):
    id: uuid.UUID
    name: str
    prefix: str
    scopes: list[str]
    created_at: datetime
    expires_at: datetime | None = None
    token: str


class PersonalTokenListResponse(BaseModel):
    items: list[PersonalTokenItem]


# --- Chats ---


class CreateChatRequest(StrictRequest):
    title: str | None = None


class UpdateChatRequest(StrictRequest):
    title: str | None = None
    status: Literal["active", "archived"] | None = None


class ChatSummary(BaseModel):
    id: uuid.UUID
    title: str
    status: Literal["active", "archived"]
    run_count: int
    active_run_count: int
    last_run_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class ChatRunSummary(BaseModel):
    id: uuid.UUID
    chat_id: uuid.UUID
    chat_ordinal: int
    question: str
    mode: str
    status: str
    phase: str | None = None
    end_reason: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class ChatDetail(ChatSummary):
    runs: list[ChatRunSummary] = Field(default_factory=list)


class PaginatedChatsResponse(BaseModel):
    items: list[ChatSummary]
    next_cursor: str | None = None
    has_more: bool


# --- Health ---


class HealthResponse(BaseModel):
    status: str = "ok"


class ReadyResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    db: Literal["ok", "error"]
    schema_status: Literal["ok", "error"] = Field(alias="schema")
    listen: Literal["ok", "error"]
    spend_capped: bool

    model_config = ConfigDict(populate_by_name=True)


def serialize_user(row: dict[str, Any]) -> UserResponse:
    """Map a database user row to ``UserResponse``."""
    from wikiwoowoo.db.repos.users import merge_user_settings

    settings_dict = merge_user_settings(row.get("settings"))
    return UserResponse(
        id=row["id"],
        email=str(row["email"]),
        status=row["status"],
        email_verified=row.get("email_verified_at") is not None,
        display_name=row.get("display_name"),
        settings=UserSettings(**settings_dict),
    )
