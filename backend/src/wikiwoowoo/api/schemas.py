"""Request and response bodies for accounts, chats, tokens and health."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from wikiwoowoo.db.repos.map_overviews import Kind as OverviewKind
from wikiwoowoo.db.repos.research_map import MAX_QUESTIONS
from wikiwoowoo.db.repos.users import merge_user_settings


class StrictRequest(BaseModel):
    """Request body that refuses unknown fields."""

    model_config = ConfigDict(extra="forbid")


class RegisterRequest(StrictRequest):
    email: str
    password: str
    display_name: str | None = None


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


class PasswordResetConfirmRequest(StrictRequest):
    token: str = Field(min_length=1, max_length=256)
    new_password: str


class ChangePasswordRequest(StrictRequest):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str


class UserSettings(BaseModel):
    default_mode: Literal["fast", "detailed"]
    interactive_clarification: bool
    desktop_notifications: Literal["off", "background_only", "always"]
    theme: Literal["system", "light", "dark"]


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


class MapClaim(BaseModel):
    text: str
    page_ids: list[int]


class MapQuestion(BaseModel):
    """`number` counts from the oldest question on, so it never changes."""

    run_id: uuid.UUID
    number: int
    chat_id: uuid.UUID
    chat_title: str | None
    question: str
    status: str
    created_at: datetime
    summary: str
    page_ids: list[int]
    topic_ids: list[uuid.UUID]
    claims: list[MapClaim]
    gaps: list[str]


class MapArticle(BaseModel):
    page_id: int
    title: str
    url: str


class MapTopic(BaseModel):
    id: uuid.UUID
    label: str


class MapRelation(BaseModel):
    """Two questions whose answers cite passages with a similar content."""

    run_ids: tuple[uuid.UUID, uuid.UUID]
    score: float


class MapGroup(BaseModel):
    label: str
    run_ids: list[uuid.UUID]


class ResearchMapResponse(BaseModel):
    """The newest answered questions; `total_questions` also counts those left out.

    `similar` has every pair above the limit, the closest first. `relations` has the few worth
    drawing: without a common article and at most three per question.
    """

    chat_title: str | None = None
    chat_archived: bool
    questions: list[MapQuestion]
    articles: list[MapArticle]
    topics: list[MapTopic]
    similar: list[MapRelation]
    relations: list[MapRelation]
    groups: list[MapGroup]
    total_questions: int


class OverviewRequest(StrictRequest):
    """The questions to sum up, by the ids of their runs."""

    run_ids: list[uuid.UUID] = Field(max_length=MAX_QUESTIONS)
    kind: OverviewKind = "summary"


class OverviewStatement(BaseModel):
    text: str
    run_ids: list[uuid.UUID]


class OverviewContent(BaseModel):
    findings: list[OverviewStatement]
    connections: list[OverviewStatement]
    gaps: list[OverviewStatement]
    next_questions: list[OverviewStatement]


class MapOverviewResponse(BaseModel):
    """`content` is the last text that succeeded, also while a new one is written."""

    run_ids: list[uuid.UUID]
    kind: OverviewKind
    status: Literal["queued", "writing", "ready", "failed"]
    error: Literal["spend_capped", "failed"] | None = None
    content: OverviewContent | None = None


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
    return UserResponse(
        id=row["id"],
        email=str(row["email"]),
        status=row["status"],
        email_verified=row.get("email_verified_at") is not None,
        display_name=row.get("display_name"),
        settings=UserSettings(**merge_user_settings(row.get("settings"))),
    )
