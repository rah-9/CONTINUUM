# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""Finding things in the project's memory, asked and unasked (D-058)."""

from __future__ import annotations

import io
import json
import subprocess

import pytest

from continuum.coding import embed, hooks, spool
from continuum.coding.service import CodingContinuity
from continuum.coding.transcript import Message
from continuum.core.errors import NotFoundError
from continuum.core.ids import RandomIds


@pytest.fixture
def coding(store, clock):
    return CodingContinuity(store, clock=clock, ids=RandomIds())


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "shop"
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    return str(path)


def _say(coding, repo, chat, *texts, app="claude-code"):
    return coding.capture(repo, [Message("user", t) for t in texts], source=app,
                          chat_id=chat)["session_id"]


NOISE = [f"Please also look at the {a} {b} page, it looks odd on small screens."
         for a in ("billing", "invoice", "orders", "profile", "search")
         for b in ("summary", "detail", "print", "archive")]


def _history(coding, repo):
    _say(coding, repo, "old", "Build the export service.",
         "The export endpoint must allow at most 40 requests per minute per customer.", *NOISE,
         "Deployment happens from the release branch only.")


def test_a_question_in_plain_words_finds_the_statement(coding, repo):
    """The old search wanted every word of the question in one message, and otherwise counted
    words without knowing that "what" and "the" say nothing."""
    _history(coding, repo)
    out = coding.recall("What was the limit we agreed on for how many requests the export "
                        "endpoint may get?", repo_path=repo)
    assert "40 requests" in out["matches"][0]["text"]
    assert "release branch" in coding.recall("where do we deploy from",
                                             repo_path=repo)["matches"][0]["text"]


def test_every_session_of_the_project_is_searched_and_only_this_project(coding, repo, tmp_path):
    first = _say(coding, repo, "a", "The importer must keep the quokka column.")
    coding.close(first, agent="me", reason="finished")
    second = _say(coding, repo, "b", "Now build the report page.")
    assert first != second
    hit = coding.recall("quokka", repo_path=repo)
    assert hit["matches"][0]["session_id"] == first and hit["sessions_searched"] == 2
    assert coding.recall("quokka", session_id=second)["total_matches"] == 0
    other = tmp_path / "other"
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    with pytest.raises(NotFoundError):
        coding.recall("quokka", repo_path=str(other))


def test_a_replaced_value_is_found_and_marked(coding, repo):
    _say(coding, repo, "a", "Start the shop.", "The dev server uses port 4000.", *NOISE[:5],
         "Use port 5000 instead of port 4000 for the dev server.", "Go on with the cart.")
    hits = coding.recall("dev server port", repo_path=repo)["matches"]
    old = next(h for h in hits if h["text"] == "The dev server uses port 4000.")
    new = next(h for h in hits if "5000" in h["text"])
    assert "5000" in old["replaced_by"]["text"] and "replaced_by" not in new


def test_meaning_finds_what_other_words_say(coding, repo, monkeypatch):
    _say(coding, repo, "a", "Start.", *NOISE[:6], "Customers complain that checkout is slow.")
    question = "which performance problems did buyers report"
    words = {"buyers": "customers", "performance": "slow", "report": "complain"}
    assert not any("checkout" in m["text"]
                   for m in coding.recall(question, repo_path=repo)["matches"])
    monkeypatch.setattr(embed, "configured", lambda: embed.FakeEmbedder(words))
    out = coding.recall(question, repo_path=repo)
    assert "checkout" in out["matches"][0]["text"] and out["matches"][0]["matched"] == []
    assert out["total_matches"] == 0                    # no word of the question was found


def test_a_new_chat_is_reminded_of_what_an_earlier_one_holds(coding, repo):
    _history(coding, repo)
    ask = "Which limit of requests per minute did we agree for the export endpoint?"
    _say(coding, repo, "asked-before", f'"{ask}"')       # the question is not its answer
    [found] = coding.remind(repo, ask, chat_id="new")
    assert "40 requests per minute" in found["text"] and found["kind"] == "user"
    # not in the chat that said it, not twice, not on another subject, not on small talk
    assert coding.remind(repo, ask, chat_id="old") == []
    assert coding.remind(repo, ask, chat_id="new",
                         known={f"{found['session_id']}:{found['seq']}"}) == []
    for other in ("Which currency does the Norwegian webshop use for refunds?", "continue",
                  "ok thanks, go on", "Write a haiku about the export of tulips to Mars."):
        assert coding.remind(repo, other, chat_id="new") == [], other


