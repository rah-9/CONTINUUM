# Coding agents: what works where

One command, `continuum connect`, for every coding agent on the computer. It covers desktop apps,
editors and the terminal, because the desktop apps use the same settings files as their command lines.

## Change the model inside a chat

A new model has nothing of the chat in its cache, so an app normally sends it the whole history again.
With Continuum it gets the chat's **state** instead: about 20,000 tokens, also when the history is
500,000. This happens by itself when you pick another model.

| You are in | Changing the model in a long chat |
|---|---|
| **Claude Code** (terminal and desktop app) | automatic. Also when you reopen an old chat with a new model |
| **OpenCode, Kilo Code** | automatic |
| **Every other agent** | the app gives no way to replace its history. Pick the model in a **new chat** in the same project: it starts with the memory of the project. For the complete old chat, say "continue my last chat from ..." |

What the new model gets:

- your own messages, word for word, from the first one on. They are the last thing to be shortened
- the newest steps, written out with their results
- for everything older: what was done, which files changed, which commands ran and failed, what came out
- the task list as it stands, and the skills, connectors and sub-agents that were used

The state is made from the complete chat every time, never from an earlier summary, and without an AI
model, so it costs nothing and takes under a second. The chat file is not changed, and the new model can
read any part of it completely (`read_chat`). A short chat (under about 40,000 tokens) is left as it is.

**Not possible:** a model that has read nothing. It must read the state once.

**Team and Enterprise accounts of Claude:** Claude Code does not let a personal plugin replace the history
there. Type `/clear` after changing the model: the memory of the project comes back by itself.

## Every agent

"Memory": a new chat knows the project (what you asked, what was done, what is left). "Records": your messages
and every tool call are kept for the next app. "Its chats": they can be continued in any other app.

| Agent | Memory | Records | Its chats | Tried with the real program |
|---|---|---|---|---|
| Claude Code | at the start | yes | yes | 2.1.358, terminal and the desktop app's interface |
| Codex, ChatGPT desktop app | at the start | yes | yes | 0.180 |
| Gemini CLI | at the start | yes | yes | 0.74 |
| OpenCode | at the start | yes | yes | 1.19 |
| Grok Build | with the first tool call | yes | yes | 1.0.116 |
| Kimi Code | at the start | yes | yes | 2.9.1 |
| Qwen Code | at the start | yes | yes | 0.32.0 |
| Kilo Code | at the start | yes | yes | 7.11.3 |
| GitHub Copilot CLI | with the first tool call | yes | yes | 1.0.129 |
| Factory Droid | at the start | yes | yes | 1.42.0 |
| Crush | with the first tool call | yes | yes | 1.2.1 |
| Cline | the agent asks for it (a rule) | no | yes | 3.0.77 |
| Cursor, VS Code (Copilot) | at the start | yes | since `connect`, in git projects | no: documented formats |
| Antigravity | the agent asks for it (a rule) | tool calls | since `connect`, in git projects | no: documented formats |
| Mistral Vibe, Amp | through its tools | no | no | settings accepted; no work run |
| Windsurf, Kiro, Claude Desktop | through its tools | no | no | no |

**Open-source and local models** work through the agent that runs them: Continuum needs no model of its own.

"Tried" means: the real program on Linux, with a stand-in for the AI service, in a chain where each agent
was told one thing and the next ones had to have it. No paid model was used, and macOS and Windows were
not tried.

## Skills, connectors, plugins, sub-agents

- **Skills:** every agent looks only in its own folders. Continuum's tool `use_skill` finds the skills of all
  of them, also those inside plugins, so a skill installed in Claude Code can be used in Codex, Grok or Kimi.
  Say "use my ... skill". Nothing is copied, and the skill's own files are named so that they can be run.
- **Connectors (MCP servers):** their calls and results come along with the chat, and the next app is told
  which were used. The connectors themselves are not copied: their settings often hold keys and sign-ins.
  Add the ones you need in the other app.
- **Plugins:** their skills are found as above, their tool calls are recorded like any other. A plugin made
  for one app cannot run in another.
- **Sub-agents:** what each did comes along, under the chat that started it.
- **Rules** (AGENTS.md, CLAUDE.md, Cursor rules): each app reads its own. `continuum coding setup` lets
  Claude Code read AGENTS.md too.

## Cloud

A cloud container starts empty, so it needs the memory's address: a PostgreSQL you host, as the secret
`CONTINUUM_DATABASE_URL`, and [`integrations/cloud/setup.sh`](../integrations/cloud/setup.sh) as its
setup script. The script installs Continuum and runs `connect` there. Without the address, changing the
model and the memory work inside that container only.

## Why it is built this way

The research and the decisions: [DECISIONS.md](DECISIONS.md), D-060 to D-062.

---

_Continuum is proprietary and confidential. © 2026 the Continuum copyright holder. All rights reserved. See [LICENSE](../LICENSE)._
