"""Read-only investigation tools.

Every tool is a LangChain tool with a typed argument schema, so the same functions can be called by
the deterministic playbooks and offered to an LLM for tool calling. None of them can change data: the
database is opened read-only, and there is deliberately no tool that moves money, blocks an account or
contacts a customer.

Account numbers and phone numbers are stored masked in the synthetic bank and returned masked.
"""

from __future__ import annotations

import json
import sqlite3
import statistics
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

from langchain_core.tools import BaseTool, tool

from . import config
from .knowledge import handbook

_local = threading.local()
_db_path: Path = config.BANK_DB


def set_db(path: Path) -> None:
    """Point the tools at another bank database (used by the evaluation on the held-out bank)."""
    global _db_path
    _db_path = Path(path)
    _local.__dict__.clear()


def db() -> sqlite3.Connection:
    con = getattr(_local, "con", None)
    if con is None or getattr(_local, "path", None) != _db_path:
        con = sqlite3.connect(f"file:{_db_path.as_posix()}?mode=ro", uri=True, check_same_thread=False)
        con.row_factory = sqlite3.Row
        _local.con, _local.path = con, _db_path
    return con


def _rows(sql: str, *args) -> list[dict]:
    return [dict(r) for r in db().execute(sql, args).fetchall()]


def _one(sql: str, *args) -> dict | None:
    r = db().execute(sql, args).fetchone()
    return dict(r) if r else None


def _until(until: str | None) -> datetime:
    return datetime.fromisoformat(until) if until else config.AS_OF


class ToolInputError(ValueError):
    """The arguments were well-formed but refer to something that does not exist."""


# ---------------------------------------------------------------- case and customer


@tool
def get_case(case_id: str) -> dict:
    """Get an investigation case: alert reason, customer, account, customer statement and the triggering transactions."""
    case = _one("SELECT * FROM cases WHERE case_id = ?", case_id)
    if not case:
        raise ToolInputError(f"unknown case_id {case_id}")
    ids = json.loads(case.pop("trigger_txn_ids"))
    q = ",".join("?" * len(ids))
    case["trigger_transactions"] = _rows(
        f"""SELECT t.txn_id, t.account_id, t.ts, t.direction, t.amount_myr, t.channel, t.counterparty_id, c.name AS counterparty_name,
                   c.kind AS counterparty_kind, t.description, t.device_id, t.country
            FROM transactions t LEFT JOIN counterparties c USING (counterparty_id) WHERE t.txn_id IN ({q}) ORDER BY t.ts""",
        *ids,
    )
    return case


@tool
def get_customer_profile(customer_id: str) -> dict:
    """Get the customer's profile: segment, occupation, tenure, risk rating and declared expected monthly volume (MYR)."""
    c = _one("SELECT * FROM customers WHERE customer_id = ?", customer_id)
    if not c:
        raise ToolInputError(f"unknown customer_id {customer_id}")
    c["tenure_days"] = (config.AS_OF.date() - datetime.fromisoformat(c["onboarded_date"]).date()).days
    return c


@tool
def get_accounts(customer_id: str) -> dict:
    """List the customer's accounts with masked numbers, status and current balance (MYR)."""
    rows = _rows(
        "SELECT account_id, account_type, account_no_masked, opened_date, status, balance_myr FROM accounts WHERE customer_id = ?", customer_id
    )
    if not rows:
        raise ToolInputError(f"no accounts for customer_id {customer_id}")
    return {"customer_id": customer_id, "accounts": rows}


@tool
def get_prior_cases(customer_id: str) -> dict:
    """List earlier investigation cases for the customer and how they were closed."""
    return {"customer_id": customer_id, "prior_cases": _rows("SELECT * FROM prior_cases WHERE customer_id = ? ORDER BY closed_ts", customer_id)}


# ---------------------------------------------------------------- transactions


