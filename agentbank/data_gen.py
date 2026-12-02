"""Synthetic bank generator.

Builds a small, fictional retail and SME bank in SQLite: customers, accounts, counterparties,
transactions, saved beneficiaries, login events, investigation cases and prior cases. Each case is
created by injecting a scenario on top of a normal customer history. The ground truth (scenario,
variant, expected disposition, indicators that the injected facts should trigger) goes to a
separate JSON file, never into the database, so the agents cannot see it.

All names, thresholds and patterns are invented for this demo. They are not any bank's data or rules.

    python -m agentbank.data_gen            # dev bank (UI + development) and held-out test bank
"""

from __future__ import annotations

import json
import random
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE customers (
  customer_id TEXT PRIMARY KEY, name TEXT, segment TEXT, occupation TEXT, onboarded_date TEXT,
  risk_rating TEXT, city TEXT, expected_monthly_volume_myr REAL, registered_phone TEXT);
CREATE TABLE accounts (
  account_id TEXT PRIMARY KEY, customer_id TEXT, account_type TEXT, account_no_masked TEXT,
  opened_date TEXT, status TEXT, balance_myr REAL);
CREATE TABLE counterparties (
  counterparty_id TEXT PRIMARY KEY, name TEXT, kind TEXT, bank TEXT);
CREATE TABLE transactions (
  txn_id TEXT PRIMARY KEY, account_id TEXT, ts TEXT, direction TEXT, amount_myr REAL, channel TEXT,
  counterparty_id TEXT, description TEXT, device_id TEXT, country TEXT);
CREATE TABLE beneficiaries (
  customer_id TEXT, counterparty_id TEXT, nickname TEXT, added_ts TEXT,
  PRIMARY KEY (customer_id, counterparty_id));
CREATE TABLE login_events (
  event_id TEXT PRIMARY KEY, customer_id TEXT, ts TEXT, event_type TEXT, device_id TEXT,
  ip_country TEXT, channel TEXT, success INTEGER);
CREATE TABLE cases (
  case_id TEXT PRIMARY KEY, case_type TEXT, opened_ts TEXT, customer_id TEXT, account_id TEXT,
  alert_reason TEXT, priority TEXT, trigger_txn_ids TEXT, customer_statement TEXT);
CREATE TABLE prior_cases (
  prior_case_id TEXT PRIMARY KEY, customer_id TEXT, case_type TEXT, closed_ts TEXT, outcome TEXT, note TEXT);
