from __future__ import annotations

import ast
from pathlib import Path
import re
import sqlite3
import sys
import unittest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts import seed


def _parse_ddl_details(sql_path: Path) -> dict[str, dict]:
    """Parse CREATE TABLE and CREATE INDEX definitions from a SQL file."""
    tables: dict[str, dict] = {}
    cur_table: str | None = None

    for raw_line in sql_path.read_text(encoding="utf-8").splitlines():
        m_tbl = re.match(r"^\s*CREATE TABLE\s+`?([A-Za-z0-9_]+)`?\s*\(", raw_line)
        if m_tbl:
            cur_table = m_tbl.group(1)
            tables[cur_table] = {
                "cols": {},
                "col_order": [],
                "pk": None,
                "uniques": [],
                "indexes": [],
                "index_names": [],
            }
            continue

        if cur_table is not None:
            if re.match(r"^\s*\)", raw_line):
                cur_table = None
                continue
            s = raw_line.strip().rstrip(",")
            if not s or s.startswith("--"):
                continue
            su = s.upper()
            if su.startswith("PRIMARY KEY"):
                cols = tuple(c.strip() for c in re.search(r"\(([^)]+)\)", s).group(1).replace("`", "").split(","))
                tables[cur_table]["pk"] = cols
                continue
            if re.match(r"^UNIQUE(\s+KEY|\s*\()", su):
                cols = tuple(c.strip() for c in re.search(r"\(([^)]+)\)", s).group(1).replace("`", "").split(","))
                tables[cur_table]["uniques"].append(cols)
                continue
            if re.match(r"^KEY\s+", su):
                m_key = re.match(r"^KEY\s+`?([A-Za-z0-9_]+)`?\s*\(([^)]+)\)", s, re.IGNORECASE)
                assert m_key, f"Could not parse KEY in {sql_path}: {s}"
                idx_name = m_key.group(1)
                cols = tuple(c.strip() for c in m_key.group(2).replace("`", "").split(","))
                tables[cur_table]["index_names"].append(idx_name)
                tables[cur_table]["indexes"].append(cols)
                continue

            s_nocomment = re.sub(r"\s+COMMENT\s+'[^']*'", "", s)
            m_col = re.match(r"^`?([A-Za-z0-9_]+)`?\s+(.+)$", s_nocomment)
            assert m_col, f"Could not parse column in {sql_path}: {s}"
            col_name = m_col.group(1)
            col_def = re.sub(r"\s+", " ", m_col.group(2)).strip().upper()
            tables[cur_table]["cols"][col_name] = col_def
            tables[cur_table]["col_order"].append(col_name)
            continue

        m_idx = re.match(
            r"^\s*CREATE\s+INDEX\s+([A-Za-z0-9_]+)\s+ON\s+([A-Za-z0-9_]+)\s*\(([^)]+)\)",
            raw_line,
            re.IGNORECASE,
        )
        if m_idx:
            idx_name, tbl_name, cols_raw = m_idx.groups()
            cols = tuple(c.strip() for c in cols_raw.split(","))
            tables[tbl_name]["index_names"].append(idx_name)
            tables[tbl_name]["indexes"].append(cols)

    return tables


