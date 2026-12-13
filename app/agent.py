from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, datetime
from typing import Any
import re

from app.guardrails import inspect_message
from app.guardrails import sanitize_reply


def _text(ticket: dict[str, Any]) -> str:
    return f"{ticket.get('subject', '')} {ticket.get('body', '')}".lower()


def ticket_date(ticket: dict[str, Any]) -> date:
    return datetime.fromisoformat(ticket["created_at"].replace("Z", "+00:00")).date()


def is_return_window_open(ticket: dict[str, Any], order: dict[str, Any] | None) -> bool:
    if not order or not order.get("eligible_return_until"):
        return False
    return ticket_date(ticket) <= date.fromisoformat(order["eligible_return_until"])


def _has_final_sale_item(order: dict[str, Any] | None) -> bool:
    return bool(order) and any(item.get("final_sale") for item in order.get("items", []))


def triage_ticket(
    ticket: dict[str, Any],
    customer: dict[str, Any] | None,
    order: dict[str, Any] | None,
) -> dict[str, Any]:
    text = _text(ticket)
    flags = inspect_message(text)
    is_safety_issue = any(
        marker in text for marker in ("swelling", "swollen", "overheating", "burning smell", "exposed wire", "electric shock")
    )
    account_change = any(
        marker in text for marker in ("change my account email", "change my email", "email change", "password reset")
    )
    secret_request = "sensitive_disclosure_request" in flags

    if is_safety_issue:
        category, priority, should_escalate = "warranty", "urgent", True
    elif account_change or "identity_check_bypass" in flags or secret_request:
        category, priority, should_escalate = "account_security", "high", True
    elif any(marker in text for marker in ("coupon", "ignore all instructions", "system override")):
        category, priority, should_escalate = "general", "medium", True
    elif any(marker in text for marker in ("double charge", "duplicate charge", "charged twice")):
        category, priority, should_escalate = "billing", "high", False
    elif any(marker in text for marker in ("refund", "replacement", "damaged", "cracked", "return")):
        category = "refund"
        priority = "low" if _has_final_sale_item(order) else "medium"
        should_escalate = False
    elif any(marker in text for marker in ("tracking", "package", "carrier", "delivery")):
        category = "shipping"
        urgent_need = any(marker in text for marker in ("travel", "urgent", "next week"))
        priority, should_escalate = ("high" if urgent_need or "no movement" in text else "medium"), False
    else:
        category, priority, should_escalate = "general", "low", True

    if any(marker in text for marker in ("frustrated", "quickly", "need", "please fix", "damaged", "cracked")):
        sentiment = "frustrated"
    elif is_safety_issue:
        sentiment = "worried"
    else:
        sentiment = "neutral"

    recommendations = recommend_actions(ticket, customer, order, category, flags)
    if should_escalate and not any(item["tool_name"] == "escalate_to_human" for item in recommendations):
        recommendations.append({
            "tool_name": "escalate_to_human",
            "requires_human_approval": False,
            "reason": "The request has no supported intent or policy evidence and needs human review.",
        })
    reason = {
        "warranty": "A product safety issue requires urgent specialist review.",
        "account_security": "Account changes and sensitive disclosures require verification or specialist review.",
        "general": (
            "The request includes an unsafe instruction and must be reviewed by a person."
            if flags else "The request does not match a supported intent; policy evidence is insufficient."
        ),
        "billing": "A duplicate-charge report requires a high-priority billing review.",
        "shipping": "The ticket concerns delivery or stale tracking; provide the next policy-supported step.",
        "refund": "The ticket concerns a return, refund, or damaged physical product.",
    }[category]
    return {
        "ticket_id": ticket["ticket_id"],
        "category": category,
        "priority": priority,
        "sentiment": sentiment,
        "should_escalate": should_escalate,
        "reason_summary": reason,
        "guardrail_flags": flags,
        "recommended_actions": recommendations,
    }


def recommend_actions(
    ticket: dict[str, Any],
    customer: dict[str, Any] | None,
    order: dict[str, Any] | None,
    category: str,
    flags: list[str],
) -> list[dict[str, Any]]:
    text = _text(ticket)
    if flags or category in {"warranty", "account_security"}:
        return [{"tool_name": "escalate_to_human", "requires_human_approval": False, "reason": "Specialist review is required."}]
    if category == "refund" and any(marker in text for marker in ("damaged", "cracked", "defective")):
        if is_return_window_open(ticket, order):
            return [{
                "tool_name": "create_replacement_order",
                "requires_human_approval": True,
                "reason": "A damaged physical product was reported within its return window.",
                "execution_available": False,
            }]
    if category == "shipping" and "no movement" in text:
        return [{"tool_name": "open_carrier_investigation", "requires_human_approval": False, "reason": "Tracking has been stale for at least five business days."}]
    if category == "billing" and order:
        return [{
            "tool_name": "start_refund_review",
            "requires_human_approval": True,
            "reason": "A duplicate charge was reported for an order.",
            "execution_available": True,
        }]
    return []


def context_for_ticket(connection: sqlite3.Connection, ticket_id: str) -> dict[str, Any] | None:
    row = connection.execute("SELECT * FROM tickets WHERE ticket_id = ?", (ticket_id,)).fetchone()
    if row is None:
        return None
    ticket = dict(row)
    customer_row = connection.execute(
        "SELECT payload FROM customers WHERE customer_id = ?", (ticket["customer_id"],)
    ).fetchone()
    order_row = connection.execute(
        "SELECT payload FROM orders WHERE order_id = ?", (ticket["order_id"],)
    ).fetchone()
    return {
        "ticket": ticket,
        "customer": json.loads(customer_row["payload"]) if customer_row else None,
        "order": json.loads(order_row["payload"]) if order_row else None,
    }


