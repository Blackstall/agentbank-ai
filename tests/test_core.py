"""Data, tools, runner, risk rules and knowledge search."""

import hashlib
import re
import sqlite3

import pytest

from agentbank import config, data_gen, risk
from agentbank.knowledge import handbook
from agentbank.runner import OUTAGE_PLAN, ToolRunner
from agentbank.store import get_store
from agentbank.tools import ALL_TOOLS, LLM_FOLLOWUP_TOOLS, TOOLS, ToolInputError, db


def _case(truth, ctype, variant):
    return next(c for c, t in truth.items() if t["case_type"] == ctype and t["variant"] == variant)


# ---------------------------------------------------------------- data


def test_generator_is_deterministic():
    a = data_gen.build(config.DEV_SEED, "", data_gen.DEV_PLAN)
    b = data_gen.build(config.DEV_SEED, "", data_gen.DEV_PLAN)
    digest = lambda x: hashlib.sha256(repr(sorted(x.rows["transactions"])).encode()).hexdigest()
    assert digest(a) == digest(b)
    assert a.truth == b.truth


def test_ground_truth_is_not_in_the_bank_database():
    tables = {r[0] for r in db().execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables == {"customers", "accounts", "counterparties", "transactions", "beneficiaries", "login_events", "cases", "prior_cases"}
    cols = {r[1] for t in tables for r in db().execute(f"PRAGMA table_info({t})")}
    assert not cols & {"variant", "expected_disposition", "expected_indicators", "label", "is_fraud"}


def test_case_mix(truth):
    assert len(truth) == 20
    assert {t["case_type"] for t in truth.values()} == set(data_gen.SCENARIOS)
    assert {t["expected_disposition"] for t in truth.values()} == {"ESCALATE", "REQUEST_INFORMATION", "CLOSE_NO_CONCERN"}


# ---------------------------------------------------------------- tools


def test_every_tool_has_a_schema_and_description():
    for t in ALL_TOOLS:
        assert t.description and t.args_schema is not None
    assert set(LLM_FOLLOWUP_TOOLS) <= set(TOOLS)


def test_bank_database_is_read_only():
    with pytest.raises(sqlite3.OperationalError):
        db().execute("UPDATE accounts SET balance_myr = 0")


def test_account_and_phone_numbers_are_masked():
    for (n,) in db().execute("SELECT account_no_masked FROM accounts"):
        assert re.fullmatch(r"XXXX-XXXX-\d{4}", n)
    for (p,) in db().execute("SELECT registered_phone FROM customers"):
        assert "XXX" in p


def test_unknown_case_raises_input_error():
    with pytest.raises(ToolInputError):
        TOOLS["get_case"].invoke({"case_id": "CASE-999"})


def test_handbook_search_finds_relevant_sections():
    hb = handbook()
    assert hb.search("card dispute minimum handling")[0]["passage_id"].startswith("HB-06")
    assert hb.search("money mule pass-through")[0]["passage_id"].startswith(("HB-04", "HB-02"))
    assert all(p.pid.startswith("HB-") for p in hb.passages)


# ---------------------------------------------------------------- runner


def _runner(faults=None, run_id="T-RUN"):
    return ToolRunner(get_store(), run_id, "test", 0, faults)


def test_runner_assigns_evidence_ids_in_order():
    r = _runner()
    a = r.call("get_case", {"case_id": "CASE-001"})
    b = r.call("search_handbook", {"query": "dormant"})
    assert (a["id"], b["id"]) == ("E1", "E2")


def test_runner_rejects_invalid_arguments_without_retry():
    r = _runner()
    assert r.call("get_transactions", {"account_id": "A-0001", "days": "lots"}) is None
    assert r.calls == 1 and not r.new_evidence and not r.gaps


def test_runner_rejects_tools_outside_the_allow_list():
    r = _runner()
    assert r.call("get_case", {"case_id": "CASE-001"}, allowed=LLM_FOLLOWUP_TOOLS) is None
    assert r.call("transfer_funds", {"amount": 1}) is None


def test_runner_retries_transient_failures_then_records_a_gap():
    r = _runner(OUTAGE_PLAN, run_id="T-OUTAGE")
    ok = r.call("get_login_events", {"customer_id": "C-0001"})  # fails twice, succeeds on the third attempt
    assert ok is not None and ok["id"] == "E1"
    down = r.call("get_prior_cases", {"customer_id": "C-0001"})  # stays down
    assert down is None and len(r.gaps) == 1
    kinds = [e["type"] for e in get_store().events("T-OUTAGE")]
    assert kinds.count("tool_retry") == 4 and "tool_error" in kinds


# ---------------------------------------------------------------- risk rules


def _evidence(case_id):
    from agentbank.agents import data_retrieval

    state = {"case_id": case_id, "run_id": "T-RISK", "options": {}, "evidence": []}
    return data_retrieval(state)["evidence"]


def test_account_takeover_escalates(truth):
    a = risk.assess(_evidence(_case(truth, "account_takeover", "positive")))
    ids = {h.id for h in a.indicators}
    assert {"NEW_DEVICE", "NEW_BENEFICIARY"} <= ids and a.disposition.value == "ESCALATE"


def test_card_disputes_are_never_closed(truth):
    a = risk.assess(_evidence(_case(truth, "card_dispute", "benign")))
    assert a.score < risk.REQUEST_INFO_AT and a.disposition.value == "REQUEST_INFORMATION" and a.policy_notes


def test_established_payee_mitigates_a_large_payment(truth):
    a = risk.assess(_evidence(_case(truth, "large_outbound", "benign")))
    assert {"AMT_SPIKE", "RECURRING_COUNTERPARTY"} <= {h.id for h in a.indicators}
    assert a.disposition.value == "CLOSE_NO_CONCERN"


def test_every_indicator_cites_existing_evidence(truth):
    for cid in truth:
        ev = _evidence(cid)
        ids = {e["id"] for e in ev}
        for h in risk.assess(ev).indicators:
            assert h.evidence_ids and set(h.evidence_ids) <= ids


def test_llm_follow_up_evidence_never_replaces_playbook_evidence(truth):
    """Regression: an LLM re-run of get_counterparty_history with a later cut-off made the triggering payment look like
    an earlier payment and removed FIRST_PAYMENT_TO_PAYEE (found on the held-out set, first LLM run)."""
    ev = _evidence(_case(truth, "account_takeover", "positive"))
    base = risk.assess(ev)
    hist = next(e for e in ev if e["tool"] == "get_counterparty_history")
    llm_copy = {**hist, "id": f"E{len(ev) + 1}", "agent": "risk_analysis", "result": {**hist["result"], "prior_payments_out": 3}}
    after = risk.assess(ev + [llm_copy])
    assert {h.id for h in after.indicators} == {h.id for h in base.indicators}


def test_runner_rejects_schema_valid_but_unusable_arguments():
    """Regression: on the held-out set the LLM sent until="null"; the tool raised ValueError and the follow-up step was lost."""
    r = _runner(run_id="T-NULL")
    assert r.call("get_inbound_sources", {"account_id": "A-0001", "days": 7, "until": "null"}, source="llm") is None
    assert not r.gaps
    err = [e for e in get_store().events("T-NULL") if e["type"] == "tool_error"][0]
    assert err["detail"]["kind"] == "invalid_arguments"
