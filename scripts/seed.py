#!/usr/bin/env python3
"""Seed PostgreSQL or MySQL with sample anti-fraud ontology data matching config/antifraud_graph.yaml."""

from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
import os
from pathlib import Path
import re
import sys
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

TABLES = [
    "af_transaction",
    "af_measure",
    "af_device",
    "af_account",
    "af_application",
    "af_subject",
    "af_case",
    "af_control_measure",
    "af_inquiry_transaction",
]

# Column datatype specs matching scripts/init_pg.sql and scripts/init_mysql.sql:
# (kind, limit, nullable), where limit is max length for varchar or (precision, scale) for numeric.
COLUMN_SPECS: dict[str, dict[str, tuple[str, Any, bool]]] = {
    "af_control_measure": {
        "unique_id": ("varchar", 64, False),
        "application_id": ("varchar", 64, True),
        "account": ("varchar", 64, True),
        "card_number": ("varchar", 64, True),
        "case_number": ("varchar", 64, True),
        "case_type": ("varchar", 16, True),
        "holder_name": ("varchar", 255, True),
        "credential_number": ("varchar", 64, True),
        "bank_id": ("varchar", 32, True),
        "bank_name": ("varchar", 128, True),
        "applied_balance": ("varchar", 24, True),
        "ymd": ("varchar", 8, True),
    },
    "af_inquiry_transaction": {
        "unique_id": ("varchar", 64, False),
        "organization_id": ("varchar", 12, True),
        "organization_name": ("varchar", 128, True),
        "send_date": ("varchar", 20, True),
        "measure_account_number": ("varchar", 64, True),
        "measure_card_number": ("varchar", 64, True),
        "transaction_serial": ("varchar", 64, True),
        "transaction_date": ("varchar", 20, True),
        "transaction_time": ("varchar", 20, True),
        "transaction_amount": ("varchar", 24, True),
        "transaction_status": ("varchar", 8, True),
        "transfer_type": ("varchar", 16, True),
        "trans_currency": ("varchar", 8, True),
        "opponent_account_number": ("varchar", 64, True),
        "opponent_name": ("varchar", 128, True),
        "ymd": ("varchar", 8, True),
    },
    "af_case": {
        "id": ("varchar", 128, False),
        "source_table": ("varchar", 64, False),
        "source_unique_id": ("varchar", 64, False),
        "case_number": ("varchar", 255, True),
        "case_type": ("varchar", 64, True),
        "record_id": ("varchar", 64, True),
        "partition_date": ("varchar", 32, True),
    },
    "af_subject": {
        "id": ("varchar", 128, False),
        "source_table": ("varchar", 64, False),
        "source_unique_id": ("varchar", 64, False),
        "subject_class": ("varchar", 64, True),
        "subject_role": ("varchar", 32, True),
        "party_type": ("varchar", 64, True),
        "person_name": ("varchar", 255, True),
        "telephone_number": ("varchar", 255, True),
        "credential_type": ("varchar", 64, True),
        "credential_number": ("varchar", 255, True),
        "organization_name": ("varchar", 255, True),
        "record_id": ("varchar", 64, True),
        "partition_date": ("varchar", 32, True),
    },
    "af_application": {
        "id": ("varchar", 128, False),
        "source_table": ("varchar", 64, False),
        "source_unique_id": ("varchar", 64, False),
        "application_class": ("varchar", 64, True),
        "application_parent_class": ("varchar", 64, True),
        "account_id": ("varchar", 128, True),
        "subject_id": ("varchar", 128, True),
        "case_id": ("varchar", 128, True),
        "original_application_ref": ("varchar", 128, True),
        "application_no": ("varchar", 64, True),
        "application_time": ("varchar", 32, True),
        "audit_time": ("varchar", 32, True),
        "application_org_id": ("varchar", 64, True),
        "application_org_name": ("varchar", 255, True),
        "application_type": ("varchar", 64, True),
        "emergency_level": ("varchar", 64, True),
        "batch_no": ("varchar", 64, True),
        "record_id": ("varchar", 64, True),
        "partition_date": ("varchar", 32, True),
    },
    "af_account": {
        "id": ("varchar", 128, False),
        "source_table": ("varchar", 64, False),
        "source_unique_id": ("varchar", 64, False),
        "account_class": ("varchar", 64, True),
        "account_parent_class": ("varchar", 64, True),
        "account_role": ("varchar", 32, True),
        "application_id": ("varchar", 128, True),
        "subject_id": ("varchar", 128, True),
        "account_number": ("varchar", 255, True),
        "account_name": ("varchar", 255, True),
        "account_type": ("varchar", 64, True),
        "account_status": ("varchar", 64, True),
        "account_currency": ("varchar", 64, True),
        "card_number": ("varchar", 255, True),
        "issuer_bank_id": ("varchar", 64, True),
        "issuer_bank_name": ("varchar", 255, True),
        "record_id": ("varchar", 64, True),
        "partition_date": ("varchar", 32, True),
    },
    "af_device": {
        "id": ("varchar", 128, False),
        "source_table": ("varchar", 64, False),
        "source_unique_id": ("varchar", 64, False),
        "device_class": ("varchar", 64, True),
        "device_tags": ("varchar", 128, True),
        "application_id": ("varchar", 128, True),
        "device_id": ("varchar", 64, True),
        "device_type": ("varchar", 64, True),
        "device_mac": ("varchar", 255, True),
        "device_imei": ("varchar", 255, True),
        "terminal_number": ("varchar", 255, True),
        "device_ip": ("varchar", 255, True),
        "record_id": ("varchar", 64, True),
        "partition_date": ("varchar", 32, True),
    },
    "af_measure": {
        "id": ("varchar", 128, False),
        "source_table": ("varchar", 64, False),
        "source_unique_id": ("varchar", 64, False),
        "measure_class": ("varchar", 64, True),
        "measure_parent_class": ("varchar", 64, True),
        "application_id": ("varchar", 128, True),
        "account_id": ("varchar", 128, True),
        "subject_id": ("varchar", 128, True),
        "measure_type": ("varchar", 64, True),
        "measure_account_number": ("varchar", 255, True),
        "measure_card_number": ("varchar", 255, True),
        "measure_currency": ("varchar", 64, True),
        "measure_balance": ("numeric", (20, 2), True),
        "measure_start_time": ("varchar", 32, True),
        "measure_end_time": ("varchar", 32, True),
        "measure_dept_name": ("varchar", 255, True),
        "record_id": ("varchar", 64, True),
        "partition_date": ("varchar", 32, True),
    },
    "af_transaction": {
        "id": ("varchar", 128, False),
        "source_table": ("varchar", 64, False),
        "source_unique_id": ("varchar", 64, False),
        "record_class": ("varchar", 64, True),
        "record_parent_class": ("varchar", 64, True),
        "application_id": ("varchar", 128, True),
        "from_account_id": ("varchar", 128, True),
        "to_account_id": ("varchar", 128, True),
        "counterparty_account_id": ("varchar", 128, True),
        "device_id": ("varchar", 128, True),
        "transaction_serial": ("varchar", 64, True),
        "transaction_date": ("varchar", 32, True),
        "transaction_time": ("varchar", 32, True),
        "transaction_amount": ("numeric", (20, 2), True),
        "transfer_amount": ("numeric", (20, 2), True),
        "transaction_status": ("varchar", 64, True),
        "transaction_type": ("varchar", 64, True),
        "trans_currency": ("varchar", 64, True),
        "transaction_ip": ("varchar", 255, True),
        "record_id": ("varchar", 64, True),
        "partition_date": ("varchar", 32, True),
    },
}

