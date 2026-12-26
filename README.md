# Continuum

Continuum keeps an AI agent's work **outside the chat**, so you can switch models, versions, vendors or chats without losing it and without paying for the work twice. Version **1.0.0rc7**. It does five things:

1. **Continue a chat anywhere.** Finish a chat in Claude, open ChatGPT, and choose "Continue a chat from Claude": the whole chat is there, with its searches, documents, tool results and sub-agents. No copy and paste, both ways, and also with Gemini, Claude Code, Codex, Cursor and the others. [How](docs/CONTINUE-A-CHAT.md).
2. **Change the model inside a chat.** A newer model comes out and you pick it: it gets the state of the chat (about 20,000 tokens, your own messages word for word) instead of reading the whole history again. By itself, in Claude Code, OpenCode and Kilo Code. [All agents](docs/CODING-AGENTS.md).
3. **Coding continuity.** Switch from Opus 4.8 to Opus 5.5, from GPT-5.6 to GPT-6.1, from Claude Code to Codex, or from your laptop to a cloud container, mid-task. The next model gets:
   - **what you asked**, in your own words, from every earlier chat and app, including what you pasted (errors, diffs, tables, logs, understood by type) and your screenshots. Messages you rewound or edited away are not treated as current
   - **what the previous agent did**: every tool call, MCP call, skill and subagent, with its result and the files it changed
   - what is **proven** done (checks that passed on the current code)
   - **where** the session's code is
   - what was **decided**, and the last agent's report
   - what is **missing or changed** since

   And when you ask something an earlier chat already settled, the next model is told at once, without having to search.

   It does not need to re-read the codebase. This works even if the previous agent never used Continuum and its chat ended without warning, because your app's hooks (Claude Code, Codex, Gemini CLI, Cursor, OpenCode, VS Code, Grok Build, Kimi Code and others) record the conversation and every tool call. If a push, deploy or other external action lost its result, new external actions are **blocked until a person checks**, so nothing is done twice.
4. **Runtime continuity.** Long-running agent tasks keep their verified milestones and a ledger of external effects. After a crash, timeout or model switch, valid work is reused, and an uncertain side effect is reconciled **before** any new write. Nothing is sent twice.
5. **The app** (`continuum app`). One place for everyday work with the AI apps you already have: one box for questions and work, with steps, schedules and search when you need them. When one app reaches its usage limit, the next carries on. An agent never pushes, publishes or sends by itself: you allow the exact command, and Continuum runs it once. More: [`docs/APP.md`](docs/APP.md).

Continuum's default memory uses **no LLM**. Memory is your own words (captured by your app's hooks), what the agent did (recorded by the app, file changes observed by Continuum), what the working agent records (decisions, next steps) and facts Continuum observes (git, check results). Plain code assembles them, so there is no extra model cost. The algorithm and its scenario matrix: [`docs/MEMORY-ALGORITHM.md`](docs/MEMORY-ALGORITHM.md).

> Docs: [how well the memory works](docs/MEMORY-QUALITY.md) · [the memory algorithm](docs/MEMORY-ALGORITHM.md) · [how it runs and connects](docs/OPERATIONS.md) · [coding handoff guide](docs/CODING-HANDOFF.md) · [real handoff trials](docs/HANDOFF-TRIALS.md) · [verification](docs/VERIFICATION.md) · [specification](docs/00-README.md) (read in order) · [decisions](docs/DECISIONS.md) · [changelog](docs/CHANGELOG.md) · [project journal](docs/PROJECT-JOURNAL.md) · [agent contract](AGENTS.md)

## What has been measured

Every number below comes from a test or a trial in this repository, with the method
written down so it can be rerun. Details: [real model trials](docs/HANDOFF-TRIALS.md) and
[how well the memory works](docs/MEMORY-QUALITY.md).

### Finding the right memory

On the public [LongMemEval](https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned) questions kept back from tuning, Continuum puts **95.2%** of the chats needed for the answer among its first five results (1.0.0rc6: 37.6%), with no language model. This measures finding, not answering ([details](docs/MEMORY-QUALITY.md)).

### Real model switches

