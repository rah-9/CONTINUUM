# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""Recall benchmark on LongMemEval-S (public, 500 questions, about 48 chats each): does the
real search, on PostgreSQL, bring back the messages that hold the answer? No model is called;
this measures finding, not answering.

Get the data once (277 MB):
https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned (longmemeval_s_cleaned.json)

Run: ``python -m continuum_lab.recall_bench FILE [--half dev|held-out] [--limit N]`` with
``CONTINUUM_TEST_DATABASE_URL``. Every other question was used while choosing constants
(``dev``); report on ``held-out``. Each question gets a temporary schema's session.
"""

from __future__ import annotations

import argparse
import json
import os
import time
import uuid
from datetime import UTC, datetime, timedelta
from multiprocessing import Pool
from pathlib import Path
from typing import Any

DSN = os.environ.get("CONTINUUM_TEST_DATABASE_URL",
                     "postgresql://continuum:continuum@localhost:5432/continuum_test")
MEASURES = ("every needed chat in the first 5", "needed chats in the first 5",
            "an answering message in the first 8", "answering messages in the first 8",
            "seconds per search", "reminder given", "reminder from a needed chat",
            "reminder given though nothing holds the answer", "seconds per reminder")


def _rows(item: dict[str, Any], session: str) -> tuple[list[Any], dict[int, tuple[str, bool]]]:
    from psycopg.types.json import Jsonb

    rows: list[Any] = []
    origin: dict[int, tuple[str, bool]] = {}
    for i in sorted(range(len(item["haystack_sessions"])),
                    key=lambda i: item["haystack_dates"][i]):
        date, chat = item["haystack_dates"][i], item["haystack_session_ids"][i]
        start = datetime.strptime(date[:10] + date[-5:], "%Y/%m/%d%H:%M").replace(tzinfo=UTC)
        for j, m in enumerate(item["haystack_sessions"][i]):
            seq = len(rows) + 1
            origin[seq] = (chat, bool(m.get("has_answer")))
            rows.append((session, seq, "ChatCaptured", "capture", Jsonb({
                "key": str(seq), "role": "user" if m["role"] == "user" else "agent",
                "text": m["content"].replace("\x00", ""), "source": "bench", "chat_id": chat,
                "alias": False}), start + timedelta(seconds=j)))
    return rows, origin


def _measure(items: list[dict[str, Any]]) -> list[list[float]]:
    import psycopg

    from continuum.coding import recall
    from continuum.core.clock import SystemClock
    from continuum.core.ids import RandomIds
    from continuum.core.store import Store

    schema = f"bench_{uuid.uuid4().hex[:10]}"
    store = Store(DSN, schema=schema, clock=SystemClock(), ids=RandomIds())
    out = []
    try:
        store.migrate()
        for item in items:
            sid = f"cs_{uuid.uuid4().hex}"
            rows, origin = _rows(item, sid)
            with store.connection() as conn:
                conn.execute(b"INSERT INTO coding_sessions (session_id, repo_root, goal, "
                             b"status, last_seq, created_at, updated_at) VALUES "
                             b"(%s, %s, 'bench', 'active', %s, now(), now())",
                             (sid, sid, len(rows)))
                conn.cursor().executemany(
                    b"INSERT INTO coding_events (session_id, seq, type, actor, payload_json, "
                    b"occurred_at) VALUES (%s, %s, %s, %s, %s, %s)", rows)
                conn.commit()
            needed = set(item["answer_session_ids"])
            answers = {s for s, (_, holds) in origin.items() if holds}
            began = time.perf_counter()
            hits = recall.search(store, [sid], item["question"], limit=30)["matches"]
            took = time.perf_counter() - began
            first = set(list(dict.fromkeys(origin[h["seq"]][0] for h in hits))[:5])
            top = {h["seq"] for h in hits[:8]}
            began = time.perf_counter()
            told = recall.remind(store, [sid], item["question"], chat_id=None, known=set())
            waited = time.perf_counter() - began
            hidden = {f"{sid}:{s}" for s, (chat, _) in origin.items() if chat in needed}
            wrong = recall.remind(store, [sid], item["question"], chat_id=None, known=hidden)
            out.append([needed <= first, len(needed & first) / len(needed),
                        bool(answers & top), len(answers & top) / max(1, len(answers)), took,
                        bool(told), any(origin[f["seq"]][0] in needed for f in told),
                        bool(wrong), waited])
    finally:
        store.close()
        with psycopg.connect(DSN, autocommit=True) as conn:
            conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'.encode())
    return out


def main() -> None:
    p = argparse.ArgumentParser(description="Recall on LongMemEval-S")
    p.add_argument("file", type=Path)
    p.add_argument("--half", choices=("dev", "held-out"), default="held-out")
    p.add_argument("--limit", type=int)
    p.add_argument("--processes", type=int, default=min(4, os.cpu_count() or 1))
    args = p.parse_args()
    items = [x for x in json.loads(args.file.read_text(encoding="utf-8"))
             if not x["question_id"].endswith("_abs")]       # those have no answer to find
    items = items[0 if args.half == "dev" else 1::2][:args.limit]
    n = args.processes
    with Pool(n) as pool:
        results = [r for part in pool.map(_measure, [items[i::n] for i in range(n)])
                   for r in part]
    print(f"{len(results)} questions ({args.half})")
    for name, values in zip(MEASURES, zip(*results, strict=True), strict=True):
        print(f"{sum(values) / len(values):7.3f}  {name}")


if __name__ == "__main__":
    main()
