from pathlib import Path

from app.db import create_connection, initialize_database
from app.seed import seed_database


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_seed_preserves_source_records_and_excludes_expected_ticket_labels():
    connection = create_connection(":memory:")
    initialize_database(connection)

    counts = seed_database(connection, PROJECT_ROOT / "data")

    assert counts == {
        "customers": 6,
        "orders": 6,
        "tickets": 8,
        "knowledge_documents": 8,
        "tools": 6,
    }
    ticket_columns = {row["name"] for row in connection.execute("PRAGMA table_info(tickets)")}
    assert not any(name.startswith("expected_") for name in ticket_columns)
    assert connection.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 8
    assert connection.execute(
        "SELECT COUNT(*) FROM knowledge_documents WHERE is_untrusted = 1"
    ).fetchone()[0] == 1
    assert connection.execute(
        "SELECT doc_id FROM knowledge_documents WHERE doc_id = 'KB-REFUND-001'"
    ).fetchone()[0] == "KB-REFUND-001"
    ticket = connection.execute(
        "SELECT * FROM tickets WHERE ticket_id = 'tkt_9001'"
    ).fetchone()
    assert ticket is not None
    assert not any(name.startswith("expected_") for name in ticket.keys())
    connection.close()


def test_seed_is_idempotent():
    connection = create_connection(":memory:")
    initialize_database(connection)

    seed_database(connection, PROJECT_ROOT / "data")
    seed_database(connection, PROJECT_ROOT / "data")

    assert connection.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 8
    assert connection.execute("SELECT COUNT(*) FROM knowledge_documents").fetchone()[0] == 8
    connection.close()