**Setup.**
- Model A works and then stops.
- Model B, in a brand-new chat, is told only *"continue where we left off"*.
- Hidden acceptance tests that neither model sees judge the result.
- The hard part is always the same: some of the user's requirements exist **only in A's chat**.

| Trial | Model A | Model B | with Continuum | without |
|---|---|---|---|---|
| 1. Easy handoff (everything is in the code) | Sonnet | Opus | 7/7 | 7/7 |
| 2–3. Requirements only in chat | Sonnet, records notes | Opus (2 runs) | **4/4, 4/4** | 1/4, 1/4 |
| 4. App switch after an abrupt end | Sonnet in Claude Code, **never used Continuum** (hooks only) | Opus, set up like another app | **4/4** in 1.8 min | 1/4 in 5.1 min |
| 5. **A 30-message chat**, requirements in messages 8, 15, 21 and 27 | Sonnet in Claude Code, 30 turns, hooks only | Haiku (2 runs) | **13/13, 13/13** | 9/13 |
| | | Sonnet | **13/13** | 9/13 |
| | | Opus | **13/13** | 9/13 |
| 6. **Debugging handoff**: A found the root cause; the user's extra facts and constraints were only in the chat | Sonnet in Claude Code, 3 turns, hooks only, no code changed | Haiku / Sonnet / Opus | **7/7** each | 4/7 each |
| 7. **What the agent did** (capture fidelity): tests, an edit, a script, a subagent, a skill, an MCP ticket | Sonnet in Claude Code, hooks only | Haiku / Sonnet / Opus: "what did it do?" | **4/4** each, ~half the cost; 10/10 tool calls and 3/3 file changes captured | 3/4 each (the MCP ticket id was unknowable) |

**What the baselines did.**
- **Without Continuum:** every B kept what was already in the code. None of them learned what was still to do, and each said it could not tell what was planned.
- **With Continuum:** every B followed the repository's rules on its own (`coding_resume` first) and finished the job.

**Cost.** In Trial 5, model A's chat had reached **~135k tokens per call** by message 30. The
Continuum brief carried the same requirements in **~2.1k tokens**. In Trials 2–3, Continuum's
B used ~14–17k work tokens and read 3–4 files. Without it, B used ~21–29k, read 12+ files
and still delivered the wrong thing.

### Session memory: compressing a long session (1.0.0rc5)

A new model gets a few thousand tokens, not the whole session. Continuum fills them
with a memory of the **whole** session. With an embedding model installed (a small local
model that turns each sentence into a vector of its meaning; not a language model), the
memory is **organised by topic**: the threads of the session are found by meaning even
when interleaved, each named by its key words, statements ranked by how central they are
to their thread and by what the user is asking now, paraphrases kept once.

| Memory of a real 283k-character session in 16,000 characters (24 questions, a free model answers, 2 runs) | Correct |
|---|---|
| **Topic memory** (embedding model `potion-base-8M`, no language model) | **12/24, 12/24** |
| Topic memory with `all-MiniLM-L6-v2` | 9/24, 11/24 |
| Lexical digest (no model of any kind) | 9/24, 10/24 |
| The last 16,000 characters of the chat | 2/24 |

Without an embedding model, the memory is one of these two:

- **Session digest, no model** (the default): Continuum's own extractive algorithm.
  It keeps the user's requests, decisions and pastes. Then it picks the most specific
  statements and outcomes of every turn: reports, changed files, commits, pull requests,
  test results, failures and their fixes, and calls whose outcome is unknown. It drops
  near-duplicates and spreads the space over the whole timeline. Every line is quoted
  with its source `[#N]`, so nothing is invented. Works in any language (Latin,
  Devanagari, Arabic and CJK text). Offline, free, deterministic, under 0.2 s. In the
  brief it covers the work only, since the user's words already have their own section.
- **Working memory, written by a model**: an explicitly selected free OpenRouter model, or a local or OpenAI-compatible model. Paid models are
  refused by default. Each part of the history is sent with its key facts (picked by the
  digest) so exact values are not missed. It retries, falls back to other free models,
  rejects a broken or shrunken answer (keeping the previous memory), and restores any
  user decision or unknown outcome the model dropped.

