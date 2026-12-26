# Continuum as a plugin for coding agents (MCP)

Installing: [`INSTALL.md`](../INSTALL.md) (a person or an agent can follow it step by step).

Continuum ships a **local stdio MCP server** (`continuum mcp`). Any MCP-capable agent can use it
to delegate pre-registered tasks and follow them. Progress stays durable and verified,
external effects are never repeated, and a run can continue on a different model from
verified state.

| Tool | Kind | Purpose |
|---|---|---|
| `list_tasks` | read | pre-registered tasks |
| `run_task(task_id, model_alias?)` | delegate | run until complete or paused |
| `resume_run(run_id, model_alias?)` | delegate | continue, optionally on another model |
| `cancel_run(run_id, reason)` | delegate | stop new effects |
| `get_status(run_id)` | read | milestones, actions, usage |
| `inspect_run(run_id)` | read | side-effect-free timeline |
| `pending_decisions(run_id)` | read | decisions only a human may make, with the command |
| `list_runs(limit?)` | read | recent runs |
| `coding_resume(repo_path, agent)` | coding | **call first in every chat**: join the repo's session, get the brief |
| `coding_start(repo_path, goal, agent, tasks?)` | coding | start a session when none exists |
| `coding_brief(session_id, detail?)` | read | verified facts, tasks, notes, rules; compact Markdown by default, `detail="full"` for all fields |
| `coding_add_task` / `coding_set_task_status` | coding | plan and track work |
| `coding_note(kind, text)` | coding | decision, context, blocker or next_step |
| `coding_checkpoint(summary)` | coding | snapshot; Continuum observes the code itself |
| `coding_run_check(name)` | coding | run a **human-registered** check, record the result |
| `coding_complete_task(task_id)` | coding | refused unless its checks pass on the current code |
| `coding_recall(query, …)` | read | search everything remembered about the project, from every chat and app (the user's earlier words, notes, tool results, check output) |
| `coding_sessions` / `coding_close` | coding | list or close sessions |

**Coding continuity** lets you switch models mid-work (Opus 4.8 → 5.5, GPT-5.6 → 6.1, any vendor, any
new chat), **switch apps** (Claude Code ↔ Codex ↔ Cursor) and **switch machines** (laptop ↔ cloud
container), and keep the coding context. See [`docs/CODING-HANDOFF.md`](../docs/CODING-HANDOFF.md)
and the algorithm in [`docs/MEMORY-ALGORITHM.md`](../docs/MEMORY-ALGORITHM.md).

For a team or a cloud container, `continuum coding setup .` puts the wiring into the repository: it writes [`AGENT_RULES.md`](AGENT_RULES.md) into
`AGENTS.md` (imported by `CLAUDE.md`), Claude Code hooks and `.mcp.json`. Checks are registered only
by a person: `continuum coding checks add . tests --actor you -- pytest -q`.

**Capture (hooks).** So that the next app knows what you asked *and what the agent did*
(every tool call with its result, MCP tools, skills, subagents, the files each call changed),
even if the previous agent never wrote anything down (D-042):

| App | Events to hook to `continuum hook <app>` | Tested |
|---|---|---|
| Claude Code | all of them, installed by the plugin's `hooks/hooks.json` or `continuum coding setup`: SessionStart (prints the brief), UserPromptSubmit, PreToolUse / PostToolUse / PostToolUseFailure (matcher `*`), SubagentStop, Pre/PostCompact, Stop, SessionEnd | live (Trial 7) |
| Codex CLI | all of them (trust them once with `/hooks`): SessionStart (the brief, as `additionalContext`), UserPromptSubmit, PreToolUse / PostToolUse (matcher `*`), SubagentStop, Pre/PostCompact, Stop, SessionEnd. The rollout file is also read at each turn end. A Codex without hooks: a top-level `notify = ["continuum", "hook", "codex"]` captures the chat only | documented payloads and recorded rollouts |
| Gemini CLI | installed in `.gemini/settings.json`: SessionStart (the brief, as JSON), BeforeAgent (reminders), BeforeTool / AfterTool (matcher `.*`), AfterAgent, PreCompress, SessionEnd; timeouts in milliseconds | documented payloads |
| Cursor | installed in `.cursor/hooks.json`: sessionStart (the brief), beforeSubmitPrompt, preToolUse / postToolUse / postToolUseFailure, subagentStop, preCompact, afterAgentResponse, stop, sessionEnd. Older Cursor events (before/afterShellExecution, before/afterMCPExecution, afterFileEdit) are also understood | documented payloads |
| any app with JSON hooks | `continuum hook <app-name>`; it reads `prompt`, `transcript_path`, `cwd`, `last_assistant_message`, and `tool_name` / `tool_input` / `tool_response` | — |
| apps without hooks | `continuum coding import <chat transcript>` (also imports the transcript's tool calls) or `continuum coding capture "<text>"` | — |

A hook does not wait for the database (it spools locally, about 100 ms), except at the start of a chat and for the reminder on a message (0.5-0.8 s; docs/MEMORY-ALGORITHM.md §3.7), and never blocks
your app, with one deliberate exception: while a call that could change something outside
the repository has an unknown outcome (no result, or it was interrupted or timed out), new
external calls are refused, in each app's own format, until a person runs
`continuum coding resolve`. `CONTINUUM_HOOKS=off` turns hooks off.

The Claude Code plugin also adds `/continuum:handoff` (record decisions, a checkpoint and the
next step before you switch model, chat or app) and `/continuum:resume`.

**Human decisions are intentionally not tools.** These include approving a gated action, confirming an
uncertain effect, `retry_at_risk` and `abort`. A model must not approve its own side effects. The
agent shows the user the exact `continuum resolve …` command instead.

## 1. Install and connect

[`INSTALL.md`](../INSTALL.md): two commands, for every project and every app.

| App | What `continuum connect` writes (user level) | How it was tested |
|---|---|---|
| Claude Code | `~/.claude/settings.json` (hooks), `~/.claude.json` (MCP) | real app 2.1: receives and records |
| Codex | `~/.codex/hooks.json`, `~/.codex/config.toml` | real app 0.180: receives and records (hooks must be trusted once with `/hooks`) |
| Gemini CLI | `~/.gemini/settings.json` | real app 0.74: receives and records |
| OpenCode | `~/.config/opencode/plugins/continuum.js` | real app 1.19: receives, records and refuses |
| Claude Code, model change | `~/.claude/skills/continuum-model-change/` (a plugin) | real app 2.1.358, terminal and the interface the desktop app uses |
| Grok Build | `~/.grok/hooks/continuum.json`, `~/.grok/rules/continuum.md`, `~/.grok/config.toml` | real app 1.0.116: receives (first tool call) and records |
| Kimi Code | `~/.kimi-code/config.toml` (hooks), `~/.kimi-code/mcp.json` | real app 2.9.1: receives and records |
| Qwen Code | `~/.qwen/settings.json` | real app 0.32: receives and records |
| Kilo Code | `~/.config/kilo/plugin/continuum.js` | real app 7.11: receives, records, changes the model |
| GitHub Copilot CLI | `~/.copilot/hooks/continuum.json`, `~/.copilot/mcp-config.json` | real app 1.0.129: receives (first tool call) and records |
| Factory Droid | `~/.factory/settings.json`, `~/.factory/mcp.json` | real app 1.42: receives and records |
| Crush | `~/.config/crush/crush.json` | real app 1.2.1: receives (first tool call) and records |
| Cline | `~/.cline/data/settings/cline_mcp_settings.json`, `~/.cline/rules/continuum.md` | real app 3.0.77: gets the tools and the rule; no recording |
| Mistral Vibe, Amp, Kiro | their MCP configuration | configuration only; no recording |
| Cursor | `~/.cursor/hooks.json`, `~/.cursor/mcp.json` | documented formats only. Users report that Cursor sometimes drops the brief from its start hook; the agent then gets it from `coding_resume` |
| VS Code (Copilot) | `mcp.json` in the user profile, `~/.copilot/hooks/continuum.json` | documented formats only |
| Antigravity | `~/.gemini/config/mcp_config.json`, `hooks.json`, a short rule in `~/.gemini/GEMINI.md` | formats from a community manual that cites the official page. No brief at chat start: the rule tells the agent to call `coding_resume` |
| Windsurf, Claude Desktop | their MCP configuration | configuration only; no recording |
| Any other MCP client (JetBrains, Zed, Goose, ...) | add a stdio server yourself: command `continuum`, argument `mcp` | |
| Chats in a browser | nothing: `continuum handoff`, then paste | |

"Real app" tests ran on Linux against a stand-in for the vendor's AI service (D-056).
Settings files with comments are reported and left alone. `continuum disconnect` removes
exactly these entries.

The Claude Code **plugin** (`/plugin marketplace add rah-9/CONTINUUM`, then
`/plugin install continuum@continuum`) adds the `/continuum:handoff` and `/continuum:resume`
commands. It works alone or together with `connect`; nothing is recorded twice.

## 2. Try it

Ask your agent: *"Use Continuum to run `demo_opaque_needs_human`, then tell me what decision
is pending."* The run pauses because an opaque send's outcome is unknown. The agent calls
`pending_decisions` and hands you the `continuum resolve` command. After you run it, the agent
calls `resume_run`, and the run completes with exactly one message sent.

## 3. In the cloud (Claude Code on the web, Codex cloud) and in Codex

`continuum mcp` is always a **local child process of the agent**. In the cloud, "local" means
inside the agent's container. Nothing listens on a network port, and there is no Continuum server to host.
Two things make it work across ephemeral containers:

1. **A PostgreSQL that outlives the container.** Use any hosted PostgreSQL 14+ (Neon, Supabase,
   RDS, Cloud SQL, your own). Put its URL in the environment's **secrets / environment variables**
   as `CONTINUUM_DATABASE_URL`, never in git. Make sure the environment's network policy allows that
   host. Each new container (and each new model) then finds the same coding session by repository.
2. **Continuum installed by the setup script.** Use [`cloud/setup.sh`](cloud/setup.sh) as, or inside, the
   environment's setup script. It installs Continuum and runs `continuum connect`.

Then connect the agent:

- **Claude Code (local or on the web):** commit [`claude-code/project.mcp.json`](claude-code/project.mcp.json)
  as `.mcp.json` at your repo root. Claude Code starts `continuum mcp` for that project, with the URL
  taken from the environment. Add the rules to `CLAUDE.md`.
- **Codex CLI:** `continuum connect` configures it. Switching `gpt-5.6` → `gpt-6.1` (`/model`, or a new `codex` session) needs nothing more.
  The new model calls `coding_resume` because `AGENTS.md` tells it to.
- **Codex cloud and other agents without MCP:** the rules work through the shell instead
  (`continuum coding resume --repo . --agent <model>`, etc.). The protocol and the database are the same.

A session is found by the checkout's path, or in another checkout by the same git remote and
branch (docs/MEMORY-ALGORITHM.md).

---

_Continuum is proprietary and confidential. © 2026 the Continuum copyright holder. All rights reserved. See [LICENSE](../LICENSE)._
