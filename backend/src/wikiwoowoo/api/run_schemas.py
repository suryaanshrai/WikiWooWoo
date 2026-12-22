"""Request and response bodies for runs, notifications and streams."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from wikiwoowoo.api.schemas import StrictRequest
from wikiwoowoo.db.repos.run_submission import MAX_QUESTION_CHARS


class SubmitRunRequest(StrictRequest):
    request_id: str = Field(min_length=1, max_length=128)
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    mode: Literal["fast", "detailed"] | None = None
    interactive: bool | None = None
    chat_id: uuid.UUID | None = None


class SubmitRunResponse(BaseModel):
    run_id: uuid.UUID
    request_id: str
    chat_id: uuid.UUID
    chat_ordinal: int
    status: str
    phase: str | None = None
    queued_reason: str | None = None
    queue_position: int | None = None
    queue_wait_reason: str | None = None
    mode: Literal["fast", "detailed"]
    interactive: bool
    created_at: datetime
    stream_url: str


class RunSummaryItem(BaseModel):
    id: uuid.UUID
    request_id: str
    chat_id: uuid.UUID
    chat_ordinal: int
    question: str
    mode: str
    interactive: bool
    status: str
    phase: str | None = None
    queued_reason: str | None = None
    end_reason: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class PaginatedRunsResponse(BaseModel):
    items: list[RunSummaryItem]
    next_cursor: str | None = None
    has_more: bool


class RunBudgetResponse(BaseModel):
    searches_used: int
    searches_max: int
    fetches_used: int
    fetches_max: int
    fetch_failures: int
    fetch_failures_max: int
    lookups_used: int
    lookups_max: int
    cost_usd: float
    cost_cap_usd: float


class RunNotificationResponse(BaseModel):
    id: uuid.UUID
    status: str
    attempts: int
    delivered_at: datetime | None = None
    last_error: str | None = None


class RunEventItem(BaseModel):
    seq: int
    event_key: str
    type: str
    visibility: Literal["headline", "detail"]
    phase: str | None = None
    headline: str | None = None
    created_at: str
    payload: dict[str, Any]


class RunDetailResponse(BaseModel):
    run_id: uuid.UUID
    request_id: str
    chat_id: uuid.UUID
    chat_ordinal: int
    question: str
    mode: str
    preset_id: str
    interactive: bool
    status: str
    phase: str | None = None
    queued_reason: str | None = None
    end_reason: str | None = None
    queue_position: int | None = None
    queue_wait_reason: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    active_ms: int
    budget: RunBudgetResponse
    clarification: dict[str, Any] | None = None
    sub_questions: list[dict[str, Any]] = Field(default_factory=list)
    articles: list[dict[str, Any]] = Field(default_factory=list)
    answer: dict[str, Any] | None = None
    notification: RunNotificationResponse | None = None
    error: dict[str, Any] | None = None
    last_event_seq: int
    events: list[RunEventItem] | None = None


class ClarificationReplyRequest(StrictRequest):
    option_id: str | None = None
    free_text: str | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> ClarificationReplyRequest:
        if (self.option_id is None) == (self.free_text is None):
            raise ValueError("Provide exactly one of option_id or free_text.")
        return self


class ClarificationReplyResponse(BaseModel):
    run_id: uuid.UUID
    status: str
    queued_reason: str | None = None
    queue_position: int | None = None


class CancelRunResponse(BaseModel):
    run_id: uuid.UUID
    status: str
    end_reason: str | None = None


class NotificationAckResponse(BaseModel):
    id: uuid.UUID
    run_id: uuid.UUID
    status: str
    acked_at: datetime | None = None
    delivered_at: datetime | None = None
