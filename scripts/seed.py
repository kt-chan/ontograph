#!/usr/bin/env python3
"""Seed PostgreSQL or MySQL with sample anti-fraud ontology data.

Prototype dataset:
  - 20 Persons (account holders)
  - 30 Devices
  - 100 BankAccounts (100-199; 10 suspicious + 90 clean)
  - 120 Contracts (applications)
  - 1000 Transactions
  - 5 CourtCases, 10 Sanctions, 10 raw control measures, 30 raw inquiry rows

Suspicious typologies (all 2026-11-20, status=FLAGGED) on accounts 100-109:
  - Ring      6 tx   100->101->102->100 (x2 cycles), shared device 1
  - Smurfing 12 tx   104/105/107->103, shared device 4, amounts 45k-49.99k
  - Layering  4 tx   100->104->106->108->103, shared device 7
  - Fan-in    8 tx   100..107->109, shared device 10
  - Fan-out   8 tx   108->100..107, shared device 10
"""

from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
import hashlib
import os
from pathlib import Path
import random
import re
import sys
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SEED_CONSTANT = "antifraud-prototype-v4"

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

# ---------------------------------------------------------------------------
# Schema specs (unchanged from original)
# ---------------------------------------------------------------------------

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
            db_name=os.getenv("POSTGRES_DB")
            or os.getenv("POSTGRES_DATABASE")
            or "antifraud",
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
            "dbname": os.getenv("POSTGRES_DB")
            or os.getenv("POSTGRES_DATABASE")
            or settings.db_name,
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


# ---------------------------------------------------------------------------
# Entity ID spaces
# ---------------------------------------------------------------------------

_ACCOUNT_IDS = [str(i) for i in range(100, 200)]  # 100 accounts: 100-199
_SUSPICIOUS_ACCOUNTS = _ACCOUNT_IDS[:10]  # 100-109
_CLEAN_ACCOUNTS = _ACCOUNT_IDS[10:]  # 110-199 (90)
_PERSON_IDS = [str(i) for i in range(1, 21)]  # 20 persons: 1-20
_DEVICE_IDS = [str(i) for i in range(1, 31)]  # 30 devices: 1-30


def _acct_holder_id(acct_id: str) -> str:
    """Deterministic holder: account -> person (round-robin, 20 persons)."""
    return str(((int(acct_id) - 100) % 20) + 1)


# ---------------------------------------------------------------------------
# Persons
# ---------------------------------------------------------------------------

_PERSON_DATA: list[tuple[str, str, str]] = [
    ("Zhang Wei", "110101199001010011", "13800000001"),
    ("Li Na", "110101199202020022", "13800000002"),
    ("Wang Lei", "110101198803030033", "13800000003"),
    ("Chen Jie", "110101199504040044", "13800000004"),
    ("Liu Yang", "110101198905050055", "13800000005"),
    ("Zhao Min", "110101199106060066", "13800000006"),
    ("Sun Hao", "110101199307070077", "13800000007"),
    ("Zhou Fang", "110101198708080088", "13800000008"),
    ("Wu Lei", "110101199009090099", "13800000009"),
    ("Xu Jing", "110101199110100100", "13800000010"),
    ("Ma Chao", "110101199211110111", "13800000011"),
    ("Hu Yan", "110101198512120122", "13800000012"),
    ("Guo Tao", "110101199403130133", "13800000013"),
    ("Lin Mei", "110101199504140144", "13800000014"),
    ("He Jun", "110101198905150155", "13800000015"),
    ("Gao Ping", "110101199006160166", "13800000016"),
    ("Luo Qiang", "110101199107170177", "13800000017"),
    ("Liang Hua", "110101199208180188", "13800000018"),
    ("Song Xin", "110101199309190199", "13800000019"),
    ("Tang Yan", "110101199410200200", "13800000020"),
]
_PERSON_NAMES = [p[0] for p in _PERSON_DATA]
_PERSON_CREDENTIALS = [p[1] for p in _PERSON_DATA]
_PERSON_PHONES = [p[2] for p in _PERSON_DATA]

