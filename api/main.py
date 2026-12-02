"""AgentBank AI HTTP API. Serves the React UI from frontend/dist when it has been built."""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from agentbank import config, data_gen
from agentbank.graph import CaseNotFound, RunStateError, get_service, mermaid
from agentbank.knowledge import handbook
from agentbank.llm import get_llm
from agentbank.schemas import HumanDecision
from agentbank.store import get_store
from agentbank.tools import TOOLS, db

log = logging.getLogger("agentbank.api")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

FRONTEND = config.ROOT / "frontend" / "dist"
RATE_LIMIT_PER_MIN = 30


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not config.BANK_DB.exists():
        log.info("generating the synthetic bank (first start)")
        data_gen.main()
    get_service()
    _, info = get_llm()
    log.info("AgentBank AI ready; writer: %s (%s)", info.label, info.reason)
    yield


app = FastAPI(
    title="AgentBank AI",
    version=config.VERSION,
    lifespan=lifespan,
    description="Agentic investigation assistant on a synthetic bank. Read-only tools; human approval required.",
)

_hits: dict[str, deque] = defaultdict(deque)
_hits_lock = threading.Lock()


@app.middleware("http")
async def guard(request: Request, call_next):
    if request.method == "POST" and request.url.path.startswith("/api/"):
        ip = request.client.host if request.client else "?"
        now = time.time()
        with _hits_lock:
            q = _hits[ip]
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= RATE_LIMIT_PER_MIN:
                return JSONResponse({"detail": "rate limit: try again in a minute"}, status_code=429)
            q.append(now)
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


class RunRequest(BaseModel):
    writer: Literal["auto", "template"] = "auto"
    simulate_outage: bool = False


# ------------------------------------------------------------------ meta


@app.get("/api/health")
def health():
    _, info = get_llm()
    n = db().execute("SELECT COUNT(*) FROM cases").fetchone()[0]
    return {
        "status": "ok",
        "version": config.VERSION,
        "cases": n,
        "writer": info.label,
        "writer_reason": info.reason,
        "tools": len(TOOLS),
        "disclaimer": config.DISCLAIMER,
    }


@app.get("/api/graph")
def graph_info():
    return {
        "mermaid": mermaid(),
        "agents": ["orchestrator", "data_retrieval", "risk_analysis", "knowledge", "case_summary", "review", "human_approval", "finalise"],
        "tools": [{"name": t.name, "description": t.description, "args": list(t.args)} for t in TOOLS.values()],
    }


@app.get("/api/handbook")
def handbook_passages():
    return [{"passage_id": p.pid, "document": p.doc_title, "section": p.section, "text": p.text} for p in handbook().passages]


@app.get("/api/metrics")
def metrics():
    results = {}
    for f in sorted((config.ROOT / "eval" / "results").glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        results[f.stem] = {
            "set": d["set"],
            "writer": d["writer"],
            "outage": d["outage"],
            "generated_at": d["generated_at"],
            "aggregate": d["aggregate"],
        }
    return {"live": get_store().stats(), "evaluation": results}


# ------------------------------------------------------------------ cases


@app.get("/api/cases")
def cases():
    rows = [
        dict(r)
        for r in db()
        .execute(
            """SELECT k.case_id, k.case_type, k.opened_ts, k.priority, k.alert_reason, k.customer_id, c.name AS customer_name, c.segment
           FROM cases k JOIN customers c USING (customer_id) ORDER BY k.opened_ts DESC"""
        )
        .fetchall()
    ]
    latest: dict[str, dict] = {}
    for r in get_store().list_runs(limit=1000):
        latest.setdefault(r["case_id"], r)
    for r in rows:
        run = latest.get(r["case_id"])
        r["latest_run"] = {k: run[k] for k in ("run_id", "status", "disposition", "score", "outcome", "created_at")} if run else None
    return rows


@app.get("/api/cases/{case_id}")
def case_detail(case_id: str):
    try:
        case = TOOLS["get_case"].invoke({"case_id": case_id})
    except Exception as e:
        raise HTTPException(404, "case not found") from e
    profile = TOOLS["get_customer_profile"].invoke({"customer_id": case["customer_id"]})
    return {"case": case, "customer": profile, "runs": get_store().list_runs(case_id=case_id)}


@app.post("/api/cases/{case_id}/runs", status_code=202)
def start_run(case_id: str, body: RunRequest):
    try:
        run_id = get_service().start(case_id, body.model_dump())
    except CaseNotFound as e:
        raise HTTPException(404, "case not found") from e
    return {"run_id": run_id}


# ------------------------------------------------------------------ runs


@app.get("/api/runs")
def runs():
    return get_store().list_runs()


@app.get("/api/runs/{run_id}")
def run_detail(run_id: str, after: int = 0):
    run = get_store().get_run(run_id)
    if not run:
        raise HTTPException(404, "run not found")
    return {"run": run, "events": get_store().events(run_id, after)}


@app.get("/api/runs/{run_id}/evidence")
def run_evidence(run_id: str):
    if not get_store().get_run(run_id):
        raise HTTPException(404, "run not found")
    st = get_service().state(run_id)
    return {"evidence": st.get("evidence", []), "data_gaps": st.get("data_gaps", []), "knowledge": st.get("knowledge", []), "risk": st.get("risk")}


@app.post("/api/runs/{run_id}/decision", status_code=202)
def decide(run_id: str, body: HumanDecision):
    if body.decision == "request_changes" and not body.comment.strip():
        raise HTTPException(422, "a comment is required when requesting changes")
    try:
        get_service().decide(run_id, body)
    except RunStateError as e:
        raise HTTPException(409, str(e)) from e
    return {"ok": True}


@app.post("/api/runs/{run_id}/resume", status_code=202)
def resume(run_id: str):
    try:
        get_service().resume(run_id)
    except RunStateError as e:
        raise HTTPException(409, str(e)) from e
    return {"ok": True}


@app.get("/api/audit")
def audit():
    return get_store().audit_log()


@app.post("/api/reset")
def reset():
    """Clear runs and the execution log (demo convenience). The audit log is append-only and is kept."""
    get_store().reset()
    return {"ok": True}


# ------------------------------------------------------------------ frontend

if FRONTEND.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        f = (FRONTEND / path).resolve()
        if path and f.is_file() and FRONTEND.resolve() in f.parents:
            return FileResponse(f)
        return FileResponse(FRONTEND / "index.html")
