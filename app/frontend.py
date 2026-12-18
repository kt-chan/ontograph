# antifraud_proto/app.py
from __future__ import annotations

import os
from typing import Any

from fastapi import FastAPI, HTTPException, Query as QueryParam
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from neo4j import GraphDatabase, Query as CypherQuery, basic_auth
from neo4j.graph import Node, Relationship
from pydantic import BaseModel, Field
from starlette.requests import Request

from app.backend import DEFAULT_PARAMS, QueryTemplatesBody, render_query_templates
from app.config import settings
from app.logger import get_logger

logger = get_logger(__name__)

MEMGRAPH_URI = settings.memgraph_url
MEMGRAPH_USER = settings.memgraph_username
MEMGRAPH_PASSWORD = settings.memgraph_password

app = FastAPI(title="Anti-Fraud Memgraph Explorer Prototype", version="0.1.0")
templates = Jinja2Templates(directory="app/templates")


QUERY_TIMEOUT_SECONDS = float(os.getenv("QUERY_TIMEOUT_SECONDS", "15"))


def _get_driver():
    auth = basic_auth(MEMGRAPH_USER, MEMGRAPH_PASSWORD) if MEMGRAPH_USER else None
    return GraphDatabase.driver(
        MEMGRAPH_URI, auth=auth, connection_timeout=QUERY_TIMEOUT_SECONDS
    )


def _serialize_prop(val: Any) -> Any:
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    if isinstance(val, (list, tuple)):
        return [_serialize_prop(x) for x in val]
    if isinstance(val, dict):
        return {str(k): _serialize_prop(v) for k, v in val.items()}
    return str(val)


def _node_key(node: Node) -> str:
    props = dict(node.items())
    if "_gid" in props and props["_gid"] is not None:
        return str(props["_gid"])
    if "id" in props and props["id"] is not None:
        return f"{next(iter(node.labels), 'Node')}:{props['id']}"
    return f"element:{node.element_id}"


def _rel_key(rel: Relationship, src_key: str, dst_key: str) -> str:
    props = dict(rel.items())
    if "_edge_id" in props and props["_edge_id"] is not None:
        return str(props["_edge_id"])
    return f"{src_key}-[{rel.type}->{dst_key}:{rel.element_id}"


def _extract_graph_from_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    nodes_map: dict[str, dict[str, Any]] = {}
    edges_map: dict[str, dict[str, Any]] = {}

    def add_node(n: Node) -> str:
        key = _node_key(n)
        labels = list(n.labels)
        primary_label = labels[0] if labels else "Node"
        props = {k: _serialize_prop(v) for k, v in dict(n.items()).items()}
        if key not in nodes_map:
            nodes_map[key] = {
                "id": key,
                "label": primary_label,
                "labels": labels,
                "properties": props,
            }
        return key

    def add_rel(r: Relationship) -> None:
        if r.start_node is None or r.end_node is None:
            return
        src_key = add_node(r.start_node)
        dst_key = add_node(r.end_node)
        eid = _rel_key(r, src_key, dst_key)
        props = {k: _serialize_prop(v) for k, v in dict(r.items()).items()}
        if eid not in edges_map:
            edges_map[eid] = {
                "id": eid,
                "source": src_key,
                "target": dst_key,
                "type": r.type,
                "properties": props,
            }

    def walk(val: Any) -> None:
        if isinstance(val, Node):
            add_node(val)
        elif isinstance(val, Relationship):
            add_rel(val)
        elif hasattr(val, "nodes") and hasattr(val, "relationships"):
            for n in val.nodes:
                add_node(n)
            for r in val.relationships:
                add_rel(r)
        elif isinstance(val, (list, tuple)):
            for item in val:
                walk(item)
        elif isinstance(val, dict):
            for item in val.values():
                walk(item)

    for rec in records:
        for v in rec.values():
            walk(v)

    return {
        "nodes": list(nodes_map.values()),
        "edges": list(edges_map.values()),
    }


def _run_cypher(
    cypher: str,
    params: dict[str, Any] | None = None,
    timeout: float | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    driver = _get_driver()
    try:
        with driver.session() as session:
            result = session.run(
                CypherQuery(cypher, timeout=timeout or QUERY_TIMEOUT_SECONDS),
                parameters=params or {},
            )
            records = [dict(r) for r in result]
            logger.debug("Executed Cypher query (rows=%d)", len(records))
            return records, _extract_graph_from_records(records)
    except Exception:
        logger.exception("Cypher query execution failed")
        raise
    finally:
        driver.close()


class CypherRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=8000)
    params: dict[str, Any] = Field(default_factory=dict)


