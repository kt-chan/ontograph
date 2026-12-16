# app/migrator.py
"""
Deterministic PostgreSQL → Memgraph migration runner.

Two load paths exist:

1. Primary path  — spawns the external `structured2graph` CLI in a subprocess.
                   If it fails (missing procedure, non-zero exit), we fall through.
2. Fallback path — `_load_from_yaml_config()` reads the graph YAML config directly,
                   pulls the source tables from PostgreSQL, builds nodes/edges in
                   Python, and writes them into Memgraph via the Neo4j driver.

The YAML fallback is intentionally self-contained so it works even when the
external migrator is unavailable or has drifted from the current schema.
"""

import argparse
import logging
import os
import re
import subprocess
import uuid
from collections import defaultdict, deque
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.config import settings

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Module-level constants
# ---------------------------------------------------------------------------
LOG_DIR = Path("logs")
LOG_DIR.mkdir(parents=True, exist_ok=True)

# In-process job registry. Keyed by job_id; entries are the dict returned by
# `run_migration()` so callers can poll status via `get_job()`.
JOBS: dict[str, dict[str, Any]] = {}

DEFAULT_GRAPH_CONFIG = Path("config/antifraud_graph.yaml")
STRATEGY = "deterministic"  # passed to structured2graph
BATCH_SIZE = 2000  # rows per UNWIND batch
MAX_TAIL_CHARS = 4000  # truncation window for tail bytes

# Used everywhere an identifier is interpolated into Cypher / SQL.
# Allows only [A-Za-z_][A-Za-z0-9_]* to prevent injection.
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


# ---------------------------------------------------------------------------
# Identifier safety
# ---------------------------------------------------------------------------
def _validate_ident(name: str, kind: str = "identifier") -> str:
    """Reject anything that isn't a safe Cypher/SQL identifier. Returns name unchanged."""
    if not isinstance(name, str) or not _IDENT_RE.match(name):
        raise ValueError(f"Unsafe or invalid {kind}: {name!r}")
    return name


# ---------------------------------------------------------------------------
# Config resolution
# ---------------------------------------------------------------------------
def _resolve_graph_config_path() -> Path:
    """Prefer settings.graph_config_path, then GRAPH_CONFIG_PATH env, then the default."""
    configured = getattr(settings, "graph_config_path", "") or os.getenv(
        "GRAPH_CONFIG_PATH", ""
    )
    if configured:
        return Path(configured)
    return DEFAULT_GRAPH_CONFIG


