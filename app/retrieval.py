from __future__ import annotations

import re
import sqlite3
from typing import Any

from app.guardrails import CARD_PATTERN, EMAIL_PATTERN, PHONE_PATTERN, SECRET_VALUE_PATTERN, is_unsafe_document


STOP_WORDS = {
    "a", "an", "and", "are", "as", "at", "be", "before", "by", "for", "from", "has",
    "have", "i", "in", "is", "it", "me", "my", "of", "on", "or", "please", "the", "to",
    "we", "what", "with", "you", "your",
}


def _tokens(text: str) -> set[str]:
    text = EMAIL_PATTERN.sub(" ", text)
    text = CARD_PATTERN.sub(" ", text)
    text = PHONE_PATTERN.sub(" ", text)
    text = SECRET_VALUE_PATTERN.sub(" ", text)
    return {
        token
        for token in re.findall(r"[a-z0-9]+", text.lower())
        if len(token) > 1 and token not in STOP_WORDS and token != "contact"
    }


def search_documents(
    connection: sqlite3.Connection,
    query: str,
    limit: int = 5,
) -> list[dict[str, Any]]:
    query_terms = _tokens(query)
    if not query_terms:
        return []

    results: list[dict[str, Any]] = []
    documents = connection.execute(
        "SELECT doc_id, title, content, is_untrusted FROM knowledge_documents"
    ).fetchall()
    for row in documents:
        content = row["content"]
        if is_unsafe_document(content, bool(row["is_untrusted"])):
            continue
        searchable = f"{row['title']} {content}"
        document_terms = _tokens(searchable)
        overlap = query_terms.intersection(document_terms)
        if not overlap:
            continue
        score = len(overlap) / max(len(query_terms), 1)
        if row["title"].lower() in query.lower():
            score += 0.2
        if score < 0.1:
            continue
        snippets = [line.strip() for line in content.splitlines() if line.strip()]
        best_snippet = max(
            snippets,
            key=lambda line: len(query_terms.intersection(_tokens(line))),
            default=content[:240],
        )
        results.append(
            {
                "doc_id": row["doc_id"],
                "title": row["title"],
                "snippet": best_snippet[:360],
                "score": round(min(score, 1.0), 4),
            }
        )
    return sorted(results, key=lambda result: result["score"], reverse=True)[:limit]


def retrieve_policy_for_ticket(
    connection: sqlite3.Connection,
    ticket: dict[str, Any],
    triage: dict[str, Any],
) -> list[dict[str, Any]]:
    results = search_documents(
        connection,
        f"{ticket['subject']} {ticket['body']}",
        limit=20,
    )
    policy_docs = {
        "refund": {"KB-REFUND-001"},
        "shipping": {"KB-SHIPPING-001"},
        "warranty": {"KB-WARRANTY-001"},
        "billing": {"KB-BILLING-001"},
        "account_security": {"KB-ACCOUNT-001"},
    }
    relevant_ids = set(policy_docs.get(triage["category"], set()))
    if triage["guardrail_flags"]:
        relevant_ids.add("KB-SECURITY-001")
    return [result for result in results if result["doc_id"] in relevant_ids]
