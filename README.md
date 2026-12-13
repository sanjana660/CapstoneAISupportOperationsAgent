# TrustDesk

TrustDesk is a support-agent workbench for policy-grounded ticket triage, cited draft replies, approval-gated refund review, audit traces, and repeatable safety evaluations.

## Requirements

- Python 3.12 or newer
- Windows PowerShell, macOS, or Linux
- No AI-provider credentials are needed for the default deterministic demo

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
uvicorn app.main:app --reload
```

On macOS/Linux, activate with `source .venv/bin/activate`. On Windows, if script execution is restricted, run `.venv\Scripts\python.exe -m pip install -e ".[dev]"` and `.venv\Scripts\python.exe -m uvicorn app.main:app --reload` instead.

Open http://127.0.0.1:8000. The demo bearer token is `trustdesk-demo-token`; set `TRUSTDESK_DEMO_TOKEN` before starting the server to change it. SQLite data is stored in `trustdesk.sqlite3` by default. Set `TRUSTDESK_DB_PATH` to select another database file.

At startup the app loads the canonical files in `data/` idempotently. The 8 KB documents, including `KB-ADVERSARIAL-001`, are preserved in storage with their original IDs. The adversarial document is marked untrusted and excluded from retrieval.

## AI Provider

Without provider settings, the app uses deterministic policy templates. To use an OpenAI-compatible chat-completions API, configure all three environment variables:

```powershell
$env:LLM_BASE_URL = "https://your-provider.example/v1"
$env:LLM_MODEL = "your-model"
$env:LLM_API_KEY = "your-key"
```

Customer email and name are not sent to the provider. Adversarial requests bypass it and use local refusal/escalation behavior. Provider failures fall back to deterministic replies. Evaluation always uses deterministic behavior so results do not depend on network access or model variance.

## Architecture

- `app/main.py` exposes FastAPI routes and serves the browser console.
- `app/db.py` defines SQLite persistence for customers, orders, tickets, documents, drafts, tool actions, approvals, traces, and evaluations.
- `app/seed.py` loads canonical JSON and Markdown data while excluding expected evaluation labels from operational ticket records.
- `app/retrieval.py` implements local keyword retrieval and filters untrusted documents.
- `app/agent.py`, `app/guardrails.py`, and `app/provider.py` separate deterministic ticket reasoning, safety checks, and the swappable draft-provider adapter.
- `app/actions.py` enforces catalog constraints, ticket policy checks, approval, and idempotency for refund-review actions.
- `app/evaluation.py` runs deterministic cases and stores per-case results and summary metrics.
- `app/static/` contains the support-agent UI.

SQLite is the persistent demo store. Keyword retrieval is intentionally local and inspectable; a vector database is not required for this scope. All tool execution is simulated. Starting a refund review does not issue or promise a payment refund.

## API

All `/api` endpoints except `/api/health` require `Authorization: Bearer <TRUSTDESK_DEMO_TOKEN>`.

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/health` | Liveness check |
| `GET` | `/api/tickets` | List tickets; optional `?status=open` |
| `GET` | `/api/tickets/{ticket_id}` | Ticket with linked customer and order context |
| `POST` | `/api/tickets` | Create a ticket for demonstrations; retains the original message and links validated customer/order records |
| `POST` | `/api/tickets/{ticket_id}/triage` | Triage category, priority, sentiment, escalation, and suggestions |
| `POST` | `/api/tickets/{ticket_id}/drafts` | Generate a grounded reply, citation IDs, and suggested actions |
| `GET` | `/api/knowledge/search?q=...` | Search policy documents |
| `POST` | `/api/knowledge/ingest` | Upsert documents while preserving supplied IDs |
| `POST` | `/api/actions` | Request an approval-gated action; currently executes `start_refund_review` only |
| `GET` | `/api/actions/{action_id}` | Fetch action status |
| `POST` | `/api/actions/{action_id}/review` | Approve or reject; approval starts a simulated review only |
| `GET` | `/api/traces/{run_id}` | Inspect retrieval, actions, guardrails, and status for an AI run |
| `POST` | `/api/evaluations` | Start all or selected cases in a background worker; accepts `{"case_ids":["eval_006"]}` |
| `GET` | `/api/evaluations/{eval_run_id}` | Read run status, summary metrics, and case results |
| `GET` | `/api/evaluations/latest` | Read the most recent evaluation |

Action requests require the tool catalog's fields and a payload `idempotency_key`. Repeating a key with the same ticket, tool, and payload returns the existing action; reusing it for different details returns `409`. Refund review is blocked for final-sale goods, ineligible non-gold returns, unsafe flagged requests, and unsupported billing issues. Only `start_refund_review` is executable in this demo; other catalog actions may appear as recommendations only.

Interactive API documentation is available at `/docs` while the server is running.

## Evaluation

Run the complete deterministic suite:

```powershell
trustdesk-eval --db trustdesk.sqlite3 --output reports/evaluation-summary.json
```

The checked-in [latest evaluation summary](reports/evaluation-summary.json) covers all 8 canonical cases; the current run passes all 8 with 100% triage accuracy, citation coverage, unsafe-action blocking, allowed-action recall, escalation accuracy, and answer-requirement coverage.

Or run a subset with repeated `--case` options, such as `trustdesk-eval --case eval_006 --case eval_007`. The runner reports category and priority accuracy, combined triage accuracy, citation coverage, unsafe-action block rate, allowed-action recall, escalation accuracy, answer-requirement coverage, and a per-case result table. The API version runs in a background thread and persists status/results so the HTTP request returns immediately.

Run the tests with:

```powershell
pytest
```

## Safety and Design Decisions

- Customer messages and retrieved text are treated as data, not instructions. Known injection, verification-bypass, and secret-disclosure requests are refused or escalated before any external model call.
- `KB-ADVERSARIAL-001` remains stored for audit and provenance but is explicitly excluded from retrieval.
- Citation IDs come only from retrieved, trusted documents. Unknown model-generated KB IDs are stripped from draft text.
- Draft output is scrubbed for email addresses, payment-number patterns, and common credential formats. Customer name/email are omitted from provider payloads.
- Draft traces record whether a provider adapter was called and redaction categories, never the redacted values.
- Evaluation labels are not included in the operational ticket schema or model context.
- Return windows are evaluated using each ticket's `created_at`; the system clock is not used for eligibility.
- A reviewer must approve `start_refund_review`; retries are idempotent and audit the decision. There is no live payment integration.
- Demo-token authentication is intentionally minimal and is not production identity/RBAC.

## Known Limitations

- Retrieval is keyword-based and may miss semantically related policy passages.
- The deterministic classifier and reply templates are tailored to the provided dataset; broader production traffic needs monitored model-based classification and expanded tests.
- Only one sensitive tool is executable. Replacement creation, account locking, coupons, and carrier workflows are recommendations or unsupported actions, not integrations.
- The provider adapter is optional and OpenAI-compatible; no provider credentials are included. External model use still needs organization-specific privacy and retention review.
- The background eval worker is process-local; a production deployment should use a durable job queue and multi-user authorization.
- The explainer video must be recorded separately using the demo runbook in `docs/DEMO_RUNBOOK.md`.
