import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from app.migrator import run_migration, get_job
from app.memgraph_client import get_schema
from app.config import settings
from app.logger import get_logger

logger = get_logger(__name__)
app = FastAPI(title="Antifraud Graph Migration API")

# Resolve project root assuming app/main.py is one level below root
BASE_DIR = Path(__file__).resolve().parent.parent


class MigrateBody(BaseModel):
    strategy: str = "deterministic"  # llm | deterministic
    mode: str = "automatic"  # automatic | incremental


class ReloadBody(BaseModel):
    run_seed: bool = True
    engine: str | None = None


def _normalize_engine(raw: str) -> str:
    val = raw.strip().lower()
    if val in ("pg", "postgres", "postgresql"):
        return "pg"
    if val in ("mysql", "innodb"):
        return "mysql"
    raise HTTPException(
        400, f"Unsupported database engine: {raw!r} (expected 'pg' or 'mysql')"
    )


SUBPROCESS_TIMEOUT_SECONDS = int(os.getenv("SUBPROCESS_TIMEOUT_SECONDS", "120"))


@app.post("/reload")
def reload_data(body: ReloadBody = ReloadBody()):
    raw_engine = body.engine or os.getenv("SOURCE_DB_TYPE", "postgresql")
    engine = _normalize_engine(raw_engine)
    logger.info("Reloading data (engine=%s, run_seed=%s)", engine, body.run_seed)

    init_sql = (
        BASE_DIR
        / "scripts"
        / ("init_mysql.sql" if engine == "mysql" else "init_pg.sql")
    )
    seed_py = BASE_DIR / "scripts" / "seed.py"

    if not init_sql.exists():
        raise HTTPException(500, f"SQL script not found: {init_sql}")

    env = os.environ.copy()

    # 1. Run init SQL via psql or mysql CLI
    if engine == "pg":
        env.setdefault("PGPASSWORD", settings.postgres_password)
        try:
            sql_res = subprocess.run(
                [
                    "psql",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-h",
                    settings.postgres_host,
                    "-p",
                    str(settings.postgres_port),
                    "-U",
                    settings.postgres_user,
                    # Connect to the maintenance 'postgres' database so init.sql can drop/recreate the target DB.
                    "-d",
                    "postgres",
                    "-f",
                    str(init_sql),
                ],
                env=env,
                cwd=str(BASE_DIR),
                capture_output=True,
                text=True,
                timeout=SUBPROCESS_TIMEOUT_SECONDS,
                check=False,
            )
        except FileNotFoundError:
            raise HTTPException(500, "psql CLI not found on PATH")
    else:
        mysql_host = env.get("MYSQL_HOST", "localhost")
        mysql_port = env.get("MYSQL_PORT", "3306")
        mysql_user = env.get("MYSQL_USER", "antifraud")
        mysql_password = env.get("MYSQL_PASSWORD", "antifraud")
        env["MYSQL_PWD"] = mysql_password
        try:
            sql_res = subprocess.run(
                [
                    "mysql",
                    "--protocol=TCP",
                    "-h",
                    mysql_host,
                    "-P",
                    str(mysql_port),
                    "-u",
                    mysql_user,
                ],
                input=init_sql.read_text(),
                env=env,
                cwd=str(BASE_DIR),
                capture_output=True,
                text=True,
                timeout=SUBPROCESS_TIMEOUT_SECONDS,
                check=False,
            )
        except FileNotFoundError:
            raise HTTPException(500, "mysql CLI not found on PATH")

    if sql_res.returncode != 0:
        raise HTTPException(
            500,
            {"step": init_sql.name, "stderr": sql_res.stderr, "stdout": sql_res.stdout},
        )

    # 2. Optionally run seed.py
    seed_output = None
    if body.run_seed:
        if not seed_py.exists():
            raise HTTPException(500, f"Seed script not found: {seed_py}")

        seed_res = subprocess.run(
            [sys.executable, str(seed_py), "--engine", engine],
            env=env,
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            check=False,
        )
        if seed_res.returncode != 0:
            raise HTTPException(
                500,
                {
                    "step": "seed.py",
                    "stderr": seed_res.stderr,
                    "stdout": seed_res.stdout,
                },
            )
        seed_output = seed_res.stdout

    return {
        "status": "ok",
        "engine": engine,
        "sql_stdout": sql_res.stdout,
        "seed_stdout": seed_output,
    }


@app.post("/migrate")
def migrate(body: MigrateBody = MigrateBody()):
    if body.strategy not in ("llm", "deterministic"):
        raise HTTPException(400, "strategy must be 'llm' or 'deterministic'")
    if body.mode not in ("automatic", "incremental"):
        raise HTTPException(400, "mode must be 'automatic' or 'incremental'")
    if body.strategy == "llm" and not settings.effective_llm_key:
        raise HTTPException(
            400,
            "LLM_API_KEY/OPENAI_API_KEY is empty. Provide a key, "
            "or explicitly use strategy='deterministic'.",
        )
    try:
        logger.info("Starting migration (strategy=%s, mode=%s)", body.strategy, body.mode)
        job = run_migration(body.strategy, body.mode)
    except FileNotFoundError:
        logger.exception("structured2graph CLI not found on PATH")
        raise HTTPException(500, "structured2graph CLI not found on PATH")
    if job["returncode"] != 0:
        logger.error("Migration job %s failed (returncode=%s)", job["job_id"], job["returncode"])
        raise HTTPException(500, {"job_id": job["job_id"], "log": job["log_tail"]})
    logger.info("Migration job %s completed successfully", job["job_id"])
    return job


