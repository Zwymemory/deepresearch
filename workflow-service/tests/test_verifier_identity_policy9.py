"""Policy9 inherits8 verifier/transport; controlled protocol tests, never model quality."""

import copy
import hashlib
import json
from pathlib import Path

import httpx
import pytest

from deepresearch_workflow.agent_identity import ENDPOINT, direct_identity_binding
from deepresearch_workflow.agent_model import OpenAIAgentModel
from deepresearch_workflow.agent_verifier import SOURCE_FIRST_RELIABILITY_POLICY
from deepresearch_workflow.graph import ModelCallError
from tests.test_agent_json_transport import envelope, json_settings
from tests.test_agent_verifier_reliability import FailureLedger, scenario
from tests.test_evidence_coverage_flat import (
    flat_fixture,
    full_capacity_followup_fixture,
)
from tests.test_verifier_identity_policy8 import gateway, request8


@pytest.mark.parametrize(
    "name,role,purpose",
    [
        ("AgentDecision", "decision", "DECISION"),
        ("ClaimDraftCuration", "draft_curation", "DECISION"),
        ("EvidenceCheck", "evidence_check", "CHECK"),
        ("ProjectContextSummary", "context_summary", "SUMMARY"),
    ],
)
async def test_policy9_all_fixed_roles_have_direct_identity_and_safe_settled_replay(
    name, role, purpose
):
    request = request8(name)
    request.request_binding["memory_reliability_policy"] = (
        SOURCE_FIRST_RELIABILITY_POLICY
    )
    calls = []
    ledger = FailureLedger()

    def transport(sent):
        calls.append(sent)
        return httpx.Response(200, json=envelope("{}"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        gw = gateway(client, ledger)
        result = await gw.model_call("model:native9", purpose, request)
        assert await gw.model_call("model:native9", purpose, request) == result
    assert len(calls) == 1
    assert result.request_binding["provider_identity_role"] == role
    assert (
        result.request_binding["memory_reliability_policy"]
        == SOURCE_FIRST_RELIABILITY_POLICY
    )
    assert (
        json.loads(result.request_binding["provider_identity"])[
            "response_model_identifier"
        ]
        == "deepseek-flash"
    )
    assert json.loads(calls[0].content)["thinking"] == {"type": "disabled"}
    assert calls[0].extensions["timeout"]["read"] == 20.0


@pytest.mark.parametrize("model", [None, "deepseek-v4-pro", "deepseek-v4-flash"])
async def test_policy9_identity_failure_remains_nonretryable_and_charged(model):
    request = request8()
    request.request_binding["memory_reliability_policy"] = (
        SOURCE_FIRST_RELIABILITY_POLICY
    )
    ledger = FailureLedger()
    calls = []

    def transport(sent):
        calls.append(sent)
        return httpx.Response(200, json=envelope("{}", model=model))

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(ModelCallError) as caught:
            await gateway(client, ledger).model_call(
                "model:wrong9", "DECISION", request
            )
    assert len(calls) == 1 and caught.value.error_class == "identity_validation"
    assert caught.value.failure_kind == "PROVIDER" and not caught.value.retryable
    row = ledger.rows["model:wrong9"]
    assert (
        row["result"] is None
        and row["usage"]["input_tokens"] == 41
        and row["usage"]["output_tokens"] == 7
    )


async def test_policy9_inherits8_full_capacity_check_repair_prompt_schema_gates_exactly():
    data = full_capacity_followup_fixture()
    bad = copy.deepcopy(data[1])
    bad.pop("factual_coverage")
    runs = []
    for policy in ("memory-reliability/8", SOURCE_FIRST_RELIABILITY_POLICY):
        run = scenario([bad, data[1]], fixture_data=data, reliability_policy=policy)
        await run.check()
        runs.append(run)
    adapter = OpenAIAgentModel(json_settings(), None)
    for old, new in zip(runs[0].calls, runs[1].calls, strict=True):
        assert (
            old.instruction == new.instruction
            and old.payload == new.payload
            and old.result_schema == new.result_schema
        )
        assert new.max_output_tokens == 4096 and len(new.instruction) < 12000
        before = adapter.prepare(old)
        after = adapter.prepare(new)
        assert (
            before.wire == after.wire
        )  # Only native policy identity changes, not provider prompt.
        assert before.timeout_seconds is after.timeout_seconds is None
        assert after.identity != before.identity
        assert (
            new.request_binding["factual_coverage_projection"]
            == "supports-to-insufficient/1"
        )


async def test_policy8_static_wire_identity_and_provider_metadata_stay_frozen():
    witness = json.loads(
        (
            Path(__file__).parent / "fixtures" / "verifier-policy8-wire-witness.json"
        ).read_text()
    )["memory-reliability/8"]
    data = flat_fixture()
    bad = copy.deepcopy(data[1])
    bad.pop("factual_coverage")
    run = scenario(
        [bad, data[1]], fixture_data=data, reliability_policy="memory-reliability/8"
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
        assert prepared.timeout_seconds == expected["timeout_override"]
        assert (
            direct_identity_binding(
                request,
                prepared,
                {"model": "deepseek-flash"},
                response_endpoint=ENDPOINT,
            )
            == expected["accepted_provider_identity_binding"]
        )
