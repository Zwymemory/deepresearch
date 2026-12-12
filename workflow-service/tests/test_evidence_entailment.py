"""CHECK7 logical coverage and transport; fixtures do not measure live model accuracy."""

import copy
import hashlib
import json
from pathlib import Path

import httpx
import pytest

from deepresearch_workflow.agent_model import AgentModelFailure, OpenAIAgentModel
from deepresearch_workflow.agent_protocol import ModelRequest
from deepresearch_workflow.agent_verifier import ENTAILMENT_RELIABILITY_POLICY
from deepresearch_workflow.evidence_check import canonical, sha

from .test_agent_json_transport import envelope, json_settings
from .test_agent_verifier_reliability import scenario
from .test_evidence_coverage_flat import flat_fixture, full_capacity_followup_fixture


def run7(data, responses=None):
    return scenario(responses or [data[1]], fixture_data=data,
                    reliability_policy=ENTAILMENT_RELIABILITY_POLICY)


@pytest.mark.parametrize("invalid_inference", [False, True])
async def test_conjunction_failure_does_not_identify_which_condition_failed(invalid_inference):
    native, wire, _ = flat_fixture()
    text = ("An update succeeds only when the caller matches AND the record is editable "
            "AND its deadline is valid. Editable expired records may be transferred.")
    native["evidence"][0]["snapshot"] = {"text": text, "sha256": sha(text)}
    native["claims"][0]["text"] = (
        "An update failure means the deadline expired, and any record may be transferred."
        if invalid_inference else
        "An update requires matching caller, editable record and valid deadline; "
        "only editable expired records are eligible for transfer."
    )
    if invalid_inference:
        wire["factual_coverage"]["claim-controlled"] = {
            "status": "partial", "unverified_parts": [
                "Failure does not uniquely establish deadline expiry.",
                "Transfer still requires the editable guard.",
            ],
        }
    run = run7((native, wire, sha(canonical(native))))
    result = await run.check()
    relation = result["proposal"]["claims"][0]["relations"][0]
    assert relation["relation"] == ("insufficient" if invalid_inference else "supports")
    assert "failure proves A failed" in run.calls[0].instruction
    assert "ALL state/time/actor guards, quantifiers and causal direction" in (
        run.calls[0].instruction
    )
    assert "source-compatible counterexample" in run.calls[0].instruction
    if invalid_inference:
        assert "Failure does not uniquely" in result["follow_up_actions"][0]["query"]


@pytest.mark.parametrize("invalid_negative", [False, True])
async def test_absent_guarantee_is_not_an_impossibility_claim(invalid_negative):
    native, wire, _ = flat_fixture()
    text = ("Completed receipts replay the saved result. If an earlier owner left an "
            "executing receipt, recovery reports unknown. External action and receipt "
            "persistence are not one transaction; atomic recovery is not guaranteed.")
    native["evidence"][0]["snapshot"] = {"text": text, "sha256": sha(text)}
    native["claims"][0]["text"] = (
        "No other recovery layer can ever recover the lost result." if invalid_negative else
        "The document describes completed receipt replay and unknown recovery for an "
        "earlier executing receipt; atomic external-action recovery is not guaranteed."
    )
    if invalid_negative:
        wire["factual_coverage"]["claim-controlled"] = {
            "status": "partial", "unverified_parts": [
                "The original does not establish impossibility across every recovery layer."
            ],
        }
    run = run7((native, wire, sha(canonical(native))))
    result = await run.check()
    assert result["proposal"]["claims"][0]["relations"][0]["relation"] == (
        "insufficient" if invalid_negative else "supports"
    )
    assert "'Not guaranteed/tested/described' does not establish" in run.calls[0].instruction
    assert "impossible/never/cannot" in run.calls[0].instruction


async def test_explicit_negative_fact_may_be_supported_and_refutation_is_preserved():
    native, wire, _ = flat_fixture(second_source="A retained result is available on recovery.")
    text = "This layer cannot reverse a request already accepted by the external provider."
    native["evidence"][0]["snapshot"] = {"text": text, "sha256": sha(text)}
    native["claims"][0]["text"] = text
    source_id = native["evidence"][1]["evidence_id"]
    wire["claims"]["claim-controlled"]["relations"][source_id]["relation"] = "refutes"
    result = await run7((native, wire, sha(canonical(native)))).check()
    assert [r["relation"] for r in result["proposal"]["claims"][0]["relations"]] == [
        "supports", "refutes"
    ]


async def test_full_capacity_fresh_and_repair_preserve_all_gates_under_instruction_limit():
    data = full_capacity_followup_fixture()
    invalid = copy.deepcopy(data[1])
    invalid.pop("factual_coverage")
    run = run7(data, [invalid, data[1]])
    first = await run.check()
    assert await run.check() == first
    assert len(run.calls) == 2 and first["verifier_repair"]["status"] == "VALIDATED"
    for request in run.calls:
        ModelRequest.model_validate(request.model_dump(by_alias=True))
        assert len(request.instruction) <= 11550
        assert "ENTAILMENT AUDIT" in request.instruction
        assert "UNION AND PROOF LEVEL" in request.instruction
        assert "rejection on A OR B does not establish A implies B" in request.instruction
        assert request.max_output_tokens == 4096
        assert request.request_binding["factual_coverage_projection"] == (
            "supports-to-insufficient/1"
        )