@app.get("/migrate/{job_id}/status")
def migrate_status(job_id: str):
    job = get_job(job_id)
    if not job:
        logger.warning("Migration job not found: %s", job_id)
        raise HTTPException(404, "job not found")
    return job


@app.get("/schema")
def schema():
    logger.info("Fetching graph schema")
    return get_schema()


DEFAULT_PARAMS: dict[str, dict[str, Any]] = {
    "full": {"limit": 3},
    "circular-src-dst": {"date": "2026-11-20"},
    "top-passthrough": {"min_amount": 30000, "min_in_count": 8, "min_out_count": 8},
    "smurfing": {"min_amount": 40000, "max_amount": 50000, "min_senders": 3, "min_tx_count": 10},
    "layer-chain": {"min_amount": 40000, "limit": 10},
}

QUERY_TEMPLATES: dict[str, str] = {
    "full": """MATCH (a:BankAccount)-[p:PAYMENT]-()
                WITH a, count(p) AS tx_count, sum(toFloat(p.amount)) AS total_volume
                ORDER BY total_volume DESC
                LIMIT {limit}
                MATCH (a)-[rel:PAYMENT]-(other:BankAccount)
                RETURN a, rel, other;""",
    "circular-src-dst": """MATCH path = (a:BankAccount)-[r:PAYMENT*3..5]->(a)
            WHERE ALL(rel IN r WHERE rel.date = '{date}')
              AND ALL(rel IN r WHERE toFloat(rel.amount) % 1 = 0)
            WITH a, path, nodes(path) AS ns, nodes(path)[1..-1] AS middle
            WHERE NOT a IN middle
              AND size(middle) = size(apoc.coll.toSet(middle))
              AND a.accountNumber = apoc.coll.min([n IN ns[0..-1] | n.accountNumber])
            RETURN path""",
    "top-passthrough": """MATCH (src:BankAccount)-[in_p:PAYMENT]->(hub:BankAccount)
            WHERE toFloat(in_p.amount) >= {min_amount}
            WITH hub,
                collect(DISTINCT src) AS in_nodes,
                collect(DISTINCT in_p) AS in_rels,
                count(DISTINCT src) AS in_count
            WHERE in_count >= {min_in_count}

            MATCH (hub)-[out_p:PAYMENT]->(dst:BankAccount)
            WHERE toFloat(out_p.amount) >= {min_amount}
            WITH hub,
                in_nodes,
                in_rels,
                in_count,
                collect(DISTINCT dst) AS out_nodes,
                collect(DISTINCT out_p) AS out_rels,
                count(DISTINCT dst) AS out_count
            WHERE out_count >= {min_out_count}

            RETURN hub, in_nodes, in_rels, out_nodes, out_rels;
""",
    "smurfing": """MATCH (src:BankAccount)-[p:PAYMENT]->(dst:BankAccount)
              WHERE toFloat(p.amount) >= {min_amount}
                AND toFloat(p.amount) < {max_amount}
              WITH dst,
                  collect(DISTINCT src) AS senders,
                  collect(p) AS payments,
                  count(DISTINCT src) AS unique_senders,
                  count(p) AS tx_count
              WHERE unique_senders >= {min_senders}
                AND tx_count >= {min_tx_count}
              RETURN dst, senders, payments;""",
    "layer-chain": """MATCH path = (start:BankAccount)-[ps:PAYMENT*5..7]->(end:BankAccount)
              WHERE toFloat(head(ps).amount) >= {min_amount}
                AND ALL(p IN ps WHERE toFloat(p.amount) >= {min_amount})
                AND ALL(idx IN range(0, size(ps) - 2) WHERE
                      toFloat(ps[idx + 1].amount) <= toFloat(ps[idx].amount)
                      AND ps[idx + 1].date >= ps[idx].date
                    )
                AND ALL(n IN nodes(path) WHERE size([x IN nodes(path) WHERE x = n]) = 1)
              RETURN path
              LIMIT {limit};
""",
}


class QueryTemplatesBody(BaseModel):
    overrides: dict[str, Any] = {}


def render_query_templates(overrides: dict[str, Any] | None = None) -> dict[str, str]:
    rendered: dict[str, str] = {}
    for key, template in QUERY_TEMPLATES.items():
        params = dict(DEFAULT_PARAMS.get(key, {}))
        if overrides:
            if key in overrides and isinstance(overrides[key], dict):
                params.update({k: v for k, v in overrides[key].items() if v is not None and v != ""})
            else:
                params.update({k: v for k, v in overrides.items() if k in params and v is not None and v != ""})
        rendered[key] = template.format(**params)
    return rendered


@app.get("/query-templates")
def get_query_templates():
    logger.info("Fetching default query templates")
    return {
        "templates": render_query_templates(),
        "default_params": DEFAULT_PARAMS,
    }


@app.post("/query-templates")
def get_query_templates_with_overrides(body: QueryTemplatesBody = QueryTemplatesBody()):
    logger.info("Rendering query templates with overrides=%s", body.overrides)
    return {
        "templates": render_query_templates(body.overrides),
        "default_params": DEFAULT_PARAMS,
    }
