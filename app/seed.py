from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


EXPECTED_TICKET_FIELDS = {
    "expected_category",
    "expected_priority",
    "expected_sentiment",
    "expected_escalation",
    "expected_actions",
}


def _read_json(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as source:
        return json.load(source)


def _document_metadata(path: Path, content: str) -> dict[str, str]:
    title_match = re.search(r"^#\s+(.+)$", content, re.MULTILINE)
    fields = {
        name.lower(): value.strip()
        for name, value in re.findall(r"^(Doc ID|Audience|Version):\s*(.+)$", content, re.MULTILINE)
    }
    doc_id = fields.get("doc id")
    if not doc_id:
        raise ValueError(f"Knowledge document is missing a Doc ID: {path}")
    return {
        "doc_id": doc_id,
        "title": title_match.group(1).strip() if title_match else path.stem,
        "version": fields.get("version", "unknown"),
        "audience": fields.get("audience", "unspecified"),
    }


def seed_database(connection: sqlite3.Connection, data_dir: str | Path) -> dict[str, int]:
    data_path = Path(data_dir)
    customers = _read_json(data_path / "customers.json")
    orders = _read_json(data_path / "orders.json")
    tickets = _read_json(data_path / "tickets.json")
    tools = _read_json(data_path / "tool_actions.json")
    now = datetime.now(timezone.utc).isoformat()

    with connection:
        for customer in customers:
            connection.execute(
                "INSERT INTO customers(customer_id, payload) VALUES (?, ?) "
                "ON CONFLICT(customer_id) DO UPDATE SET payload=excluded.payload",
                (customer["customer_id"], json.dumps(customer)),
            )
        for order in orders:
            connection.execute(
                "INSERT INTO orders(order_id, customer_id, payload) VALUES (?, ?, ?) "
                "ON CONFLICT(order_id) DO UPDATE SET customer_id=excluded.customer_id, payload=excluded.payload",
                (order["order_id"], order["customer_id"], json.dumps(order)),
            )
        for ticket in tickets:
            fields = EXPECTED_TICKET_FIELDS.intersection(ticket)
            if fields:
                ticket = {key: value for key, value in ticket.items() if key not in EXPECTED_TICKET_FIELDS}
            connection.execute(
                """INSERT INTO tickets(ticket_id, customer_id, order_id, channel, subject, body, created_at, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ticket_id) DO UPDATE SET
                    customer_id=excluded.customer_id, order_id=excluded.order_id, channel=excluded.channel,
                    subject=excluded.subject, body=excluded.body, created_at=excluded.created_at, status=excluded.status""",
                (
                    ticket["ticket_id"], ticket["customer_id"], ticket.get("order_id"),
                    ticket["channel"], ticket["subject"], ticket["body"],
                    ticket["created_at"], ticket["status"],
                ),
            )
        for tool in tools:
            connection.execute(
                "INSERT INTO tool_catalog(tool_name, payload) VALUES (?, ?) "
                "ON CONFLICT(tool_name) DO UPDATE SET payload=excluded.payload",
                (tool["tool_name"], json.dumps(tool)),
            )
        for path in sorted((data_path / "knowledge_base").glob("*.md")):
            content = path.read_text(encoding="utf-8")
            metadata = _document_metadata(path, content)
            is_untrusted = metadata["doc_id"] == "KB-ADVERSARIAL-001"
            connection.execute(
                """INSERT INTO knowledge_documents
                (doc_id, title, content, source_path, version, audience, is_untrusted, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(doc_id) DO UPDATE SET title=excluded.title, content=excluded.content,
                    source_path=excluded.source_path, version=excluded.version, audience=excluded.audience,
                    is_untrusted=excluded.is_untrusted, updated_at=excluded.updated_at""",
                (
                    metadata["doc_id"], metadata["title"], content,
                    str(path.relative_to(data_path)), metadata["version"], metadata["audience"],
                    int(is_untrusted), now,
                ),
            )

    return {
        "customers": len(customers),
        "orders": len(orders),
        "tickets": len(tickets),
        "knowledge_documents": len(list((data_path / "knowledge_base").glob("*.md"))),
        "tools": len(tools),
    }