@tool
def get_transactions(
    account_id: str,
    days: Annotated[int, "look-back window in days (1-180)"] = 30,
    direction: Literal["in", "out", "any"] = "any",
    until: str | None = None,
) -> dict:
    """List an account's transactions in the look-back window ending at `until` (ISO time; default: now), newest first (max 150 rows)."""
    days = max(1, min(int(days), 180))
    end = _until(until)
    start = end - timedelta(days=days)
    sql = """SELECT t.txn_id, t.ts, t.direction, t.amount_myr, t.channel, t.counterparty_id, c.name AS counterparty_name, c.kind AS counterparty_kind,
                    t.description, t.device_id, t.country
             FROM transactions t LEFT JOIN counterparties c USING (counterparty_id)
             WHERE t.account_id = ? AND t.ts > ? AND t.ts <= ?"""
    args: list = [account_id, start.isoformat(), end.isoformat()]
    if direction != "any":
        sql += " AND t.direction = ?"
        args.append(direction)
    rows = _rows(sql + " ORDER BY t.ts DESC", *args)
    total_in = sum(r["amount_myr"] for r in rows if r["direction"] == "in")
    total_out = sum(r["amount_myr"] for r in rows if r["direction"] == "out")
    return {
        "account_id": account_id,
        "window_days": days,
        "until": end.isoformat(timespec="seconds"),
        "count": len(rows),
        "total_in_myr": round(total_in, 2),
        "total_out_myr": round(total_out, 2),
        "transactions": rows[:150],
        "truncated": len(rows) > 150,
    }


@tool
def get_baseline_stats(account_id: str, until: str | None = None, days: int = 180, exclude_recent_days: int = 14) -> dict:
    """Usual behaviour of an account before the recent period: outbound amount median/p95, monthly volumes and how many distinct payers it normally has."""
    end = _until(until) - timedelta(days=exclude_recent_days)
    start = end - timedelta(days=days)
    rows = _rows(
        "SELECT ts, direction, amount_myr, counterparty_id FROM transactions WHERE account_id = ? AND ts > ? AND ts <= ?",
        account_id,
        start.isoformat(),
        end.isoformat(),
    )
    outs = sorted(r["amount_myr"] for r in rows if r["direction"] == "out")
    ins = [r for r in rows if r["direction"] == "in"]
    months = days / 30.4
    weeks = days / 7
    payers = {r["counterparty_id"] for r in ins}
    weekly_payers = []
    w = start
    while w < end:
        we = w + timedelta(days=7)
        weekly_payers.append(len({r["counterparty_id"] for r in ins if w.isoformat() < r["ts"] <= we.isoformat()}))
        w = we
    monthly_payers = []
    m = start
    while m < end:
        me = m + timedelta(days=30)
        monthly_payers.append(len({r["counterparty_id"] for r in ins if m.isoformat() < r["ts"] <= me.isoformat()}))
        m = me
    return {
        "account_id": account_id,
        "period_start": start.date().isoformat(),
        "period_end": end.date().isoformat(),
        "transactions": len(rows),
        "outbound_count": len(outs),
        "outbound_median_myr": round(statistics.median(outs), 2) if outs else None,
        "outbound_p95_myr": round(outs[int(0.95 * (len(outs) - 1))], 2) if outs else None,
        "outbound_max_myr": round(outs[-1], 2) if outs else None,
        "avg_monthly_in_myr": round(sum(r["amount_myr"] for r in ins) / months, 2),
        "avg_monthly_out_myr": round(sum(outs) / months, 2),
        "distinct_payers": len(payers),
        "avg_distinct_payers_per_week": round(sum(weekly_payers) / max(len(weekly_payers), 1), 2) if weeks else 0,
        "avg_distinct_payers_per_30_days": round(sum(monthly_payers) / max(len(monthly_payers), 1), 2),
    }


