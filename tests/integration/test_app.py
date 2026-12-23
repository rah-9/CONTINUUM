# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""The app's jobs, with stand-in agents: real processes, scripted answers, no AI service."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from continuum.app import engines
from continuum.app.engines import Engine
from continuum.app.jobs import Jobs
from continuum.app.worker import Worker
from continuum.coding.service import CodingContinuity
from continuum.core.clock import FakeClock, SystemClock
from continuum.core.errors import InvalidTransitionError, SpecValidationError, StaleOwnerError
from continuum.core.ids import RandomIds
from continuum.core.store import Store

AGENT = r"""
import json, pathlib, sys, time
name, folder = sys.argv[1], pathlib.Path(sys.argv[2])
prompt = sys.stdin.read()
with open(folder / f"{name}.log", "a") as fh: fh.write(json.dumps(prompt) + "\n")
turn = len(open(folder / f"{name}.log").read().splitlines()) - 1
plan = json.loads((folder / f"{name}.json").read_text())
do = plan[min(turn, len(plan) - 1)]
if "sleep" in do: time.sleep(do["sleep"])
for path, text in do.get("files", {}).items(): pathlib.Path(path).write_text(text)
if "limit" in do:
    print(json.dumps({"type": "result", "is_error": True, "result": do["limit"]})); sys.exit(1)
print(json.dumps({"type": "result", "result": do["say"]}))
"""


@dataclass
class App:
    worker: Worker
    jobs: Jobs
    clock: FakeClock
    project: Path
    folder: Path
    coding: CodingContinuity
    again: Callable[[], App]

    def plan(self, name: str, *turns: dict[str, Any]) -> None:
        (self.folder / f"{name}.json").write_text(json.dumps(turns))

    def heard(self, name: str) -> list[str]:
        path = self.folder / f"{name}.log"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    def go(self, job_id: str) -> dict[str, Any]:
        """Work on the job until it waits for something or ends."""
        for _ in range(20):
            job = self.jobs.job(job_id)
            if job["status"] != "queued":
                break
            self.worker.work(job)
        state = self.jobs.replay(job_id)
        for k in ("status", "step", "note", "title"):
            assert state[k] == job_value(self.jobs.job(job_id)[k])
        return self.jobs.job(job_id)

    def types(self, job_id: str) -> list[str]:
        return [e["type"] for e in self.jobs.events(job_id)]


def job_value(value: Any) -> Any:
    return value


