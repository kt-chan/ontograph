from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch

import yaml

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts import seed


def _parse_sql_schema(sql_path: Path) -> dict[str, dict[str, tuple[str, bool]]]:
    """Parse CREATE TABLE column definitions as {table: {col: (type_str, nullable)}}."""
    tables: dict[str, dict[str, tuple[str, bool]]] = {}
    cur_table: str | None = None
    for raw_line in sql_path.read_text(encoding="utf-8").splitlines():
        m_tbl = re.match(r"^\s*CREATE TABLE\s+`?([A-Za-z0-9_]+)`?\s*\(", raw_line)
        if m_tbl:
            cur_table = m_tbl.group(1)
            tables[cur_table] = {}
            continue
        if cur_table is None:
            continue
        if re.match(r"^\s*\)", raw_line):
            cur_table = None
            continue
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        if re.match(r"^(PRIMARY|UNIQUE|KEY|CONSTRAINT|INDEX)\b", stripped, re.IGNORECASE):
            continue
        m_col = re.match(
            r"^`?([A-Za-z0-9_]+)`?\s+([A-Za-z]+(?:\([^)]+\))?(?:\s+unsigned)?)\s*(.*)$",
            stripped,
        )
        if not m_col:
            continue
        col_name = m_col.group(1)
        col_type = m_col.group(2).upper()
        rest = m_col.group(3).upper()
        nullable = "NOT NULL" not in rest
        tables[cur_table][col_name] = (col_type, nullable)
    return tables


class _SqlitePgAdapter:
    """Minimal DB-API wrapper adapting %s placeholders and Decimal/TRUNCATE to sqlite3."""

    def __init__(self, sqlite_conn: sqlite3.Connection) -> None:
        self._conn = sqlite_conn
        self.autocommit = False

    def cursor(self) -> "_SqlitePgCursor":
        return _SqlitePgCursor(self._conn.cursor())

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()


class _SqlitePgCursor:
    def __init__(self, cur: sqlite3.Cursor) -> None:
        self._cur = cur

    def execute(self, sql: str, params: tuple | None = None) -> None:
        upper = sql.strip().upper()
        if upper.startswith("TRUNCATE TABLE "):
            # Convert PG "TRUNCATE TABLE a, b RESTART IDENTITY CASCADE;" -> DELETE FROM each table.
            body = sql.strip().rstrip(";")
            body = re.sub(r"^TRUNCATE\s+TABLE\s+", "", body, flags=re.IGNORECASE)
            body = re.sub(r"\s+RESTART\s+IDENTITY", "", body, flags=re.IGNORECASE)
            body = re.sub(r"\s+CASCADE$", "", body, flags=re.IGNORECASE)
            for tbl in [t.strip() for t in body.split(",") if t.strip()]:
                self._cur.execute(f"DELETE FROM {tbl};")
            return
        if upper in ("SET FOREIGN_KEY_CHECKS = 0;", "SET FOREIGN_KEY_CHECKS = 1;"):
            return
        adapted_sql = sql.replace("%s", "?")
        if params is None:
            self._cur.execute(adapted_sql)
        else:
            self._cur.execute(adapted_sql, params)

    def executemany(self, sql: str, seq_of_params: list[tuple]) -> None:
        adapted_sql = sql.replace("%s", "?")
        converted = [
            tuple(str(v) if isinstance(v, Decimal) else v for v in row)
            for row in seq_of_params
        ]
        self._cur.executemany(adapted_sql, converted)

    def fetchone(self):
        return self._cur.fetchone()

    def close(self) -> None:
        self._cur.close()


