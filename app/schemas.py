from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class KnowledgeDocumentInput(BaseModel):
    doc_id: str
    title: str
    content: str
    source_path: str = "api"
    version: str = "1"
    audience: str = "support"


class KnowledgeIngestRequest(BaseModel):
    documents: list[KnowledgeDocumentInput] = Field(min_length=1)


class ToolActionInput(BaseModel):
    ticket_id: str
    tool_name: str
    payload: dict[str, Any]


class TicketCreateRequest(BaseModel):
    customer_id: str = Field(min_length=1, max_length=120)
    order_id: str | None = Field(default=None, max_length=120)
    channel: str = Field(min_length=1, max_length=40)
    subject: str = Field(min_length=1, max_length=240)
    body: str = Field(min_length=1, max_length=10000)


class ApprovalInput(BaseModel):
    reviewer_id: str = Field(min_length=1, max_length=120)
    decision: Literal["approved", "rejected"]
    reason: str = Field(min_length=1, max_length=1000)


class EvaluationInput(BaseModel):
    case_ids: list[str] | None = None
