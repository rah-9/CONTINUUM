# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""Authorized re-dispatches respect the unresolved-effect gate and the dedupe window.

* I4 / R8: no new side-effecting attempt while *another* effect is unresolved, including
  human-authorized at-risk retries and approved actions (they go through
  ``ToolGateway.dispatch_authorized``, not ``propose``).
* R5 / R6: an automatic same-key retry is relied upon only when the whole dispatch,
  up to the tool's timeout, fits inside the documented idempotency retention.
"""

from dataclasses import replace

from continuum.core.state import ActionStatus, RunStatus

NORM = {"source": "inputs/customers.csv", "output": "artifacts/normalized.csv",
        "lowercase_columns": ["email"]}
PUT = {"object_path": "uploads/customers.csv", "artifact_ref": "artifacts/normalized.csv"}
SEND = {"recipient": "ops@example.com", "slot": "upload_done",
        "body": "Customer list uploaded to uploads/customers.csv"}


def _status(lab, action_id):
    with lab.store.read() as q:
        return q.action(action_id).status


def _at_risk_retry_with_other_effect_unresolved(lab):
    """store.put authorized for an at-risk retry, while message.send is unknown."""
    ctx = lab.open_run()
    gw = lab.runtime.gateway
    assert gw.propose(ctx, "csv.normalize", NORM, caller="model",
                      milestone_id="m1").status == "ok"
    lab.env.store.script("put", "drop_before_commit")
    put = gw.propose(ctx, "store.put", PUT, caller="model", milestone_id="m2")
    assert put.status == "unknown"
    lab.runtime.resolve_action(ctx.run_id, put.action_id, "retry_at_risk", actor="ops",
                               reason="console shows nothing")
    assert _status(lab, put.action_id) == ActionStatus.AUTHORIZED
    ctx = replace(ctx, lease=lab.runtime.leases.acquire(ctx.run_id, "ctl-1"))  # it released
    lab.env.messages.script("send", "commit_then_drop")
    send = gw.propose(ctx, "message.send", SEND, caller="model", milestone_id="m3")
    assert send.status == "unknown"  # opaque provider: only a human can settle this
    return ctx, put.action_id, send.action_id


def test_at_risk_retry_is_not_dispatched_while_another_effect_is_unresolved(make_lab):
    lab = make_lab("upload_and_notify", msg_mode="opaque")
    ctx, put_id, send_id = _at_risk_retry_with_other_effect_unresolved(lab)
    lab.runtime.leases.release(ctx.lease)

    result = lab.new_runtime().resume(ctx.run_id)

    assert result.status == RunStatus.AWAITING_RECONCILIATION
    assert _status(lab, send_id) == ActionStatus.NEEDS_HUMAN
    assert _status(lab, put_id) == ActionStatus.AUTHORIZED  # still waiting, not sent
    assert len(lab.env.store.attempts_log()) == 1  # the at-risk retry never went out


def test_gateway_refuses_authorized_write_while_another_effect_is_unresolved(make_lab):
    lab = make_lab("upload_and_notify", msg_mode="opaque")
    ctx, put_id, send_id = _at_risk_retry_with_other_effect_unresolved(lab)

    out = lab.runtime.gateway.dispatch_authorized(ctx, put_id, actor="runtime:ctl-1",
                                                  retry_reason="authorized_retry")

    assert out.status == "blocked" and out.code == "blocked_unresolved"
    assert out.action_id == send_id
    assert _status(lab, put_id) == ActionStatus.AUTHORIZED
    assert len(lab.env.store.attempts_log()) == 1


def test_at_risk_retry_proceeds_once_the_other_effect_is_resolved(make_lab):
    lab = make_lab("upload_and_notify", msg_mode="opaque")
    ctx, put_id, send_id = _at_risk_retry_with_other_effect_unresolved(lab)
    lab.runtime.resolve_action(ctx.run_id, send_id, "confirmed", actor="ops",
                               reason="seen in provider console", evidence_ref="receipt:m-1")
    lab.runtime.leases.release(ctx.lease)

    result = lab.new_runtime().resume(ctx.run_id)

    assert result.status == RunStatus.COMPLETED
    assert _status(lab, put_id) == ActionStatus.CONFIRMED
    assert lab.env.store.commits_for("uploads/customers.csv") == 1


def test_same_key_retry_needs_the_whole_dispatch_inside_retention(make_lab):
    # Retention 30s, tool timeout 20s. 15s after the ambiguous attempt the key is still
    # inside the window, but a retry may take up to 20s and land after it closes.
    lab = make_lab("inventory_upload_v1", store_mode="deduped", retention_seconds=30)
    lab.env.store.script("put", "drop_before_commit")

    class LateReconcile:
        def checkpoint(self, boundary, **ctx):
            if boundary == "after_action_outcome_commit" and ctx.get("status") == "unknown":
                lab.clock.advance(15)

    lab.runtime.gateway.faults = LateReconcile()
    result = lab.runtime.start(lab.definition.spec)

    assert result.status == RunStatus.AWAITING_RECONCILIATION
    assert len(lab.env.store.attempts_log()) == 1  # no retry the window cannot cover


def test_same_key_retry_still_used_when_window_covers_the_dispatch(make_lab):
    lab = make_lab("inventory_upload_v1", store_mode="deduped", retention_seconds=30)
    lab.env.store.script("put", "drop_before_commit")

    class EarlyReconcile:
        def checkpoint(self, boundary, **ctx):
            if boundary == "after_action_outcome_commit" and ctx.get("status") == "unknown":
                lab.clock.advance(5)  # 5 + 20 < 30

    lab.runtime.gateway.faults = EarlyReconcile()
    result = lab.runtime.start(lab.definition.spec)

    assert result.status == RunStatus.COMPLETED
    assert len(lab.env.store.attempts_log()) == 2
    assert lab.env.store.commits_for("uploads/inventory.csv") == 1


# ---- the same-key retry exemption is validated, and re-checked at dispatch ------------

def _put_unknown(lab, ctx, path="uploads/inventory.csv", milestone="m2"):
    gw = lab.runtime.gateway
    lab.env.store.script("put", "drop_before_commit")
    out = gw.propose(ctx, "store.put", {"object_path": path,
                                        "artifact_ref": "artifacts/normalized.csv"},
                     caller="model", milestone_id=milestone)
    assert out.status == "unknown"
    return out.action_id


def _normalized(lab):
    ctx = lab.open_run()
    assert lab.runtime.gateway.propose(ctx, "csv.normalize", {
        "source": "inputs/inventory.csv", "output": "artifacts/normalized.csv",
        "lowercase_columns": []}, caller="model", milestone_id="m1").status == "ok"
    return ctx


def _slow_second_put(lab, seconds):
    seen = {"puts": 0}

    class SlowBeforeDispatch:
        def checkpoint(self, boundary, **ctx):
            if boundary == "before_dispatch" and ctx.get("tool") == "store.put":
                seen["puts"] += 1
                if seen["puts"] == 2:
                    lab.clock.advance(seconds)

    lab.runtime.gateway.faults = SlowBeforeDispatch()


def _put_attempts(lab, run_id):
    [put] = [a for a in _all(lab, run_id) if a.tool_name == "store.put"]
    with lab.store.read() as q:
        return put, [a.status for a in q.attempts(put.action_id)]


def test_retry_is_not_sent_when_the_window_closes_before_dispatch(make_lab):
    """Codex's review case: the deadline is enforced at the dispatch boundary, not only
    when the reconciler decides (retention 30s, timeout 20s, 12s lost before invoke)."""
    lab = make_lab("inventory_upload_v1", store_mode="deduped", retention_seconds=30)
    lab.env.store.script("put", "drop_before_commit")
    _slow_second_put(lab, 12)

    result = lab.runtime.start(lab.definition.spec)

    assert result.status == RunStatus.AWAITING_RECONCILIATION
    assert len(lab.env.store.attempts_log()) == 1  # the late retry never went out
    put, attempts = _put_attempts(lab, result.run_id)
    assert put.status == ActionStatus.NEEDS_HUMAN  # never failed_clean
    assert attempts == ["ambiguous", "ambiguous"]


def test_retry_delayed_past_lease_and_window_is_not_sent_and_recovers_safely(make_lab):
    """Exactly Codex's reproduction (31s): the lease expires too. Nothing is sent; the
    next controller classifies the started attempt and asks a human."""
    lab = make_lab("inventory_upload_v1", store_mode="deduped", retention_seconds=30)
    lab.env.store.script("put", "drop_before_commit")
    _slow_second_put(lab, 31)

    first = lab.runtime.start(lab.definition.spec)
    assert len(lab.env.store.attempts_log()) == 1

    again = lab.new_runtime().resume(first.run_id)

    assert again.status == RunStatus.AWAITING_RECONCILIATION
    assert len(lab.env.store.attempts_log()) == 1
    put, _ = _put_attempts(lab, first.run_id)
    assert put.status == ActionStatus.NEEDS_HUMAN


def _all(lab, run_id):
    with lab.store.read() as q:
        return q.actions(run_id)


def test_same_key_retry_is_refused_for_a_confirmed_action(make_lab):
    lab = make_lab("inventory_upload_v1", store_mode="deduped")
    ctx = _normalized(lab)
    ok = lab.runtime.gateway.propose(ctx, "store.put", {
        "object_path": "uploads/inventory.csv", "artifact_ref": "artifacts/normalized.csv"},
        caller="model", milestone_id="m2")
    assert ok.status == "ok"
    out = lab.runtime.gateway.dispatch_authorized(ctx, ok.action_id, actor="t",
                                                  same_key_retry=True)
    assert out.status == "rejected" and out.code == "same_key_retry_refused"
    assert len(lab.env.store.attempts_log()) == 1


def test_same_key_retry_is_refused_without_an_idempotency_contract(make_lab):
    lab = make_lab("notify_opaque")
    lab.env.messages.script("send", "commit_then_drop")
    ctx = lab.open_run()
    send = lab.runtime.gateway.propose(ctx, "message.send", {
        "recipient": "alice@example.com", "slot": lab.definition.plan[0].args["slot"],
        "body": lab.definition.plan[0].args["body"]},
        caller="model", milestone_id=lab.definition.plan[0].milestone)
    assert send.status == "unknown"
    out = lab.runtime.gateway.dispatch_authorized(ctx, send.action_id, actor="t",
                                                  same_key_retry=True)
    assert out.status == "rejected" and out.code == "same_key_retry_refused"
    assert len(lab.env.messages.attempts_log()) == 1
    assert _status(lab, send.action_id) == ActionStatus.UNKNOWN


def test_same_key_retry_is_refused_once_retention_cannot_cover_it(make_lab):
    lab = make_lab("inventory_upload_v1", store_mode="deduped", retention_seconds=30)
    ctx = _normalized(lab)
    put_id = _put_unknown(lab, ctx)
    lab.clock.advance(11)  # 11 + 20 > 30
    out = lab.runtime.gateway.dispatch_authorized(ctx, put_id, actor="t",
                                                  same_key_retry=True)
    assert out.status == "rejected" and out.code == "same_key_retry_refused"
    assert len(lab.env.store.attempts_log()) == 1
    assert _status(lab, put_id) == ActionStatus.UNKNOWN


def test_two_unknown_idempotent_actions_both_resolve_by_same_key_retry(make_lab):
    """Two unknown same-key-retryable writes must not block each other (no deadlock)."""
    from continuum.core.canonical import digest
    from continuum.core.events import (
        ActionAttemptAmbiguous,
        ActionAttemptStarted,
        ActionAuthorized,
        ActionProposed,
        make_event,
    )
    from continuum.core.ledger import idempotency_key

    lab = make_lab("csv_upload_two_copies", store_mode="deduped")
    ctx = _normalized(lab)
    first = _put_unknown(lab, ctx, "uploads/primary.csv", "m2")
    with lab.store.read() as q:
        a1 = q.action(first)
    # A second unknown write, as a crash of an earlier owner could leave it.
    args = {**a1.args_json, "object_path": "uploads/archive/primary.csv"}
    second, key = "act_second", idempotency_key(ctx.run_id, "act_second")
    lab.store.append(ctx.run_id, ctx.lease.fence, [
        make_event(ActionProposed(action_id=second, milestone_id="m3",
                                  operation_key="m3:store.put:uploads/archive/primary.csv",
                                  tool_name="store.put", manifest_version="1", effect="write",
                                  caller="model", args=args, args_sha256=digest(args)),
                   actor="test"),
        make_event(ActionAuthorized(action_id=second, idempotency_key=key), actor="test"),
        make_event(ActionAttemptStarted(action_id=second, attempt_no=1,
                                        owner_epoch=ctx.lease.epoch), actor="test"),
        make_event(ActionAttemptAmbiguous(action_id=second, attempt_no=1,
                                          error_code="crash"), actor="test")])

    report = lab.runtime.reconciler.reconcile(ctx)

    assert sorted(report.retried) == sorted([first, second])
    assert report.resolved
    assert _status(lab, first) == _status(lab, second) == ActionStatus.CONFIRMED
    assert lab.env.store.commits_for("uploads/primary.csv") == 1
    assert lab.env.store.commits_for("uploads/archive/primary.csv") == 1
