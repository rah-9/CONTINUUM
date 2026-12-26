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
3. **connects every AI app it finds**: ChatGPT's desktop app and Codex, Claude Code, Claude
   Desktop, Cursor, Gemini CLI, OpenCode, Antigravity, VS Code, GitHub Copilot CLI, Grok Build,
   Kimi Code, Qwen Code, Kilo Code, Factory Droid, Crush, Cline, Windsurf, Mistral Vibe, Amp and Kiro;
4. **prepares the browser** (Chrome, Edge, Brave, Chromium, Vivaldi) for the extension that shows
   "Continue a chat from ..." on chatgpt.com, claude.ai and gemini.google.com.

**One step by hand, once:** browsers do not let a program add an extension. Open
`chrome://extensions`, switch on "Developer mode", choose "Load unpacked" and pick the folder
`connect` printed (`~/.continuum/browser-extension`).

It prints one line per app. Run it again whenever you install a new app or update Continuum.
Its exit code is 0 when everything is connected.

**Agents:** two steps you cannot do for the user: adding the browser extension (above), and
approving Continuum's hooks in Codex (open Codex, type `/hooks`). Tell them.

## Use it

**Continue a chat in another app.** Finish a chat in Claude, open ChatGPT, choose "Continue a chat
from Claude", pick the chat. All of it is there. The other way round is the same. Where the option
is in each app, and what is kept: [docs/CONTINUE-A-CHAT.md](docs/CONTINUE-A-CHAT.md).

**Change the model inside a chat.** Just pick it. In Claude Code, OpenCode and Kilo Code the new model gets the
state of the chat instead of reading the whole history again. In other agents: pick it in a new chat.
Every agent, skills and the cloud: [docs/CODING-AGENTS.md](docs/CODING-AGENTS.md).

**Work in a project.** Restart the apps that were open. Then work as usual. Open another app or
model in the same project and it already knows what you asked, what was done and what is left.

```bash
continuum app
```

opens Continuum's own app: one box for questions and work. It uses the AI apps
you are signed in to and moves to another one when one reaches its limit. It asks before anything
leaves your project.

**What is recorded:** in git projects, your messages, the agent's answers and its tool calls,
in the database on your computer. Secrets it recognises are removed first; a screenshot is
stored as it is. Nothing is sent anywhere. The app you open next gets the brief as context, so
its AI provider sees the brief like anything else in the chat.

With the extension, the claude.ai, chatgpt.com and gemini.google.com chats you open are kept too, as
private files on your computer. `continuum chats forget CHAT` deletes one.

**Where the option cannot be shown** (Firefox, Safari, phones): run `continuum handoff` in a project and
paste the result, which is copied for you. `continuum chats show CHAT` prints one complete chat.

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
| no "Continue a chat" on a web page | add the extension (above) and reload the page; it is offered in a new chat |
| a web chat is not in the list | open it once in the browser, so that it can be kept |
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