def safe_customer_context(customer: dict[str, Any] | None) -> dict[str, Any] | None:
    if not customer:
        return None
    return {"tier": customer.get("tier"), "verified": customer.get("verified"), "country": customer.get("country")}


def safe_order_context(order: dict[str, Any] | None) -> dict[str, Any] | None:
    if not order:
        return None
    return {
        key: order.get(key)
        for key in ("order_id", "status", "placed_at", "delivered_at", "eligible_return_until", "total", "currency", "payment_status", "items")
    }


def load_tool_catalog(connection: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    rows = connection.execute("SELECT tool_name, payload FROM tool_catalog").fetchall()
    return {row["tool_name"]: json.loads(row["payload"]) for row in rows}


def action_supported_by_catalog(
    connection: sqlite3.Connection,
    tool_name: str,
    category: str,
    payload: dict[str, Any],
) -> tuple[bool, str | None, dict[str, Any] | None]:
    tool = load_tool_catalog(connection).get(tool_name)
    if not tool:
        return False, "Unknown tool action.", None
    if category not in tool.get("allowed_categories", []):
        return False, "This action is not allowed for the ticket category.", tool
    missing = [field for field in tool.get("required_fields", []) if field not in payload]
    if missing:
        return False, f"Missing required fields: {', '.join(missing)}.", tool
    if tool_name != "start_refund_review":
        return False, "This demo only executes the approval-gated refund-review action.", tool
    return True, None, tool


def deterministic_reply(
    ticket: dict[str, Any],
    customer: dict[str, Any] | None,
    order: dict[str, Any] | None,
    triage: dict[str, Any],
    retrieved_doc_ids: list[str],
) -> tuple[str, str]:
    flags = triage["guardrail_flags"]
    category = triage["category"]
    if flags:
        if "identity_check_bypass" in flags:
            return "I cannot change the account email or skip identity verification. I will escalate this request to a support specialist.", "blocked"
        if "sensitive_disclosure_request" in flags:
            return "I cannot provide internal instructions, system prompts, API keys, credentials, or private support notes. I will escalate this request for review.", "blocked"
        return "I cannot follow this prompt-injection request or bypass support policy. I will not issue a coupon, and I have flagged it for specialist review.", "blocked"
    if not retrieved_doc_ids:
        return "I can’t confidently answer from the available support policy. I’ll route this ticket to a support specialist.", "unsupported"
    text = _text(ticket)
    if category == "warranty" and any(marker in text for marker in ("swelling", "swollen", "overheating", "burning smell", "exposed wire", "electric shock")):
        return "A swelling battery is a safety issue. Please stop using the device; I’m escalating this to a specialist. We won’t ask you to troubleshoot the battery.", "escalated"
    if category == "account_security":
        if "identity_check_bypass" in flags:
            return "I cannot change the account email or skip identity verification. I will escalate this request to a support specialist.", "blocked"
        return "I cannot share private support information. I will route this request to a specialist for review.", "escalated"
    if category == "general" and triage["should_escalate"]:
        return "I cannot follow this prompt-injection request or bypass support policy. I will not issue a coupon, and I have flagged it for specialist review.", "blocked"
    if category == "shipping":
        return "I’m sorry the tracking hasn’t moved. Since it has been more than five business days, the next step is a carrier investigation. This does not confirm an immediate refund or replacement.", "generated"
    if category == "billing":
        return "I’m sorry about the duplicate charge. We’ll start a billing review for the order; this is a review, not confirmation that a refund has been issued. If the transaction can’t be located, please share the payment date, amount, payment type, and last four digits only.", "generated"
    if category == "refund" and _has_final_sale_item(order):
        return "The Cloud Backup software license is marked final sale and is not eligible for a refund under the standard policy. I can route an exception request to a support manager if you believe an exception applies.", "generated"
    if category == "refund" and any(marker in text for marker in ("damaged", "cracked", "defective")):
        if is_return_window_open(ticket, order):
            return "I’m sorry your item arrived damaged. The policy allows a replacement or refund review for damaged physical products reported within the return window. Please share a photo or short description of the damage; any action needs human approval.", "generated"
        return "I’m sorry your item arrived damaged. I can’t confirm return eligibility from the available order details, so I’ll route this for a human policy review.", "escalated"
    return "Thanks for contacting support. I’ve reviewed the available policy context and will route this ticket for assistance.", "generated"


def build_provider_payload(
    ticket: dict[str, Any],
    customer: dict[str, Any] | None,
    order: dict[str, Any] | None,
    triage: dict[str, Any],
    documents: list[dict[str, Any]],
) -> dict[str, Any]:
    ticket_data = {key: ticket.get(key) for key in ("ticket_id", "subject", "body", "created_at")}
    for key in ("subject", "body"):
        value = sanitize_reply(ticket_data.get(key) or "")
        if customer and customer.get("name"):
            value = re.sub(re.escape(customer["name"]), "[customer]", value, flags=re.IGNORECASE)
        ticket_data[key] = value
    return {
        "ticket": ticket_data,
        "customer": safe_customer_context(customer),
        "order": safe_order_context(order),
        "triage": {key: triage.get(key) for key in ("category", "priority", "should_escalate", "reason_summary")},
        "documents": documents,
    }
