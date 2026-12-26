# Implementation decisions

Each entry: context, decision, consequences. Contract-level changes are also in `CHANGELOG.md`.

## D-001 — PostgreSQL replaces SQLite as the v1 durable backend

**Context.** The v0.2 spec froze SQLite for v1. The project owner directed PostgreSQL instead, with every other technology and behaviour unchanged.

**Decision.** PostgreSQL 14+ (tested on 16) via psycopg 3. The deployment model stays local and single-host: one database, controllers on one machine, loopback-only HTTP. Mapping of the SQLite mechanisms:

| Spec rule (SQLite) | PostgreSQL implementation |
|---|---|
| `BEGIN IMMEDIATE` serialises seq assignment | `SELECT last_event_seq FROM runs ... FOR NO KEY UPDATE` inside the append transaction |
| `busy_timeout = 5000` | session `lock_timeout = 5000` |
| `journal_mode = WAL` | PostgreSQL WAL (built in) |
| `unixepoch('now')` lease time | `extract(epoch from clock_timestamp())` |
| canonical JSON in `TEXT` | `JSONB` |
| money as decimal text | `NUMERIC(20,10)` |
| ISO timestamps in `TEXT` | `TIMESTAMPTZ` |
| immutable events (by convention) | `BEFORE UPDATE OR DELETE` trigger raises |

The fence check share-locks the lease row (`FOR SHARE`) inside the append transaction, so a takeover cannot interleave with a fenced append. `FOR NO KEY UPDATE` is used rather than `FOR UPDATE` so it does not conflict with the `KEY SHARE` lock that the `run_leases` foreign key takes.

**Consequences.** All docs were amended (spec 0.3). Tests isolate each case in its own schema (`search_path`). Multi-host deployment stays out of scope: the lease still cannot recall external in-flight requests.

## D-002 — Dependencies: `psycopg[binary]` and `psycopg-pool`

psycopg 3 is the maintained PostgreSQL driver with server-side parameter binding and typed JSONB/`NUMERIC` adaptation. `psycopg-pool` avoids reconnecting on every short transaction. No ORM: the DDL is canonical and `projections.py` is the only place that maps events to rows.

## D-003 — One projection function for live appends and rebuilds

`core/projections.py` turns `(event, occurred_at, seq)` into row changes. `Store` applies them in SQL inside the event transaction, and rebuild/inspect applies them to an in-memory `ProjectionState`. Because one function serves both, I2 (rebuild equivalence) cannot drift, and `projection_diff()` compares durable rows against a replay.

## D-004 — Write actions are scoped to the focus milestone

The operation key for milestone-scoped tools uses the current **focus milestone**: the first milestone, in spec order, whose dependencies are all verified (docs/02 §5.6). This is deterministic from durable state, so the same proposal after a crash or handoff yields the same key. The model cannot choose the milestone.

## D-005 — Immutable bound arguments

`TrustedTool.bind()` turns a proposal into immutable execution arguments, for example by adding `content_sha256` for `store.put` or `fields_sha256` for `db.update`. `args_sha256` is computed over the bound arguments, so "same path, different bytes" becomes an `intent_conflict`. If arguments change under redaction (they contain secret material), the gateway rejects them, because persisted arguments must be enough to re-execute the action.

## D-006 — Reads

Every read is its own action (`read:<action_id>`) and is never deduplicated. A read's ambiguous failure is recorded as `failed_clean`, since a read cannot commit an effect. An interrupted read found `unknown` at recovery moves to `authorized` with `read_only_no_effect` evidence.

## D-007 — Verifiers are configured instances

A `verifier_id` names a parameterised verifier instance registered by the task definition, such as `CsvNormalized(source, output, …)`. The spec pins `verifier_version`, and run creation rejects a version mismatch. On every resume and before completion, verifiers re-run. A failed check, or a fingerprint that no longer matches, invalidates the milestone and all its descendants.

## D-008 — Settling effects on resume, before any new write

On resume the runtime does three things, in order:

1. It dispatches `authorized` writes that came from an explicit decision: a retry after earlier attempts (human `retry_at_risk`, or race-safe absence) or a human approval.
2. It reconciles `unknown` actions.
3. If anything remains unresolved, it stops in `awaiting_reconciliation`.

An idempotent same-key retry whose outcome is ambiguous a second time escalates to `needs_human`.

## D-009 — Human decisions share one endpoint

`resolve_action` accepts `confirmed` (requires an `evidence_ref`), `abort`, and `retry_at_risk` for unresolved effects, and `approve`/`reject` for approval-gated actions. `abort` skips the action and fails the run with `human_abort`. A human-confirmed effect still needs its milestone verifier to pass.

## D-010 — Local file tools are idempotent writes

`csv.normalize` and `report.write` are `write` tools with idempotency `supported` and no retention limit, because their output is a deterministic atomic write within the workspace. Interrupted local writes are retried as the same action with the same key.

## D-011 — Continuum Lab package layout

`eval/` holds the importable package `continuum_lab` (`eval/continuum_lab/...`), because `eval` would shadow the builtin's name in tracebacks and tooling. The mock services persist state in a lock-guarded JSON file, so ground truth survives real process kills.

## D-012 — Baseline (B0) choices

B0 runs the same plan-following fake agent, tools, permission checks, budgets and scorer as C1. Its differences:

- It sends no idempotency keys, because a plain loop has no stable action identity.
- It is allowed to "check before repeating" a write whose outcome was an error or missing.
- After a crash it hands off to the next model with its persisted transcript.
- It auto-approves approval-gated writes through a scripted operator, counted as a human escalation.

The report discloses these differences.

## D-013 — MCP SDK 2.x

The local stdio facade uses `mcp>=2` (`MCPServer`; `FastMCP` was renamed in 2.0). It exposes only `run_task` and `get_status` for pre-registered tasks. The facade logic (`McpFacade`) does not depend on the transport, so it can be tested without stdio.

## D-014 — Explicit stop when drift needs remediation

**Context.** Before this change, a drifted milestone whose writes were already confirmed could never be redone, because its operation keys deduplicate. The run then looped through model handoffs until it failed with `models_exhausted`, wasting model calls and hiding the cause.

**Decision.** After drift re-verification, on resume and before completion, the runtime checks every invalidated milestone, including descendants. If any of them has a confirmed write action, it records `RunFailed(drift_requires_remediation)` immediately. Milestones without confirmed writes are simply redone. This follows docs/03 §5: "stop and require a distinct task/spec version or human-approved remediation".

## D-015 — Background lease heartbeat

`LeaseKeeper` renews the lease on a daemon thread while a controller runs. The SDK sets the interval to TTL/3. The keeper calls the same fenced `renew` as the main loop, so it can only extend the same `(owner, epoch)` and never take a lease over. If a renewal fails, the keeper stops, and the existing pre-dispatch and fenced-write checks halt the controller. Tests and the lab leave it disabled (`heartbeat_interval_seconds=None`), because they move lease time with a fake clock.

## D-016 — Tracing contains identifiers, never payloads

The JSON trace logger (`continuum.trace`) records only IDs, event types, tool names, statuses, attempt numbers and durations. Arguments, results and model text stay in the event log and in redacted blobs. This keeps logs safe to ship anywhere. The full diagnostic data is still available through read-only `inspect` (timeline) and `trace` (JSON lines with blobs inlined).

## D-017 — The registered task id is the run's identity

Several registry entries can reuse one task definition, for example the demo tasks. The registry stamps the registered id onto the spec's `task_id`, so `resume`, `status` and `resolve` find the same binding, with the same tool and mock-service state, that started the run.

## D-018 — Lab reports "clean completion"

Verified completion counts a run as successful when its final state is correct. A baseline run that uploaded twice can still meet that bar. The lab now also reports **clean completion**: verified completion with zero committed duplicates and zero effects on unintended targets. It is shown next to verified completion and also as a paired difference. Neither metric replaces the other.

## D-019 — The runtime is split into single-responsibility components

`runtime.py` had grown to 960 lines mixing lifecycle, model sessions, verification and budgets. It is now a controller (560 lines) that composes `RunJournal` (fenced appends), `BudgetGuard`, `MilestoneVerification` and `ModelSessions`, alongside the existing gateway and reconciler. Each invariant now has one owner:

- the gateway dispatches
- verification confers progress
- the journal fences writes
- sessions own model I/O

The refactor ran against the unchanged test suite before any new behaviour was added.

## D-020 — Capability-aware model handoff with provenance

Fallback order respects the operator's `model_policy`, adjusted for the failure:

- After `context_overflow`, models with a larger context window go first.
- Non-deployable profiles are skipped explicitly and traced.
- Models whose context cannot hold the packet are also skipped explicitly and traced.

The packet carries `handoff = {reason, handoff_count, from_model_id}`. This is runtime fact, not narrative, so the new model knows it is continuing someone else's run. Packet sizing uses the provider's tokenizer when available.

## D-021 — Estimated cost from the pricing snapshot

When a provider reports token counts but no cost, cost is computed from the profile's `price` snapshot and marked `estimated`. Unknown tokens or a missing price keep the cost unknown (`has_unpriced_usage`), never zero (docs/01 §5).

## D-022 — MCP plugin surface for coding agents; human decisions excluded

**Context.** Continuum should plug into any coding agent. MCP is the common protocol.

**Decision.** The local stdio server exposes eight tools:

- delegation: `list_tasks`, `run_task`, `resume_run` (optionally on another model) and `cancel_run`
- read-only inspection: `get_status`, `inspect_run`, `pending_decisions` and `list_runs`

**Approving, confirming, `retry_at_risk` and `abort` are deliberately not tools.** A model acting through MCP would otherwise approve its own side effects, which breaks the core invariant that only humans resolve uncertain or gated effects. `pending_decisions` returns the exact `continuum resolve` command for the user to run.