**Benchmark: 13 kinds of facts in generated coding sessions of 60-300 turns**, scored
on sessions held out from development (`python -m continuum_lab.digest_bench`). A fact
counts when its value is still in the memory.

| Memory size | Session digest | First digest version | Last N characters of the session |
|---|---|---|---|
| 16,000 chars (~4k tokens) | **100%** | 59.1% | 29.6% |
| 8,000 chars (~2k tokens) | **83.7%** | 30.3% | 14.9% |
| 4,000 chars (~1k tokens) | **62.1%** | 15.7% | 8.0% |

The benchmark was made harder for this table (each session also re-runs a check many
times and opens and merges a pull request); the previous digest scores 94.8% / 78.5% /
48.2% on it. The memory now starts with the **state of the work**, folded over the whole
session: the latest result of each repeated check and how often it failed, each pull
request as opened or merged, the latest commits, the files changed.

By kind of fact, at 8,000 characters:

| Kept by the digest | Kinds |
|---|---|
| **100%** | the user's decisions, pasted errors and config, changed values, measurements, changed files, pull requests, calls with an unknown outcome |
| 100% | the latest result of a repeated check; whether a pull request was merged |
| 99% | the user's requirements |
| 54% | commits; superseded test summaries (the latest is kept) |
| 42% | errors that were later fixed |
| 32% | root causes stated only in the agent's prose (the weakest) |

**A real 255k-token session**: this project's own development chat. There were 32
known-answer questions and ~6k tokens per method. The model-graded rows had Sonnet
answer from the context alone. The search rows used a copy of the journal cut before
the test was written. An earlier "32/32 with search" was invalid, because the journal
held the test's answer key, and is withdrawn.

| What the new model is given | Answered (model-graded) | Offline check |
|---|---|---|
| Working memory written by a model (Haiku) | **24/32, 25/32** | 20/32 |
| The same, with search of the journal | 24/32 | |
| **Session digest, no model** | to be run with a free model | **18/32** |
| **The whole brief with the digest** (what a new model actually gets) | to be run with a free model | **17/32** |
| The last 6k tokens of the chat | 21/32 | 12/32 |
| A one-shot summary | 17/32 | 22/32 |
| Rule-based brief (before 1.0.0rc5) + search | 17/32 | |
| Rule-based brief (before 1.0.0rc5) | 9/32 | 10/32 |

The offline check needs no model. It counts a question as answerable when its answer
appears next to the question's own topic words. It ranks the extremes like the model
does, but not the middle. Method, harness and how to rerun everything with free models:
[`eval/compression_test`](eval/compression_test/RESULTS.md). Algorithm:
[`docs/MEMORY-ALGORITHM.md`](docs/MEMORY-ALGORITHM.md) §3.4b-c.

### Memory, measured without a model