UNIQUE_CONSTRAINTS: dict[str, list[tuple[str, ...]]] = {
    "af_control_measure": [("unique_id",)],
    "af_inquiry_transaction": [("unique_id",)],
    "af_case": [("id",), ("case_number",)],
    "af_subject": [("id",), ("source_table", "source_unique_id", "subject_role")],
    "af_application": [("id",), ("source_table", "source_unique_id")],
    "af_account": [("id",), ("source_table", "source_unique_id", "account_role")],
    "af_device": [("id",), ("source_table", "source_unique_id")],
    "af_measure": [("id",), ("source_table", "source_unique_id")],
    "af_transaction": [("id",), ("source_table", "source_unique_id")],
}

FOREIGN_KEY_CHECKS: list[tuple[str, str, str, str]] = [
    ("af_application", "account_id", "af_account", "id"),
    ("af_application", "subject_id", "af_subject", "id"),
    ("af_application", "case_id", "af_case", "id"),
    ("af_application", "original_application_ref", "af_application", "id"),
    ("af_account", "application_id", "af_application", "id"),
    ("af_account", "subject_id", "af_subject", "id"),
    ("af_device", "application_id", "af_application", "id"),
    ("af_measure", "application_id", "af_application", "id"),
    ("af_measure", "account_id", "af_account", "id"),
    ("af_measure", "subject_id", "af_subject", "id"),
    ("af_transaction", "application_id", "af_application", "id"),
    ("af_transaction", "from_account_id", "af_account", "id"),
    ("af_transaction", "to_account_id", "af_account", "id"),
    ("af_transaction", "counterparty_account_id", "af_account", "id"),
    ("af_transaction", "device_id", "af_device", "id"),
]