Ready-made client configs ship in `integrations/`: a Claude Code plugin with a skill and a marketplace entry, plus configs for Cursor, VS Code, Codex and Claude Desktop. The server is still pre-registered-tasks-only. Remote MCP discovery and native IDE extensions stay out of scope. The spec moves to 0.4.

## D-023 — Provider-safe tool names, and testing against provider rules

**Context.** While checking model switching, a defect surfaced. The LiteLLM adapter sent tool names like `store.put` unchanged, but OpenAI and Anthropic reject any function name outside `^[a-zA-Z0-9_-]{1,64}$`. Every live run would have failed with an HTTP 400. Fake models could not catch this because they do not enforce provider rules.

**Decision.**

- `ToolNames` maps names bijectively (`store.put` ↔ `store_put`), refuses collisions, and maps proposals back before the gateway sees them.
- Generated tool-call ids are paired with their results.
- `drop_params=True` lets LiteLLM translate parameters per model family.
- Switching tests run the real adapter against emulators that enforce OpenAI's and Anthropic's request rules.

## D-024 — Switching to new model versions without code changes

`ModelRouter` accepts an optional resolver. Any `provider/model-id` that is not configured, for example `anthropic/claude-opus-5-5`, resolves on demand. `config/models.yaml` entries may also use `profile: auto`.

Either way, the profile comes from LiteLLM's model registry. It is accepted only when the registry reports a context window, an output limit and native tool calling. A zero registry price is treated as unknown. Every profile is snapshotted in `ModelSessionStarted`, so each session's model and limits stay auditable.

Bare names without a provider prefix are refused, so a typo cannot silently route somewhere else.

## D-025 — Schema v2: invariants enforced by PostgreSQL

The database now rejects states that would violate core invariants, independently of application code:

- valid status enums (kept equal to the Python enums by a test)
- a verified milestone always has its fingerprint, evidence and timestamp (I3)
- a confirmed action always has an outcome
- an attempt is finished exactly when it is no longer `started`
- a terminal run always has `finished_at`
- digests and hashes are well formed
- usage counters are non-negative
- `TRUNCATE` on `events` is blocked

New indexes cover sessions and artifacts by run, artifacts by action, and unfinished attempts. A `schema_meta` row records the version. Constraints are added through an idempotent helper, so `db-init` upgrades existing databases in place.

The full suite, including chaos, ran with zero violations. That is evidence the runtime never writes an invalid state.

## D-026 — Verification is traceable and multi-layered

`tests/traceability.yaml` maps every requirement to its tests:

- R1–R12, U1–U7 and I1–I8
- the non-functional requirements NF1–NF9
- the safety gates G1–G6

A unit test enforces the mapping. Two layers were added:

- property-based stateful tests (Hypothesis) over the ledger, gateway, recovery and human decisions
- non-functional tests: no DB lock across I/O, end-to-end secret hygiene, reproducibility, parallel processes, performance baselines

CI runs every layer. See `docs/VERIFICATION.md`.

## D-027 — Lease time is fractional

`extract(epoch from clock_timestamp())::bigint` rounds to the nearest second, so a lease acquired at `x.4 s` read as expired at `x.5 s`. Every lease was up to a second shorter than its TTL, and a 1 s TTL could last about 0.1 s.

Lease expiry and DB time are now `DOUBLE PRECISION` seconds with no rounding. Existing databases are altered idempotently by `db-init`.

The defect surfaced as an intermittent chaos-test failure under load. It was reproduced deterministically by acquiring at the worst-case sub-second offset (`test_lease_ttl_is_not_shortened_by_rounding`), and only then fixed.

## D-028 — Coding-session continuity is a separate journal, judged by observation

**Context.** Users switch models in the middle of coding: Opus 4.8 → 5.5 in Claude Code, GPT-5.6 → 6.1 in Codex, or into a new chat. Runs (task specs, milestones, the ledger) model work that Continuum drives. A coding agent drives itself and edits files directly, so a run doesn't fit.

**Decision.**
- Add `coding_sessions`/`coding_events`/`coding_checks` (schema v3), separate from runs. The journal is append-only and immutable, with a gapless per-session `seq` under the session row lock.
- Continuum **observes** the repository itself (git HEAD + `diff HEAD --binary` + untracked non-ignored files, or file hashes outside git). It never trusts an agent's description of the code.
- A task is verified only by checks that are *valid now*: passed, on the current fingerprint, with an unchanged definition digest. Otherwise completion is refused with the reason. A task without checks can be marked done but stays unverified.
- The resume brief separates `verified_facts` from `agent_notes` (claims). This mirrors invariant 8: unverified model claims are not carried over as facts.
- Interpreter caches (`__pycache__`, `.pyc`) are excluded from the fingerprint. Running tests must not invalidate the evidence it produced (regression test).

**Alternatives rejected.** Storing chat transcripts (not authoritative, vendor-specific and large). Trusting agent-reported test results (a model cannot verify its own progress). Copying code into the database (git already holds it).

## D-029 — Checks are human-registered commands; agents can only run them

**Context.** Verification needs to run something (tests, a linter, a build). AGENTS.md excludes an arbitrary code runner, and a model must not define its own bar for "done".

**Decision.**
- Checks are registered only by a person through the CLI (`continuum coding checks add REPO NAME --actor X -- argv…`), stored with who and when. There is **no** MCP tool to register or change one.
- Agents can only run a check by name. It runs as an argv list (no shell), in the repository root, under a timeout (1–3600 s). Output is redacted, kept as a tail, and digested.
- No model supplies a command, so this is not an arbitrary code runner. It executes the commands a human would otherwise run by hand.
- The verification evidence records the definition digest. Changing a definition invalidates every task it verified, and the brief flags checks (re)registered during the session.

**Limitation (accepted).** An agent with shell access can impersonate the human CLI, and Continuum cannot authenticate a local user. The design is tamper-**evident** rather than tamper-proof: the who, the when, the flag and the invalidation. Teams that need more should keep checks under code review (for example, mirror them in CI) and review the flags.

## D-030 — Automatic schema migration on start; CLI argv after `--`

- `ensure_schema()` compares `schema_meta.version` with the code's version and migrates only when they differ (or on a fresh database). The CLI (except `db-init`/`doctor`) and the MCP server call it, so upgrading Continuum never leaves an agent facing a missing table.
- `continuum coding checks add … -- cmd args` splits raw argv at `--` before argparse. argparse `REMAINDER` swallowed options such as `--actor` when they appeared after the positionals.

## D-031 — Coding fingerprints fail closed; claims never render as facts

**Context.** A full audit of v0.6.0 found paths where evidence could look valid without being valid: a failed `git` call hashed as empty, diff drivers rewriting the hashed bytes, staged changes ignored before the first commit, and agent text rendered among the facts.

**Decision.**
- Observation **fails closed**. Any required git call that fails raises `observation_failed`, and nothing is hashed from partial data.
- Diffs are raw (`--no-ext-diff --no-textconv --no-color`), so repository config cannot change what is fingerprinted.
- Untracked symlinks are hashed as links.
- Only caches are excluded at any depth; build directories are excluded only at the root.
- The brief keeps every agent-written string (goal, titles, notes, checkpoint summaries, agent labels) out of `verified_facts`. In Markdown these strings are flattened to single lines.
- `human:` actor labels are produced only by the human CLI.
- `complete_task` uses optimistic concurrency on the session's `last_seq` and re-observes the code before committing.
- Repository paths are contained (`CONTINUUM_CODING_ROOTS`).
- Schemas never downgrade, and migrations are serialized with an advisory lock.

**Limitation.** The filesystem is not transactional. An edit between the final observation and the commit is possible, but that window is now microseconds rather than the length of a request. The next brief flags the result as `needs_reverification`.

## D-032 — An observation error is not drift; one operation per run per process

**Context.** The core-runtime audit (v0.6.2) found two high-severity issues.

- `recheck_verified` treated a verifier `ERROR` as `FAIL`. A single transient read timeout on resume could therefore invalidate verified work and terminally fail a run as `drift_requires_remediation`.
- The lease is keyed by controller id, which is per process. Concurrent HTTP requests in one `continuum serve` re-entered the same live lease and epoch, so fencing could not separate them. One request's `release` also expired the lease under another.

**Decision.**
- Drift requires evidence. Only `FAIL` or a fingerprint change invalidates. An `ERROR` records `VerifierError` and the run waits in `awaiting_reconciliation`; the next resume re-observes. This keeps invariant 7 (evidence-based progress) and stays conservative: nothing proceeds past the unobservable milestone.
- `Runtime._owned` claims `(dsn, schema, owner_id, run_id)` in a process-wide set for the duration of each lease-holding operation. A concurrent operation gets `already_owned`. The documented same-owner lease renewal semantics of `LeaseManager` are unchanged.
- Loopback HTTP also validates `Host` and `Origin`, to defend against DNS rebinding.

**Residual (documented, not changed).** `_settle_effects` dispatches authorized retries without re-checking for *another* unresolved effect between dispatches. Built-in flows cannot have two authorized writes pending at once (one pending approval at a time, and the gateway blocks new writes while an effect is unresolved), so no failing test can be built today. AGENTS.md forbids changing ledger behavior without one. Revisit this when multi-approval flows exist.

## D-033 — Portable by construction; checks are isolated from Continuum

**Context.** We installed the built wheel into a clean environment and drove `continuum mcp` from an unrelated directory, the way an IDE does, then ran a second full audit. Together they found failures that only appear outside the developer's checkout:
- a Windows pipe encoding
- IDE launch directories
- PEP 668 cloud images
- `.cmd` shims
- POSIX-only locks

The audit also found correctness gaps: NUL bytes, submodules, non-UTF-8 names, cost precision, terminal-run rewrites, process trees, colliding owner ids and active-time accounting.

