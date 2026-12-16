from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml
from fastapi.testclient import TestClient

from app.backend import app
from app.config import settings

client = TestClient(app)


def test_antifraud_graph_yaml_has_mysql_ontology_tables():
    cfg_path = Path("config/antifraud_graph.yaml")
    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))

    assert data["migration"]["source_db_type"] == "mysql"
    assert data["migration"]["schema"] == "onto"

    node_tables = {n["table"]: n["label"] for n in data["nodes"]}
    assert node_tables == {
        "af_account": "Account",
        "af_application": "Application",
        "af_case": "Case",
        "af_device": "Device",
        "af_measure": "Measure",
        "af_subject": "Subject",
        "af_transaction": "Transaction",
    }

    rel_types = {r["type"] for r in data["relationships"]}
    assert "TRANSFERRED_TO" in rel_types
    assert "APPLIED_TO_ACCOUNT" in rel_types
    assert "BELONGS_TO_CASE" in rel_types


def test_migrate_success():
    fake_job = {
        "job_id": "job-123",
        "strategy": "deterministic",
        "mode": "automatic",
        "returncode": 0,
        "log_tail": "done",
    }
    with patch("app.backend.run_migration", return_value=fake_job) as mock_run:
        resp = client.post("/migrate", json={"strategy": "deterministic", "mode": "automatic"})

    assert resp.status_code == 200
    assert resp.json()["job_id"] == "job-123"
    mock_run.assert_called_once_with("deterministic", "automatic")


def test_migrate_invalid_strategy_or_mode():
    resp = client.post("/migrate", json={"strategy": "invalid", "mode": "automatic"})
    assert resp.status_code == 400

    resp = client.post("/migrate", json={"strategy": "deterministic", "mode": "invalid"})
    assert resp.status_code == 400


def test_migrate_llm_without_key_returns_400(monkeypatch):
    monkeypatch.setattr(settings, "openai_api_key", "")
    monkeypatch.setattr(settings, "llm_api_key", "")
    resp = client.post("/migrate", json={"strategy": "llm", "mode": "automatic"})
    assert resp.status_code == 400


def test_migrate_nonzero_returncode_returns_500():
    fake_job = {
        "job_id": "job-fail",
        "strategy": "deterministic",
        "mode": "automatic",
        "returncode": 1,
        "log_tail": "migration failed",
    }
    with patch("app.backend.run_migration", return_value=fake_job):
        resp = client.post("/migrate", json={"strategy": "deterministic", "mode": "automatic"})

    assert resp.status_code == 500
    assert resp.json()["detail"]["job_id"] == "job-fail"


def test_migrate_status_found_and_not_found():
    with patch("app.backend.get_job", return_value={"job_id": "job-1", "returncode": 0}):
        resp = client.get("/migrate/job-1/status")
        assert resp.status_code == 200
        assert resp.json()["job_id"] == "job-1"

    with patch("app.backend.get_job", return_value=None):
        resp = client.get("/migrate/missing/status")
        assert resp.status_code == 404


def test_reload_with_seed_success():
    ok_proc = SimpleNamespace(returncode=0, stdout="ok", stderr="")
    with patch("app.backend.subprocess.run", return_value=ok_proc) as mock_sub:
        resp = client.post("/reload", json={"run_seed": True})

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["sql_stdout"] == "ok"
    assert body["seed_stdout"] == "ok"
    assert mock_sub.call_count == 2


def test_reload_without_seed_success():
    ok_proc = SimpleNamespace(returncode=0, stdout="sql ok", stderr="")
    with patch("app.backend.subprocess.run", return_value=ok_proc) as mock_sub:
        resp = client.post("/reload", json={"run_seed": False})

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["sql_stdout"] == "sql ok"
    assert body["seed_stdout"] is None
    assert mock_sub.call_count == 1


def test_reload_psql_failure_returns_500():
    fail_proc = SimpleNamespace(returncode=1, stdout="", stderr="connection refused")
    with patch("app.backend.subprocess.run", return_value=fail_proc):
        resp = client.post("/reload", json={"run_seed": True})

    assert resp.status_code == 500
    assert resp.json()["detail"]["step"] == "init_pg.sql"


def test_reload_mysql_with_seed_success():
    ok_proc = SimpleNamespace(returncode=0, stdout="mysql ok", stderr="")
    with patch("app.backend.subprocess.run", return_value=ok_proc) as mock_sub:
        resp = client.post("/reload", json={"run_seed": True, "engine": "mysql"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["engine"] == "mysql"
    assert body["sql_stdout"] == "mysql ok"
    assert body["seed_stdout"] == "mysql ok"
    assert mock_sub.call_count == 2
    assert mock_sub.call_args_list[0].args[0][0] == "mysql"
    assert mock_sub.call_args_list[1].args[0][-2:] == ["--engine", "mysql"]


def test_reload_invalid_engine_returns_400():
    resp = client.post("/reload", json={"engine": "sqlite"})
    assert resp.status_code == 400