@dataclass(frozen=True)
class _FallbackSettings:
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    db_name: str = "antifraud"
    postgres_user: str = "antifraud"
    postgres_password: str = "antifraud"


def _load_settings() -> Any:
    """Load app settings, falling back to .env/env defaults if pydantic_settings is absent."""
    try:
        from app.config import settings

        return settings
    except ImportError:
        try:
            from dotenv import load_dotenv

            load_dotenv(ROOT_DIR / ".env")
        except ImportError:
            pass
        return _FallbackSettings(
            postgres_host=os.getenv("POSTGRES_HOST", "localhost"),
            postgres_port=int(os.getenv("POSTGRES_PORT", "5432")),
            db_name=os.getenv("POSTGRES_DB") or os.getenv("POSTGRES_DATABASE") or "antifraud",
            postgres_user=os.getenv("POSTGRES_USER", "antifraud"),
            postgres_password=os.getenv("POSTGRES_PASSWORD", "antifraud"),
        )


def _validate_ident(name: str, kind: str = "identifier") -> str:
    if not isinstance(name, str) or not _IDENT_RE.match(name):
        raise ValueError(f"Invalid SQL {kind}: {name!r}")
    return name


def _normalize_engine(raw: str) -> str:
    val = raw.strip().lower()
    if val in ("pg", "postgres", "postgresql"):
        return "pg"
    if val in ("mysql", "innodb"):
        return "mysql"
    raise ValueError(f"Unsupported database engine: {raw!r} (expected 'pg' or 'mysql')")


def _connect(engine: str):
    settings = _load_settings()
    if engine == "pg":
        pg_kwargs = {
            "host": os.getenv("POSTGRES_HOST", settings.postgres_host),
            "port": int(os.getenv("POSTGRES_PORT", settings.postgres_port)),
            "dbname": os.getenv("POSTGRES_DB") or os.getenv("POSTGRES_DATABASE") or settings.db_name,
            "user": os.getenv("POSTGRES_USER", settings.postgres_user),
            "password": os.getenv("POSTGRES_PASSWORD", settings.postgres_password),
        }
        try:
            import psycopg2

            conn = psycopg2.connect(**pg_kwargs)
        except ImportError:
            import psycopg

            conn = psycopg.connect(**pg_kwargs)
        conn.autocommit = False
        return conn

    host = os.getenv("MYSQL_HOST", "localhost")
    port = int(os.getenv("MYSQL_PORT", "3306"))
    database = os.getenv("MYSQL_DB") or os.getenv("MYSQL_DATABASE") or "antifraud"
    user = os.getenv("MYSQL_USER", "antifraud")
    password = os.getenv("MYSQL_PASSWORD", "antifraud")
    try:
        import pymysql

        return pymysql.connect(
            host=host,
            port=port,
            database=database,
            user=user,
            password=password,
            charset="utf8mb4",
            autocommit=False,
        )
    except ImportError:
        import mysql.connector

        conn = mysql.connector.connect(
            host=host,
            port=port,
            database=database,
            user=user,
            password=password,
        )
        conn.autocommit = False
        return conn


