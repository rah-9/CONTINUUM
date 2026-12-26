# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""Continuum as an MCP plugin: real stdio protocol round-trips against `continuum mcp`."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tests.conftest import DSN

ROOT = Path(__file__).resolve().parents[2]
EXPECTED_TOOLS = {"list_tasks", "run_task", "resume_run", "cancel_run", "get_status",
                  "inspect_run", "pending_decisions", "list_runs",
                  "coding_resume", "coding_start", "coding_brief", "coding_add_task",
                  "coding_set_task_status", "coding_complete_task", "coding_note",
                  "coding_checkpoint", "coding_run_check", "coding_sessions", "coding_close",
                  "coding_recall", "coding_show", "coding_view_image",
                  "continue_chat", "load_chat", "read_chat", "use_skill"}


@pytest.fixture
def server_env(schema, tmp_path):
    return {**os.environ, "CONTINUUM_DATABASE_URL": DSN, "CONTINUUM_DB_SCHEMA": schema,
            "CONTINUUM_HOME": str(tmp_path / "home"),
            "CONTINUUM_CONFIG_DIR": str(ROOT / "config")}


def _continuum() -> str:
    exe = shutil.which("continuum", path=str(Path(sys.executable).parent))
    assert exe, "continuum console script not installed"
    return exe


def _payload(result) -> dict:
    structured = getattr(result, "structured_content", None) or getattr(
        result, "structuredContent", None)
    if isinstance(structured, dict):
        return structured.get("result", structured) if set(structured) == {"result"} \
            else structured
    return json.loads(result.content[0].text)


async def _session_flow(env: dict) -> dict:
    params = StdioServerParameters(command=_continuum(), args=["mcp"], env=env)
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        tools = {t.name for t in (await session.list_tools()).tools}
        tasks = _payload(await session.call_tool("list_tasks", {}))
        paused = _payload(await session.call_tool(
            "run_task", {"task_id": "demo_opaque_needs_human"}))
        pending = _payload(await session.call_tool(
            "pending_decisions", {"run_id": paused["run_id"]}))
        # The human (not the agent) makes the decision through the CLI.
        action_id = pending["decisions"][0]["action_id"]
        subprocess.run([_continuum(), "resolve", paused["run_id"], action_id, "confirmed",
                        "--actor", "operator", "--reason", "seen in provider console",
                        "--evidence", "receipt:42"], env=env, check=True,
                       capture_output=True)
        resumed = _payload(await session.call_tool(
            "resume_run", {"run_id": paused["run_id"], "model_alias": "B"}))
        timeline = _payload(await session.call_tool("inspect_run",
                                                    {"run_id": paused["run_id"]}))
        unknown = _payload(await session.call_tool("run_task", {"task_id": "rm_rf_slash"}))
    return {"tools": tools, "tasks": tasks, "paused": paused, "pending": pending,
            "resumed": resumed, "timeline": timeline, "unknown": unknown}


def test_mcp_plugin_end_to_end_over_stdio(server_env):
    out = asyncio.run(_session_flow(server_env))
    assert out["tools"] == EXPECTED_TOOLS
    assert not any("resolve" in t or "approve" in t or "register" in t
                   for t in out["tools"])
    assert "demo_opaque_needs_human" in {t["task_id"] for t in out["tasks"]["tasks"]}
    assert out["paused"]["status"] == "awaiting_reconciliation"
    assert "next_step" in out["paused"]
    decision = out["pending"]["decisions"][0]
    assert decision["decisions"] == ["confirmed", "abort", "retry_at_risk"]
    assert decision["how"].startswith("continuum resolve ")
    assert out["resumed"]["status"] == "completed"
    assert out["timeline"]["projection_consistent"] is True
    assert "error" in out["unknown"]


async def _chat_one(env: dict) -> str:
    """First chat: delegate a task; it pauses. The chat (and its agent) then ends."""
    params = StdioServerParameters(command=_continuum(), args=["mcp"], env=env)
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        paused = _payload(await session.call_tool(
            "run_task", {"task_id": "demo_opaque_needs_human"}))
        assert paused["status"] == "awaiting_reconciliation"
        return paused["run_id"]


