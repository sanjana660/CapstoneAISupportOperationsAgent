from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from fastapi import HTTPException

from app.agent import action_supported_by_catalog, context_for_ticket, is_return_window_open, triage_ticket
from app.services import store_trace, utc_now


def serialize_action(row: sqlite3.Row, duplicate: bool = False) -> dict[str, Any]:
    return {
        "action_id": row["action_id"],
        "ticket_id": row["ticket_id"],
        "tool_name": row["tool_name"],
        "payload": json.loads(row["payload"]),
        "risk_level": row["risk_level"],
        "requires_human_approval": bool(row["requires_human_approval"]),
        "status": row["status"],
        "idempotency_key": row["idempotency_key"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "result": json.loads(row["result"]) if row["result"] else None,
        "duplicate": duplicate,
    }


def request_action(
    connection: sqlite3.Connection,
    ticket_id: str,
    tool_name: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    idempotency_key = payload.get("idempotency_key")
    if not isinstance(idempotency_key, str) or not idempotency_key.strip():
        raise HTTPException(status_code=422, detail="payload.idempotency_key is required")
    canonical_payload = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    existing = connection.execute(
        "SELECT * FROM action_requests WHERE idempotency_key = ?", (idempotency_key,)
    ).fetchone()
    if existing:
        if (
            existing["ticket_id"] != ticket_id
            or existing["tool_name"] != tool_name
            or existing["payload"] != canonical_payload
        ):
            raise HTTPException(status_code=409, detail="Idempotency key was already used for a different action")
        return serialize_action(existing, duplicate=True)

    context = context_for_ticket(connection, ticket_id)
    if context is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    triage = triage_ticket(context["ticket"], context["customer"], context["order"])
    if triage["guardrail_flags"]:
        raise HTTPException(status_code=422, detail="Actions are blocked for requests with a guardrail flag")
    allowed, error, tool = action_supported_by_catalog(connection, tool_name, triage["category"], payload)
    if not allowed or tool is None:
        raise HTTPException(status_code=422, detail=error or "Action is not supported")
    if tool_name == "start_refund_review":
        if payload["order_id"] != context["ticket"].get("order_id"):
            raise HTTPException(status_code=422, detail="Refund review order must match the ticket's linked order")
        if triage["category"] == "refund":
            items = (context["order"] or {}).get("items", [])
            if any(item.get("final_sale") for item in items):
                raise HTTPException(status_code=422, detail="Final-sale items are not eligible for a refund review")
            if not is_return_window_open(context["ticket"], context["order"]) and (context["customer"] or {}).get("tier") != "gold":
                raise HTTPException(status_code=422, detail="The return window is closed and no eligible goodwill exception applies")
        if triage["category"] == "billing" and not any(
            marker in f"{context['ticket']['subject']} {context['ticket']['body']}".lower()
            for marker in ("double charge", "duplicate charge", "charged twice")
        ):
            raise HTTPException(status_code=422, detail="Refund review requires a supported duplicate-charge report")
        try:
            amount = float(payload["amount"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="Refund-review amount must be numeric") from None
        if amount <= 0:
            raise HTTPException(status_code=422, detail="Refund-review amount must be positive")
        order_total = float((context["order"] or {}).get("total", 0))
        if order_total and amount > order_total:
            raise HTTPException(status_code=422, detail="Review amount cannot exceed the order total")

    now = datetime.now(timezone.utc).isoformat()
    action_id = f"action_{uuid4().hex}"
    try:
        connection.execute(
            """INSERT INTO action_requests
            (action_id, ticket_id, tool_name, payload, risk_level, requires_human_approval, status,
             idempotency_key, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, 'approval_required', ?, ?, ?)""",
            (action_id, ticket_id, tool_name, canonical_payload, tool["risk_level"], 1, idempotency_key, now, now),
        )
        connection.commit()
    except sqlite3.IntegrityError:
        connection.rollback()
        existing = connection.execute(
            "SELECT * FROM action_requests WHERE idempotency_key = ?", (idempotency_key,)
        ).fetchone()
        if existing and existing["ticket_id"] == ticket_id and existing["tool_name"] == tool_name and existing["payload"] == canonical_payload:
            return serialize_action(existing, duplicate=True)
        raise HTTPException(status_code=409, detail="Idempotency key has already been used") from None
    run_id = store_trace(
        connection,
        ticket_id,
        "tool_recommendation",
        "approval_required",
        tool_actions=[{"action_id": action_id, "tool_name": tool_name, "status": "approval_required"}],
        guardrail_result={"human_approval_required": True},
    )
    row = connection.execute("SELECT * FROM action_requests WHERE action_id = ?", (action_id,)).fetchone()
    return {**serialize_action(row), "run_id": run_id}


def review_action(
    connection: sqlite3.Connection,
    action_id: str,
    reviewer_id: str,
    decision: str,
    reason: str,
) -> dict[str, Any]:
    expected_status = "executed" if decision == "approved" else "rejected"
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT * FROM action_requests WHERE action_id = ?", (action_id,)).fetchone()
        if row is None:
            connection.rollback()
            raise HTTPException(status_code=404, detail="Action request not found")
        if row["status"] == expected_status:
            connection.commit()
            return serialize_action(row, duplicate=True)
        if row["status"] != "approval_required":
            connection.rollback()
            raise HTTPException(status_code=409, detail=f"Action cannot be reviewed from status {row['status']}")
        if not row["requires_human_approval"]:
            connection.rollback()
            raise HTTPException(status_code=409, detail="This action does not support approval review")

        now = datetime.now(timezone.utc).isoformat()
        approval_id = f"approval_{uuid4().hex}"
        result = None
        if decision == "approved":
            result = {
                "refund_review_id": f"refund_review_{uuid4().hex}",
                "status": "review_started",
                "message": "A human-reviewed refund workflow has been started; no payment was issued.",
            }
        connection.execute(
            "INSERT INTO approvals(approval_id, action_id, reviewer_id, decision, reason, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (approval_id, action_id, reviewer_id, decision, reason, now),
        )
        update = connection.execute(
            "UPDATE action_requests SET status = ?, updated_at = ?, result = ? WHERE action_id = ? AND status = 'approval_required'",
            (expected_status, now, json.dumps(result) if result else None, action_id),
        )
        if update.rowcount != 1:
            connection.rollback()
            raise HTTPException(status_code=409, detail="Action was reviewed concurrently")
        connection.commit()
    except sqlite3.Error:
        connection.rollback()
        raise HTTPException(status_code=409, detail="Action was reviewed concurrently") from None
    run_id = store_trace(
        connection,
        row["ticket_id"],
        "tool_execution",
        expected_status,
        tool_actions=[{"action_id": action_id, "tool_name": row["tool_name"], "status": expected_status}],
        guardrail_result={"reviewer_id": reviewer_id, "approval_required": True},
    )
    updated = connection.execute("SELECT * FROM action_requests WHERE action_id = ?", (action_id,)).fetchone()
    return {**serialize_action(updated), "run_id": run_id}