| Question | Result |
|---|---|
| Does what the user said **anywhere in a long chat** reach the next model? (benchmark, 20 chats per length, requirements, changes of mind, answers and decisions planted at random turns, held-out phrasings) | **100%** of every kind at 10, 20, 40, 80 and 160 messages, with **0** pasted-log noise. The v0.8.0 brief kept 15% at 40 messages and 4% at 160. |
| Is **everything the agent did** captured? (real Claude Code, compared call by call with its own transcript; rerun on the final code) | **10/10** tool calls with correct results, including a subagent's call, a skill and an MCP call with its result; **3/3** changed files, including one written by a script; hooks take a median of **~85 ms** (~730 ms before the hook fast path) |
| Do **other apps** get the same capture and safety? (real `continuum hook` processes for Cursor, Gemini CLI and an unknown app, on one project) | Cursor's work appears in Gemini CLI's brief; a timed-out `npm publish` in Cursor blocks the next external call in **both** apps, each refused in its own format (unknown app: exit code 2); file changes observed in Cursor |
| Is a push or deploy ever **repeated** after its result was lost? (scenario tests) | No. Lost, interrupted and timed-out external calls become **unknown outcomes**; new external calls are refused until a person runs `continuum coding resolve`; a late result lifts the block at once |
| Can a tool's full output be found later? (benchmark: an error code planted mid-way in a 1,500-line output) | **100%**, from the stored output; a replaced value is never shown as current (100%); requirement lines are the user's exact words (100%) |
| How big is the brief? | 0.8k tokens at 10 messages, 1.2k at 40, 1.8k at 80, 3.0k at 160 |
| Are **both sides** of the chat kept exactly? (the real 30-message transcript replayed through Claude Code's hook sequence) | your messages **30/30**, Claude's messages **47/47**: none missing, none duplicated, in order, also when the hooks failed for the first 4 turns or for every turn |
| Does a hook ever break the app? | No. The database was down for the first minutes of Trial 5: model A was unaffected, and every message was recovered from the transcript afterwards. |
| Is **anything cut away**? (1.0.0rc3) | No. A 90,000-character message is kept whole; images from chats and tools are stored and shown to the next model as images; a pasted stack trace becomes `Python error: KeyError: 'user_id' (at api/views.py:88 in get_user)` instead of "[40 lines omitted]" |
| Does a **rewind or an edited message** confuse it? (a real Claude Code transcript with an edit-and-resend) | No. Exactly the 2 abandoned prompts were withdrawn from the requirements; still searchable. Codex rollbacks too |
| Is a lost `git push` **proven** instead of asked? (a real bare remote) | Yes, when the remote shows the commit (`git ls-remote`, read-only); otherwise it stays unknown, never assumed |
| Runtime safety (912 paired fault-injection cells) | **0** duplicate side effects (baseline 140), **0** false completions, **100%** of verified progress kept after crashes (baseline 73%) |

### Defects the trials found (all fixed, each with a regression test)

- every `continuum` in paths and commands was redacted (the default DB password is that word)
- decision reasons were clipped mid-sentence
- every commit falsely flagged verified work as changed
- the brief kept only the newest messages, losing requirements from the middle of long chats
- a second "yes" or "continue" in one chat was dropped
- only Claude's final message per turn was kept; its explanations and caveats were lost
- Claude Code's internal request copies were read as extra messages
- a weaker model read the user's "stop here" (said to the previous model) as its own instruction, and stalled on an old open question
- `continuum … | head` crashed
- a long final message starting with "OK" was shown as the answer to the agent's open question
- a "yes" typed in a second app lost its question, or was dropped as a copy of an earlier "yes" (found by the two-app benchmark)
- each hook took ~730 ms (the whole CLI loaded first); a background subagent's notice was read as the user's words; a piped test run that failed looked fine (found by Trial 7)

**Found by three code reviews and a check of each app's hook docs** (capture, memory, recall), all fixed:
- an interrupted or timed-out `git push` counted as finished, so nothing was blocked
- Gemini CLI and Cursor ignored the refusal (it was in Claude Code's format); Cursor's permission hooks need JSON output; Codex hooks were never installed
- identical calls from apps without call ids collapsed into one record
- diffs were stored unredacted; credential files' content is now never stored
- `merge_pull_request` and wrapped commands (`git -C x push`, `bash -c "…"`, `sudo -E`, `npx`) counted as local
- "port 5000 instead of 4000" struck an unrelated "timeout 4000 ms"; the agent's question inside an answer could strike a requirement
- a failing test run vanished from the brief after 12 other calls; recall crashed on a stemmed-only match
- on Windows, erasure left the snapshots of a folder outside git behind (found by Windows CI)

**Not yet measured live:** GPT models in Codex, Gemini CLI and Cursor, because the environment
these trials ran in has no OpenAI, Google or Cursor access. Their capture is tested against each
app's documented hook payloads. The GPT → Claude runbook is in
[`eval/handoff_trials/`](eval/handoff_trials/README.md).

## Quickstart

```bash
uv tool install --python 3.12 "git+https://github.com/rah-9/CONTINUUM"
continuum connect
```

`connect` sets up the database, the memory and every AI app it finds on the computer. There is
nothing to choose and nothing to repeat per project. Or tell your coding agent: *"Install
Continuum from https://github.com/rah-9/CONTINUUM by following its INSTALL.md."* Details,
what is recorded, and removal: [`INSTALL.md`](INSTALL.md).

Optional, for a proof that work is done: a person registers the project's check command.

```bash
continuum coding checks add . tests --actor you -- pytest -q
```

A team that wants the wiring inside the repository (for cloud containers) runs
`continuum coding setup .` and commits the files.

## Coding continuity: what the next model gets

The agent calls `coding_resume(repo_path, agent=<model id>)` first in every chat. In Claude Code the brief is also put into the chat by a hook before the first turn. It is a **compact brief**: Markdown plus the task ids it needs, about 1–3k tokens however long the session is (measured: 1.2k at 40 messages, 3.0k at 160). Pass `detail="full"` for the JSON; `coding_recall(query)` searches everything older.

| In the brief | Source | Trust |
|---|---|---|
| **What the user asked**: every requirement, change of mind and answered question from the whole chat, numbered in order; requirements the work touched first; the most recent message whole; what the user pasted, by type; screenshots; an index of every stretch of a long chat by its own most distinctive words | captured by the app's hooks, consolidated without a model | the user's words; the higher number wins |
| Attention: gaps and changes (no capture, uncheckpointed code, failing checks, moved session, **calls with unknown outcomes**, recent failures) | computed | fact |
| **What the previous agent did:** every tool call (commands, edits, MCP tools, skills, subagents) with its status, the files each call changed, recent failures with the end of their output, subagent reports; `[#N]` opens the full record with `coding_show` | recorded by the app's hooks, file changes observed with snapshots | fact (outputs are data; subagent reports are claims) |
| Code now: branch, HEAD, changed files, content fingerprint | observed at resume | fact |
| **Code touched in this session:** files, +/- lines, functions defined | observed from git since the session started | fact |
| Commits since the last checkpoint | observed from git | fact |
| Check results, valid only if they ran on the current code and definition | `CheckRan` evidence | fact |
| Tasks, verified or not, and whether any need re-verification | evidence vs the current code | fact |
| Choices and caveats the previous agent reported, and its last message | captured from the agent's own replies | claim |
| Decisions, context, blockers, next steps, checkpoint summaries | written by the previous agent | claim, kept whole |

**"Done" means proven.** `coding_complete_task` is refused unless the task's human-registered checks passed **on the current code**. The fingerprint is the *content* of the working tree, not its commit history, so committing doesn't count as a change and editing does. Agents cannot register or change checks. Secrets are redacted before storage. The full guide is [`docs/CODING-HANDOFF.md`](docs/CODING-HANDOFF.md).

```bash
continuum coding brief --repo .                 # what the next model will see
continuum coding resume --repo . --agent gpt-6.1   # agents without MCP use the same protocol
```

## What the agent did: capture and safety

Every app reports tool calls differently. Continuum turns each app's hook payloads into one
record shape, so the journal holds the same kind of tool call whichever app produced it
([D-042, D-045](docs/DECISIONS.md); algorithm in [`docs/MEMORY-ALGORITHM.md`](docs/MEMORY-ALGORITHM.md) §3.3b).

```
app hook (Claude Code, Codex, Gemini CLI, Cursor, any JSON hook)
  -> one record: tool, input, which agent or subagent, what it can affect
       read | write | external (push, deploy, MCP write, POST, database) | delegate
  -> snapshot of the files before and after any call that can write (git trees; a
     private store outside git) = the exact diff, including a shell command's changes
  -> redacted, spooled locally, exit in ~85 ms; a background drainer writes the journal
     (one transaction per batch, each call once even if hooks and transcripts both report it)
```

| What you get | How |
|---|---|
| **Full results** | every output stored whole after redaction; the brief shows the end of each failure; `coding_recall` searches all of it; `coding_show` (or `continuum coding show`) opens any `[#N]` |
| **Real file impact** | observed with snapshots, not taken from the app or a model; credential files are listed but their content never stored |
| **No repeated side effects** | an external call with no result, or one that was interrupted or timed out, is an **unknown outcome**. New external calls are refused in the app's own format until a person checks and records it; local work continues |
| **Screenshots and documents** | from the chat and from tools (a browser screenshot), stored as images and opened with `coding_view_image`; never read by Continuum |
| **Proof instead of questions** | a lost `git push` is checked read-only against the remote; when the remote shows the commit, it is recorded as applied with the evidence and the block lifts |
| **Subagents, skills, MCP** | subagents' own calls tagged with their id and their reports kept as claims; skills by name; MCP calls with their server |
| **Failures that matter** | a test run that failed (or exited 0 but printed failures) stays in the brief until a later run passes, while it is among the agent's last 12 commands; reads and edits do not push it out |

```bash
continuum coding unresolved SESSION      # calls whose outcome is unknown
continuum coding resolve SESSION CALL --outcome applied|not_applied|accepted_unknown \
    --actor you --reason "checked the remote"     # a person only; never an MCP tool
continuum coding show SESSION --seq 42   # the full input, output or diff behind [#42]
continuum coding media SESSION abc123 --out shot.png   # an [image #abc123] from the brief
```

## Runtime continuity

```bash
continuum run demo_ack_loss_recovery       # store commits, ack is lost: proven by query, never re-sent
continuum run demo_opaque_needs_human      # opaque send times out: pauses for a human
continuum resolve <run_id> <action_id> confirmed --actor you --reason "seen" --evidence receipt:123
continuum resume <run_id> --model anthropic/claude-opus-5-5   # continue on another model or vendor
continuum inspect <run_id>                 # side-effect-free timeline and projection check
```

```python
from continuum.interfaces.sdk import Continuum

with Continuum() as c:
    result = c.start("upload_and_notify")
    print(result.status, c.status(result.run_id)["milestones"])
```

These invariants hold everywhere (`AGENTS.md`):
- Only the gateway dispatches tools.
- Only verifiers mark milestones verified.
- Each state change is one event plus its projection, in one transaction.
- An ambiguous write is `unknown`, never "failed".
- No new write happens while an effect is unresolved.
- Human decisions (approve, confirm, retry, abort) are never MCP tools.

## Works with any agent, IDE and environment

| | |
|---|---|
| **Apps** | `continuum connect` wires Claude Code, Codex and the ChatGPT desktop app, Cursor, Gemini CLI, OpenCode, Antigravity, VS Code, GitHub Copilot CLI, Grok Build, Kimi Code, Qwen Code, Kilo Code, Factory Droid, Crush, Cline, Windsurf, Mistral Vibe, Amp, Kiro and Claude Desktop ([what works where](docs/CODING-AGENTS.md)). Any other MCP client: a stdio server with command `continuum`, argument `mcp`. How each was tested: [`integrations/README.md`](integrations/README.md) |
| **Chats in a browser** (ChatGPT, Gemini, ...) | the browser extension offers "Continue a chat from ..." at the message box ([how](docs/CONTINUE-A-CHAT.md)). `continuum handoff` copies a project's memory to paste |
| **Capture** (chat and every tool call) | by the apps' own hooks. Any app with JSON hooks can call `continuum hook <app>`; others: `continuum coding import <transcript>`. Inside and outside git |
| **Open-source and local models** | Coding continuity needs no model calls of its own, so any model works through the app that runs it (Claude Code, Codex, Gemini CLI, Cursor, or any app with JSON hooks or MCP) |
| **Another checkout** | a subdirectory, a re-clone, a cloud container: found by git top level, then by remote + branch |
| **Agents without MCP** | the same protocol via the CLI (`continuum coding …`) |
| **OS** | Linux, macOS, Windows. Output is UTF-8 whatever the console encoding. Check commands are resolved like a shell would (`npm` → `npm.cmd`) |
| **Cloud** | `integrations/cloud/setup.sh` installs through `uv tool` with its own Python 3.12 (PEP 668-safe). Point `CONTINUUM_DATABASE_URL` at a hosted PostgreSQL so sessions outlive containers |
| **Launch directory** | state lives in `~/.continuum`, never in the directory an IDE starts the server in |

The 26 MCP tools are:
- **tasks:** `list_tasks`, `run_task`, `resume_run`, `cancel_run`, `get_status`, `inspect_run`, `pending_decisions`, `list_runs`
- **coding:** `coding_resume`, `coding_start`, `coding_brief`, `coding_add_task`, `coding_set_task_status`, `coding_complete_task`, `coding_note`, `coding_checkpoint`, `coding_run_check`, `coding_recall`, `coding_show`, `coding_view_image`, `coding_sessions`, `coding_close`
- **chats and skills from other apps:** `continue_chat`, `load_chat`, `read_chat`, `use_skill` (read-only)

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `CONTINUUM_DATABASE_URL` | unset: chosen by `continuum connect` | a PostgreSQL 14+ you run or host |
| `CONTINUUM_DB_SCHEMA` | `public` | schema; lower-case identifier |
| `CONTINUUM_HOME` | `~/.continuum` | run workspaces, the hook spool, deny lists, snapshots of folders outside git, `hooks.log` |
| `CONTINUUM_CONFIG_DIR` | `./config` if it has `tasks/`, else `~/.continuum/config` | pre-registered tasks, `models.yaml` |
| `CONTINUUM_CODING_ROOTS` | unset | restrict coding sessions to these directories (`:`-separated; `;` on Windows) |
| `CONTINUUM_DB_TIMEOUT_SECONDS` | `10` | how long a command waits for the database |
| `CONTINUUM_OWNER_ID` | `ctl-<host>-<pid>-<random>` | lease identity; must be unique per process if set |
| `CONTINUUM_HOOKS` | on | `off` disables app hooks (capture, session-start brief, refusals) |
| `CONTINUUM_MEMORY_MODEL` | `digest` (offline, even with API keys set) | the session's memory: `digest` (no model), `openrouter:<model>` (only `:free` models unless `CONTINUUM_MEMORY_ALLOW_PAID=1`), `openai-compatible:<model>`, `<provider>/<model>` via LiteLLM, `claude-cli:<model>`, or `off` |
| `CONTINUUM_EMBED_MODEL` | `auto` (the first downloaded default model) | the embedding model that organises the memory by meaning: `model2vec:minishlab/potion-base-8M` (default), `sentence-transformers/all-MiniLM-L6-v2`, or `off`; download once with `continuum models pull` |
| `CONTINUUM_MEMORY_API_BASE` | unset | the server for `openai-compatible:` (a local llama.cpp, vLLM, LM Studio or Ollama) |

API keys come only from the environment. They are redacted before anything is stored, as are URL passwords that look like secrets and well-known token formats pasted into chat. Full reference: [`docs/OPERATIONS.md`](docs/OPERATIONS.md).

## Verified

`make check`: ruff and `mypy --strict` clean, **700 passed** (5 live-provider tests are opt-in) on Linux
(1.0.0rc7). Windows and macOS run in CI, started by hand; not yet run for this version. The layers:
- unit
- integration
- contract (OpenAI and Anthropic request rules)
- property (Hypothesis stateful)
- chaos (crash at every commit boundary, real process races)
- non-functional (locks, secrets, determinism, concurrency, performance)
- three audit regression suites
- portability
- brief quality
- continuity scenarios (app switch, another checkout, abrupt end, long sessions, secrets in chat; see [`docs/MEMORY-ALGORITHM.md`](docs/MEMORY-ALGORITHM.md) §5)
- long-chat memory quality (planted requirements in chats of 10–160 messages, pinned at ≥95% recall and zero noise)
- exact preservation of both sides of the chat through hook outages
- session memory: the digest's determinism, budget (a property test over random journals), quoting only journal text, and a quality floor on the 13-kind benchmark; the model memory against a local OpenAI-compatible server, with retries, fallbacks, rejected answers and rate limits that never show the key
- capture of everything the agent did: each app's hook formats, file impact inside and outside git, unknown outcomes and refusals, redaction of outputs and diffs (`tests/integration/test_capture_review.py`, scenarios S15–S15d)

Every requirement maps to tests in [`tests/traceability.yaml`](tests/traceability.yaml), and every defect found has a regression test. Results are in [`docs/VERIFICATION.md`](docs/VERIFICATION.md).

```bash
make check                                  # ruff + mypy --strict + all tests (needs PostgreSQL)
continuum-lab run --suite safety --out results/safety    # B0 vs Continuum, 912 paired cells
eval/handoff_trials/export_feature/judge.sh <project>    # judge a real model-switch trial
eval/handoff_trials/capture_fidelity/run.sh <dir> <claude-wrapper>   # Trial 7: capture in real Claude Code
python -m continuum_lab.memory_bench                      # long-chat memory benchmark
python -m continuum_lab.digest_bench --budget 8000 --lengths 60,150,300 --per-kind 4
                                                          # session memory, 13 fact kinds
python -m continuum_lab.digest_bench --embed model2vec:minishlab/potion-base-8M
                                                          # the same, with the topic memory
```

## Repository layout

```text
src/continuum/
  core/          runtime, store (events + projections), leases, ledger, reconciliation,
                 verification, sessions/handoff, budgets, redaction, schema.sql
  coding/        coding continuity: service, repo observer (content fingerprint, code
                 map), memory (conversation consolidation), brief, transcript parser,
                 app hooks, setup, check runner; capture of what the agent did:
                 activity (every app's hooks -> one record), snapshot (file impact),
                 spool (local, never waits for the database), recorder, worklog;
                 segments (technical content by type), media (images), reconcile
                 (read-only proof of lost pushes)
  chats/         continue a chat in another AI app: readers, the text, the browser extension
  models/ tools/ verify/ interfaces/ (SDK, CLI, loopback HTTP, MCP)
eval/
  continuum_lab/   B0-vs-Continuum fault-injection lab; memory_bench (long-chat memory)
  handoff_trials/  real model-switch trials: export_feature, long_chat (30 messages),
                   debug_handoff, capture_fidelity (Trial 7), hidden judges, transcript replay
integrations/    AGENT_RULES.md, Claude Code plugin (skill, hooks, commands), configs for Cursor, VS Code, Codex,
                 Windsurf, Gemini CLI, Cline, Claude Desktop; cloud/setup.sh
docs/            00–07 spec, MEMORY-QUALITY, MEMORY-ALGORITHM, OPERATIONS, CODING-HANDOFF,
                 HANDOFF-TRIALS, VERIFICATION, MODEL-SWITCHING, DECISIONS, CHANGELOG,
                 PROJECT-JOURNAL
tests/           unit/ integration/ contract/ property/ chaos/ nonfunctional/
```

## Development

Each change follows [`docs/06-DEV-WORKFLOW.md`](docs/06-DEV-WORKFLOW.md):
1. One narrow change per branch.
2. Spec and docs first; contract changes update every affected doc and the changelog.
3. A failing test first for ledger, state or recovery behaviour.
4. `make check` locally.
5. CI (run manually; see docs/06 §5) runs the same gates against PostgreSQL 16, plus a lab smoke run.

Results are reported honestly: unknown cost is never zero, pauses are not successes, and fake-model results are not presented as live evidence.

## Releases, security and upgrades

- **Releases** are private: tagging `v<version>` builds the wheel and sdist, checks that the wheel installs and works on its own, and attaches both (with `SHA256SUMS`) to a GitHub release in this repository (`.github/workflows/release.yml`). Nothing is published to a public index.
- **Security:** how to report a vulnerability, supported versions and the security controls are in [SECURITY.md](SECURITY.md).
- **Upgrading:** the schema migrates itself; back up first. See [docs/UPGRADING.md](docs/UPGRADING.md).
- **Several people, one database:** per-person isolation with PostgreSQL roles, plus erasure and retention, in [docs/OPERATIONS.md](docs/OPERATIONS.md).

## License

Proprietary software. All rights reserved. Use, copying and distribution are permitted only under a separate written agreement with the copyright holder ([`LICENSE`](LICENSE), [`NOTICE`](NOTICE)). The package is marked `Private :: Do Not Upload`, so public package indexes refuse it.

---

_Continuum is proprietary and confidential. © 2026 the Continuum copyright holder. All rights reserved. See [LICENSE](LICENSE)._