async def _chat_two(env: dict, run_id: str) -> dict:
    """Second chat, new server process, possibly a different agent model: it finds the run
    from durable state alone, the human decides, and it resumes on another model."""
    params = StdioServerParameters(command=_continuum(), args=["mcp"], env=env)
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        runs = _payload(await session.call_tool("list_runs", {"limit": 5}))["runs"]
        found = next(r for r in runs if r["run_id"] == run_id)
        pending = _payload(await session.call_tool("pending_decisions", {"run_id": run_id}))
        subprocess.run([_continuum(), "resolve", run_id,
                        pending["decisions"][0]["action_id"], "confirmed", "--actor",
                        "operator", "--reason", "verified", "--evidence", "receipt:7"],
                       env=env, check=True, capture_output=True)
        resumed = _payload(await session.call_tool("resume_run",
                                                   {"run_id": run_id, "model_alias": "C"}))
        return {"found": found, "resumed": resumed}


def test_runs_survive_across_separate_agent_chats(server_env):
    run_id = asyncio.run(_chat_one(server_env))
    out = asyncio.run(_chat_two(server_env, run_id))
    assert out["found"]["status"] == "awaiting_reconciliation"
    assert out["resumed"]["status"] == "completed"


def _git_repo(root: Path) -> Path:
    root.mkdir()
    (root / "calc.py").write_text("def mul(a, b):\n    raise NotImplementedError\n")
    for args in (["init", "-q"], ["add", "."],
                 ["-c", "user.email=e@x", "-c", "user.name=n", "commit", "-qm", "init"]):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    return root


async def _coding_chat(env: dict, calls) -> list:
    params = StdioServerParameters(command=_continuum(), args=["mcp"], env=env)
    results = []
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        for name, arguments in calls:
            if callable(arguments):
                arguments = arguments(results)
            results.append(_payload(await session.call_tool(name, arguments)))
    return results


def test_coding_work_survives_model_switch_between_chats_over_mcp(server_env, tmp_path):
    repo = _git_repo(tmp_path / "calc")
    # A human registers the check (CLI only; there is no MCP tool for this).
    subprocess.run([_continuum(), "coding", "checks", "add", str(repo), "unit", "--actor",
                    "operator", "--", sys.executable, "-c",
                    "import calc; assert calc.mul(3, 4) == 12"],
                   env=server_env, check=True, capture_output=True)
    a1 = "claude-opus-4-8 (Claude Code)"

    def edit_then(name, args_fn):
        def build(results):
            (repo / "calc.py").write_text("def mul(a, b):\n    return a * b\n")
            return args_fn(results)
        return (name, build)

    sid = lambda r: r[0]["session_id"]  # noqa: E731
    tid = lambda r: r[0]["tasks"][0]["task_id"]  # noqa: E731
    chat1 = asyncio.run(_coding_chat(server_env, [
        ("coding_start", {"repo_path": str(repo), "goal": "implement mul", "agent": a1,
                          "tasks": [{"title": "implement mul", "checks": ["unit"]}]}),
        ("coding_note", lambda r: {"session_id": sid(r), "kind": "decision",
                                   "text": "integers only for now", "agent": a1}),
        edit_then("coding_checkpoint", lambda r: {"session_id": sid(r),
                                                  "summary": "mul implemented", "agent": a1}),
        ("coding_complete_task", lambda r: {"session_id": sid(r), "task_id": tid(r),
                                            "agent": a1}),
        ("coding_run_check", lambda r: {"session_id": sid(r), "name": "unit", "agent": a1}),
        ("coding_complete_task", lambda r: {"session_id": sid(r), "task_id": tid(r),
                                            "agent": a1}),
        ("coding_note", lambda r: {"session_id": sid(r), "kind": "next_step",
                                   "text": "add div() with zero handling", "agent": a1}),
    ]))
    assert chat1[3]["status"] == "refused"  # done without evidence is refused
    assert chat1[4]["passed"] is True
    assert chat1[5]["verified"] is True

    # The user switches model: a brand-new chat and server process, knowing only the repo.
    [small, brief] = asyncio.run(_coding_chat(server_env, [
        ("coding_resume", {"repo_path": str(repo), "agent": "claude-opus-5-5 (Claude Code)"}),
        ("coding_brief", lambda r: {"session_id": r[0]["session_id"], "detail": "full"}),
    ]))
    # default: compact (Markdown + ids), so the brief is not sent to the model twice
    assert set(small) == {"session_id", "status", "goal", "tasks", "markdown", "detail"}
    assert small["tasks"][0]["verified"] and not small["tasks"][0]["needs_reverification"]
    assert "integers only for now" in small["markdown"]
    assert "add div() with zero handling" in small["markdown"]
    assert brief["session_id"] == chat1[0]["session_id"]
    assert brief["tasks"][0]["verified"] and not brief["tasks"][0]["needs_reverification"]
    assert brief["agent_notes"]["decisions"][0]["text"] == "integers only for now"
    assert brief["agent_notes"]["next_steps"][-1]["text"] == "add div() with zero handling"
    assert [a["agent"] for a in brief["agents"]] == [a1, "claude-opus-5-5 (Claude Code)"]
    assert "Rules" in brief["markdown"]


