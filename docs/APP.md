# The Continuum app

`continuum app` opens it in the browser. It runs in the background on this computer only, keeps
working when the browser is closed, and ends with `continuum app stop`.

There is one box: **What do you need?** Ask something or say what should be done, with or without a
project. That starts a conversation, and the AI app does the work in it. Under **More** you can

- name a command that must succeed before the work counts as done,
- add steps that follow each other,
- have it repeated every hour, day, weekday or week.

**Search** covers every conversation and project history, whichever AI app it happened in.
**Needs you** appears when there is a question only a person can answer, **Repeating work** when
something repeats.

The work is done by the AI apps already installed and signed in: Claude Code, Codex, OpenCode,
Gemini CLI. Continuum needs no key and picks the app itself.

## How a step runs

1. The worker takes the job and appends `Started`.
2. It picks the AI app that answered last in this job, else the first one that is ready.
3. The agent gets the person's words unchanged. Everything Continuum adds stands in a
   `continuum_task` tag, which the project's journal does not record as the person's words.
4. **The app stops early** (limit, signed out, error): the next one continues from the files as
   they are. When all are at their limit, the job waits and continues by itself.
5. **The agent asked for an outside action**: the job becomes *needs you*. See below.
6. **The step has a check**: Continuum runs it. On failure the agent gets the output. After two
   failures another app tries; after three, the person is asked.
7. `StepDone` says whether anything checked the result. Without a check it is the agent's claim.

## Outside actions

A push, a release, a deployment, a message: anything beyond the project folder.

- An agent asks with a `continuum-run` block in its answer. If it tries to act directly,
  Continuum's hook refuses and passes the command on.
- The person sees the exact command and allows it **once**.
- The worker commits "started", then runs it. Success and failure are recorded with the output.
- **If the result is lost** (crash, timeout, broken connection) the action is *unknown*. A
  `git push` is checked against the remote. Anything else is never run again until a person says
  whether it happened. Until then, no connected AI app may act outside that project, whether it
  was started here or in its own window.
- The same command for the same content of the project is the same action, whichever agent asks.

## After a crash

Agents end with the app: a small parent process stops them when the app's pipe closes. On the next
start the worker raises its epoch, so an old process can no longer write, marks actions that had
started as unknown, and takes up interrupted steps again (at most three times in a row).

## Schedules

Times are the computer's own and stay right when the clocks change. One occurrence is one job
(`UNIQUE (workflow_id, due_at)`). Missed occurrences are caught up once. If the earlier run is
unfinished, the new one is skipped, and the workflow says so. While something is scheduled, the app
starts when the person logs in.

## Limits

- **What is an outside action** is decided by a fixed table of commands. A script that sends
  something under an innocent name is not recognised. Codex runs without network, and Claude Code in
  its sandbox where the system has one. Elsewhere Claude Code and OpenCode run only a fixed list of
  test and build commands, and a project's own test script can still do anything.
- Codex applies Continuum's hook only after the person approved it once with `/hooks`. Its sandbox
  still has no network before that.
- Tools of other MCP servers that act outside are refused; the app cannot run them for the agent.
- A command that contains a recognised key or password is refused, because it would be stored.
- The key in `$CONTINUUM_HOME/app` keeps out web pages and other users of the computer. It does not
  keep out a hostile program running as the same person.
- The app edits the project folder itself, one job at a time per project. It does not know whether
  the person is editing there too.
- Long conversations are shortened to about 60,000 characters for the agent, which is told so and
  given a file with all of it.

---

_Continuum is proprietary and confidential. © 2026 the Continuum copyright holder. All rights reserved. See [LICENSE](../LICENSE)._