async def test_policy6_exact_prompt_wire_and_identity_unchanged_for_fresh_and_repair():
    witness = json.loads((Path(__file__).parent / "fixtures" /
                          "verifier-policy6-wire-witness.json").read_text())["memory-reliability/6"]
    data = flat_fixture()
    invalid = copy.deepcopy(data[1])
    invalid.pop("factual_coverage")
    run = scenario([invalid, data[1]], fixture_data=data,
                   reliability_policy="memory-reliability/6")
    await run.check()
    adapter = OpenAIAgentModel(json_settings(), None)
    for request, expected in zip(run.calls, witness, strict=True):
        prepared = adapter.prepare(request)
        assert hashlib.sha256(prepared.wire).hexdigest() == expected["wire_sha256"]
        assert hashlib.sha256(prepared.identity).hexdigest() == expected["identity_sha256"]
        assert hashlib.sha256(request.instruction.encode()).hexdigest() == (
            expected["instruction_sha256"]
        )
        body = json.loads(prepared.wire)
        assert body["thinking"] == {"type": "disabled"}
        assert "reasoning_effort" not in body


async def prepared_request():
    run = run7(flat_fixture())
    await run.check()
    return run.calls[0]


@pytest.mark.parametrize("mutation", [
    "none", "legacy_policy", "missing_policy", "decision_name", "wrong_instruction",
    "function_transport", "other_model", "other_base",
])
async def test_thinking_is_narrowly_bound_to_new_official_json_check(mutation):
    request = await prepared_request()
    settings = json_settings()
    if mutation == "legacy_policy":
        request.request_binding["memory_reliability_policy"] = "memory-reliability/6"
    elif mutation == "missing_policy":
        request.request_binding.pop("memory_reliability_policy")
    elif mutation == "decision_name":
        request = request.model_copy(update={"name": "AgentDecision", "max_output_tokens": 1024})
    elif mutation == "wrong_instruction":
        request.request_binding["instruction_policy"] = "agent-obligation-instruction/3"
    elif mutation == "function_transport":
        settings.agent_result_transport = "function_call"
    elif mutation == "other_model":
        settings.agent_result_transport = "function_call"
        settings.model_name = "deepseek-v4-pro"
    elif mutation == "other_base":
        settings.agent_result_transport = "function_call"
        settings.openai_base_url = "https://fixture.invalid"
    prepared = OpenAIAgentModel(settings, None).prepare(request)
    body = json.loads(prepared.wire)
    assert body["thinking"] == {"type": "enabled" if mutation == "none" else "disabled"}
    assert body.get("reasoning_effort") == ("low" if mutation == "none" else None)
    assert prepared.timeout_seconds == (30.0 if mutation == "none" else None)
    assert body["max_tokens"] == request.max_output_tokens
    identity = json.loads(prepared.identity)
    assert identity["wire_sha256"] == hashlib.sha256(prepared.wire).hexdigest()
    assert identity["request"]["request_binding"] == request.request_binding


async def test_thinking_content_is_never_retained_as_result_or_usage_metadata():
    request = await prepared_request()
    response = envelope('{"claims":{},"factual_coverage":{},"follow_up_actions":[]}')
    response["choices"][0]["message"]["reasoning_content"] = "PRIVATE_REASONING_NOT_FOR_RECEIPTS"
    response["usage"] = {"prompt_tokens": 123, "completion_tokens": 400,
                         "completion_tokens_details": {"reasoning_tokens": 321}}
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json=response)
    )) as client:
        result = await OpenAIAgentModel(json_settings(), client).invoke(request)
    assert result.input_tokens == 123 and result.output_tokens == 400
    assert "PRIVATE_REASONING" not in result.model_dump_json()
    assert "reasoning_content" not in result.model_dump_json()


@pytest.mark.parametrize("failure", ["length", "timeout"])
async def test_thinking_truncation_and_timeout_fail_closed_without_semantic_retry(failure):
    request = await prepared_request()
    calls = []

    def transport(sent):
        calls.append(sent)
        if failure == "timeout":
            raise httpx.ReadTimeout("controlled timeout")
        response = envelope("{}")
        response["choices"][0]["finish_reason"] = "length"
        response["choices"][0]["message"]["reasoning_content"] = "PRIVATE_REASONING"
        return httpx.Response(200, json=response)

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(AgentModelFailure) as error:
            await OpenAIAgentModel(json_settings(), client).invoke(request)
    assert error.value.error_class == (
        "output_truncated" if failure == "length" else "transport_timeout"
    )
    assert not error.value.retryable and len(calls) == 1


@pytest.mark.parametrize("policy", ["memory-reliability/6", "memory-reliability/7"])
async def test_check7_only_timeout_is_frozen_and_body_identity_and_global_setting_unchanged(policy):
    request = await prepared_request()
    request.request_binding["memory_reliability_policy"] = policy
    settings = json_settings()
    sent = []

    def transport(value):
        sent.append(value)
        return httpx.Response(200, json=envelope("{}"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        adapter = OpenAIAgentModel(settings, client)
        prepared = adapter.prepare(request)
        assert settings.http_timeout_seconds == 20.0
        if policy.endswith("/7"):
            settings.http_timeout_seconds = 55.0
        await adapter.invoke_prepared(request, prepared)
    assert sent[0].content == prepared.wire
    assert hashlib.sha256(sent[0].content).hexdigest() == json.loads(
        prepared.identity
    )["wire_sha256"]
    expected = 30.0 if policy.endswith("/7") else 20.0
    assert set(sent[0].extensions["timeout"].values()) == {expected}