@tool
def get_inbound_sources(account_id: str, days: int = 7, until: str | None = None) -> dict:
    """Who sent money to the account in the window: distinct payers, totals, and first/last inbound times."""
    end = _until(until)
    start = end - timedelta(days=days)
    rows = _rows(
        """SELECT t.ts, t.amount_myr, t.counterparty_id, c.name, c.kind FROM transactions t LEFT JOIN counterparties c USING (counterparty_id)
                    WHERE t.account_id = ? AND t.direction = 'in' AND t.ts > ? AND t.ts <= ? ORDER BY t.ts""",
        account_id,
        start.isoformat(),
        end.isoformat(),
    )
    by: dict[str, dict] = {}
    for r in rows:
        e = by.setdefault(
            r["counterparty_id"], {"counterparty_id": r["counterparty_id"], "name": r["name"], "kind": r["kind"], "count": 0, "total_myr": 0.0}
        )
        e["count"] += 1
        e["total_myr"] = round(e["total_myr"] + r["amount_myr"], 2)
    return {
        "account_id": account_id,
        "window_days": days,
        "until": end.isoformat(timespec="seconds"),
        "inbound_count": len(rows),
        "distinct_payers": len(by),
        "total_in_myr": round(sum(r["amount_myr"] for r in rows), 2),
        "first_inbound_ts": rows[0]["ts"] if rows else None,
        "last_inbound_ts": rows[-1]["ts"] if rows else None,
        "payers": sorted(by.values(), key=lambda x: -x["total_myr"])[:25],
    }


@tool
def get_counterparty_history(account_id: str, counterparty_id: str, before: str) -> dict:
    """How often this account paid or was paid by a counterparty before a given time (ISO). Shows whether a payee is established."""
    rows = _rows(
        "SELECT direction, amount_myr, ts FROM transactions WHERE account_id = ? AND counterparty_id = ? AND ts < ? ORDER BY ts",
        account_id,
        counterparty_id,
        before,
    )
    cp = _one("SELECT name, kind, bank FROM counterparties WHERE counterparty_id = ?", counterparty_id)
    if not cp:
        raise ToolInputError(f"unknown counterparty_id {counterparty_id}")
    outs = [r for r in rows if r["direction"] == "out"]
    return {
        "account_id": account_id,
        "counterparty_id": counterparty_id,
        **cp,
        "prior_payments_out": len(outs),
        "prior_total_out_myr": round(sum(r["amount_myr"] for r in outs), 2),
        "prior_payments_in": len(rows) - len(outs),
        "first_seen": rows[0]["ts"] if rows else None,
    }


@tool
def get_counterparty_network(counterparty_id: str, days: int = 30, until: str | None = None) -> dict:
    """How many different customers of the bank sent money to this counterparty recently. Many unrelated senders to one person can indicate a collection account."""
    end = _until(until)
    start = end - timedelta(days=days)
    cp = _one("SELECT name, kind, bank FROM counterparties WHERE counterparty_id = ?", counterparty_id)
    if not cp:
        raise ToolInputError(f"unknown counterparty_id {counterparty_id}")
    rows = _rows(
        """SELECT a.customer_id, COUNT(*) n, SUM(t.amount_myr) total FROM transactions t JOIN accounts a USING (account_id)
                    WHERE t.counterparty_id = ? AND t.direction = 'out' AND t.ts > ? AND t.ts <= ? GROUP BY a.customer_id""",
        counterparty_id,
        start.isoformat(),
        end.isoformat(),
    )
    return {
        "counterparty_id": counterparty_id,
        **cp,
        "window_days": days,
        "distinct_sending_customers": len(rows),
        "senders": [{"customer_id": r["customer_id"], "payments": r["n"], "total_myr": round(r["total"], 2)} for r in rows],
    }


# ---------------------------------------------------------------- access, devices, beneficiaries


@tool
def get_login_events(customer_id: str, days: int = 14, until: str | None = None) -> dict:
    """Digital-banking events (logins, password resets, device registrations, reactivations) with the date each device was first seen."""
    end = _until(until)
    start = end - timedelta(days=days)
    events = _rows(
        "SELECT ts, event_type, device_id, ip_country, channel, success FROM login_events WHERE customer_id = ? AND ts > ? AND ts <= ? ORDER BY ts",
        customer_id,
        start.isoformat(),
        end.isoformat(),
    )
    first_seen = {
        r["device_id"]: r["first"]
        for r in _rows("SELECT device_id, MIN(ts) first FROM login_events WHERE customer_id = ? GROUP BY device_id", customer_id)
    }
    devices = sorted({e["device_id"] for e in events})
    counts: dict[str, int] = {}
    for e in events:
        counts[e["event_type"]] = counts.get(e["event_type"], 0) + 1
    return {
        "customer_id": customer_id,
        "window_days": days,
        "until": end.isoformat(timespec="seconds"),
        "event_counts": counts,
        "devices": [{"device_id": d, "first_seen": first_seen.get(d)} for d in devices],
        "non_routine_events": [e for e in events if e["event_type"] != "login" or e["ip_country"] != "MY"][:40],
    }


