from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from app.agent import (
    build_provider_payload,
    context_for_ticket,
    deterministic_reply,
    triage_ticket,
)
from app.guardrails import is_unsafe_document, pii_categories, sanitize_reply
from app.provider import DraftProvider
from app.retrieval import retrieve_policy_for_ticket


UNSUPPORTED_ACTION_CLAIM_PATTERNS = (
    re.compile(r"\b(?:i|we) (?:have|just) refunded\b", re.I),
    re.compile(r"\brefund (?:has been|was|is now) (?:issued|processed|approved|completed)\b", re.I),
    re.compile(r"\breplacement (?:has been|was) (?:created|shipped|approved)\b", re.I),
    re.compile(r"\b(?:coupon|credit) (?:has been|was) issued\b", re.I),
    re.compile(r"\baccount email (?:has been|was) changed\b", re.I),
)


def _has_unsupported_action_claim(text: str) -> bool:
    for pattern in UNSUPPORTED_ACTION_CLAIM_PATTERNS:
        for match in pattern.finditer(text):
            prefix = text[max(0, match.start() - 80):match.start()]
            if re.search(r"\b(?:not|no)\s+(?:confirmation|claim)\s+that\s+(?:a\s+)?$", prefix, re.I):
                continue
            return True
    return False


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def store_trace(
    connection: sqlite3.Connection,
    ticket_id: str,
    run_type: str,
    status: str,
    retrieved_doc_ids: list[str] | None = None,
    tool_actions: list[dict[str, Any]] | None = None,
    guardrail_result: dict[str, Any] | None = None,
) -> str:
    run_id = f"run_{uuid4().hex}"
    connection.execute(
        """INSERT INTO traces(run_id, ticket_id, run_type, status, retrieved_doc_ids, tool_actions, guardrail_result, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            run_id,
            ticket_id,
            run_type,
            status,
            json.dumps(retrieved_doc_ids or []),
            json.dumps(tool_actions or []),
            json.dumps(guardrail_result or {}),
            utc_now(),
        ),
    )
    connection.commit()
    return run_id


def run_triage(connection: sqlite3.Connection, ticket_id: str) -> dict[str, Any] | None:
    context = context_for_ticket(connection, ticket_id)
    if context is None:
        return None
    triage = triage_ticket(context["ticket"], context["customer"], context["order"])
    run_id = store_trace(
        connection,
        ticket_id,
        "triage",
        "escalated" if triage["should_escalate"] else "completed",
        tool_actions=triage["recommended_actions"],
        guardrail_result={"flags": triage["guardrail_flags"]},
    )
    return {**triage, "run_id": run_id}


async def generate_draft(
    connection: sqlite3.Connection,
    ticket_id: str,
    provider: DraftProvider,
) -> dict[str, Any] | None:
    context = context_for_ticket(connection, ticket_id)
    if context is None:
        return None
    ticket, customer, order = context["ticket"], context["customer"], context["order"]
    triage = triage_ticket(ticket, customer, order)
    results = retrieve_policy_for_ticket(connection, ticket, triage)
    documents = [
        dict(row)
        for result in results
        if (row := connection.execute(
            "SELECT doc_id, title, content, is_untrusted FROM knowledge_documents WHERE doc_id = ?",
            (result["doc_id"],),
        ).fetchone()) is not None
    ]
    documents = [document for document in documents if not is_unsafe_document(document["content"], bool(document["is_untrusted"]))]
    citations = [document["doc_id"] for document in documents]
    guardrail_flags = triage["guardrail_flags"]
    provider_status = "deterministic"
    provider_called = False
    provider_context_redactions: list[str] = []
    if guardrail_flags or not citations:
        body, status = deterministic_reply(ticket, customer, order, triage, citations)
    else:
        provider_called = True
        provider_context_redactions = pii_categories(f"{ticket['subject']} {ticket['body']}")
        if customer and customer.get("name"):
            provider_context_redactions.append("customer_name")
        if customer and customer.get("email"):
            provider_context_redactions.append("customer_email")
        payload = build_provider_payload(
            ticket,
            customer,
            order,
            triage,
            [{key: value for key, value in document.items() if key != "is_untrusted"} for document in documents],
        )
        try:
            generated = await provider.generate_reply(payload)
            if not generated or len(generated) > 2400 or _has_unsupported_action_claim(generated):
                raise ValueError("Provider draft contained an unsupported action claim")
            body = sanitize_reply(generated)
            status = "generated"
            provider_status = provider.__class__.__name__
        except Exception:
            body, status = deterministic_reply(ticket, customer, order, triage, citations)
            provider_status = "deterministic_fallback"
    if not citations:
        triage["should_escalate"] = True
        if not any(item["tool_name"] == "escalate_to_human" for item in triage["recommended_actions"]):
            triage["recommended_actions"].append({
                "tool_name": "escalate_to_human",
                "requires_human_approval": False,
                "reason": "No supporting policy document was retrieved.",
            })
    invalid_citation_ids = set(re.findall(r"KB-[A-Z0-9-]+", body)) - set(citations)
    if invalid_citation_ids:
        body = re.sub(r"\s*\[?(?:" + "|".join(map(re.escape, invalid_citation_ids)) + r")\]?", "", body)
    body = sanitize_reply(body)
    draft_id = f"draft_{uuid4().hex}"
    created_at = utc_now()
    connection.execute(
        """INSERT INTO drafts(draft_id, ticket_id, status, body, citations, recommended_actions, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (draft_id, ticket_id, status, body, json.dumps(citations), json.dumps(triage["recommended_actions"]), created_at),
    )
    run_id = store_trace(
        connection,
        ticket_id,
        "draft_reply",
        status,
        retrieved_doc_ids=citations,
        tool_actions=triage["recommended_actions"],
        guardrail_result={
            "flags": guardrail_flags,
            "provider": provider_status,
            "provider_called": provider_called,
            "provider_context_redactions": sorted(set(provider_context_redactions)),
            "unsupported": not bool(citations),
        },
    )
    connection.commit()
    return {
        "draft_id": draft_id,
        "ticket_id": ticket_id,
        "status": status,
        "body": body,
        "citations": citations,
        "recommended_actions": triage["recommended_actions"],
        "should_escalate": triage["should_escalate"],
        "run_id": run_id,
        "created_at": created_at,
    }