def build_seed_data() -> list[tuple[str, list[str], list[tuple[Any, ...]]]]:
    """Build deterministic sample rows aligned with the PG/MySQL DDL and graph config."""
    return [
        # 0. Raw source tables (af_control_measure, af_inquiry_transaction)
        (
            "af_control_measure",
            [
                "unique_id", "application_id", "account", "card_number", "case_number",
                "case_type", "holder_name", "credential_number", "bank_id", "bank_name",
                "applied_balance", "ymd",
            ],
            [
                ("cm-1", "APP-2026-0001", "6222021001000101", "6222021001000101", "CASE-2026-001", "TELECOM_FRAUD", "Zhang Wei", "110101199001010011", "ICBC", "Industrial and Commercial Bank of China", "500000.00", "20261120"),
                ("cm-2", "APP-2026-0002", "6217001001000103", "6217001001000103", "CASE-2026-002", "MONEY_LAUNDERING", "Wang Lei", "110101198803030033", "CCB", "China Construction Bank", "120000.00", "20261120"),
            ],
        ),
        (
            "af_inquiry_transaction",
            [
                "unique_id", "organization_id", "organization_name", "send_date",
                "measure_account_number", "measure_card_number", "transaction_serial",
                "transaction_date", "transaction_time", "transaction_amount",
                "transaction_status", "transfer_type", "trans_currency",
                "opponent_account_number", "opponent_name", "ymd",
            ],
            [
                ("t-1", "ORG-01", "Beijing PSB", "2026-11-20", "6222021001000101", "6222021001000101", "TXN-20261120-001", "2026-11-20", "08:00:00", "250000.00", "FLAGGED", "WIRE", "CNY", "6228481001000102", "Li Na", "20261120"),
                ("t-2", "ORG-01", "Beijing PSB", "2026-11-20", "6228481001000102", "6228481001000102", "TXN-20261120-002", "2026-11-20", "08:05:00", "248000.00", "FLAGGED", "WIRE", "CNY", "6217001001000103", "Wang Lei", "20261120"),
                ("t-3", "ORG-01", "Beijing PSB", "2026-11-20", "6217001001000103", "6217001001000103", "TXN-20261120-003", "2026-11-20", "08:12:00", "245000.00", "FLAGGED", "WIRE", "CNY", "6222021001000101", "Zhang Wei", "20261120"),
                ("t-4", "ORG-01", "Beijing PSB", "2026-11-20", "6217001001000103", "6217001001000103", "TXN-20261120-004", "2026-11-20", "08:20:00", "120000.00", "SUCCESS", "TRANSFER", "CNY", "6225881001000104", "Zhang Wei Savings", "20261120"),
            ],
        ),
        # 1. Cases
        (
            "af_case",
            ["id", "source_table", "source_unique_id", "case_number", "case_type", "record_id", "partition_date"],
            [
                ("case:C-2026-001", "af_control_measure", "cm-1", "CASE-2026-001", "TELECOM_FRAUD", "rec-1", "2026-11-20"),
                ("case:C-2026-002", "af_control_measure", "cm-2", "CASE-2026-002", "MONEY_LAUNDERING", "rec-2", "2026-11-20"),
            ],
        ),
        # 2. Subjects
        (
            "af_subject",
            [
                "id", "source_table", "source_unique_id", "subject_class", "subject_role",
                "party_type", "person_name", "telephone_number", "credential_type",
                "credential_number", "organization_name", "record_id", "partition_date",
            ],
            [
                ("subj:1", "af_control_measure", "s-1", "NaturalPerson", "HOLDER", "INDIVIDUAL", "Zhang Wei", "13800000001", "ID_CARD", "110101199001010011", None, "rec-1", "2026-11-20"),
                ("subj:2", "af_control_measure", "s-2", "NaturalPerson", "HOLDER", "INDIVIDUAL", "Li Na", "13800000002", "ID_CARD", "110101199202020022", None, "rec-1", "2026-11-20"),
                ("subj:3", "af_control_measure", "s-3", "NaturalPerson", "HOLDER", "INDIVIDUAL", "Wang Lei", "13800000003", "ID_CARD", "110101198803030033", None, "rec-2", "2026-11-20"),
                ("subj:4", "af_inquiry_transaction", "s-4", "Investigator", "INVESTIGATOR", "ORG", "Officer Chen", "010-88880001", "POLICE_ID", "POL-10086", "Beijing Public Security Bureau", "rec-2", "2026-11-20"),
            ],
        ),
        # 3. Applications
        (
            "af_application",
            [
                "id", "source_table", "source_unique_id", "application_class", "application_parent_class",
                "account_id", "subject_id", "case_id", "original_application_ref",
                "application_no", "application_time", "audit_time", "application_org_id",
                "application_org_name", "application_type", "emergency_level", "batch_no",
                "record_id", "partition_date",
            ],
            [
                ("app:1", "af_control_measure", "a-1", "FreezeApplication", "ControlApplication", "acct:101", "subj:4", "case:C-2026-001", None, "APP-2026-0001", "2026-11-20 08:30:00", "2026-11-20 08:35:00", "ORG-01", "Beijing PSB", "FREEZE", "HIGH", "BATCH-01", "rec-1", "2026-11-20"),
                ("app:2", "af_inquiry_transaction", "a-2", "InquiryApplication", "QueryApplication", "acct:103", "subj:4", "case:C-2026-002", "app:1", "APP-2026-0002", "2026-11-20 09:00:00", "2026-11-20 09:05:00", "ORG-01", "Beijing PSB", "INQUIRY", "NORMAL", "BATCH-02", "rec-2", "2026-11-20"),
            ],
        ),
        # 4. Accounts
        (
            "af_account",
            [
                "id", "source_table", "source_unique_id", "account_class", "account_parent_class",
                "account_role", "application_id", "subject_id", "account_number", "account_name",
                "account_type", "account_status", "account_currency", "card_number",
                "issuer_bank_id", "issuer_bank_name", "record_id", "partition_date",
            ],
            [
                ("acct:101", "af_control_measure", "ac-101", "BankAccount", "Account", "PRIMARY", "app:1", "subj:1", "6222021001000101", "Zhang Wei", "DEBIT", "FROZEN", "CNY", "6222021001000101", "ICBC", "Industrial and Commercial Bank of China", "rec-1", "2026-11-20"),
                ("acct:102", "af_inquiry_transaction", "ac-102", "BankAccount", "Account", "COUNTERPARTY", "app:1", "subj:2", "6228481001000102", "Li Na", "DEBIT", "ACTIVE", "CNY", "6228481001000102", "ABC", "Agricultural Bank of China", "rec-1", "2026-11-20"),
                ("acct:103", "af_inquiry_transaction", "ac-103", "BankAccount", "Account", "COUNTERPARTY", "app:2", "subj:3", "6217001001000103", "Wang Lei", "DEBIT", "ACTIVE", "CNY", "6217001001000103", "CCB", "China Construction Bank", "rec-2", "2026-11-20"),
                ("acct:104", "af_inquiry_transaction", "ac-104", "BankAccount", "Account", "TO", "app:2", "subj:1", "6225881001000104", "Zhang Wei Savings", "SAVINGS", "ACTIVE", "CNY", "6225881001000104", "CMB", "China Merchants Bank", "rec-2", "2026-11-20"),
            ],
        ),
        # 5. Devices
        (
            "af_device",
            [
                "id", "source_table", "source_unique_id", "device_class", "device_tags",
                "application_id", "device_id", "device_type", "device_mac", "device_imei",
                "terminal_number", "device_ip", "record_id", "partition_date",
            ],
            [
                ("dev:1", "af_inquiry_transaction", "d-1", "MobileDevice", "HIGH_RISK,EMULATOR", "app:1", "DEV-9001", "MOBILE", "00:11:22:33:44:55", "860123456789012", "TERM-01", "203.0.113.10", "rec-1", "2026-11-20"),
                ("dev:2", "af_inquiry_transaction", "d-2", "POSTerminal", "MERCHANT", "app:2", "DEV-9002", "POS", "66:77:88:99:AA:BB", None, "POS-8821", "198.51.100.22", "rec-2", "2026-11-20"),
            ],
        ),
        # 6. Measures
        (
            "af_measure",
            [
                "id", "source_table", "source_unique_id", "measure_class", "measure_parent_class",
                "application_id", "account_id", "subject_id", "measure_type",
                "measure_account_number", "measure_card_number", "measure_currency",
                "measure_balance", "measure_start_time", "measure_end_time",
                "measure_dept_name", "record_id", "partition_date",
            ],
            [
                ("meas:1", "af_inquiry_transaction", "m-1", "FreezeMeasure", "ControlMeasure", "app:1", "acct:101", "subj:4", "FULL_FREEZE", "6222021001000101", "6222021001000101", "CNY", Decimal("500000.00"), "2026-11-20 08:40:00", "2027-05-20 08:40:00", "Beijing PSB Anti-Fraud", "rec-1", "2026-11-20"),
                ("meas:2", "af_inquiry_transaction", "m-2", "StopPaymentMeasure", "ControlMeasure", "app:2", "acct:103", "subj:4", "STOP_PAYMENT", "6217001001000103", "6217001001000103", "CNY", Decimal("120000.00"), "2026-11-20 09:10:00", "2026-11-22 09:10:00", "Beijing PSB Anti-Fraud", "rec-2", "2026-11-20"),
            ],
        ),
        # 7. Transactions (includes a 3-hop cycle: 101 -> 102 -> 103 -> 101, plus fan-out to 104)
        (
            "af_transaction",
            [
                "id", "source_table", "source_unique_id", "record_class", "record_parent_class",
                "application_id", "from_account_id", "to_account_id", "counterparty_account_id",
                "device_id", "transaction_serial", "transaction_date", "transaction_time",
                "transaction_amount", "transfer_amount", "transaction_status", "transaction_type",
                "trans_currency", "transaction_ip", "record_id", "partition_date",
            ],
            [
                ("tx:1", "af_inquiry_transaction", "t-1", "TransferRecord", "Transaction", "app:1", "acct:101", "acct:102", "acct:102", "dev:1", "TXN-20261120-001", "2026-11-20", "08:00:00", Decimal("250000.00"), Decimal("250000.00"), "FLAGGED", "WIRE", "CNY", "203.0.113.10", "rec-1", "2026-11-20"),
                ("tx:2", "af_inquiry_transaction", "t-2", "TransferRecord", "Transaction", "app:1", "acct:102", "acct:103", "acct:103", "dev:1", "TXN-20261120-002", "2026-11-20", "08:05:00", Decimal("248000.00"), Decimal("248000.00"), "FLAGGED", "WIRE", "CNY", "203.0.113.10", "rec-1", "2026-11-20"),
                ("tx:3", "af_inquiry_transaction", "t-3", "TransferRecord", "Transaction", "app:2", "acct:103", "acct:101", "acct:101", "dev:2", "TXN-20261120-003", "2026-11-20", "08:12:00", Decimal("245000.00"), Decimal("245000.00"), "FLAGGED", "WIRE", "CNY", "198.51.100.22", "rec-2", "2026-11-20"),
                ("tx:4", "af_inquiry_transaction", "t-4", "TransferRecord", "Transaction", "app:2", "acct:103", "acct:104", "acct:104", "dev:2", "TXN-20261120-004", "2026-11-20", "08:20:00", Decimal("120000.00"), Decimal("120000.00"), "SUCCESS", "TRANSFER", "CNY", "198.51.100.22", "rec-2", "2026-11-20"),
            ],
        ),
    ]