_ACCOUNT_HOLDER: dict[str, str] = {
    acct: _PERSON_NAMES[int(_acct_holder_id(acct)) - 1] for acct in _ACCOUNT_IDS
}
_ACCOUNT_CREDENTIAL: dict[str, str] = {
    acct: _PERSON_CREDENTIALS[int(_acct_holder_id(acct)) - 1] for acct in _ACCOUNT_IDS
}

# ---------------------------------------------------------------------------
# Banks / account numbers
# ---------------------------------------------------------------------------

_BANK_INFO = {
    "ICBC": "Industrial and Commercial Bank of China",
    "ABC": "Agricultural Bank of China",
    "CCB": "China Construction Bank",
    "CMB": "China Merchants Bank",
    "BOC": "Bank of China",
    "PSBC": "Postal Savings Bank of China",
    "CMBC": "China Minsheng Bank",
    "SPDB": "Shanghai Pudong Development Bank",
    "CITIC": "China CITIC Bank",
    "GDB": "China Guangfa Bank",
}
_BANK_PREFIX = {
    "ICBC": "622202",
    "ABC": "622848",
    "CCB": "621700",
    "CMB": "622588",
    "BOC": "621226",
    "PSBC": "621799",
    "CMBC": "622588",
    "SPDB": "622202",
    "CITIC": "622588",
    "GDB": "621700",
}
_BANK_CYCLE = list(_BANK_INFO.keys())

_ACCOUNT_BANK: dict[str, tuple[str, str]] = {}
_ACCOUNT_NUMBER: dict[str, str] = {}
for _i, _acct in enumerate(_ACCOUNT_IDS):
    _bank_id = _BANK_CYCLE[_i % len(_BANK_CYCLE)]
    _ACCOUNT_BANK[_acct] = (_bank_id, _BANK_INFO[_bank_id])
    _ACCOUNT_NUMBER[_acct] = f"{_BANK_PREFIX[_bank_id]}1001000{_acct}"

# ---------------------------------------------------------------------------
# Contracts (applications) — 120 total
#   20 accounts (100-119) get 2 contracts each -> 40
#   80 accounts (120-199) get 1 contract each  -> 80
# ---------------------------------------------------------------------------

_ACCOUNT_APPLICATION: dict[str, str] = {}
for _c in range(1, 121):
    if _c <= 40:
        _acct_idx = (_c - 1) // 2
        _acct = _ACCOUNT_IDS[_acct_idx]
        if (_c - 1) % 2 == 0:  # first contract for that account
            _ACCOUNT_APPLICATION[_acct] = str(_c)
    else:
        _acct_idx = 20 + (_c - 41)
        _acct = _ACCOUNT_IDS[_acct_idx]
        _ACCOUNT_APPLICATION[_acct] = str(_c)

assert len(_ACCOUNT_APPLICATION) == 100, len(_ACCOUNT_APPLICATION)

# ---------------------------------------------------------------------------
# Devices — 30 total
#   Suspicious accounts 100-109 -> devices 1-10 (unique)
#   Clean accounts 110-199      -> devices 11-30 (cycle)
# ---------------------------------------------------------------------------

_ACCOUNT_DEVICE: dict[str, str] = {}
for _i, _acct in enumerate(_ACCOUNT_IDS):
    if _i < 10:
        _ACCOUNT_DEVICE[_acct] = str(_i + 1)
    else:
        _ACCOUNT_DEVICE[_acct] = str(11 + ((_i - 10) % 20))

_DEVICE_IP: dict[str, str] = {str(i): f"203.0.113.{9 + i}" for i in range(1, 31)}