class InjectFraudRequest(BaseModel):
    tx_id: str = Field(default="TX-LIVE-9099", min_length=1, max_length=64)
    sender_account_id: str = Field(default="101", min_length=1, max_length=64)
    receiver_account_id: str = Field(default="103", min_length=1, max_length=64)
    amount: float = Field(default=890000.0, gt=0)
    currency: str = Field(default="HKD", min_length=3, max_length=8)
    risk_type: str = Field(default="CIRCULAR_SPIKE", min_length=1, max_length=64)
    risk_score: float = Field(default=0.96, ge=0.0, le=1.0)


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})


@app.get("/api/health")
def health():
    try:
        _run_cypher("RETURN 1 AS ok")
        return {"status": "ok", "memgraph_url": MEMGRAPH_URI}
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail=f"Memgraph unreachable: {exc}"
        ) from exc


@app.get("/api/query-templates")
def get_query_templates():
    logger.info("Fetching default query templates")
    return {
        "templates": render_query_templates(),
        "default_params": DEFAULT_PARAMS,
    }


@app.post("/api/query-templates")
def get_query_templates_with_overrides(body: QueryTemplatesBody = QueryTemplatesBody()):
    logger.info("Rendering query templates with overrides=%s", body.overrides)
    return {
        "templates": render_query_templates(body.overrides),
        "default_params": DEFAULT_PARAMS,
    }


@app.get("/api/graph")
def get_graph(
    limit: int = QueryParam(default=200, ge=1, le=1000),
    timeout: float = QueryParam(default=5.0, gt=0, le=60),
):
    logger.info("Fetching graph (limit=%d, timeout=%.1fs)", limit, timeout)
    cypher = """
    MATCH (a)-[r]->(b)
    RETURN a, r, b
    LIMIT $limit
    """
    try:
        _, graph = _run_cypher(cypher, {"limit": limit}, timeout=timeout)
        if not graph["nodes"]:
            _, fallback_graph = _run_cypher(
                "MATCH (n) RETURN n LIMIT $limit", {"limit": limit}
            )
            logger.info("Graph fallback returned nodes=%d", len(fallback_graph["nodes"]))
            return fallback_graph
        logger.info("Graph returned nodes=%d, edges=%d", len(graph["nodes"]), len(graph["edges"]))
        return graph
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/query")
def run_custom_query(payload: CypherRequest):
    forbidden = ("DELETE", "DETACH", "DROP", "CREATE INDEX", "DROP INDEX")
    upper_q = payload.query.upper()
    if any(tok in upper_q for tok in forbidden):
        logger.warning("Blocked destructive/DDL Cypher query")
        raise HTTPException(
            status_code=400,
            detail="Destructive or DDL statements are blocked on the ad-hoc query endpoint.",
        )
    logger.info("User Cypher query: %s | params=%s", " ".join(payload.query.split()), payload.params)
    try:
        records, graph = _run_cypher(payload.query, payload.params)
        # Convert non-graph values in records to JSON-safe primitives
        safe_records = []
        for rec in records:
            row = {}
            for k, v in rec.items():
                if isinstance(v, Node):
                    row[k] = {
                        "_label": list(v.labels),
                        **{
                            pk: _serialize_prop(pv)
                            for pk, pv in dict(v.items()).items()
                        },
                    }
                elif isinstance(v, Relationship):
                    row[k] = {
                        "_type": v.type,
                        **{
                            pk: _serialize_prop(pv)
                            for pk, pv in dict(v.items()).items()
                        },
                    }
                elif hasattr(v, "nodes") and hasattr(v, "relationships"):
                    row[k] = f"Path(nodes={len(v.nodes)}, rels={len(v.relationships)})"
                else:
                    row[k] = _serialize_prop(v)
            safe_records.append(row)
        logger.info(
            "User Cypher query completed: rows=%d, nodes=%d, edges=%d",
            len(safe_records),
            len(graph["nodes"]),
            len(graph["edges"]),
        )
        return {"rows": safe_records, "graph": graph}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/fraud/{scenario}")
