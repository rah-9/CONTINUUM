# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""Which remembered statements answer a question (D-058). No language model, no database.

Two rankings that fail in different places are fused:

* **Words, weighted by how rare they are** (BM25). An error code, a file or a name decides;
  "what", "the" and words that occur everywhere hardly count. Identifiers are found whole
  and by their parts.
* **Meaning** (``embed``), for a question that uses other words than the answer.

``sure`` decides whether something may be shown without being asked for: the statement must
hold most of what the question names, weighted by rarity. A word the project never used counts
as missing, so a question about something new stays unanswered.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable
from typing import Any

from continuum.coding.segments import split_identifier

K1, B = 1.2, 0.75       # BM25's usual constants
FUSION_K = 20           # reciprocal rank fusion; chosen on the development half (D-058)
PREFIX_CREDIT = 0.5     # "deploy" in "deployment": weaker than the word itself
SURE_SHARE = 0.55       # share of a question a statement must cover to be shown unasked
SURE_WORDS = 2

_WORD = re.compile(r"[A-Za-z0-9_]+|[^\W_]+")
_NAME = re.compile(r"[\w./:-]+")
_CAMEL = re.compile(r"[a-z0-9][A-Z]")
_STOP = frozenset((  # noqa: SIM905 (a readable word list)
    "a an the and or but if of at by for with about to from in on off is are was were be been "
    "being am do does did have has had having i me my mine we our ours you your yours he him his "
    "she her it its they them their what which who whom this that these those can could will "
    "would shall should may might must not no nor so than too very just there here when where "
    "why how all any both each few more most other some such only own same as into over under "
    "again then once up down out during before after above below between through because while "
    "now please tell remind remember mentioned said earlier previous conversation s t don "
    "let us ok okay yes also like many much get got"
).split())


def _stem(w: str) -> str:
    """A light English stem: enough to make "failing", "failed" and "fails" one word."""
    if len(w) > 4 and w.endswith("ies"):
        w = w[:-3] + "y"
    elif len(w) > 4 and w.endswith("sses"):
        w = w[:-2]
    elif len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        w = w[:-1]
    for suffix in ("ing", "ed"):
        root = w[:-len(suffix)]
        if w.endswith(suffix) and len(root) >= 3 and re.search("[aeiouy]", root):
            w = root[:-1] if len(root) > 3 and root[-1] == root[-2] and root[-1] not in "lsz" \
                else root
            break
    if len(w) > 4 and w.endswith("e"):
        w = w[:-1]
    return w[:-2] if len(w) > 4 and w.endswith("ly") else w


def tokens(text: str) -> list[str]:
    """Search words: stemmed, without filler; an identifier gives itself and its parts."""
    out: list[str] = []
    for word in _WORD.findall(text):
        compound = "_" in word or _CAMEL.search(word) is not None
        for part in ([word.lower(), *split_identifier(word)] if compound else [word.lower()]):
            if part not in _STOP and part.strip("_"):
                out.append(part if compound and part == word.lower() else _stem(part))
    return out


def query_words(query: str, limit: int = 24) -> list[str]:
    """What a question asks for. A compound identifier counts through its parts, so that
    "ERR_QUOTA_42" is not four separate demands."""
    seen: dict[str, None] = {}
    for word in _WORD.findall(query):
        compound = "_" in word or _CAMEL.search(word) is not None
        for part in (split_identifier(word) if compound else []) or [word.lower()]:
            if part not in _STOP:
                seen.setdefault(_stem(part), None)
    return list(seen)[:limit]


def exact_names(query: str) -> list[str]:
    """Codes, paths and identifiers in a question ("ERR_QUOTA_42", "QX-551", "src/a.py"):
    besides their parts, the whole counts, so that the right code beats a similar one."""
    seen: dict[str, None] = {}
    for m in _NAME.findall(query):
        name = m.rstrip(".:/-")
        if len(name) >= 4 and (
                re.search(r"\w[_./:-]\w|[A-Za-z]\d|\d[A-Za-z]", name) or _CAMEL.search(name)):
            seen.setdefault(name.lower(), None)
    return list(seen)[:8]


class Words:
    """BM25 over a set of statements. ``total``: how many statements were searched, when only
    those containing a query word are at hand."""

    def __init__(self, query: str, texts: Iterable[str], total: int | None = None) -> None:
        self.words = query_words(query)
        names = exact_names(query)
        prefixes = {w: re.compile(r"(?<![a-z0-9])" + re.escape(w))
                    for w in self.words if len(w) >= 4}
        lengths: list[int] = []
        self.found: list[dict[str, float]] = []
        for text in texts:
            counts = Counter(tokens(text))
            low = text.lower()
            lengths.append(sum(counts.values()))
            self.found.append({w: float(counts[w]) or PREFIX_CREDIT for w in self.words
                               if counts[w] or (w in prefixes and prefixes[w].search(low))}
                              | {n: 1.0 for n in names if n in low})
        n = max(total or 0, len(self.found))
        mean = sum(lengths) / len(lengths) if lengths else 1.0
        self.weight = {}
        for w in [*self.words, *names]:
            having = sum(1 for f in self.found if w in f)
            self.weight[w] = math.log(1 + (n - having + 0.5) / (having + 0.5))
        self.scores = [
            sum(self.weight[w] * c * (K1 + 1)
                / (c + K1 * (1 - B + B * size / (mean or 1.0))) for w, c in f.items())
            for f, size in zip(self.found, lengths, strict=True)]

    def order(self) -> list[int]:
        """Statements with a query word, best first; the newer (later) one wins a tie."""
        return sorted((i for i, s in enumerate(self.scores) if s > 0),
                      key=lambda i: (round(self.scores[i], 9), i), reverse=True)

    def sure(self, i: int) -> bool:
        """Does statement ``i`` hold most of what the question names?"""
        whole = [w for w in self.words if self.found[i].get(w, 0) >= 1]
        total = sum(self.weight[w] for w in self.words)
        return len(whole) >= SURE_WORDS and total > 0 and \
            sum(self.weight[w] for w in whole) / total >= SURE_SHARE


def fuse(*orders: list[int]) -> dict[int, float]:
    """Reciprocal rank fusion: what several rankings place high comes first."""
    score: dict[int, float] = {}
    for order in orders:
        for place, i in enumerate(order):
            score[i] = score.get(i, 0.0) + 1.0 / (FUSION_K + place + 1)
    return score


def by_meaning(query: str, texts: list[str], embedder: Any, limit: int = 60) -> list[int]:
    """Statements closest in meaning, best first."""
    if embedder is None or not texts:
        return []
    vectors = embedder.embed([t[:4000] for t in texts] + [query])
    close = (vectors[:-1] @ vectors[-1]).tolist()
    return sorted(range(len(texts)), key=lambda i: (close[i], i), reverse=True)[:limit]