def _create_sqlite_tables_from_pg_ddl(conn: sqlite3.Connection, pg_ddl_path: Path) -> None:
    sql_text = pg_ddl_path.read_text(encoding="utf-8")
    # Strip PG database-level commands and adapt BIGSERIAL -> INTEGER PRIMARY KEY / AUTOINCREMENT
    stmts: list[str] = []
    cur_lines: list[str] = []
    in_create = False
    for line in sql_text.splitlines():
        s = line.strip()
        if s.startswith("CREATE TABLE"):
            in_create = True
            cur_lines = [line]
        elif in_create:
            if "BIGSERIAL NOT NULL" in line:
                line = line.replace("BIGSERIAL NOT NULL", "INTEGER NOT NULL")
            cur_lines.append(line)
            if s.startswith(")"):
                stmts.append("\n".join(cur_lines))
                in_create = False
                cur_lines = []
    for stmt in stmts:
        conn.execute(stmt)
    conn.commit()


class TestSeedAndSchemaAlignment(unittest.TestCase):
    def test_init_pg_sql_has_valid_postgres_syntax(self) -> None:
        pg_sql = (ROOT_DIR / "scripts" / "init_pg.sql").read_text(encoding="utf-8")
        self.assertNotIn("AUTO_INCREMENT", pg_sql)
        self.assertNotIn("unsigned", pg_sql.lower())

        lines = pg_sql.splitlines()
        in_tbl = False
        for idx, line in enumerate(lines, 1):
            s = line.strip()
            if s.startswith("CREATE TABLE"):
                in_tbl = True
                continue
            if in_tbl:
                if s.startswith(")"):
                    in_tbl = False
                    continue
                if not s or s.startswith("--"):
                    continue
                nxt = next(
                    (
                        lines[j].strip()
                        for j in range(idx, len(lines))
                        if lines[j].strip() and not lines[j].strip().startswith("--")
                    ),
                    "",
                )
                if not nxt.startswith(")"):
                    self.assertTrue(
                        s.endswith(","),
                        f"init_pg.sql:{idx} missing trailing comma: {s}",
                    )

    def test_seed_column_specs_match_both_ddls(self) -> None:
        pg_schema = _parse_sql_schema(ROOT_DIR / "scripts" / "init_pg.sql")
        mysql_schema = _parse_sql_schema(ROOT_DIR / "scripts" / "init_mysql.sql")
        self.assertEqual(set(pg_schema.keys()), set(seed.TABLES))
        self.assertEqual(set(mysql_schema.keys()), set(seed.TABLES))

        for table, cols in seed.COLUMN_SPECS.items():
            for col, (kind, limit, nullable) in cols.items():
                self.assertIn(col, pg_schema[table], f"Missing {table}.{col} in init_pg.sql")
                self.assertIn(col, mysql_schema[table], f"Missing {table}.{col} in init_mysql.sql")
                pg_type, pg_null = pg_schema[table][col]
                my_type, my_null = mysql_schema[table][col]
                self.assertEqual(nullable, pg_null, f"Nullability mismatch {table}.{col} (pg)")
                self.assertEqual(nullable, my_null, f"Nullability mismatch {table}.{col} (mysql)")
                if kind == "varchar":
                    self.assertEqual(pg_type, f"VARCHAR({limit})", f"PG type mismatch {table}.{col}")
                    self.assertEqual(my_type, f"VARCHAR({limit})", f"MySQL type mismatch {table}.{col}")
                elif kind == "numeric":
                    p, s = limit
                    self.assertEqual(pg_type, f"NUMERIC({p},{s})", f"PG type mismatch {table}.{col}")
                    self.assertEqual(my_type, f"DECIMAL({p},{s})", f"MySQL type mismatch {table}.{col}")

    def test_seed_data_passes_validation_and_graph_consistency(self) -> None:
        dataset = seed.build_seed_data()
        seed.validate_seed_data(dataset)

        by_table = {tbl: [dict(zip(cols, row)) for row in rows] for tbl, cols, rows in dataset}
        cfg = yaml.safe_load((ROOT_DIR / "config" / "antifraud_graph.yaml").read_text(encoding="utf-8"))

        # Verify every YAML node property/index column exists in SQL schema
        pg_schema = _parse_sql_schema(ROOT_DIR / "scripts" / "init_pg.sql")
        for node_spec in cfg["nodes"]:
            tbl = node_spec["table"]
            self.assertIn(tbl, by_table)
            for col in [node_spec["id_column"], *node_spec.get("indexes", []), *node_spec.get("properties", [])]:
                self.assertIn(col, pg_schema[tbl])

        # Verify 3-hop cycle (101 -> 102 -> 103 -> 101) and fan-out (103 -> 104)
        edges = {(r["from_account_id"], r["to_account_id"]) for r in by_table["af_transaction"]}
        self.assertIn(("acct:101", "acct:102"), edges)
        self.assertIn(("acct:102", "acct:103"), edges)
        self.assertIn(("acct:103", "acct:101"), edges)
        self.assertIn(("acct:103", "acct:104"), edges)

    def test_seed_database_loads_into_sqlite_end_to_end_and_is_idempotent(self) -> None:
        raw_conn = sqlite3.connect(":memory:")
        _create_sqlite_tables_from_pg_ddl(raw_conn, ROOT_DIR / "scripts" / "init_pg.sql")
        adapter = _SqlitePgAdapter(raw_conn)
        # Prevent seed_database from closing our in-memory connection before assertions
        adapter.close = lambda: None  # type: ignore[method-assign]

        with patch.object(seed, "_connect", return_value=adapter):
            counts_first = seed.seed_database("pg")
            counts_second = seed.seed_database("pg")

        self.assertEqual(counts_first, counts_second)
        for table, expected_count in counts_first.items():
            actual = raw_conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            self.assertEqual(actual, expected_count, f"Row count mismatch for {table}")
        raw_conn.close()

    def test_seed_database_rolls_back_and_closes_on_error(self) -> None:
        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_conn.cursor.return_value = mock_cur

        with patch.object(seed, "_connect", return_value=mock_conn):
            with patch.object(seed, "_insert_rows", side_effect=RuntimeError("boom")):
                with self.assertRaises(RuntimeError):
                    seed.seed_database("pg")

        mock_conn.rollback.assert_called_once()
        mock_conn.commit.assert_not_called()
        mock_conn.close.assert_called_once()
        mock_cur.close.assert_called_once()

    def test_validate_seed_data_rejects_mismatched_types_and_lengths(self) -> None:
        # 1. VARCHAR overflow (e.g. ymd > 8)
        bad_ymd = seed.build_seed_data()
        tbl, cols, rows = bad_ymd[0]
        row0 = list(rows[0])
        row0[cols.index("ymd")] = "2026-11-20"
        bad_ymd[0] = (tbl, cols, [tuple(row0), *rows[1:]])
        with self.assertRaises(ValueError):
            seed.validate_seed_data(bad_ymd)

        # 2. Float passed for VARCHAR column (applied_balance)
        bad_type = seed.build_seed_data()
        tbl, cols, rows = bad_type[0]
        row0 = list(rows[0])
        row0[cols.index("applied_balance")] = 500000.00
        bad_type[0] = (tbl, cols, [tuple(row0), *rows[1:]])
        with self.assertRaises(TypeError):
            seed.validate_seed_data(bad_type)

        # 3. Unknown column (transaction_type in af_inquiry_transaction)
        bad_col = seed.build_seed_data()
        tbl, cols, rows = bad_col[1]
        cols_bad = ["transaction_type" if c == "transfer_type" else c for c in cols]
        bad_col[1] = (tbl, cols_bad, rows)
        with self.assertRaises(ValueError):
            seed.validate_seed_data(bad_col)

    def test_cli_dry_run_succeeds_for_pg_and_mysql(self) -> None:
        for engine in ("pg", "mysql"):
            res = subprocess.run(
                [sys.executable, str(ROOT_DIR / "scripts" / "seed.py"), "--engine", engine, "--dry-run"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            self.assertIn("Validated anti-fraud ontology tables successfully", res.stdout)


if __name__ == "__main__":
    unittest.main()
