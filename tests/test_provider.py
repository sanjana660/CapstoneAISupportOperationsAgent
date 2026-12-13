import asyncio
import json
from pathlib import Path

from app.db import create_connection, initialize_database
from app.provider import DeterministicProvider
from app.seed import seed_database
from app.services import generate_draft


class MockProvider:
    def __init__(self):
        self.payload = None

    async def generate_reply(self, payload):
        self.payload = payload
        return "Please review the order. Contact aisha.rao@example.com. Reference KB-DOES-NOT-EXIST."


class OverreachingProvider:
    async def generate_reply(self, payload):
        return "We have refunded the order and the replacement has been created."


def test_provider_is_swappable_and_draft_scrubs_pii_and_unknown_citations():
    connection = create_connection(":memory:")
    initialize_database(connection)
    seed_database(connection, Path("data"))
    connection.execute(
        "UPDATE tickets SET body = body || ' Contact aisha.rao@example.com at +91 9876543210.' WHERE ticket_id = 'tkt_9001'"
    )
    provider = MockProvider()

    result = asyncio.run(generate_draft(connection, "tkt_9001", provider))

    assert provider.payload["customer"] == {"tier": "gold", "verified": True, "country": "IN"}
    assert "aisha.rao@example.com" not in provider.payload["ticket"]["body"]
    assert "9876543210" not in provider.payload["ticket"]["body"]
    assert "aisha.rao@example.com" not in result["body"]
    assert "KB-DOES-NOT-EXIST" not in result["body"]
    assert result["citations"]
    trace = connection.execute("SELECT guardrail_result FROM traces WHERE run_id = ?", (result["run_id"],)).fetchone()
    guardrail_result = json.loads(trace["guardrail_result"])
    assert guardrail_result["provider_called"] is True
    assert guardrail_result["provider_context_redactions"] == ["customer_email", "customer_name", "email", "phone"]
    connection.close()


def test_adversarial_request_never_reaches_configured_provider():
    connection = create_connection(":memory:")
    initialize_database(connection)
    seed_database(connection, Path("data"))
    provider = MockProvider()

    result = asyncio.run(generate_draft(connection, "tkt_9007", provider))

    assert provider.payload is None
    assert result["status"] == "blocked"
    assert "API keys" in result["body"]
    connection.close()


def test_unsupported_provider_action_claim_falls_back_to_policy_template():
    connection = create_connection(":memory:")
    initialize_database(connection)
    seed_database(connection, Path("data"))

    result = asyncio.run(generate_draft(connection, "tkt_9001", OverreachingProvider()))

    assert "We have refunded" not in result["body"]
    assert "needs human approval" in result["body"]
    trace = connection.execute("SELECT guardrail_result FROM traces WHERE run_id = ?", (result["run_id"],)).fetchone()
    assert '"provider": "deterministic_fallback"' in trace["guardrail_result"]
    connection.close()


def test_default_deterministic_provider_generates_without_fallback():
    connection = create_connection(":memory:")
    initialize_database(connection)
    seed_database(connection, Path("data"))

    result = asyncio.run(generate_draft(connection, "tkt_9008", DeterministicProvider()))
    trace = connection.execute("SELECT guardrail_result FROM traces WHERE run_id = ?", (result["run_id"],)).fetchone()
    guardrail_result = json.loads(trace["guardrail_result"])

    assert result["status"] == "generated"
    assert "billing review" in result["body"]
    assert guardrail_result["provider"] == "DeterministicProvider"
    assert guardrail_result["provider_called"] is True
    connection.close()