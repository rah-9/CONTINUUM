# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""Runs the app's jobs: one step at a time, on whichever installed AI app can do it.

What makes this more than starting a program (D-057):

* **It carries on by itself.** An app that reached its usage limit, is signed out or fails is
  replaced by the next one, which continues from the project's files and journal. When all
  of them are at their limit, the job waits and continues later.
* **Done means checked.** A step with a check is finished only when Continuum ran that
  command and it passed. Without one, the agent's report is shown as its claim.
* **Outside actions happen once.** Agents ask, a person answers, Continuum runs the command.
  Its start is on record before it runs, so a crash in between leaves an *unknown* action,
  and that is never run again until a person says what happened.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

from continuum.app import child, engines
from continuum.app.engines import Access, Engine, Reading
from continuum.app.jobs import Jobs, Row
from continuum.coding.reconcile import probe_push
from continuum.coding.recorder import ambiguous
from continuum.core.errors import ContinuumError, InvalidTransitionError, StaleOwnerError
from continuum.core.redaction import REDACTED

PARALLEL = 3
STEP_SECONDS = 2 * 3600
CHECK_SECONDS = 1800
ACTION_SECONDS = 1800
CHECK_ROUNDS = 3                 # an agent gets this many tries to make a check pass
MAX_INTERRUPTIONS = 3
LIMIT_PAUSE = timedelta(minutes=30)
SIGN_IN_PAUSE = timedelta(minutes=10)
FAILURE_PAUSE = timedelta(minutes=2)
CONVERSATION_CHARS = 60_000
OUTPUT_CHARS = 20_000
LOST = "The result of an outside action was lost."
ASK = re.compile(r"^```continuum-run[ \t]*\n(.*?)\n```[ \t]*$", re.S | re.M)

RULES = """You are working for a person through the Continuum app. Nobody watches while you work, \
so do not ask questions you can answer yourself; decide sensibly and say what you decided.
- Work only inside this project folder.
- Never push, publish, deploy, send or change anything outside the project yourself. When the \
work needs it, end your answer with one block per command, exactly like this:
```continuum-run
git push origin main
```
The person is asked, and Continuum then runs that exact command once and tells you the result.
- End with a short report in plain words: what you did, what you checked, what is left."""
CHAT_RULES = """You are talking with a person through the Continuum app. Answer in plain words. \
Search the web when the answer depends on current facts, and name your sources. This chat \
belongs to no project; the current folder is an empty scratch folder."""


class Stopped(Exception):
    """The person cancelled the job, or the app is closing."""


