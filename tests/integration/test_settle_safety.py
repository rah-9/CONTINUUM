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
