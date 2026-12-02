"""Risk indicator engine (fictional rules from handbook HB-02).

Deterministic on purpose: the indicators and the disposition must be reproducible and auditable, so
they are computed from tool evidence by code. The LLM, when one is configured, explains these results
in the case summary but cannot change them.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from .schemas import Disposition, IndicatorHit, RiskAssessment

WEIGHTS = {
    "AMT_SPIKE": 30,
    "NEW_BENEFICIARY": 25,
    "FIRST_PAYMENT_TO_PAYEE": 15,
    "NEW_DEVICE": 20,
    "CREDENTIAL_CHANGE": 25,
    "FOREIGN_LOGIN": 15,
    "BALANCE_DRAIN": 20,
    "RAPID_PASS_THROUGH": 35,
    "MANY_INBOUND_SOURCES": 20,
    "PROFILE_MISMATCH": 15,
    "DORMANT_REACTIVATION": 25,
    "SHARED_BENEFICIARY": 25,
    "CARD_NEW_DEVICE": 50,
    "CARD_FOREIGN": 20,
    "CARD_NEW_MERCHANTS": 10,
    "CARD_RAPID_SERIES": 15,
    "RECURRING_COUNTERPARTY": -25,
    "ESTABLISHED_INBOUND_PATTERN": -20,
    "BRANCH_VERIFIED": -25,
    "CARD_USUAL_DEVICE": -20,
    "PRIOR_CASE_CLEARED": -10,
}
NAMES = {
    "AMT_SPIKE": "Unusual amount",
    "NEW_BENEFICIARY": "New beneficiary",
    "FIRST_PAYMENT_TO_PAYEE": "First payment to payee",
    "NEW_DEVICE": "New device",
    "CREDENTIAL_CHANGE": "Credential change",
    "FOREIGN_LOGIN": "Foreign login",
    "BALANCE_DRAIN": "Balance drain",
    "RAPID_PASS_THROUGH": "Rapid pass-through",
    "MANY_INBOUND_SOURCES": "Many inbound sources",
    "PROFILE_MISMATCH": "Profile mismatch",
    "DORMANT_REACTIVATION": "Dormant reactivation",
    "SHARED_BENEFICIARY": "Shared beneficiary",
    "CARD_NEW_DEVICE": "Card used on new device",
    "CARD_FOREIGN": "Card used in new country",
    "CARD_NEW_MERCHANTS": "New merchants",
    "CARD_RAPID_SERIES": "Rapid series of card payments",
    "RECURRING_COUNTERPARTY": "Established payee",
    "ESTABLISHED_INBOUND_PATTERN": "Established pattern of many payers",
    "BRANCH_VERIFIED": "Branch-verified reactivation",
    "CARD_USUAL_DEVICE": "Customer's usual device",
    "PRIOR_CASE_CLEARED": "Earlier case cleared",
}
ESCALATE_AT = 60
REQUEST_INFO_AT = 25
WINDOW_H = 72


def rm(x: float) -> str:
    return f"RM {x:,.2f}"


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s)


class EvidenceIndex:
    def __init__(self, items: list[dict]):
        self.items = [e for e in items if e.get("ok")]

    def latest(self, tool: str, **match) -> dict | None:
        """Most recent matching evidence, preferring the playbook's (Data Retrieval) lookups.

        LLM follow-up lookups may use different windows or cut-off times (for example a `before` time that includes the
        triggering payment itself), so they only fill gaps the playbook left; they never replace its evidence.
        """
        found = [e for e in self.items if e["tool"] == tool and all(e["args"].get(k) == v for k, v in match.items())]
        playbook = [e for e in found if e.get("agent", "data_retrieval") == "data_retrieval"]
        return (playbook or found or [None])[-1]


def disposition_for(score: int, case_type: str) -> tuple[Disposition, list[str]]:
    notes = []
    if score >= ESCALATE_AT:
        d = Disposition.ESCALATE
    elif score >= REQUEST_INFO_AT:
        d = Disposition.REQUEST_INFORMATION
    else:
        d = Disposition.CLOSE_NO_CONCERN
    if case_type == "card_dispute" and d == Disposition.CLOSE_NO_CONCERN:
        d = Disposition.REQUEST_INFORMATION
        notes.append(
            "Card disputes are never closed without contacting the customer (HB-06 §1), so the disposition is raised to REQUEST_INFORMATION."
        )
    return d, notes


def assess(evidence: list[dict]) -> RiskAssessment:
    ev = EvidenceIndex(evidence)
    case_e = ev.latest("get_case")
    if not case_e:
        raise ValueError("case evidence missing")
    case = case_e["result"]
    ctype, acc, cid = case["case_type"], case["account_id"], case["customer_id"]
    trig = case["trigger_transactions"]
    outs = [t for t in trig if t["direction"] == "out"]
    first_ts = min(_t(t["ts"]) for t in trig)
    hits: list[IndicatorHit] = []
    skipped: list[str] = []
    deferred: list = []

    def hit(iid: str, detail: str, *eids: str) -> None:
        w = WEIGHTS[iid]
        hits.append(
            IndicatorHit(
                id=iid,
                name=NAMES[iid],
                kind="mitigating" if w < 0 else "aggravating",
                weight=w,
                detail=detail,
                evidence_ids=sorted(set(eids), key=lambda x: int(x[1:])),
            )
        )

    def need(tool: str, *names: str, **match) -> dict | None:
        e = ev.latest(tool, **match)
        if e is None:
            skipped.extend(n for n in names if n not in skipped)
        return e

    is_card = ctype == "card_dispute"

    # ---- amount and payees (account payments)
    if outs and not is_card:
        base = need("get_baseline_stats", "AMT_SPIKE", account_id=acc)
        if base and base["result"]["outbound_median_myr"]:
            med = base["result"]["outbound_median_myr"]
            big = max(outs, key=lambda t: t["amount_myr"])
            if big["amount_myr"] >= max(5 * med, 5000):
                hit(
                    "AMT_SPIKE",
                    f"{rm(big['amount_myr'])} on {big['ts'][:10]} is {big['amount_myr'] / med:.1f} times the usual outbound median of {rm(med)}.",
                    case_e["id"],
                    base["id"],
                )
        bens = need("get_beneficiaries", "NEW_BENEFICIARY", customer_id=cid)
        cps = sorted({t["counterparty_id"] for t in outs})
        if bens:
            added = {b["counterparty_id"]: b for b in bens["result"]["beneficiaries"]}
            for cp in cps:
                b = added.get(cp)
                pay = min(_t(t["ts"]) for t in outs if t["counterparty_id"] == cp)
                if b and timedelta(0) <= pay - _t(b["added_ts"]) < timedelta(hours=WINDOW_H):
                    hrs = (pay - _t(b["added_ts"])).total_seconds() / 3600
                    hit(
                        "NEW_BENEFICIARY",
                        f"Payee {b['name']} ({cp}) was added {hrs:.1f} hours before the first payment to it.",
                        case_e["id"],
                        bens["id"],
                    )
                    break
        histories = [
            need("get_counterparty_history", "FIRST_PAYMENT_TO_PAYEE", "RECURRING_COUNTERPARTY", account_id=acc, counterparty_id=cp) for cp in cps
        ]
        if histories and all(histories):
            firsts = [h for h in histories if h["result"]["prior_payments_out"] == 0]
            if firsts:
                h = firsts[0]["result"]
                hit(
                    "FIRST_PAYMENT_TO_PAYEE",
                    f"The account had never paid {h['name']} ({h['counterparty_id']}) before.",
                    case_e["id"],
                    *[f["id"] for f in firsts],
                )
            if all(h["result"]["prior_payments_out"] >= 3 for h in histories):
                deferred.append(
                    lambda: hit(
                        "RECURRING_COUNTERPARTY",
                        "All triggering payments went to established payees: "
                        + "; ".join(f"{h['result']['name']} paid {h['result']['prior_payments_out']} times before" for h in histories)
                        + ".",
                        case_e["id"],
                        *[h["id"] for h in histories],
                    )
                )
        for cp in cps:
            net = ev.latest("get_counterparty_network", counterparty_id=cp)
            if net and net["result"]["kind"] == "person" and net["result"]["distinct_sending_customers"] >= 2:
                hit(
                    "SHARED_BENEFICIARY",
                    f"{net['result']['name']} ({cp}) received money from {net['result']['distinct_sending_customers']} different "
                    f"customers in the last {net['result']['window_days']} days.",
                    net["id"],
                )
                break
        accs = need("get_accounts", "BALANCE_DRAIN", customer_id=cid)
        if accs:
            bal = next((a["balance_myr"] for a in accs["result"]["accounts"] if a["account_id"] == acc), None)
            total = sum(t["amount_myr"] for t in outs)
            if bal is not None and total / (bal + total) >= 0.7:
                hit(
                    "BALANCE_DRAIN",
                    f"The triggering payments total {rm(total)}, {total / (bal + total):.0%} of the funds available; the balance is now {rm(bal)}.",
                    case_e["id"],
                    accs["id"],
                )

    # ---- access: devices, credentials, location
    if not is_card:
        logins = need("get_login_events", "NEW_DEVICE", "CREDENTIAL_CHANGE", "FOREIGN_LOGIN", "BRANCH_VERIFIED", customer_id=cid)
        if logins:
            lo = first_ts - timedelta(hours=WINDOW_H)
            r = logins["result"]
            new_devs = [d for d in r["devices"] if d["first_seen"] and lo <= _t(d["first_seen"]) <= first_ts and d["device_id"] != "BRANCH"]
            if new_devs:
                d = new_devs[0]
                hrs = (first_ts - _t(d["first_seen"])).total_seconds() / 3600
                hit("NEW_DEVICE", f"Device {d['device_id']} was first seen {hrs:.1f} hours before the activity.", logins["id"])
            events = r["non_routine_events"]
            cred = [e for e in events if e["event_type"] in ("password_reset", "phone_change") and lo <= _t(e["ts"]) <= first_ts]
            if cred:
                hit(
                    "CREDENTIAL_CHANGE",
                    f"{cred[0]['event_type'].replace('_', ' ').capitalize()} at {cred[0]['ts']} from device {cred[0]['device_id']}.",
                    logins["id"],
                )
            foreign = [e for e in events if e["ip_country"] not in ("MY", None) and lo <= _t(e["ts"]) <= first_ts]
            if foreign:
                hit(
                    "FOREIGN_LOGIN",
                    f"{foreign[0]['event_type'].replace('_', ' ').capitalize()} from {foreign[0]['ip_country']} at {foreign[0]['ts']}.",
                    logins["id"],
                )
            branch = [e for e in events if e["event_type"] == "branch_reactivation"]
            if branch:
                hit("BRANCH_VERIFIED", f"The account was reactivated at a branch on {branch[0]['ts'][:10]}.", logins["id"])

    # ---- flows: pass-through, payers, profile
    inbound = ev.latest("get_inbound_sources", account_id=acc)
    txs = ev.latest("get_transactions", account_id=acc)
    base = ev.latest("get_baseline_stats", account_id=acc)
    if inbound and txs:
        # Regular income (salary) is excluded: the question is whether money from other parties passes straight through.
        lo = _t(inbound["result"]["until"]) - timedelta(days=inbound["result"]["window_days"])
        ins = [t for t in txs["result"]["transactions"] if t["direction"] == "in" and _t(t["ts"]) > lo and t["counterparty_kind"] != "employer"]
        total_in = sum(t["amount_myr"] for t in ins)
        if total_in >= 2000:
            f_in, l_in = min(_t(t["ts"]) for t in ins), max(_t(t["ts"]) for t in ins)
            out48 = sum(
                t["amount_myr"] for t in txs["result"]["transactions"] if t["direction"] == "out" and f_in < _t(t["ts"]) <= l_in + timedelta(hours=48)
            )
            ratio = out48 / total_in
            if ratio >= 0.7:
                hit(
                    "RAPID_PASS_THROUGH",
                    f"{rm(out48)} ({ratio:.0%}) of {rm(total_in)} received from other parties (excluding salary) was sent out within 48 hours "
                    "of the last inbound payment.",
                    inbound["id"],
                    txs["id"],
                )
    if inbound and base:
        usual = base["result"]["avg_distinct_payers_per_week"] * inbound["result"]["window_days"] / 7
        n = inbound["result"]["distinct_payers"]
        if n >= 8 and n >= 3 * usual:
            hit(
                "MANY_INBOUND_SOURCES",
                f"{n} distinct payers in {inbound['result']['window_days']} days, against about {usual:.1f} usually.",
                inbound["id"],
                base["id"],
            )
        if base["result"]["avg_distinct_payers_per_30_days"] >= 10:
            hit(
                "ESTABLISHED_INBOUND_PATTERN",
                f"The account normally receives money from about {base['result']['avg_distinct_payers_per_30_days']:.0f} distinct payers a month.",
                base["id"],
            )
    prof = ev.latest("get_customer_profile", customer_id=cid)
    if prof and txs and not is_card and txs["result"]["window_days"] >= 30:
        vol = txs["result"]["total_in_myr"] + txs["result"]["total_out_myr"]
        exp = prof["result"]["expected_monthly_volume_myr"]
        if exp and vol > 3 * exp:
            hit(
                "PROFILE_MISMATCH",
                f"{rm(vol)} moved in the last 30 days against a declared expected monthly volume of {rm(exp)}.",
                prof["id"],
                txs["id"],
            )
    act = ev.latest("get_account_activity", account_id=acc)
    if act and (act["result"]["inactive_days_before_resumption"] or 0) >= 300:
        hit(
            "DORMANT_REACTIVATION",
            f"No transactions for {act['result']['inactive_days_before_resumption']} days before activity resumed on "
            f"{act['result']['first_recent_activity'][:10]}.",
            act["id"],
        )

    # ---- cards
    if is_card:
        card = need("get_card_history", "CARD_NEW_DEVICE", "CARD_FOREIGN", "CARD_NEW_MERCHANTS", "CARD_USUAL_DEVICE", account_id=acc)
        if card:
            h = card["result"]
            devs = {t["device_id"] for t in trig if t["device_id"]}
            unknown = sorted(d for d in devs if d not in h["online_devices"])
            if unknown:
                hit(
                    "CARD_NEW_DEVICE",
                    f"Disputed payments were made from device {', '.join(unknown)}, never used with this card before.",
                    case_e["id"],
                    card["id"],
                )
            elif devs and all(h["online_devices"].get(d, 0) >= 3 for d in devs):
                d = sorted(devs)[0]
                hit(
                    "CARD_USUAL_DEVICE",
                    f"Disputed payments came from device {d}, used {h['online_devices'][d]} times for online card payments before.",
                    case_e["id"],
                    card["id"],
                )
            countries = sorted({t["country"] for t in trig} - set(h["countries"]))
            if countries:
                hit(
                    "CARD_FOREIGN",
                    f"Disputed payments were made in {', '.join(countries)}, where the card had not been used before.",
                    case_e["id"],
                    card["id"],
                )
            new_m = sorted({t["counterparty_name"] for t in trig} - set(h["merchants"]))
            if new_m:
                hit("CARD_NEW_MERCHANTS", f"Merchants never used with this card before: {', '.join(new_m)}.", case_e["id"], card["id"])
        times = sorted(_t(t["ts"]) for t in trig)
        if any(sum(1 for x in times if s <= x <= s + timedelta(hours=2)) >= 3 for s in times):
            hit(
                "CARD_RAPID_SERIES",
                f"{len(times)} disputed payments between {times[0].strftime('%H:%M')} and {times[-1].strftime('%H:%M')} on "
                f"{times[0].date().isoformat()}.",
                case_e["id"],
            )

    prior = ev.latest("get_prior_cases", customer_id=cid)
    if prior and any(p["outcome"] == "closed_no_concern" for p in prior["result"]["prior_cases"]):
        p = next(p for p in prior["result"]["prior_cases"] if p["outcome"] == "closed_no_concern")
        hit(
            "PRIOR_CASE_CLEARED", f"Earlier case {p['prior_case_id']} ({p['case_type']}) was closed with no concern on {p['closed_ts']}.", prior["id"]
        )

    # An established payee mitigates payment-diversion risk, not questions about where the money came from.
    if not {"RAPID_PASS_THROUGH", "DORMANT_REACTIVATION"} & {h.id for h in hits}:
        for f in deferred:
            f()

    score = sum(h.weight for h in hits)
    disposition, notes = disposition_for(score, ctype)
    return RiskAssessment(score=score, disposition=disposition, indicators=hits, policy_notes=notes, not_evaluated=skipped)
