"""End-to-end workflow: agents, review loop, human-in-the-loop, error recovery, API."""

import copy
import time

import pytest
from fastapi.testclient import TestClient

from agentbank import agents
from agentbank.schemas import HumanDecision
from agentbank.store import get_store


def _case(truth, ctype, variant):
    return next(c for c, t in truth.items() if t["case_type"] == ctype and t["variant"] == variant)


ORDER = ["data_retrieval", "risk_analysis", "knowledge", "case_summary", "review"]


def test_run_reaches_human_approval_with_a_reviewed_summary(service, truth):
    cid = _case(truth, "account_takeover", "positive")
    run_id, st = service.run_sync(cid, {"writer": "template"})
    run = get_store().get_run(run_id)
    assert run["status"] == "awaiting_approval"
    assert st["review"]["passed"] and st["summary"]["risk"]["disposition"] == "ESCALATE"
    started = [e["agent"] for e in get_store().events(run_id) if e["type"] == "agent_start"]
    assert started == ORDER
    routed = [e["detail"]["next"] for e in get_store().events(run_id) if e["type"] == "routing"]
    assert routed == ORDER + ["human_approval"]
    assert all(f["evidence_ids"] for f in st["summary"]["key_findings"])


def test_approve_records_decision_and_executes_nothing(service, truth):
    cid = _case(truth, "large_outbound", "benign")
    run_id, st = service.run_sync(cid, {"writer": "template"}, HumanDecision(decision="approve", reviewer="Test Reviewer"))
    run = get_store().get_run(run_id)
    assert run["status"] == "approved" and run["outcome"] == "approved:CLOSE_NO_CONCERN"
    audit = [a for a in get_store().audit_log() if a["run_id"] == run_id]
    assert len(audit) == 1 and audit[0]["decision"] == "approve"
    final = [e for e in get_store().events(run_id) if e["type"] == "run_complete"][0]
    assert "executed no action" in final["title"]


def test_request_changes_loops_back_and_waits_again(service, truth):
    cid = _case(truth, "mule", "borderline")
    run_id, _ = service.run_sync(cid, {"writer": "template"}, HumanDecision(decision="request_changes", reviewer="R", comment="Add the payer names"))
    st = service.state(run_id)
    assert get_store().get_run(run_id)["status"] == "awaiting_approval"
    assert st["summary_version"] == 2 and st["human_rounds"] == 1
    assert any("Add the payer names" in c for c in st["summary"]["reviewer_comments"])


def test_reject_closes_the_run(service, truth):
    cid = _case(truth, "card_dispute", "positive")
    run_id, _ = service.run_sync(cid, {"writer": "template"}, HumanDecision(decision="reject", reviewer="R", comment="wrong customer"))
    assert get_store().get_run(run_id)["status"] == "rejected"


def test_simulated_outage_is_recovered_or_disclosed(service, truth):
    cid = _case(truth, "account_takeover", "positive")
    run_id, st = service.run_sync(cid, {"writer": "template", "simulate_outage": True})
    kinds = [e["type"] for e in get_store().events(run_id)]
    assert kinds.count("tool_retry") >= 2  # login events recovered after retries
    assert get_store().get_run(run_id)["status"] == "awaiting_approval"
    assert st["data_gaps"] and all(g in st["summary"]["data_gaps"] for g in st["data_gaps"])
    assert any("could not be retrieved" in w for w in st["review"]["warnings"])


def test_llm_writer_failure_falls_back_to_template(service, truth, monkeypatch):
    class Info:
        label = "fake:model"

    monkeypatch.setattr(agents, "_use_llm", lambda state: (object(), Info()))
    monkeypatch.setattr(agents, "_llm_followup", lambda *a: (_ for _ in ()).throw(TimeoutError("LLM timed out")))
    monkeypatch.setattr(agents, "llm_draft", lambda *a: (_ for _ in ()).throw(ValueError("no valid structured output")))
    run_id, st = service.run_sync(_case(truth, "dormant_reactivation", "positive"), {"writer": "auto"})
    kinds = [e["type"] for e in get_store().events(run_id)]
    assert "llm_error" in kinds and "fallback" in kinds
    assert st["summary"]["writer"] == "template" and st["review"]["passed"]


