"""Controlled HTTP/ledger tests; no live provider or factual accuracy claims."""

import copy
import hashlib
import json
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from deepresearch_workflow.agent_budget import AgentBudgetGateway, canonical
from deepresearch_workflow.agent_identity import DIRECT_BINDING_FIELDS, DIRECT_POLICY
from deepresearch_workflow.agent_model import AgentModelFailure, OpenAIAgentModel
from deepresearch_workflow.agent_protocol import AgentRunBudget, ModelRequest
from deepresearch_workflow.agent_verifier import MINIMAL_RELIABILITY_POLICY
from deepresearch_workflow.graph import ModelCallError, WorkflowExecutionError
from tests.test_agent_json_transport import envelope, json_settings
from tests.test_agent_verifier_reliability import FailureLedger, scenario
from tests.test_evidence_coverage_flat import (
    flat_fixture,
    full_capacity_followup_fixture,
)

POLICY = "memory-reliability/8"


def request8(name="AgentDecision"):
    contract = {
        "AgentDecision": {"context_encoding": "shared-context-values/1"},
        "ClaimDraftCuration": {"draft_contract": "claim-draft-curation/1"},
        "EvidenceCheck": {"factual_coverage_encoding": "claim-factual-coverage-map/1"},
        "ProjectContextSummary": {"summary_contract": "project-context-summary/1"},
    }[name]
    return ModelRequest(
        name=name,
        instruction="Controlled native request.",
        payload={},
        schema={"type": "object"},
        request_binding={
            "memory_reliability_policy": POLICY,
            "instruction_policy": "agent-obligation-instruction/4",
            **contract,
        },
    )


def gateway(client, ledger):
    return AgentBudgetGateway(
        run_id="run",
        claim_token="claim",
        ledger=ledger,
        model=OpenAIAgentModel(json_settings(), client),
        guard=AsyncMock(),
        budget=AgentRunBudget(runtime="agent"),
    )


@pytest.mark.parametrize(
    "name,role,purpose",
    [
        ("AgentDecision", "decision", "DECISION"),
        ("ClaimDraftCuration", "draft_curation", "DECISION"),
        ("EvidenceCheck", "evidence_check", "CHECK"),
        ("ProjectContextSummary", "context_summary", "SUMMARY"),
    ],
)
async def test_direct_identity_without_observer_is_bound_to_wire_role_and_settled_replay(
    name, role, purpose
):
    request = request8(name)
    ledger = FailureLedger()
    calls = []

    def transport(sent):
        calls.append(sent)
        response = envelope('{"ok":true}')
        response["choices"][0]["message"]["reasoning_content"] = (
            "PRIVATE_REASONING_NEVER_SAVED"
        )
        response["usage"]["completion_tokens_details"] = {"reasoning_tokens": 5}
        return httpx.Response(200, json=response)

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        gw = gateway(client, ledger)
        prepared = gw.model.prepare(request)
        result = await gw.model_call("model:native8", purpose, request)
        assert await gw.model_call("model:native8", purpose, request) == result
    assert len(calls) == 1 and len(ledger.rows) == 1
    binding = result.request_binding
    diagnostic = json.loads(binding["provider_identity"])
    assert binding["provider_identity_policy"] == DIRECT_POLICY
    assert binding["provider_identity_role"] == role
    assert diagnostic["decision"] == "accept"
    assert diagnostic["response_model_identifier"] == "deepseek-flash"
    assert (
        binding["provider_identity_sha256"]
        == hashlib.sha256(binding["provider_identity"].encode()).hexdigest()
    )
    assert (
        binding["provider_request_sha256"]
        == hashlib.sha256(prepared.identity).hexdigest()
    )
    assert (
        binding["provider_wire_sha256"] == hashlib.sha256(calls[0].content).hexdigest()
    )
    assert (
        binding["response_sha256"]
        == hashlib.sha256(canonical(result.value).encode()).hexdigest()
    )
    assert all(binding[k] == v for k, v in request.request_binding.items())
    stored = ledger.rows["model:native8"]["result"]
    assert stored[
        "request_binding"
    ] == binding and "PRIVATE_REASONING" not in canonical(stored)
    assert ledger.rows["model:native8"]["usage"]["output_tokens"] == 7
    assert result.output_tokens == 7


