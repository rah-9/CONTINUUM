# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""What an agent did, in one vendor-neutral shape (D-042).

Every coding app reports tool calls differently. This module turns each app's hook payload
into the same small records ("envelopes"), so the journal holds one kind of tool call
whatever produced it:

* a **start** (the tool, its input, which agent or subagent called it, what it can affect)
* a **finish** (status, exit code, duration, the full output, error)
* **compaction**, **turn end**, **prompt**, **session start/end**, **subagent stop**

Field maps (documented hook payloads, checked against each app's reference):

* Claude Code and Codex: ``PreToolUse`` / ``PostToolUse`` / ``PostToolUseFailure`` with
  ``tool_name``, ``tool_input``, ``tool_use_id``, ``tool_response``, ``error``,
  ``is_interrupt``, ``duration_ms``, ``agent_id``, ``agent_type``; MCP tools are named
  ``mcp__<server>__<tool>``.
* Gemini CLI: ``BeforeTool`` / ``AfterTool`` with ``tool_response`` holding ``llmContent``,
  ``returnDisplay``, ``error``; MCP tools are ``mcp_<server>_<tool>``.
* VS Code / Copilot: Claude Code's fields. OpenCode: our plugin sends the same fields.
* Antigravity: ``toolCall`` (``name``, ``args``), ``stepIdx``, ``conversationId``,
  ``workspacePaths``; the event is on the command line (``from_antigravity``).
* Grok Build, Kimi Code, Qwen Code, Factory Droid, Crush, Copilot CLI: Claude Code's fields,
  with the result as ``tool_output`` or ``tool_result`` in some.
* Cursor: ``beforeShellExecution`` / ``afterShellExecution`` (``command``, ``output``),
  ``beforeMCPExecution`` / ``afterMCPExecution`` (``tool_name``, ``tool_input``,
  ``result_json``), ``afterFileEdit`` (``file_path``, ``edits``).

Each tool is also classified by what it can affect (``effect``):

* ``read``: reads files, searches, fetches; no lasting effect
* ``write``: changes files in the repository (observed by snapshots, D-042)
* ``external``: can change something outside the repository (a push, a deploy, an MCP
  write, a network request that sends data). A lost result of such a call is an unknown
  effect: new external calls are blocked until a person resolves it (AGENTS.md inv. 8)
* ``delegate``: a subagent; its own calls are recorded under its ``agent_id``

Classification is a fixed, documented table plus a command scanner, never a model; an
unknown tool is ``external`` (the conservative choice). Standard library only: hooks
run before every tool call and must start fast.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import shlex
from typing import Any

ENVELOPE_VERSION = 1
INPUT_MAX_CHARS = 16_000      # inline tool input (the full input goes to a blob)

READ_TOOLS = frozenset({
    # Claude Code
    "read", "grep", "glob", "ls", "notebookread", "webfetch", "websearch", "todowrite",
    "todoread", "toolsearch", "exitplanmode", "enterplanmode", "askuserquestion",
    "skill", "listmcpresourcestool", "readmcpresourcetool", "bashoutput", "killshell",
    "taskoutput", "monitor", "subagenthandback", "taskcreate", "taskupdate", "tasklist",
    "taskget", "taskstop", "sendmessage", "listagents", "readnotifications",
    # Codex
    "read_file", "list_dir", "grep_files", "view_image", "update_plan", "web_search",
    # Gemini CLI
    "list_directory", "search_file_content", "read_many_files", "google_web_search",
    "web_fetch", "save_memory",
    # Cursor and others
    "codebase_search", "file_search", "read_lints", "fetch", "view",
    # OpenCode, VS Code (Copilot), Antigravity
    "list", "lsp", "question", "grep_search", "semantic_search", "get_errors",
    "manage_todo_list", "fetch_webpage", "get_terminal_output", "view_file", "search_web",
    "read_url_content",
    # Grok Build
    "get_command_or_subagent_output", "kill_command_or_subagent", "scheduler_list",
    "search_tool", "enter_plan_mode", "exit_plan_mode", "ask_user_question", "todo_write",
    # Kimi Code, Qwen Code, Factory Droid
    "fetchurl", "todolist", "getgoal", "creategoal", "updategoal", "setgoalbudget",
    "cronlist", "waitfor", "tool_search", "askuser", "exitspecmode",
    # GitHub Copilot CLI
    "read_bash", "stop_bash", "list_bash", "read_agent", "list_agents", "report_intent",
    "fetch_copilot_cli_documentation", "session_store_sql", "sql", "ask_user",
    # Crush, Kilo Code, Cline
    "agentic_fetch", "crush_info", "job_kill", "job_output", "lsp_diagnostics",
    "lsp_references", "sourcegraph", "todos", "kilo_local_recall", "goal", "goal_report",
    "board_read", "read_files", "search_codebase", "submit_and_exit",
})
WRITE_TOOLS = frozenset({
    "edit", "multiedit", "write", "notebookedit", "apply_patch", "write_file", "replace",
    "edit_file", "str_replace_editor", "str_replace_based_edit_tool", "create_file",
    "delete_file", "search_replace", "afterfileedit", "delete", "patch",
    "replace_string_in_file", "multi_replace_string_in_file", "insert_edit_into_file",
    "replace_file_content", "multi_replace_file_content", "write_to_file",
    "create", "editor", "image_gen", "image_edit",
})
SHELL_TOOLS = frozenset({"bash", "shell", "local_shell", "exec_command", "run_shell_command",
                         "container.exec", "unified_exec", "run_terminal_cmd", "terminal",
                         "powershell", "write_stdin", "run_in_terminal", "run_command",
                         "run_terminal_command", "execute", "run_commands",
                         "background_process"})
DELEGATE_TOOLS = frozenset({"task", "agent", "subagent", "spawn_agent", "runsubagent",
                            "spawn_subagent", "agentswarm", "run_dynamic_workflow"})
# tools that call another tool, which some apps show only in their input
WRAPPER_TOOLS = frozenset({"use_tool", "tool_call"})
OWN_TOOLS = frozenset({
    "coding_resume", "coding_start", "coding_brief", "coding_add_task",
    "coding_set_task_status", "coding_complete_task", "coding_note", "coding_checkpoint",
    "coding_run_check", "coding_recall", "coding_show", "coding_view_image",
    "coding_sessions", "coding_close", "continue_chat", "load_chat", "read_chat", "use_skill"})

# MCP tools: a name that only reads (get_issue, list_files, search_code, ...) is a read;
# anything else may write somewhere outside the repository.
_MCP_READ = re.compile(
    r"^(?i:get|list|read|search|fetch|query|describe|show|find|view|lookup|inspect|status|"
    r"check|count|browse|download|retrieve|whoami)(?:[_\-.]|$|(?=[A-Z0-9]))|^(?i:me)$")
# ... unless the rest of the name says it changes something (get_or_create, listAndDelete)
_MCP_WRITE_WORD = re.compile(
    r"(?i:create|update|delete|remove|set|add|insert|upsert|write|send|post|put|patch|"
    r"merge|close|open|assign|move|rename|publish|deploy|run|exec|trigger|start|stop|"
    r"cancel|approve|reject|comment|reply|upload|archive|restore|invite|transfer|pay|"
    r"charge|refund|book|submit|commit|push|reset|revoke|grant|enable|disable)")


_OWN_NAME = re.compile(r"(?:mcp_+)?continuum[_:-]+(\w+)$")


def _mcp_effect(short: str) -> str:
    """``read`` for a tool whose name says it only reads, else ``external``."""
    if not _MCP_READ.match(short):
        return "external"
    rest = _MCP_READ.sub("", short, count=1)
    return "external" if _MCP_WRITE_WORD.search(rest) else "read"

# Shell commands that act outside the repository. Matched on each simple command of a
# command line (after `&&`, `;`, `|`, ...). Conservative: when in doubt, external.
_EXTERNAL_COMMANDS = [
    re.compile(p) for p in (
        r"^git\s+(?:push|send-email|svn\s+dcommit)\b",
        r"^gh\s+(?:pr|issue|release|repo|workflow|run|api|secret|variable|gist|label)\s+"
        r"(?!view|list|status|diff|checks|watch)\S+",
        r"^glab\s+\S+\s+(?:create|merge|close|delete|update)\b",
        r"^(?:npm|pnpm|yarn)\s+(?:publish|unpublish|deprecate|dist-tag)\b",
        r"^(?:twine|flit|poetry|hatch|uv)\s+(?:upload|publish)\b",
        r"^cargo\s+(?:publish|yank|owner)\b",
        r"^gem\s+(?:push|yank)\b",
        r"^docker\s+(?:push|login)\b|^docker\s+(?:compose\s+)?(?:run|up|exec)\b.*\b(?:prod|production)\b",
        r"^(?:kubectl|oc)\s+(?:apply|create|delete|patch|replace|scale|rollout|set|edit|"
        r"label|annotate|exec|cordon|drain)\b",
        r"^helm\s+(?:install|upgrade|uninstall|rollback|delete)\b",
        r"^(?:terraform|tofu|pulumi)\s+(?:apply|destroy|import|up|refresh)\b",
        r"^(?:aws|gcloud|az|doctl|flyctl|fly|heroku|vercel|netlify|firebase|wrangler|"
        r"railway|render|supabase)\s+(?!.*\b(?:describe|list|ls|get|show|logs|status|"
        r"whoami|--help|help)\b)",
        r"^(?:ssh|scp|sftp|rsync)\b.*\S+@?\S*:",
        r"^(?:ssh)\s",
        r"^(?:curl|wget|http|https|xh)\b.*(?:\s-X\s*(?:POST|PUT|PATCH|DELETE)|\s--request\s+"
        r"(?:POST|PUT|PATCH|DELETE)|\s-d\b|\s--data|\s-F\b|\s--form|\s-T\b|\s--upload-file|"
        r"\s(?:POST|PUT|PATCH|DELETE)\s)",
        r"^(?:psql|mysql|mariadb|sqlcmd|mongosh|mongo|redis-cli|sqlite3)\b",
        r"^(?:ansible|ansible-playbook|salt|chef-client|puppet)\b",
        r"^(?:sendmail|mail|mailx)\b",
        r"^(?:stripe|twilio|slack)\b",
        r"^(?:make|just|task|npm\s+run|pnpm\s+run|yarn)\s+\S*(?:deploy|release|publish)",
        r"\b(?:deploy|release)\.(?:sh|py|js|ts)\b",
    )
]
_SPLIT = re.compile(r"\|\||&&|;|\||\n")
# prefixes that run the rest of the line as a command (with their own options)
_WRAPPERS = re.compile(
    r"^(?:sudo(?:\s+(?:-[ugChpDRrTU]\s+\S+|--\S+|-[A-Za-z]+))*|env(?:\s+-\S+)*|time|exec|nohup|command|"
    r"builtin|nice(?:\s+-n\s*\S+)?|timeout(?:\s+-\S+)*\s+\S+|xargs(?:\s+-\S+)*|"
    r"npx(?:\s+(?:-y|--yes))?|bunx|pnpm\s+(?:dlx|exec)|yarn\s+dlx|uvx|pipx\s+run|"
    r"(?:python[0-9.]*|py)\s+-m|uv\s+run|poetry\s+run|bundle\s+exec)\s+")
# git's global options before the subcommand (``git -C dir push``)
_GIT_GLOBAL = re.compile(r"^git(?:\s+(?:-C\s+\S+|-c\s+\S+|--git-dir=\S+|--work-tree=\S+|"
                         r"--no-pager|-P|--bare|--no-replace-objects))+\s+")
_SHELL_C = re.compile(r"^(?:ba|z|da|k|fi)?sh\s+(?:-\w*c\w*)\s+(.+)$", re.S)


def _norm(name: str) -> str:
    return name.strip().lower()


def command_of(tool_input: Any) -> str | None:
    """The command line of a shell tool call, from any app's input shape."""
    if isinstance(tool_input, str):
        try:
            tool_input = json.loads(tool_input)
        except ValueError:
            return tool_input or None
    if not isinstance(tool_input, dict):
        return None
    value = tool_input.get("command", tool_input.get("cmd", tool_input.get("CommandLine")))
    if value is None and isinstance(tool_input.get("commands"), list):          # Cline
        value = "\n".join(str(c.get("command", c) if isinstance(c, dict) else c)
                          for c in tool_input["commands"])
    if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
        if len(value) == 3 and value[0].rsplit("/", 1)[-1] in ("bash", "sh", "zsh") \
                and value[1] in ("-c", "-lc"):
            return str(value[2])
        return shlex.join(value)
    return str(value) if isinstance(value, str) and value.strip() else None


def _simple(part: str) -> str:
    """A simple command without what only wraps it: subshells, ``VAR=x``, ``sudo -E``,
    ``npx``, ``python -m``, git's global options."""
    for _ in range(8):
        before = part
        part = part.strip().lstrip("({ ").strip()
        part = re.sub(r"^(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)+", "", part)    # VAR=x cmd
        part = _WRAPPERS.sub("", part, count=1)
        part = _GIT_GLOBAL.sub("git ", part, count=1)
        if part == before:
            break
    return part


def command_effect(command: str, depth: int = 0) -> str:
    """``external`` when any simple command in the line acts outside the repository,
    including inside ``bash -c "..."``."""
    for part in _SPLIT.split(command):
        part = _simple(part)
        inner = _SHELL_C.match(part)
        if inner and depth < 3:
            try:
                words = shlex.split(inner.group(1))
            except ValueError:
                words = [inner.group(1).strip("'\"")]
            if words and command_effect(words[0], depth + 1) == "external":
                return "external"
        if any(p.search(part) for p in _EXTERNAL_COMMANDS):
            return "external"
    # a quoted script split across separators (bash -c "a && git push") is checked whole
    if depth == 0 and _SHELL_C.search(command.strip()):
        inner = _SHELL_C.match(_simple(command.strip()))
        if inner:
            try:
                words = shlex.split(inner.group(1))
            except ValueError:
                words = []
            if words and command_effect(words[0], 1) == "external":
                return "external"
    return "write"


def classify(tool: str, tool_input: Any = None) -> dict[str, Any]:
    """``{"kind", "server", "effect"}`` for a tool name (any app's naming)."""
    name = _norm(tool)
    server = None
    own = _OWN_NAME.match(name)
    if own and own.group(1) in OWN_TOOLS:                # however an app joins the names
        return {"kind": "mcp", "server": "continuum", "effect": "read"}
    if name.startswith("mcp__"):                         # Claude Code, Codex
        parts = tool.split("__", 2)
        server = parts[1] if len(parts) > 1 else None
        short = parts[2] if len(parts) > 2 else ""
        if server and server.startswith("plugin_"):
            server = server[len("plugin_"):]
        effect = _mcp_effect(short)
        if server == "continuum":            # Continuum's own journal: bookkeeping
            effect = "read"
        return {"kind": "mcp", "server": server, "effect": effect}
    if name.startswith("mcp_"):                          # Gemini CLI: mcp_<server>_<tool>
        rest = tool[4:]
        server, _, short = rest.partition("_")
        return {"kind": "mcp", "server": server or None,
                "effect": "read" if server == "continuum" else _mcp_effect(short)}
    if name.startswith("mcp:"):                          # Cursor: MCP:<tool>
        short = tool.split(":", 1)[1]
        # no server name here; Continuum's own journal tools are recognised by theirs
        return {"kind": "mcp", "server": None,
                "effect": "read" if short in OWN_TOOLS else _mcp_effect(short)}
    if "__" in name.strip("_"):                          # Grok: s__t, Factory Droid: s___t
        server, _, short = tool.partition("__")
        return {"kind": "mcp", "server": server, "effect": _mcp_effect(short.lstrip("_"))}
    if name in DELEGATE_TOOLS:
        return {"kind": "subagent", "server": None, "effect": "delegate"}
    if name == "skill":
        return {"kind": "skill", "server": None, "effect": "read"}
    if name in SHELL_TOOLS or name in ("beforeshellexecution", "aftershellexecution"):
        command = command_of(tool_input)
        effect = command_effect(command) if command else "write"
        return {"kind": "shell", "server": None, "effect": effect}
    if name in WRITE_TOOLS:
        return {"kind": "builtin", "server": None, "effect": "write"}
    if name in READ_TOOLS:
        return {"kind": "builtin", "server": None, "effect": "read"}
    return {"kind": "builtin", "server": None, "effect": "external"}


def skill_of(tool: str, tool_input: Any) -> str | None:
    if _norm(tool) == "skill" and isinstance(tool_input, dict):
        value = tool_input.get("skill", tool_input.get("command", tool_input.get("name")))
        return str(value)[:120] if value else None
    return None


# ---- outputs -----------------------------------------------------------------------

def text_of_output(value: Any) -> str:
    """A tool's output as text, from any app's result shape (strings, MCP content parts,
    Claude Code ``tool_response`` objects, Gemini ``llmContent``)."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    from continuum.coding import media

    if isinstance(value, list):
        texts = []
        for part in value:
            if media.is_media(part):        # stored as a blob; never base64 in the text
                texts.append(media.label(media.describe(media.find(part)[0])))
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                texts.append(part["text"])
            elif isinstance(part, str):
                texts.append(part)
            else:
                texts.append(json.dumps(part, ensure_ascii=False, default=str))
        return "\n".join(texts)
    if isinstance(value, dict) and media.is_media(value):
        return media.label(media.describe(media.find(value)[0]))
    if isinstance(value, dict):
        for key in ("output_for_prompt", "text_result_for_llm", "stdout", "output",
                    "aggregated_output", "content", "llmContent",
                    "result", "text", "returnDisplay"):
            inner = value.get(key)
            if isinstance(inner, str | list) and inner:
                head = text_of_output(inner)
                stderr = value.get("stderr")
                if key == "stdout" and isinstance(stderr, str) and stderr.strip():
                    head += "\n[stderr]\n" + stderr
                return head
        return json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)
    return str(value)


def exit_code_of(value: Any) -> int | None:
    if isinstance(value, dict):
        for key in ("exit_code", "exitCode", "returnCode", "return_code", "code"):
            code = value.get(key)
            if isinstance(code, int) and not isinstance(code, bool):
                return code
        meta = value.get("metadata")
        if isinstance(meta, dict):
            return exit_code_of(meta)
    if isinstance(value, str):
        m = re.search(r"(?:Exit code:?|exit_code\W+)\s*(-?\d+)", value[:2000])
        if m:
            return int(m.group(1))
    return None


_DENIED = re.compile(r"doesn't want to proceed|tool use was rejected|permission (?:to use "
                     r"\S+ )?(?:was )?denied|blocked by (?:a )?hook|denied by", re.I)
_INTERRUPTED = re.compile(r"\[Request interrupted|interrupted by user|was interrupted",
                          re.I)


def status_of(*, is_error: bool, text: str, interrupt: bool = False,
              exit_code: int | None = None) -> str:
    """ok | error | denied (never ran) | interrupted (may have run partly)."""
    if interrupt or _INTERRUPTED.search(text[:500]):
        return "interrupted"
    if is_error and _DENIED.search(text[:500]):
        return "denied"
    if is_error or (exit_code is not None and exit_code != 0):
        return "error"
    return "ok"


# ---- hook payloads -> envelopes -------------------------------------------------------

def _str(payload: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _media(response: Any) -> list[dict[str, str]]:
    from continuum.coding import media

    return media.find(response)


def _cursor_agent(payload: dict[str, Any]) -> str | None:
    """Cursor names no subagent id: one is derived from its task and transcript."""
    task = _str(payload, "task", "description")
    where = _str(payload, "agent_transcript_path")
    if not (task or where):
        return None
    return "cursor:" + hashlib.sha256(f"{task}\0{where}".encode()).hexdigest()[:16]


def call_key(app_call_id: str | None, chat: str | None, tool: str, tool_input: Any) -> str:
    """The identity of one tool call for pairing start and finish. The app's call id when
    it has one (correlation only; never operation identity, AGENTS.md inv. 4); otherwise
    the chat, tool and input (a later identical call in the same chat is paired in order
    by the journal)."""
    if app_call_id:
        return "call:" + hashlib.sha256(app_call_id.encode()).hexdigest()[:32]
    body = json.dumps([chat or "", tool, tool_input], sort_keys=True, default=str)
    return "anon:" + hashlib.sha256(body.encode()).hexdigest()[:32]


def from_antigravity(payload: dict[str, Any], event: str) -> dict[str, Any]:
    """Antigravity's payload in the common field names. A step number identifies a call;
    ``PostToolUse`` names no tool, so it is matched to its start by that number."""
    call = payload.get("toolCall")
    call = call if isinstance(call, dict) else {}
    chat = _str(payload, "conversationId")
    roots = payload.get("workspacePaths")
    out = {**payload, "hook_event_name": event, "session_id": chat,
           "workspace_roots": roots if isinstance(roots, list) else []}
    if event in ("PreToolUse", "PostToolUse"):
        out |= {"tool_name": call.get("name"), "tool_input": call.get("args"),
                "tool_use_id": f"{chat}:{payload.get('stepIdx')}"}
    return out


def from_hook(app: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """The envelope for one hook call, or None when the event carries nothing to keep
    (prompts, turn ends and session events are handled by the chat capture as before)."""
    event = str(payload.get("hook_event_name") or payload.get("hookEventName")
                or payload.get("type") or "")
    low = event.lower()
    chat = _str(payload, "session_id", "sessionId", "conversation_id", "thread-id",
                "thread_id")
    base: dict[str, Any] = {"v": ENVELOPE_VERSION, "app": app, "event": event, "chat": chat,
                            "agent_id": _str(payload, "agent_id"),
                            "agent_type": _str(payload, "agent_type")}
    tool: str | None = None
    tool_input: Any = None
    if low in ("pretooluse", "posttooluse", "posttoolusefailure", "beforetool", "aftertool"):
        tool = _str(payload, "tool_name", "toolName") or "unknown"
        tool_input = payload.get("tool_input", payload.get("toolInput"))
        if _norm(tool) in WRAPPER_TOOLS and isinstance(tool_input, dict):
            inner = _str(tool_input, "tool_name", "name", "tool")
            if inner:
                tool = inner
                tool_input = next((tool_input[k] for k in ("tool_input", "arguments", "args",
                                   "input", "params") if k in tool_input), tool_input)
    elif low in ("beforeshellexecution", "aftershellexecution"):
        tool = "Shell"
        tool_input = {"command": payload.get("command")}
    elif low in ("beforemcpexecution", "aftermcpexecution"):
        server = _str(payload, "mcp_server_name", "server", "server_name", "mcp_server") \
            or "mcp"
        tool = f"mcp__{server}__{_str(payload, 'tool_name') or 'tool'}"
        tool_input = payload.get("tool_input")
        if isinstance(tool_input, str):
            with contextlib.suppress(ValueError):
                tool_input = json.loads(tool_input)
    elif low == "afterfileedit":
        tool = "Edit"
        tool_input = {"file_path": payload.get("file_path"),
                      "edits": payload.get("edits")}
    elif low in ("precompact", "postcompact"):
        summary = payload.get("compact_summary")
        return {**base, "phase": "compact", "trigger": _str(payload, "trigger"),
                "when": "after" if low == "postcompact" else "before",
                "summary": summary if isinstance(summary, str) else None}
    elif low == "subagentstop":
        # Claude Code / Codex: agent_id + last_assistant_message; Cursor: summary + task
        agent = base["agent_id"] or _cursor_agent(payload)
        return {**base, "agent_id": agent, "agent_type": base["agent_type"] or _str(
                    payload, "subagent_type"), "phase": "subagent_stop",
                "report": _str(payload, "last_assistant_message", "summary"),
                "transcript": _str(payload, "agent_transcript_path")}
    else:
        return None
    if _norm(tool) == "subagenthandback":
        # Claude Code: a subagent hands its final report back as a tool call
        if low not in ("pretooluse", "beforetool") or not isinstance(tool_input, dict):
            return None
        message = tool_input.get("message", tool_input.get("report"))
        return {**base, "phase": "subagent_stop",
                "report": message if isinstance(message, str) else None,
                "transcript": _str(payload, "agent_transcript_path")}
    info = classify(tool, tool_input)
    mcp_server = payload.get("mcp_server")             # Claude Code: {"name", "source"}
    if isinstance(mcp_server, dict) and isinstance(mcp_server.get("name"), str):
        info["server"] = mcp_server["name"][:200]
    elif info["kind"] == "mcp" and info["server"] is None:
        info["server"] = _str(payload, "mcp_server_name")
    app_call_id = _str(payload, "tool_use_id", "toolUseId", "call_id", "tool_call_id")
    if low == "afterfileedit":
        app_call_id = None
    key = call_key(app_call_id, chat, tool, tool_input if app_call_id is None else None)
    # every record carries the input: a finish whose start hook was missed still says
    # what the call was
    common = {**base, "call_key": key, "call_id": app_call_id, "tool": tool,
              "kind": info["kind"], "server": info["server"], "effect": info["effect"],
              "skill": skill_of(tool, tool_input), "input": tool_input}
    if low in ("pretooluse", "beforetool", "beforeshellexecution", "beforemcpexecution"):
        return {**common, "phase": "start"}
    # a finish (Cursor's afterFileEdit is a finished edit with no separate start)
    response = next((payload[k] for k in ("tool_response", "toolResponse", "tool_output",
                                          "tool_result") if k in payload), None)
    if isinstance(response, str) and response[:1] in "{[":   # Cursor: JSON as a string
        with contextlib.suppress(ValueError):
            response = json.loads(response)
    if low == "aftershellexecution":
        response = {"output": payload.get("output"), "exit_code": payload.get("exit_code")}
    elif low == "aftermcpexecution":
        response = payload.get("result_json", payload.get("result"))
    if info["effect"] == "write" and isinstance(response, dict):
        # an edit's response repeats the whole file; the snapshot diff is the impact
        response = {k: v for k, v in response.items()
                    if k not in ("originalFile", "content", "file_content", "oldString",
                                 "newString", "old_string", "new_string")}
    error = payload.get("error", payload.get("error_message"))
    if isinstance(response, dict) and isinstance(response.get("error"), str | dict):
        error = error or response.get("error")
    error_text = error if isinstance(error, str) else (
        json.dumps(error, default=str) if error else "")
    output = text_of_output(response)
    exit_code = exit_code_of(response)
    failed = low == "posttoolusefailure" or bool(error_text)
    if low == "aftershellexecution" and exit_code is None and not error_text:
        failed = False                     # Cursor reports no exit code for a shell run
    status = status_of(is_error=failed, text=error_text or output,
                       interrupt=payload.get("is_interrupt") is True, exit_code=exit_code)
    if isinstance(response, dict) and response.get("interrupted") is True:
        status = "interrupted"
    if payload.get("failure_type") == "permission_denied":
        status = "denied"
    duration = payload.get("duration_ms", payload.get("duration"))
    finish = {**common, "phase": "finish", "status": status, "exit_code": exit_code,
              "duration_ms": duration if isinstance(duration, int) else None,
              "output": output, "error": error_text or None,
              "failure_type": _str(payload, "failure_type"), "media": _media(response)}
    if low == "afterfileedit":
        return {**finish, "phase": "start_finish"}
    return finish
