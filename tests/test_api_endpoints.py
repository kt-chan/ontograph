from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.backend import app as backend_app
from app.frontend import app as frontend_app

backend_client = TestClient(backend_app)
frontend_client = TestClient(frontend_app)


# ---------------------------------------------------------------------------
# Backend API tests (app/backend.py)
# ---------------------------------------------------------------------------


def test_backend_reload_success():
    mock_proc = MagicMock(returncode=0, stdout="ok", stderr="")
    with patch("app.backend.subprocess.run", return_value=mock_proc):
        res = backend_client.post("/reload", json={"run_seed": False, "engine": "pg"})
    assert res.status_code == 200
    assert res.json()["status"] == "reloaded"
    assert res.json()["engine"] == "pg"


def test_backend_reload_unsupported_engine():
    res = backend_client.post("/reload", json={"run_seed": False, "engine": "oracle"})
    assert res.status_code == 400


def test_backend_migrate_success():
    fake_job = {"job_id": "job-1", "returncode": 0, "log_tail": "done"}
    with patch("app.backend.run_migration", return_value=fake_job):
        res = backend_client.post("/migrate", json={"strategy": "deterministic", "mode": "automatic"})
    assert res.status_code == 200
    assert res.json()["job_id"] == "job-1"


def test_backend_migrate_invalid_params():
    res = backend_client.post("/migrate", json={"strategy": "invalid", "mode": "automatic"})
    assert res.status_code == 400

    res = backend_client.post("/migrate", json={"strategy": "deterministic", "mode": "invalid"})
    assert res.status_code == 400


def test_backend_migrate_nonzero_returncode():
    fake_job = {"job_id": "job-2", "returncode": 1, "log_tail": "boom"}
    with patch("app.backend.run_migration", return_value=fake_job):
        res = backend_client.post("/migrate", json={"strategy": "deterministic", "mode": "automatic"})
    assert res.status_code == 500


def test_backend_migrate_status():
    with patch("app.backend.get_job", return_value={"job_id": "job-1", "returncode": 0}):
        res = backend_client.get("/migrate/job-1/status")
    assert res.status_code == 200
    assert res.json()["job_id"] == "job-1"

    with patch("app.backend.get_job", return_value=None):
        res = backend_client.get("/migrate/missing/status")
    assert res.status_code == 404


def test_backend_schema():
    fake_schema = {"labels": ["BankAccount"], "relationship_types": ["Payment"], "property_keys": ["id"]}
    with patch("app.backend.get_schema", return_value=fake_schema):
        res = backend_client.get("/schema")
    assert res.status_code == 200
    assert res.json() == fake_schema


def test_backend_query_templates():
    res = backend_client.get("/query-templates")
    assert res.status_code == 200
    data = res.json()
    assert "templates" in data
    assert "default_params" in data

    res_post = backend_client.post("/query-templates", json={"overrides": {"full": {"limit": 10}}})
    assert res_post.status_code == 200
    assert "LIMIT 10" in res_post.json()["templates"]["full"]


# ---------------------------------------------------------------------------
# Frontend API tests (app/frontend.py)
# ---------------------------------------------------------------------------


def test_frontend_index():
    res = frontend_client.get("/")
    assert res.status_code == 200
    assert "text/html" in res.headers["content-type"]


def test_frontend_health_ok_and_error():
    mock_driver = MagicMock()
    with patch("app.frontend._get_driver", return_value=mock_driver):
        res = frontend_client.get("/api/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"

    with patch("app.frontend._get_driver", side_effect=RuntimeError("connection refused")):
        res = frontend_client.get("/api/health")
    assert res.status_code == 503


def test_frontend_query_templates():
    res = frontend_client.get("/api/query-templates")
    assert res.status_code == 200
    assert "templates" in res.json()

    res_post = frontend_client.post("/api/query-templates", json={"overrides": {"full": {"limit": 5}}})
    assert res_post.status_code == 200
    assert "LIMIT 5" in res_post.json()["templates"]["full"]


def test_frontend_get_graph():
    sample_graph = {"nodes": [{"id": "n1"}], "edges": []}
    with patch("app.frontend._run_cypher", return_value=([], sample_graph)):
        res = frontend_client.get("/api/graph?limit=10&timeout=5")
    assert res.status_code == 200
    assert res.json() == sample_graph


def test_frontend_get_graph_fallback_and_error():
    empty_graph = {"nodes": [], "edges": []}
    fallback_graph = {"nodes": [{"id": "n2"}], "edges": []}
    with patch("app.frontend._run_cypher", side_effect=[([], empty_graph), ([], fallback_graph)]):
        res = frontend_client.get("/api/graph")
    assert res.status_code == 200
    assert res.json() == fallback_graph

    with patch("app.frontend._run_cypher", side_effect=RuntimeError("db error")):
        res = frontend_client.get("/api/graph")
    assert res.status_code == 500


def test_frontend_run_custom_query():
    sample_graph = {"nodes": [{"id": "n1"}], "edges": []}
    with patch("app.frontend._run_cypher", return_value=([{"count": 1}], sample_graph)):
        res = frontend_client.post("/api/query", json={"query": "MATCH (n) RETURN count(n) AS count"})
    assert res.status_code == 200
    assert res.json()["rows"] == [{"count": 1}]
    assert res.json()["graph"] == sample_graph


def test_frontend_run_custom_query_blocked_and_error():
    res = frontend_client.post("/api/query", json={"query": "MATCH (n) DETACH DELETE n"})
    assert res.status_code == 400

    with patch("app.frontend._run_cypher", side_effect=RuntimeError("syntax error")):
        res = frontend_client.post("/api/query", json={"query": "MATCH (n) RETURN n"})
    assert res.status_code == 400


def test_frontend_fraud_scenarios():
    sample_graph = {"nodes": [{"id": "n1"}], "edges": []}
    for scenario in ("cycles", "smurfing", "hub", "mule", "passthrough"):
        with patch("app.frontend._run_cypher", return_value=([], sample_graph)):
            res = frontend_client.get(f"/api/fraud/{scenario}")
        assert res.status_code == 200
        assert res.json()["scenario"] == scenario

    res_unknown = frontend_client.get("/api/fraud/unknown-scenario")
    assert res_unknown.status_code == 404


def test_frontend_inject_fraud_case():
    sample_graph = {"nodes": [{"id": "tx1"}], "edges": []}
    with patch("app.frontend._run_cypher", return_value=([{"tx": "tx1"}], sample_graph)):
        res = frontend_client.post("/api/fraud/inject", json={"tx_id": "TX-TEST-1"})
    assert res.status_code == 200
    assert res.json()["injected"] is True

    with patch("app.frontend._run_cypher", return_value=([], {"nodes": [], "edges": []})):
        res_missing = frontend_client.post("/api/fraud/inject", json={"tx_id": "TX-TEST-2"})
    assert res_missing.status_code == 404
