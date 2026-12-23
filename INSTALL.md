# Installing Continuum

For a person **or a coding agent**. To let your agent do it, say:

> Install Continuum from https://github.com/rah-9/CONTINUUM by following its INSTALL.md.

## Install

You need `git` and [`uv`](https://docs.astral.sh/uv/) (macOS and Linux:
`curl -LsSf https://astral.sh/uv/install.sh | sh`; Windows: `winget install astral-sh.uv`).
Then, on Linux, macOS or Windows:

```bash
uv tool install --python 3.12 "git+https://github.com/rah-9/CONTINUUM"
continuum connect
```

That is all. There is nothing to choose and nothing to repeat per project. `connect`:

1. **sets up the database** by itself: a private PostgreSQL that only this computer can
   reach, with a random password. If you already use Continuum with your own PostgreSQL, it
   keeps using that one;
2. **sets up the memory**: a small model (about 30 MB) that runs on your computer and
   organises the memory by topic. No AI service, no key, no cost;
3. **connects every AI app it finds**: Claude Code, Codex, Cursor, Gemini CLI, OpenCode,
   Antigravity, VS Code (Copilot), Windsurf and Claude Desktop.

It prints one line per app. Run it again whenever you install a new app or update Continuum.
Its exit code is 0 when everything is connected.

**Agents:** the one step you cannot do for the user is approving Continuum's hooks in Codex
(open Codex, type `/hooks`). Tell them if `connect` lists Codex.

## Use it

```bash
continuum app
```

opens the app: talk, give tasks, plan work for fixed times, search everything. It uses the AI apps
you are signed in to and moves to another one when one reaches its limit. It asks before anything
leaves your project. You can also keep using your AI apps directly:

Restart the apps that were open. Then work as usual. Open another app or model in the same
project and it already knows what you asked, what was done and what is left.

**What is recorded:** in git projects, your messages, the agent's answers and its tool calls,
in the database on your computer. Secrets it recognises are removed first; a screenshot is
stored as it is. Nothing is sent anywhere. The app you open next gets the brief as context, so
its AI provider sees the brief like anything else in the chat.

**ChatGPT and other chats in a browser** cannot start programs on your computer. Run
`continuum handoff` in the project and paste the result (it is copied for you).

**Several computers, or a cloud container:** share one memory by giving `connect` the URL of a
PostgreSQL you host. In containers, use [`integrations/cloud/setup.sh`](integrations/cloud/setup.sh).

## Check

```bash
continuum doctor                    # must say "ok": true
continuum coding brief --repo .     # in a project you worked in: what the next model sees
```

| Symptom | Fix |
|---|---|
| `continuum: command not found` | `uv tool update-shell`, then open a new terminal |
| `connect` says SKIPPED for an app | its settings file has comments or errors; the line names the file. It was not changed |
| nothing from the last chat | restart the app; in Codex approve the hooks with `/hooks`; see `~/.continuum/hooks.log` |
| the database does not answer | start your PostgreSQL (`docker start continuum-pg` for the old setup). If you never had one: `continuum connect new` |

## Update and remove

```bash
uv tool upgrade continuum && continuum connect
```

```bash
continuum disconnect                # removes it from every app; your other settings stay
uv tool uninstall continuum
```

Your history stays in `~/.continuum` until you delete it. `continuum coding forget` erases one
session. A computer used by several people, teams, model-written memory and all settings:
[docs/OPERATIONS.md](docs/OPERATIONS.md). Upgrading from an earlier version:
[docs/UPGRADING.md](docs/UPGRADING.md).

---

_Continuum is proprietary and confidential. © 2026 the Continuum copyright holder. All rights reserved. See [LICENSE](LICENSE)._