**Decision.**
- **No working-directory assumptions.** State lives in `~/.continuum`. Config comes from `./config` only when it holds tasks. All text I/O is UTF-8. CLI output is UTF-8.
- **One install path everywhere.** Use `uv tool install` / `pipx` on any OS. The cloud setup script uses `uv tool --python 3.12` and links `continuum` onto PATH.
- **Checks are isolated.** Each check:
  - runs in its own process group, killed as a tree on timeout
  - writes output to a bounded file
  - gets an environment without `CONTINUUM_*`, so code under test cannot reach the journal database (and thereby register checks)
  - has its command resolved like a shell would, but never runs through one
- **Storage accepts anything a model or a tool can emit.** NUL characters are rejected in tool arguments and replaced in agent text and check output. Costs are quantized to the column's precision, so replay equals the durable projection.
- **Identity and terminal states.**
  - Default owner ids carry a per-process nonce.
  - An ended run's outcome is never rewritten.
- **Fingerprints stay fail-closed and complete.** Submodules are fingerprinted recursively, and file names are hashed as bytes.

## D-034 — The handoff brief is a bounded, compact context artifact

**Context.** We measured a 30-note, 15-checkpoint session. The handoff returned about 8.3k tokens, with the same content twice: once as JSON and once as Markdown. The brief grew without bound as the session went on. Each coding operation spent most of its time in 7 git subprocesses.

**Decision.**
- **MCP briefs are compact by default:** Markdown plus the task ids needed to call other tools. `detail="full"` returns the JSON. The CLI's `--json` and the SDK are unchanged (full).
- **The brief keeps the newest items within fixed caps.** Omissions are counted and shown ("N older notes omitted"); the journal remains complete. Bounding is by count and length rather than by a token estimate, so it is deterministic.
- **Commits since the last checkpoint are reported as observed facts.** If the checkpoint commit is no longer an ancestor of HEAD, the field is `None`. This information never affects verification.
- **Fingerprinting takes untracked files from `git status`** (same `.gitignore` semantics as `ls-files --others`). The index is scanned for submodules only when `.gitmodules` exists.

**Considered and rejected.** Batching the `runs.last_event_seq` update once per transaction would save about 14% of statements in a run. Those updates come from the pure projection shared with replay and rebuild (invariant I2), so the saving does not justify touching that path.

## D-035 — Fingerprint the content, not the history; judge Continuum by real handoffs

**Context.** Real Sonnet → Opus handoff trials (`docs/HANDOFF-TRIALS.md`) found three defects that no unit test had caught:
- After every commit, verified work was flagged as changed, because the fingerprint included the commit id.
- The default DSN password `continuum` made redaction rewrite every path and command.
- Bounded notes lost their reasons.

**Decision.**
- **Fingerprint = git tree of the working copy's content.** It is built in a private index copy from tracked files on disk plus the untracked, non-ignored files from `git status`. Committing, staging or amending identical content keeps the fingerprint, and any content change alters it. This costs about 165 ms on a 20k-file repo, instead of about 70 ms. Accuracy over speed, because a false "re-verify" makes the next model redo or re-check finished work, which is the cost Continuum exists to remove.
- **URL passwords are redacted inside URLs.** They are redacted elsewhere only if they look like secrets.
- **The brief keeps fewer, whole notes** rather than many clipped ones.
- **The brief carries a code map** (`verified_facts.session_changes`): files changed since the session's base commit, with +/- lines, git's enclosing-function context and names defined in added lines. It is observed from git, never from model claims, and is capped (40 files, 8 names each). The rules tell the next model to start from it rather than explore the repository. In Trial 3 it cut work tokens by about 20% with the same correct result. It is informational only and never affects verification.
- **The success measure is transfer quality in real model switches.** That means hidden tests, chat-only requirements, redone work, and the tokens spent. Micro-benchmarks are not the measure. Trials are part of evaluating any change to the brief or the fingerprint.

## D-036 — Capture the user's words through app hooks; recognise a repository by its remote

**Context.** A switch of *app* (Claude Code → Codex), an abrupt end (quota, crash, closed window) or a different checkout (laptop → cloud container) broke continuity in three ways:
- What the user said in chat reached the next model only if the previous agent had written it down. Agents often don't, and a cut-off agent can't.
- Sessions were keyed by the exact path. A subdirectory, a re-clone or a container path started an empty session.
- Rules lived in whichever instruction file one app reads.

**Decision.**
- **The user's words are captured by the app, not by a model.** `continuum hook <app>` reads the app's own hook payload (Claude Code hooks, Codex `notify`, any app with a JSON payload) and stores `ChatCaptured` events: every user message, and the newest agent message per capture as the turn's report.
  - Transcripts are parsed by structure (role/content, parts, message events), so new app versions degrade instead of breaking.
  - Harness-injected text is removed. Text is redacted, including well-known token formats, and bounded (16k chars).
  - Messages are deduplicated by a key over source, chat, role and text under the session lock, so hooks can re-import a whole transcript on every turn.
- **Capture never needs the agent's cooperation and never hurts the app.** The first user message starts a session if none is active. Hooks always exit 0, wait at most 3 s for the database and never read a stdin that does not close.
- **The brief puts the user's words first, labelled as requirements, newest wins.** It keeps the first request plus the newest 6, whole up to 2,000 characters. Short replies ("continue") are hidden except the newest. The last agent report is shown as a claim. Computed *Attention* lines name the gaps: no capture, a request newer than the last next step, uncheckpointed code, re-verification, a failing check, a moved session, a changed branch.
- **Repository identity:** the git top level, then the normalized credential-free remote URL **with the same branch**. A session found that way moves to the new checkout (`AgentJoined.repo_root`). Checks registered for the same remote apply. Another branch is reported, never joined.
- **Recall instead of a bigger brief:** `coding_recall` is deterministic keyword search over the whole journal. It is read-only and therefore allowed over MCP.
- **One command sets up a repository** (`continuum coding setup`). It writes the rules into AGENTS.md (CLAUDE.md imports it), Claude Code hooks, and `.mcp.json`. It never edits user-level config.

**Considered and rejected.**
- An LLM summarising chats: extra cost, and it would turn the user's words into a model's claim.
- Embeddings or a vector index for recall: a dependency and a stateful index for little gain over keyword search on one session.
- Capturing every agent message: noise. The final report per turn, plus the code and checks, carries the state.
- Joining by remote alone: two branches of one repository are different work.
- Exposing capture as an MCP tool: a model could then write "the user's words".

## D-037 — Consolidate the whole conversation; recognise what is *not* a requirement

**Context.** The v0.8.0 brief showed the first user message and the newest six. A benchmark of planted facts (`continuum_lab.memory_bench`) showed what that loses. In 40-message chats only 15% of explicit requirements reached the next model, and so did 23% of changes of mind, no answers to the agent's questions and no agent decisions. Pasted logs leaked in. In a real 30-message trial, the requirements for the remaining work had been stated in messages 8–27.

**Decision.**
- **Read every captured message** and keep, within a budget, what is still binding:
  - changes of mind and answered questions first
  - then sentences with strong and weak requirement cues
  - then every other statement
- **Exclusion over inclusion.** Questions, small talk, short replies and pasted output (code blocks, traces, logs, diffs; a pasted block runs until a blank line) are excluded. Recognizing what is *not* a requirement generalizes better than listing every way to phrase one. On a phrasing set written after the last change, recall rose from 47–74% with cue lists alone to 100%.
- **Show the ledger in conversation order with message numbers,** so "the higher number wins" is applicable. Keep the newest occurrence of a repeated sentence.
- **The budget grows with the chat** (4,400 chars + 50 per message beyond 40, capped at 10,000). This is the measured capacity limit: at 160 verbose messages a fixed budget dropped recall to 23–78%.
- **Pair short replies with the question they answer.** Keep choices and caveats from the agent's reports as claims.
- **Label the most recent message as such.** Flag a chat-ending message, because it was addressed to the previous agent. Add a rule not to stall on the previous agent's open questions. Both were found by Haiku misreading the brief.
- **Capture keys count occurrences,** so repeated words are kept, while transcript re-imports stay idempotent.
- **Pin quality with a benchmark test.** Brief changes must keep ≥95% recall and zero noise.

**Considered and rejected.**
- An LLM summariser: cost, and it would turn the user's words into a model's paraphrase (a claim).
- Embedding search for selection: a dependency and an index for a problem that ranking within a budget solves deterministically.
- A larger fixed window of recent messages: it buys recall only for the recent part of the chat, and costs tokens on every handoff.

## D-038 — Keep both sides of the chat, by the transcript's own identities

**Context.** Replaying Trial 5's real transcript showed the journal held 27 of Claude's 47 messages:
- Only each turn's final agent message was kept.
- A catch-up after an outage kept only the last agent message overall.
- Claude Code writes uuid-less request/cache copies of messages, which the parser read again.

**Decision.**
- **Keep every agent text message from transcripts** (tool calls and tool output excluded).
- **Key transcript messages by the transcript's id.** Fall back to the occurrence count for formats without ids.
- **Skip records without an id** when the transcript has ids.
- **Store a transcript copy of a live-captured message as a hidden alias.** Re-imports stay idempotent, and the live message takes the copy's timestamp.
- **Order the chat by transcript timestamps.**

