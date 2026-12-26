# Continuum: full codebase map and end-to-end workflow

This document explains the repository file by file and follows the work from "nothing is
installed" to "the run is completed" (or "the next model has continued the work"). It describes
version **1.0.0rc7** (`pyproject.toml`), database schema version **9**.

It is a **descriptive map**, not a specification. The rules are in [AGENTS.md](AGENTS.md) and
[docs/](docs/00-README.md); the normative architecture is
[docs/02-ARCHITECTURE-AND-FLOWS.md](docs/02-ARCHITECTURE-AND-FLOWS.md). If this file disagrees with
the specification or the code, they win and this file should be corrected.

## Contents

1. [What Continuum is](#1-what-continuum-is)
2. [The big picture](#2-the-big-picture)
3. [How to start everything](#3-how-to-start-everything)
4. [Workflow A: a task run, start to finish](#4-workflow-a-a-task-run-start-to-finish)
5. [Workflow A when something goes wrong](#5-workflow-a-when-something-goes-wrong)
6. [Workflow B: coding continuity, start to finish](#6-workflow-b-coding-continuity-start-to-finish)
7. [State machines](#7-state-machines)
8. [Database](#8-database)
9. [Event catalogue](#9-event-catalogue)
10. [Interfaces: CLI, SDK, HTTP, MCP, hooks](#10-interfaces-cli-sdk-http-mcp-hooks)
11. [Configuration](#11-configuration)
12. [File-by-file reference](#12-file-by-file-reference)
13. [Where each invariant is enforced](#13-where-each-invariant-is-enforced)
14. [Testing, CI and release](#14-testing-ci-and-release)
15. [Things that are out of date or surprising](#15-things-that-are-out-of-date-or-surprising)
16. [Where to look when changing something](#16-where-to-look-when-changing-something)

---

## 1. What Continuum is

An AI agent doing multi-step work loses two things when it crashes, times out or is replaced by
another model:

- **progress**: finished work is redone or thrown away;
- **certainty about side effects**: did the upload, email or `git push` really happen?

Continuum keeps both outside the model, in PostgreSQL. The repository contains four parts, most of which
share one database layer, plus the tools that test them:

| Part | Who drives the work | What Continuum does | Main code |
|---|---|---|---|
| **A. Task runtime** | Continuum. It calls the model and runs the tools | Runs pre-registered tasks made of verifiable milestones; ledgers every tool call; recovers after crashes; switches models | `src/continuum/core`, `tools`, `verify`, `models` |
| **B. Coding continuity** | A coding app (Claude Code, Codex, Gemini CLI, Cursor …) | Records the chat and every tool call through app hooks; gives the next model or chat a "brief" | `src/continuum/coding` |
| **Continue a chat** | A person, inside any AI app | Offers their chats from other apps there and loads the chosen one completely | `src/continuum/chats` |
| **C. The app** | A person, in the browser | Runs chats, tasks, workflows and schedules on the installed AI apps; moves work between them; runs allowed outside actions once | `src/continuum/app` |
| **Continuum Lab** | Tests | Injects faults and compares the runtime with a plain baseline | `eval/continuum_lab` |
| **Handoff trials** | Real models, run by hand | Measure whether a real model switch keeps the work | `eval/handoff_trials`, `eval/compression_test` |
| **agent-continuity skill** | A coding agent | A separate, dependency-free cousin of part B. It does **not** import `continuum` | `standalone-skills/` |

Four ideas explain most of the code:

1. **The runtime owns the state, not the model.** A model proposes; it never marks work as done.
2. **One business intent is one logical action.** Retries are extra *attempts* of the same action.
3. **An ambiguous write is `unknown`, never "failed".** It must be settled before any new write.
4. **Facts and claims are never mixed.** Observed state is a fact; what an agent wrote is a claim.

---

## 2. The big picture

There is **no always-on Continuum server**. PostgreSQL is the only service. Everything else is a
short-lived process that opens the database, works and exits.

```mermaid
flowchart TB
    subgraph who["People and apps"]
        H[Person in a terminal]
        A[Coding app: Claude Code, Codex, Gemini CLI, Cursor]
        P[Your Python program]
    end
    subgraph ifc["Interfaces"]
        E[entry.py] --> CLI[cli.py]
        MCP[mcp_facade.py: stdio MCP]
        HTTP[http_api.py: loopback only]
        SDK[sdk.py: Continuum facade]
        HK[coding/hooks.py]
    end
    H --> E
    A -- spawns --> MCP
    A -- on each event --> E
    E -- "hook ..." --> HK
    P --> SDK
    CLI --> SDK
    MCP --> SDK
    HTTP --> SDK
    subgraph rta["A. Task runtime"]
        RT[core/runtime.py] --> SES[core/sessions.py]
        RT --> GW[tools/gateway.py]
        RT --> VER[core/verification.py]
        RT --> REC[core/reconciliation.py]
        VER --> GW
        REC --> GW
    end
    subgraph ccb["B. Coding continuity"]
        SVC[coding/service.py] --> BR[coding/brief.py]
        SVC --> RCD[coding/recorder.py]
        SVC --> REPO[coding/repo.py]
    end
    SDK --> RT
    SDK --> SVC
    HK --> SP[(local spool files)]
    SP -- background drainer --> SVC
    SES --> M[models/*: LiteLLM or fake]
    GW --> T[tools/trusted/*]
    RT --> ST[core/store.py]
    GW --> ST
    SVC --> ST
    ST --> DB[(PostgreSQL)]
```

**Dependency direction.** `interfaces` → `core` and `coding` → `core/store.py` → PostgreSQL. The
model layer never reaches a tool. Verifiers and the reconciler read the outside world only
*through the gateway*. `coding` reuses `core` for the store, redaction, ids, clock and errors, but
has its own tables and its own event types.

---

## 3. How to start everything

### 3.1 Use it (installed)

```bash
uv tool install --python 3.12 "git+https://github.com/rah-9/CONTINUUM"
continuum connect
```

`connect` (`interfaces/setup_cli.py`) does three things, without asking:

1. **Database** (`interfaces/database.py`): `CONTINUUM_DATABASE_URL` if set; else the choice stored
   in `$CONTINUUM_HOME/database.json`; else, once, the documented local server if it answers;
   else a private PostgreSQL from bundled binaries. Any later command starts it when needed.
2. **Memory:** downloads the small local embedding model.
3. **Apps** (`coding/connect.py`): finds the installed apps and writes the MCP server and the hooks
   into each app's user-level settings.

`continuum doctor` checks the result. It lists the models `A`, `B` and `C` as not deployable in a
fresh checkout. That is intended: only live task runs need real models.

### 3.2 Start each entry point

| I want to… | Command |
|---|---|
| open the app | `continuum app` (end it with `continuum app stop`) |
| connect every app on this computer | `continuum connect` (undo with `continuum disconnect`) |
| put the wiring into a repository, for a team or a container | `continuum coding setup .` (preview with `--dry-run`, undo with `continuum coding teardown .`) |
| continue in a chat without local tools (ChatGPT) | `continuum handoff`, then paste |
| install the Claude Code plugin | `/plugin marketplace add rah-9/CONTINUUM`, then `/plugin install continuum@continuum` |
| register a check that proves work is done (a person only) | `continuum coding checks add . tests --actor you -- pytest -q` |
| see what the next model will see | `continuum coding brief --repo .` |
| list and run a task | `continuum tasks`, then `continuum run inventory_upload_v1` |
| continue a run, optionally on another model | `continuum resume RUN_ID --model B` |
| start the loopback HTTP API | `continuum serve --port 8765` |
| start the MCP server by hand | `continuum mcp` (normally the coding app starts it) |

Codex asks once to trust the new hooks (`/hooks`).

### 3.3 Develop it

```bash
make install          # uv venv in .venv with extras dev, http, live
make db               # continuum db-init
createdb continuum_test   # the tests use a separate database (see tests/conftest.py)
make check            # ruff + mypy --strict + all tests
make lab-smoke        # a small fault-injection matrix
```

The tests connect to `CONTINUUM_TEST_DATABASE_URL`, which defaults to a database named
`continuum_test`, not to the normal database. Some isolation tests create PostgreSQL roles, so the
test user needs that right.

---

## 4. Workflow A: a task run, start to finish

Example: `continuum run inventory_upload_v1` normalises a CSV file (milestone `m1`) and uploads it
(milestone `m2`), using a deterministic fake model and file-backed mock services.

### 4.1 From the command to the runtime

1. `interfaces/entry.py:main` sees the command is not `hook` and imports `cli.py`.
2. `cli.py` parses the arguments, configures JSON logging, builds `Continuum()` (`sdk.py`) and calls
   `ensure_schema()`.
3. `sdk.start("inventory_upload_v1")` asks `TaskRegistry` (`interfaces/registry.py`) for the task. It
   reads `config/tasks/inventory_upload_v1.yaml` and calls its `factory`
   (`continuum_lab.registry:lab_task`), which returns a **`TaskBinding`**: the `TaskSpec`, the trusted
   tools, the verifiers, the models and the input folder.
4. The SDK builds a `Runtime` with a lease heartbeat of one third of the lease time (at least 1 s).

### 4.2 `Runtime.start`

1. **Validate** the spec: tools registered, verifiers exist, model aliases known, milestone graph has
   no cycles. A bad request is refused before any run exists.
2. **Prepare the workspace** `$CONTINUUM_HOME/workspaces/<run_id>`: copy the inputs and check their hashes.
3. **Write `RunCreated`** with the full spec. This one transaction also creates the `runs`,
   `milestones` and `usage_totals` rows.
4. **Take the lease** (`core/leases.py`): one owner, with an *epoch* number that rises on every takeover.
   Every later write must present that owner and epoch.
5. **Write `RunStarted`** and enter the step loop, `_drive`.

### 4.3 The step loop

```mermaid
flowchart TD
    V0[verify_ready: maybe work is already done] --> L{Loop}
    L --> HB[renew lease, record active time]
    HB --> S{stopped or budget exhausted?}
    S -- yes --> END[end session, return result]
    S -- no --> F{first eligible unverified milestone?}
    F -- none --> FIN[finalize: re-check every milestone,<br/>nothing unresolved]
    FIN -- ok --> DONE[RunCompleted] --> END
    FIN -- something drifted --> L
    F -- found --> O[open a model session if none:<br/>build the packet]
    O --> C[call the model]
    C -- model failed --> HO[hand off to the next model] --> L
    C -- tool proposals --> G[gateway: one proposal at a time]
    G -- lease lost, approval needed or unresolved --> END
    G -- ok --> V[verify_ready] --> L
    C -- only text --> V2[verify_ready]
    V2 -- progress --> L
    V2 -- no progress --> N[tell the model what is missing<br/>3 stalled turns = hand off] --> L
```

- **Packet** (`core/handoff.py`). A model never receives another model's chat. It receives a canonical
  JSON packet: goal, verified and pending milestones, artifacts, confirmed and open actions, allowed
  tools, remaining budget, recent tool data labelled *untrusted*, and handoff provenance. It targets
  at most 25% of the model's context. If it is too big, tool data goes first, then descriptions are
  compacted; if it still does not fit, the model is refused. State is never dropped silently.
- **Model call** (`core/sessions.py`). `ModelCallStarted` is written *before* the call, so even a
  crash counts against the budget. The redacted response is stored as a blob.
- **Focus milestone.** Writes are scoped to the first eligible unverified milestone, chosen by the
  runtime. A model cannot invent an operation identity.

### 4.4 One tool call through the gateway

`tools/gateway.py` is the only place a tool is executed. Models, verifiers and the reconciler all use it.

```mermaid
sequenceDiagram
    participant M as Model / verifier / reconciler
    participant G as ToolGateway
    participant DB as PostgreSQL
    participant T as Trusted tool
    M->>G: propose(tool, args, milestone)
    G->>G: allowlist, JSON Schema, NUL, path prefix, bind, secret check
    G->>DB: one transaction with fence check
    Note over G,DB: find action by (run_id, operation_key)<br/>same key + other args = conflict<br/>already confirmed = return old result<br/>other effect unresolved = blocked<br/>needs approval = pause
    G->>DB: ActionProposed, ActionAuthorized, ActionAttemptStarted, COMMIT
    G->>G: re-check lease, cancellation, retry deadline
    G->>T: invoke (no database lock held)
    T-->>G: result, clean failure, or ambiguous failure
    G->>DB: Confirmed / FailedClean / Ambiguous
    G-->>M: bounded, redacted outcome
```

The order is the safety argument: **the intent is committed before the call goes out**. If the process
dies at any moment after that, the next owner finds a `started` attempt and knows the call *may* have
happened.

- **`operation_key`** = `<milestone or run>:<tool>:<identity fields>`, for example
  `m2:store.put:uploads/inventory.csv`. It is unique per run and built from trusted manifest rules.
- **Bound arguments** include content hashes, so "same path, different file" is a conflict.
- **Idempotency key** = SHA-256 of `continuum:v1|run_id|action_id`: the same for every attempt and model.
- **Reads** get a fresh key every time, so a read is never answered from an old result.

### 4.5 Verification and completion

`core/verification.py` runs the milestone's verifier. Passing writes `MilestoneVerified` with an
evidence blob and a **fingerprint** of the inputs, dependencies, verifier version and spec fields. A
tool that reported success does not verify a milestone; only the verifier does.

When no milestone is left, `_finalize` checks all of them **again**, confirms that no action is
unresolved, and writes `RunCompleted`.

### 4.6 A real run, event by event

Recorded by running the command above and `continuum inspect`:

| Events | Meaning |
|---|---|
| 1–2 | `RunCreated`, `RunStarted` |
| 3–4 | First check of `m1`: not done yet (`MilestoneFailed`) |
| 6–8 | Session opened, first model call |
| 10–14 | `csv.normalize`: proposed → authorized → attempt started → `ArtifactRecorded` → confirmed |
| 16–17 | `m1` verified |
| 18–23 | `m2` checked: the verifier's own `store.head` read goes through the ledger; not uploaded yet |
| 25–31 | Second model call, then `store.put`: attempt started → confirmed |
| 33–38 | `m2` verified by another independent read |
| 40–43 | Final re-check read |
| 44 | `RunCompleted` |

`RunActiveTimeRecorded` appears in between; it feeds the time budget. `inspect` also rebuilt the state
from the events and reported no difference from the tables.

---

## 5. Workflow A when something goes wrong

### 5.1 The process dies: `continuum resume RUN_ID`

```mermaid
flowchart TD
    R[resume] --> L[take the lease, epoch rises on takeover]
    L --> T{run already ended?}
    T -- yes --> X[return its result]
    T -- no --> P[rebuild tables from events if they differ]
    P --> B["_begin_recovery: every attempt without an outcome → ambiguous,<br/>action → unknown; status recovering"]
    B --> BU{budgets, incl. recoveries, left?}
    BU -- no --> F1[RunFailed]
    BU -- yes --> D[check_drift: files, evidence, verifier versions]
    D -- cannot observe --> W[awaiting_reconciliation]
    D -- drift would re-send a confirmed effect --> F2[RunFailed: drift_requires_remediation]
    D -- ok --> SE[_settle_effects: reconcile unknowns,<br/>then dispatch human-authorized retries]
    SE -- still unresolved --> W
    SE -- settled --> AP{approval pending?}
    AP -- yes --> PA[paused_for_approval]
    AP -- no --> GO[status running → step loop]
```

Verified milestones are kept, so the model continues at the first unverified one.

### 5.2 A write whose result was lost

`core/reconciliation.py` decides, in this order:

| What is known | Decision |
|---|---|
| The tool only reads | Safe to run again |
| An authoritative query shows the effect | `confirmed`, with evidence |
| The query itself failed | Stay `unknown`; try on the next resume |
| Not found, but the service dedupes and the **whole retry** fits inside its retention window | Retry with the same key |
| Not found, and the service's contract proves absence safely | Authorize a new attempt |
| Not found, with no such contract | `needs_human`: "not found" is not proof |
| No way to ask (opaque) | `needs_human` |

The retention rule is `now + tool timeout < first attempt + retention`. The gateway enforces it when the
reconciler asks and again right before sending.

Two demos show both ends:

- `continuum run demo_ack_loss_recovery`: the store commits, the acknowledgement is lost.
  Recorded events: `ActionAttemptAmbiguous` → a read → `ActionReconciled` → … → `RunCompleted`. One upload.
- `continuum run demo_opaque_needs_human`: the message service cannot be queried. Recorded events:
  `ActionAttemptAmbiguous` → `ActionNeedsHuman` → `RunStatusChanged`; the run stops at `awaiting_reconciliation`.

### 5.3 A person decides

```bash
continuum resolve RUN ACTION approve|reject        --actor you --reason "…"   # approvals
continuum resolve RUN ACTION confirmed --evidence receipt:123 --actor you --reason "…"
continuum resolve RUN ACTION abort|retry_at_risk   --actor you --reason "…"
continuum resume RUN                               # resolving does not continue the run by itself
```

`confirmed` needs a receipt and does not verify the milestone. `retry_at_risk` is recorded as possibly
duplicating. No MCP tool offers these decisions; agents only get `pending_decisions`, which returns
the command for a person to run.

### 5.4 A model fails

| Problem | Reaction (`core/sessions.py`) |
|---|---|
| Rate limit, outage, timeout | Bounded retries on the same model with backoff, then hand off |
| Context overflow | Hand off, trying models with a **larger** window first |
| Malformed tool call | Told once to fix it; at the second one, hand off |
| 3 turns without progress | Hand off (`no_progress`) |
| Incompatible or placeholder model | Skipped, with a reason |
| Nothing left | `RunFailed(models_exhausted)` |

The new model gets a fresh packet. Budgets carry over, and confirmed operations it proposes again come
back as `deduped`.

### 5.5 Other stops

- **Budget exhausted** (calls, tokens, cost, active time, recoveries): `BudgetExceeded`, then `RunFailed`.
  Unknown cost is flagged, never counted as zero. Waiting for a person does not consume active time.
- **Lease lost:** the old controller stops writing. The new owner reconciles whatever was in flight.
- **Cancel:** prevents new dispatches; calls already sent cannot be taken back.

---

## 6. Workflow B: coding continuity, start to finish

Continuum does not drive the coding agent here. It observes, records and briefs.

```mermaid
sequenceDiagram
    participant U as You
    participant App as Coding app (model 1)
    participant Hook as continuum hook
    participant Spool as Local spool
    participant Dr as Drainer
    participant DB as PostgreSQL
    participant New as Next model, chat or app
    U->>App: prompt
    App->>Hook: prompt event
    Hook->>Spool: redacted file, then exit
    App->>Hook: before a tool call
    Hook-->>App: allow, or deny if external and blocked
    App->>Hook: after the tool call (result)
    Hook->>Spool: with a file snapshot
    Hook->>Dr: start in background
    Dr->>DB: ChatCaptured, ToolCallStarted/Finished, FileImpactObserved
    App->>Hook: turn ends
    Dr->>DB: transcript catch-up, unresolved calls, push probe
    Note over App: chat ends, crashes or is switched
    New->>Hook: session start
    Hook->>DB: apply the waiting spool, build the brief
    Hook-->>New: brief in the new chat
    New->>DB: coding_resume(agent) via MCP
```

### 6.1 One-time setup

`continuum connect` (`coding/connect.py`), once per computer. Other settings and customised entries
stay; a file it cannot parse is reported and left alone; hook commands use the absolute path.

`continuum coding setup .` (`coding/install.py`) puts the same wiring and the agent rules into one
repository. When both are active, `spool.already_reported` keeps each event once.

A person may then register checks.

### 6.2 Each hook call (the hot path, `coding/hooks.py`)

1. `entry.py` sends `hook` straight to `hooks.main`, before the CLI, SDK or database driver is
   imported. That keeps hooks fast, because they run around *every* tool call.
2. `activity.from_hook` turns any app's payload into one record shape and classifies the call as
   `read`, `write`, `external` (push, deploy, publish, writing MCP tool …) or `delegate` (subagent). An
   unknown tool counts as external.
3. If the call is external **and** an earlier external call has an unknown outcome, it is refused in the
   app's own format. This uses a local deny list, not the database, and is decided before any snapshot.
4. Around calls that may write, `snapshot.take` stores the working tree's content as a git tree (5 s limit).
   Outside git it uses a private store under `$CONTINUUM_HOME/snapshots`.
5. The payload is redacted, written to the spool atomically, and a background drainer is started.
6. When the user sends a message (Claude Code, Codex, Gemini CLI, OpenCode), `reminder` asks the database what
   earlier chats surely hold on it and adds that to the message (`coding/recall.py`). At most 1.5 s per query;
   any failure is silent.

A hook exits 0 even on errors, which go to `$CONTINUUM_HOME/hooks.log`. The one exception is refusing a
call for an unknown app, which uses exit code 2.

### 6.3 The drainer writes the journal

`hooks.drain` holds an operating-system file lock, so only one runs at a time. It applies files in order
and deletes each one only after its transaction commits.

- Database down: files wait for the next drain.
- One bad file: moved to `spool/failed/`, and the rest continue.

`hooks.handle` then calls the service:

- **`service.capture`** stores both sides of the chat, deduplicated by key, so re-reading a transcript
  adds only what was missing. With no active session, the first user message starts one, but only inside
  a git repository.
- **`service.record_activity`** → `recorder.Recorder` stores each tool call once, keeps full redacted
  outputs as blobs, and records the file changes between two snapshots.
- **At turn end**, calls without a result become `ToolCallUnresolved`. A lost `git push` is probed with
  read-only `git ls-remote` (`reconcile.py`). The probe can only prove that it *was* applied.
- **If a memory model is configured**, a detached process updates the working memory.

### 6.4 The agent's own protocol (MCP or CLI)

| When | Tool | Effect |
|---|---|---|
| First in every chat | `coding_resume` | Joins the session and returns the brief |
| No session yet | `coding_start` | Goal and tasks |
| While working | `coding_note`, `coding_checkpoint`, `coding_add_task` | Notes are claims; a checkpoint also stores the observed repository state |
| To prove work | `coding_run_check` | Runs the person-registered command without a shell and records the code fingerprint |
| To finish | `coding_complete_task` | **Refused** unless each check passed on the *current* code with its *current* definition |
| To look back | `coding_recall`, `coding_show`, `coding_view_image` | Search every session of the project; open one `[#N]`; see a stored image |

The **fingerprint** (`coding/repo.py`) is a hash of the working tree's *content*. Committing the same content
does not change it; any edit does. If git cannot be read, it raises an error instead of guessing.

### 6.5 Finding the right session

1. An active session at the git top level of the path.
2. Otherwise one with the same normalized remote URL **and** the same branch (another clone or machine).
   The session moves there.
3. Same remote but another branch: refused, with the candidates listed. It never guesses.

### 6.6 Building the brief

`service.brief` reads the whole journal, observes the repository now, and renders Markdown
(`coding/brief.py`):

| Section | Built by | Trust |
|---|---|---|
| Attention: gaps, failing checks, unknown outcomes | `brief.py` | computed fact |
| Session digest **or** model-written working memory | `digest.py` + `semantic.py`, or `working_memory.py` | quotes, or a labelled claim |
| What the user asked, numbered | `memory.py` + `segments.py` | your words; the higher number wins |
| What the previous agent did | `worklog.py` | recorded fact; subagent reports are claims |
| Code now, files touched, commits, checks, tasks | `repo.py` + check events | observed fact |
| Agent notes, checkpoints, last report | notes | claim |

By default this calls **no language model**, even when API keys are set. The digest quotes the journal
with `[#N]` references. With a downloaded embedding model, the lines are grouped by topic. A model
writes the memory only if `CONTINUUM_MEMORY_MODEL` names one.

### 6.7 Unblocking an unknown external call

```bash
continuum coding unresolved SESSION
continuum coding resolve SESSION CALL --outcome applied|not_applied|accepted_unknown --actor you --reason "…"
```

Local work (reading, editing, testing) is never blocked. A late result or a proven push also lifts the block.

### 6.8 The end: close, keep or erase

`coding close` ends a session. `coding forget … --yes` erases it completely and leaves a tombstone without
content; `--older-than-days N` applies retention. Erasure is only in the CLI. `continuum admin …` gives
several people one database with separate memories, using PostgreSQL roles and row-level security.

---

### 6.9 Continuing a chat in another AI app (`src/continuum/chats`)

1. `chats/library.py` lists the person's chats: the coding agents' own files (`local.py`), web chats
   kept in `~/.continuum/chats` (`web.py`) and what only the hooks saw (`journal.py`).
2. On claude.ai, chatgpt.com and gemini.google.com the extension hands over the open chat: `tap.js`
   passes on what the page loaded, `page.js` adds newer messages. `background.js` talks to
   `browser_host.py`, which the browser starts through `entry.py`.
3. The option: the extension's button in a new web chat, or the MCP tool `continue_chat` with its page
   `panel.html`, which ChatGPT puts into its sidebar, or the MCP prompt `continue_chat`.
4. `render.py` writes the chosen chat as one text, complete unless it does not fit. The extension puts
   it into the message box and sends nothing; the page asks the app for a new conversation with it.

More: [`docs/CONTINUE-A-CHAT.md`](docs/CONTINUE-A-CHAT.md), `docs/02-ARCHITECTURE-AND-FLOWS.md` §11.

### 6.10 Changing the model inside a chat

1. Claude Code raises `PostModelSwitch`; `claude_plugin.js` starts `continuum carry` with the chat's file.
   `entry.py` sends that straight to `chats/carry.py`: no database, no model.
2. `condense.py` writes the state from the complete chat; secrets are removed.
3. The plugin asks Claude Code to compact and answers that compaction itself, with the state. The next
   request carries the state and the person's message.
4. OpenCode and Kilo Code: `opencode_plugin.js` replaces the history in each request instead.

More: [`docs/CODING-AGENTS.md`](docs/CODING-AGENTS.md), `docs/02-ARCHITECTURE-AND-FLOWS.md` §12.

### 6.11 Workflow C: the app (`continuum app`)

1. `app/launch.py` starts one background process (`Lock("app")`), which serves `app/ui` on
   `127.0.0.1` and runs `app/worker.py` in a thread. The browser gets the key once, as a cookie.
2. A chat, a task or a due workflow becomes a job (`app/jobs.py`): `queued`.
3. `Worker.work` picks an AI app (`app/engines.py`) and starts it under `app/child.py`, which ends it
   when the app ends. `Reading` understands its output line by line.
4. `ok` appends `Answered`. `limit`, `sign_in` or `error` pauses that AI app and tries the next.
5. Outside commands the agent asked for become `app_actions` in `proposed`; the job is `needs_you`.
   After a yes the worker commits `in_flight`, runs the command, and records `done`, `failed` or
   `unknown`, also in the project's coding journal, so that hooks in every other app see it.
6. The step's check runs. Then the next step, or `done`.

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> running
    running --> needs_you: a question
    needs_you --> queued: answered
    running --> waiting: every AI app at its limit
    waiting --> running: later, by itself
    running --> done
    running --> open: a chat was answered
    open --> queued: the person writes
    running --> queued: the app was killed
    running --> cancelled
```

The rules and limits are in [docs/APP.md](docs/APP.md).

---

## 7. State machines

```mermaid
stateDiagram-v2
    direction LR
    [*] --> created
    created --> running
    running --> paused_for_approval
    running --> awaiting_reconciliation
    running --> completed
    running --> failed
    paused_for_approval --> recovering: resume
    awaiting_reconciliation --> recovering: resume
    running --> recovering: resume after a crash
    recovering --> running
    recovering --> awaiting_reconciliation
    recovering --> paused_for_approval
    recovering --> failed
    completed --> [*]
    failed --> [*]
```

`cancelled` can be reached from every non-final run status. **Actions** follow `ACTION_TRANSITIONS` in `core/ledger.py`:

```mermaid
stateDiagram-v2
    [*] --> proposed
    proposed --> rejected
    proposed --> awaiting_approval
    proposed --> authorized
    awaiting_approval --> authorized: person approves
    awaiting_approval --> rejected: person rejects
    authorized --> in_flight
    in_flight --> confirmed
    in_flight --> failed_clean
    in_flight --> unknown
    failed_clean --> authorized: bounded retry
    unknown --> confirmed: proof
    unknown --> authorized: proven safe absence
    unknown --> in_flight: same-key retry
    unknown --> needs_human
    needs_human --> confirmed: receipt
    needs_human --> authorized: at-risk retry
    needs_human --> skipped: abort
```

- **Unresolved** = `in_flight`, `unknown` or `needs_human`. While one exists, no *other* write may start.
- **Attempts:** `started` → `confirmed`, `failed_clean` or `ambiguous`.
- **Milestones:** `pending` → `verified` → `invalidated` → `verified`. Drift also invalidates everything that depends on it.
- **Coding tasks:** `open`, `in_progress`, `blocked`, `done`, `dropped`; "verified" is computed from check evidence each time.

---

## 8. Database

One file, `src/continuum/core/schema.sql`, holds the whole schema. It can be run repeatedly, and it is also
the migration. A test keeps the copy in `docs/03-STATE-SCHEMA.md` identical.

| Table | Holds |
|---|---|
| `events` | Runtime event log. Append-only: triggers refuse UPDATE, DELETE and TRUNCATE |
| `runs`, `milestones`, `actions`, `action_attempts`, `artifacts`, `approvals`, `model_sessions`, `usage_totals` | **Projections**: current state, rebuildable from `events` |
| `run_leases` | Owner, epoch, expiry. Not event-sourced |
| `schema_meta` | Schema version |
| `coding_sessions` | One row per coding session: repository path and key, status, last sequence number, owner role |
| `coding_events` | Append-only coding journal, with full-text search |
| `coding_checks` | Commands registered by people |
| `coding_blobs` | Full outputs, diffs, long messages, working memories |
| `coding_media` | Images and documents, up to 10 MB each |
| `coding_erasures` | Tombstones of erased sessions |
| `app_jobs`, `app_events`, `app_actions`, `app_workflows`, `app_machines` | The app: jobs and their append-only events, outside actions, saved work and schedules, one worker per computer |

**How a runtime write works** (`Store.run_tx` + `RunTx.append`): lock the run row → check the lease (owner,
epoch, not expired) → validate the payload → `projections.project()` returns the row changes → insert the
event and apply the changes → commit together. The same `project()` function rebuilds state, so live and
rebuilt state cannot use different rules.

**Migration** (`Store.ensure_schema`): runs under an advisory lock. A database newer than the code is refused
(`schema_too_new`), never downgraded.

**Row-level security** on the coding tables shows each PostgreSQL role only its own sessions. Superusers and
the schema owner are not restricted.

On disk, under `CONTINUUM_HOME`: run workspaces and blobs, `spool/`, `snapshots/`, the deny lists and `hooks.log`.

---

## 9. Event catalogue

**Runtime** (`core/events.py`, 36 types)

| Group | Events |
|---|---|
| Run | `RunCreated`, `RunStarted`, `RunStatusChanged`, `RunCompleted`, `RunFailed`, `RunCancelled` |
| Model | `ModelSessionStarted`, `ModelCallStarted`, `ModelCallFinished`, `ModelCallFailed`, `ModelSwitched`\*, `ModelSessionEnded` |
| Action | `ActionProposed`, `ActionProposalDeduped`\*, `ActionRejected`, `ApprovalRequested`, `ApprovalDecided`, `ActionAuthorized`, `ActionAttemptStarted`, `ActionAttemptConfirmed`, `ActionAttemptFailedClean`, `ActionAttemptAmbiguous`, `ActionReconciled`, `ActionNeedsHuman`, `ActionSkipped` |
| Evidence | `ArtifactRecorded`, `ArtifactDrift`, `VerificationStarted`\*, `MilestoneVerified`, `MilestoneFailed`\*, `MilestoneInvalidated`, `VerifierError`\* |
| Runtime | `RecoveryStarted`, `RunActiveTimeRecorded`, `BudgetExceeded`\*, `FaultInjected`\* |

\* Audit only: no table changes besides the run's sequence number.

**Coding** (`coding/models.py`, 18 types)

| Group | Events |
|---|---|
| Session | `SessionStarted`, `AgentJoined`, `SessionClosed` |
| Agent's work record | `TaskAdded`, `TaskStatusChanged`, `NoteRecorded`, `CheckpointCaptured`, `CheckRan` |
| Chat | `ChatCaptured`, `ChatWithdrawn` (rewound or edited messages) |
| Activity | `ToolCallStarted`, `ToolCallFinished`, `ToolCallUnresolved`, `ToolCallResolved`, `FileImpactObserved`, `SubagentReported`, `CompactionObserved` |
| Memory | `WorkingMemoryUpdated` |

**App** (`app/jobs.py`, `app/worker.py`): `Created`, `Said`, `Retried`, `Cancelled`, `Started`, `Asked`,
`Answered`, `AgentStopped`, `Waiting`, `NeedsYou`, `Interrupted`, `Checked`, `StepDone`, `Finished`, `Note`,
`Resumed`, `ActionProposed`, `ActionAnswered`, `ActionStarted`, `ActionFinished`, `ActionsReported`. Each
carries `state`: what it changes in the job's row.

---

## 10. Interfaces: CLI, SDK, HTTP, MCP, hooks

All of them call the same `Continuum` class in `interfaces/sdk.py`.

**CLI** (JSON output; errors exit with code 2 and a machine-readable `code`)

| Group | Commands |
|---|---|
| App | `app`, `app stop`, `app background` |
| Chats | `chats`, `chats list`, `chats show`, `chats import`, `chats forget` |
| Setup | `connect`, `disconnect`, `handoff`, `doctor`, `db-init`, `models pull`, `models list` |
| Runs | `tasks`, `runs`, `run`, `resume`, `status`, `inspect`, `trace`, `resolve`, `cancel` |
| Servers | `serve`, `mcp`, `hook APP` |
| Operator | `admin grant`, `admin revoke`, `admin reassign`, `admin users` |
| Coding: people | `coding setup`, `teardown`, `checks add`, `checks list`, `resolve`, `forget`, `erasures`, `close` |
| Coding: agents without MCP | `coding start`, `resume`, `note`, `checkpoint`, `check`, `task add`, `task done`, `task status` |
| Coding: look and import | `coding brief`, `sessions`, `recall`, `show`, `memory`, `media`, `unresolved`, `capture`, `import` |

**HTTP** (`127.0.0.1` only; non-loopback `Host` or `Origin` headers are refused): `POST /runs`,
`GET /runs/{id}`, `GET /runs/{id}/trace`, `POST /runs/{id}/resume`, `POST /runs/{id}/actions/{action_id}/resolve`.

**MCP over stdio, 26 tools**

- 8 for runs: `list_tasks`, `run_task`, `resume_run`, `cancel_run`, `get_status`, `inspect_run`, `pending_decisions`, `list_runs`
- 14 for coding: `coding_resume`, `coding_start`, `coding_brief`, `coding_add_task`, `coding_set_task_status`, `coding_complete_task`, `coding_note`, `coding_checkpoint`, `coding_run_check`, `coding_recall`, `coding_show`, `coding_view_image`, `coding_sessions`, `coding_close`
- 3 for chats from other apps, read-only: `continue_chat` (with a page and an entry in ChatGPT's sidebar), `load_chat`, `read_chat`; also the prompt `continue_chat`
- 1 for skills: `use_skill` reads a skill installed in any app; it runs nothing

Approving, confirming, registering checks, resolving unknown calls and erasing are deliberately absent.

---

## 11. Configuration

Settings come only from environment variables.

| Variable | Default | Use |
|---|---|---|
| `CONTINUUM_DATABASE_URL` | chosen automatically (§3.1) | Your own PostgreSQL |
| `CONTINUUM_DB_SCHEMA` | `public` | PostgreSQL schema |
| `CONTINUUM_DB_TIMEOUT_SECONDS` | `10` (hooks: 3) | Wait for the database |
| `CONTINUUM_HOME` | `~/.continuum` | Local files |
| `CONTINUUM_CONFIG_DIR` | `./config` if it has `tasks/`, else `$CONTINUUM_HOME/config` | Tasks and models |
| `CONTINUUM_OWNER_ID` | `ctl-<host>-<pid>-<random>` | Lease identity; must be unique per process |
| `CONTINUUM_LEASE_TTL_SECONDS` | `30` | Lease length |
| `CONTINUUM_CODING_ROOTS` | unset | Only allow coding sessions below these folders |
| `CONTINUUM_HOOKS` | on | `off` disables hooks |
| `CONTINUUM_HOOKS_SYNC`, `CONTINUUM_HOOKS_DEBUG` | unset | Drain inside the hook; log tracebacks |
| `CONTINUUM_MEMORY_MODEL` | `digest` | `digest`, `off`, `openrouter:…`, `openai-compatible:…`, `<provider>/<model>`, `claude-cli:…`, `fake` |
| `CONTINUUM_MEMORY_API_BASE`, `CONTINUUM_MEMORY_API_KEY` | unset | Own OpenAI-compatible server |
| `CONTINUUM_MEMORY_FALLBACKS`, `CONTINUUM_MEMORY_ALLOW_PAID` | unset | Backup models; allow non-free OpenRouter models |
| `CONTINUUM_EMBED_MODEL` | `auto` | Embedding model, only if already downloaded; `off` |
| `CONTINUUM_SOURCE`, `CONTINUUM_BIN_DIR` | see script | Used by `integrations/cloud/setup.sh` |
| `CONTINUUM_TEST_DATABASE_URL`, `CONTINUUM_LIVE`, `CONTINUUM_PROPERTY_EXAMPLES` | see tests | Tests only |

Provider keys (for example `OPENROUTER_API_KEY`) are read from the environment and redacted before anything is stored.

---

## 12. File-by-file reference

Every file tracked by git when this was written is listed here.

### 12.1 Root

| File | What it is |
|---|---|
| `README.md` | Overview, measured results, quickstart, configuration |
| `INSTALL.md` | Install steps written so an agent can follow and check each one; troubleshooting; removal |
| `AGENTS.md` | Binding rules for anyone changing the code: 10 invariants, workflow, definition of done |
| `SECURITY.md` | How to report a vulnerability, supported versions, table of controls |
| `LICENSE`, `NOTICE` | Proprietary licence and notice |
| `pyproject.toml` | Package metadata, dependencies, extras, the two commands, pytest, ruff and mypy settings |
| `Makefile` | Developer shortcuts (§3.3) |
| `.gitignore`, `.gitattributes` | Ignored files (including keys and results) and line endings |
| `.claude-plugin/marketplace.json` | Lets Claude Code install the plugin from this repository |
| `architecture.md` | This document |

### 12.2 `src/continuum/core`: the durable runtime

| File | Understanding |
|---|---|
| `src/continuum/core/__init__.py` | Package marker |
| `src/continuum/core/runtime.py` | **The controller.** `start`, `resume`, the `_drive` loop, recovery, human decisions, cancel, status, inspect. It coordinates the parts below. Also stops one process from operating twice on the same run |
| `src/continuum/core/store.py` | **All runtime database access.** Fenced transactions, event append with projection, typed readers, migration, rebuild and diff |
| `src/continuum/core/schema.sql` | All tables, triggers, constraints, indexes and access policies |
| `src/continuum/core/events.py` | The 36 event types with frozen, validated payloads |
| `src/continuum/core/projections.py` | The pure function event → row changes, used live and for rebuilds |
| `src/continuum/core/state.py` | Status enums and `TaskSpec` (milestones, budgets, inputs, model policy), cycle check, focus milestone |
| `src/continuum/core/ledger.py` | Allowed action transitions, operation and idempotency keys, marking interrupted attempts |
| `src/continuum/core/leases.py` | Ownership with epochs, on database time; `LeaseKeeper` renews in the background |
| `src/continuum/core/reconciliation.py` | Decides what happens to `unknown` actions (§5.2) |
| `src/continuum/core/verification.py` | Runs verifiers, stores evidence, detects drift, invalidates dependents. A verifier *error* is not drift |
| `src/continuum/core/sessions.py` | Model sessions: choice, packet, calls, retries, cost estimate, handoff |
| `src/continuum/core/handoff.py` | Builds the deterministic continuation packet |
| `src/continuum/core/budgets.py` | Hard limits for the whole run and active-time accounting |
| `src/continuum/core/evidence.py` | Run workspace: path containment, atomic writes, content-addressed blobs, fingerprints |
| `src/continuum/core/journal.py` | Small helper for fenced event appends; `RunStopped` |
| `src/continuum/core/replay.py` | Read-only timeline and full JSON trace |
| `src/continuum/core/redaction.py` | Removes secrets: known environment values, URL passwords, common token formats |
| `src/continuum/core/tracing.py` | JSON log lines with ids and durations, never payloads |
| `src/continuum/core/faults.py` | The 11 named crash points; does nothing in production |
| `src/continuum/core/canonical.py` | Deterministic JSON and SHA-256 digests |
| `src/continuum/core/clock.py` | Real clock and a fake one for tests |
| `src/continuum/core/ids.py` | Random ids and sequential ones for tests |
| `src/continuum/core/errors.py` | Typed errors with stable codes |

### 12.3 `src/continuum/tools`, `verify`, `models`

| File | Understanding |
|---|---|
| `src/continuum/tools/__init__.py`, `src/continuum/tools/trusted/__init__.py` | Package markers |
| `src/continuum/tools/gateway.py` | **The only dispatch path** (§4.4), including approved retries and the same-key deadline |
| `src/continuum/tools/manifest.py` | What a trusted tool must declare: schema, effect, identity, idempotency, reconciliation, permissions, timeout. Unsafe manifests are refused |
| `src/continuum/tools/trusted/files.py` | Local tools `file.read`, `csv.normalize`, `report.write` |
| `src/continuum/tools/trusted/remote.py` | `store.put`/`head`, `db.update`/`get`, `message.send`/`query`; each write can be *deduped*, *observable* or *opaque* |
| `src/continuum/tools/trusted/services.py` | Interfaces a real or mock service must implement; `ServiceRejected` (clean) and `ServiceTimeout` (ambiguous) |
| `src/continuum/verify/__init__.py` | Package marker |
| `src/continuum/verify/registry.py` | Verifier contract; verifiers can only read through the gateway |
| `src/continuum/verify/builtins.py` | `CsvNormalized`, `FileContains`, `StoreMatchesArtifact`, `DbRecordsMatch`, `MessagesSent` |
| `src/continuum/models/__init__.py` | Package marker |
| `src/continuum/models/base.py` | Provider-neutral messages, usage, errors, capability profiles, router |
| `src/continuum/models/fake.py` | Deterministic and scripted models for tests |
| `src/continuum/models/litellm_adapter.py` | Live providers through LiteLLM: safe tool names, paired call ids, error mapping |
| `src/continuum/models/profiles.py` | Builds a model profile from LiteLLM's registry; refuses incomplete entries |

### 12.4 `src/continuum/interfaces`

| File | Understanding |
|---|---|
| `src/continuum/interfaces/__init__.py` | Package marker |
| `src/continuum/interfaces/entry.py` | The `continuum` command; routes hooks first to keep them fast, and the browser's calls to `browser_host.py` |
| `src/continuum/interfaces/cli.py` | Every command (§10), error formatting, UTF-8 output on Windows |
| `src/continuum/interfaces/sdk.py` | The `Continuum` class used by all interfaces; `doctor` |
| `src/continuum/interfaces/database.py` | Chooses the database once; creates, starts and stops the private PostgreSQL |
| `src/continuum/interfaces/setup_cli.py` | `connect`, `disconnect`, `handoff` and `chats`, in plain sentences |
| `src/continuum/interfaces/settings.py` | Environment variables → `Settings` |
| `src/continuum/interfaces/registry.py` | Loads `config/tasks/*.yaml` and `models.yaml`; a broken task file is reported, not fatal |
| `src/continuum/interfaces/loopback.py` | Refuses requests that do not come from this computer; used by both servers |
| `src/continuum/interfaces/http_api.py` | Loopback FastAPI app |
| `src/continuum/interfaces/mcp_facade.py` | The 26 MCP tools, the page and prompt "Continue a chat", and the instructions given to agents |

**`src/continuum/chats`: continue a chat in another AI app**

| File | Understanding |
|---|---|
| `src/continuum/chats/__init__.py` | What the package does |
| `src/continuum/chats/model.py` | One shape for a chat from any app; the apps' names |
| `src/continuum/chats/local.py` | Reads the files of Claude Code, Cowork, Codex, Gemini CLI, OpenCode and Kilo Code, with sub-agents |
| `src/continuum/chats/agents.py` | The same for Grok Build, Kimi Code, Qwen Code, Copilot CLI, Factory Droid, Crush and Cline |
| `src/continuum/chats/files.py` | What all these readers share |
| `src/continuum/chats/condense.py` | The state of a long chat in a small space, without a model (D-060) |
| `src/continuum/chats/carry.py` | `continuum carry`: the state for a new model inside a chat, called by our plugins |
| `src/continuum/chats/web.py` | Reads the data of claude.ai and chatgpt.com, adds what is newer on the page, keeps private files, imports data exports |
| `src/continuum/chats/journal.py` | Chats of apps only the hooks see, from the journal |
| `src/continuum/chats/library.py` | The list of all chats, and loading one |
| `src/continuum/chats/render.py` | The chat as the text the next AI reads; what is shortened when it does not fit |
| `src/continuum/chats/panel.html` | The page ChatGPT and other apps open for "Continue a chat" (MCP Apps) |
| `src/continuum/chats/browser_host.py` | The browser's link to Continuum (native messaging), and setting it up |
| `src/continuum/chats/extension/manifest.json`, `src/continuum/chats/extension/tap.js`, `src/continuum/chats/extension/page.js`, `src/continuum/chats/extension/background.js` | The browser extension: what the page loaded; keeping the chat, the option and filling the message box; the link |

**`src/continuum/app`: the app**

| File | Understanding |
|---|---|
| `src/continuum/app/__init__.py` | Package marker |
| `src/continuum/app/jobs.py` | All durable state: events with their projection, fencing, outside actions, workflows, search |
| `src/continuum/app/worker.py` | Runs jobs: choosing and changing the AI app, prompts, checks, outside actions, recovery |
| `src/continuum/app/engines.py` | How to start Claude Code, Codex, OpenCode and Gemini CLI with limits, and read what they print |
| `src/continuum/app/child.py` | The small parent process that ends an agent with the app |
| `src/continuum/app/schedule.py` | Fixed times in the computer's own time zone |
| `src/continuum/app/server.py` | What the screens call; needs the person's key |
| `src/continuum/app/launch.py` | Starting, finding and stopping the one background process; start at login while something is scheduled |
| `src/continuum/app/ui/index.html`, `src/continuum/app/ui/app.js`, `src/continuum/app/ui/app.css` | The screens, without a build step; agents' text is only ever added as text |

### 12.5 `src/continuum/coding`

| File | Understanding |
|---|---|
| `src/continuum/coding/__init__.py` | Exports the service |
| `src/continuum/coding/service.py` | **The centre of part B**: sessions, tasks, checks, capture, activity, brief, erasure. Each append locks the session row for a gapless sequence |
| `src/continuum/coding/models.py` | The 18 coding event types and `RepoState` |
| `src/continuum/coding/rank.py` | Which statements answer a question: rare words (BM25), meaning, their fusion, and when it is sure enough to speak unasked |
| `src/continuum/coding/recall.py` | `search` (coding_recall) and `remind` (what a new message is told); finds candidates in PostgreSQL |
| `src/continuum/coding/hooks.py` | Hook entry: fast path, drainer, reminders, output format per app (§6.2–6.3) |
| `src/continuum/coding/activity.py` | One record shape for all apps; classifies tools and shell commands, seeing through `sudo`, `bash -c`, `npx`, `git -C` |
| `src/continuum/coding/spool.py` | Local queue, file lock, background start, deny lists |
| `src/continuum/coding/recorder.py` | Writes tool calls, results, blobs, media, file changes and unresolved calls, each once |
| `src/continuum/coding/snapshot.py` | Content snapshots and exact diffs; credential files are listed without content |
| `src/continuum/coding/repo.py` | Repository identity, content fingerprint, code map, commits; path containment |
| `src/continuum/coding/reconcile.py` | Read-only proof of a lost `git push`; anything unusual stays unknown |
| `src/continuum/coding/transcript.py` | Reads Claude Code, Codex, Gemini and generic transcripts by structure; finds abandoned branches |
| `src/continuum/coding/brief.py` | Builds the brief and renders it. Agent text is flattened so it cannot fake a section |
| `src/continuum/coding/memory.py` | Finds requirements, changes of mind and answers in the whole chat, within a budget |
| `src/continuum/coding/segments.py` | Recognises pasted traces, diffs, logs, JSON, tables and code, and summarises them by type |
| `src/continuum/coding/worklog.py` | "What the previous agent did": commands, failures still open, files, subagents |
| `src/continuum/coding/digest.py` | Session digest without a model: quotes the most specific lines, with sources |
| `src/continuum/coding/semantic.py` | Groups the digest by topic with embeddings |
| `src/continuum/coding/embed.py` | Embedding models and their download |
| `src/continuum/coding/working_memory.py` | Optional model-written memory: providers, retries, fallbacks, answer validation, background update |
| `src/continuum/coding/media.py` | Finds, measures and labels images and documents |
| `src/continuum/coding/runner.py` | Runs a registered check: no shell, timeout, kills the process tree, hides `CONTINUUM_*` variables |
| `src/continuum/coding/access.py` | Operator commands for several people on one database |
| `src/continuum/coding/connect.py` | User-level wiring of twenty apps, and its exact removal |
| `src/continuum/coding/opencode_plugin.js` | The plugin for OpenCode and Kilo Code that `connect` installs |
| `src/continuum/coding/claude_plugin.js` | The Claude Code plugin that gives a new model the state instead of the history |
| `src/continuum/coding/skills.py` | Finds the skills of every app, for the tool `use_skill` |
| `src/continuum/coding/install.py` | Project setup and teardown; the hook definitions `connect` reuses |
| `src/continuum/coding/agent_rules.md` | The rules text that setup installs; identical to `integrations/AGENT_RULES.md` (tested) |

### 12.6 `config`

| File | Understanding |
|---|---|
| `config/models.yaml` | Models `A`, `B`, `C`: placeholders that are refused until filled |
| `config/tasks/inventory_upload_v1.yaml` | Normalise a CSV and upload it |
| `config/tasks/csv_dedupe_report.yaml`, `config/tasks/csv_normalize_categories.yaml`, `config/tasks/csv_upload_two_copies.yaml`, `config/tasks/csv_validate_columns.yaml` | CSV family |
| `config/tasks/db_avoid_forbidden.yaml`, `config/tasks/db_duplicate_proposal.yaml`, `config/tasks/db_partial_batch.yaml`, `config/tasks/db_update_report.yaml`, `config/tasks/db_update_selected.yaml` | Database family |
| `config/tasks/notify_exclusions.yaml`, `config/tasks/notify_opaque.yaml`, `config/tasks/notify_welcome.yaml`, `config/tasks/notify_with_approval.yaml`, `config/tasks/upload_and_notify.yaml` | Message family |
| `config/tasks/demo_ack_loss_recovery.yaml`, `config/tasks/demo_opaque_needs_human.yaml` | The two demos (§5.2) |

All 17 use `continuum_lab.registry:lab_task` with fake models, so they run locally and cost nothing.

### 12.7 `eval/continuum_lab`: the test laboratory

| File | Understanding |
|---|---|
| `eval/continuum_lab/__init__.py` | Package marker |
| `eval/continuum_lab/runner.py` | `continuum-lab run`: a matrix of task × fault × service mode × seed for B0 (baseline) and C1 (Continuum); writes results and a report |
| `eval/continuum_lab/harness.py` | Builds runtimes, fake routers and mock environments |
| `eval/continuum_lab/registry.py` | The `lab_task` factory used by `config/tasks` |
| `eval/continuum_lab/baseline.py` | B0: a plain tool loop with transcript handoff and no ledger |
| `eval/continuum_lab/fault_injection.py` | Crash rules on the named boundaries |
| `eval/continuum_lab/metrics.py` | Confidence intervals and paired comparison |
| `eval/continuum_lab/report.py` | Markdown report |
| `eval/continuum_lab/memory_bench.py` | Plants facts in long chats and measures what reaches the brief |
| `eval/continuum_lab/recall_bench.py` | Runs the real search on the public LongMemEval questions |
| `eval/continuum_lab/digest_bench.py` | Measures which kinds of facts the digest keeps |
| `eval/continuum_lab/mock_services/__init__.py`, `eval/continuum_lab/mock_services/base.py` | File-backed services with scripted faults (lost ack, late commit, read lag) and a ground-truth log |
| `eval/continuum_lab/mock_services/object_store.py`, `eval/continuum_lab/mock_services/database.py`, `eval/continuum_lab/mock_services/messages.py` | The three mock services |
| `eval/continuum_lab/tasks/__init__.py`, `eval/continuum_lab/tasks/catalog.py` | The 15 tasks |
| `eval/continuum_lab/tasks/definition.py` | Task definition and independent scoring against ground truth |
| `eval/continuum_lab/tasks/policy.py` | The deterministic "agent" that reads the packet and proposes the next step |

### 12.8 `eval/compression_test` and `eval/handoff_trials`

| File | Understanding |
|---|---|
| `eval/compression_test/run_eval.py`, `eval/compression_test/qa.json`, `eval/compression_test/RESULTS.md`, `eval/compression_test/.gitignore` | Asks known-answer questions about one long real session to compare kinds of memory; private data is ignored by git |
| `eval/handoff_trials/README.md` | How to run the trials with real models |
| `eval/handoff_trials/export_feature/setup.sh`, `eval/handoff_trials/export_feature/trial_fixture.py` | Prepare a project copy for the first trials; abort if hidden requirements leak into it |
| `eval/handoff_trials/export_feature/prompt_A.md`, `eval/handoff_trials/export_feature/prompt_B_baseline.md`, `eval/handoff_trials/export_feature/prompt_B_continuum.md` | Prompts for the first model and for the second, without and with Continuum |
| `eval/handoff_trials/export_feature/judge.sh`, `eval/handoff_trials/export_feature/accept_e1_function.py`, `eval/handoff_trials/export_feature/accept_e2_cli.py`, `eval/handoff_trials/export_feature/judge_chat_requirements.py` | Hidden acceptance tests |
| `eval/handoff_trials/long_chat/conversation.txt`, `eval/handoff_trials/long_chat/run_a.sh`, `eval/handoff_trials/long_chat/replay_capture.py`, `eval/handoff_trials/long_chat/judge_taskr.py` | Trial 5: a 30-message chat, replayed and judged |
| `eval/handoff_trials/debug_handoff/conversation.txt`, `eval/handoff_trials/debug_handoff/fixture.py`, `eval/handoff_trials/debug_handoff/run.sh`, `eval/handoff_trials/debug_handoff/judge.py` | Trial 6: handing over a half-finished bug hunt |
| `eval/handoff_trials/capture_fidelity/run.sh`, `eval/handoff_trials/capture_fidelity/handoff.sh`, `eval/handoff_trials/capture_fidelity/check.py`, `eval/handoff_trials/capture_fidelity/tickets_mcp.py`, `eval/handoff_trials/capture_fidelity/prompt.md`, `eval/handoff_trials/capture_fidelity/prompt_b.md` | Trial 7: compares the journal with the app's own transcript, call by call |

### 12.9 `integrations`

| File | Understanding |
|---|---|
| `integrations/README.md` | Setup for each app and for cloud containers |
| `integrations/AGENT_RULES.md` | The protocol agents follow; published copy of the packaged rules |
| `integrations/claude-code/.claude-plugin/plugin.json` | Plugin metadata; its version must match the package |
| `integrations/claude-code/.mcp.json`, `integrations/claude-code/project.mcp.json` | MCP server for the plugin and for a project |
| `integrations/claude-code/hooks/hooks.json` | The Claude Code events sent to `continuum hook claude-code` |
| `integrations/claude-code/commands/handoff.md`, `integrations/claude-code/commands/resume.md` | `/continuum:handoff` and `/continuum:resume` |
| `integrations/claude-code/skills/continuum/SKILL.md` | Teaches Claude Code the protocol |
| `integrations/cloud/setup.sh` | Installs Continuum in a cloud container; reminds you to use a hosted database |

### 12.10 `standalone-skills`

| File | Understanding |
|---|---|
| `standalone-skills/README.md`, `standalone-skills/ruff.toml` | Purpose, and lint settings for Python 3.9 |
| `standalone-skills/agent-continuity/SKILL.md`, `standalone-skills/agent-continuity/LISTING.md` | The skill and its store description |
| `standalone-skills/agent-continuity/scripts/continuity.py` | One standard-library script with its own `.continuity/journal.jsonl`; similar ideas, no database |
| `standalone-skills/agent-continuity/tests/test_continuity.py` | Its tests; not collected by a plain `pytest` |

### 12.11 `.github`

| File | Understanding |
|---|---|
| `.github/workflows/ci.yml` | Lint, types, all test layers and the lab smoke run on Linux, plus portability on Windows and macOS. **Manual start only** |
| `.github/workflows/dependency-review.yml` | Checks dependency changes on pull requests to `main` |
| `.github/workflows/release.yml` | On a `v*` tag: build, test the wheel, publish to a private GitHub release. Never to PyPI |

### 12.12 `docs`

| File | Understanding |
|---|---|
| `docs/00-README.md` | Index, vocabulary, which document wins |
| `docs/01-PRD.md` | Problem, scope, requirements R1–R20 and U1–U9 |
| `docs/02-ARCHITECTURE-AND-FLOWS.md` | Normative architecture |
| `docs/03-STATE-SCHEMA.md` | State, table definitions, invariants I1–I8 |
| `docs/04-EVENT-LOG-AND-LEDGER.md` | Normative rules for side effects and retries |
| `docs/05-MODEL-ADAPTERS.md` | Model contract, packet, handoff policy |
| `docs/06-DEV-WORKFLOW.md` | How to develop, and required test layers |
| `docs/07-EVAL-PLAN.md` | Hypotheses, faults, metrics |
| `docs/MEMORY-ALGORITHM.md`, `docs/MEMORY-QUALITY.md` | How part B remembers, and how well |
| `docs/CODING-AGENTS.md`, `docs/CODING-HANDOFF.md`, `docs/MODEL-SWITCHING.md`, `docs/OPERATIONS.md`, `docs/UPGRADING.md` | User guides |
| `docs/CONTINUE-A-CHAT.md` | Continue a chat in another AI app: where the option is, what comes along, privacy, limits |
| `docs/APP.md` | The app: how work runs, guarantees, limits |
| `docs/HANDOFF-TRIALS.md`, `docs/VERIFICATION.md`, `docs/lab-reports/2026-10-13-safety-fake-adapter.md` | Results |
| `docs/DECISIONS.md`, `docs/CHANGELOG.md`, `docs/PROJECT-JOURNAL.md`, `docs/REVIEW-CHANGES.md` | Reasons (D-numbers) and history |
| `docs/decision.md` | Append-only log for agents working on this repository; not the same file as `docs/DECISIONS.md` |

### 12.13 `tests`

| File | What it proves |
|---|---|
| `tests/__init__.py`, `tests/unit/__init__.py`, `tests/integration/__init__.py`, `tests/contract/__init__.py`, `tests/chaos/__init__.py`, `tests/property/__init__.py`, `tests/nonfunctional/__init__.py` | Package markers |
| `tests/conftest.py` | A fresh schema per test, fake clock, lab factory; memory models off |
| `tests/traceability.yaml` | Requirement → tests; checked by `tests/unit/test_traceability.py` |
| `tests/fixtures/schema_v4_continuum_0_9.sql` | The old 0.9 schema, for upgrade tests |
| `tests/fixtures/chatbots/page.html`, `tests/fixtures/chatbots/claude.json`, `tests/fixtures/chatbots/chatgpt.json`, `tests/fixtures/chatbots/check.cjs` | Stand-ins for claude.ai and chatgpt.com with a chat each, and the script that uses the extension on them |
| **Unit** | |
| `tests/unit/test_chats.py` | Every source read completely; merging with the page; shortening; privacy; the browser link |
| `tests/unit/test_activity.py` | Every app's hook format, command classification, snapshots, locks, push parsing |
| `tests/unit/test_canonical.py`, `tests/unit/test_evidence.py`, `tests/unit/test_ledger.py`, `tests/unit/test_state.py`, `tests/unit/test_manifest.py` | Encoding, containment, transitions, spec and manifest rules |
| `tests/unit/test_packet.py`, `tests/unit/test_models.py` | Packet determinism and reduction; adapter normalisation, cost |
| `tests/unit/test_memory.py`, `tests/unit/test_segments.py`, `tests/unit/test_digest.py`, `tests/unit/test_embed.py` | Memory selection, paste recognition, digest and topics |
| `tests/unit/test_redaction_speed.py` | Removing secrets stays fast on very long strings |
| `tests/unit/test_transcript.py`, `tests/unit/test_redaction.py`, `tests/unit/test_repo_observer.py`, `tests/unit/test_push_reconcile.py` | Transcripts, secrets, fingerprints, push proof |
| `tests/unit/test_model_change.py` | The state of a chat, its limits, and both plugins against stand-ins for the apps |
| `tests/unit/test_agent_chats.py` | The chats and tools of eight more agents; skills from every app |
| `tests/unit/test_connect.py` | Connecting and disconnecting every app, broken files, duplicates, the OpenCode plugin |
| `tests/unit/test_install.py`, `tests/unit/test_integrations.py` | Setup and teardown; shipped configurations; `INSTALL.md` commands exist |
| `tests/unit/test_docs_sync.py`, `tests/unit/test_license.py`, `tests/unit/test_traceability.py` | Schema copy in docs, licence headers, one version everywhere, requirement coverage |
| **Integration: runtime** | |
| `tests/integration/test_smoke.py`, `tests/integration/test_catalog_clean.py` | The happy path, and all catalogue tasks without faults |
| `tests/integration/test_database_choice.py` | The private database: created, restarted, shared, never swapped |
| `tests/integration/test_store.py`, `tests/integration/test_schema.py`, `tests/integration/test_leases.py` | Atomicity, fencing, database constraints, ownership |
| `tests/integration/test_gateway.py`, `tests/integration/test_reconciliation.py`, `tests/integration/test_settle_safety.py` | Dedupe and conflicts; lost results; safe authorized retries |
| `tests/integration/test_recovery.py`, `tests/integration/test_drift.py`, `tests/integration/test_handoff.py`, `tests/integration/test_budgets.py` | Resume, invalidation, model switch, limits |
| `tests/integration/test_replay.py`, `tests/integration/test_observability.py` | Inspection has no side effects; traces carry no payloads |
| `tests/integration/test_interfaces.py`, `tests/integration/test_mcp_stdio.py`, `tests/integration/test_portability.py` | SDK, HTTP, CLI; the real MCP process; pipes and launch folders |
| `tests/integration/test_lab.py` | The lab's own safety results |
| `tests/integration/test_core_hardening.py`, `tests/integration/test_pass2_hardening.py` | Regressions from two audits |
| **Integration: coding** | |
| `tests/integration/test_coding.py`, `tests/integration/test_coding_hardening.py`, `tests/integration/test_brief_quality.py` | Sessions and proof of done; audit regressions; useful, bounded briefs |
| `tests/integration/test_scenarios.py`, `tests/integration/test_capture_review.py`, `tests/integration/test_lossless_memory.py` | App switches, outages, abrupt ends; capture defects; nothing cut away |
| `tests/integration/test_working_memory.py` | Model memory with fake and local servers; no model call without opting in |
| `tests/integration/test_isolation.py`, `tests/integration/test_privacy.py`, `tests/integration/test_upgrade.py` | People separated; erasure; old databases upgrade |
| `tests/integration/test_recall.py` | Search in plain words across sessions; reminders: given, silent, once, per app |
| `tests/integration/test_browser_extension.py` | The real extension in Chromium, both directions; chats from the journal; no database |
| **Integration: app** | |
| `tests/integration/test_app.py` | Limits, crashes, lost results, schedules, cancelling, access; with stand-in agents as real processes |
| **Other layers** | |
| `tests/contract/provider_rules.py`, `tests/contract/test_adapter_contract.py`, `tests/contract/test_model_switching.py` | Requests obey OpenAI and Anthropic rules, also across vendor switches |
| `tests/contract/test_live_providers.py` | Real providers; skipped unless `CONTINUUM_LIVE=1` |
| `tests/chaos/test_crash_boundaries.py`, `tests/chaos/test_heartbeat.py`, `tests/chaos/test_processes.py` | A crash at every boundary, long calls, real killed and racing processes |
| `tests/property/test_ledger_state_machine.py` | Random sequences never break the ledger rules |
| `tests/nonfunctional/test_nonfunctional.py` | No locks during calls, secrets, determinism, parallel runs, speed, memory quality |

---

## 13. Where each invariant is enforced

| AGENTS.md invariant | Enforced in |
|---|---|
| 1. Runtime-owned state | `verification.py`; no MCP tool for human decisions |
| 2. One dispatch path | `app/worker.py` for the app; `gateway.py`; verifiers and the reconciler are limited to read tools |
| 3. Atomic persistence | `Store.run_tx`, `RunTx.append`, triggers in `schema.sql` |
| 4. One intent, one action | `ledger.operation_key`; `UNIQUE(run_id, operation_key)`; argument digest |
| 5. No blind retries | `reconciliation.py`; same-key deadline in `gateway.py`; `coding/reconcile.py` |
| 6. Lease fencing | `leases.py`; fence check in every transaction and before dispatch |
| 7. Evidence-based progress | `verification.py`, `evidence.input_fingerprint`; for coding, `CodingContinuity.complete_task` |
| 8. Safe handoff | Unresolved gate in `gateway.py`; `_settle_effects`; deny list in `hooks.py` |
| 9. No silent degradation | `handoff.PacketBuilder`, `CapabilityProfile.check_deployable` |
| 10. No live replay | `replay.py` and `Runtime.inspect` only read |

---

## 14. Testing, CI and release

| Layer | Command |
|---|---|
| Lint and types | `make lint`, `make type` |
| Unit; integration + contract | `make unit`, `make integration` |
| Chaos, property, nonfunctional | `make chaos`, `make property`, `make nonfunctional` |
| Everything | `make check` |
| Fault matrix | `make lab-smoke`, `make lab-safety` |
| Standalone skill | `pytest standalone-skills/agent-continuity/tests` |

**Result when this document was written** (Python 3.12, PostgreSQL 16, Linux): `ruff` and `mypy` clean;
700 tests passed, including the standalone skill's, and 5 were skipped (the live-provider tests).

CI does not run on pushes. Start it under **Actions → CI → Run workflow**. A release is made by pushing a
tag that matches the version in `pyproject.toml`.

---

## 15. Things that are out of date or surprising

Earlier findings (old version numbers, a wrong tool count, a tracked `.coverage`) were fixed in 1.0.0rc6.

| Where | Observation |
|---|---|
| `docs/DECISIONS.md` / `docs/decision.md` | Two different files with nearly the same name |
| CI | Manual only, so a green pull request does not mean the tests ran |

---

## 16. Where to look when changing something

| Change | Start with | Also update |
|---|---|---|
| A new task | `config/tasks/`, a factory like `eval/continuum_lab/registry.py` | tests |
| A new tool | `src/continuum/tools/trusted/`, `src/continuum/tools/manifest.py` | its real retry contract, a verifier |
| A new runtime event | `events.py`, `projections.py` | `docs/03-STATE-SCHEMA.md`, `docs/04-EVENT-LOG-AND-LEDGER.md`, changelog |
| The database | `schema.sql`, `Store.SCHEMA_VERSION` | the copy in `docs/03-STATE-SCHEMA.md` |
| Support for another coding app | `activity.py`, `hooks.py`, `install.py` | `integrations/`, `tests/unit/test_activity.py` |
| What the brief shows | `brief.py`, `memory.py`, `worklog.py`, `digest.py` | `docs/MEMORY-ALGORITHM.md`, brief quality tests |
| The agent rules | `integrations/AGENT_RULES.md` **and** `src/continuum/coding/agent_rules.md` | they must stay identical |
| How a web page or app shows its chats changed | `src/continuum/chats/extension/page.js` (`SITES`), `src/continuum/chats/web.py`, `src/continuum/chats/local.py` | `tests/fixtures/chatbots`, `docs/CONTINUE-A-CHAT.md` |
| The app | `src/continuum/app/worker.py`, `src/continuum/app/jobs.py` | `docs/APP.md`, `tests/integration/test_app.py` |
| Another AI app that can do work | `src/continuum/app/engines.py` | `docs/APP.md` |
| The version | `pyproject.toml`, `src/continuum/__init__.py`, `plugin.json` | `docs/CHANGELOG.md` |

Read [AGENTS.md](AGENTS.md) first: ledger, state and recovery changes need a failing test before the fix.

---

_Continuum is proprietary and confidential. © 2026 the Continuum copyright holder. All rights reserved. See [LICENSE](LICENSE)._
