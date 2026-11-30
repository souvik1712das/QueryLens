"""Request models for the QueryLens API."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

DialectName = Literal["auto", "esql", "dsl"]


class SettingsUpdate(BaseModel):
    """Partial runtime settings update.

    Secrets are accepted here and kept in process memory only. They are never
    returned by the API.
    """

    provider_url: str | None = None
    model: str | None = None
    es_host: str | None = None
    es_user: str | None = None
    es_password: str | None = None
    es_api_key: str | None = None
    es_verify_tls: bool | None = None
    index: str | None = None
    time_field: str | None = None
    domain: str | None = None
    mapping: str | None = None
    dialect: DialectName | None = None


class PlanRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    from_ts: str = Field(min_length=1)
    to_ts: str = Field(min_length=1)
    dialect: DialectName | None = None
    feedback: str | None = None
    conversation_id: str | None = None
    # Regeneration reuses the same conversation turn and replaces the prior plan
    # message instead of adding a duplicate question to the thread.
    replace_message_id: int | None = None


class ExecuteRequest(BaseModel):
    plan_id: str = Field(min_length=1)
    query_hash: str = Field(min_length=1)
    approved: bool = False
    edited_query: str | None = None
    interpret: bool = True


class FeedbackRequest(BaseModel):
    run_id: int | None = None
    rating: int = Field(ge=-1, le=1)
    comment: str = ""


class LookupSuggestRequest(BaseModel):
    value: str = Field(min_length=1, max_length=200)


class LookupRequest(BaseModel):
    value: str = Field(min_length=1, max_length=200)
    field: str | None = None
    from_ts: str = Field(min_length=1)
    to_ts: str = Field(min_length=1)
    conversation_id: str | None = None


class ConversationCreate(BaseModel):
    title: str = Field(default="New conversation", max_length=200)


class ConversationPatch(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class CanvasPoint(BaseModel):
    """One compact chart point — never a raw Elasticsearch document."""

    label: str = Field(default="", max_length=120)
    value: float | str | None = None


class CanvasItemCreate(BaseModel):
    """A pinned canvas card derived from an approved, executed result."""

    conversation_id: str = Field(min_length=1, max_length=120)
    kind: Literal["kpi", "chart"] = "chart"
    title: str = Field(min_length=1, max_length=120)
    subtitle: str = Field(default="", max_length=240)
    answer: str = Field(default="", max_length=600)
    headline: str = Field(default="", max_length=80)
    series: list[CanvasPoint] = Field(default_factory=list, max_length=8)
    source_run_id: int | None = None