def _read_smoke_test_expected_tables() -> list[str]:
    src = (ROOT_DIR / "scripts" / "smoke_test_structured2graph.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "EXPECTED_TABLES":
                    return ast.literal_eval(node.value)
    raise AssertionError("EXPECTED_TABLES not found in scripts/smoke_test_structured2graph.py")


class TestScriptsAlignedWithProdDDL(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.prod = _parse_ddl_details(ROOT_DIR / "config" / "mysql_ddl.sql")
        cls.init_mysql = _parse_ddl_details(ROOT_DIR / "scripts" / "init_mysql.sql")
        cls.init_pg = _parse_ddl_details(ROOT_DIR / "scripts" / "init_pg.sql")

    def test_table_sets_match_prod_ddl(self) -> None:
        prod_tables = set(self.prod.keys())
        self.assertEqual(set(self.init_mysql.keys()), prod_tables)
        self.assertEqual(set(self.init_pg.keys()), prod_tables)
        self.assertEqual(set(seed.TABLES), prod_tables)
        self.assertEqual(set(_read_smoke_test_expected_tables()), prod_tables)

    def test_init_mysql_matches_prod_ddl_columns_types_and_indexes(self) -> None:
        for table, prod_spec in self.prod.items():
            my_spec = self.init_mysql[table]
            self.assertEqual(my_spec["col_order"], prod_spec["col_order"], f"Column order mismatch in {table}")
            for col in prod_spec["col_order"]:
                self.assertEqual(
                    my_spec["cols"][col],
                    prod_spec["cols"][col],
                    f"MySQL column definition mismatch in {table}.{col}",
                )
            self.assertEqual(my_spec["pk"], prod_spec["pk"], f"PK mismatch in {table}")
            self.assertEqual(my_spec["uniques"], prod_spec["uniques"], f"Unique keys mismatch in {table}")
            self.assertEqual(my_spec["indexes"], prod_spec["indexes"], f"Indexes mismatch in {table}")
            self.assertEqual(my_spec["index_names"], prod_spec["index_names"], f"Index names mismatch in {table}")

    def test_init_pg_matches_prod_ddl_columns_types_and_indexes(self) -> None:
        seen_pg_index_names: set[str] = set()
        for table, prod_spec in self.prod.items():
            pg_spec = self.init_pg[table]
            self.assertEqual(pg_spec["col_order"], prod_spec["col_order"], f"PG column order mismatch in {table}")
            for col in prod_spec["col_order"]:
                expected = prod_spec["cols"][col]
                if expected == "BIGINT(20) UNSIGNED NOT NULL AUTO_INCREMENT":
                    expected = "BIGSERIAL NOT NULL"
                else:
                    expected = expected.replace("DECIMAL(", "NUMERIC(").replace(
                        "DATETIME DEFAULT CURRENT_TIMESTAMP",
                        "TIMESTAMP DEFAULT CURRENT_TIMESTAMP",
                    )
                self.assertEqual(
                    pg_spec["cols"][col],
                    expected,
                    f"PG column definition mismatch in {table}.{col}",
                )
            self.assertEqual(pg_spec["pk"], prod_spec["pk"], f"PG PK mismatch in {table}")
            self.assertEqual(pg_spec["uniques"], prod_spec["uniques"], f"PG unique keys mismatch in {table}")
            self.assertEqual(pg_spec["indexes"], prod_spec["indexes"], f"PG indexes mismatch in {table}")
            for idx_name in pg_spec["index_names"]:
                self.assertNotIn(idx_name, seen_pg_index_names, f"Duplicate PG index name: {idx_name}")
                seen_pg_index_names.add(idx_name)

    def test_seed_validates_directly_against_prod_mysql_ddl(self) -> None:
        dataset = seed.build_seed_data()
        for table, cols, rows in dataset:
            prod_spec = self.prod[table]
            for col in cols:
                self.assertIn(col, prod_spec["cols"], f"Seed references non-existent {table}.{col}")
            for row_idx, row in enumerate(rows):
                self.assertEqual(len(row), len(cols))
                for col, val in zip(cols, row):
                    col_def = prod_spec["cols"][col]
                    if "NOT NULL" in col_def:
                        self.assertIsNotNone(val, f"{table} row {row_idx} {col} is NOT NULL")
                    if val is None:
                        continue
                    m_var = re.match(r"^VARCHAR\((\d+)\)", col_def)
                    if m_var:
                        max_len = int(m_var.group(1))
                        self.assertIsInstance(val, str, f"{table}.{col} must be str for {col_def}")
                        self.assertLessEqual(len(val), max_len, f"{table}.{col} exceeds {col_def}: {val!r}")
                    m_dec = re.match(r"^DECIMAL\((\d+),(\d+)\)", col_def)
                    if m_dec:
                        self.assertEqual(type(val).__name__, "Decimal", f"{table}.{col} must be Decimal")

    def test_init_pg_tables_and_indexes_execute_in_sqlite(self) -> None:
        pg_sql = (ROOT_DIR / "scripts" / "init_pg.sql").read_text(encoding="utf-8")
        conn = sqlite3.connect(":memory:")
        try:
            in_create = False
            buf: list[str] = []
            for line in pg_sql.splitlines():
                s = line.strip()
                if s.startswith("CREATE TABLE"):
                    in_create = True
                    buf = [line]
                elif in_create:
                    if "BIGSERIAL NOT NULL" in line:
                        line = line.replace("BIGSERIAL NOT NULL", "INTEGER NOT NULL")
                    buf.append(line)
                    if s.startswith(")"):
                        conn.execute("\n".join(buf))
                        in_create = False
                        buf = []
                elif s.upper().startswith("CREATE INDEX"):
                    conn.execute(line)
            conn.commit()
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