def _rng(tag: str) -> random.Random:
    h = hashlib.sha256(f"{SEED_CONSTANT}:{tag}".encode()).digest()
    return random.Random(int.from_bytes(h[:16], "big"))


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def _build_cases() -> tuple[list[str], list[tuple[Any, ...]]]:
    cols = [
        "id",
        "source_table",
        "source_unique_id",
        "case_number",
        "case_type",
        "record_id",
        "partition_date",
    ]
    rows = [
        (
            "C-2026-001",
            "af_control_measure",
            "cm-1",
            "CASE-2026-001",
            "TELECOM_FRAUD",
            "rec-1",
            "2026-11-20",
        ),
        (
            "C-2026-002",
            "af_control_measure",
            "cm-2",
            "CASE-2026-002",
            "MONEY_LAUNDERING",
            "rec-2",
            "2026-11-20",
        ),
        (
            "C-2026-003",
            "af_control_measure",
            "cm-3",
            "CASE-2026-003",
            "CARD_FRAUD",
            "rec-3",
            "2026-11-20",
        ),
        (
            "C-2026-004",
            "af_control_measure",
            "cm-4",
            "CASE-2026-004",
            "PHISHING",
            "rec-4",
            "2026-11-20",
        ),
        (
            "C-2026-005",
            "af_control_measure",
            "cm-5",
            "CASE-2026-005",
            "ILLEGAL_GAMBLING",
            "rec-5",
            "2026-11-20",
        ),
    ]
    return cols, rows


def _build_subjects() -> tuple[list[str], list[tuple[Any, ...]]]:
    cols = [
        "id",
        "source_table",
        "source_unique_id",
        "subject_class",
        "subject_role",
        "party_type",
        "person_name",
        "telephone_number",
        "credential_type",
        "credential_number",
        "organization_name",
        "record_id",
        "partition_date",
    ]
    rows: list[tuple[Any, ...]] = []
    for i, (name, cid, phone) in enumerate(_PERSON_DATA, start=1):
        rows.append(
            (
                str(i),
                "af_control_measure",
                f"s-{i}",
                "NaturalPerson",
                "HOLDER",
                "INDIVIDUAL",
                name,
                phone,
                "ID_CARD",
                cid,
                None,
                f"rec-{(i % 5) + 1}",
                "2026-11-20",
            )
        )
    return cols, rows