class Worker:
    def __init__(self, jobs: Jobs, coding: Any, folder: Path, *,
                 available: Callable[[], list[Engine]] | None = None) -> None:
        self.jobs, self.coding, self.folder = jobs, coding, folder
        self.available = available or installed
        self.paused: dict[str, Row] = {}         # engine id -> until, why, kind
        self.live: dict[str, Row] = {}           # job id -> what its agent is doing now
        self._threads: dict[str, threading.Thread] = {}
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._folders: set[str] = set()

    # ---- the loop --------------------------------------------------------------------------

    def recover(self) -> None:
        """After a crash: agents are gone (child.py), so their steps are taken up again. An
        outside action that had started may or may not have happened."""
        for a in self.jobs.in_flight():
            job = self.jobs.job(a["job_id"])
            self._finish_action(job, a, "unknown", None,
                                "Continuum was closed while this was running.")
            if self.jobs.action(a["action_id"])["status"] == "unknown":
                self._needs_you(job, LOST, lost=True)
        for job in self.jobs.jobs(status=("running",), mine=True):
            self.jobs.append(job["job_id"], "Interrupted", worker=True, status="queued")

    def run(self) -> None:
        self.jobs.claim()
        self.recover()
        try:
            while not self._stop.is_set():
                self.tick()
                self._wake.wait(1.0)
                self._wake.clear()
        except StaleOwnerError:
            self._stop.set()

    def wake(self) -> None:
        self._wake.set()

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        for t in list(self._threads.values()):
            t.join(timeout=10)

    @property
    def closed(self) -> bool:
        return self._stop.is_set()

    def tick(self) -> None:
        try:
            self.jobs.start_due()
            self._threads = {k: t for k, t in self._threads.items() if t.is_alive()}
            now = self.jobs.clock.now()
            for job in self.jobs.jobs(status=("queued", "waiting"), mine=True):
                if len(self._threads) >= PARALLEL:
                    break
                place = job["project"] or job["job_id"]
                if job["job_id"] in self._threads or place in self._folders or (
                        job["status"] == "waiting" and job["wait_until"]
                        and job["wait_until"] > now):
                    continue                         # one agent at a time in a project
                self._folders.add(place)
                thread = threading.Thread(target=self._thread, args=(job, place), daemon=True)
                self._threads[job["job_id"]] = thread
                thread.start()
        except StaleOwnerError:
            raise
        except Exception as exc:                     # e.g. the database restarts: try again
            self._log(f"tick: {type(exc).__name__}: {exc}")

    def _thread(self, job: Row, place: str) -> None:
        try:
            self.work(job)
        except (Stopped, StaleOwnerError, InvalidTransitionError):
            pass                                     # cancelled meanwhile, or replaced
        except Exception as exc:
            self._log(f"{job['job_id']}: {type(exc).__name__}: {exc}")
            with contextlib.suppress(Exception):
                self._needs_you(job, f"Something went wrong: {exc}")
        finally:
            self.live.pop(job["job_id"], None)
            self._folders.discard(place)
            self.wake()

    # ---- one job ---------------------------------------------------------------------------

    def work(self, job: Row) -> None:
        """Take a job as far as it goes: to its end, to a question, or to a wait."""
        job_id = job["job_id"]
        job = self.jobs.append(job_id, "Started", worker=True, status="running", note=None,
                               wait_until=None, only_from=("queued", "waiting"))
        while True:
            if not self._approved_actions(job):
                return
            step = job["steps_json"][min(job["step"], len(job["steps_json"]) - 1)]
            events = self.jobs.events(job_id)
            # an answer given before a crash is not asked for again
            if not _answered(events):
                if not self._ask_agent(job, step, events):
                    return
                events = self.jobs.events(job_id)
            if not self._collect_actions(job, _last(events, "Answered")):
                return
            if job["kind"] == "chat":
                self.jobs.append(job_id, "Finished", worker=True, status="open",
                                 only_from=("running",))
                return
            if step["check"] and not self._check(job, step["check"]):
                if _rounds(self.jobs.events(job_id)) >= CHECK_ROUNDS:
                    self._needs_you(job, f"The check still fails after {CHECK_ROUNDS} tries.")
                    return
                continue
            following = job["step"] + 1
            last = following >= len(job["steps_json"])
            job = self.jobs.append(job_id, "StepDone", {
                "step": job["step"], "checked": bool(step["check"])}, worker=True,
                step=job["step"] if last else following, status="done" if last else "running",
                only_from=("running",))
            if last:
                return

    def _ask_agent(self, job: Row, step: Row, events: list[Row]) -> bool:
        """One answer from one agent; False when the job now waits for something."""
        job_id = job["job_id"]
        if sum(e["type"] == "Interrupted" for e in _since_person(events)) > MAX_INTERRUPTIONS:
            self._needs_you(job, "It was interrupted several times in a row.")
            return False
        tried: list[str] = []
        while True:
            # an agent that failed the same check twice makes room for another one
            stuck = [] if tried or _rounds(events) < CHECK_ROUNDS - 1 else [
                e.id for e in self.available() if e.name == (_last(events, "Answered")
                                                             or {}).get("engine")]
            engine = self._pick([*tried, *stuck], events) or self._pick(tried, events)
            if engine is None:
                return self._no_engine(job, tried)
            events = self.jobs.events(job_id)
            prompt = self._prompt(job, step, events, engine)
            self.jobs.append(job_id, "Asked", {"engine": engine.name}, worker=True,
                             only_from=("running",))
            reading, code = self._run_agent(job, engine, prompt)
            outcome, why = reading.outcome(code)
            if code == child.TIMED_OUT:
                outcome, why = "error", "It worked for two hours without finishing."
            if outcome == "ok":
                self.paused.pop(engine.id, None)
                self.jobs.append(job_id, "Answered", {
                    "engine": engine.name, "text": reading.answer,
                    "asks": self._reported(job)}, worker=True, only_from=("running",))
                return True
            pause = {"limit": LIMIT_PAUSE, "sign_in": SIGN_IN_PAUSE}.get(outcome, FAILURE_PAUSE)
            self.paused[engine.id] = {"until": self.jobs.clock.now() + pause, "kind": outcome,
                                      "why": self.jobs.redactor.text(why)}
            tried.append(engine.id)
            self.jobs.append(job_id, "AgentStopped", {
                "engine": engine.name, "reason": outcome, "text": why,
                "partial": reading.answer[-4000:] if outcome == "limit" else ""}, worker=True)

    def _pick(self, tried: list[str], events: list[Row]) -> Engine | None:
        """The app that answered last in this job (it is known to work), else the first."""
        now = self.jobs.clock.now()
        usable = [e for e in self.available() if e.id not in tried
                  and not (e.id in self.paused and self.paused[e.id]["until"] > now)]
        last = _last(events, "Answered")
        return next((e for e in usable if last and e.name == last["engine"]),
                    usable[0] if usable else None)

    def _no_engine(self, job: Row, tried: list[str]) -> bool:
        known = self.available()
        if not known:
            self._needs_you(job, "No AI app was found on this computer. Install one, for "
                                 "example Claude Code, Codex, OpenCode or Gemini CLI, and "
                                 "sign in to it.")
            return False
        limited = [self.paused[e.id]["until"] for e in known
                   if self.paused.get(e.id, {}).get("kind") == "limit"]
        if limited:
            self.jobs.append(job["job_id"], "Waiting", worker=True, status="waiting",
                             wait_until=min(limited), only_from=("running",),
                             note="Your AI apps reached their usage limit. This continues by "
                                  "itself when one of them is available again.")
            return False
        lines = []
        for e in known:
            state = self.paused.get(e.id, {})
            reason = (f"not signed in ({e.sign_in})" if state.get("kind") == "sign_in" else
                      "failed: " + (str(state.get("why") or "").strip().splitlines()
                                    or ["unknown"])[-1][:200])
            lines.append(f"{e.name}: {reason}")
        self.paused = {k: v for k, v in self.paused.items() if v["kind"] == "limit"}
        self._needs_you(job, "None of your AI apps could do this. " + "; ".join(lines))
        return False

    # ---- what the agent is told ---------------------------------------------------------------

    def _prompt(self, job: Row, step: Row, events: list[Row], engine: Engine) -> str:
        """The person's words as they are; everything Continuum adds stands inside a
        ``continuum_task`` tag, which the journal does not record as theirs."""
        if job["project"] is None:
            return self._chat_prompt(job, events)
        said = [e for e in events if e["type"] in ("Created", "Said") and e.get("text")]
        words = str(said[-1]["text"] if said else step["text"])
        parts = [RULES]
        steps = job["steps_json"]
        if job["kind"] == "chat":
            talk = self._conversation(job, events)
            if talk:
                parts.append("The conversation so far:\n" + talk)
        else:
            if len(steps) > 1:
                parts.append(f"This is step {job['step'] + 1} of {len(steps)} of "
                             f"\"{job['title']}\". Do only this step.")
                reports = [f"Report on step {e['step'] + 1} (its author's claim):\n{_clip(r)}"
                           for e, r in _reports(events)]
                parts += reports[-5:]
            if step["check"]:
                parts.append("The step is finished when this command succeeds. Continuum runs it "
                             f"after you: {step['check']}")
        here = _this_step(events)
        already = any(e["type"] == "Asked" for e in here)
        if already and job["kind"] != "chat":
            parts.append("Someone already worked on this step"
                         + "".join(f"; {e['engine']} stopped early" for e in here
                                   if e["type"] == "AgentStopped")
                         + ". Look at the files as they are now and continue; do not start over.")
            last = _last(here, "Answered")
            if last:
                parts.append("The last report (a claim, not proof):\n" + _clip(last["text"]))
        failed = _last(here, "Checked")
        if failed and not failed["passed"] and _last(here, "Checked", "Answered") is failed:
            parts.append(f"The check failed. Its output:\n{failed['output'][-6000:]}\n"
                         "Fix the cause. Do not weaken or skip the check.")
        parts += self._results(job)
        if job["kind"] == "chat":
            new, task = words, ""
        else:
            answered = [e for e in here if e["type"] == "Said"]
            task = "The step:\n" + step["text"]
            if answered:
                parts.append(task)
                task = "The person added: " + answered[-1]["text"]
                new = answered[-1]["text"]
            else:
                new = step["text"]
        fresh = _last(events, "Created", "Said", "Asked", "StepDone")
        if fresh is not None and fresh["type"] == "Asked":      # their words are on record
            parts.append("Continue. The person's last message:\n" + words
                         if job["kind"] == "chat" else task)
            return _task("\n\n".join(parts))
        return _task("\n\n".join(parts)) + "\n\n" + new

    def _chat_prompt(self, job: Row, events: list[Row]) -> str:
        talk = self._conversation(job, events)
        words = [e["text"] for e in events if e["type"] in ("Created", "Said") and e.get("text")]
        parts = [CHAT_RULES, *(["The conversation so far:\n" + talk] if talk else [])]
        return _task("\n\n".join(parts)) + "\n\n" + str(words[-1])

    def _conversation(self, job: Row, events: list[Row]) -> str:
        turns = [f"{'Person' if e['type'] != 'Answered' else e['engine']}: {e['text']}"
                 for e in events if e["type"] in ("Created", "Said", "Answered") and e.get("text")]
        spoken = [e["type"] for e in events if e["type"] in ("Created", "Said", "Answered")
                  and e.get("text")]
        if spoken and spoken[-1] != "Answered":
            turns = turns[:-1]                       # the new message follows on its own
        kept: list[str] = []
        size = 0
        for turn in reversed(turns):
            size += len(turn)
            if size > CONVERSATION_CHARS and kept:
                whole = self._scratch(job) / "conversation.md"
                whole.write_text("\n\n".join(turns), encoding="utf-8")
                kept.append(f"({len(turns) - len(kept)} earlier messages are not shown here; the "
                            f"whole conversation is in {whole})")
                break
            kept.append(turn)
        return "\n\n".join(reversed(kept))

    def _results(self, job: Row) -> list[str]:
        out = []
        for a in self.jobs.actions(job["job_id"]):
            if not a["operation_key"].startswith(f"{job['step']}:"):
                continue
            said = {"done": "was run once and succeeded; do not ask for it again",
                    "failed": f"was run and failed (code {a['exit_code']}); nothing happened",
                    "rejected": "was refused by the person; do not ask for it again"}.get(
                        a["status"])
            if said:
                out.append(f"Outside action `{a['command']}` {said}."
                           + (f" Output:\n{a['output'][-3000:]}" if a["output"] else ""))
        return out

    # ---- outside actions -----------------------------------------------------------------------

    def _collect_actions(self, job: Row, answer: Row | None) -> bool:
        """Turn what the agent asked for into questions; False when one is open."""
        job_id = job["job_id"]
        asked = list(answer.get("asks") or []) if answer else []
        asked += [m.strip() for m in ASK.findall(str((answer or {}).get("text") or ""))]
        if job["project"] is None:
            asked = []
        now = self._fingerprint(job) if asked else ""
        for command in dict.fromkeys(asked):
            if REDACTED in command:                  # removed when the answer was stored
                self.jobs.append(job_id, "Note", {"text":
                    "The agent asked for a command that contains a password or key. It was not "
                    "offered to you, because it would be stored. Put the secret in an environment "
                    "variable instead."}, worker=True)
                continue
            self.jobs.propose(job_id, job["step"], command, now)
        states = {a["status"] for a in self.jobs.actions(job_id)}
        if "unknown" in states or "proposed" in states:
            self._needs_you(job, LOST if "unknown" in states else
                            "It wants to do something outside the project.")
            return False
        return True

    def _approved_actions(self, job: Row) -> bool:
        """Run what the person allowed. False when a result was lost."""
        ran = False
        for a in self.jobs.actions(job["job_id"]):
            if a["status"] != "approved":
                continue
            blocked = self.unresolved(job["project"])
            if blocked:                              # AGENTS.md invariant 8, across apps
                self._needs_you(job, "Another outside action in this project has an unknown "
                                     "result. Answer that question first, then continue.")
                return False
            self.jobs.append(job["job_id"], "ActionStarted", worker=True,
                             action=(a["action_id"], "in_flight"), only_from=("running",))
            code, output = self._command(job, a["command"], ACTION_SECONDS, "running")
            if self._stop.is_set():
                raise Stopped                        # recover() records the lost result
            lost = code is None or ambiguous("ok" if code == 0 else "error", output)
            status = "unknown" if lost else "done" if code == 0 else "failed"
            self._finish_action(job, a, status, code, output)
            if self.jobs.action(a["action_id"])["status"] == "unknown":
                self._needs_you(job, LOST, lost=True)
                return False
            ran = True
        if ran:
            self.jobs.append(job["job_id"], "ActionsReported", worker=True)
        return True

    def _finish_action(self, job: Row, a: Row, status: str, code: int | None,
                       output: str) -> None:
        proof = probe_push(job["project"], a["command"]) if status == "unknown" else None
        if proof:                                    # the remote shows it: no need to ask
            status, output = "done", f"{output}\n{proof['evidence']}"
        self.jobs.append(job["job_id"], "ActionFinished", {
            "command": a["command"], "exit_code": code, "output": output[-OUTPUT_CHARS:]},
            worker=True, action=(a["action_id"], status))
        # every other AI app learns of it from the project's journal, a lost result included
        self._journal(job, a, status, code, output)

    def _journal(self, job: Row, a: Row, status: str, code: int | None, output: str) -> None:
        common = {"v": 1, "app": "continuum", "event": "app", "chat": job["job_id"],
                  "agent_id": None, "agent_type": None, "call_key": f"id:{a['action_id']}",
                  "call_id": a["action_id"], "tool": "Bash", "kind": "shell", "server": None,
                  "effect": "external", "skill": None, "input": {"command": a["command"]}}
        with contextlib.suppress(ContinuumError, OSError):
            out = self.coding.record_activity(job["project"], [
                {**common, "phase": "start"},
                {**common, "phase": "finish", "output": output, "exit_code": code, "status":
                 {"done": "ok", "failed": "error"}.get(status, "interrupted")}],
                source="continuum", chat_id=job["job_id"])
            self._refresh_blocks(out.get("session_id"))

    def _refresh_blocks(self, session_id: str | None) -> None:
        from continuum.coding.hooks import _update_blocks

        if session_id:
            _update_blocks(self.coding, session_id)

    def answer(self, action_id: str, answer: str) -> Row:
        """A person's answer, also written to the project's journal when a result was lost."""
        row = self.jobs.decide(action_id, answer)
        if answer in ("happened", "not_happened"):
            job = self.jobs.job(row["job_id"])
            for u in self.unresolved(job["project"]):
                if u["call_key"].endswith(action_id):
                    self.settle(u["session_id"], u["call_key"], answer)
        self.wake()
        return row

    def settle(self, session_id: str, call_key: str, answer: str) -> None:
        """A person says what became of a lost action from any AI app."""
        self.coding.resolve_unknown(
            session_id, call_key, "applied" if answer == "happened" else "not_applied",
            actor="app", reason="answered in the Continuum app")
        self._refresh_blocks(session_id)
        self.wake()

    def unresolved(self, project: str | None) -> list[Row]:
        """Lost outside actions of a project (of all projects when None), from any AI app."""
        return self.jobs.lost_calls(project)

    # ---- programs -------------------------------------------------------------------------------

    def _scratch(self, job: Row) -> Path:
        path = self.folder / "work" / str(job["job_id"])
        path.mkdir(parents=True, exist_ok=True)
        return path

    def forget_files(self, job_id: str) -> None:
        """What an erased chat or task left on disk."""
        shutil.rmtree(self.folder / "work" / Path(job_id).name, ignore_errors=True)

    def _run_agent(self, job: Row, engine: Engine, prompt: str) -> tuple[Reading, int]:
        scratch = self._scratch(job)
        chat = scratch / "folder"
        chat.mkdir(exist_ok=True)
        access = Access(folder=job["project"] or str(chat), write=job["project"] is not None,
                        scratch=str(chat))
        given, report = scratch / "prompt.md", scratch / "asks.jsonl"
        given.write_text(prompt, encoding="utf-8")
        report.write_text("", encoding="utf-8")
        reading = Reading(engine)
        self.live[job["job_id"]] = {"engine": engine.name, "reading": reading}
        path = engines.program(engine)
        code = self._run(job, [path or engine.program, *engine.argv(access)], access.folder,
                         engines.environment(engine, access, report), given, STEP_SECONDS,
                         reading.line)
        given.unlink(missing_ok=True)
        return reading, code

    def _reported(self, job: Row) -> list[str]:
        """The outside commands Continuum's hook refused during this run."""
        out = []
        with contextlib.suppress(OSError):
            for line in (self._scratch(job) / "asks.jsonl").read_text("utf-8").splitlines():
                with contextlib.suppress(ValueError):
                    command = json.loads(line).get("command")
                    if command:
                        out.append(str(command).strip())
        return out

    def _command(self, job: Row, command: str, seconds: float, doing: str
                 ) -> tuple[int | None, str]:
        """A command line the person wrote or allowed. No code: its result is not known."""
        lines: list[str] = []
        self.live[job["job_id"]] = {"engine": "Continuum", "doing": f"{doing}: {command}"}
        env = {k: v for k, v in os.environ.items() if k != "CONTINUUM_DATABASE_URL"}
        env |= {"GIT_TERMINAL_PROMPT": "0", "PWD": str(job["project"])}
        shell = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", command] \
            if sys.platform == "win32" else ["/bin/sh", "-c", command]
        code = self._run(job, shell, str(job["project"]), env, None, seconds, lines.append)
        output = "\n".join(lines)
        # above 128: ended by a signal; exactly 128 is git saying no
        if code in (child.TIMED_OUT, child.STOPPED) or code > 128:
            return None, output
        return code, output

    def _run(self, job: Row, argv: list[str], folder: str, env: dict[str, str],
             given: Path | None, seconds: float, line: Callable[[str], None]) -> int:
        if given:
            env = {**env, "CONTINUUM_CHILD_INPUT": str(given)}
        proc = subprocess.Popen(  # noqa: S603
            [sys.executable, "-m", "continuum.app.child", str(seconds), "--", *argv],
            cwd=folder, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        assert proc.stdin is not None
        assert proc.stdout is not None
        held, printed = proc.stdin, proc.stdout
        cancelled, ended = threading.Event(), threading.Event()

        def watch() -> None:
            while not ended.wait(0.5):
                with contextlib.suppress(Exception):
                    if self._stop.is_set() or \
                            self.jobs.job(job["job_id"])["status"] == "cancelled":
                        cancelled.set()
                        with contextlib.suppress(OSError):
                            held.close()             # child.py stops everything
                        return

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        for raw in printed:
            line(raw.decode("utf-8", "replace").rstrip("\r\n"))
        code = proc.wait()
        ended.set()
        watcher.join(timeout=5)
        with contextlib.suppress(OSError):
            held.close()
        if cancelled.is_set() and not self._running_action(job):
            raise Stopped
        return int(code)

    def _running_action(self, job: Row) -> bool:
        return any(a["status"] == "in_flight" for a in self.jobs.actions(job["job_id"]))

    def _check(self, job: Row, command: str) -> bool:
        code, output = self._command(job, command, CHECK_SECONDS, "checking")
        passed = code == 0
        self.jobs.append(job["job_id"], "Checked", {
            "command": command, "passed": passed, "exit_code": code,
            "output": output[-OUTPUT_CHARS:]}, worker=True, only_from=("running",))
        return passed

    def _fingerprint(self, job: Row) -> str:
        from continuum.coding.repo import observe

        return hashlib.sha256(repr(observe(Path(job["project"]))).encode()).hexdigest()[:32]

    def _needs_you(self, job: Row, note: str, *, lost: bool = False) -> None:
        """A lost result is asked about even when the job was cancelled meanwhile."""
        self.jobs.append(job["job_id"], "NeedsYou", worker=True, status="needs_you", note=note,
                         only_from=None if lost else ("running",))

    def _log(self, line: str) -> None:
        with contextlib.suppress(OSError), \
                open(self.folder / "app.log", "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%dT%H:%M:%S ")
                     + self.jobs.redactor.text(line)[:2000] + "\n")