@pytest.mark.parametrize(
    "observed,missing,reason",
    [
        (None, True, "response_model_missing"),
        (None, False, "response_model_type_invalid"),
        ("deepseek-v4-pro", False, "response_model_mismatch"),
        ("deepseek-v4-flash", False, "response_model_mismatch"),
        ("secret-token-unknown-model", False, "response_model_unrecognized"),
        (["deepseek-flash"], False, "response_model_type_invalid"),
    ],
)
async def test_identity_rejection_precedes_message_parsing_and_is_charged_once(
    observed, missing, reason
):
    ledger = FailureLedger()
    calls = []

    def transport(sent):
        calls.append(sent)
        data = envelope("invalid JSON should not reach result parser", model=observed)
        if missing:
            data.pop("model")
        return httpx.Response(200, json=data)

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        gw = gateway(client, ledger)
        with pytest.raises(ModelCallError) as caught:
            await gw.model_call("model:badidentity", "DECISION", request8())
        assert caught.value.failure_kind == "PROVIDER"
        assert (
            caught.value.error_class == "identity_validation"
            and not caught.value.retryable
        )
        assert (
            await gw.recorded_schema_failure(
                "model:badidentity", "DECISION", request8()
            )
            is None
        )
        with pytest.raises(WorkflowExecutionError):
            await gw.model_call("model:badidentity", "DECISION", request8())
    assert len(calls) == 1
    row = ledger.rows["model:badidentity"]
    assert row["result"] is None
    assert row["usage"]["input_tokens"] == 41 and row["usage"]["output_tokens"] == 7
    diagnostic = row["usage"]["model_failure"]["identity"]
    assert diagnostic["reason"] == reason and diagnostic["decision"] == "reject"
    assert "secret-token" not in canonical(row)


async def test_redirect_without_json_never_follows_or_enters_format_repair():
    calls = []

    def transport(sent):
        calls.append(sent)
        return httpx.Response(
            302,
            content=b"<html>redirect</html>",
            headers={"Location": "https://other.invalid"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(AgentModelFailure) as caught:
            await OpenAIAgentModel(json_settings(), client).invoke(request8())
    assert caught.value.error_class == "identity_validation"
    assert caught.value.identity_diagnostic["reason"] == "response_redirect"
    assert caught.value.input_tokens is None and len(calls) == 1


@pytest.mark.parametrize("field", sorted(DIRECT_BINDING_FIELDS))
async def test_corrupted_identity_receipt_never_reinvokes_provider(field):
    ledger = FailureLedger()
    calls = []

    def transport(sent):
        calls.append(sent)
        return httpx.Response(200, json=envelope("{}"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        gw = gateway(client, ledger)
        await gw.model_call("model:replay", "DECISION", request8())
        ledger.rows["model:replay"]["result"]["request_binding"][field] = "tampered"
        with pytest.raises(ModelCallError) as caught:
            await gw.model_call("model:replay", "DECISION", request8())
    assert len(calls) == 1 and caught.value.error_class == "identity_validation"
    assert caught.value.failure_kind == "PROVIDER" and not caught.value.retryable


@pytest.mark.parametrize(
    "mutation", ["name", "instruction", "contract", "purpose", "receipt_owned_binding"]
)
async def test_untrusted_role_or_identity_selector_is_rejected_before_admission(
    mutation,
):
    request = request8()
    purpose = "DECISION"
    ledger = FailureLedger()
    if mutation == "name":
        request = request.model_copy(update={"name": "UserSuppliedModelRoute"})
    if mutation == "instruction":
        request.request_binding["instruction_policy"] = "user-string"
    if mutation == "contract":
        request.request_binding["context_encoding"] = "user-string"
    if mutation == "purpose":
        purpose = "CHECK"
    if mutation == "receipt_owned_binding":
        request.request_binding["provider_identity"] = "forged"
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: pytest.fail("provider called"))
    ) as client:
        with pytest.raises(ModelCallError) as caught:
            await gateway(client, ledger).model_call(
                "model:unauthorized", purpose, request
            )
    assert not ledger.rows and caught.value.error_class == "request_encoding"


async def test_payload_cannot_activate_native_identity_and_old_receipt_remains_unchanged():
    request = request8().model_copy(
        update={
            "request_binding": {},
            "payload": {
                "memory_reliability_policy": POLICY,
                "model": "deepseek-v4-pro",
            },
        }
    )
    data = envelope("{}")
    data.pop("model")
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=data))
    ) as client:
        result = await OpenAIAgentModel(json_settings(), client).invoke(request)
    assert result.request_binding == {}  # Legacy contract intentionally preserved.