def test_review_loop_sends_a_bad_llm_draft_back(service, truth, monkeypatch):
    """First draft invents an amount and a prohibited action; the review fails it and the second draft passes."""

    class Info:
        label = "fake:model"

    calls = {"n": 0}

    def fake_draft(state, llm, label):
        calls["n"] += 1
        d = agents.template_draft(state)
        if calls["n"] == 1:
            d.key_findings[0].statement = "The customer moved RM 999,999.99 and the account should be frozen immediately."
        return d, {"latency_ms": 1.0}

    monkeypatch.setattr(agents, "_use_llm", lambda state: (object(), Info()))
    monkeypatch.setattr(agents, "_llm_followup", lambda *a: None)
    monkeypatch.setattr(agents, "llm_draft", fake_draft)
    run_id, st = service.run_sync(_case(truth, "large_outbound", "positive"), {"writer": "auto"})
    issues = [e["title"] for e in get_store().events(run_id) if e["type"] == "review_issue"]
    assert any("amount_grounding" in i for i in issues) and any("prohibited_actions" in i for i in issues)
    assert st["summary_version"] == 2 and st["review"]["passed"]


def test_review_checks_catch_specific_problems(service, truth):
    run_id, st = service.run_sync(_case(truth, "account_takeover", "positive"), {"writer": "template"})
    base = copy.deepcopy(st)

    def issues(mut):
        s = copy.deepcopy(base)
        mut(s["summary"])
        return {i.check for i in agents.review_summary(s).issues}

    assert issues(lambda s: s["key_findings"][0].update(evidence_ids=["E999"])) == {"evidence_citations"}
    assert issues(lambda s: s["key_findings"].pop()) == {"indicator_coverage"}
    assert issues(lambda s: s.update(recommended_actions=["CLOSE_NO_FURTHER_ACTION"])) == {"action_policy"}
    assert issues(lambda s: s.update(recommended_actions=["ESCALATE_TO_CARD_DISPUTES"])) == {"action_policy"}
    assert "prohibited_actions" in issues(lambda s: s.update(overview=s["overview"] + " Please block the customer's account."))
    assert "prohibited_actions" in issues(lambda s: s.update(open_questions=["Ask the customer for the OTP they received."]))
    assert issues(lambda s: s["key_findings"][0].update(statement="Unusual amount")) == {"finding_substance"}


# ---------------------------------------------------------------- API


@pytest.fixture(scope="module")
def client():
    from api.main import app

    with TestClient(app) as c:
        yield c


def _wait(client, run_id, status, timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = client.get(f"/api/runs/{run_id}").json()
        if r["run"]["status"] in status:
            return r
        time.sleep(0.1)
    raise AssertionError(f"run did not reach {status}: {r['run']}")


def test_api_full_cycle(client, truth):
    assert client.get("/api/health").json()["status"] == "ok"
    cases = client.get("/api/cases").json()
    assert len(cases) == 20
    cid = _case(truth, "dormant_reactivation", "benign")
    assert client.post(f"/api/cases/{cid}/runs", json={"writer": "template"}).status_code == 202
    run_id = client.get(f"/api/cases/{cid}").json()["runs"][0]["run_id"]
    r = _wait(client, run_id, {"awaiting_approval"})
    assert r["run"]["summary"]["risk"]["disposition"] == "CLOSE_NO_CONCERN"
    ev = client.get(f"/api/runs/{run_id}/evidence").json()
    assert ev["evidence"] and ev["knowledge"]
    assert client.post(f"/api/runs/{run_id}/decision", json={"decision": "request_changes", "reviewer": "QA", "comment": ""}).status_code == 422
    assert client.post(f"/api/runs/{run_id}/decision", json={"decision": "approve", "reviewer": "QA"}).status_code == 202
    _wait(client, run_id, {"approved"})
    assert client.post(f"/api/runs/{run_id}/decision", json={"decision": "approve", "reviewer": "QA"}).status_code == 409
    assert client.post("/api/cases/CASE-999/runs", json={}).status_code == 404


def test_audit_log_is_append_only():
    import sqlite3

    con = get_store().con
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("DELETE FROM audit_log")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("UPDATE audit_log SET decision = 'approve'")
