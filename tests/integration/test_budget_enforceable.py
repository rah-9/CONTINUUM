# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""The spending cap is always enforceable (R9, D-054).

Every run has ``max_cost_usd``. A model whose cost Continuum cannot know would let a run
spend past it unnoticed, so:

* up front, a profile without a complete price snapshot is not deployable unless its
  adapter reports cost itself (an explicit price of 0, a free model, is a known price);
* mid-run, a *successful* call whose cost still comes back unknown stops the run with
  ``budget_unenforceable`` instead of continuing blind. Failed provider calls keep their
  usage flagged unknown, as before, and do not stop the run (fallback must still work).
"""

from decimal import Decimal

from continuum.core.state import RunStatus
from continuum.models.base import ModelEndpoint, Price

FREE = Price(input_per_million_usd=Decimal(0), output_per_million_usd=Decimal(0),
             as_of="2026-12-01")


def _events(lab, run_id, kind):
    with lab.store.read() as q:
        return [e for e in q.events(run_id) if e.type.value == kind]


def _reprofile(lab, alias, **update):
    ep = lab.router.get(alias)
    lab.router._endpoints[alias] = ModelEndpoint(profile=ep.profile.model_copy(update=update),
                                                 adapter=ep.adapter)


class _NoCost:
    """Wraps an adapter: same answers, but the provider omits cost (and maybe tokens)."""

    def __init__(self, inner, *, drop_tokens=False):
        self.inner, self.drop_tokens = inner, drop_tokens

    def __getattr__(self, name):
        return getattr(self.inner, name)

    async def complete(self, **kw):
        response = await self.inner.complete(**kw)
        drop = {"cost_usd": None}
        if self.drop_tokens:
            drop |= {"input_tokens": None, "output_tokens": None}
        return response.model_copy(update={"usage": response.usage.model_copy(update=drop)})


def test_unpriced_profile_is_skipped_for_a_priced_fallback(make_lab):
    lab = make_lab("csv_normalize_categories")
    _reprofile(lab, "A", reports_cost=False, price=Price())
    result = lab.runtime.start(lab.definition.spec)
    assert result.status == RunStatus.COMPLETED
    [session] = _events(lab, result.run_id, "ModelSessionStarted")
    assert session.payload["model_alias"] == "B"
    assert lab.adapters["A"].calls == 0  # never spent anything on the unpriced model


def test_no_priced_model_fails_explicitly_before_any_call(make_lab):
    lab = make_lab("csv_normalize_categories")
    for alias in ("A", "B", "C"):
        _reprofile(lab, alias, reports_cost=False, price=Price())
    result = lab.runtime.start(lab.definition.spec)
    assert result.status == RunStatus.FAILED
    assert result.failure_code == "models_exhausted"
    assert "unpriced" in (result.message or "") or any(
        "unpriced" in e.payload.get("reason", "") for e in _events(lab, result.run_id,
                                                                   "RunFailed"))
    assert sum(a.calls for a in lab.adapters.values()) == 0


def test_explicitly_free_model_is_priced_and_runs(make_lab):
    lab = make_lab("csv_normalize_categories")
    for alias in ("A", "B", "C"):
        _reprofile(lab, alias, reports_cost=False, price=FREE)
        ep = lab.router.get(alias)
        lab.router._endpoints[alias] = ModelEndpoint(profile=ep.profile,
                                                     adapter=_NoCost(ep.adapter))
    result = lab.runtime.start(lab.definition.spec)
    assert result.status == RunStatus.COMPLETED
    with lab.store.read() as q:
        usage = q.usage(result.run_id)
    assert usage.cost_known_usd == 0 and not usage.has_unpriced_usage


def test_successful_call_with_unknown_cost_stops_the_run(make_lab):
    lab = make_lab("csv_normalize_categories")
    ep = lab.router.get("A")
    # Priced profile, but the provider omits token counts, so cost cannot be computed.
    lab.router._endpoints["A"] = ModelEndpoint(
        profile=ep.profile.model_copy(update={"reports_cost": False, "price": FREE}),
        adapter=_NoCost(ep.adapter, drop_tokens=True))
    result = lab.runtime.start(lab.definition.spec)
    assert result.status == RunStatus.FAILED
    assert result.failure_code == "budget_unenforceable"
    [exceeded] = _events(lab, result.run_id, "BudgetExceeded")
    assert exceeded.payload["budget"] == "max_cost_usd"
    assert exceeded.payload["observed"] == "unknown"
    assert lab.adapters["A"].calls == 1  # stopped after the first blind call


def test_unbilled_provider_rejections_still_hand_off(make_lab):
    from continuum.models.base import ModelError
    from continuum_lab.harness import ModelFaults

    faults = ModelFaults(fail_always={"A": ModelError("provider_unavailable")})
    lab = make_lab("csv_normalize_categories", model_faults=faults)
    result = lab.runtime.start(lab.definition.spec)
    assert result.status == RunStatus.COMPLETED  # fallback still works
    with lab.store.read() as q:
        usage = q.usage(result.run_id)
    assert usage.model_calls == lab.adapters["A"].calls + lab.adapters["B"].calls
    assert not usage.has_unpriced_usage  # known zero, still counted as calls


class _BilledTimeout:
    """A provider call that timed out after it may have been billed: usage unknown."""

    def __init__(self, inner):
        self.inner, self.calls = inner, 0

    def __getattr__(self, name):
        return getattr(self.inner, name)

    async def complete(self, **kw):
        from continuum.models.base import ModelError, Usage

        self.calls += 1
        raise ModelError("timeout", "read timed out", usage=Usage())


def test_failed_call_that_may_have_been_billed_stops_the_run(make_lab):
    lab = make_lab("csv_normalize_categories")
    ep = lab.router.get("A")
    blind = _BilledTimeout(ep.adapter)
    lab.router._endpoints["A"] = ModelEndpoint(profile=ep.profile, adapter=blind)
    result = lab.runtime.start(lab.definition.spec)
    assert result.status == RunStatus.FAILED
    assert result.failure_code == "budget_unenforceable"
    assert blind.calls == 1  # no same-provider retry and no fallback while blind
    assert lab.adapters["B"].calls == 0
    with lab.store.read() as q:
        assert q.usage(result.run_id).has_unpriced_usage  # the failure stays visible


def test_billed_failure_with_reported_usage_is_priced_and_continues(make_lab):
    """A malformed answer still carries the provider's token counts: it is priced and
    the run goes on (the usage is not thrown away with the unusable content)."""
    from continuum.models.base import ModelError, Usage
    from continuum_lab.harness import ModelFaults

    billed = ModelError("invalid_tool_output", "tool arguments are not JSON",
                        usage=Usage(input_tokens=100, output_tokens=20, source="reported"))
    lab = make_lab("csv_normalize_categories",
                   model_faults=ModelFaults(errors={"A": {1: billed}}))
    for alias in ("A", "B", "C"):
        _reprofile(lab, alias, price=Price(input_per_million_usd=Decimal(1),
                                           output_per_million_usd=Decimal(5)))
    result = lab.runtime.start(lab.definition.spec)
    assert result.status == RunStatus.COMPLETED
    [failed] = _events(lab, result.run_id, "ModelCallFailed")
    assert failed.payload["usage"]["cost_usd"] is not None


def test_negative_prices_are_rejected():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Price(input_per_million_usd=Decimal(-1), output_per_million_usd=Decimal(1))
    with pytest.raises(ValidationError):
        Price(input_per_million_usd=Decimal(1), output_per_million_usd=Decimal("-0.01"))
    assert FREE.input_per_million_usd == 0  # zero (free) stays valid


def test_fake_profile_declares_it_reports_cost():
    from continuum.models.fake import fake_profile

    fake_profile("A").check_deployable()
    assert fake_profile("A").reports_cost is True


def test_unpriced_profile_reason_names_the_fix():
    import pytest

    from continuum.core.errors import UnsupportedCapabilityError
    from continuum.models.fake import fake_profile

    bare = fake_profile("A").model_copy(update={"reports_cost": False})
    with pytest.raises(UnsupportedCapabilityError, match="price"):
        bare.check_deployable()
    bare.model_copy(update={"price": FREE}).check_deployable()  # free is fine