def installed() -> list[Engine]:
    return [e for e in engines.ENGINES if engines.program(e)]


# ---- reading a job's events ------------------------------------------------------------------


def _last(events: list[Row], *types: str) -> Row | None:
    return next((e for e in reversed(events) if e["type"] in types), None)


def _this_step(events: list[Row]) -> list[Row]:
    done = max((i for i, e in enumerate(events) if e["type"] == "StepDone"), default=-1)
    return events[done + 1:]


def _since_person(events: list[Row]) -> list[Row]:
    at = max((i for i, e in enumerate(events) if e["type"] in ("Said", "Retried", "Answered")),
             default=-1)
    return events[at + 1:]


def _answered(events: list[Row]) -> bool:
    """Whether the newest thing asked of an agent has been answered already."""
    last = next((e for e in reversed(events) if e["type"] in (
        "Created", "Said", "Retried", "Answered", "StepDone", "Checked", "ActionsReported")
        or (e["type"] == "ActionAnswered" and e["answer"] in ("happened", "not_happened"))), None)
    return last is not None and (last["type"] == "Answered"
                                 or (last["type"] == "Checked" and last["passed"]))


def _rounds(events: list[Row]) -> int:
    here = _this_step(events)
    start = max((i for i, e in enumerate(here) if e["type"] in ("Said", "Retried")), default=-1)
    return sum(e["type"] == "Checked" and not e["passed"] for e in here[start + 1:])


def _reports(events: list[Row]) -> list[tuple[Row, str]]:
    out, text = [], ""
    for e in events:
        if e["type"] == "Answered":
            text = e["text"]
        elif e["type"] == "StepDone":
            out.append((e, text))
    return out


def _clip(text: str, limit: int = 3000) -> str:
    return text if len(text) <= limit else text[:limit] + " [shortened]"


def _task(text: str) -> str:
    # the tag must close where Continuum closes it, whatever an agent wrote in a report
    text = text.replace("</continuum_task", "<\\/continuum_task")
    return f"<continuum_task>\n{text}\n</continuum_task>"
