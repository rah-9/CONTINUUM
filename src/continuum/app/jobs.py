# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""The app's durable state: jobs, their events, outside actions, workflows (D-057).

Every change goes through :meth:`Jobs.append`: one transaction appends the event and applies
it to the job's row (and the action's), so a crash at any point leaves both or neither.
``state`` in an event's payload is exactly what it changes in the row; folding all of them
gives the row back (:meth:`Jobs.replay`). A worker's appends are fenced by its epoch: a
process that was replaced can no longer write.

```
proposed --yes--> approved --> in_flight --> done | failed (nothing happened) | unknown
    `--no--> rejected                          unknown --a person--> done | failed
```
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from continuum.app import schedule as when
from continuum.coding.rank import Words, query_words
from continuum.coding.recall import snippet
from continuum.coding.repo import canonical_root
from continuum.core.clock import Clock
from continuum.core.errors import (
    InvalidTransitionError,
    NotFoundError,
    SpecValidationError,
    StaleOwnerError,
)
from continuum.core.ids import IdGenerator
from continuum.core.redaction import Redactor
from continuum.core.store import Store

MAX_TEXT = 200_000
MAX_STEPS = 30
SEARCHED = 400            # matches looked at before the best are chosen
FINISHED = ("done", "cancelled")
STATE_FIELDS = ("status", "step", "note", "wait_until", "title")
ACTION_NEXT = {
    "proposed": ("approved", "rejected"), "approved": ("in_flight", "rejected"),
    "in_flight": ("done", "failed", "unknown"), "unknown": ("done", "failed"),
    "failed": ("proposed",), "done": (), "rejected": (),
}
Row = dict[str, Any]


class Jobs:
    def __init__(self, store: Store, *, clock: Clock, ids: IdGenerator, machine: str) -> None:
        self.store, self.clock, self.ids, self.machine = store, clock, ids, machine
        self.redactor = Redactor.from_environment()
        self.epoch: int | None = None              # set by the one process that runs jobs

    # ---- ownership -----------------------------------------------------------------------

    def claim(self) -> int:
        """Become this computer's worker; every earlier worker can no longer write."""
        with self.store.connection() as conn, conn.transaction():
            row = conn.execute(
                b"INSERT INTO app_machines (machine, epoch) VALUES (%s, 1) "
                b"ON CONFLICT (owner_role, machine) DO UPDATE "
                b"SET epoch = app_machines.epoch + 1 RETURNING epoch", (self.machine,)).fetchone()
        assert row is not None
        self.epoch = int(row["epoch"])
        return self.epoch

    def _fence(self, conn: psycopg.Connection[Row]) -> None:
        row = conn.execute(b"SELECT epoch FROM app_machines WHERE machine = %s "
                           b"AND owner_role = current_user FOR SHARE", (self.machine,)).fetchone()
        if self.epoch is None or row is None or row["epoch"] != self.epoch:
            raise StaleOwnerError("another Continuum app took over this computer's work")

    # ---- events --------------------------------------------------------------------------

    def append(self, job_id: str, type_: str, payload: Row | None = None, *,
               worker: bool = False, only_from: tuple[str, ...] | None = None,
               action: tuple[str, str] | None = None, **state: Any) -> Row:
        """Append one event and apply it. ``action``: (action id, new status). ``only_from``:
        refuse unless the job is in one of these states (checked under its row lock)."""
        body: Row = self.redactor(dict(payload or {}))
        with self.store.connection() as conn, conn.transaction():
            if worker:
                self._fence(conn)
            job = self._locked(conn, job_id)
            if only_from is not None and job["status"] not in only_from:
                raise InvalidTransitionError(f"this work is {job['status'].replace('_', ' ')}")
            if action is not None:
                self._move_action(conn, job_id, *action, body)
                body |= {"action_id": action[0], "action_status": action[1]}
            return self._write(conn, job, type_, body, state)

    def _locked(self, conn: psycopg.Connection[Row], job_id: str) -> Row:
        job = conn.execute(b"SELECT * FROM app_jobs WHERE job_id = %s FOR UPDATE",
                           (job_id,)).fetchone()
        if job is None:
            raise NotFoundError(f"{job_id} not found")
        return job

    def _write(self, conn: psycopg.Connection[Row], job: Row, type_: str, body: Row,
               state: Row) -> Row:
        assert set(state) <= set(STATE_FIELDS), state
        if state.get("note"):
            state["note"] = self.redactor.text(str(state["note"]))[:2000]
        seq, now = job["last_seq"] + 1, self.clock.now()
        body = {**body, "state": {k: v.isoformat() if isinstance(v, datetime) else v
                                  for k, v in state.items()}}
        conn.execute(b"INSERT INTO app_events (job_id, seq, type, payload_json, occurred_at) "
                     b"VALUES (%s, %s, %s, %s, %s)", (job["job_id"], seq, type_,
                                                      Jsonb(_clean(body)), now))
        new = {**{k: job[k] for k in STATE_FIELDS}, **state}
        conn.execute(b"UPDATE app_jobs SET status = %s, step = %s, note = %s, wait_until = %s, "
                     b"title = %s, last_seq = %s, updated_at = %s WHERE job_id = %s",
                     (new["status"], new["step"], _clean(new["note"]), new["wait_until"],
                      _clean(new["title"]), seq, now, job["job_id"]))
        return {**job, **new, "last_seq": seq, "updated_at": now}

    def _move_action(self, conn: psycopg.Connection[Row], job_id: str, action_id: str,
                     status: str, body: Row) -> None:
        row = conn.execute(b"SELECT status FROM app_actions WHERE action_id = %s AND job_id = %s "
                           b"FOR UPDATE", (action_id, job_id)).fetchone()
        if row is None:
            raise NotFoundError(f"action {action_id} not found")
        if status not in ACTION_NEXT[row["status"]]:
            raise InvalidTransitionError(f"this action is already {row['status']}")
        conn.execute(b"UPDATE app_actions SET status = %s, updated_at = %s, "
                     b"exit_code = COALESCE(%s, exit_code), output = COALESCE(%s, output) "
                     b"WHERE action_id = %s",
                     (status, self.clock.now(), body.get("exit_code"),
                      _clean(body.get("output")), action_id))

    def replay(self, job_id: str) -> Row:
        """The job's state from its events alone (a test and ``doctor`` compare it)."""
        out: Row = dict.fromkeys(STATE_FIELDS)
        for e in self.events(job_id):
            out |= e["state"]
        return out

    # ---- jobs ----------------------------------------------------------------------------

    def create(self, kind: str, steps: list[Row], *, project: str | None = None,
               title: str = "", workflow_id: str | None = None,
               due_at: datetime | None = None, worker: bool = False) -> str | None:
        """Returns the new job's id; None when this scheduled occurrence already has one."""
        steps = _steps(steps, self.redactor)
        project = _project(project)
        if kind == "task" and project is None:
            raise SpecValidationError("a task needs a project folder")
        title = (" ".join(title.split()) or _title(steps[0]["text"]))[:120]
        job_id, now = self.ids.new("job"), self.clock.now()
        with self.store.connection() as conn, conn.transaction():
            if worker:
                self._fence(conn)
            row = conn.execute(
                b"INSERT INTO app_jobs (job_id, machine, kind, title, project, steps_json, "
                b"workflow_id, due_at, status, created_at, updated_at) VALUES "
                b"(%s, %s, %s, %s, %s, %s, %s, %s, 'queued', %s, %s) "
                b"ON CONFLICT (workflow_id, due_at) DO NOTHING RETURNING *",
                (job_id, self.machine, kind, title, project, Jsonb(steps), workflow_id, due_at,
                 now, now)).fetchone()
            if row is None:
                return None
            first = {"text": steps[0]["text"]} if kind == "chat" else {
                "goal": "\n\n".join([title, *(s["text"] for s in steps)])}
            self._write(conn, row, "Created", first,
                        {"status": "queued", "step": 0, "title": title})
        return job_id

    def say(self, job_id: str, text: str) -> Row:
        """The person writes to a chat, or answers a task that is waiting for them."""
        text = _text(text)
        job = self.job(job_id)
        if any(a["status"] in ("proposed", "unknown") for a in self.actions(job_id)):
            raise InvalidTransitionError("first answer the question about the outside action")
        return self.append(job_id, "Said", {"text": text}, status="queued", note=None,
                           wait_until=None,
                           only_from=("open", "waiting") if job["kind"] == "chat"
                           else ("needs_you", "waiting", "done"))

    def retry(self, job_id: str) -> Row:
        if any(a["status"] in ("proposed", "unknown") for a in self.actions(job_id)):
            raise InvalidTransitionError("first answer the question about the outside action")
        return self.append(job_id, "Retried", status="queued", note=None, wait_until=None,
                           only_from=("needs_you", "waiting"))

    def cancel(self, job_id: str) -> Row:
        return self.append(job_id, "Cancelled", status="cancelled", note=None, wait_until=None,
                           only_from=("queued", "waiting", "needs_you", "running", "open"))

    def job(self, job_id: str) -> Row:
        with self.store.read() as q:
            row = q._one("SELECT * FROM app_jobs WHERE job_id = %s "
                         "AND owner_role = current_user", (job_id,))
        if row is None:
            raise NotFoundError(f"{job_id} not found")
        return row

    def jobs(self, *, status: tuple[str, ...] | None = None, kind: str | None = None,
             limit: int = 200, mine: bool = False) -> list[Row]:
        """Newest first; ``mine``: only this computer's, oldest first (the worker's queue)."""
        order = "created_at" if mine else "updated_at DESC"
        with self.store.read() as q:
            return q._all(
                "SELECT * FROM app_jobs WHERE owner_role = current_user "
                "AND (%s::text[] IS NULL OR status = ANY(%s)) AND (%s::text IS NULL OR kind = %s) "
                f"AND (NOT %s OR machine = %s) ORDER BY {order} LIMIT %s",
                (list(status) if status else None, list(status) if status else None, kind, kind,
                 mine, self.machine, limit))

    def events(self, job_id: str, after: int = 0) -> list[Row]:
        self.job(job_id)
        with self.store.read() as q:
            rows = q._all("SELECT seq, type, payload_json, occurred_at FROM app_events "
                          "WHERE job_id = %s AND seq > %s ORDER BY seq", (job_id, after))
        return [{"state": {}, **r["payload_json"], "seq": r["seq"], "type": r["type"],
                 "at": r["occurred_at"]} for r in rows]

    def delete(self, job_id: str) -> None:
        """A person erases a chat or task: the journal's audited exception (D-039)."""
        with self.store.connection() as conn, conn.transaction():
            job = self._locked(conn, job_id)
            if job["status"] in ("running", "queued"):
                raise InvalidTransitionError("stop it first")
            conn.execute(b"SELECT set_config('continuum.erasure', 'on', true)")
            conn.execute(b"DELETE FROM app_events WHERE job_id = %s", (job_id,))
            conn.execute(b"DELETE FROM app_actions WHERE job_id = %s", (job_id,))
            conn.execute(b"DELETE FROM app_jobs WHERE job_id = %s", (job_id,))

    # ---- outside actions -----------------------------------------------------------------

    def propose(self, job_id: str, step: int, command: str, fingerprint: str) -> Row:
        """One intent, one action: the same command for the same state of the project is the
        same action, whichever agent asks. Asking again after it ran gets its result."""
        from continuum.core.canonical import sha256_hex

        command = command.strip()
        key = f"{step}:{sha256_hex(command)[:32]}:{fingerprint}"
        now = self.clock.now()
        with self.store.connection() as conn, conn.transaction():
            self._fence(conn)
            job = self._locked(conn, job_id)
            found = conn.execute(b"SELECT * FROM app_actions WHERE job_id = %s "
                                 b"AND operation_key = %s", (job_id, key)).fetchone()
            if found is not None and found["status"] != "failed":
                return found
            if found is not None:                    # nothing happened: a person may allow it again
                self._move_action(conn, job_id, found["action_id"], "proposed", {})
                action_id = found["action_id"]
            else:
                action_id = self.ids.new("act")
                conn.execute(b"INSERT INTO app_actions (action_id, job_id, operation_key, command, "
                             b"status, created_at, updated_at) VALUES "
                             b"(%s, %s, %s, %s, 'proposed', %s, %s)",
                             (action_id, job_id, key, command, now, now))
            self._write(conn, job, "ActionProposed", {
                "command": self.redactor.text(command), "action_id": action_id,
                "action_status": "proposed"}, {})
        return self.action(action_id)

    def action(self, action_id: str) -> Row:
        with self.store.read() as q:
            row = q._one("SELECT a.* FROM app_actions a JOIN app_jobs j USING (job_id) "
                         "WHERE a.action_id = %s AND j.owner_role = current_user", (action_id,))
        if row is None:
            raise NotFoundError(f"action {action_id} not found")
        return row

    def actions(self, job_id: str) -> list[Row]:
        with self.store.read() as q:
            return q._all("SELECT * FROM app_actions WHERE job_id = %s ORDER BY created_at, "
                          "action_id", (job_id,))

    def in_flight(self) -> list[Row]:
        """This computer's actions that started and never reported back."""
        with self.store.read() as q:
            return q._all("SELECT a.* FROM app_actions a JOIN app_jobs j USING (job_id) "
                          "WHERE a.status = 'in_flight' AND j.machine = %s "
                          "AND j.owner_role = current_user", (self.machine,))

    def lost_calls(self, project: str | None) -> list[Row]:
        """Outside actions with an unknown result in the projects' journals, from any AI app
        (what ``CodingContinuity.unresolved`` finds, for every project in one query)."""
        with self.store.read() as q:
            rows = q._all(
                "SELECT s.session_id, s.repo_root AS project, u.occurred_at AS at, "
                " u.payload_json->>'call_key' AS call_key, u.payload_json->>'tool' AS tool, "
                " (SELECT i.payload_json->'input'->>'command' FROM coding_events i "
                "  WHERE i.session_id = u.session_id AND i.type = 'ToolCallStarted' "
                "  AND i.payload_json->>'call_key' = u.payload_json->>'call_key' "
                "  ORDER BY i.seq DESC LIMIT 1) AS command "
                "FROM coding_events u JOIN coding_sessions s USING (session_id) "
                "WHERE u.type = 'ToolCallUnresolved' AND s.status = 'active' "
                "AND s.owner_role = current_user AND u.payload_json->>'effect' = 'external' "
                "AND (%s::text IS NULL OR s.repo_root = %s) "
                "AND NOT EXISTS (SELECT 1 FROM coding_events f WHERE "
                " f.session_id = u.session_id AND f.seq > u.seq AND f.type IN "
                " ('ToolCallFinished', 'ToolCallResolved', 'ToolCallUnresolved') "
                " AND f.payload_json->>'call_key' = u.payload_json->>'call_key') "
                "ORDER BY u.occurred_at DESC LIMIT 50", (project, project))
        return rows

    def decide(self, action_id: str, answer: str) -> Row:
        """A person's answer: yes / no to a proposal; happened / not_happened to a lost result."""
        steps = {"yes": ("proposed", "approved"), "no": ("proposed", "rejected"),
                 "happened": ("unknown", "done"), "not_happened": ("unknown", "failed")}
        if answer not in steps:
            raise SpecValidationError("the answer must be yes, no, happened or not_happened")
        expected, status = steps[answer]
        row = self.action(action_id)
        if row["status"] != expected:
            raise InvalidTransitionError(f"this action is already {row['status']}")
        self.append(row["job_id"], "ActionAnswered", {"answer": answer, "by": "person"},
                    action=(action_id, status), only_from=("needs_you",))
        if not any(a["status"] in ("proposed", "unknown") for a in self.actions(row["job_id"])):
            self.append(row["job_id"], "Resumed", status="queued", note=None,
                        only_from=("needs_you",))
        return self.action(action_id)

    # ---- workflows and schedules -----------------------------------------------------------

    def save_workflow(self, name: str, steps: list[Row], project: str | None,
                      schedule: Any = None, workflow_id: str | None = None) -> Row:
        steps, plan = _steps(steps, self.redactor), when.validate(schedule)
        project = _project(project)
        if project is None:
            raise SpecValidationError("a workflow needs a project folder")
        name = " ".join(name.split())[:120] or _title(steps[0]["text"])
        now = self.clock.now()
        due = when.next_due(plan, now) if plan else None
        with self.store.connection() as conn, conn.transaction():
            row = conn.execute(
                b"INSERT INTO app_workflows (workflow_id, machine, name, project, steps_json, "
                b"schedule_json, next_due, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                b"ON CONFLICT (workflow_id) DO UPDATE SET name = EXCLUDED.name, "
                b"project = EXCLUDED.project, steps_json = EXCLUDED.steps_json, "
                b"schedule_json = EXCLUDED.schedule_json, next_due = EXCLUDED.next_due, "
                b"note = NULL RETURNING *",
                (workflow_id or self.ids.new("wf"), self.machine, name, project, Jsonb(steps),
                 Jsonb(plan) if plan else None, due, now)).fetchone()
        assert row is not None
        return row

    def workflows(self) -> list[Row]:
        with self.store.read() as q:
            return q._all("SELECT * FROM app_workflows WHERE owner_role = current_user "
                          "ORDER BY created_at DESC", ())

    def workflow(self, workflow_id: str) -> Row:
        for w in self.workflows():
            if w["workflow_id"] == workflow_id:
                return w
        raise NotFoundError(f"{workflow_id} not found")

    def delete_workflow(self, workflow_id: str) -> None:
        self.workflow(workflow_id)
        with self.store.connection() as conn, conn.transaction():
            conn.execute(b"DELETE FROM app_workflows WHERE workflow_id = %s", (workflow_id,))

    def run_workflow(self, workflow_id: str) -> str:
        w = self.workflow(workflow_id)
        job_id = self.create("task", w["steps_json"], project=w["project"], title=w["name"],
                             workflow_id=workflow_id)
        assert job_id is not None                    # no due time: never a duplicate
        return job_id

    def start_due(self) -> list[str]:
        """Create the job of every due occurrence, exactly once. Occurrences missed while the
        computer was off become one run, not many; an unfinished earlier run is not doubled."""
        now, started = self.clock.now(), []
        for w in self.workflows():
            if w["machine"] != self.machine or w["next_due"] is None or w["next_due"] > now:
                continue
            note = None
            busy = [j for j in self.jobs(status=("queued", "running", "waiting", "needs_you"))
                    if j["workflow_id"] == w["workflow_id"]]
            if busy:
                note = ("The last planned run was skipped because the one before it is still "
                        "unfinished.")
            else:
                try:
                    job_id = self.create("task", w["steps_json"], project=w["project"],
                                         title=w["name"], workflow_id=w["workflow_id"],
                                         due_at=w["next_due"], worker=True)
                    started += [job_id] if job_id else []
                except SpecValidationError as exc:
                    note = f"The last planned run did not start: {exc}"
            with self.store.connection() as conn, conn.transaction():
                self._fence(conn)
                conn.execute(b"UPDATE app_workflows SET next_due = %s, note = %s "
                             b"WHERE workflow_id = %s AND next_due = %s",
                             (when.next_due(w["schedule_json"], now), note, w["workflow_id"],
                              w["next_due"]))
        return started

    # ---- search --------------------------------------------------------------------------

    def search(self, words: str, limit: int = 40) -> list[Row]:
        """Every chat, task and project history at once, whichever AI app it happened in,
        ranked like the agents' own search (``coding/rank.py``)."""
        words = words.strip()[:300]
        if not query_words(words):
            return []
        with self.store.read() as q:
            found = q._all(
                "WITH asked AS (SELECT string_agg(quote_literal(lexeme), ' | ')::tsquery AS q "
                "FROM unnest(to_tsvector('english', %(w)s))), hits AS ("
                " SELECT 'job' AS source, j.job_id AS id, j.title, j.project, e.type, "
                "  e.occurred_at AS at, e.payload_json - 'state' AS p, ts_rank(e.search, q) AS r"
                " FROM asked, app_events e JOIN app_jobs j USING (job_id)"
                " WHERE e.search @@ q AND j.owner_role = current_user"
                " UNION ALL SELECT 'project', s.session_id, s.goal, s.repo_root, e.type, "
                "  e.occurred_at, e.payload_json, ts_rank(e.search, q)"
                " FROM asked, coding_events e JOIN coding_sessions s USING (session_id)"
                " WHERE e.search @@ q AND s.owner_role = current_user)"
                " SELECT source, id, title, project, type, at, left(COALESCE(p->>'text', "
                "  p->>'goal', p->>'output', p->>'command', p->>'summary', p::text), 20000) "
                "  AS text FROM hits ORDER BY r DESC, at DESC LIMIT %(n)s",
                {"w": words, "n": SEARCHED})  # type: ignore[arg-type]
        found.sort(key=lambda h: h["at"])
        ranking = Words(words, [h["text"] for h in found])
        out = []
        for i in ranking.order()[:limit]:
            text = found[i].pop("text")
            out.append({**found[i], "snippet": _marked(snippet(text, ranking, 240), ranking)})
        return out


def _marked(text: str, ranking: Words) -> str:
    """The words that were found, between the marks the screens look for."""
    words = "|".join(re.escape(w) for w in ranking.words)
    text = text.replace("\x02", "").replace("\x03", "")
    return re.sub(rf"(?i)(?<![a-z0-9])(?:{words})\w*", "\x02\\g<0>\x03", " ".join(text.split()))


def _clean(value: Any) -> Any:
    """PostgreSQL text cannot hold NUL."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    return [_clean(v) for v in value] if isinstance(value, list) else value


def _text(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        raise SpecValidationError("write what you want first")
    if len(text) > MAX_TEXT:
        raise SpecValidationError(f"the text is longer than {MAX_TEXT:,} characters")
    return text


def _title(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= 70 else line[:69].rsplit(" ", 1)[0] + "…"


def _steps(steps: Any, redactor: Redactor) -> list[Row]:
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        raise SpecValidationError(f"between 1 and {MAX_STEPS} steps are needed")
    out = []
    for s in steps:
        if not isinstance(s, dict):
            raise SpecValidationError("a step needs a text")
        check = " ".join(str(s.get("check") or "").split())[:2000]
        out.append({"text": redactor.text(_text(s.get("text"))), "check": check or None})
    return out


def _project(path: str | None) -> str | None:
    return str(canonical_root(path)) if path and path.strip() else None
