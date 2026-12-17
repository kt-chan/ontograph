# OntoGraph

Anti-fraud graph migration and exploration prototype that migrates relational data from PostgreSQL into Memgraph and provides a web UI and API for querying and analyzing fraud patterns.

## Project Structure

```text
.
├── app/
│   ├── backend.py          # FastAPI backend API (/reload, /migrate, /migrate/{job_id}/status, /schema)
│   ├── config.py           # Pydantic settings loaded from .env
│   ├── frontend.py         # FastAPI + Jinja2 web UI & graph exploration API (/api/graph, /api/query, /api/fraud/*)
│   ├── memgraph_client.py  # GQLAlchemy Memgraph client & schema inspection
│   ├── migrator.py         # PostgreSQL -> Memgraph migration runner (structured2graph CLI + YAML fallback)
│   └── templates/
│       └── index.html      # Graph explorer frontend
├── config/
│   ├── antifraud_graph.yaml # Graph schema & mapping configuration
│   ├── mysql_ddl.sql        # MySQL DDL reference
│   └── models/
│       └── Device.yaml      # Device model definition
├── docker/
│   └── Dockerfile           # Container image for the FastAPI backend
├── scripts/
│   ├── init_pg.sql          # PostgreSQL schema initialization
│   ├── init_mysql.sql       # MySQL schema initialization
│   ├── seed.py              # Sample anti-fraud data seeder
│   └── smoke_test_structured2graph.py # Smoke test for PostgreSQL, Memgraph, and structured2graph
├── tests/                   # Unit & alignment tests
├── docker-compose.yaml      # PostgreSQL, MySQL & Memgraph services
├── requirements.txt         # Python dependencies
└── run.sh                   # Quick-start reference commands
```

## Prerequisites

- Python 3.11+
- Docker & Docker Compose
- `psql` and `mysql` CLIs (used by `/reload` and `run.sh`)

## Setup

1. **Start PostgreSQL, MySQL, and Memgraph**:
   ```bash
   docker compose up -d
   ```

2. **Install Python dependencies**:
   ```bash
   pip install -r requirements.txt
   ```

3. **Configure environment variables**:
   ```bash
   cp .env.example .env
   ```
   Edit `.env` to set PostgreSQL, Memgraph, and (if using `strategy="llm"`) LLM API credentials.

4. **Initialize and seed databases**:
   ```bash
   PGPASSWORD=antifraud psql -h localhost -U antifraud -d antifraud -f ./scripts/init_pg.sql
   mysql -h 127.0.0.1 -u antifraud -pantifraud antifraud < ./scripts/init_mysql.sql
   python ./scripts/seed.py
   ```

## Running the Services

- **Migration & Schema API** (`app/backend.py`):
  ```bash
  uvicorn app.backend:app --reload --reload-dir app --port 8000
  ```
  - `POST /reload` — Re-runs `scripts/init.sql` and optionally `scripts/seed.py`.
  - `POST /migrate` — Runs migration (`strategy`: `deterministic` | `llm`, `mode`: `automatic` | `incremental`).
  - `GET /migrate/{job_id}/status` — Checks migration job status.
  - `GET /schema` — Returns Memgraph labels, relationship types, and property keys.

- **Graph Explorer UI** (`app/frontend.py`):
  ```bash
  uvicorn app.frontend:app --reload --reload-dir app --port 8001
  ```
  - `GET /` — Web UI for interactive graph exploration.
  - `GET /api/health` — Checks Memgraph connectivity.
  - `GET /api/graph` — Fetches a sample of the graph.
  - `POST /api/query` — Executes read-only Cypher queries.
  - `GET /api/fraud/{scenario}` — Runs built-in fraud scenarios (`cycles`, `high-risk-clearing`, `fan-out`).
  - `POST /api/fraud/inject` — Injects a synthetic flagged transaction and fraud assessment.