CREATE INDEX ix_tx_account_ts ON transactions(account_id, ts);
CREATE INDEX ix_tx_cp ON transactions(counterparty_id, ts);
CREATE INDEX ix_login_customer ON login_events(customer_id, ts);
"""

FIRST = [
    "Aiman",
    "Nurul",
    "Wei Ling",
    "Hafiz",
    "Priya",
    "Kumar",
    "Siti",
    "Jun Hao",
    "Farah",
    "Daniel",
    "Mei Xin",
    "Arjun",
    "Aisyah",
    "Ravi",
    "Hui Min",
    "Amirul",
    "Kavitha",
    "Zul",
    "Li Na",
    "Imran",
    "Shalini",
    "Ken",
    "Liyana",
    "Vinod",
]
LAST = [
    "Rahman",
    "Tan",
    "Lim",
    "Ismail",
    "Raj",
    "Wong",
    "Abdullah",
    "Ng",
    "Hassan",
    "Chong",
    "Krishnan",
    "Yusof",
    "Lee",
    "Osman",
    "Pillai",
    "Teo",
    "Hamid",
    "Goh",
    "Nair",
    "Salleh",
]
BIZ_A = ["Sinar", "Mega", "Bintang", "Harmoni", "Cahaya", "Gemilang", "Murni", "Pelangi", "Teratai", "Delima", "Seri", "Jaya"]
BIZ_B = ["Trading", "Logistics", "Fabrication", "Foods", "Engineering", "Printing", "Supplies", "Interiors", "Agro", "Tech Services"]
CITIES = ["Kuala Lumpur", "Petaling Jaya", "Shah Alam", "Johor Bahru", "Penang", "Ipoh", "Kuching", "Kota Kinabalu", "Melaka", "Seremban"]
OCC_IND = ["Teacher", "Engineer", "Nurse", "Sales executive", "Accountant", "Civil servant", "Technician", "Graphic designer", "Pharmacist"]
FOREIGN = ["SG", "TH", "ID", "VN", "PH", "GB", "US", "NL"]
BANKS = ["Bank A", "Bank B", "Bank C", "Bank D", "Bank E", "Bank F"]
BILLERS = ["Electricity bill (demo)", "Water bill (demo)", "Mobile plan (demo)", "Home broadband (demo)", "Life insurance premium (demo)"]
MERCHANTS = [
    "Grocer Mart",
    "Kopi Corner",
    "Petrol Station 21",
    "Bookshop Ilmu",
    "Pharmacy Sihat",
    "Cinema Plaza",
    "Kedai Elektrik Maju",
    "Fashion Lane",
    "Noodle House",
    "Sports Depot",
    "Hardware Hub",
    "Bakery Roti Emas",
]
ECOM = ["ShopFast Online", "StreamBox Subscription", "eTicket Express", "GadgetBay Online", "TravelNow Booking", "CloudGames Store"]
FOREIGN_ECOM = ["LuxWatch Global", "CryptoGift Cards Ltd", "Electro Outlet EU", "Prime Voucher Hub", "QuickTopUp Intl", "Gamer Credits XYZ"]


def _r2(x: float) -> float:
    return round(float(x), 2)


@dataclass
class Persona:
    cid: str
    segment: str
    savings: str
    card: str | None
    device: str
    payees: list[str] = field(default_factory=list)  # existing saved beneficiaries
    suppliers: list[str] = field(default_factory=list)
    merchants: list[str] = field(default_factory=list)
    salary: float = 0.0


class Builder:
    def __init__(self, seed: int, prefix: str):
        self.rng = random.Random(seed)
        self.prefix = prefix
        self.rows: dict[str, list[tuple]] = {
            k: [] for k in ["customers", "accounts", "counterparties", "transactions", "beneficiaries", "login_events", "cases", "prior_cases"]
        }
        self.n: dict[str, int] = {}
        self.truth: list[dict] = []
        self.billers = [self.counterparty(n, "biller") for n in BILLERS]
        self.merchant_cps = {m: self.counterparty(m, "merchant") for m in MERCHANTS + ECOM + FOREIGN_ECOM}
        # A few "collector" accounts that receive funds from several unrelated victims or mules.
        self.collectors = [self.counterparty(self.person_name(), "person") for _ in range(2)]

    # ---------- ids and basic rows ----------
    def next_id(self, kind: str, width: int = 5) -> str:
        self.n[kind] = self.n.get(kind, 0) + 1
        return f"{kind}-{self.n[kind]:0{width}d}"

    def person_name(self) -> str:
        return f"{self.rng.choice(FIRST)} {self.rng.choice(LAST)}"

    def biz_name(self) -> str:
        return f"{self.rng.choice(BIZ_A)} {self.rng.choice(BIZ_B)} Sdn Bhd (fictional)"

    def counterparty(self, name: str, kind: str) -> str:
        cp = self.next_id("CP")
        self.rows["counterparties"].append((cp, name, kind, self.rng.choice(BANKS)))
        return cp

    def device(self) -> str:
        return f"DEV-{self.rng.randrange(16**6):06X}"

    def customer(self, segment: str, occupation: str, onboarded: datetime, expected: float, risk: str = "low") -> str:
        cid = self.next_id(f"{self.prefix}C", 4)
        name = self.biz_name() if segment == "sme" else self.person_name()
        phone = f"01{self.rng.randint(0, 9)}-XXX {self.rng.randint(1000, 9999)}"
        self.rows["customers"].append(
            (cid, name, segment, occupation, onboarded.date().isoformat(), risk, self.rng.choice(CITIES), _r2(expected), phone)
        )
        return cid

    def account(self, cid: str, kind: str, opened: datetime, status: str = "active", balance: float = 0.0) -> str:
        aid = self.next_id(f"{self.prefix}A", 4)
        masked = f"XXXX-XXXX-{self.rng.randint(1000, 9999)}"
        self.rows["accounts"].append((aid, cid, kind, masked, opened.date().isoformat(), status, _r2(balance)))
        return aid

    def set_balance(self, aid: str, balance: float) -> None:
        rows = self.rows["accounts"]
        for i, r in enumerate(rows):
            if r[0] == aid:
                rows[i] = (*r[:6], _r2(balance))

    def txn(
        self, aid: str, ts: datetime, direction: str, amount: float, channel: str, cp: str, desc: str, device: str | None = None, country: str = "MY"
    ) -> str:
        tid = self.next_id(f"{self.prefix}T", 6)
        self.rows["transactions"].append((tid, aid, ts.isoformat(timespec="seconds"), direction, _r2(amount), channel, cp, desc, device, country))
        return tid

    def beneficiary(self, cid: str, cp: str, added: datetime, nickname: str = "") -> None:
        self.rows["beneficiaries"].append((cid, cp, nickname, added.isoformat(timespec="seconds")))

    def login(self, cid: str, ts: datetime, event: str, device: str, country: str = "MY", channel: str = "mobile_app", success: int = 1) -> None:
        self.rows["login_events"].append((self.next_id("EV", 6), cid, ts.isoformat(timespec="seconds"), event, device, country, channel, success))

    def prior_case(self, cid: str, case_type: str, closed: datetime, outcome: str, note: str) -> None:
        self.rows["prior_cases"].append((self.next_id("PC", 4), cid, case_type, closed.date().isoformat(), outcome, note))

    # ---------- time helpers ----------
    def at(self, day: datetime, lo: int = 8, hi: int = 22) -> datetime:
        return day.replace(hour=self.rng.randint(lo, hi - 1), minute=self.rng.randint(0, 59), second=self.rng.randint(0, 59))

    def days(self, start: datetime, end: datetime):
        d = start.replace(hour=0, minute=0, second=0)
        while d < end:
            yield d
            d += timedelta(days=1)

    # ---------- normal histories ----------
    def individual(
        self,
        start: datetime,
        end: datetime,
        *,
        occupation: str | None = None,
        salary: float | None = None,
        card: bool = True,
        expected: float | None = None,
    ) -> Persona:
        rng = self.rng
        salary = salary if salary is not None else rng.uniform(3200, 11000)
        occ = occupation or rng.choice(OCC_IND)
        onboard = start - timedelta(days=rng.randint(400, 3000))
        cid = self.customer("individual", occ, onboard, expected if expected is not None else salary * rng.uniform(1.6, 2.4))
        sav = self.account(cid, "savings", onboard, balance=salary * rng.uniform(1.2, 5))
        cc = self.account(cid, "credit_card", onboard + timedelta(days=rng.randint(30, 300)), balance=0) if card else None
        dev = self.device()
        employer = self.counterparty(self.biz_name(), "employer")
        p = Persona(cid, "individual", sav, cc, dev, salary=salary)
        for _ in range(rng.randint(2, 4)):
            cp = self.counterparty(self.person_name(), "person")
            self.beneficiary(cid, cp, onboard + timedelta(days=rng.randint(10, 300)), rng.choice(["family", "landlord", "friend", "sibling"]))
            p.payees.append(cp)
        bills = rng.sample(self.billers, 3)
        p.merchants = rng.sample(MERCHANTS, 6) + rng.sample(ECOM, 2)
        for d in self.days(start, end):
            if d.day == 25:
                self.txn(sav, d.replace(hour=7, minute=5), "in", salary * rng.uniform(0.98, 1.03), "incoming_transfer", employer, "Salary")
            if d.day in (3, 4, 5) and rng.random() < 0.34:
                for b in bills:
                    self.txn(sav, self.at(d), "out", rng.uniform(60, 380), "mobile_app", b, "Bill payment", dev)
            if rng.random() < 0.09:
                self.txn(sav, self.at(d), "out", rng.uniform(150, 1800), "mobile_app", rng.choice(p.payees), "Transfer", dev)
            if cc and rng.random() < 0.55:
                m = rng.choice(p.merchants)
                ecom = m in ECOM
                self.txn(
                    cc,
                    self.at(d),
                    "out",
                    rng.uniform(12, 320),
                    "card_ecom" if ecom else "card_pos",
                    self.merchant_cps[m],
                    f"Card purchase {m}",
                    dev if ecom else None,
                )
            if rng.random() < 0.45:
                self.login(cid, self.at(d, 7, 23), "login", dev)
        return p

    def sme(self, start: datetime, end: datetime, *, many_payers: bool = False) -> Persona:
        rng = self.rng
        onboard = start - timedelta(days=rng.randint(500, 3500))
        # level = typical monthly inflow; declared volume covers money in and out
        level = rng.uniform(8_000, 20_000) if many_payers else rng.uniform(40_000, 180_000)
        cid = self.customer(
            "sme",
            "Home food business" if many_payers else rng.choice(BIZ_B),
            onboard,
            2 * level * rng.uniform(0.9, 1.4),
            risk=rng.choice(["low", "low", "medium"]),
        )
        cur = self.account(cid, "current", onboard, balance=level * rng.uniform(0.4, 1.2))
        devs = [self.device(), self.device()]
        p = Persona(cid, "sme", cur, None, devs[0])
        clients = [
            self.counterparty(self.biz_name() if not many_payers else self.person_name(), "business" if not many_payers else "person")
            for _ in range(rng.randint(30, 60) if many_payers else rng.randint(6, 14))
        ]
        for _ in range(rng.randint(4, 7)):
            cp = self.counterparty(self.biz_name(), "business")
            self.beneficiary(cid, cp, onboard + timedelta(days=rng.randint(20, 400)), "supplier")
            p.suppliers.append(cp)
        p.payees = list(p.suppliers)
        payroll = self.counterparty("Payroll batch (fictional)", "business")
        self.beneficiary(cid, payroll, onboard + timedelta(days=5), "payroll")
        for d in self.days(start, end):
            n_in = rng.choices([0, 1, 2, 3], [0.35, 0.35, 0.2, 0.1])[0] if not many_payers else rng.choices([0, 1, 2], [0.45, 0.35, 0.2])[0]
            for _ in range(n_in):
                amt = rng.uniform(0.3, 1.7) * level / 31.5
                self.txn(
                    cur, self.at(d), "in", amt, "incoming_transfer", rng.choice(clients), "Invoice payment" if not many_payers else "Order payment"
                )
            if rng.random() < 0.22:
                self.txn(
                    cur,
                    self.at(d, 9, 18),
                    "out",
                    rng.uniform(0.04, 0.11) * level,
                    "online_banking",
                    rng.choice(p.suppliers),
                    "Supplier payment",
                    rng.choice(devs),
                )
            if d.day == 27:
                self.txn(cur, self.at(d, 9, 12), "out", level * rng.uniform(0.2, 0.35), "online_banking", payroll, "Payroll", devs[0])
            if rng.random() < 0.6:
                self.login(cid, self.at(d, 8, 19), "login", rng.choice(devs), channel="online_banking")
        return p

    # ---------- cases ----------
    def case(
        self,
        case_type: str,
        p: Persona,
        account: str,
        opened: datetime,
        reason: str,
        priority: str,
        triggers: list[str],
        variant: str,
        expected: str,
        indicators: list[str],
        statement: str | None = None,
        note: str = "",
    ) -> str:
        case_id = self.next_id(f"{self.prefix}CASE", 3)
        self.rows["cases"].append(
            (case_id, case_type, opened.isoformat(timespec="seconds"), p.cid, account, reason, priority, json.dumps(triggers), statement)
        )
        self.truth.append(
            {
                "case_id": case_id,
                "case_type": case_type,
                "variant": variant,
                "expected_disposition": expected,
                "expected_indicators": sorted(set(indicators)),
                "note": note,
            }
        )
        if self.rng.random() < 0.15:
            self.prior_case(
                p.cid,
                self.rng.choice(["large_outbound", "card_dispute"]),
                opened - timedelta(days=self.rng.randint(120, 600)),
                "closed_no_concern",
                "Customer confirmed the activity; no further action.",
            )
        return case_id

    def trigger_day(self) -> datetime:
        return config.AS_OF - timedelta(days=self.rng.randint(1, 6))


# ====================== scenarios ======================
# Each returns nothing; it adds rows and a case with ground truth.


def large_outbound(b: Builder, variant: str) -> None:
    rng = b.rng
    start, t = config.HISTORY_START, b.trigger_day()
    p = b.sme(start, t) if rng.random() < 0.6 else b.individual(start, t)
    acc = p.savings
    outs = [r[4] for r in b.rows["transactions"] if r[1] == acc and r[3] == "out"]
    med = sorted(outs)[len(outs) // 2]
    ind: list[str] = []
    ts = b.at(t, 10, 20)
    if variant == "positive":
        cp = b.counterparty(b.biz_name() if rng.random() < 0.5 else b.person_name(), "business")
        hours = rng.uniform(3, 40) if rng.random() < 0.75 else rng.uniform(80, 140)
        b.beneficiary(p.cid, cp, ts - timedelta(hours=hours))
        ind += ["AMT_SPIKE", "FIRST_PAYMENT_TO_PAYEE"] + (["NEW_BENEFICIARY"] if hours < 72 else [])
        dev = p.device
        if rng.random() < 0.5:
            dev = b.device()
            b.login(p.cid, ts - timedelta(hours=rng.uniform(2, 20)), "password_reset", dev, channel="online_banking")
            ind += ["CREDENTIAL_CHANGE", "NEW_DEVICE"]
        amt = max(med * rng.uniform(8, 20), rng.uniform(25_000, 60_000))
        tid = b.txn(acc, ts, "out", amt, "online_banking", cp, rng.choice(["Payment", "Deposit for order", "Invoice 2211"]), dev)
        b.case(
            "large_outbound",
            p,
            acc,
            ts + timedelta(minutes=5),
            "Outgoing transfer far above this account's usual amounts",
            "high",
            [tid],
            variant,
            "ESCALATE",
            ind,
            note=f"beneficiary added {hours:.0f}h before payment",
        )
    elif variant == "benign":
        cp = rng.choice(p.payees)
        for k in range(rng.randint(4, 6)):  # make sure the payee is well established
            b.txn(acc, b.at(start + timedelta(days=20 + 25 * k)), "out", med * rng.uniform(0.8, 1.5), "online_banking", cp, "Payment", p.device)
        amt = max(med * rng.uniform(6, 10), 5_500)
        tid = b.txn(
            acc, ts, "out", amt, "online_banking", cp, rng.choice(["Annual maintenance contract", "Bulk stock order", "Renovation deposit"]), p.device
        )
        b.case(
            "large_outbound",
            p,
            acc,
            ts + timedelta(minutes=5),
            "Outgoing transfer far above this account's usual amounts",
            "medium",
            [tid],
            variant,
            "CLOSE_NO_CONCERN",
            ["AMT_SPIKE", "RECURRING_COUNTERPARTY"],
            note="large payment to established payee",
        )
    else:  # borderline
        cp = b.counterparty(b.biz_name(), "business")
        b.beneficiary(p.cid, cp, ts - timedelta(days=rng.uniform(4, 10)))
        amt = max(med * rng.uniform(6, 10), 6_000)
        tid = b.txn(acc, ts, "out", amt, "online_banking", cp, "Payment", p.device)
        b.case(
            "large_outbound",
            p,
            acc,
            ts + timedelta(minutes=5),
            "Outgoing transfer far above this account's usual amounts",
            "medium",
            [tid],
            variant,
            "REQUEST_INFORMATION",
            ["AMT_SPIKE", "FIRST_PAYMENT_TO_PAYEE"],
            note="new payee added days earlier, usual device",
        )


def account_takeover(b: Builder, variant: str) -> None:
    rng = b.rng
    start, t = config.HISTORY_START, b.trigger_day()
    p = b.individual(start, t)
    acc = p.savings
    t0 = b.at(t, 0, 23)
    ind: list[str] = []
    reason = "Login from a new device followed by transfers"
    if variant == "positive":
        dev = b.device()
        foreign = rng.random() < 0.5
        country = rng.choice(FOREIGN) if foreign else "MY"
        reset = rng.random() < 0.7
        b.login(p.cid, t0, "password_reset" if reset else "login", dev, country)
        b.login(p.cid, t0 + timedelta(minutes=3), "device_registered", dev, country)
        ind += ["NEW_DEVICE", "NEW_BENEFICIARY", "FIRST_PAYMENT_TO_PAYEE", "BALANCE_DRAIN"]
        if reset:
            ind.append("CREDENTIAL_CHANGE")
        if foreign:
            ind.append("FOREIGN_LOGIN")
        shared = rng.random() < 0.5
        cp = rng.choice(b.collectors) if shared else b.counterparty(b.person_name(), "person")
        b.beneficiary(p.cid, cp, t0 + timedelta(minutes=rng.uniform(8, 90)))
        balance = p.salary * rng.uniform(1.5, 4)
        total = balance * rng.uniform(0.75, 0.95)
        n = rng.randint(2, 4)
        tids, tt = [], t0 + timedelta(minutes=rng.uniform(95, 140))
        for _ in range(n):
            tids.append(b.txn(acc, tt, "out", total / n * rng.uniform(0.9, 1.1), "mobile_app", cp, "Transfer", dev, country))
            tt += timedelta(minutes=rng.uniform(5, 50))
        b.set_balance(acc, balance - total)
        outs = [r[4] for r in b.rows["transactions"] if r[1] == acc and r[3] == "out" and r[0] not in tids]
        med = sorted(outs)[len(outs) // 2]
        if max(total / n * 0.9, 0) >= max(5 * med, 5000):
            ind.append("AMT_SPIKE")
        if shared:
            ind.append("SHARED_BENEFICIARY")
        b.case(
            "account_takeover", p, acc, tt, reason, "high", tids, variant, "ESCALATE", ind, note=f"reset={reset} foreign={foreign} shared={shared}"
        )
    elif variant == "benign":
        dev = b.device()
        b.login(p.cid, t0, "device_registered", dev)
        tids, tt = [], t0 + timedelta(hours=rng.uniform(1, 8))
        for cp in rng.sample(p.payees, min(2, len(p.payees))):
            tids.append(b.txn(acc, tt, "out", rng.uniform(200, 1500), "mobile_app", cp, "Transfer", dev))
            tt += timedelta(hours=rng.uniform(1, 20))
        for _ in range(4):
            b.login(p.cid, b.at(t), "login", dev)
        b.case(
            "account_takeover",
            p,
            acc,
            tt,
            reason,
            "medium",
            tids,
            variant,
            "CLOSE_NO_CONCERN",
            ["NEW_DEVICE", "RECURRING_COUNTERPARTY"],
            note="new phone, payments to known payees",
        )
    else:  # borderline: device registered days before; same-day new payee, moderate amount
        dev = b.device()
        b.login(p.cid, t0 - timedelta(days=rng.uniform(3, 6)), "device_registered", dev)
        cp = b.counterparty(b.person_name(), "person")
        ts = t0 + timedelta(hours=1)
        b.beneficiary(p.cid, cp, ts - timedelta(minutes=rng.uniform(5, 60)))
        tid = b.txn(acc, ts, "out", rng.uniform(900, 2_500), "mobile_app", cp, "Transfer", dev)
        b.case(
            "account_takeover",
            p,
            acc,
            ts,
            "New payee added and paid shortly after a recent device change",
            "medium",
            [tid],
            variant,
            "REQUEST_INFORMATION",
            ["NEW_BENEFICIARY", "FIRST_PAYMENT_TO_PAYEE"],
            note="device registered days earlier",
        )


def mule(b: Builder, variant: str) -> None:
    rng = b.rng
    start, t = config.HISTORY_START, b.trigger_day()
    reason = "Many incoming transfers from different parties followed by outgoing transfers"
    if variant == "benign":
        p = b.sme(start, t, many_payers=True)
        acc = p.savings
        tids = []
        for d in b.days(t - timedelta(days=6), t + timedelta(days=1)):
            for _ in range(rng.randint(3, 6)):
                tids.append(
                    b.txn(acc, b.at(d), "in", rng.uniform(40, 650), "incoming_transfer", b.counterparty(b.person_name(), "person"), "Festive order")
                )
        b.case(
            "mule",
            p,
            acc,
            b.at(t, 20, 23),
            reason,
            "medium",
            tids[-6:],
            variant,
            "CLOSE_NO_CONCERN",
            ["MANY_INBOUND_SOURCES", "ESTABLISHED_INBOUND_PATTERN"],
            note="home business seasonal orders",
        )
        return
    young = variant == "positive"
    p = b.individual(
        start,
        t,
        occupation="Student" if young else None,
        salary=rng.uniform(600, 1400) if young else None,
        card=False,
        expected=1500 if young else None,
    )
    acc = p.savings
    ind: list[str] = []
    if variant == "positive":
        n_in = rng.randint(8, 18)
        t_in = t - timedelta(days=rng.uniform(3, 6))
        ins, total = [], 0.0
        for _ in range(n_in):
            ts = t_in + timedelta(hours=rng.uniform(0, 96))
            amt = rng.uniform(500, 4_000)
            total += amt
            ins.append(
                (
                    ts,
                    b.txn(
                        acc, ts, "in", amt, "incoming_transfer", b.counterparty(b.person_name(), "person"), rng.choice(["Payment", "Loan", "Deposit"])
                    ),
                )
            )
        hard = rng.random() < 0.3
        share = rng.uniform(0.55, 0.65) if hard else rng.uniform(0.8, 0.95)
        delay = rng.uniform(55, 80) if hard else rng.uniform(2, 20)
        shared = rng.random() < 0.5
        dest = rng.choice(b.collectors) if shared else b.counterparty(b.person_name(), "person")
        last_in = max(x[0] for x in ins)
        b.beneficiary(p.cid, dest, last_in - timedelta(hours=rng.uniform(1, 30)))
        outs, tt = [], last_in + timedelta(hours=delay)
        for _ in range(rng.randint(2, 4)):
            outs.append(b.txn(acc, tt, "out", total * share / 3 * rng.uniform(0.85, 1.15), "mobile_app", dest, "Transfer", p.device))
            tt += timedelta(hours=rng.uniform(0.5, 6))
        ind += ["MANY_INBOUND_SOURCES", "PROFILE_MISMATCH", "NEW_BENEFICIARY", "FIRST_PAYMENT_TO_PAYEE"]
        if not hard:
            ind.append("RAPID_PASS_THROUGH")
        if shared:
            ind.append("SHARED_BENEFICIARY")
        b.case(
            "mule",
            p,
            acc,
            tt,
            reason,
            "high",
            [x[1] for x in ins][:5] + outs,
            variant,
            "ESCALATE",
            ind,
            note=f"inbound={n_in} share={share:.2f} delay={delay:.0f}h shared={shared}",
        )
    else:  # borderline: group trip collected from friends, forwarded to an existing payee
        n_in = rng.randint(5, 7)
        t_in = t - timedelta(days=2)
        ins, total = [], 0.0
        for _ in range(n_in):
            ts = t_in + timedelta(hours=rng.uniform(0, 30))
            amt = rng.uniform(300, 900)
            total += amt
            ins.append(
                b.txn(
                    acc,
                    ts,
                    "in",
                    amt,
                    "incoming_transfer",
                    b.counterparty(b.person_name(), "person"),
                    rng.choice(["Trip share", "Bali trip", "Share"]),
                )
            )
        share = rng.uniform(0.6, 0.95)
        out = b.txn(acc, t_in + timedelta(hours=36), "out", total * share, "mobile_app", p.payees[0], "Group booking", p.device)
        b.case(
            "mule",
            p,
            acc,
            t_in + timedelta(hours=37),
            reason,
            "low",
            ins + [out],
            variant,
            "REQUEST_INFORMATION",
            ["RAPID_PASS_THROUGH"] if share >= 0.7 else [],
            note=f"group trip, share={share:.2f}",
        )


def dormant(b: Builder, variant: str) -> None:
    rng = b.rng
    t = b.trigger_day()
    old_start = datetime(2024, 9, 1)
    last_active = datetime(2025, rng.randint(1, 10), rng.randint(1, 28))
    p = b.individual(old_start, last_active, card=False)
    acc = p.savings
    for i, r in enumerate(b.rows["accounts"]):
        if r[0] == acc:
            b.rows["accounts"][i] = (*r[:5], "active", r[6])
    react = t - timedelta(days=rng.uniform(4, 10))
    reason = "Dormant account reactivated, followed by high-value activity"
    if variant == "benign":
        b.login(p.cid, react.replace(hour=11), "branch_reactivation", "BRANCH", channel="branch")
        employer = b.counterparty(b.biz_name(), "employer")
        tids = [b.txn(acc, react + timedelta(days=2, hours=1), "in", p.salary * rng.uniform(1.3, 2.2), "incoming_transfer", employer, "Salary")]
        tids.append(b.txn(acc, react + timedelta(days=3), "out", rng.uniform(200, 800), "mobile_app", p.payees[0], "Transfer", p.device))
        b.case(
            "dormant_reactivation",
            p,
            acc,
            react + timedelta(days=3, hours=1),
            reason,
            "medium",
            tids,
            variant,
            "CLOSE_NO_CONCERN",
            ["DORMANT_REACTIVATION", "BRANCH_VERIFIED"],
            note="customer returned via branch, salary resumed",
        )
        return
    dev = b.device()
    b.login(p.cid, react, "account_reactivation", dev, channel="mobile_app")
    b.login(p.cid, react + timedelta(minutes=2), "device_registered", dev)
    if variant == "positive":
        amt = rng.uniform(12_000, 60_000)
        t_in = react + timedelta(days=rng.uniform(1, 3))
        tin = b.txn(acc, t_in, "in", amt, "incoming_transfer", b.counterparty(b.person_name(), "person"), "Payment")
        cp = b.counterparty(b.person_name(), "person")
        b.beneficiary(p.cid, cp, t_in + timedelta(hours=1))
        outs = [b.txn(acc, t_in + timedelta(hours=rng.uniform(2, 10)), "out", amt * rng.uniform(0.85, 0.97), "mobile_app", cp, "Transfer", dev)]
        b.case(
            "dormant_reactivation",
            p,
            acc,
            t_in + timedelta(hours=12),
            reason,
            "high",
            [tin] + outs,
            variant,
            "ESCALATE",
            ["DORMANT_REACTIVATION", "NEW_DEVICE", "RAPID_PASS_THROUGH", "NEW_BENEFICIARY", "FIRST_PAYMENT_TO_PAYEE"],
            note="pass-through after reactivation",
        )
    else:  # borderline: online reactivation, a moderate inbound, ordinary spending
        tin = b.txn(
            acc, react + timedelta(days=1), "in", rng.uniform(3_000, 7_000), "incoming_transfer", b.counterparty(b.person_name(), "person"), "Payment"
        )
        out = b.txn(acc, react + timedelta(days=2), "out", rng.uniform(200, 900), "mobile_app", p.payees[0], "Transfer", dev)
        b.case(
            "dormant_reactivation",
            p,
            acc,
            react + timedelta(days=2, hours=1),
            reason,
            "medium",
            [tin, out],
            variant,
            "REQUEST_INFORMATION",
            ["DORMANT_REACTIVATION", "NEW_DEVICE"],
            note="online reactivation, moderate activity",
        )


def card_dispute(b: Builder, variant: str) -> None:
    rng = b.rng
    start, t = config.HISTORY_START, b.trigger_day()
    p = b.individual(start, t, card=True)
    cc = p.card
    assert cc
    ts = b.at(t - timedelta(days=1), 0, 23)
    if variant == "positive":
        hard = rng.random() < 0.25
        dev = b.device()
        country = "MY" if hard or rng.random() < 0.3 else rng.choice(FOREIGN)
        n = 2 if hard else rng.randint(3, 6)
        tids = []
        for m in rng.sample(FOREIGN_ECOM, n):
            tids.append(b.txn(cc, ts, "out", rng.uniform(150, 2_400), "card_ecom", b.merchant_cps[m], f"Card purchase {m}", dev, country))
            ts += timedelta(minutes=rng.uniform(2, 25))
        ind = ["CARD_NEW_DEVICE", "CARD_NEW_MERCHANTS"] + (["CARD_FOREIGN"] if country != "MY" else []) + (["CARD_RAPID_SERIES"] if n >= 3 else [])
        statement = "I did not make these online purchases. My card is still with me."
        b.case(
            "card_dispute",
            p,
            cc,
            ts + timedelta(hours=10),
            "Customer disputes card transactions",
            "high",
            tids,
            variant,
            "ESCALATE",
            ind,
            statement,
            note=f"n={n} country={country}",
        )
    else:
        # consistent: customer's own device, merchant used before (forgotten renewal or a family member)
        # borderline: own device, a new local online merchant
        if variant == "benign":
            m = next((x for x in p.merchants if x in ECOM), ECOM[0])
            for k in range(3):
                b.txn(
                    cc,
                    b.at(start + timedelta(days=30 * k + 10)),
                    "out",
                    rng.uniform(30, 60),
                    "card_ecom",
                    b.merchant_cps[m],
                    f"Card purchase {m}",
                    p.device,
                )
            tids = [b.txn(cc, ts, "out", rng.uniform(30, 60), "card_ecom", b.merchant_cps[m], f"Card purchase {m}", p.device)]
            statement = "I don't recognise this charge."
            ind = ["CARD_USUAL_DEVICE"]
        else:
            m = rng.choice([x for x in ECOM if x not in p.merchants] or ECOM)
            tids = [b.txn(cc, ts, "out", rng.uniform(120, 600), "card_ecom", b.merchant_cps[m], f"Card purchase {m}", p.device)]
            statement = "I don't remember buying from this shop."
            ind = ["CARD_USUAL_DEVICE", "CARD_NEW_MERCHANTS"]
        b.case(
            "card_dispute",
            p,
            cc,
            ts + timedelta(hours=14),
            "Customer disputes card transactions",
            "medium",
            tids,
            variant,
            "REQUEST_INFORMATION",
            ind,
            statement,
            note="customer's usual device",
        )


SCENARIOS = {
    "large_outbound": large_outbound,
    "account_takeover": account_takeover,
    "mule": mule,
    "dormant_reactivation": dormant,
    "card_dispute": card_dispute,
}


def build(seed: int, prefix: str, per_type: dict[str, int], n_background: int = 40) -> Builder:
    b = Builder(seed, prefix)
    for _ in range(n_background):
        if b.rng.random() < 0.65:
            b.individual(config.HISTORY_START, config.AS_OF)
        else:
            b.sme(config.HISTORY_START, config.AS_OF)
    plan = [(name, v) for name in SCENARIOS for v, k in per_type.items() for _ in range(k)]
    b.rng.shuffle(plan)
    for name, variant in plan:
        SCENARIOS[name](b, variant)
    _check_shared(b)
    return b


def _check_shared(b: Builder) -> None:
    """A collector is only detectable as shared if at least two customers paid it; fix the truth when the dice gave it one."""
    acc_owner = {r[0]: r[1] for r in b.rows["accounts"]}
    senders: dict[str, set[str]] = {}
    for r in b.rows["transactions"]:
        if r[3] == "out" and r[6] in b.collectors:
            senders.setdefault(r[6], set()).add(acc_owner[r[1]])
    cases = {r[0]: r for r in b.rows["cases"]}
    txns = {r[0]: r for r in b.rows["transactions"]}
    for t in b.truth:
        if "SHARED_BENEFICIARY" in t["expected_indicators"]:
            cps = {txns[x][6] for x in json.loads(cases[t["case_id"]][7]) if txns[x][3] == "out"}
            if not any(len(senders.get(cp, ())) >= 2 for cp in cps):
                t["expected_indicators"].remove("SHARED_BENEFICIARY")
                t["note"] += " (collector used by one customer only)"


def write(b: Builder, db_path: Path, truth_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    con = sqlite3.connect(db_path)
    con.executescript(SCHEMA)
    for table, rows in b.rows.items():
        if rows:
            con.executemany(f"INSERT INTO {table} VALUES ({','.join('?' * len(rows[0]))})", rows)
    con.commit()
    con.close()
    truth_path.parent.mkdir(parents=True, exist_ok=True)
    truth_path.write_text(json.dumps(sorted(b.truth, key=lambda x: x["case_id"]), indent=1), encoding="utf-8")


DEV_PLAN = {"positive": 2, "benign": 1, "borderline": 1}
TEST_PLAN = {"positive": 2, "benign": 2, "borderline": 2}


def main() -> None:
    dev = build(config.DEV_SEED, "", DEV_PLAN)
    write(dev, config.BANK_DB, config.DEV_TRUTH)
    test = build(config.TEST_SEED, "X", TEST_PLAN)
    write(test, config.TEST_DB, config.TEST_TRUTH)
    for name, b in (("dev", dev), ("test", test)):
        print(name, {k: len(v) for k, v in b.rows.items()})


if __name__ == "__main__":
    main()