def _validate_value(table: str, col: str, val: Any, spec: tuple[str, Any, bool]) -> None:
    kind, limit, nullable = spec
    if val is None:
        if not nullable:
            raise ValueError(f"{table}.{col} is NOT NULL but received None")
        return

    if kind == "varchar":
        if not isinstance(val, str):
            raise TypeError(
                f"{table}.{col} expects str for VARCHAR({limit}), got {type(val).__name__}: {val!r}"
            )
        if len(val) > limit:
            raise ValueError(
                f"{table}.{col} exceeds VARCHAR({limit}): len={len(val)} ({val!r})"
            )
    elif kind == "numeric":
        precision, scale = limit
        if not isinstance(val, Decimal):
            raise TypeError(
                f"{table}.{col} expects Decimal for NUMERIC({precision},{scale}), "
                f"got {type(val).__name__}: {val!r}"
            )
        if not val.is_finite():
            raise ValueError(f"{table}.{col} must be a finite Decimal, got {val!r}")
        tup = val.as_tuple()
        exp = -tup.exponent if isinstance(tup.exponent, int) and tup.exponent < 0 else 0
        if exp > scale:
            raise ValueError(
                f"{table}.{col} scale {exp} exceeds NUMERIC({precision},{scale}): {val!r}"
            )
        if len(tup.digits) - exp > precision - scale:
            raise ValueError(
                f"{table}.{col} integer digits exceed NUMERIC({precision},{scale}): {val!r}"
            )
    else:
        raise ValueError(f"Unsupported column spec kind {kind!r} for {table}.{col}")


