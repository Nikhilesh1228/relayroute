# RelayRoute: AI-Enabled Real-Time Delivery Tracking Backend

[![Python](https://img.shields.io/badge/Python-3.12+-3776AB?style=flat&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-WebSockets-009688?style=flat&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![MCP](https://img.shields.io/badge/MCP-JSON--RPC%202.0-111827?style=flat)](https://modelcontextprotocol.io/)
[![Redis GEO](https://img.shields.io/badge/Redis-GEO%20Indexing-DC382D?style=flat&logo=redis&logoColor=white)](https://redis.io/)
[![Kafka](https://img.shields.io/badge/Kafka-Outbox%20Pattern-231F20?style=flat&logo=apachekafka&logoColor=white)](https://kafka.apache.org/)

RelayRoute is an asynchronous, event-driven delivery coordination backend featuring real-time WebSocket tracking, Redis GEO courier presence, relay handoffs, Kafka transactional outbox events, and an **Agentic Dispatch Layer** with **grounded RAG, an MCP server, modular skills, pre/post hooks, Human-in-the-Loop (HITL) dispatcher approvals, and automated evals**.

---

## 📌 System Architecture

```text
Customer / Courier / Dispatcher / MCP Host
  ├── REST & WebSockets (/api/v1/deliveries/*, /ws/tracking/*)
  ├── MCP JSON-RPC 2.0 (/api/v1/mcp or stdio: python -m app.ai.mcp_server)
  └── AI Dispatch Copilot & RAG (/api/v1/ai/*)
         │
         ▼
  [ Skills Registry ] ──▶ [ Pre-Hooks: Injection Guard, RBAC, HITL Gate ]
         │                                   │ (active cancel / courier swap)
         ▼                                   ▼
  [ Typed Tools & RAG ]             [ PendingAction Queue + Outbox Event ]
         │                                   │
         ▼                                   ▼
  [ Post-Hooks: Citation Check + PII-Redacted Audit Log ] ◀── Dispatcher HITL Decision
         │
         ▼
  PostgreSQL (Truth + Outbox) │ Redis GEO (Presence) │ MongoDB (Chat) │ Kafka
```

- **Transactional Source of Truth (PostgreSQL + Alembic):** Owns users, deliveries (idempotency keys + optimistic versioning), relay handoffs, HITL `pending_actions`, `agent_audit_logs`, and `outbox_events`.
- **Real-Time Presence & Chat:** Redis GEO (`GEOADD` / `GEOSEARCH`) tracks live courier proximity; authenticated FastAPI WebSockets stream updates with append-only MongoDB chat logs.
- **Agentic Dispatch & Governance (`app/ai/`):**
  - **Grounded RAG (`app/ai/rag.py`):** TF-IDF cosine retrieval over dispatch/relay/SLA runbooks plus live delivery timelines & Haversine ETA calculations, with calibrated similarity thresholding.
  - **Skills & Typed Tool Calling (`app/ai/skills.py`, `app/ai/tools.py`, `app/ai/agent.py`):** Role-scoped skills (`delivery-tracking`, `relay-dispatch`, `handoff-ops`) with 6 Pydantic-validated tools.
  - **Pre/Post Execution Hooks (`app/ai/hooks.py`):** Blocks prompt-injection/SQL payloads, enforces RBAC, gates risky dispatch mutations via HITL, checks RAG citations, and writes PII-redacted audit logs.
  - **Human-in-the-Loop (`PendingAction`):** Active (`picked_up` / `in_transit`) cancellations and courier reassignments pause in `pending_approval` until a `dispatcher` approves or rejects at `/api/v1/ai/hitl/{action_id}/decision`.
  - **MCP Server (`app/ai/mcp_server.py`):** JSON-RPC 2.0 (`initialize`, `tools/list`, `tools/call`, `resources/list`, `resources/read`) via `POST /api/v1/mcp` or stdio.

---

## ✨ Key Endpoints

| Area | Endpoint / Interface | Purpose |
| :--- | :--- | :--- |
| **Delivery & Relay** | `POST /api/v1/deliveries`, `POST /api/v1/deliveries/{id}/handoffs` | Idempotent deliveries, optimistic locking, relay handoff workflow |
| **Live Presence & Chat** | `WS /api/v1/ws/deliveries/{id}`, `POST /api/v1/deliveries/couriers/location` | Redis GEO proximity search & WebSocket delivery chat |
| **RAG Knowledge & ETA** | `POST /api/v1/ai/rag/ask` | Grounded answers across delivery timelines & dispatch SOPs |
| **Agent Copilot & Skills** | `POST /api/v1/ai/copilot`, `GET /api/v1/ai/skills` | Skill-scoped tool calling with pre/post hooks |
| **HITL & Audit** | `GET /api/v1/ai/hitl/pending`, `POST /api/v1/ai/hitl/{id}/decision`, `GET /api/v1/ai/audit` | Dispatcher HITL approval workflow & PII-redacted audit trail |
| **MCP Server** | `POST /api/v1/mcp` / `python -m app.ai.mcp_server` | Model Context Protocol JSON-RPC 2.0 tools & resources |

---

## 🛠️ Tech Stack
- **Core Backend:** Python 3.12, FastAPI, WebSockets, SQLAlchemy, Alembic, Pydantic
- **Agentic AI & Evals:** MCP (JSON-RPC 2.0), TF-IDF RAG, Haversine ETA, Skills, Pre/Post Hooks, HITL, Pytest Evals
- **State & Messaging:** PostgreSQL, Redis (GEO), MongoDB, Apache Kafka (Transactional Outbox)
- **Quality & DevOps:** Docker, Docker Compose, GitHub Actions CI, Ruff, Mypy (strict), Pytest

---

## 🚀 Quick Start

```bash
git clone https://github.com/Nikhilesh1228/relayroute.git
cd relayroute
python -m venv .venv
.venv\Scripts\activate  # or: source .venv/bin/activate
pip install -e ".[dev]"

alembic upgrade head
ruff check .
mypy app
pytest
```

Or run the full infrastructure stack with Docker Compose:

```bash
docker compose up --build -d
```

- **REST Docs:** `http://localhost:8000/docs`
- **Metrics:** `http://localhost:8000/metrics`