def test_a_reminder_never_repeats_what_the_user_took_back(coding, repo):
    _say(coding, repo, "a", "Start the shop.", "The dev server uses port 4000.", *NOISE[:5],
         "Use port 5000 instead of port 4000 for the dev server.")
    found = coding.remind(repo, "Start the dev server on its port.", chat_id="new")
    assert found and all("5000" in f["text"] or "5000" in f["replaced_by"]["text"]
                         for f in found)
    withdrawn = Message("user", "Paint the walrus banner purple.", "w1",
                        "2026-10-19T10:00:00+00:00", abandoned=True)
    coding.capture(repo, [withdrawn], source="claude-code", chat_id="a", history=True)
    assert coding.remind(repo, "Paint the walrus banner.", chat_id="new") == []


@pytest.mark.parametrize(("app", "event"), [
    ("claude-code", "UserPromptSubmit"), ("codex", "UserPromptSubmit"),
    ("gemini-cli", "BeforeAgent"), ("opencode", "UserPromptSubmit"),
    ("cursor", "beforeSubmitPrompt")])
def test_each_app_gets_the_reminder_in_its_own_format(coding, repo, monkeypatch, tmp_path,
                                                      capsys, app, event):
    monkeypatch.setenv("CONTINUUM_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(hooks, "_with_sdk", lambda work: work(coding))
    monkeypatch.setattr(spool, "start_drainer", lambda: None)
    _history(coding, repo)
    payload = {"hook_event_name": event, "cwd": repo, "session_id": "new",
               "prompt": "How many requests per minute may the export endpoint get?"}

    def ask() -> str:
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
        assert hooks.main([app]) == 0
        payload["turn"] = "2"
        return capsys.readouterr().out

    out = ask()
    if app == "cursor":                       # cannot add to a message: its brief must do
        assert json.loads(out) == {"continue": True}
        return
    if app != "opencode":
        said = json.loads(out)["hookSpecificOutput"]
        assert said["hookEventName"] == event
        out = said["additionalContext"]
    assert "40 requests per minute" in out and "the user, " in out
    assert ask() == ""                                       # once per chat


def test_a_message_never_waits_for_or_fails_on_a_missing_database(repo, monkeypatch, tmp_path,
                                                                  capsys):
    monkeypatch.setenv("CONTINUUM_HOME", str(tmp_path / "home"))

    def down(work):
        raise RuntimeError("no database")

    monkeypatch.setattr(hooks, "_with_sdk", down)
    monkeypatch.setattr(spool, "start_drainer", lambda: None)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
        {"hook_event_name": "UserPromptSubmit", "cwd": repo, "session_id": "n",
         "prompt": "what about the export limit"})))
    assert hooks.main(["claude-code"]) == 0
    assert capsys.readouterr().out == "" and len(spool.pending()) == 1    # still recorded


def test_an_exact_code_beats_similar_ones(coding, repo):
    """Found by the long-chat benchmark: compared by their parts only, codes that share a
    part crowded out the one that was asked for."""
    codes = [f"ERR_{a}_{n}" for a in ("QUOTA", "TOKEN", "SHARD") for n in range(410, 430)]
    _say(coding, repo, "a", "Start.", *[f"The run stopped with {c}." for c in codes])
    _say(coding, repo, "a", *[f"Build E{n}hrz18 is broken." for n in range(3500, 3510)])
    for code in ("ERR_QUOTA_417", "ERR_SHARD_410", "E3504hrz18"):
        assert code in coding.recall(code, repo_path=repo)["matches"][0]["text"]
    coding.record_activity(repo, [
        {"v": 1, "app": "claude-code", "event": "PostToolUse", "chat": "a",
         "phase": "start_finish", "call_id": f"c{i}", "call_key": f"call:c{i}",
         "tool": "Bash", "kind": "shell", "server": None, "skill": None,
         "agent_id": None, "effect": "read",
         "input": {"command": f"run {i}"}, "status": "error", "exit_code": 1,
         "output": "err quota line\n" * 900 + f"ERR_DISK_{500 + i}\n" + "err disk end\n" * 900}
        for i in range(40)], source="claude-code", chat_id="a")
    hit = coding.recall("ERR_DISK_507", repo_path=repo)["matches"][0]
    assert "ERR_DISK_507" in hit["text"] and hit["blob"]
