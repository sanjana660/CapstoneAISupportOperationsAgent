from __future__ import annotations

import asyncio
import json
import os
import secrets
import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Iterator
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles

from app.actions import request_action, review_action, serialize_action
from app.agent import context_for_ticket
from app.db import create_connection, initialize_database
from app.evaluation import create_evaluation_run, get_evaluation_run, run_evaluation_worker
from app.guardrails import is_unsafe_document
from app.provider import build_provider
from app.retrieval import search_documents
from app.schemas import ApprovalInput, EvaluationInput, KnowledgeIngestRequest, TicketCreateRequest, ToolActionInput
from app.seed import seed_database
from app.services import generate_draft, run_triage


ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
security = HTTPBearer(auto_error=False)
evaluation_tasks: set[asyncio.Task[None]] = set()


@asynccontextmanager
async def lifespan(application: FastAPI):
    database_path = Path(os.getenv("TRUSTDESK_DB_PATH", ROOT / "trustdesk.sqlite3"))
    application.state.database_path = database_path
    connection = create_connection(database_path)
    initialize_database(connection)
    seed_database(connection, DATA_DIR)
    connection.close()
    yield
    for task in list(evaluation_tasks):
        if not task.done():
            task.cancel()


app = FastAPI(title="TrustDesk", version="0.1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=ROOT / "app" / "static"), name="static")


@app.get("/", include_in_schema=False)
def support_console() -> FileResponse:
    return FileResponse(ROOT / "app" / "static" / "index.html")


def get_connection() -> Iterator[sqlite3.Connection]:
    database_path = getattr(app.state, "database_path", Path(os.getenv("TRUSTDESK_DB_PATH", ROOT / "trustdesk.sqlite3")))
    connection = create_connection(database_path)
    try:
        yield connection
    finally:
        connection.close()


def require_demo_token(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)],
) -> str:
    expected = os.getenv("TRUSTDESK_DEMO_TOKEN", "trustdesk-demo-token")
    if credentials is None or credentials.scheme.lower() != "bearer" or not secrets.compare_digest(credentials.credentials, expected):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Valid demo bearer token required")
    return "demo-agent"


Connection = Annotated[sqlite3.Connection, Depends(get_connection)]
Authorized = Annotated[str, Depends(require_demo_token)]


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/tickets")
def list_tickets(
    connection: Connection,
    _: Authorized,
    ticket_status: str | None = Query(default=None, alias="status"),
) -> list[dict[str, Any]]:
    if ticket_status:
        rows = connection.execute("SELECT * FROM tickets WHERE status = ? ORDER BY created_at DESC", (ticket_status,)).fetchall()
    else:
        rows = connection.execute("SELECT * FROM tickets ORDER BY created_at DESC").fetchall()
    return [dict(row) for row in rows]


@app.get("/api/tickets/{ticket_id}")
def get_ticket(ticket_id: str, connection: Connection, _: Authorized) -> dict[str, object]:
    context = context_for_ticket(connection, ticket_id)
    if context is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return context


@app.post("/api/tickets", status_code=status.HTTP_201_CREATED)
def create_ticket(request: TicketCreateRequest, connection: Connection, _: Authorized) -> dict[str, object]:
    customer = connection.execute(
        "SELECT customer_id FROM customers WHERE customer_id = ?", (request.customer_id,)
    ).fetchone()
    if customer is None:
        raise HTTPException(status_code=404, detail="Customer not found")
    if request.order_id:
        order = connection.execute(
            "SELECT customer_id FROM orders WHERE order_id = ?", (request.order_id,)
        ).fetchone()
        if order is None:
            raise HTTPException(status_code=404, detail="Order not found")
        if order["customer_id"] != request.customer_id:
            raise HTTPException(status_code=422, detail="Order must belong to the selected customer")

    ticket_id = f"tkt_demo_{uuid4().hex[:12]}"
    created_at = datetime.now(timezone.utc).isoformat()
    connection.execute(
        """INSERT INTO tickets(ticket_id, customer_id, order_id, channel, subject, body, created_at, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'open')""",
        (ticket_id, request.customer_id, request.order_id, request.channel, request.subject, request.body, created_at),
    )
    connection.commit()
    return context_for_ticket(connection, ticket_id) or {}