def validate_seed_data(dataset: list[tuple[str, list[str], list[tuple[Any, ...]]]]) -> None:
    """Verify datatypes, string lengths, unique constraints, and cross-table references."""
    rows_by_table: dict[str, list[dict[str, Any]]] = {}

    for table, columns, rows in dataset:
        if table not in COLUMN_SPECS:
            raise ValueError(f"Unknown table in seed dataset: {table!r}")
        if not rows:
            raise ValueError(f"Seed dataset for {table} has no rows")

        table_specs = COLUMN_SPECS[table]
        if len(set(columns)) != len(columns):
            raise ValueError(f"Duplicate column names in {table}: {columns}")

        for col in columns:
            if col not in table_specs:
                raise ValueError(f"Column {table}.{col} is not defined in schema")

        for col, (_, _, nullable) in table_specs.items():
            if not nullable and col not in columns:
                raise ValueError(f"Required NOT NULL column {table}.{col} missing from insert")

        parsed_rows: list[dict[str, Any]] = []
        for idx, row in enumerate(rows):
            if len(row) != len(columns):
                raise ValueError(
                    f"{table} row {idx} has {len(row)} values, expected {len(columns)}"
                )
            row_dict = dict(zip(columns, row))
            for col, val in row_dict.items():
                _validate_value(table, col, val, table_specs[col])
            parsed_rows.append(row_dict)

        for uniq_cols in UNIQUE_CONSTRAINTS.get(table, []):
            seen: set[tuple[Any, ...]] = set()
            for row_dict in parsed_rows:
                key = tuple(row_dict.get(c) for c in uniq_cols)
                if any(v is None for v in key):
                    continue
                if key in seen:
                    raise ValueError(f"Duplicate unique key {uniq_cols}={key!r} in {table}")
                seen.add(key)

        rows_by_table[table] = parsed_rows

    for src_table, src_col, dst_table, dst_col in FOREIGN_KEY_CHECKS:
        valid_targets = {
            r[dst_col] for r in rows_by_table.get(dst_table, []) if r.get(dst_col) is not None
        }
        for row_dict in rows_by_table.get(src_table, []):
            val = row_dict.get(src_col)
            if val is not None and val not in valid_targets:
                raise ValueError(
                    f"Broken reference {src_table}.{src_col}={val!r} -> {dst_table}.{dst_col}"
                )