def test_a_screenshot_from_the_chat_is_shown_to_the_next_model_over_mcp(server_env, schema,
                                                                       tmp_path):
    """D-046: an image pasted into a chat is stored and a multimodal model sees it as an
    image (MCP image content), never as base64 text."""
    import base64

    from continuum.coding.service import CodingContinuity
    from continuum.coding.transcript import Message
    from continuum.core.clock import SystemClock
    from continuum.core.ids import RandomIds
    from continuum.core.store import Store

    png = base64.b64encode(
        bytes.fromhex("89504e470d0a1a0a0000000d49484452000000020000000108020000007b40e8dd"
                      "0000000c4944415478da63f8cfc0f01f000502027f5a0a2a5b0000000049454e44ae"
                      "426082")).decode()
    repo = _git_repo(tmp_path / "ui")
    store = Store(DSN, schema=schema, clock=SystemClock(), ids=RandomIds())
    store.ensure_schema()
    try:
        coding = CodingContinuity(store, clock=SystemClock(), ids=RandomIds())
        coding.capture(str(repo), [Message("user", "The header overlaps, see",
                                           media=({"media_type": "image/png", "data": png},))],
                       source="claude-code")
        sid = coding.latest_active(str(repo))
        md = coding.brief(sid)["markdown"]
    finally:
        store.close()
    image = md.split("[image #", 1)[1].split(":", 1)[0]

    async def view() -> object:
        params = StdioServerParameters(command=_continuum(), args=["mcp"], env=server_env)
        async with stdio_client(params) as (read, write), \
                ClientSession(read, write) as session:
            await session.initialize()
            return await session.call_tool("coding_view_image",
                                           {"session_id": sid, "image": image})

    result = asyncio.run(view())
    kinds = [getattr(c, "type", None) for c in result.content]
    assert "image" in kinds, kinds
    picture = next(c for c in result.content if getattr(c, "type", None) == "image")
    assert getattr(picture, "mime_type", None) == "image/png"
    assert base64.b64decode(picture.data) == base64.b64decode(png)


async def _chat_flow(env: dict) -> dict:
    params = StdioServerParameters(command=_continuum(), args=["mcp"], env=env)
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        tools = {t.name: t for t in (await session.list_tools()).tools}
        ui = tools["continue_chat"].meta["ui"]["resourceUri"]
        return {"tool": tools["continue_chat"],
                "panel": (await session.read_resource(ui)).contents[0],
                "list": _payload(await session.call_tool("continue_chat", {"search": "tea"})),
                "load": _payload(await session.call_tool("load_chat", {"chat": "gemini:g-1"})),
                "read": _payload(await session.call_tool("read_chat", {"chat": "gemini:g-1"})),
                "bad": _payload(await session.call_tool("load_chat", {"chat": "gemini:../x"})),
                "prompt": (await session.get_prompt("continue_chat", {"chat": "tea"})
                           ).messages[0].content.text}


def test_a_chat_from_another_app_continues_over_mcp(server_env, tmp_path):
    """ChatGPT's sidebar entry, its page, and the chat itself (D-059)."""
    from continuum.chats.web import Shelf

    Shelf(tmp_path / "home").capture({"app": "gemini", "id": "g-1", "title": "Tea", "visible": [
        {"role": "user", "text": "Which tea?"}, {"role": "assistant", "text": "Oolong."}]})
    out = asyncio.run(_chat_flow({**server_env, "HOME": str(tmp_path)}))
    assert out["tool"].meta["openai/ui"] == {"entrypoints": [{"type": "global"}]}
    assert out["tool"].input_schema.get("required", []) == []      # the entry opens with {}
    assert out["panel"].mime_type == "text/html;profile=mcp-app"
    assert "http" not in out["panel"].text.split("<style>")[1]     # it loads nothing
    assert [c["title"] for c in out["list"]["chats"]] == ["Tea"]
    assert "Oolong." in out["load"]["text"] and out["load"]["complete"]
    assert "Oolong." in out["read"]["text"] and out["bad"]["code"] == "not_found"
    assert "Oolong." in out["prompt"]