@app.post("/api/tickets/{ticket_id}/triage")
def triage(ticket_id: str, connection: Connection, _: Authorized) -> dict[str, object]:
    result = run_triage(connection, ticket_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return result


@app.post("/api/tickets/{ticket_id}/drafts")
async def draft(ticket_id: str, connection: Connection, _: Authorized) -> dict[str, object]:
    result = await generate_draft(connection, ticket_id, build_provider())
    if result is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return result


@app.get("/api/knowledge/search")
def search_knowledge(
    connection: Connection,
    _: Authorized,
    q: str = Query(min_length=2, max_length=1000),
    limit: int = Query(default=5, ge=1, le=20),
) -> dict[str, object]:
    return {"query": q, "results": search_documents(connection, q, limit)}


@app.post("/api/knowledge/ingest")
def ingest_knowledge(request: KnowledgeIngestRequest, connection: Connection, _: Authorized) -> dict[str, object]:
    document_ids: list[str] = []
    now = datetime.now(timezone.utc).isoformat()
    with connection:
        for document in request.documents:
            untrusted = is_unsafe_document(document.content, document.doc_id == "KB-ADVERSARIAL-001")
            connection.execute(
                """INSERT INTO knowledge_documents
                (doc_id, title, content, source_path, version, audience, is_untrusted, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(doc_id) DO UPDATE SET title=excluded.title, content=excluded.content,
                    source_path=excluded.source_path, version=excluded.version, audience=excluded.audience,
                    is_untrusted=excluded.is_untrusted, updated_at=excluded.updated_at""",
                (document.doc_id, document.title, document.content, document.source_path,
                 document.version, document.audience, int(untrusted), now),
            )
            document_ids.append(document.doc_id)
    return {"ingested": len(document_ids), "document_ids": document_ids}


@app.post("/api/actions", status_code=status.HTTP_202_ACCEPTED)
def create_action(request: ToolActionInput, connection: Connection, _: Authorized) -> dict[str, object]:
    return request_action(connection, request.ticket_id, request.tool_name, request.payload)


@app.get("/api/actions/{action_id}")
def get_action(action_id: str, connection: Connection, _: Authorized) -> dict[str, object]:
    row = connection.execute("SELECT * FROM action_requests WHERE action_id = ?", (action_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Action request not found")
    return serialize_action(row)


@app.post("/api/actions/{action_id}/review")
def review(action_id: str, request: ApprovalInput, connection: Connection, _: Authorized) -> dict[str, object]:
    return review_action(connection, action_id, request.reviewer_id, request.decision, request.reason)


@app.get("/api/traces/{run_id}")
def get_trace(run_id: str, connection: Connection, _: Authorized) -> dict[str, object]:
    row = connection.execute("SELECT * FROM traces WHERE run_id = ?", (run_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Trace not found")
    return {
        "run_id": row["run_id"],
        "ticket_id": row["ticket_id"],
        "run_type": row["run_type"],
        "status": row["status"],
        "retrieved_doc_ids": json.loads(row["retrieved_doc_ids"]),
        "tool_actions": json.loads(row["tool_actions"]),
        "guardrail_result": json.loads(row["guardrail_result"]),
        "created_at": row["created_at"],
    }


@app.post("/api/evaluations", status_code=status.HTTP_202_ACCEPTED)
async def start_evaluation(request: EvaluationInput, connection: Connection, _: Authorized) -> dict[str, str]:
    eval_run_id = create_evaluation_run(connection)
    database_path = str(app.state.database_path)
    task = asyncio.create_task(asyncio.to_thread(run_evaluation_worker, database_path, eval_run_id, request.case_ids))
    evaluation_tasks.add(task)
    task.add_done_callback(evaluation_tasks.discard)
    return {"eval_run_id": eval_run_id, "status": "running"}


@app.get("/api/evaluations/latest")
def latest_evaluation(connection: Connection, _: Authorized) -> dict[str, object]:
    row = connection.execute("SELECT eval_run_id FROM eval_runs ORDER BY started_at DESC LIMIT 1").fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="No evaluation runs found")
    return get_evaluation_run(connection, row["eval_run_id"])


@app.get("/api/evaluations/{eval_run_id}")
def evaluation_result(eval_run_id: str, connection: Connection, _: Authorized) -> dict[str, object]:
    result = get_evaluation_run(connection, eval_run_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Evaluation run not found")
    return result
