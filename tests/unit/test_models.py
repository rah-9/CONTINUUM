# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
import asyncio
from types import SimpleNamespace

import pytest

from continuum.core.errors import UnsupportedCapabilityError
from continuum.models.base import CapabilityProfile, ModelError, Usage
from continuum.models.fake import ScriptedModelAdapter, fake_profile, text_response
from continuum.models.litellm_adapter import LiteLLMAdapter, _category


def _raw(tool_calls=None, content=None, usage=None, finish="stop"):
    msg = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason=finish)],
                           usage=usage)


def _call(cid, name, args):
    return SimpleNamespace(id=cid, function=SimpleNamespace(name=name, arguments=args))


def test_normalizes_multiple_tool_proposals_with_correlation_ids():
    raw = _raw([_call("c1", "file.read", '{"path": "a"}'), _call("c2", "store.head", "{}")])
    resp = LiteLLMAdapter("x")._normalize(raw)
    assert [p.provider_call_id for p in resp.message.tool_proposals] == ["c1", "c2"]
    assert resp.finish_reason == "tool_calls"
    assert resp.usage.source == "unknown" and resp.usage.cost_usd is None


@pytest.mark.parametrize("args", ["{not json", "[1, 2]"])
def test_malformed_tool_arguments_are_typed_errors_not_messages(args):
    with pytest.raises(ModelError) as exc:
        LiteLLMAdapter("x")._normalize(_raw([_call("c1", "file.read", args)]))
    assert exc.value.category == "invalid_tool_output"


@pytest.mark.parametrize(("name", "category"), [
    ("RateLimitError", "rate_limited"), ("ServiceUnavailableError", "provider_unavailable"),
    ("Timeout", "timeout"), ("ContextWindowExceededError", "context_overflow"),
    ("WeirdError", "unknown")])
def test_provider_errors_map_to_taxonomy(name, category):
    assert _category(type(name, (Exception,), {})()) == category


def test_retryable_categories():
    assert ModelError("rate_limited").retryable
    assert not ModelError("bad_request").retryable


def test_usage_rejects_negative_cost_and_keeps_unknown():
    with pytest.raises(ValueError):
        Usage(cost_usd="-1")
    assert Usage().source == "unknown"


def test_placeholder_or_toolless_profiles_are_rejected():
    with pytest.raises(UnsupportedCapabilityError):
        CapabilityProfile(alias="A", model_id="provider_a/exact-version",
                          context_window_tokens=0, max_output_tokens=0,
                          supports_native_tools=True).check_deployable()
    with pytest.raises(UnsupportedCapabilityError):
        fake_profile("A", supports_native_tools=False).check_deployable()
    fake_profile("A").check_deployable()


def test_scripted_adapter_returns_responses_then_raises_injected_errors():
    adapter = ScriptedModelAdapter([text_response("hi"), ModelError("timeout")])
    first = asyncio.run(adapter.complete(messages=[], tools=[], max_output_tokens=10,
                                         timeout_seconds=1))
    assert first.message.content == "hi"
    with pytest.raises(ModelError):
        asyncio.run(adapter.complete(messages=[], tools=[], max_output_tokens=10,
                                     timeout_seconds=1))


def test_cost_is_estimated_from_profile_price_never_invented():
    from decimal import Decimal

    from continuum.core.sessions import estimate_cost
    from continuum.models.base import Price

    priced = fake_profile("A").model_copy(update={"price": Price(
        input_per_million_usd=Decimal("3"), output_per_million_usd=Decimal("15"),
        as_of="2026-10-01")})
    out = estimate_cost(priced, Usage(input_tokens=1000, output_tokens=200, source="reported"))
    assert Decimal(out.cost_usd) == Decimal("0.006")
    assert out.source == "estimated"
    reported = Usage(input_tokens=1, output_tokens=1, cost_usd="0.5", source="reported")
    assert estimate_cost(priced, reported) == reported  # provider-reported cost wins
    assert estimate_cost(fake_profile("A"), Usage(input_tokens=1, output_tokens=1)).cost_usd \
        is None  # no price snapshot: stays unknown
    assert estimate_cost(priced, Usage()).cost_usd is None  # unknown tokens: stays unknown


def test_litellm_token_counter_falls_back_to_estimate():
    adapter = LiteLLMAdapter("no-such-provider/model")
    assert adapter.count_tokens("x" * 400) >= 1


# ---- usage on failures (D-054) ----------------------------------------------------------

def _billed_raw_with_bad_tool_args():
    call = SimpleNamespace(id="c1", function=SimpleNamespace(name="t", arguments="{not json"))
    msg = SimpleNamespace(content=None, tool_calls=[call])
    return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="tool_calls")],
                           usage=SimpleNamespace(prompt_tokens=120, completion_tokens=30))


def test_malformed_response_keeps_the_provider_reported_usage():
    with pytest.raises(ModelError) as info:
        LiteLLMAdapter("ollama/llama3")._normalize(_billed_raw_with_bad_tool_args())
    assert info.value.category == "invalid_tool_output"
    assert info.value.usage.input_tokens == 120 and info.value.usage.output_tokens == 30


def test_shape_error_keeps_usage_too():
    raw = SimpleNamespace(choices=[], usage=SimpleNamespace(prompt_tokens=7,
                                                            completion_tokens=0))
    with pytest.raises(ModelError) as info:
        LiteLLMAdapter("ollama/llama3")._normalize(raw)
    assert info.value.usage.input_tokens == 7


@pytest.mark.parametrize(("name", "billed_unknown"), [
    ("RateLimitError", False), ("ServiceUnavailableError", False),
    ("BadRequestError", False), ("ContextWindowExceededError", False),
    ("Timeout", True), ("APIConnectionError", True), ("InternalServerError", True),
])
def test_rejections_before_generation_are_known_zero(name, billed_unknown):
    from continuum.models.litellm_adapter import _failure_usage

    usage = _failure_usage(type(name, (Exception,), {})())
    if billed_unknown:
        assert usage.source == "unknown" and usage.cost_usd is None
    else:
        assert usage == Usage.not_billed()


def test_fake_injected_errors_are_not_billed_unless_given_usage():
    from continuum.models.fake import _unsent

    assert _unsent(ModelError("provider_unavailable")).usage.source == "not_billed"
    given = Usage(input_tokens=5, output_tokens=1, source="reported")
    assert _unsent(ModelError("invalid_tool_output", usage=given)).usage == given