async def test_policy8_check_inherits7_prompt_gates_and_repair_without_thinking():
    data = full_capacity_followup_fixture()
    invalid = copy.deepcopy(data[1])
    invalid.pop("factual_coverage")
    runs = []
    for policy in ("memory-reliability/7", MINIMAL_RELIABILITY_POLICY):
        run = scenario([invalid, data[1]], fixture_data=data, reliability_policy=policy)
        await run.check()
        runs.append(run)
    adapter = OpenAIAgentModel(json_settings(), None)
    for old, request in zip(runs[0].calls, runs[1].calls, strict=True):
        assert old.instruction == request.instruction
        assert (
            old.payload == request.payload
            and old.result_schema == request.result_schema
        )
        assert request.max_output_tokens == 4096 and len(request.instruction) < 12000
        prepared = adapter.prepare(request)
        body = json.loads(prepared.wire)
        assert (
            body["thinking"] == {"type": "disabled"} and "reasoning_effort" not in body
        )
        assert prepared.timeout_seconds is None
        assert "ENTAILMENT AUDIT" in request.instruction
        assert (
            request.request_binding["factual_coverage_projection"]
            == "supports-to-insufficient/1"
        )


async def test_policy7_golden_fresh_and_repair_provider_bytes_identity_timeout_unchanged():
    witness = json.loads(
        (
            Path(__file__).parent / "fixtures" / "verifier-policy7-wire-witness.json"
        ).read_text()
    )["memory-reliability/7"]
    data = flat_fixture()
    invalid = copy.deepcopy(data[1])
    invalid.pop("factual_coverage")
    run = scenario(
        [invalid, data[1]], fixture_data=data, reliability_policy="memory-reliability/7"
    )
    await run.check()
    adapter = OpenAIAgentModel(json_settings(), None)
    for request, expected in zip(run.calls, witness, strict=True):
        prepared = adapter.prepare(request)
        assert hashlib.sha256(prepared.wire).hexdigest() == expected["wire_sha256"]
        assert (
            hashlib.sha256(prepared.identity).hexdigest() == expected["identity_sha256"]
        )
        assert (
            hashlib.sha256(request.instruction.encode()).hexdigest()
            == expected["instruction_sha256"]
        )
        assert prepared.timeout_seconds == expected["timeout_seconds"] == 30.0


async def test_native8_default_timeout_remains20_and_body_is_frozen_before_send():
    calls = []

    def transport(sent):
        calls.append(sent)
        return httpx.Response(200, json=envelope("{}"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        adapter = OpenAIAgentModel(json_settings(), client)
        request = request8("EvidenceCheck")
        prepared = adapter.prepare(request)
        await adapter.invoke_prepared(request, prepared)
    assert prepared.timeout_seconds is None
    assert calls[0].extensions["timeout"] == {
        "connect": 20.0,
        "read": 20.0,
        "write": 20.0,
        "pool": 20.0,
    }
    assert calls[0].content == prepared.wire
    assert json.loads(prepared.wire)["thinking"] == {"type": "disabled"}


async def test_native_db_ahead_settled_reader_accepts_bound_identity_and_refuses_corruption():
    ledger = FailureLedger()
    calls = []

    def transport(sent):
        calls.append(sent)
        return httpx.Response(200, json=envelope("{}"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        gw = gateway(client, ledger)
        request = request8("ClaimDraftCuration")
        result = await gw.model_call("model:curation8", "DECISION", request)
        prepared = gw.model.prepare(request)
        recorded = {
            "request_hash": hashlib.sha256(prepared.identity).hexdigest(),
            "input_reserved": len(prepared.wire) + 1024,
            "result": copy.deepcopy(ledger.rows["model:curation8"]["result"]),
        }
        ledger.settled_model_receipt = AsyncMock(return_value=recorded)
        assert (
            await gw.settled_model_receipt("model:curation8", "DECISION", request)
            == result
        )
        recorded["result"]["request_binding"].pop("provider_identity")
        assert (
            await gw.settled_model_receipt("model:curation8", "DECISION", request)
            is None
        )
    assert len(calls) == 1