def _load_yaml_config(config_path: Path) -> dict[str, Any]:
    """Load and validate the graph YAML config file."""
    if not config_path.exists():
        raise FileNotFoundError(f"Graph YAML config not found at: {config_path}")
    try:
        import yaml  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "PyYAML is required to parse config/antifraud_graph.yaml (`pip install pyyaml`)."
        ) from exc

    with open(config_path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Invalid YAML structure in {config_path}")
    return data


def _resolve_source_db_type() -> str:
    """Resolve source RDBMS type ('postgresql' or 'mysql')."""
    raw = (
        getattr(settings, "source_db_type", "")
        or os.getenv("SOURCE_DB_TYPE", "postgresql")
    ).strip().lower()
    if raw in ("pg", "postgres", "postgresql"):
        return "postgresql"
    if raw in ("mysql", "mariadb"):
        return "mysql"
    raise ValueError(f"Unsupported SOURCE_DB_TYPE: {raw!r}")


def _build_env(graph_config_path: Path) -> dict[str, str]:
    """Build the environment handed to the structured2graph subprocess."""
    env = os.environ.copy()
    source_db_type = _resolve_source_db_type()

    # Restrict to deterministic mode: strip LLM env vars so structured2graph
    # never attempts LLM calls or fails on custom provider aliases (e.g. bigmodel).
    for llm_key in (
        "LLM_PROVIDER",
        "LLM_MODEL",
        "LLM_BASE_URL",
        "OPENAI_BASE_URL",
        "OPENAI_API_KEY",
        "LLM_API_KEY",
    ):
        env.pop(llm_key, None)

    env.update(
        {
            "SOURCE_DB_TYPE": source_db_type,
            "SQL2MG_STRATEGY": STRATEGY,
            # PostgreSQL source
            "POSTGRES_HOST": settings.postgres_host,
            "POSTGRES_PORT": str(settings.postgres_port),
            "POSTGRES_DATABASE": settings.db_name,
            "POSTGRES_USER": settings.postgres_user,
            "POSTGRES_PASSWORD": settings.postgres_password,
            "POSTGRES_SCHEMA": settings.postgres_schema,
            # MySQL source (if configured via env, defaulting to docker-compose values)
            "MYSQL_HOST": os.getenv("MYSQL_HOST", "localhost"),
            "MYSQL_PORT": os.getenv("MYSQL_PORT", "3306"),
            "MYSQL_DATABASE": os.getenv("MYSQL_DATABASE", "antifraud"),
            "MYSQL_USER": os.getenv("MYSQL_USER", "antifraud"),
            "MYSQL_PASSWORD": os.getenv("MYSQL_PASSWORD", "antifraud"),
            # Memgraph target
            "MEMGRAPH_URL": settings.memgraph_url,
            "MEMGRAPH_USERNAME": settings.memgraph_username,
            "MEMGRAPH_PASSWORD": settings.memgraph_password,
            # Graph definition
            "GRAPH_CONFIG_PATH": str(graph_config_path),
        }
    )
    return env


# ---------------------------------------------------------------------------
# Logging helpers (dual-purpose: file on disk + in-memory tail for API responses)
# ---------------------------------------------------------------------------
def _format_tail(tail_lines: deque[str], max_chars: int = MAX_TAIL_CHARS) -> str:
    """Return the trailing `max_chars` of the log, trimming to a line boundary."""
    joined = "".join(tail_lines)
    if len(joined) <= max_chars:
        return joined
    sliced = joined[-max_chars:]
    # Drop the partial first line so the tail starts cleanly.
    first_newline = sliced.find("\n")
    if 0 <= first_newline < len(sliced) - 1:
        return sliced[first_newline + 1 :]
    return sliced


def _append_log(
    log_path: Path, tail_lines: deque[str], msg: str, level: str = "INFO"
) -> None:
    """Append one timestamped line to the log file and the in-memory tail."""
    line = (
        f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S,%f')[:-3]} "
        f"- app.migrator - {level} - {msg}\n"
    )
    with open(log_path, "a", encoding="utf-8") as logf:
        logf.write(line)
    tail_lines.append(line)
    # Cap the tail buffer at ~2x MAX_TAIL_CHARS to bound memory.
    while len("".join(tail_lines)) > MAX_TAIL_CHARS * 2 and len(tail_lines) > 1:
        tail_lines.popleft()


# ---------------------------------------------------------------------------
# Type coercion (Neo4j driver can't serialize Decimal/UUID/datetime natively)
# ---------------------------------------------------------------------------
def _serialize_val(val: Any) -> Any:
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, uuid.UUID):
        return str(val)
    return val


# ---------------------------------------------------------------------------
# PostgreSQL access
# ---------------------------------------------------------------------------
def _connect_pg():
    """Return a psycopg2 or psycopg connection to the source DB."""
    try:
        import psycopg2  # type: ignore

        return psycopg2.connect(
            host=settings.postgres_host,
            port=settings.postgres_port,
            dbname=settings.db_name,
            user=settings.postgres_user,
            password=settings.postgres_password,
        )
    except ImportError:
        import psycopg  # type: ignore

        return psycopg.connect(
            host=settings.postgres_host,
            port=settings.postgres_port,
            dbname=settings.db_name,
            user=settings.postgres_user,
            password=settings.postgres_password,
        )


def _connect_mysql():
    """Return a pymysql or mysql.connector connection to the source MySQL DB."""
    host = os.getenv("MYSQL_HOST", "localhost")
    port = int(os.getenv("MYSQL_PORT", "3306"))
    database = os.getenv("MYSQL_DATABASE", "antifraud")
    user = os.getenv("MYSQL_USER", "antifraud")
    password = os.getenv("MYSQL_PASSWORD", "antifraud")
    try:
        import pymysql  # type: ignore

        return pymysql.connect(
            host=host, port=port, database=database, user=user, password=password
        )
    except ImportError:
        import mysql.connector  # type: ignore

        return mysql.connector.connect(
            host=host, port=port, database=database, user=user, password=password
        )