def run_fraud_scenario(scenario: str):
    logger.info("Running fraud scenario: %s", scenario)
    if scenario == "cycles":
        # 3-hop circular fund transfers among bank accounts
        cypher = """
        MATCH p = (a1:BankAccount)-[t1:Payment]->(a2:BankAccount)-[t2:Payment]->(a3:BankAccount)-[t3:Payment]->(a1)
        RETURN p, a1, t1, a2, t2, a3, t3
        LIMIT 50
        """
        description = "3-hop circular transfer loops (BankAccount -> BankAccount -> BankAccount -> BankAccount)"
    elif scenario == "high-risk-clearing":
        # Sanctions linked to bank accounts, contracts, and court cases
        cypher = """
        MATCH p = (m:Sanction)-[:UnknownLink]->(a:BankAccount)-[:UnknownLink]->(app:Contract)-[:CourtCaseParty]->(c:CourtCase)
        RETURN p, m, a, app, c
        LIMIT 100
        """
        description = (
            "Control sanctions traced through bank accounts, contracts, and court cases"
        )
    elif scenario == "fan-out":
        # High-value or multi-hop outbound transfer fan-out from sender accounts
        cypher = """
        MATCH (src:BankAccount)-[t1:Payment]->(mid:BankAccount)-[t2:Payment]->(dst:BankAccount)
        WHERE src._gid <> dst._gid
        RETURN src, t1, mid, t2, dst
        LIMIT 100
        """
        description = "2-hop pass-through / layering chains across bank accounts"
    else:
        raise HTTPException(status_code=404, detail=f"Unknown scenario: {scenario}")

    try:
        records, graph = _run_cypher(cypher)
        return {
            "scenario": scenario,
            "description": description,
            "match_count": len(records),
            "graph": graph,
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/fraud/inject")
def inject_fraud_case(payload: InjectFraudRequest):
    logger.info(
        "Injecting fraud case tx_id=%s (%s -> %s, amount=%s %s, risk_type=%s)",
        payload.tx_id,
        payload.sender_account_id,
        payload.receiver_account_id,
        payload.amount,
        payload.currency,
        payload.risk_type,
    )
    cypher = """
    MATCH (s:BankAccount), (r:BankAccount)
    WHERE (s._gid = $sender_id OR toString(s.id) = $sender_id OR s.account_number = $sender_id)
      AND (r._gid = $receiver_id OR toString(r.id) = $receiver_id OR r.account_number = $receiver_id)
    MERGE (tx:Payment {_gid: $tx_gid})
    SET tx.id = $tx_id,
        tx.transaction_amount = $amount,
        tx.trans_currency = $currency,
        tx.transaction_type = 'WIRE',
        tx.transaction_status = 'FLAGGED',
        tx.transaction_date = '2026-11-20',
        tx.transaction_time = '09:30:00'
    MERGE (s)-[sent:Payment {_edge_id: $sent_eid}]->(tx)
    MERGE (tx)-[recv:Payment {_edge_id: $recv_eid}]->(r)
    MERGE (s)-[tf:Payment {_edge_id: $tf_eid}]->(r)
    SET tf.id = $tx_id,
        tf.transaction_amount = $amount,
        tf.trans_currency = $currency,
        tf.transaction_date = '2026-11-20',
        tf.transaction_time = '09:30:00',
        tf.transaction_type = 'WIRE',
        tf.transaction_status = 'FLAGGED'
    MERGE (m:Sanction {_gid: $m_gid})
    SET m.id = $m_id,
        m.measure_type = $risk_type,
        m.measure_balance = $amount,
        m.measure_currency = $currency
    MERGE (m)-[ata:UnknownLink {_edge_id: $ata_eid}]->(s)
    RETURN s, tx, r, m, sent, recv, tf, ata
    """
    params = {
        "sender_id": payload.sender_account_id,
        "receiver_id": payload.receiver_account_id,
        "tx_gid": f"tx:{payload.tx_id}",
        "tx_id": payload.tx_id,
        "amount": payload.amount,
        "currency": payload.currency,
        "risk_type": payload.risk_type,
        "risk_score": payload.risk_score,
        "m_id": f"M-{payload.tx_id}",
        "m_gid": f"measure:M-{payload.tx_id}",
        "sent_eid": f"sent:{payload.tx_id}",
        "recv_eid": f"recv:{payload.tx_id}",
        "tf_eid": f"tf:{payload.tx_id}",
        "ata_eid": f"ata:{payload.tx_id}",
    }
    try:
        records, graph = _run_cypher(cypher, params)
        if not graph["nodes"]:
            raise HTTPException(
                status_code=404,
                detail="Sender or receiver account not found in Memgraph. Check account IDs/account_number.",
            )
        return {"injected": len(records) > 0, "graph": graph}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