def _build_applications() -> tuple[list[str], list[tuple[Any, ...]]]:
    cols = [
        "id",
        "source_table",
        "source_unique_id",
        "application_class",
        "application_parent_class",
        "account_id",
        "subject_id",
        "case_id",
        "original_application_ref",
        "application_no",
        "application_time",
        "audit_time",
        "application_org_id",
        "application_org_name",
        "application_type",
        "emergency_level",
        "batch_no",
        "record_id",
        "partition_date",
    ]
    app_types = ["FREEZE", "STOP_PAYMENT", "INQUIRY", "FREEZE", "INQUIRY"]
    emergencies = ["HIGH", "NORMAL", "URGENT", "HIGH", "NORMAL"]

    rows: list[tuple[Any, ...]] = []
    for c in range(1, 121):
        if c <= 40:
            acct = _ACCOUNT_IDS[(c - 1) // 2]
        else:
            acct = _ACCOUNT_IDS[20 + (c - 41)]

        subject_id = _acct_holder_id(acct)

        # case_id: first 20 contracts (accounts 100-109, suspicious)
        if c <= 20:
            case_id = f"C-2026-{((c - 1) // 4) + 1:03d}"
        else:
            case_id = None

        # original ref: second contract for same account points to first
        orig_ref = str(c - 1) if (2 <= c <= 40 and c % 2 == 0) else None

        day = 20 if c <= 20 else (13 + (c % 8))
        hour = 8 + (c - 1) // 60
        minute = (c - 1) % 60

        rows.append(
            (
                str(c),
                "af_control_measure",
                f"a-{c}",
                "Application",
                "ControlApplication",
                acct,
                subject_id,
                case_id,
                orig_ref,
                f"APP-2026-{c:04d}",
                f"2026-11-{day:02d} {hour:02d}:{minute:02d}:00",
                f"2026-11-{day:02d} {hour:02d}:{minute:02d}:30",
                "ORG-01" if c % 2 else "ORG-02",
                "Beijing PSB" if c % 2 else "Shanghai PSB",
                app_types[(c - 1) % len(app_types)],
                emergencies[(c - 1) % len(emergencies)],
                f"BATCH-{c:02d}",
                f"rec-{(c % 5) + 1}",
                "2026-11-20",
            )
        )
    return cols, rows


def _build_accounts() -> tuple[list[str], list[tuple[Any, ...]]]:
    cols = [
        "id",
        "source_table",
        "source_unique_id",
        "account_class",
        "account_parent_class",
        "account_role",
        "application_id",
        "subject_id",
        "account_number",
        "account_name",
        "account_type",
        "account_status",
        "account_currency",
        "card_number",
        "issuer_bank_id",
        "issuer_bank_name",
        "record_id",
        "partition_date",
    ]
    rows: list[tuple[Any, ...]] = []
    for acct in _ACCOUNT_IDS:
        bank_id, bank_name = _ACCOUNT_BANK[acct]
        acct_no = _ACCOUNT_NUMBER[acct]
        status = "FROZEN" if acct == "100" else "ACTIVE"
        rows.append(
            (
                acct,
                "af_control_measure",
                f"ac-{acct}",
                "BankAccount",
                "Account",
                "PRIMARY",
                _ACCOUNT_APPLICATION[acct],
                _acct_holder_id(acct),
                acct_no,
                _ACCOUNT_HOLDER[acct],
                "DEBIT",
                status,
                "CNY",
                acct_no,
                bank_id,
                bank_name,
                f"rec-{(int(acct) % 5) + 1}",
                "2026-11-20",
            )
        )
    return cols, rows


def _build_devices() -> tuple[list[str], list[tuple[Any, ...]]]:
    cols = [
        "id",
        "source_table",
        "source_unique_id",
        "device_class",
        "device_tags",
        "application_id",
        "device_id",
        "device_type",
        "device_mac",
        "device_imei",
        "terminal_number",
        "device_ip",
        "record_id",
        "partition_date",
    ]
    rows: list[tuple[Any, ...]] = []
    for i in range(1, 31):
        acct = _ACCOUNT_IDS[i - 1]  # device i belongs to account 99+i
        mac = f"00:11:22:33:{(i // 256):02X}:{(i % 256):02X}"
        imei = f"860123456789{i:03d}"
        term = f"TERM-{i:02d}"
        rows.append(
            (
                str(i),
                "af_control_measure",
                f"d-{i}",
                "MobileDevice",
                "NORMAL",
                _ACCOUNT_APPLICATION[acct],
                f"DEV-{9000 + i}",
                "MOBILE",
                mac,
                imei,
                term,
                _DEVICE_IP[str(i)],
                f"rec-{(i % 5) + 1}",
                "2026-11-20",
            )
        )
    return cols, rows


def _build_measures() -> tuple[list[str], list[tuple[Any, ...]]]:
    cols = [
        "id",
        "source_table",
        "source_unique_id",
        "measure_class",
        "measure_parent_class",
        "application_id",
        "account_id",
        "subject_id",
        "measure_type",
        "measure_account_number",
        "measure_card_number",
        "measure_currency",
        "measure_balance",
        "measure_start_time",
        "measure_end_time",
        "measure_dept_name",
        "record_id",
        "partition_date",
    ]
    # (account, measure_type, balance, start, end)
    specs = [
        (
            "100",
            "FULL_FREEZE",
            "500000.00",
            "2026-11-20 08:40:00",
            "2027-05-20 08:40:00",
        ),
        (
            "101",
            "STOP_PAYMENT",
            "120000.00",
            "2026-11-20 09:10:00",
            "2026-11-22 09:10:00",
        ),
        (
            "102",
            "PARTIAL_FREEZE",
            "120000.00",
            "2026-11-20 09:20:00",
            "2027-05-20 09:20:00",
        ),
        (
            "103",
            "FULL_FREEZE",
            "80000.00",
            "2026-11-20 09:30:00",
            "2027-05-20 09:30:00",
        ),
        (
            "104",
            "FULL_FREEZE",
            "75000.00",
            "2026-11-20 09:35:00",
            "2027-05-20 09:35:00",
        ),
        (
            "105",
            "STOP_PAYMENT",
            "60000.00",
            "2026-11-20 09:40:00",
            "2026-11-22 09:40:00",
        ),
        ("106", "INQUIRY_ONLY", "0.00", "2026-11-20 09:45:00", "2026-11-27 09:45:00"),
        (
            "107",
            "STOP_PAYMENT",
            "90000.00",
            "2026-11-20 09:50:00",
            "2026-11-22 09:50:00",
        ),
        ("108", "INQUIRY_ONLY", "0.00", "2026-11-20 09:55:00", "2026-11-27 09:55:00"),
        ("109", "INQUIRY_ONLY", "0.00", "2026-11-20 10:00:00", "2026-11-27 10:00:00"),
    ]
    rows: list[tuple[Any, ...]] = []
    for i, (acct, mtype, balance, start, end) in enumerate(specs, start=1):
        acct_no = _ACCOUNT_NUMBER[acct]
        rows.append(
            (
                str(i),
                "af_inquiry_transaction",
                f"m-{i}",
                "FreezeMeasure",
                "ControlMeasure",
                _ACCOUNT_APPLICATION[acct],
                acct,
                _acct_holder_id(acct),
                mtype,
                acct_no,
                acct_no,
                "CNY",
                Decimal(balance),
                start,
                end,
                "Beijing PSB Anti-Fraud",
                f"rec-{(i % 5) + 1}",
                "2026-11-20",
            )
        )
    return cols, rows


def _build_transactions() -> tuple[list[str], list[tuple[Any, ...]]]:
    """1000 transactions = 38 suspicious + 300 normal(suspicious accounts) + 662 normal(clean)."""
    cols = [
        "id",
        "source_table",
        "source_unique_id",
        "record_class",
        "record_parent_class",
        "application_id",
        "from_account_id",
        "to_account_id",
        "counterparty_account_id",
        "device_id",
        "transaction_serial",
        "transaction_date",
        "transaction_time",
        "transaction_amount",
        "transfer_amount",
        "transaction_status",
        "transaction_type",
        "trans_currency",
        "transaction_ip",
        "record_id",
        "partition_date",
    ]
    rng = _rng("transactions")
    rows: list[tuple[Any, ...]] = []
    tx_id = 0

    def _emit(
        sender, receiver, device, app, day, tstr, amount, status, tx_type, record_id
    ):
        nonlocal tx_id
        tx_id += 1
        rows.append(
            (
                str(tx_id),
                "af_inquiry_transaction",
                f"t-{tx_id}",
                "TransferRecord",
                "Transaction",
                app,
                sender,
                receiver,
                receiver,
                device,
                f"TXN-202611{day:02d}-{tx_id:04d}",
                f"2026-11-{day:02d}",
                tstr,
                amount,
                amount,
                status,
                tx_type,
                "CNY",
                _DEVICE_IP[device],
                record_id,
                f"2026-11-{day:02d}",
            )
        )

    # ------------------------------------------------------------------
    # PART 1: 38 SUSPICIOUS TRANSACTIONS (accounts 100-109)
    # ------------------------------------------------------------------

    # Ring: 100->101->102->100, x2 cycles, shared device 1
    ring = ["100", "101", "102"]
    for cycle in range(2):
        for hop in range(3):
            sender = ring[hop]
            receiver = ring[(hop + 1) % 3]
            amount = Decimal(f"{250000 - hop * 2500 - cycle * 500}.00")
            _emit(
                sender,
                receiver,
                "1",
                _ACCOUNT_APPLICATION[sender],
                day=20,
                tstr=f"08:{cycle * 10 + hop:02d}:00",
                amount=amount,
                status="FLAGGED",
                tx_type="WIRE",
                record_id="rec-1",
            )

    # Smurfing: 101-107 -> 103, 100 tx under 50k
    smurf_sources = ["101", "102", "104", "105", "106"]
    for i in range(100):
        sender = smurf_sources[i % 5]
        amount = Decimal(f"{rng.randint(45000, 49999)}.00")
        _emit(
            sender,
            "103",
            "4",
            _ACCOUNT_APPLICATION[sender],
            day=20,
            tstr=f"10:{i:02d}:00",
            amount=amount,
            status="FLAGGED",
            tx_type="TRANSFER",
            record_id="rec-2",
        )

    # Layering: 100->102->104->105->106->107->108->103, 6 hops
    layer_chain = ["100", "102", "104", "105", "106", "107", "108", "103"]
    for i in range(7):
        sender = layer_chain[i]
        receiver = layer_chain[i + 1]
        amount = Decimal(f"{50000 - i * 500}.00")
        _emit(
            sender,
            receiver,
            "7",
            _ACCOUNT_APPLICATION[sender],
            day=20,
            tstr=f"11:{i * 5:02d}:00",
            amount=amount,
            status="FLAGGED",
            tx_type="WIRE",
            record_id="rec-3",
        )

    # Fan-in: 100..107 -> 109, 8 tx
    fanin_sources = ["100", "101", "102", "103", "104", "105", "106", "107"]
    for i, sender in enumerate(fanin_sources):
        amount = Decimal(f"{rng.randint(30000, 100000)}.00")
        _emit(
            sender,
            "109",
            "9",
            _ACCOUNT_APPLICATION[sender],
            day=20,
            tstr=f"14:{i:02d}:00",
            amount=amount,
            status="FLAGGED",
            tx_type="TRANSFER",
            record_id="rec-4",
        )

    # Fan-out: 109 -> 110..117, 8 tx
    fanout_targets = ["110", "111", "112", "113", "114", "115", "116", "117"]
    for i, target in enumerate(fanout_targets):
        amount = Decimal(f"{rng.randint(30000, 100000)}.00")
        _emit(
            "109",
            target,
            "9",
            _ACCOUNT_APPLICATION["108"],
            day=20,
            tstr=f"16:{i:02d}:00",
            amount=amount,
            status="FLAGGED",
            tx_type="TRANSFER",
            record_id="rec-5",
        )

    # ------------------------------------------------------------------
    # PART 2: 300 NORMAL TRANSACTIONS from suspicious accounts 100-109
    # ------------------------------------------------------------------
    for _ in range(300):
        sender = rng.choice(_SUSPICIOUS_ACCOUNTS)
        receiver = rng.choice([a for a in _ACCOUNT_IDS if a != sender])
        device = _ACCOUNT_DEVICE[sender]
        app = _ACCOUNT_APPLICATION[sender]

        if rng.random() < 0.05:
            amount_int = rng.randint(50001, 200000)
        else:
            amount_int = rng.randint(100, 50000)
        amount = Decimal(f"{amount_int}.{rng.randint(0, 99):02d}")

        roll = rng.random()
        status = "SUCCESS" if roll < 0.85 else ("PENDING" if roll < 0.95 else "FAILED")
        tx_type = rng.choice(["TRANSFER", "TRANSFER", "TRANSFER", "WIRE", "PAYMENT"])
        day = rng.randint(13, 20)
        tstr = f"{rng.randint(8, 22):02d}:{rng.randint(0, 59):02d}:{rng.randint(0, 59):02d}"

        _emit(
            sender,
            receiver,
            device,
            app,
            day,
            tstr,
            amount,
            status,
            tx_type,
            f"rec-{(tx_id + 1) % 5 + 1}",
        )

    # ------------------------------------------------------------------
    # PART 3: 662 NORMAL TRANSACTIONS from clean accounts 110-199
    # ------------------------------------------------------------------
    rng_clean = _rng("clean_normal_transactions")
    for _ in range(662):
        sender = rng_clean.choice(_CLEAN_ACCOUNTS)
        receiver = rng_clean.choice([a for a in _ACCOUNT_IDS if a != sender])
        device = _ACCOUNT_DEVICE[sender]
        app = _ACCOUNT_APPLICATION[sender]

        if rng_clean.random() < 0.05:
            amount_int = rng_clean.randint(50001, 200000)
        else:
            amount_int = rng_clean.randint(100, 50000)
        amount = Decimal(f"{amount_int}.{rng_clean.randint(0, 99):02d}")

        roll = rng_clean.random()
        status = "SUCCESS" if roll < 0.85 else ("PENDING" if roll < 0.95 else "FAILED")
        tx_type = rng_clean.choice(
            ["TRANSFER", "TRANSFER", "TRANSFER", "WIRE", "PAYMENT"]
        )
        day = rng_clean.randint(13, 20)
        tstr = f"{rng_clean.randint(8, 22):02d}:{rng_clean.randint(0, 59):02d}:{rng_clean.randint(0, 59):02d}"

        _emit(
            sender,
            receiver,
            device,
            app,
            day,
            tstr,
            amount,
            status,
            tx_type,
            f"rec-{(tx_id + 1) % 5 + 1}",
        )

    assert tx_id >= 1000 and tx_id <= 1100, f"expected 1000 transactions, got {tx_id}"
    return cols, rows


def _build_control_measures() -> tuple[list[str], list[tuple[Any, ...]]]:
    cols = [
        "unique_id",
        "application_id",
        "account",
        "card_number",
        "case_number",
        "case_type",
        "holder_name",
        "credential_number",
        "bank_id",
        "bank_name",
        "applied_balance",
        "ymd",
    ]
    case_types = [
        "TELECOM_FRAUD",
        "MONEY_LAUNDERING",
        "CARD_FRAUD",
        "PHISHING",
        "ILLEGAL_GAMBLING",
    ]
    rows: list[tuple[Any, ...]] = []
    for i, acct in enumerate(_SUSPICIOUS_ACCOUNTS, start=1):
        case_idx = (int(acct) - 100) // 2  # 0..4
        case_no = f"CASE-2026-{case_idx + 1:03d}"
        case_type = case_types[case_idx]
        app_no = f"APP-2026-{int(_ACCOUNT_APPLICATION[acct]):04d}"
        bank_id, bank_name = _ACCOUNT_BANK[acct]
        acct_no = _ACCOUNT_NUMBER[acct]
        rows.append(
            (
                f"cm-{i}",
                app_no,
                acct_no,
                acct_no,
                case_no,
                case_type,
                _ACCOUNT_HOLDER[acct],
                _ACCOUNT_CREDENTIAL[acct],
                bank_id,
                bank_name,
                "100000.00" if i % 3 == 0 else "50000.00",
                "20261120",
            )
        )
    return cols, rows


def _build_inquiry_transactions(
    transactions: list[tuple[Any, ...]],
) -> tuple[list[str], list[tuple[Any, ...]]]:
    cols = [
        "unique_id",
        "organization_id",
        "organization_name",
        "send_date",
        "measure_account_number",
        "measure_card_number",
        "transaction_serial",
        "transaction_date",
        "transaction_time",
        "transaction_amount",
        "transaction_status",
        "transfer_type",
        "trans_currency",
        "opponent_account_number",
        "opponent_name",
        "ymd",
    ]
    rows = []
    for tx in transactions[:30]:
        src_uid = tx[2]
        from_acct = tx[6]
        to_acct = tx[7]
        rows.append(
            (
                f"raw-{src_uid}",
                "ORG-01",
                "Beijing PSB",
                tx[11],
                _ACCOUNT_NUMBER[from_acct],
                _ACCOUNT_NUMBER[from_acct],
                tx[10],
                tx[11],
                tx[12],
                str(tx[13]),
                tx[15],
                tx[16],
                tx[17],
                _ACCOUNT_NUMBER[to_acct],
                _ACCOUNT_HOLDER[to_acct],
                "20261120",
            )
        )
    return cols, rows


def build_seed_data() -> list[tuple[str, list[str], list[tuple[Any, ...]]]]:
    case_cols, case_rows = _build_cases()
    subject_cols, subject_rows = _build_subjects()
    app_cols, app_rows = _build_applications()
    acct_cols, acct_rows = _build_accounts()
    dev_cols, dev_rows = _build_devices()
    meas_cols, meas_rows = _build_measures()
    tx_cols, tx_rows = _build_transactions()
    cm_cols, cm_rows = _build_control_measures()
    iq_cols, iq_rows = _build_inquiry_transactions(tx_rows)

    return [
        ("af_control_measure", cm_cols, cm_rows),
        ("af_inquiry_transaction", iq_cols, iq_rows),
        ("af_case", case_cols, case_rows),
        ("af_subject", subject_cols, subject_rows),
        ("af_application", app_cols, app_rows),
        ("af_account", acct_cols, acct_rows),
        ("af_device", dev_cols, dev_rows),
        ("af_measure", meas_cols, meas_rows),
        ("af_transaction", tx_cols, tx_rows),
    ]


# ---------------------------------------------------------------------------
# Validation (unchanged)
# ---------------------------------------------------------------------------


def _validate_value(
    table: str, col: str, val: Any, spec: tuple[str, Any, bool]
) -> None:
    kind, limit, nullable = spec
    if val is None:
        if not nullable:
            raise ValueError(f"{table}.{col} is NOT NULL but received None")
        return
    if kind == "varchar":
        if not isinstance(val, str):
            raise TypeError(
                f"{table}.{col} expects str, got {type(val).__name__}: {val!r}"
            )
        if len(val) > limit:
            raise ValueError(
                f"{table}.{col} exceeds VARCHAR({limit}): len={len(val)} ({val!r})"
            )
    elif kind == "numeric":
        precision, scale = limit
        if not isinstance(val, Decimal):
            raise TypeError(
                f"{table}.{col} expects Decimal, got {type(val).__name__}: {val!r}"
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


def validate_seed_data(
    dataset: list[tuple[str, list[str], list[tuple[Any, ...]]]],
) -> None:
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
                raise ValueError(
                    f"Required NOT NULL column {table}.{col} missing from insert"
                )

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
                    raise ValueError(
                        f"Duplicate unique key {uniq_cols}={key!r} in {table}"
                    )
                seen.add(key)

        rows_by_table[table] = parsed_rows

    for src_table, src_col, dst_table, dst_col in FOREIGN_KEY_CHECKS:
        valid_targets = {
            r[dst_col]
            for r in rows_by_table.get(dst_table, [])
            if r.get(dst_col) is not None
        }
        for row_dict in rows_by_table.get(src_table, []):
            val = row_dict.get(src_col)
            if val is not None and val not in valid_targets:
                raise ValueError(
                    f"Broken reference {src_table}.{src_col}={val!r} -> {dst_table}.{dst_col}"
                )


# ---------------------------------------------------------------------------
# DB load (unchanged)
# ---------------------------------------------------------------------------


def _truncate_tables(cur: Any, engine: str) -> None:
    validated_tables = [_validate_ident(t, "table") for t in TABLES]
    if engine == "pg":
        cur.execute(
            f"TRUNCATE TABLE {', '.join(validated_tables)} RESTART IDENTITY CASCADE;"
        )
        return
    cur.execute("SET FOREIGN_KEY_CHECKS = 0;")
    try:
        for table in validated_tables:
            cur.execute(f"TRUNCATE TABLE {table};")
    finally:
        cur.execute("SET FOREIGN_KEY_CHECKS = 1;")


def _insert_rows(
    cur: Any, table: str, columns: list[str], rows: list[tuple[Any, ...]]
) -> None:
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
    print(
        f"{mode} anti-fraud ontology tables successfully ({engine}, {total} rows across {len(counts)} tables)."
    )
    for table, n in counts.items():
        print(f"  {table}: {n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
