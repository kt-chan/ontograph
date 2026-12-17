import os
import subprocess
import sys
from pathlib import Path
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from app.migrator import run_migration, get_job
from app.memgraph_client import get_schema
from app.config import settings

app = FastAPI(title="Antifraud Graph Migration API")

# Resolve project root assuming app/main.py is one level below root
BASE_DIR = Path(__file__).resolve().parent.parent


class MigrateBody(BaseModel):
    strategy: str = "deterministic"       # llm | deterministic
    mode: str = "automatic"     # automatic | incremental


class ReloadBody(BaseModel):
    run_seed: bool = True
    engine: str | None = None


def _normalize_engine(raw: str) -> str:
    val = raw.strip().lower()
    if val in ("pg", "postgres", "postgresql"):
        return "pg"
    if val in ("mysql", "innodb"):
        return "mysql"
    raise HTTPException(400, f"Unsupported database engine: {raw!r} (expected 'pg' or 'mysql')")


SUBPROCESS_TIMEOUT_SECONDS = int(os.getenv("SUBPROCESS_TIMEOUT_SECONDS", "120"))


@app.post("/reload")
def reload_data(body: ReloadBody = ReloadBody()):
    raw_engine = body.engine or os.getenv("SOURCE_DB_TYPE", "postgresql")
    engine = _normalize_engine(raw_engine)

    init_sql = BASE_DIR / "scripts" / ("init_mysql.sql" if engine == "mysql" else "init_pg.sql")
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
                    "-v", "ON_ERROR_STOP=1",
                    "-h", settings.postgres_host,
                    "-p", str(settings.postgres_port),
                    "-U", settings.postgres_user,
                    # Connect to the maintenance 'postgres' database so init.sql can drop/recreate the target DB.
                    "-d", "postgres",
                    "-f", str(init_sql),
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
                    "-h", mysql_host,
                    "-P", str(mysql_port),
                    "-u", mysql_user,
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
                {"step": "seed.py", "stderr": seed_res.stderr, "stdout": seed_res.stdout},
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
        job = run_migration(body.strategy, body.mode)
    except FileNotFoundError:
        raise HTTPException(500, "structured2graph CLI not found on PATH")
    if job["returncode"] != 0:
        raise HTTPException(500, {"job_id": job["job_id"], "log": job["log_tail"]})
    return job


@app.get("/migrate/{job_id}/status")
def migrate_status(job_id: str):
    job = get_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    return job


@app.get("/schema")
def schema():
    return get_schema()