def _truncate_tables(cur: Any, engine: str) -> None:
    validated_tables = [_validate_ident(t, "table") for t in TABLES]
    if engine == "pg":
        cur.execute(f"TRUNCATE TABLE {', '.join(validated_tables)} RESTART IDENTITY CASCADE;")
        return
    cur.execute("SET FOREIGN_KEY_CHECKS = 0;")
    try:
        for table in validated_tables:
            cur.execute(f"TRUNCATE TABLE {table};")
    finally:
        cur.execute("SET FOREIGN_KEY_CHECKS = 1;")


def _insert_rows(cur: Any, table: str, columns: list[str], rows: list[tuple[Any, ...]]) -> None:
    if not rows:
        return
    if table not in TABLES:
        raise ValueError(f"Unexpected table name: {table!r}")
    _validate_ident(table, "table")
    validated_cols = [_validate_ident(col, "column") for col in columns]
    for idx, row in enumerate(rows):
        if len(row) != len(validated_cols):
            raise ValueError(
                f"{table} row {idx} length ({len(row)}) != columns length ({len(validated_cols)})"
            )
    cols_sql = ", ".join(validated_cols)
    placeholders = ", ".join(["%s"] * len(validated_cols))
    cur.executemany(f"INSERT INTO {table} ({cols_sql}) VALUES ({placeholders})", rows)


def seed_database(engine: str, dry_run: bool = False) -> dict[str, int]:
    """Validate sample data and (unless dry_run) load it into the target database."""
    dataset = build_seed_data()
    validate_seed_data(dataset)
    counts = {table: len(rows) for table, _, rows in dataset}
    if dry_run:
        return counts

    conn = _connect(engine)
    try:
        with closing(conn.cursor()) as cur:
            _truncate_tables(cur, engine)
            for table, columns, rows in dataset:
                _insert_rows(cur, table, columns, rows)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description="Seed anti-fraud ontology tables.")
    parser.add_argument(
        "--engine",
        default=os.getenv("SOURCE_DB_TYPE", "pg"),
        help="Database engine: 'pg' (default) or 'mysql'.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate sample data against schema definitions without connecting to a database.",
    )
    args = parser.parse_args()
    engine = _normalize_engine(args.engine)
    counts = seed_database(engine, dry_run=args.dry_run)
    mode = "Validated" if args.dry_run else "Seeded"
    total = sum(counts.values())
    print(f"{mode} anti-fraud ontology tables successfully ({engine}, {total} rows across {len(counts)} tables).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