- Size: at most 24,000 characters (about 6k tokens, the size measured). Any overflow is tightened by the model; a last-resort cut trims each section in proportion by whole bullets from its middle, keeping its first and newest bullets, and says so. (The first build cut each section's end and lost the newest facts.)

**Rejected.**
- Matching live and transcript messages by text alone: it loses repeated words, which was the v0.8 bug.
- Re-ordering stored events: the journal is immutable.

## D-039 — Erasure is a human act that leaves a content-free record

**Context.** A client must be able to delete what a session captured (privacy requests, retention policies), but the journal is append-only by trigger (invariant 3), and no model may remove memory.

**Decision.**
- **Schema v5.** The `coding_events` trigger allows DELETE only when the transaction set `continuum.erasure = on`. UPDATE and TRUNCATE are never allowed.
- **`continuum coding forget`** (CLI only, `--yes` required) locks the session, deletes its events and row, and appends a tombstone to the immutable `coding_erasures` table, all in one transaction.
- **The tombstone holds no content:** session id, repository path hash, event count, `human:<actor>`, redacted reason, time.
- **Retention** (`--older-than-days`) erases closed sessions untouched for N days; active ones only on request.

**Rejected.**
- Redacting events in place: it changes history, and a partial redaction is hard to prove complete.
- Disabling the trigger during erasure: it is schema-wide, so a concurrent writer could change history meanwhile.
- An MCP tool: models must not erase memory.

## D-040 — Several people share a database, isolated by PostgreSQL roles and row-level security

**Context.** A client deploys one database for a team. Each person's chat is personal data, and an application-level filter is one bug away from showing it to a colleague.

**Decision.**
- **Identity is the PostgreSQL role.** Each person logs in as their own role; Continuum stores no users or passwords.
- **Ownership column.** `coding_sessions`, `coding_checks` and `coding_erasures` carry `owner_role` (default `current_user`). Events are visible exactly when their session is (policy on the session row), so the immutable event rows needed no change.
- **RLS policies** `owner_role = current_user` for reads and writes. A role cannot insert a row for another role, move its own row to another role, or see that another's row exists.
- **The schema owner is the operator.** RLS does not apply to it, so retention and support work across people. Repository lookups add the same filter explicitly, so the operator's own coding stays separate.
- **Checks are per person** (primary key includes `owner_role`).
- **`continuum admin grant|revoke|reassign|users`**, CLI only, refused (`not_operator`) unless the caller owns the schema.

**Rejected.**
- A `user_id` setting in the client: any client could claim to be anyone.
- A schema per person: migrations, retention and support multiply, and the operator loses one place to administer.
- FORCE RLS on the owner: retention and erasure for everyone would need a second privileged path.

## D-041 — Remember what the agent did, from the app's record of its tool calls (superseded by D-042)

**Context.** The brief carried what the user said and what the agent said, but not what it did. In a debugging handoff the most useful fact is often "the last test run failed", and the files touched outside git (or before a commit) were only in the code map.

**Decision.**
- **Transcripts' tool calls become `ChatCaptured` events with role `action`:** one redacted line ("edit: billing/totals.py", "run: pytest -q", first line only for heredocs), with `failed` taken from the call's recorded result. Same identity rules as messages (transcript ids), so re-imports add nothing.
- **A brief section "What the previous agent did"**, labelled as recorded by the app and not verified: edited files inside the repository (newest first), recent commands with failures marked, files read. Bounded.
- **Attention flags a failure among the agent's last 3 commands** that was not re-run successfully. Older failures are not flagged (on the real Trial 5 transcript they were experiments the agent had moved past).
- **Fixes found by the new two-app benchmark:**
  - A short answer is paired with the question before it in conversation order, not journal order.
  - The same words from two capture routes count as one message only within 30 seconds; a "yes" typed later in another app is a new answer.

**Rejected.**
- Storing tool output: size, secrets, and it is the code map's and the checks' job to say what is true now.
- Treating actions as facts: the app records the call; whether it worked is only known from a check.

## D-042 — Record everything the agent did, verbatim, with results and observed impact

**Context.** The research behind this round found that agent memory systems lose information when they extract or summarize, that recalling what the agent itself did is their weakest point, and that hiding failure signals makes the next agent slower. Every major coding app now exposes tool calls and their results through hooks. Continuum kept only one-line summaries of tool calls (D-041), with no results, no file impact, nothing from subagents and nothing about calls that never finished.

**Decision.**
- **Capture every tool call twice-safely.**
  - Live from the app's hooks: Claude Code and Codex `PreToolUse`/`PostToolUse`/`PostToolUseFailure`, Gemini CLI `BeforeTool`/`AfterTool`, Cursor's shell, MCP and file-edit hooks.
  - From transcripts at turn end and catch-up: Claude Code including subagent sidechains, Codex rollouts, Gemini chats.
  - The app's call id pairs start and finish (correlation only, AGENTS.md invariant 4), so both routes add each call once.
- **One vendor-neutral record** (`activity.py`): the tool, its kind (builtin, shell, MCP with server, skill, subagent), the agent or subagent that called it, its input, and its status, exit code, duration and output.
- **Classified by what it can affect.** `read`, `write`, `external` or `delegate`, by a fixed table and a command scanner, never a model. An unknown tool is `external`.
- **Full output, redacted** (the user's decision): stored as a content-addressed blob under the session's row-level security and human-only erasure. The event keeps its head and tail for the brief.
- **Observed impact.** Before and after each call that can write (edits and shell commands), the hook snapshots the working copy's content as a git tree in the repository's own object store. `FileImpactObserved` holds the exact diff, whichever tool made the change. Changes between tool calls are caught at turn end.
- **Unknown outcomes.**
  - A call that started and never reported a result becomes `ToolCallUnresolved` at turn end, or when a new chat starts after a crash.
  - It is unknown, not failed (invariant 5).
  - While an `external` one is unresolved, `PreToolUse` denies new external calls (invariant 8, the user's decision); local work continues.
  - A person records what happened with `continuum coding resolve` (CLI only, never MCP).
- **Hooks never wait for the database.**
  - They redact, write the payload to a local spool, start a background drainer and exit. The drainer applies spooled payloads in order and deletes each only after its transaction commits.
  - The `continuum` entry point dispatches hooks before loading the CLI.
  - Measured in real Claude Code: median 99 ms before a call and 120 ms after (including the snapshot), against about 730 ms through the full CLI.
- **Also kept:** subagent reports (`SubagentReported`, a claim), compaction summaries (`CompactionObserved`, a claim), and output signals ("1 failed" in a test run whose pipe hid the exit code).

**Rejected.**
- An LLM summary of the trajectory: it hides failure signals and loses facts (the research report, §1).
- Trusting the apps' own checkpoints for file impact: they miss shell commands' changes.
- Excerpts only: the user chose full redacted output.
- Blocking local work on an unknown outcome: the code itself shows local effects.

## D-043 — Recall by full-text search over everything, with drill-down by id

**Context.** Keyword substring matching over a session's events could not search tool outputs or diffs, had no time filter, and could not open a full record.

**Decision.**
- **Full-text search.** PostgreSQL full-text search (English stemming) over every string in every event (a generated `tsvector` column) and over the first 64 KiB of every stored output and diff. It is merged with exact substring matching, for identifiers and error codes that stemming would split.
- **Ranking:** distinct query words found, then text rank, then newest. `since`/`until` narrow the search by time.
- **`coding_show`** (MCP, read-only; CLI `coding show`) returns one event by its `[#N]`, or a stored output or diff in pages.
- **The brief stays short and points to everything else**, following the research: a short fixed brief plus retrieval by id.

**Rejected.** Embeddings and a vector index: the v1 scope excludes a vector database, and full-text plus exact recall is measured at 100% on the planted-output benchmark.

## D-044 — A change of mind marks what it replaces

**Context.** Every memory benchmark in the research shows contradiction handling as the weakest ability (0–28%). The brief left "the higher number wins" to the next model.

**Decision.**
- **Explicit replacement.** When the user names what a change replaces ("use B instead of A", "rather than A", "change it from A to B", "replace A with B", "no longer use A"), every earlier requirement containing all of A's distinctive terms is marked replaced. Distinctive terms are a value or identifier when there is one, otherwise the content words.
- **Rendering.** A replaced requirement is shown struck through as `~~#4~~ (replaced by #12)`, and ranked last for the budget.
- **Authority.** Only the user's own messages take part, so nothing a model or a tool wrote can replace a requirement. Tool output never enters the ledger.
- **Measured:** update correctness is 100% at 10–160 messages, and ledger lines are 100% verbatim user words.

**Rejected.** A model deciding contradictions: it is the measured weak point, and it would turn the user's words into a model's claim.

**Amended (review, 1.0.0rc2).** Matching all of A's terms is now only a *possible* replacement (`maybe_replaced_by`, shown as "_#12 may replace this; check_", never struck out). It becomes a replacement when the earlier item also shares context: a content word of the later sentence outside A ("**port** 5000 instead of 4000"), several words of A, or a quoted identifier. Without this, "port 5000 instead of 4000" struck "the timeout must be 4000 ms". An answer item quotes the agent's question, so it can be replaced but never replaces anything. The first request and recent whole messages can be marked too.

## D-045 — Unknown outcomes include ambiguous results; every app gets its own hook protocol

**Context.** A review of the capture pipeline, plus a check of every app's current hook documentation, found:
- An interrupted or timed-out `git push` counted as finished, so it was neither unknown nor blocked.
- Apps without call ids (Gemini CLI, Cursor) collapsed identical calls into one.
- The refusal JSON was Claude Code's for every app, so Gemini CLI and Cursor ignored it. Cursor also blocks a permission hook that prints no JSON.
- Codex hooks were never installed.
- Changes outside git were not observed.

**Decision.**
- **Ambiguous results are unknown outcomes.** An external call that ends interrupted, timed out or disconnected (502/504, connection reset) is marked unresolved after its result, as is a call with no result at all (AGENTS.md invariants 5 and 8). A plain failure with an exit code is a known outcome. Marks are read in journal order: a later result clears a mark (the app was only late), and a person's resolution always does.
- **Occurrences.** Calls without an app id are keyed by chat, tool and input. A repeat after the earlier call finished is a new call (`key#2`); a finish pairs with the oldest open start.
- **Each app's protocol.**
  - Refusal: Claude Code and Codex get `hookSpecificOutput.permissionDecision`, Gemini CLI gets `{"decision": "deny"}`, and Cursor gets `{"permission": "deny"}`. An unknown app gets exit code 2 with the reason on stderr.
  - Cursor's permission hooks print an explicit allow.
  - The brief is printed as plain text for Claude Code, as JSON `additionalContext` for Codex and Gemini CLI, and as `additional_context` for Cursor.
- **Setup installs all four apps:** `.claude/settings.json`, `.codex/hooks.json` (trusted once with `/hooks`; context limit raised for the brief), `.gemini/settings.json` (timeouts in milliseconds) and `.cursor/hooks.json`. Each is merged with existing hooks.
- **The deny list follows results.** It is refreshed as soon as a late result arrives, and found from any subfolder of the project. The refusal names the exact `continuum coding resolve` command.
- **Outside git**, snapshots use a private store per directory in `$CONTINUUM_HOME/snapshots/`. The directory itself is never written. Snapshots are bounded (20,000 files, files of 10 MB at most, never the home directory or a filesystem root), and the store is deleted by `forget`.
- **Hook hot path.** The refusal is decided before the snapshot, and a snapshot gives up after 5 s. The drainer lock is an OS file lock, released by the kernel when its process dies, so it never goes stale or is taken over mid-drain.
- **Diffs are redacted** like outputs. The content of credential files (`.env*`, keys, `credentials*`) is never stored; the file is listed as changed.
- **Classification.**
  - MCP tools count as reads only when their whole name says so: `merge_pull_request` and `get_or_create` are external.
  - Shell wrappers are seen through: `git -C dir push`, `bash -c "..."`, `sudo -E`, `npx`, `python -m`.
  - Harness bookkeeping tools (`TaskCreate`, `SendMessage`) are reads.
  - Claude Code's `SubagentHandback` is a subagent report.

**Rejected.**
- Treating every error of an external call as unknown: a rejected push with an exit code is a known outcome, and a person would be asked about every failed request.
- Asking a model whether a call took effect.

## D-046 — Lossless memory: every word and image, the chat's real shape, technical content by structure

**Context.** The owner asked whether memory had "full grip" or only picked sentences by keywords. A research round looked at memory benchmarks (MemoryAgentBench, LongMemEval, LoCoMo, BEAM), memory systems (Mem0, Zep, Letta, LightMem; all use an LLM to write memories) and context-engineering practice (Anthropic, Manus, "The Complexity Trap"). It found that plain lexical retrieval over a verbatim store matches or beats LLM memory systems, and that keeping everything with restorable pointers beats summarising. It also found gaps in Continuum:
- Messages over 16,000 characters were cut at capture.
- Images were dropped; a screenshot returned by a tool was dumped into the output text as base64.
- Pasted traces, diffs and logs were replaced by "[N pasted lines omitted]".
- A real Claude Code transcript showed edited-and-resent messages on abandoned branches being captured as current requirements.
- Long chats had no way to see what the middle was about.

**Decision.**
- **Nothing is cut away.** A long message keeps its head and tail inline and its whole text in a session blob. Images and documents (Claude Code, MCP, Codex, Gemini and OpenAI-style parts) are stored as bytes in `coding_media` (schema v7), deduplicated by SHA-256, with type, size and pixel dimensions read from the file header. They have the same row-level security, immutability and erasure as events. The brief shows `[image #abc…: image/png 1280x800]`, and `coding_view_image` (MCP, read-only) returns the image to a multimodal model. Continuum never interprets an image.
- **Technical content by structure** (`segments.py`). A message is split into prose and typed segments: traceback (Python, JavaScript, Java, Go, Rust), diff, JSON, table, log, shell, code. Each is summarised deterministically: the error signature with the innermost frame in the project's own code, files and +/- lines, top-level keys, rows x columns and header, counts per level and the first error, commands, defined names. Summaries replace pasted blocks in place. The newest pastes (errors first) appear in their own "Pasted by the user" line, which is never a requirement. Identifiers are split into their parts for recall (`getUserById` → get, user, by, id).
- **The chat's real shape.** Transcript records form a tree (`parentUuid`, across compaction `logicalParentUuid`). The active conversation is the path from the newest record. A user message beside that path (same parent: an edit, or a rewind followed by a new message) is abandoned, with everything under it. Codex's `thread_rolled_back {num_turns}` abandons the last turns. Abandoned messages are stored with `withdrawn`. Messages captured live before the rewind are withdrawn by an appended `ChatWithdrawn` event, never edited. They stay in the journal and recall and are counted in the brief, but are not requirements. Parallel tool calls also fork the tree, but never with a second user message.
- **Beyond keyword cues.** The cue rules remain one signal:
  - Within a strength tier, requirements whose words appear in what the agent actually did (tool inputs, changed files) rank first (grounding).
  - A plain statement that nearly duplicates one already kept is skipped (word-set Jaccard above 0.8).
  - Chats of 12 or more messages get an **index**: every stretch (a new app or chat, an hour's pause, or 10 messages; at most 12 lines) is named by its most distinctive words, scored by tf-idf against the rest of the chat. The words come from the person's prose, not pasted output. Nothing is out of reach, even when it is not in the ledger.
- **Recall** also matches query words against identifier parts. Its two rankings (full-text rank, and query words found exactly) are combined by reciprocal rank fusion (k=60), with ties going to the result that matches more words.

**Measured.**
- On the memory benchmark, every kind (explicit, implicit, held-out phrasings, revisions, answers, agent decisions, update correctness, faithfulness) stays at 100% at 10–160 messages, with 0 noise leaks.
- Pasted errors now reach the brief, labelled by type: 100% at up to 80 messages. At 160 messages it is 53%, because only the 5 newest pastes are listed; the rest are counted and recallable.
- The brief is about 1.4k tokens at 40 messages and 3.4k at 160.
- On the real transcript, exactly the 2 abandoned prompts are withdrawn and nothing else.

**Rejected.**
- An LLM to summarise or extract (the user prefers none, and the research shows no gain over verbatim plus retrieval).
- OCR and embeddings for now: optional local models (RapidOCR ONNX, model2vec) are possible later behind a flag.
- Storing images only as metadata (the owner chose full storage).

## D-047 — Unknown outcomes resolved by read-only proof

**Context.** A lost or interrupted external call blocks new external calls until a person checks (D-042, D-045). Research on what buyers value found that a safety gate is only tolerable if it is not needlessly annoying. A gate that can prove what happened by itself is also the part of Continuum that is hardest to copy: no vendor in the scan does it.

**Decision.**
- After a turn's results are recorded, each unresolved external `git push` is probed read-only with `git ls-remote`. The probe runs without prompting for credentials, with a 15 s timeout, in the background drainer, never on a hook's hot path.
- When every pushed branch on the remote points at exactly the local commit, the call is recorded as **applied** (`ToolCallResolved` with `probe` and `evidence`, actor `reconciler:git`), and the deny list lifts.
- A probe never records that something did not happen. A remote that does not show the commit (lagging, a different commit since, offline) leaves the outcome unknown for a person (AGENTS.md invariant 5).
- Arguments come from the recorded command, are validated (no option injection), and git runs without a shell.
- Tags, deletions and mirrors are not probed.
- Only a fixed allowlist of push flags that leave branch targets unchanged is probed.
  Repository/configuration overrides (`git -C`, `git -c`, `--repo`), custom receive
  programs, push options, dry runs and unknown flags remain unresolved without querying
  a remote: ignoring them could prove a different repository or only part of an effect.
- Shell wrappers, environment prefixes and compound commands are not probed either;
  proving one embedded push cannot establish the outcome of the entire tool call.
- Explicit remotes/refspecs are supported; bare `git push` and `git push <remote>` are
  also supported when a single destination can be derived from current configuration.
  Remote priority is explicit argument, `branch.<name>.pushRemote`, `remote.pushDefault`,
  then `branch.<name>.remote`. `push.default=current` targets the current branch;
  `upstream` requires one tracked branch on the same remote; `simple` (also the unset
  default) requires matching branch names on the upstream remote, but targets the
  current branch name when pushing to a different remote (triangular workflow).
  Missing tracking under simple/upstream, multiple tracking refs, configured remote
  push mappings, matching/nothing modes and configuration-read failures stay unknown.
- Configured push URLs, multiple remote URLs, push-only URL rewrites (`pushInsteadOf`),
  mirror/follow-tag behavior, receive programs and push options remain unknown. Ordinary
  `insteadOf` rewrites are allowed because fetch and push resolve the same destination.

**Rejected.** Probing by repeating the action (`git push --dry-run` contacts the remote with write intent), and inferring "not applied".

## D-048 — Working memory: a model keeps a structured account; the journal stays the truth

**Context.** The user judged the rule-based brief "not real memory: storing and dumping". We measured it. On this project's own 255k-token session, with the same 6k-token budget and a fresh model answering 32 known-answer questions (`eval/compression_test`), the rule-based brief answered 9/32. The last 6k tokens of the chat answered 21/32, a one-shot summary 17/32, an item-by-item anchored memory 15-18/32, and a structured memory a model keeps updating 24-25/32. With search over the verbatim journal (`coding_recall`), the structured memory answered 24/32 and the rule-based brief 17/32. (A first "32/32 with search" was invalid: the searched journal held the test's own answer key; the harness now searches a copy cut before the test.) Published work agrees: structured, incrementally updated summaries beat full rewrites ("context collapse"), and file and artifact tracking is the weakest part of every summary, which is why the journal must stay.

**Decision.**
- After each turn, a detached background process gives a model the current memory plus the events it does not yet cover (messages whole; each tool call as one line with status and the end of its result), part by part, and stores the updated memory in seven fixed sections. It never runs on a hook's hot path; one updater per session (OS lock).
- The memory is a session blob plus a `WorkingMemoryUpdated` event (schema v8) in one transaction, written by actor `memory:<model>`. The output is redacted; headings are demoted so a model cannot forge the brief's own sections; size is bounded (one tightening call, then a hard cut per section).
- The brief shows it first, labelled as a model's account up to event `#N`, with how many newer events it does not cover. Requirements, decisions and the unknown-outcome gate are still computed from the journal, never from this text (invariants 1, 7, 8).
- Models: `CONTINUUM_MEMORY_MODEL` unset uses `claude-cli:haiku` when Claude Code is installed (the person's own login, no key); `claude-cli:<model>`, `litellm:<provider/model>` or `<provider>/<model>` (any LiteLLM provider, a local Ollama model, or any OpenAI-compatible endpoint with `CONTINUUM_MEMORY_API_BASE`); `off`. No model, or a failing model, leaves the rule-based brief: nothing is written, nothing breaks.
- Tests never call a real model (`CONTINUUM_MEMORY_MODEL=off` in the test suite; fakes in the memory tests).

**Rejected.** Token pruning (LLMLingua-style): it shortens text but does not choose what matters. One-shot summaries of the whole history: lower scores and unbounded cost per update. Rewriting the memory from scratch each turn: loses older facts. Replacing the journal with the memory: summaries lose exact paths and values, and no compressed context answered every question. Vendor compaction (Codex's is encrypted): not portable between models.

## D-049 — Two memories: our own digest without a model, or a free model; never a paid plan by default

**Context.** The working memory (D-048) called Claude Code's own command by default, which spends the person's paid plan, and the person asked for no plan or money to be used: open, free models, or none. They also asked whether a model is needed at all. The rule-based brief scored 9/32 on the real-session test, so the answer is not "no memory", but a model is not the only way to compress: an extractive algorithm can select what matters without paraphrasing anything.

**Decision.**
- **Session digest (no model), the default without a key** (`digest.py`). The history is split into turns at each user message; candidate units are the opening of every user message and every answer the user gave to a question (always kept), the rest of the user's words, the sentences of the agent's reports and messages (sentences ending in ":" or "?" are intentions, not results), commit subjects, pull requests and failures. Each unit is scored by structure and statistics only (who said it and where; numbers, paths and identifiers; mean IDF of its rarest words), never by keyword lists. Units are chosen globally by value per character with diminishing returns per turn and a boost for the newest fifth, skipping near-duplicates (3-shingle overlap above 50%), then printed turn by turn in journal order with their `[#N]`. It is computed at brief time (never behind), deterministic, ~0.15 s for a 1M-character session. Offline check: 20/32, equal to the model-written memory.
- **Model memory, free by default.** With `OPENROUTER_API_KEY` set, the default memory model is a free OpenRouter model (`nvidia/nemotron-3-nano-30b-a3b:free`), called through a built-in OpenAI-compatible client (standard library only). A paid OpenRouter model is refused unless `CONTINUUM_MEMORY_ALLOW_PAID=1`. `openai-compatible:<model>` reaches any local server. Claude Code's command is used only when chosen explicitly. A rate or daily limit fails the update cleanly.
- **Grow, then tighten once.** While reading a backlog the memory may grow to twice its cap; it is tightened once at the end (a memory squeezed after each part scored 12/32, one never squeezed 24-25/32). Updates wait for about 3,000 new characters, so free daily limits last.
- Until a model has written a memory, the brief shows the digest; `CONTINUUM_MEMORY_MODEL=off` shows neither.
- **The digest covers the whole session, not only the chat:** files changed, commits, pull requests, test and build summaries, failures (linked to their later fix), pastes (summarised by type with `segments.py`), and unknown outcomes (always kept). The user's messages are split into clauses and the most informative one is kept per message, chatter excepted. The always-kept units may take 60% of the room; beyond that the least informative requests go first, never the first or latest. Two lines are duplicates only if their wording overlaps and the newer names nothing new. Measured on a generated benchmark of 13 fact kinds (`continuum_lab.digest_bench`): 100% / 89.2% / 57.8% of facts at 16k / 8k / 4k characters on held-out sessions, against 30.6% / 16.1% / 8.6% for the end of the session.
- **In the brief, the digest covers the work** (`user=False`); the user's words are shown once, in "What the user asked".
- **State folding.** The digest opens with the state of the work, one line per thing instead of one per event: each check run two or more times with its latest result and failure count, pull requests as opened or merged, the latest commits, the files changed. What the state says is not repeated in the timeline, and per-turn headings were removed. Tried and rejected: boosting the agent's reply when the user's message contains a question (voice-typed messages contain "?" everywhere; it cost 3 of 32 on the real session).
- **Model memory safeguards:** each part is sent with its key facts from the digest; any user decision or unknown outcome the model dropped is restored from the journal; retries with backoff on rate limits and server errors; `CONTINUUM_MEMORY_FALLBACKS` (and two free defaults) when a model is unavailable; an answer without the memory's sections, or one losing half of an existing memory, is retried once and then rejected (the previous memory stays); a cited `[#N]` that does not exist is marked "no such event"; tool inputs list paths and short fields first so a cut never hides which file was written.
- The compression test calls only OpenAI-compatible endpoints (free OpenRouter models by default) and has an offline `coverage` score that needs no model.

**Rejected.** A trained compression model of our own: needs training data and compute we do not have, and an extractive method already matches the model memory on the offline check. Paraphrasing without a model (templates): would invent wording. Keeping Claude Code's command as the default: spends a paid plan without being asked.

## D-050 — Semantic session memory: an embedding model organises the memory; no language model

**Context.** The digest chooses statements by word statistics and prints them in time order: a long session reads as a timeline, not as the threads of work it contains. The person asked for a memory with real understanding, without a language model, using sentence-transformers as the backbone. Embedding models give each sentence a vector of its meaning; they write nothing, run locally on a CPU and cost nothing per use.

**Decision.**
- **Pipeline** (`semantic.py`): the same units, state and always-kept rules as the digest; the content-bearing statements (specific, or rarer than the session's median; exact repeats once) are embedded; online clustering in journal order groups them into topics (threads, even when interleaved with other work), each named by class-based TF-IDF; a statement's score grows with its centrality in its topic and with its topic's closeness to a `focus` (the user's newest message); selection stays global (`digest.select`), with a statement that says what a chosen one says, in any words and naming nothing new, kept once; the result is printed by topic, each heading with its importance rank and span.
- **Thresholds are calibrated per model and per session** (percentiles of the session's own pair similarities: 95th joins a topic, 99.7th is "the same statement"): models put unrelated sentences at 0.0 (MiniLM, potion) or 0.4 (bge).
- **Models:** `CONTINUUM_EMBED_MODEL=auto` (default) uses the first downloaded of `model2vec:minishlab/potion-base-8M` (static, ~30 MB, no PyTorch, ~1 s to load) and `sentence-transformers/all-MiniLM-L6-v2`; downloaded once with `continuum models pull`, offline after. A brief never downloads; with no model it is the lexical digest. Models that need to run downloaded code are never loaded. Extras: `semantic-lite` (model2vec), `semantic` (both, brings PyTorch).
- **Below 8,000 characters** the memory is the lexical digest: the topic structure costs more room than it saves there (benchmark at 4,000: 49.0% vs 60.8%).
- **Tried and rejected:** fixed per-topic shares of the room (starved small threads: 68% vs 82.5% at 8k); a separate overview list (repeated the headings); topics weighted by size (repeated filler formed the biggest topics).

**Measured** (real session, Nov 2-17, 283k characters into 16,000; 24 known-answer questions written after the cut; a free OpenRouter model answers; two runs): topic memory with potion-base-8M **12/24, 12/24**; with MiniLM 9/24, 11/24; lexical digest 9/24, 10/24; the last 16,000 characters 2/24. Benchmark of 13 fact kinds, held out: 99.9% / 80.6% at 16k / 8k (lexical 100% / 82.5%): the topic memory keeps nearly the same facts and a reader understands it better.


## D-053 — Bound semantic enrichment without removing lexical candidates

**Context.** D-050 advertises a 1,500-statement semantic pool, but required units were
all embedded even when their count exceeded that limit. Long histories of user requests,
decisions, pastes or unknown outcomes could grow vector memory and clustering work
without the intended bound.

**Decision.** Embed at most `semantic.POOL` candidate statements, plus one focus vector.
Required units keep priority over ordinary content. If required units alone exceed the
pool, sample them deterministically across journal order, including oldest and newest.
This bounds semantic enrichment only: every original unit remains eligible for lexical
selection, and unembedded unknown outcomes and requests are never removed or marked
redundant from missing vectors. Journal persistence, source references, budget rules and
requirement authority do not change. Below the limit the existing algorithm is unchanged.

**Limit.** The semantic vector/clustering pool is bounded; reading and lexically scoring
the full journal still grows with session length. This does not claim constant total
memory or improved recall. Quality and source-preservation regressions remain required.

## D-055 — Reversible project setup without a running service

**Context.** `coding setup` wires four apps plus managed project instructions. Removing
only the installed binary leaves hooks calling a missing command. A malformed last
config also previously failed setup after earlier files had already changed.

**Decision.**
- `continuum coding teardown [REPO] [--dry-run]` disconnects project wiring without a
  database or model. `coding setup` reconnects it. Neither touches user-level files,
  registered checks, journal/spool data, model downloads or PostgreSQL history.
- Both operations first read and validate every affected file: JSON objects and hook
  structures, exactly paired managed markers, and repository-contained paths. Validation
  failure writes nothing. Dry runs return the same file status plan without writes.
  This is validation preflight, not a multi-file transaction against disk failures or
  concurrent editors; stop and correct filesystem errors before rerunning.
- Teardown removes the managed Markdown blocks and exact generated hook handler/MCP
  server definitions. Unrelated handlers inside the same group, other configuration,
  manual imports and customized Continuum entries remain. No substring command match
  establishes ownership. Generated-only empty files can be removed; directories remain.
- Custom project entries, separately installed plugins and manually configured
  user-level MCP servers require separate review/removal before uninstalling the binary.
  This intentionally avoids guessing ownership of a customized server or hook.
- No new dependencies, MCP tools or runtime state transitions are introduced.

## D-051 — Offline memory by default; model calls require explicit selection

**Context.** The owner prefers economical local memory without an LLM. A provider key
may exist for unrelated work; its presence must not silently send session content to a
remote model. This supersedes D-049's automatic OpenRouter selection when a key exists.

**Decision.** Unset or blank `CONTINUUM_MEMORY_MODEL` always selects the deterministic
local digest; downloaded local embedding models continue to organize it offline. Keys
and installed Claude/Codex tools never opt a session into model calls. Users may opt in
with `CONTINUUM_MEMORY_MODEL=openrouter:` (the built-in free model and free fallbacks),
an explicit `openrouter:<model>:free`, or another explicit supported backend. Merely
selecting a backend does not call it during configuration/doctor inspection. Paid
OpenRouter models remain refused without a separate explicit paid-model opt-in.

**Compatibility.** Existing users relying on key-driven selection must explicitly set
the memory model to retain model-written updates. No journal, prior model memory or
session is erased. The digest is current and available without an API key or network.

## D-056 — One command, no choices: automatic database and user-level wiring

**Context.** The owner wants a client to install once and have every coding agent work, with
nothing to choose. Until now a client had to run PostgreSQL, export a URL, choose package
extras, download a model, run `coding setup` in every repository and paste a Codex snippet.
Two failures followed from that design. Apps start hooks and MCP servers with a cleaned
environment, so an exported URL does not reliably arrive. And apps opened from a dock have no
shell `PATH`, so a bare `continuum` is not found.

**Research (2026-12-23).**
- *Handoff Debt* (arXiv 2606.02875; read in full text): across 2,172 takeover runs, a successor
  given the predecessor's context used 20-59% fewer agent events and 42-63% fewer prompt tokens
  than one given only the repository. Solved rates changed less. A raw trace is informative but
  unbounded; compact artifacts are the practical middle. This supports the bounded brief, and
  producing it as part of the workflow rather than on request.
- *MemCollab* (arXiv 2603.23234; abstract): naively moving one model's memory to another can
  hurt, because it carries that model's habits. This supports keeping observed facts and the
  user's own words apart from agent claims.
- *ESAA-Conversational* (arXiv 2606.23752) and *Portable Agent Memory* (arXiv 2605.11032), search
  summaries only: event-sourced memory shared between coding agents, and portable memory with
  provenance, exist elsewhere. **Shared memory alone is not unique.** In that one search we found
  no work that also refuses to repeat an external action whose outcome is unknown, across apps.
- App formats: Microsoft's `vscode-docs`, the typed `@opencode-ai/plugin` 1.19 package, Gemini
  CLI's packaged docs, the Codex program itself, and for Antigravity a community manual citing
  the official page.

**Decision.**
- `continuum connect` sets up the database, the embedding model and every installed app at user
  level; `disconnect` removes exactly that; `handoff` copies the brief for chats that cannot run
  local programs. `coding setup` stays for wiring that must travel with a repository.
- **Database.** An explicit URL wins. Otherwise the choice is made once and stored in
  `$CONTINUUM_HOME/database.json`. An installation from before that file is never moved to an
  empty database: if its server is down, that is an error. A first use without a server creates
  a private PostgreSQL 16 from bundled binaries: `127.0.0.1`, a random SCRAM password, sockets
  off. PostgreSQL stays the only store, so triggers, row-level security, search and tests are
  unchanged; a second engine such as SQLite would have needed all of them twice.
- **Dependencies.** `pixeltable-pgserver` (Apache-2.0; PostgreSQL binaries as wheels for Linux
  glibc, macOS and Windows) for its binaries only: its own server manager uses `trust`
  authentication. `mcp`, `model2vec` and `numpy` become normal dependencies, because an install
  without them is not the product; the old extra names remain, empty. Alpine (musl) has no
  wheel, so installation fails there.
- **Duplicates.** Hooks written by `connect` carry `--user`. The same payload reported by a
  repository's own hooks within 10 s is kept once; the same installation repeating a payload is
  a real repetition and is kept. A refusal is given to every caller.
- **No remote endpoint.** ChatGPT connects only to MCP servers on the public internet. That
  needs hosting, sign-in and a new threat model, which AGENTS.md excludes from v1. It is the
  owner's decision, not a default.

**Verified** on Linux with the real programs and a local stand-in for the vendors' AI services:
OpenCode 1.19.6, Claude Code 2.1.357, Codex 0.180.0 and Gemini CLI 0.74.1, installed from the
wheel by an ordinary user. Work in OpenCode reached Claude Code, then Codex, then Gemini. Not
verified: Windows, macOS, and the Cursor, VS Code, Antigravity, Windsurf and Claude Desktop
programs.

## D-057 — The app: one place for everyday work, built on settled outside actions

**Context.** The owner wants more than memory: an app for everyday work (chats, coding, agents,
workflows, automations, schedules, search) that keeps the project's core principle. AGENTS.md
excluded a dashboard and the PRD excluded running commands; both are amended here at the owner's
request.

**Research (2026-12-23).** Read: the relevant sections of these papers, not every appendix.

| Finding | Source | What follows |
|---|---|---|
| When a read-back cannot show what happened (request still in flight, or delivered twice), frontier models duplicated the action in 56% and 74% of episodes. The program around the model barely mattered; a guard that attaches keys carried over unchanged. Agents reported success in 90% of the episodes in which they had duplicated an effect | [Where Does Exactly-Once Live?](https://arxiv.org/abs/2609.29095) (25,930 episodes, simulated services) | A better model does not solve this. One dispatcher outside the model; never trust "success" |
| 24.6% (weighted) of recoveries after partly failed code harmed the outside state; two thirds were duplicates. Identifiers chosen by the model did not help: it makes a new one for the same operation | [Agent Recovery Gone Wrong](https://arxiv.org/abs/2611.31554) (200 episodes) | Identity from content, not from the model; a person decides; duplicates are not the only harm |
| Unknown outcomes stay explicit, and handing over to a person is a valid result | [Evidence-Guided Recovery](https://arxiv.org/abs/2610.41453) | *Unknown* is a state, not an error |
| Hold outside effects back and release them after validation | [Cordon](https://arxiv.org/abs/2606.17573), [Atomix](https://arxiv.org/abs/2602.14849) (abstracts) | Agents ask; the action happens later, elsewhere |
| Model-written notes changed accuracy by +9.9 or -13.3 points when the reading model changed; structured facts by almost nothing. Repair needs the raw history | [Does Your Agent's Memory Survive a Model Upgrade?](https://arxiv.org/abs/2609.05339) (synthetic, small models) | Keep the journal, not only summaries |
| Repeating an agent's last finding to it made no measurable difference; one run in five changed by chance | [One Run Is Not Enough](https://arxiv.org/abs/2611.19359) (one small model) | We do not claim that memory raises solve rates |
| Open problems: consolidation, checked reflection, forgetting, several agents sharing a memory | [Survey](https://arxiv.org/abs/2603.07670) | Later work |

**Market** (one search, mostly comparison sites): Mem0, Supermemory, Zep and Letta share memory
between apps. Clayrune, Rovai, Agent Canvas and Codeg run several coding agents with schedules. So
memory, a board and schedules are not new. In these searches we found no product that settles
lost outside actions across different vendors' agents. That is the part to build on. We did not
test these products.

**Decision.**
- Chats, tasks and workflow runs are one durable thing, a job, with one worker and one set of rules
  ([APP.md](APP.md)). Building them separately would have meant three recovery paths.
- **The person's own AI apps do the work.** No key, no second bill, and moving on when one reaches
  its limit is what a single vendor has no reason to offer.
- **Agents never act outside.** The approved command is run by Continuum, so its start is on record
  before it happens, whichever agent asked.
- No agent-chosen "done": a check, or a claim shown as one.
- Plain HTML and JavaScript without a build step or packages; `fastapi` and `uvicorn` become normal
  dependencies (`uvicorn` already came with `mcp`).
- Not built: a hosted version, phone access, a marketplace, agents that spawn agents, a visual flow
  editor. The first two need the owner's decision about hosting; the others add ways to do the
  same thing.

**Verified** on Linux with the real programs and a local stand-in for the AI services: Claude Code
2.1.357, Codex 0.180.0, OpenCode 1.19.6 and Gemini CLI 0.74.1 each did a task and a chat. `npm
publish` was held back in Claude Code and OpenCode. A job moved from an exhausted Claude Code to
Codex. After `kill -9` no agent survived, and the job finished on the next start. Not verified:
Windows, macOS, real models, start at login.

## D-058 — Memory that comes by itself, and a search that finds

**Context.** The owner wants the transition between chats to be the main thing, better core
algorithms based on research, and the app kept but simplified.

**Research (2026-12-23).** Read: abstracts and the sections used here.

| Finding | Source | What follows |
|---|---|---|
| Coding agents did not use their memory tools at all (0 calls in 114 turns), although the store held what the task needed. Delivered by the program around them, it arrived in every run | [Delivery, Not Storage](https://arxiv.org/abs/2607.20972) (one task, few runs) | A handover must not depend on the next agent deciding to search |
| Speaking only when it matters gave the best average over subjects on one benchmark, +6.8 points, though by less than a point. Always speaking and plain retrieval gained less | [Remember When It Matters](https://arxiv.org/abs/2607.08716) | A rule for silence, measured |
| Matching weighted by the rarity of words beats meaning vectors for personal facts, because names and numbers are averaged away in a vector | [IMPRINT](https://arxiv.org/abs/2612.30095) | Rare words decide. On our data both together did best |
| Related but outdated facts are a main source of wrong context | [T-MEM](https://arxiv.org/abs/2612.34037) | `replaced_by` on a match |
| When two people disagree, both statements should stay until a person decides | [BeliefGraph](https://arxiv.org/abs/2612.36217) | For a shared team memory, if it is built |
| Memory systems merge "my brother" of two speakers into one person | [My Mom Is Not Your Mom](https://arxiv.org/abs/2612.25673) | The same: keep who said it. We store quotes, never merged facts |
| Context from the earlier agent cut the successor's steps by 20-59%; the raw record more than notes | [Handoff Debt](https://arxiv.org/abs/2606.02875) | Quotes with their source, not summaries |

**Decision.**
- **One ranking** (`coding/rank.py`) for agents' search, reminders and the app's search. Fusion
  constant 20 and the share of 55% were chosen on the development half of LongMemEval.
- **`coding_recall` searches the whole project.** The parameter `all_sessions` is gone: an agent
  that does not know it is missing something cannot choose to widen the search.
- **Reminders** in the hook of each message, for the four apps that accept added text. This is a
  second exception to "a hook never waits for the database" (after the session start): at most
  1.5 s per query, and every failure is silent.
- **The larger embedding model was not taken:** 95.2% against 94.6% of needed chats on the
  development half did not justify four times the download.
- **The app has one box.** Plain words start a conversation; a check, further steps or a time
  make it a job. The separate forms and pages for chats, tasks and workflows are gone. The
  engine below is unchanged.
- **Not built: a memory shared by an organisation.** Today people on one database see only their
  own (RLS). Sharing needs the owner's decision on who sees whose words.

**Verified.** LongMemEval, held-out half: 95.2% of needed chats found, before 37.6%
([MEMORY-QUALITY.md](MEMORY-QUALITY.md) §9). With the real Claude Code, Codex, Gemini CLI and
OpenCode and a stand-in for the AI services: a rule given in one chat reached the first request
of a new chat in each of them. That trial also showed that an earlier copy of the same question
pushed the answer out (fixed). Not verified: whether real models then do better work.

---

## D-059 — Continue a complete chat, inside the other AI app

**Context.** The owner corrected the goal: it is personal, without organisations. After a chat in
Claude, opening ChatGPT should offer to continue it, and choosing that should load all of it there,
in both directions, for every kind of chat. It is not an app that chats are routed through.
AGENTS.md and the PRD excluded browser extensions; this decision changes that for one extension.

**Research (2026-12-26).**

| Finding | Source | What follows |
|---|---|---|
| ChatGPT lets an MCP server add an entry to its sidebar (`global` entry point) and start a new conversation with content. Its desktop app runs local servers from Codex's settings, which `connect` already writes | [OpenAI MCP Extensions](https://github.com/openai/mcp-extensions/blob/main/docs/spec.md), [MCP in ChatGPT](https://learn.chatgpt.com/docs/extend/mcp) | The option can be inside the ChatGPT app, by an official way |
| ChatGPT's web page and phone apps cannot use a local server. They need a server on the internet | the same | On the web, a browser extension. Phones: not covered |
| ChatGPT's own import takes Claude Code, Cowork and Cursor chats of the last 30 days, in the desktop app; not claude.ai chats | [Import from another agent](https://learn.chatgpt.com/docs/import) | claude.ai chats are the gap |
| Extensions that move chats exist. The one whose documentation we could read carries text only, needs the start of the chat scrolled into view, and starts from the old chat | [ChatPort](https://github.com/bhavikkaul/ChatPort) | The idea is not new. Complete content, choosing inside the new app, and including the coding agents is what we add |
| Anthropic's terms do not allow access "through automated or non-human means" without an API key or permission. According to a search result, OpenAI's forbid extracting data automatically; we could not open that page | [Consumer Terms](https://www.anthropic.com/legal/consumer-terms) | The extension sends no request; it keeps what the person's own page has loaded |

**Decision.**
- **One list from three kinds of sources:** the coding agents' own files, private files for web
  chats, and the journal for apps without readable files. No new database table: a kept web chat is
  a copy, not runtime state.
- **The complete chat, not a summary.** A summary loses what turns out to matter (D-058,
  *Handoff Debt*). What does not fit is shortened from the oldest tool results on, and it says so.
- **The extension only watches and fills in.** It reads the response the page itself asked for,
  because the visible text lacks documents and tool results. It never presses "send".
- **Native messaging instead of the local web server:** no port and no key in the browser.
- **The person's words decide what is offered:** the option names the app of the newest chat; the
  list has all of them.

**Consequences.** Any connected agent can read the person's other chats through three read-only
tools. That is the purpose, and also a risk if an agent follows instructions planted in a file. The
tools are for the person's request only, and the host's question before a tool call remains.
Whether an extension that reads one's own open chat is within a provider's terms is not settled
here; a person who does not want it leaves the extension out, and `chats import` with the
provider's own export still works.

**Verified.** The extension and the link in Chromium, on stand-ins for the two web pages with the
editor library those pages are believed to use (ProseMirror). The page in the official MCP Apps
host library. The entry point, page and list through the real Codex engine, and a whole chat
through the prompt into the real Claude Code, with a stand-in for the AI service. **Not verified:**
the real claude.ai, chatgpt.com and gemini.google.com pages, the ChatGPT and Claude desktop apps,
macOS and Windows. The web pages' formats are not documented and can change.

## D-060 — A new model inside a chat gets its state, not its history

**Question.** The person changes the model in a long chat, for example because a newer one came out. The app
then sends the whole history to a model that has none of it cached. How can the new model go on at once?

**Research (2026-12-26).**

| Finding | Source | What follows |
|---|---|---|
| "Each model has its own cache": after `/model` the next request reads the entire history with no cache hits | [Claude Code, prompt caching](https://code.claude.com/docs/en/prompt-caching) | It cannot be avoided that the new model reads something. It can be avoided that this is everything |
| Over 58,000 runs per model family on SWE-bench Verified: after a change to a stronger model, the full history costs 2.2 times more per step than a compacted state (GPT: 1.6) and recovers less quality (47% against 60%; GPT 36% against 40%). After a change to a weaker model both are about equal. Dropping everything is worst | [The Handoff Tax](https://arxiv.org/abs/2608.24358) | A compacted state is not a compromise. It is at least as good, and cheaper |
| Requirements are revealed over many turns, and losing one breaks the task | the same, and D-046, D-058 | The person's own words come first and whole |
| Claude Code plugins can answer a compaction with their own text, without a model call. It has events before and after a model change | [hooks](https://code.claude.com/docs/en/hooks), the types of version 2.1.358 | Possible by an official way, in the terminal and the desktop app |
| OpenCode's plugins may rewrite the messages of a request; Kilo Code runs the same plugins | the source code of both | Possible there too |
| Codex, Gemini CLI, Cursor, Grok Build, Kimi Code and the others have no such place that keeps the chat intact | their documentation or source code | There: a new chat, which starts with the memory |

**Decision.**
- **`chats/condense.py` writes the state,** without a model: the person's words whole, the newest steps complete
  up to half of the room (less before a word of the person is cut), then what was done and what came out of it.
  The same chat gives the same text, so the new model can cache it.
- **Always from the complete chat.** A summary of a summary loses more each time.
- **Automatic,** between two answers, only from about 40,000 tokens on, and never for an app's own
  short-lived fallback to another model. The person's own `/compact` is not touched.
- **On any failure nothing is replaced** and the app sends its history as it would without Continuum.
- **The same writer is used when a chat does not fit the next app** (D-059). Before, the oldest steps were
  left out, and with them the person's first requirements.
- Claude Code skips such plugins for Team and Enterprise accounts. That is the organisation's rule; we do not
  work around it.

**Measured.** The chat in which this was built: 5.5 million characters became 79,000 with every message of the
person whole, in 0.2 s. In the real Claude Code 2.1.358, with a stand-in for the AI service: 229,000 characters
of history became 62,000 at the change, and 290,000 became 81,000 when the chat was reopened with another
model. OpenCode and Kilo Code: over 200,000 became about 60,000. **Not measured:** how well a paid model
works on from this state; the numbers above on quality are the paper's, for its own kind of compaction.

## D-061 — Every coding agent that lets us

**Question.** Which agents, beyond the nine of D-056, and how?

**Decision.** Grok Build, Kimi Code, Qwen Code, Kilo Code, GitHub Copilot CLI, Factory Droid, Crush and Cline get the
full treatment that each allows; Mistral Vibe, Amp and Kiro get the tools. Each was run for real where a program
could be had, because documentation and program differed:

- Grok Build, Crush and Copilot CLI run a hook at the start of a chat but do not show its text to the model.
  They do show it beside a tool call. The memory therefore comes with the first tool call there.
- Grok Build also runs the hooks of Claude Code and Cursor. Its own hook reports then, and the others stay silent.
- Four of them took over Claude Code's hook format, with small differences in the field names (`activity.py`).
- Their chat files all differ (`chats/agents.py`). An unknown record is skipped; an unknown version hides
  only that app's chats.

**Consequence.** These files are internal to each app and can change. [CODING-AGENTS.md](CODING-AGENTS.md) names the
versions that were tried.

## D-062 — One place for the skills of all apps

**Question.** Skills, plugins and connectors belong to the app they were installed in. How do they come along?

**Decision.** One read-only MCP tool, `use_skill`. It lists the skills in the folders where the apps themselves look and
returns one with its folder. Nothing is copied into another app, so there is nothing to keep in step or to
remove. A continued chat names the skills, connectors and sub-agents it used.

Connectors are named but not copied: their settings hold keys and sign-ins, and giving an app access to an
outside service is the person's decision. **Alternative rejected:** writing every skill into every app. It changes what
each app does without being asked, and leaves copies that go out of date.

---

_Continuum is proprietary and confidential. © 2026 the Continuum copyright holder. All rights reserved. See [LICENSE](../LICENSE)._
