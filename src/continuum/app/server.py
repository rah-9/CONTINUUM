# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""The app's local web server: the screens (ui/) and what they call.

Everything here is a person's own action, so it needs the key that only ``continuum app``
hands to the person's browser (a cookie no other site can send). There is no MCP or model
access to it (AGENTS.md: human decisions are never exposed to a model)."""

from __future__ import annotations

import hmac
import os
import subprocess
from importlib import resources
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel

from continuum import __version__
from continuum.app import engines, schedule
from continuum.app.jobs import Row
from continuum.app.worker import Worker
from continuum.core.errors import (
    ContinuumError,
    InvalidTransitionError,
    NotFoundError,
    SpecValidationError,
)
from continuum.interfaces.loopback import protect

COOKIE = "continuum_app"
HEADERS = {"Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; "
                                      "base-uri 'none'; form-action 'none'",
           "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
           "Cache-Control": "no-store"}
FILES = {"app.js": "text/javascript", "app.css": "text/css"}
CLOSED = ("<!doctype html><meta charset=utf-8><title>Continuum</title>"
          "<p style='font:16px system-ui;margin:3rem'>Open the app with "
          "<code>continuum app</code>.")


class Step(BaseModel):
    text: str
    check: str | None = None


class NewJob(BaseModel):
    kind: Literal["chat", "task"]
    steps: list[Step]
    project: str | None = None
    title: str = ""


class Words(BaseModel):
    text: str


class Answer(BaseModel):
    answer: Literal["yes", "no", "happened", "not_happened"]


class Lost(BaseModel):
    session_id: str
    call_key: str
    answer: Literal["happened", "not_happened"]


class Workflow(BaseModel):
    workflow_id: str | None = None
    name: str = ""
    project: str
    steps: list[Step]
    schedule: dict[str, Any] | None = None


class NewFolder(BaseModel):
    parent: str
    name: str


def create_app(worker: Worker, key: str, *, stop: Any = None, on_schedules: Any = None) -> FastAPI:
    jobs = worker.jobs
    app = FastAPI(title="Continuum app", version=__version__, docs_url=None, redoc_url=None,
                  openapi_url=None)

    @app.middleware("http")
    async def person_only(request: Request, call_next: Any) -> Any:
        if request.url.path.startswith("/api/"):
            given = request.cookies.get(COOKIE) or request.headers.get("x-continuum-key") or ""
            if not hmac.compare_digest(given.encode(), key.encode()):
                return JSONResponse({"detail": "open the app with: continuum app"},
                                    status_code=401)
        response = await call_next(request)
        response.headers.update(HEADERS)
        return response

    protect(app)

    @app.exception_handler(ContinuumError)
    async def errors(request: Request, exc: ContinuumError) -> JSONResponse:
        status = 404 if isinstance(exc, NotFoundError) else \
            409 if isinstance(exc, InvalidTransitionError) else \
            422 if isinstance(exc, SpecValidationError) else 500
        return JSONResponse({"detail": str(exc)}, status_code=status)

    @app.get("/")
    def page(request: Request) -> Response:
        given = request.query_params.get("key")
        if given is not None and hmac.compare_digest(given.encode(), key.encode()):
            out = RedirectResponse("/", status_code=303)
            out.set_cookie(COOKIE, key, httponly=True, samesite="strict", max_age=90 * 86400)
            return out
        if not hmac.compare_digest((request.cookies.get(COOKIE) or "").encode(), key.encode()):
            return HTMLResponse(CLOSED, status_code=401)
        return HTMLResponse(_file("index.html"))

    @app.get("/ui/{name}")
    def static(name: str) -> Response:
        if name not in FILES:
            return Response(status_code=404)
        return Response(_file(name), media_type=FILES[name])

    @app.get("/api/ping")
    def ping() -> Row:
        return {"version": __version__, "working": not worker.closed}

    @app.post("/api/stop")
    def stop_app() -> Row:
        if stop:
            stop()
        return {"ok": True}

    @app.get("/api/state")
    def state() -> Row:
        listed = jobs.jobs(limit=300)
        waiting = [_shown(j) | {"actions": [a for a in jobs.actions(j["job_id"])
                                            if a["status"] in ("proposed", "unknown")]}
                   for j in listed if j["status"] == "needs_you"]
        own = {f"id:{a['action_id']}" for j in waiting for a in j["actions"]}
        planned = [{**w, "when": schedule.describe(w["schedule_json"])
                    if w["schedule_json"] else None} for w in jobs.workflows()]
        return {"jobs": [_shown(j) for j in listed], "needs": waiting,
                "lost": [c for c in worker.unresolved(None) if c["call_key"] not in own],
                "workflows": planned, "engines": _engines(worker), "projects": projects(),
                "version": __version__}

    def projects() -> list[Row]:
        seen: dict[str, Row] = {}
        for s in worker.coding.sessions():
            seen.setdefault(s["repo_root"], {"path": s["repo_root"], "at": s["updated_at"]})
        for j in jobs.jobs(limit=300):
            if j["project"]:
                seen.setdefault(j["project"], {"path": j["project"], "at": j["updated_at"]})
        return [{**p, "name": Path(p["path"]).name} for p in seen.values()
                if Path(p["path"]).is_dir()]

    @app.post("/api/jobs", status_code=201)
    def create(body: NewJob) -> Row:
        job_id = jobs.create(body.kind, [s.model_dump() for s in body.steps],
                             project=body.project, title=body.title)
        worker.wake()
        return {"job_id": job_id}

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str, after: int = 0) -> Row:
        found = jobs.job(job_id)
        live = worker.live.get(job_id)
        reading = live.get("reading") if live else None
        return {"job": _shown(found) | {"steps": found["steps_json"]},
                "events": [{k: v for k, v in e.items() if k != "state"}
                           for e in jobs.events(job_id, after)],
                "actions": jobs.actions(job_id),
                "live": None if live is None or found["status"] != "running" else {
                    "engine": live["engine"],
                    "doing": reading.doing if reading else live.get("doing", ""),
                    "text": reading.answer[-4000:] if reading else ""}}

    @app.post("/api/jobs/{job_id}/say")
    def say(job_id: str, body: Words) -> Row:
        jobs.say(job_id, body.text)
        worker.wake()
        return {"ok": True}

    @app.post("/api/jobs/{job_id}/{what}")
    def change(job_id: str, what: Literal["retry", "cancel", "delete"]) -> Row:
        if what == "retry":
            worker.paused.clear()                # the person may have signed in meanwhile
            jobs.retry(job_id)
        elif what == "cancel":
            jobs.cancel(job_id)
        else:
            jobs.delete(job_id)
            worker.forget_files(job_id)
        worker.wake()
        return {"ok": True}

    @app.post("/api/actions/{action_id}")
    def answer(action_id: str, body: Answer) -> Row:
        return {"status": worker.answer(action_id, body.answer)["status"]}

    @app.post("/api/lost")
    def lost(body: Lost) -> Row:
        worker.settle(body.session_id, body.call_key, body.answer)
        return {"ok": True}

    @app.post("/api/workflows")
    def save(body: Workflow) -> Row:
        if body.workflow_id:
            jobs.workflow(body.workflow_id)
        row = jobs.save_workflow(body.name, [s.model_dump() for s in body.steps], body.project,
                                 body.schedule, body.workflow_id)
        _schedules_changed()
        return row

    @app.post("/api/workflows/{workflow_id}/{what}")
    def workflow(workflow_id: str, what: Literal["run", "delete"]) -> Row:
        if what == "run":
            job_id = jobs.run_workflow(workflow_id)
            worker.wake()
            return {"job_id": job_id}
        jobs.delete_workflow(workflow_id)
        _schedules_changed()
        return {"ok": True}

    def _schedules_changed() -> None:
        if on_schedules:
            on_schedules(any(w["schedule_json"] for w in jobs.workflows()
                             if w["machine"] == jobs.machine))

    @app.get("/api/search")
    def search(q: str = "") -> list[Row]:
        return jobs.search(q)

    @app.get("/api/memory")
    def memory(project: str) -> Row:
        """What any AI app is told about this project; also what is copied for a web chat."""
        from continuum.interfaces.setup_cli import HANDOFF_HEADER

        brief = worker.coding.brief(worker.coding.latest_active(project))
        return {"text": HANDOFF_HEADER + str(brief["markdown"])}

    @app.get("/api/folders")
    def folders(path: str = "") -> Row:
        here = Path(path).expanduser().resolve() if path else Path.home()
        if not here.is_dir():
            raise SpecValidationError("this folder does not exist")
        try:
            inside = sorted((p for p in here.iterdir()
                             if not p.name.startswith(".") and p.is_dir()),
                            key=lambda p: p.name.lower())
        except OSError:
            inside = []
        return {"path": str(here), "parent": None if here.parent == here else str(here.parent),
                "folders": [{"name": p.name, "path": str(p), "git": (p / ".git").exists()}
                            for p in inside[:500]]}

    @app.post("/api/folders")
    def new_folder(body: NewFolder) -> Row:
        name = body.name.strip()
        if not name or name.startswith(".") or name != os.path.basename(name) or "\\" in name:
            raise SpecValidationError("choose a simple name, without slashes")
        path = Path(body.parent).expanduser().resolve() / name
        if path.exists():
            raise SpecValidationError("a folder with this name already exists")
        path.mkdir()
        subprocess.run(["git", "init", "-q", str(path)], check=False,  # noqa: S603, S607
                       capture_output=True)
        return {"path": str(path)}

    return app


def _file(name: str) -> bytes:
    return resources.files("continuum.app").joinpath("ui", name).read_bytes()


def _shown(job: Row) -> Row:
    return {k: job[k] for k in ("job_id", "kind", "title", "project", "status", "step", "note",
                                "wait_until", "workflow_id", "due_at", "created_at",
                                "updated_at")} | {"count": len(job["steps_json"])}


def _engines(worker: Worker) -> list[Row]:
    now, out = worker.jobs.clock.now(), []
    ready = {e.id for e in worker.available()}
    for e in engines.ENGINES:
        pause = worker.paused.get(e.id)
        held = pause if pause and pause["until"] > now else None
        out.append({"id": e.id, "name": e.name, "sign_in": e.sign_in,
                    "state": "missing" if e.id not in ready else held["kind"] if held else "ready",
                    "until": held["until"] if held else None})
    return out
