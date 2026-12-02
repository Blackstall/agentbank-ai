"""BM25 search over the fictional demo operations handbook (knowledge_base/*.md).

Each document is split on level-2 headings. A passage id looks like ``HB-02 §3``, where HB-02 is the
document id given in its first line and §3 is the third section. The corpus is tiny, so a dependency-free
BM25 is fast enough and keeps the container small.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from functools import lru_cache

from . import config

_TOKEN = re.compile(r"[a-z0-9]+")
STOP = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "has",
    "have",
    "in",
    "is",
    "it",
    "its",
    "of",
    "on",
    "or",
    "that",
    "the",
    "this",
    "to",
    "was",
    "were",
    "will",
    "with",
    "which",
    "can",
    "may",
    "not",
    "no",
}


def tokenize(text: str) -> list[str]:
    out = []
    for t in _TOKEN.findall(text.lower()):
        if t in STOP:
            continue
        # light stemming so "transfers" matches "transfer"
        for suf in ("ing", "ies", "es", "s"):
            if len(t) > 4 and t.endswith(suf):
                t = t[: -len(suf)] + ("y" if suf == "ies" else "")
                break
        out.append(t)
    return out


@dataclass
class Passage:
    pid: str
    doc_id: str
    doc_title: str
    section: str
    text: str


class Handbook:
    def __init__(self, passages: list[Passage], k1: float = 1.4, b: float = 0.75):
        self.passages = passages
        self.k1, self.b = k1, b
        self.docs = [tokenize(p.section + " " + p.section + " " + p.text) for p in passages]  # headings weighted twice
        self.avgdl = sum(map(len, self.docs)) / max(len(self.docs), 1)
        df: dict[str, int] = {}
        for d in self.docs:
            for t in set(d):
                df[t] = df.get(t, 0) + 1
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def score(self, query: list[str], i: int) -> float:
        d = self.docs[i]
        s = 0.0
        for t in set(query):
            if t not in self.idf:
                continue
            f = d.count(t)
            s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * len(d) / self.avgdl))
        return s

    def search(self, query: str, k: int = 3) -> list[dict]:
        q = tokenize(query)
        scored = sorted(((self.score(q, i), i) for i in range(len(self.passages))), reverse=True)
        out = []
        for s, i in scored[:k]:
            if s <= 0:
                break
            p = self.passages[i]
            out.append({"passage_id": p.pid, "document": p.doc_title, "section": p.section, "score": round(s, 3), "text": p.text})
        return out

    def get(self, pid: str) -> Passage | None:
        return next((p for p in self.passages if p.pid == pid), None)


def load_passages() -> list[Passage]:
    passages = []
    for path in sorted(config.KNOWLEDGE_DIR.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        m = re.search(r"^# (HB-\d+) — (.+)$", text, re.MULTILINE)
        if not m:
            continue
        doc_id, title = m.group(1), m.group(2).strip()
        parts = re.split(r"^## ", text, flags=re.MULTILINE)[1:]
        for n, part in enumerate(parts, 1):
            heading, _, body = part.partition("\n")
            passages.append(Passage(f"{doc_id} §{n}", doc_id, title, heading.strip(), " ".join(body.split())))
    return passages


@lru_cache(maxsize=1)
def handbook() -> Handbook:
    return Handbook(load_passages())