@pytest.fixture
def app(store: Store, clock: FakeClock, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> App:
    monkeypatch.setenv("CONTINUUM_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    folder, project = tmp_path / "agents", tmp_path / "project"
    folder.mkdir()
    project.mkdir()
    (folder / "agent.py").write_text(AGENT)
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"],
                 ["config", "user.name", "t"], ["commit", "-q", "--allow-empty", "-m", "start"]):
        subprocess.run(["git", "-C", str(project), *args], check=True)

    def engine(name: str) -> Engine:
        return Engine(name, name.title(), sys.executable, f"run {name} login",
                      lambda a: [str(folder / "agent.py"), name, str(folder)], lambda a: {},
                      engines._read_claude)

    def make() -> App:
        coding = CodingContinuity(store, clock=clock, ids=RandomIds())
        jobs = Jobs(store, clock=clock, ids=RandomIds(), machine="m1")
        worker = Worker(jobs, coding, tmp_path / "home",
                        available=lambda: [engine("ann"), engine("bob")])
        jobs.claim()
        return App(worker, jobs, clock, project, folder, coding, make)

    a = make()
    a.plan("ann", {"say": "ann did it"})
    a.plan("bob", {"say": "bob did it"})
    return a


def task(app: App, text: str = "build it", check: str | None = None, **kw: Any) -> str:
    job_id = app.jobs.create("task", [{"text": text, "check": check}], project=str(app.project),
                             **kw)
    assert job_id
    return job_id


def test_a_task_is_done_and_the_persons_words_stay_theirs(app: App) -> None:
    job_id = task(app)
    assert app.go(job_id)["status"] == "done"
    prompt = app.heard("ann")[0]
    assert prompt.endswith("</continuum_task>\n\nbuild it")
    from continuum.coding.transcript import clean_user_text  # the journal's view of it

    assert clean_user_text(prompt) == "build it"


def test_done_means_the_check_passed_and_a_stuck_agent_makes_room(app: App) -> None:
    app.plan("bob", {"say": "fixed", "files": {"ok.txt": "1"}})
    job_id = task(app, check=f'"{sys.executable}" -c "open(\'ok.txt\')"')
    assert app.go(job_id)["status"] == "done"
    assert len(app.heard("ann")) == 2 and len(app.heard("bob")) == 1
    assert "FileNotFoundError" in app.heard("ann")[1]          # it is told why
    done = app.jobs.events(job_id)[-1]
    assert done["type"] == "StepDone" and done["checked"] is True


def test_a_check_that_never_passes_is_never_called_done(app: App) -> None:
    job_id = task(app, check="exit 3")
    job = app.go(job_id)
    assert job["status"] == "needs_you" and "still fails" in job["note"]
    assert app.types(job_id).count("Checked") == 3
    app.jobs.retry(job_id)                                     # a person may insist
    assert app.go(job_id)["status"] == "needs_you"
    assert app.types(job_id).count("Checked") == 6


def test_a_usage_limit_moves_the_work_to_the_next_app(app: App) -> None:
    app.plan("ann", {"limit": "You've hit your session limit · resets 3pm"})
    job_id = task(app)
    assert app.go(job_id)["status"] == "done"
    prompt = app.heard("bob")[0]
    assert "Ann stopped early" in prompt and "do not start over" in prompt
    assert prompt.count("build it") == 1 and prompt.endswith("</continuum_task>")
    # the next job does not ask the limited app at all
    assert app.go(task(app, "more"))["status"] == "done"
    assert len(app.heard("ann")) == 1


def test_when_every_app_is_at_its_limit_the_work_continues_later_by_itself(app: App) -> None:
    app.plan("ann", {"limit": "usage limit reached"}, {"say": "done now"})
    app.plan("bob", {"limit": "429 Too Many Requests"})
    job_id = task(app)
    job = app.go(job_id)
    assert job["status"] == "waiting" and job["wait_until"] > app.clock.now()
    app.worker.tick()
    assert not app.worker._threads                             # not before its time
    app.clock.advance(31 * 60)
    app.worker.tick()
    for t in list(app.worker._threads.values()):
        t.join(timeout=30)
    assert app.jobs.job(job_id)["status"] == "done"


def test_a_signed_out_app_is_named_with_the_way_to_sign_in(app: App) -> None:
    app.plan("ann", {"limit": "Invalid API key · Please run /login"})
    app.plan("bob", {"limit": "boom"})
    job = app.go(task(app))
    assert job["status"] == "needs_you"
    assert "run ann login" in job["note"] and "boom" in job["note"]


def counter(app: App) -> tuple[str, Callable[[], int]]:
    """An outside effect that can be counted: a line in a file outside the project."""
    out = app.folder / "effects.txt"
    return f'echo x >> "{out}"', lambda: len(out.read_text().split()) if out.exists() else 0


def asks(command: str) -> dict[str, Any]:
    return {"say": f"I need this:\n```continuum-run\n{command}\n```\n"}


def test_an_outside_action_runs_once_after_a_yes(app: App) -> None:
    command, count = counter(app)
    app.plan("ann", asks(command), asks(command))              # it asks again after it ran
    job_id = task(app)
    assert app.go(job_id)["status"] == "needs_you"
    assert count() == 0
    [a] = app.jobs.actions(job_id)
    with pytest.raises(InvalidTransitionError):
        app.jobs.say(job_id, "go on")                          # the question comes first
    app.worker.answer(a["action_id"], "yes")
    with pytest.raises(InvalidTransitionError):
        app.worker.answer(a["action_id"], "yes")               # a double click
    assert app.go(job_id)["status"] == "done"
    assert count() == 1
    assert "succeeded" in app.heard("ann")[1]


def test_a_no_is_final(app: App) -> None:
    command, count = counter(app)
    app.plan("ann", asks(command))
    job_id = task(app)
    app.go(job_id)
    app.worker.answer(app.jobs.actions(job_id)[0]["action_id"], "no")
    assert app.go(job_id)["status"] == "done"
    assert count() == 0


@pytest.mark.parametrize("answer", ["happened", "not_happened"])
def test_a_crash_during_an_outside_action_never_repeats_it(app: App, answer: str) -> None:
    command, count = counter(app)
    app.plan("ann", asks(command), {"say": "carried on"})
    app.coding.capture(str(app.project), [], source="x")
    app.coding.start(str(app.project), "goal", agent="x")
    job_id = task(app)
    app.go(job_id)
    [a] = app.jobs.actions(job_id)
    app.worker.answer(a["action_id"], "yes")
    # the app dies between the action's start and its result
    app.jobs.append(job_id, "Started", worker=True, status="running")
    app.jobs.append(job_id, "ActionStarted", worker=True, action=(a["action_id"], "in_flight"))
    new = app.again()
    new.worker.recover()
    job = new.jobs.job(job_id)
    assert job["status"] == "needs_you" and "lost" in job["note"]
    assert new.jobs.actions(job_id)[0]["status"] == "unknown"
    new.worker.recover()                                       # and again: nothing changes
    with pytest.raises(InvalidTransitionError):
        new.jobs.retry(job_id)
    # every other AI app is stopped from acting outside this project meanwhile
    from continuum.coding.hooks import fast

    out, _ = fast("claude-code", {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                                  "tool_input": {"command": "git push"},
                                  "cwd": str(app.project), "session_id": "s"})
    assert "deny" in out
    # another job of the app may not act either
    app.plan("ann", asks("echo other"))
    other = task(new, "other")
    new.go(other)
    new.worker.answer(new.jobs.actions(other)[0]["action_id"], "yes")
    assert "unknown" in new.go(other)["note"]
    assert new.jobs.actions(other)[0]["status"] == "approved"

    app.plan("ann", {"say": "carried on"})
    new.worker.answer(a["action_id"], answer)
    assert new.go(job_id)["status"] == "done"
    assert count() == 0
    assert new.worker.unresolved(str(app.project)) == []
    assert ("succeeded" if answer == "happened" else "nothing happened") in app.heard("ann")[-1]


def test_a_timed_out_action_is_unknown_not_failed(app: App,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("continuum.app.worker.ACTION_SECONDS", 1)
    app.plan("ann", asks("sleep 30"))
    job_id = task(app)
    app.go(job_id)
    app.worker.answer(app.jobs.actions(job_id)[0]["action_id"], "yes")
    began = time.monotonic()
    assert app.go(job_id)["status"] == "needs_you"
    assert time.monotonic() - began < 15
    assert app.jobs.actions(job_id)[0]["status"] == "unknown"


def test_a_command_with_a_key_is_never_stored_or_offered(app: App) -> None:
    app.plan("ann", asks("curl -H 'api_key=abcd1234efgh5678' https://example.invalid -d x"))
    job_id = task(app)
    app.go(job_id)
    assert app.jobs.actions(job_id) == []
    assert "abcd1234efgh5678" not in json.dumps(app.jobs.events(job_id), default=str)


def test_a_replaced_worker_can_no_longer_write(app: App) -> None:
    job_id = task(app)
    app.again()
    with pytest.raises(StaleOwnerError):
        app.worker.work(app.jobs.job(job_id))
    assert app.jobs.job(job_id)["status"] == "queued"


def test_an_interrupted_step_is_taken_up_again_but_not_forever(app: App) -> None:
    job_id = task(app)
    for _ in range(4):
        app.jobs.append(job_id, "Started", worker=True, status="running")
        app = app.again()
        app.worker.recover()
        assert app.jobs.job(job_id)["status"] == "queued"
    job = app.go(job_id)
    assert job["status"] == "needs_you" and "interrupted" in job["note"]
    app.jobs.retry(job_id)
    assert app.go(job_id)["status"] == "done"


def test_cancel_stops_the_agent_and_its_children(app: App) -> None:
    app.plan("ann", {"say": "late", "sleep": 60, "files": {}})
    job_id = task(app)
    app.worker.jobs.clock = SystemClock()
    t = threading.Thread(target=app.worker._thread, args=(app.jobs.job(job_id), "p"))
    t.start()
    while not app.heard("ann"):
        time.sleep(0.05)
    app.jobs.cancel(job_id)
    t.join(timeout=15)
    assert not t.is_alive()
    assert app.jobs.job(job_id)["status"] == "cancelled"
    assert app.types(job_id)[-1] == "Cancelled"


def test_steps_run_in_order_and_later_ones_know_the_earlier_reports(app: App) -> None:
    app.plan("ann", {"say": "report one"}, {"say": "report two"})
    job_id = app.jobs.create("task", [{"text": "first"}, {"text": "second"}],
                             project=str(app.project))
    assert job_id
    assert app.go(job_id)["status"] == "done"
    first, second = app.heard("ann")
    assert first.endswith("first") and "second" not in first
    assert second.endswith("second") and "report one" in second and "claim" in second


def test_a_chat_moves_between_apps_with_the_whole_conversation(app: App) -> None:
    job_id = app.jobs.create("chat", [{"text": "my dog is Rex"}])
    assert job_id
    assert app.go(job_id)["status"] == "open"
    app.plan("ann", {"limit": "usage limit reached"})
    app.jobs.say(job_id, "what is my dog called?")
    assert app.go(job_id)["status"] == "open"
    prompt = app.heard("bob")[0]
    assert "my dog is Rex" in prompt and "ann did it" in prompt
    assert "what is my dog called?" in prompt
    hits = app.jobs.search("dog Rex")
    assert hits and hits[0]["id"] == job_id


def test_a_long_conversation_says_what_it_leaves_out(app: App) -> None:
    app.plan("ann", {"say": "a" * 70_000}, {"say": "short"})
    job_id = app.jobs.create("chat", [{"text": "FIRST-WORDS"}])
    assert job_id
    app.go(job_id)
    app.jobs.say(job_id, "two")
    app.go(job_id)
    app.jobs.say(job_id, "three")
    app.go(job_id)
    prompt = app.heard("ann")[2]
    assert "FIRST-WORDS" not in prompt and "earlier messages are not shown" in prompt
    whole = prompt.split("conversation is in ")[1].split(")")[0]
    assert "FIRST-WORDS" in Path(whole).read_text()


def test_every_occurrence_runs_once_and_missed_ones_become_one(app: App) -> None:
    w = app.jobs.save_workflow("nightly", [{"text": "tidy"}], str(app.project),
                               {"every": "hour", "at": "00:15"})
    assert app.jobs.start_due() == []
    app.clock.advance(26 * 3600)                               # the computer was off
    [job_id] = app.jobs.start_due()
    assert app.jobs.start_due() == []
    due = app.jobs.job(job_id)["due_at"]
    # a crash after creating the job but before moving the date on: no second job
    with app.jobs.store.connection() as conn, conn.transaction():
        conn.execute(b"UPDATE app_workflows SET next_due = %s", (due,))
    app.go(job_id)
    assert app.jobs.start_due() == []
    app.clock.advance(3600)
    [second] = app.jobs.start_due()
    app.clock.advance(3600)
    assert app.jobs.start_due() == []                          # the earlier one is unfinished
    assert "skipped" in app.jobs.workflow(w["workflow_id"])["note"]
    assert app.jobs.job(second)["status"] == "queued"
    # another computer with the same database leaves it alone
    other = Jobs(app.jobs.store, clock=app.clock, ids=RandomIds(), machine="m2")
    other.claim()
    app.clock.advance(24 * 3600)
    assert other.start_due() == [] and other.jobs(mine=True) == []


def test_a_person_can_erase_a_chat_and_nothing_else_can_change_history(app: App) -> None:
    import psycopg

    job_id = task(app)
    with pytest.raises(InvalidTransitionError):
        app.jobs.delete(job_id)
    app.go(job_id)
    with pytest.raises(psycopg.errors.RaiseException), \
            app.jobs.store.connection() as conn, conn.transaction():
        conn.execute(b"UPDATE app_events SET type = 'x'")
    app.jobs.delete(job_id)
    assert app.jobs.jobs() == [] and app.jobs.search("build") == []


def test_wrong_input_is_refused(app: App) -> None:
    for bad in ([], [{"text": " "}], [{"text": "x"}] * 31, "x"):
        with pytest.raises(SpecValidationError):
            app.jobs.create("task", bad, project=str(app.project))  # type: ignore[arg-type]
    with pytest.raises(SpecValidationError):
        app.jobs.create("task", [{"text": "x"}])
    for plan in ({"every": "minute"}, {"every": "day", "at": "25:00"},
                 {"every": "week", "day": 9}):
        with pytest.raises(SpecValidationError):
            app.jobs.save_workflow("w", [{"text": "x"}], str(app.project), plan)


def test_the_hook_asks_through_the_app_and_never_lets_the_action_run(
        app: App, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from continuum.coding.hooks import fast

    report = tmp_path / "asks.jsonl"
    monkeypatch.setenv("CONTINUUM_JOB_REPORT", str(report))
    call = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": str(app.project),
            "session_id": "s", "tool_input": {"command": "npm publish"}}
    for agent in ("claude-code", "codex", "gemini", "opencode"):
        out, _ = fast(agent, dict(call))
        assert "deny" in out and "Continuum itself then runs it" in out
    assert json.loads(report.read_text().splitlines()[0])["command"] == "npm publish"
    out, _ = fast("claude-code", {**call, "tool_input": {"command": "pytest -q"}})
    assert out == ""


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
def test_agents_do_not_outlive_the_app(tmp_path: Path) -> None:
    mark = tmp_path / "alive"
    proc = subprocess.Popen(
        [sys.executable, "-m", "continuum.app.child", "60", "--", "/bin/sh", "-c",
         f"(while :; do date +%s%N > '{mark}'; sleep 0.1; done) & wait"], stdin=subprocess.PIPE)
    while not mark.exists():
        time.sleep(0.05)
    assert proc.stdin
    proc.stdin.close()                                         # what the kernel does for a dead app
    assert proc.wait(timeout=10) == 125
    time.sleep(0.3)
    before = mark.read_text()
    time.sleep(0.5)
    assert mark.read_text() == before


def test_the_time_of_day_survives_a_clock_change() -> None:
    from zoneinfo import ZoneInfo

    from continuum.app.schedule import next_due

    berlin = ZoneInfo("Europe/Berlin")
    plan = {"every": "day", "at": "09:00"}
    before = next_due(plan, datetime(2026, 3, 27, 12, tzinfo=UTC), berlin)
    after = next_due(plan, before + timedelta(hours=1), berlin)
    assert (before.hour, after.hour) == (8, 7)                 # UTC; 9:00 on the wall both times
    weekday = next_due({"every": "weekday", "at": "09:00"}, datetime(2026, 3, 27, 12, tzinfo=UTC),
                       berlin)
    assert weekday.date().isoformat() == "2026-03-30"


def test_a_refused_push_failed_and_is_not_a_mystery(app: App) -> None:
    app.plan("ann", asks("git push nowhere main"), {"say": "I could not push"})
    job_id = task(app)
    app.go(job_id)
    app.worker.answer(app.jobs.actions(job_id)[0]["action_id"], "yes")
    assert app.go(job_id)["status"] == "done"
    assert app.jobs.actions(job_id)[0]["status"] == "failed"
    assert "nothing happened" in app.heard("ann")[1]


def test_a_push_that_did_arrive_is_proven_without_asking(app: App, tmp_path: Path) -> None:
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    subprocess.run(["git", "-C", str(app.project), "remote", "add", "origin", str(remote)],
                   check=True)
    app.plan("ann", asks("git push origin main"), {"say": "released"})
    job_id = task(app)
    app.go(job_id)
    [a] = app.jobs.actions(job_id)
    app.worker.answer(a["action_id"], "yes")
    app.jobs.append(job_id, "Started", worker=True, status="running")
    app.jobs.append(job_id, "ActionStarted", worker=True, action=(a["action_id"], "in_flight"))
    subprocess.run(["git", "-C", str(app.project), "push", "-q", "origin", "main"], check=True)
    new = app.again()
    new.worker.recover()                                       # it arrived; then the app died
    assert new.jobs.actions(job_id)[0]["status"] == "done"
    assert new.go(job_id)["status"] == "done"


def test_only_the_person_reaches_the_app(app: App) -> None:
    from fastapi.testclient import TestClient

    from continuum.app.server import create_app

    api = create_app(app.worker, "k" * 40)

    def client(**kw: Any) -> TestClient:
        return TestClient(api, base_url="http://127.0.0.1:47620", client=("127.0.0.1", 5000),
                          follow_redirects=False, **kw)

    stranger = client()
    assert stranger.get("/api/state").status_code == 401
    assert stranger.get("/").status_code == 401
    assert stranger.get("/?key=wrong").status_code == 401
    assert stranger.post("/api/jobs", json={}).status_code == 401
    assert stranger.get("/ui/../jobs.py").status_code in (401, 404)
    person = client()
    first = person.get("/?key=" + "k" * 40)
    assert first.status_code == 303
    cookie = first.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert "default-src 'self'" in person.get("/").headers["content-security-policy"]
    assert person.get("/api/state", headers={"host": "evil.example"}).status_code == 403
    assert person.post("/api/stop", headers={"origin": "https://evil.example"}).status_code == 403
    made = person.post("/api/jobs", json={"kind": "task", "project": str(app.project),
                                          "steps": [{"text": "x"}]})
    assert made.status_code == 201
    job_id = made.json()["job_id"]
    assert person.post(f"/api/jobs/{job_id}/delete", json={}).status_code == 409
    app.go(job_id)
    shown = person.get(f"/api/jobs/{job_id}").json()
    assert shown["job"]["status"] == "done"
    assert person.get("/api/search?q=x").status_code == 200
    assert person.get("/api/jobs/nope").status_code == 404
    bad = person.post("/api/folders", json={"parent": str(app.project), "name": "../x"})
    assert bad.status_code == 422
    fresh = person.post("/api/folders", json={"parent": str(app.project), "name": "new"})
    assert (app.project / "new" / ".git").is_dir() and fresh.status_code == 200
    saved = person.post("/api/workflows", json={"project": str(app.project), "name": "w",
                                                "steps": [{"text": "x"}]}).json()
    assert person.post(f"/api/workflows/{saved['workflow_id']}/run", json={}).status_code == 200
    assert person.get("/api/state").json()["workflows"][0]["name"] == "w"