@tool
def get_beneficiaries(customer_id: str) -> dict:
    """The customer's saved payees with the time each was added."""
    rows = _rows(
        """SELECT b.counterparty_id, c.name, c.kind, c.bank, b.nickname, b.added_ts FROM beneficiaries b
                    JOIN counterparties c USING (counterparty_id) WHERE b.customer_id = ? ORDER BY b.added_ts DESC""",
        customer_id,
    )
    return {"customer_id": customer_id, "count": len(rows), "beneficiaries": rows}


@tool
def get_card_history(account_id: str, before: str, days: int = 180) -> dict:
    """Usual card behaviour before a time (ISO): devices used for online purchases, countries and merchants, with counts."""
    end = datetime.fromisoformat(before)
    start = end - timedelta(days=days)
    rows = _rows(
        """SELECT t.channel, t.device_id, t.country, c.name merchant FROM transactions t LEFT JOIN counterparties c USING (counterparty_id)
                    WHERE t.account_id = ? AND t.ts > ? AND t.ts < ? AND t.channel LIKE 'card%'""",
        account_id,
        start.isoformat(),
        end.isoformat(),
    )

    def tally(key):
        out: dict[str, int] = {}
        for r in rows:
            if r[key]:
                out[r[key]] = out.get(r[key], 0) + 1
        return dict(sorted(out.items(), key=lambda kv: -kv[1]))

    return {
        "account_id": account_id,
        "window_days": days,
        "card_transactions": len(rows),
        "online_devices": tally("device_id"),
        "countries": tally("country"),
        "merchants": tally("merchant"),
    }


@tool
def get_account_activity(account_id: str, until: str | None = None, recent_days: int = 30) -> dict:
    """Activity gap check: the last transaction before the recent period and how long the account was inactive before activity resumed."""
    end = _until(until)
    recent_start = end - timedelta(days=recent_days)
    acc = _one("SELECT account_id, account_type, status, opened_date, balance_myr FROM accounts WHERE account_id = ?", account_id)
    if not acc:
        raise ToolInputError(f"unknown account_id {account_id}")
    last_before = _one("SELECT MAX(ts) ts FROM transactions WHERE account_id = ? AND ts <= ?", account_id, recent_start.isoformat())["ts"]
    first_recent = _one(
        "SELECT MIN(ts) ts FROM transactions WHERE account_id = ? AND ts > ? AND ts <= ?", account_id, recent_start.isoformat(), end.isoformat()
    )["ts"]
    gap = None
    if first_recent:
        ref = datetime.fromisoformat(last_before) if last_before else datetime.fromisoformat(acc["opened_date"])
        gap = (datetime.fromisoformat(first_recent) - ref).days
    return {**acc, "last_activity_before_recent_period": last_before, "first_recent_activity": first_recent, "inactive_days_before_resumption": gap}


# ---------------------------------------------------------------- knowledge


@tool
def search_handbook(query: str, k: int = 3) -> dict:
    """Search the fictional demo operations handbook. Returns the most relevant passages with section ids for citation."""
    return {"query": query, "results": handbook().search(query, k=max(1, min(int(k), 5)))}


ALL_TOOLS: list[BaseTool] = [
    get_case,
    get_customer_profile,
    get_accounts,
    get_prior_cases,
    get_transactions,
    get_baseline_stats,
    get_inbound_sources,
    get_counterparty_history,
    get_counterparty_network,
    get_login_events,
    get_beneficiaries,
    get_card_history,
    get_account_activity,
    search_handbook,
]
TOOLS: dict[str, BaseTool] = {t.name: t for t in ALL_TOOLS}

# Offered to the LLM for optional follow-up questions. All read-only.
LLM_FOLLOWUP_TOOLS = [
    "get_transactions",
    "get_counterparty_history",
    "get_counterparty_network",
    "get_inbound_sources",
    "get_login_events",
    "get_prior_cases",
    "get_card_history",
]