def _fetch_table_rows(
    cur, schema: str, table: str, db_type: str = "postgresql"
) -> list[dict[str, Any]]:
    """Read every row of `schema.table` as a list of dicts keyed by column name."""
    _validate_ident(schema, "schema")
    _validate_ident(table, "table")

    # Discover columns in a stable order (ordinal_position).
    cur.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s
        ORDER BY ordinal_position
        """,
        (schema, table),
    )
    cols = [_validate_ident(r[0], "column") for r in cur.fetchall()]
    if not cols:
        return []

    quote = "`" if db_type == "mysql" else '"'
    quoted_cols = ", ".join(f"{quote}{c}{quote}" for c in cols)
    cur.execute(f"SELECT {quoted_cols} FROM {quote}{schema}{quote}.{quote}{table}{quote}")
    raw_rows = cur.fetchall()
    return [
        {col: _serialize_val(val) for col, val in zip(cols, row)} for row in raw_rows
    ]


def _iter_chunks(items: list[Any], size: int = BATCH_SIZE):
    """Yield successive slices of `items` of length up to `size`."""
    for i in range(0, len(items), size):
        yield items[i : i + size]


# ---------------------------------------------------------------------------
# Memgraph DDL helpers
# ---------------------------------------------------------------------------
def _truncate_memgraph(session, log_path: Path, tail_lines: deque[str]) -> None:
    """Truncate all nodes, edges, and indexes in Memgraph for a clean snapshot reload."""
    _append_log(
        log_path, tail_lines, "Truncating all nodes, edges, and indexes in Memgraph"
    )
    
    session.run("DROP ALL CONSTRAINTS;").consume()
    session.run("STORAGE MODE IN_MEMORY_ANALYTICAL;").consume()
    session.run("DROP GRAPH;").consume()
    session.run("MATCH (n) DETACH DELETE n").consume()

    # Memgraph has two index kinds: node and edge. The SHOW INDEX INFO schema
    # differs across versions, so we try multiple query shapes per entry.
    try:
        idx_rows = [dict(row) for row in session.run("SHOW INDEX INFO")]
        for row_dict in idx_rows:
            label_or_type = row_dict.get("label") or row_dict.get("edge type")
            prop = row_dict.get("property") or row_dict.get("properties")
            idx_name = (
                row_dict.get("name") or row_dict.get("index name") or row_dict.get("id")
            )

            dropped = False
            if (
                label_or_type
                and prop
                and _IDENT_RE.match(str(label_or_type))
                and _IDENT_RE.match(str(prop))
            ):
                drop_queries = (
                    f"DROP INDEX ON :{label_or_type}({prop})",
                    f"DROP EDGE INDEX ON :{label_or_type}({prop})",
                )
                for q in drop_queries:
                    try:
                        session.run(q).consume()
                        dropped = True
                        break
                    except Exception:
                        continue

            # Fallback: drop by index name for older / newer Memgraph variants.
            if not dropped and idx_name and _IDENT_RE.match(str(idx_name)):
                for q in (f"DROP INDEX ON `{idx_name}`", f"DROP INDEX {idx_name}"):
                    try:
                        session.run(q).consume()
                        dropped = True
                        break
                    except Exception:
                        continue

            if not dropped:
                _append_log(
                    log_path,
                    tail_lines,
                    f"Could not drop index entry {row_dict}; continuing",
                    level="WARNING",
                )
    except Exception as exc:
        _append_log(
            log_path,
            tail_lines,
            f"SHOW INDEX INFO / index cleanup warning: {exc}",
            level="WARNING",
        )


def _create_indexes(
    session,
    node_specs: list[dict[str, Any]],
    rel_specs: list[dict[str, Any]],
    log_path: Path,
    tail_lines: deque[str],
) -> None:
    """Create the indexes declared in the YAML, always including :Label(_gid)."""
    for n_spec in node_specs:
        label = _validate_ident(n_spec["label"], "node label")
        # _gid is our MERGE key, so it must be indexed for performance.
        idx_cols = list(dict.fromkeys(["_gid", *(n_spec.get("indexes") or [])]))
        for col in idx_cols:
            _validate_ident(col, "index column")
            try:
                session.run(f"CREATE INDEX ON :{label}({col})").consume()
            except Exception as exc:
                # An index may already exist or the property may be unsupported;
                # don't fail the whole migration over it.
                _append_log(
                    log_path,
                    tail_lines,
                    f"Node index skipped/failed on :{label}({col}): {exc}",
                    level="WARNING",
                )

    for r_spec in rel_specs:
        rel_type = _validate_ident(r_spec["type"], "relationship type")
        for col in r_spec.get("indexes") or []:
            _validate_ident(col, "relationship index column")
            created = False
            # Try the edge-index syntax first, then the node-index syntax
            # (some Memgraph versions accept only one for relationship props).
            for q in (
                f"CREATE EDGE INDEX ON :{rel_type}({col})",
                f"CREATE INDEX ON :{rel_type}({col})",
            ):
                try:
                    session.run(q).consume()
                    created = True
                    break
                except Exception:
                    continue
            if not created:
                _append_log(
                    log_path,
                    tail_lines,
                    f"Relationship index skipped/failed on :{rel_type}({col})",
                    level="WARNING",
                )


def _verify_memgraph_state(
    driver, log_path: Path, tail_lines: deque[str]
) -> dict[str, Any]:
    """Query Memgraph after loading to verify node labels and relationship counts."""
    with driver.session() as session:
        # head(labels(n)) avoids indexing an empty list for unlabelled nodes.
        label_rows = session.run("""
            MATCH (n)
            RETURN coalesce(head(labels(n)), '<Unlabeled>') AS label, count(*) AS cnt
            ORDER BY label
            """)
        node_counts = {row["label"]: row["cnt"] for row in label_rows}

        rel_rows = session.run("""
            MATCH ()-[r]->()
            RETURN type(r) AS rel_type, count(*) AS cnt
            ORDER BY rel_type
            """)
        rel_counts = {row["rel_type"]: row["cnt"] for row in rel_rows}

    total_nodes = sum(node_counts.values())
    total_rels = sum(rel_counts.values())
    _append_log(
        log_path,
        tail_lines,
        f"Verified Memgraph state: total_nodes={total_nodes}, total_rels={total_rels}",
    )
    _append_log(log_path, tail_lines, f"Node counts: {node_counts}")
    _append_log(log_path, tail_lines, f"Relationship counts: {rel_counts}")
    return {
        "total_nodes": total_nodes,
        "total_rels": total_rels,
        "node_counts": node_counts,
        "rel_counts": rel_counts,
    }


# ---------------------------------------------------------------------------
# Edge construction
# ---------------------------------------------------------------------------
def _resolve_node_gid(
    table: str,
    col_name: str,
    val: Any,
    node_spec: dict[str, Any],
    lookup_by_table_col: dict[tuple[str, str], dict[str, str]],
) -> str | None:
    """
    Resolve a raw FK / key value to a target node's `_gid`.

    Strategy:
      1. Try the exact (table, col_name) map — the "declared" lookup.
      2. Fall back to (table, id_column) — this is what makes Mode 1 work
         when from_col / to_col are FK columns (e.g. transactions.sender_account_id
         should resolve via accounts.id, not accounts.sender_account_id).
    """
    if val is None:
        return None
    str_val = str(val)
    col_map = lookup_by_table_col.get((table, col_name), {})
    if str_val in col_map:
        return col_map[str_val]
    id_col = node_spec.get("id_column", "id")
    id_map = lookup_by_table_col.get((table, id_col), {})
    return id_map.get(str_val)


def _build_edges_for_spec(
    r_spec: dict[str, Any],
    rows_by_table: dict[str, list[dict[str, Any]]],
    prepared_nodes_by_table: dict[str, list[dict[str, Any]]],
    node_spec_by_table: dict[str, dict[str, Any]],
    lookup_by_table_col: dict[tuple[str, str], dict[str, str]],
    rows_by_table_col_val: dict[tuple[str, str, str], list[dict[str, Any]]],
) -> tuple[str, str, str, list[dict[str, Any]]]:
    """
    Turn ONE relationship spec into a list of concrete edge dicts.

    Four cases, chosen based on the shape of the spec:

      Mode 1  (source_table set)
          A dedicated join table holds both FKs. Each join-table row = one edge.
          Example: transactions.sender_account_id → accounts.id
                   transactions.receiver_account_id → accounts.id

      Mode 2  (from_col == from_id_column, to_col != to_id_column)
          From-side PK against a non-PK column on the to-side (one-to-many).
          Example: customer.id → account.customer_id

      Mode 3a (to_col == to_id_column)
          From-side FK against to-side PK (many-to-one).
          Example: account.bank_id → bank.id

      Mode 3b (else — FK to a business key)
          From-side FK against a non-PK, non-unique column on the to-side.
          Example: account.branch_code → branch.code
    """
    # --- Validate the spec once; reuse the sanitized names below. ---
    rel_type = _validate_ident(r_spec["type"], "relationship type")
    from_table = _validate_ident(r_spec["from_table"], "from_table")
    from_col = _validate_ident(r_spec["from_column"], "from_column")
    to_table = _validate_ident(r_spec["to_table"], "to_table")
    to_col = _validate_ident(r_spec["to_column"], "to_column")
    source_table = r_spec.get("source_table")
    if source_table is not None:
        source_table = _validate_ident(source_table, "source_table")
    rel_prop_cols = [
        _validate_ident(p, "relationship property")
        for p in (r_spec.get("properties") or [])
    ]

    from_spec = node_spec_by_table.get(from_table, {"id_column": "id"})
    to_spec = node_spec_by_table.get(to_table, {"id_column": "id"})
    from_label = _validate_ident(
        from_spec.get("label") or from_table.capitalize(), "from_label"
    )
    to_label = _validate_ident(
        to_spec.get("label") or to_table.capitalize(), "to_label"
    )

    edges: list[dict[str, Any]] = []

    # -----------------------------------------------------------------------
    # MODE 1 — dedicated join/edge table (e.g. `transactions`).
    # from_col / to_col are FK columns ON source_table; their values are
    # resolved against the respective target tables (via id_column fallback).
    # -----------------------------------------------------------------------
    if source_table:
        for idx, src_row in enumerate(rows_by_table.get(source_table, [])):
            src_gid = _resolve_node_gid(
                from_table,
                from_col,
                src_row.get(from_col),
                from_spec,
                lookup_by_table_col,
            )
            dst_gid = _resolve_node_gid(
                to_table,
                to_col,
                src_row.get(to_col),
                to_spec,
                lookup_by_table_col,
            )
            # Drop dangling FKs (missing account, missing bank, etc.).
            if src_gid is None or dst_gid is None:
                continue

            # Prefer the join-table's own id for the edge id; fall back to an
            # index-based id if the join table has no id column.
            edge_id = str(
                src_row.get("id")
                if src_row.get("id") is not None
                else f"{rel_type}:{idx}"
            )
            # All edge properties come from the join row.
            e_props: dict[str, Any] = {"_edge_id": edge_id}
            for p in rel_prop_cols:
                if p in src_row and src_row[p] is not None:
                    e_props[p] = src_row[p]

            edges.append(
                {
                    "src_gid": src_gid,
                    "dst_gid": dst_gid,
                    "edge_id": edge_id,
                    "props": e_props,
                }
            )
        return rel_type, from_label, to_label, edges

    # -------- Modes 2 and 3 use prepared nodes + column-value index. -------
    from_id_col = from_spec.get("id_column", "id")
    to_id_col = to_spec.get("id_column", "id")

    if from_col == from_id_col and to_col != to_id_col:
        # -------------------------------------------------------------------
        # MODE 2 — from PK against a non-PK column on the to-side (one-to-many).
        # Example: customer.id → account.customer_id  (one customer, many accounts)
        # -------------------------------------------------------------------
        for f_item in prepared_nodes_by_table.get(from_table, []):
            f_val = f_item["raw"].get(from_col)
            if f_val is None:
                continue
            src_gid = f_item["gid"]
            # rows_by_table_col_val is the inverted index: (to_table, to_col, value) → rows.
            matching_to_rows = rows_by_table_col_val.get(
                (to_table, to_col, str(f_val)), []
            )
            for idx, t_raw in enumerate(matching_to_rows):
                dst_gid = _resolve_node_gid(
                    to_table,
                    to_id_col,
                    t_raw.get(to_id_col),
                    to_spec,
                    lookup_by_table_col,
                )
                if dst_gid is None:
                    continue
                # Include idx to keep edge ids unique across multiple matches.
                edge_id = f"{rel_type}:{src_gid}->{dst_gid}:{idx}"
                e_props: dict[str, Any] = {"_edge_id": edge_id}
                # Prefer from-side props, fall back to to-side props.
                for p in rel_prop_cols:
                    if p in f_item["raw"] and f_item["raw"][p] is not None:
                        e_props[p] = f_item["raw"][p]
                    elif p in t_raw and t_raw[p] is not None:
                        e_props[p] = t_raw[p]
                edges.append(
                    {
                        "src_gid": src_gid,
                        "dst_gid": dst_gid,
                        "edge_id": edge_id,
                        "props": e_props,
                    }
                )
    else:
        # -------------------------------------------------------------------
        # MODES 3a / 3b — from-side FK against the to-side.
        # -------------------------------------------------------------------
        for idx, f_item in enumerate(prepared_nodes_by_table.get(from_table, [])):
            f_raw = f_item["raw"]
            f_val = f_raw.get(from_col)
            if f_val is None:
                continue

            if to_col == to_id_col:
                # -----------------------------------------------------------
                # MODE 3a — FK against the target PK (many-to-one).
                # Example: account.bank_id → bank.id
                # -----------------------------------------------------------
                dst_gid = _resolve_node_gid(
                    to_table,
                    to_col,
                    f_val,
                    to_spec,
                    lookup_by_table_col,
                )
                if dst_gid is None:
                    continue
                edge_id = f"{rel_type}:{f_item['gid']}->{dst_gid}:{idx}"
                e_props = {"_edge_id": edge_id}
                # No matching to-row to pull props from, so from-side only.
                for p in rel_prop_cols:
                    if p in f_raw and f_raw[p] is not None:
                        e_props[p] = f_raw[p]
                edges.append(
                    {
                        "src_gid": f_item["gid"],
                        "dst_gid": dst_gid,
                        "edge_id": edge_id,
                        "props": e_props,
                    }
                )
            else:
                # -----------------------------------------------------------
                # MODE 3b — FK against a non-PK, non-unique to-side column
                # (business-key join).
                # Example: account.branch_code → branch.code
                # -----------------------------------------------------------
                matching_to_rows = rows_by_table_col_val.get(
                    (to_table, to_col, str(f_val)), []
                )
                for t_idx, t_raw in enumerate(matching_to_rows):
                    dst_gid = _resolve_node_gid(
                        to_table,
                        to_id_col,
                        t_raw.get(to_id_col),
                        to_spec,
                        lookup_by_table_col,
                    )
                    if dst_gid is None:
                        continue
                    # Both indices included so ids stay unique when multiple
                    # to-rows share the same business key.
                    edge_id = f"{rel_type}:{f_item['gid']}->{dst_gid}:{idx}:{t_idx}"
                    e_props = {"_edge_id": edge_id}
                    # From-side first, then to-side as enrichment.
                    for p in rel_prop_cols:
                        if p in f_raw and f_raw[p] is not None:
                            e_props[p] = f_raw[p]
                        elif p in t_raw and t_raw[p] is not None:
                            e_props[p] = t_raw[p]
                    edges.append(
                        {
                            "src_gid": f_item["gid"],
                            "dst_gid": dst_gid,
                            "edge_id": edge_id,
                            "props": e_props,
                        }
                    )

    return rel_type, from_label, to_label, edges


# ---------------------------------------------------------------------------
# YAML-driven fallback loader
# ---------------------------------------------------------------------------
def _load_from_yaml_config(
    config_path: Path, log_path: Path, tail_lines: deque[str]
) -> int:
    """
    Truncate Memgraph and reload nodes & relationships defined in the YAML config.

    Returns 0 on success, 1 on failure (mirroring subprocess exit codes).
    """
    from neo4j import GraphDatabase  # type: ignore

    driver = None
    try:
        # -------- Load config and validate the top-level shape. --------
        cfg = _load_yaml_config(config_path)
        migration_cfg = cfg.get("migration") or {}
        source_db_type = _resolve_source_db_type()
        if source_db_type == "postgresql":
            schema = _validate_ident(
                settings.postgres_schema or "public",
                "schema",
            )
        else:
            schema = _validate_ident(
                os.getenv("MYSQL_DATABASE", "antifraud"),
                "schema",
            )
        node_specs: list[dict[str, Any]] = cfg.get("nodes") or []
        rel_specs: list[dict[str, Any]] = cfg.get("relationships") or []

        _append_log(
            log_path,
            tail_lines,
            f"Loading graph snapshot from YAML '{config_path}' (db={source_db_type}, "
            f"schema='{schema}', nodes={len(node_specs)}, relationships={len(rel_specs)})",
        )

        # -------- Collect the union of tables we need to read. --------
        needed_tables: list[str] = []
        for n in node_specs:
            tbl = _validate_ident(n["table"], "node table")
            if tbl not in needed_tables:
                needed_tables.append(tbl)
        for r in rel_specs:
            # source_table is optional; from_table / to_table always exist.
            for t_key in ("source_table", "from_table", "to_table"):
                t_name = r.get(t_key)
                if t_name:
                    validated_t = _validate_ident(t_name, t_key)
                    if validated_t not in needed_tables:
                        needed_tables.append(validated_t)

        # -------- Read every needed table from RDBMS (PostgreSQL / MySQL). --------
        rows_by_table: dict[str, list[dict[str, Any]]] = {}
        # Connection context managers only commit/rollback — close explicitly.
        db_conn = _connect_mysql() if source_db_type == "mysql" else _connect_pg()
        try:
            with db_conn.cursor() as cur:
                for tbl in needed_tables:
                    rows_by_table[tbl] = _fetch_table_rows(
                        cur, schema, tbl, db_type=source_db_type
                    )
        finally:
            db_conn.close()

        # -------- Build lookup structures. --------
        node_spec_by_table: dict[str, dict[str, Any]] = {}
        # (table, column) → { raw_value_str → gid }  (first-wins per value)
        lookup_by_table_col: dict[tuple[str, str], dict[str, str]] = defaultdict(dict)
        # (table, column, raw_value_str) → [raw rows]  (for one-to-many joins)
        rows_by_table_col_val: dict[tuple[str, str, str], list[dict[str, Any]]] = (
            defaultdict(list)
        )
        prepared_nodes_by_table: dict[str, list[dict[str, Any]]] = {}

        # List-based inverted index used by Modes 2 and 3b.
        for tbl, tbl_rows in rows_by_table.items():
            for raw in tbl_rows:
                for col_name, col_val in raw.items():
                    if col_val is not None:
                        rows_by_table_col_val[(tbl, col_name, str(col_val))].append(raw)

        # Per-table node preparation + per-column lookup construction.
        for n_spec in node_specs:
            table = _validate_ident(n_spec["table"], "node table")
            label = _validate_ident(n_spec["label"], "node label")
            id_col = _validate_ident(n_spec.get("id_column", "id"), "id_column")
            prop_cols = [
                _validate_ident(p, "node property")
                for p in (n_spec.get("properties") or [])
            ]
            node_spec_by_table[table] = n_spec

            prepared: list[dict[str, Any]] = []
            for idx, raw in enumerate(rows_by_table.get(table, [])):
                # Use the id_column value as _gid; fall back to "<table>:<idx>"
                # if the id happens to be NULL (shouldn't happen for well-formed schemas).
                gid_val = (
                    raw.get(id_col) if raw.get(id_col) is not None else f"{table}:{idx}"
                )
                gid = str(gid_val)
                props: dict[str, Any] = {"_gid": gid}
                for p in prop_cols:
                    if p in raw and raw[p] is not None:
                        props[p] = raw[p]
                # Always carry the id even if not listed in `properties`.
                if id_col not in props and raw.get(id_col) is not None:
                    props[id_col] = raw[id_col]

                prepared.append({"gid": gid, "props": props, "raw": raw})

                # id_column map: one entry per row, no dupes possible.
                lookup_by_table_col[(table, id_col)][str(gid_val)] = gid
                lookup_by_table_col[(table, "_gid")][gid] = gid

                # Every other column: must register ALL rows, not just the first.
                # setdefault on the value keeps first-wins for duplicate values
                # (e.g. non-unique acct_type) while still adding every distinct value.
                for col_name, col_val in raw.items():
                    if col_val is not None:
                        bucket = lookup_by_table_col.setdefault((table, col_name), {})
                        bucket.setdefault(str(col_val), gid)

            prepared_nodes_by_table[table] = prepared
            _append_log(
                log_path,
                tail_lines,
                f"Prepared :{label} from '{schema}.{table}' -> {len(prepared)} rows",
            )

        # -------- Build all edges (spec by spec). --------
        prepared_rel_batches: list[tuple[str, str, str, list[dict[str, Any]]]] = []
        for r_spec in rel_specs:
            rel_type, from_label, to_label, edges = _build_edges_for_spec(
                r_spec=r_spec,
                rows_by_table=rows_by_table,
                prepared_nodes_by_table=prepared_nodes_by_table,
                node_spec_by_table=node_spec_by_table,
                lookup_by_table_col=lookup_by_table_col,
                rows_by_table_col_val=rows_by_table_col_val,
            )
            prepared_rel_batches.append((rel_type, from_label, to_label, edges))

        # -------- Push everything to Memgraph. --------
        auth = (
            (settings.memgraph_username, settings.memgraph_password)
            if settings.memgraph_username
            else None
        )
        driver = GraphDatabase.driver(settings.memgraph_url, auth=auth)

        with driver.session() as session:
            _truncate_memgraph(session, log_path, tail_lines)
            _create_indexes(session, node_specs, rel_specs, log_path, tail_lines)

            # -- Nodes --
            total_nodes = 0
            for n_spec in node_specs:
                table = _validate_ident(n_spec["table"], "node table")
                label = _validate_ident(n_spec["label"], "node label")
                batch = [
                    {"gid": item["gid"], "props": item["props"]}
                    for item in prepared_nodes_by_table.get(table, [])
                ]
                if not batch:
                    continue
                for chunk in _iter_chunks(batch, BATCH_SIZE):
                    session.run(
                        f"""
                        UNWIND $rows AS row
                        MERGE (n:{label} {{_gid: row.gid}})
                        SET n += row.props
                        """,
                        rows=chunk,
                    ).consume()
                total_nodes += len(batch)

            # -- Relationships --
            total_rels = 0
            for rel_type, from_label, to_label, edges in prepared_rel_batches:
                if edges:
                    for chunk in _iter_chunks(edges, BATCH_SIZE):
                        session.run(
                            f"""
                            UNWIND $edges AS edge
                            MATCH (a:{from_label} {{_gid: edge.src_gid}}),
                                  (b:{to_label} {{_gid: edge.dst_gid}})
                            MERGE (a)-[r:{rel_type} {{_edge_id: edge.edge_id}}]->(b)
                            SET r += edge.props
                            """,
                            edges=chunk,
                        ).consume()

                total_rels += len(edges)
                _append_log(
                    log_path,
                    tail_lines,
                    f"Loaded relationship :{rel_type} ({from_label} -> {to_label}): {len(edges)} edges",
                )

            _append_log(
                log_path,
                tail_lines,
                f"YAML graph load complete: total_nodes={total_nodes}, total_rels={total_rels}",
            )
            _verify_memgraph_state(driver, log_path, tail_lines)

        return 0
    except Exception as exc:
        # Catch-all: the caller wants an exit code, not an exception.
        _append_log(
            log_path, tail_lines, f"YAML graph loader failed: {exc}", level="ERROR"
        )
        logger.exception("YAML graph loader failed: %s", exc)
        return 1
    finally:
        # Safe shutdown even if driver creation failed earlier.
        if driver is not None:
            driver.close()


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------
def run_migration(strategy: str = "deterministic", mode: str = "automatic") -> dict:
    """
    Run one migration job.

    Primary attempt: spawn `structured2graph`. If it fails (either exit code != 0
    or the 'migrate.postgresql' procedure is missing), fall back to the
    YAML-driven loader in this module.

    Returns a job dict which is also stored in the global `JOBS` registry.
    """
    graph_config_path = _resolve_graph_config_path()
    env = _build_env(graph_config_path)

    logger.info(
        "Starting migration job: strategy=%s mode=%s config=%s",
        STRATEGY,
        mode,
        graph_config_path,
    )

    job_id = uuid.uuid4().hex
    log_path = LOG_DIR / f"migrate_{job_id}.log"
    cmd = [
        "structured2graph",
        "--mode",
        mode,
        "--strategy",
        STRATEGY,
        "--meta-graph",
        "reset",
        "--log-level",
        "INFO",
    ]
    started = datetime.now()
    tail_lines: deque[str] = deque()

    logger.info("Running migration job command: %s", " ".join(cmd))

    # Stream the subprocess stdout to both the on-disk log and the tail buffer.
    with open(log_path, "w", encoding="utf-8") as logf:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=env,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            logf.write(line)
            tail_lines.append(line)
            while len("".join(tail_lines)) > MAX_TAIL_CHARS * 2 and len(tail_lines) > 1:
                tail_lines.popleft()
        proc.wait()

    returncode = proc.returncode
    log_tail = _format_tail(tail_lines, MAX_TAIL_CHARS)

    # Fallback triggers: non-zero exit OR the specific "no procedure" error.
    if (
        "There is no procedure named 'migrate.postgresql'." in log_tail
        or returncode != 0
    ):
        try:
            returncode = _load_from_yaml_config(graph_config_path, log_path, tail_lines)
        except Exception as exc:
            # _load_from_yaml_config is supposed to catch everything, but be
            # paranoid — we never want to leak an exception out of run_migration.
            logger.exception("YAML fallback loader crashed: %s", exc)
            _append_log(
                log_path,
                tail_lines,
                f"YAML fallback loader crashed: {exc}",
                level="ERROR",
            )
            returncode = 1
        log_tail = _format_tail(tail_lines, MAX_TAIL_CHARS)

    # Record the job for later inspection via get_job(job_id).
    JOBS[job_id] = {
        "job_id": job_id,
        "strategy": STRATEGY,
        "mode": mode,
        "returncode": returncode,
        "started_at": started.isoformat(),
        "finished_at": datetime.now().isoformat(),
        "log_file": str(log_path),
        "log_tail": log_tail,
    }
    return JOBS[job_id]


def get_job(job_id: str) -> dict | None:
    """Return the job dict for `job_id`, or None if unknown."""
    return JOBS.get(job_id)


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------
def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run deterministic antifraud migration to Memgraph"
    )
    parser.add_argument(
        "--mode",
        default="automatic",
        help="Migration mode (default: automatic)",
    )
    return parser.parse_args()


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    args = _parse_args()
    job = run_migration(mode=args.mode)
    print(f"Job finished: {job['job_id']} (returncode={job['returncode']})")
    print(f"Log file: {job['log_file']}")
    if job["log_tail"]:
        print("--- Log Tail ---")
        print(job["log_tail"])
