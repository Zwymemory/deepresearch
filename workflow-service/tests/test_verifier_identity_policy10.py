"""Policy10 native gates; synthetic HTTP/ledger checks, no live model or quality claim."""

# ruff: noqa: RUF001 -- Original Chinese punctuation and Unicode spans are intentional.

import copy
import hashlib
import json
from pathlib import Path

import httpx
import pytest

from deepresearch_workflow.agent_identity import ENDPOINT, direct_identity_binding
from deepresearch_workflow.agent_model import OpenAIAgentModel
from deepresearch_workflow.agent_requirement_text import (
    INSTRUCTION_POLICY,
    TEXT_POLICY,
    binding_for,
    literal_drafts,
    native_policy_matches,
)
from deepresearch_workflow.agent_requirements import RequirementError
from deepresearch_workflow.agent_verifier import TEXT_ONLY_RELIABILITY_POLICY
from deepresearch_workflow.graph import ModelCallError, WorkflowExecutionError
from tests.test_agent_json_transport import envelope, json_settings
from tests.test_agent_verifier_reliability import FailureLedger, scenario
from tests.test_evidence_coverage_flat import flat_fixture, full_capacity_followup_fixture
from tests.test_project_summary import prepare as prepare_summary
from tests.test_project_summary import state as summary_state
from tests.test_requirement_text_policy9 import specimen
from tests.test_verifier_identity_policy8 import gateway, request8

POLICY = "memory-reliability/10"


def binding(policy=POLICY):
    return {
        "memory_reliability_policy": policy,
        "instruction_policy": INSTRUCTION_POLICY,
        "requirement_text_policy": TEXT_POLICY,
    }


@pytest.mark.parametrize(
    "name,role,purpose",
    [
        ("AgentDecision", "decision", "DECISION"),
        ("ClaimDraftCuration", "draft_curation", "DECISION"),
        ("EvidenceCheck", "evidence_check", "CHECK"),
        ("ProjectContextSummary", "context_summary", "SUMMARY"),
    ],
)
async def test_native10_fixed_roles_verify_official_flash_and_replay_once(name, role, purpose):
    request = request8(name)
    request.request_binding["memory_reliability_policy"] = POLICY
    calls = []
    ledger = FailureLedger()

    def transport(sent):
        calls.append(sent)
        return httpx.Response(200, json=envelope("{}"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        gw = gateway(client, ledger)
        result = await gw.model_call("model:native10", purpose, request)
        assert await gw.model_call("model:native10", purpose, request) == result
    assert len(calls) == len(ledger.rows) == 1
    assert result.request_binding["provider_identity_role"] == role
    assert result.request_binding["memory_reliability_policy"] == POLICY
    assert json.loads(result.request_binding["provider_identity"])[
        "response_model_identifier"
    ] == "deepseek-flash"
    assert json.loads(calls[0].content)["thinking"] == {"type": "disabled"}
    assert calls[0].extensions["timeout"]["read"] == 20.0


@pytest.mark.parametrize("observed", [None, "deepseek-v4-pro", "deepseek-v4-flash"])
async def test_native10_identity_failure_is_charged_without_retry_or_schema_repair(observed):
    request = request8()
    request.request_binding["memory_reliability_policy"] = POLICY
    ledger = FailureLedger()
    calls = []

    def transport(sent):
        calls.append(sent)
        return httpx.Response(200, json=envelope("{}", model=observed))

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        gw = gateway(client, ledger)
        with pytest.raises(ModelCallError) as caught:
            await gw.model_call("model:wrong10", "DECISION", request)
        assert caught.value.error_class == "identity_validation"
        assert not caught.value.retryable
        assert await gw.recorded_schema_failure("model:wrong10", "DECISION", request) is None
        with pytest.raises(WorkflowExecutionError):
            await gw.model_call("model:wrong10", "DECISION", request)
    assert len(calls) == 1
    assert ledger.rows["model:wrong10"]["usage"]["input_tokens"] == 41
    assert ledger.rows["model:wrong10"]["usage"]["output_tokens"] == 7


@pytest.mark.parametrize("native", ["memory-reliability/9", POLICY])
@pytest.mark.parametrize("receipt", ["memory-reliability/9", POLICY])
def test_literal_marker_requires_exact_native_and_receipt_policy(native, receipt):
    assert native_policy_matches(
        {"memory_reliability_policy": native}, binding(receipt)
    ) is (native == receipt)


@pytest.mark.parametrize("forged", [None, [], {}, "memory-reliability/8", "foreign/10"])
def test_text_marker_cannot_activate_with_untrusted_policy(forged):
    assert not native_policy_matches({"memory_reliability_policy": POLICY}, binding(forged))
    question = "比较职责😀。"
    wire, drafts = specimen(question, [[0]])
    with pytest.raises(RequirementError):
        literal_drafts(question, drafts, binding(forged), wire=wire)


def test_literal10_preserves_source_output_roles_and_unmarked_legacy_declaration():
    question = "根据知识库；比较两种机制😀；回复末尾DONE。"
    wire, drafts = specimen(
        question, [[1]], constraints=[("source", [0], [0]), ("output", [2], [0])]
    )
    projected = literal_drafts(question, drafts, binding(), wire=wire)
    assert projected[0]["text"] == "比较两种机制😀；"
    assert projected[0]["applicability"] == drafts[0]["applicability"]
    assert projected[0]["question_spans"] == drafts[0]["question_spans"]
    assert "回复末尾DONE。" in projected[0]["applicability"]["conditions"]
    assert native_policy_matches({"memory_reliability_policy": POLICY}, {})
    assert literal_drafts(question, drafts, {}, wire=wire) == drafts
    state = {
        "instruction_policy": INSTRUCTION_POLICY,
        "context_snapshot": {"memory_reliability_policy": POLICY},
    }
    assert binding_for(state) == binding()
    assert binding_for({**state, "original_requirements": {"frozen": True}}) == {}
    assert binding_for({**state, "instruction_policy": "foreign"}) == {}


async def test_summary_builder_propagates_native10_identity_gate():
    state = summary_state()
    state["instruction_policy"] = INSTRUCTION_POLICY
    state["context_snapshot"]["memory_reliability_policy"] = POLICY
    updated, model, _ = await prepare_summary(state)
    assert updated["project_summary_view"]["status"] == "READY"
    assert len(model.calls) == 1
    assert model.calls[0].request_binding["memory_reliability_policy"] == POLICY
    assert model.calls[0].request_binding["instruction_policy"] == INSTRUCTION_POLICY


async def test_policy10_inherits9_check_and_repair_wire_with_distinct_native_identity():
    data = full_capacity_followup_fixture()
    bad = copy.deepcopy(data[1])
    bad.pop("factual_coverage")
    runs = []
    for policy in ("memory-reliability/9", TEXT_ONLY_RELIABILITY_POLICY):
        run = scenario([bad, data[1]], fixture_data=data, reliability_policy=policy)
        await run.check()
        runs.append(run)
    adapter = OpenAIAgentModel(json_settings(), None)
    for old, new in zip(runs[0].calls, runs[1].calls, strict=True):
        assert old.instruction == new.instruction
        assert old.payload == new.payload and old.result_schema == new.result_schema
        assert new.max_output_tokens == 4096 and len(new.instruction) < 12000
        before, after = adapter.prepare(old), adapter.prepare(new)
        assert before.wire == after.wire and before.identity != after.identity
        assert before.timeout_seconds is after.timeout_seconds is None
        assert new.request_binding["factual_coverage_projection"] == "supports-to-insufficient/1"


async def test_policy9_static_wire_identity_and_sanitized_provider_metadata_stay_frozen():
    witness = json.loads(
        (Path(__file__).parent / "fixtures" / "verifier-policy9-wire-witness.json").read_text()
    )["memory-reliability/9"]
    data = flat_fixture()
    bad = copy.deepcopy(data[1])
    bad.pop("factual_coverage")
    run = scenario([bad, data[1]], fixture_data=data, reliability_policy="memory-reliability/9")
    await run.check()
    adapter = OpenAIAgentModel(json_settings(), None)
    for request, expected in zip(run.calls, witness, strict=True):
        prepared = adapter.prepare(request)
        assert hashlib.sha256(prepared.wire).hexdigest() == expected["wire_sha256"]
        assert hashlib.sha256(prepared.identity).hexdigest() == expected["identity_sha256"]
        assert (
            hashlib.sha256(request.instruction.encode()).hexdigest()
            == expected["instruction_sha256"]
        )
        assert prepared.timeout_seconds == expected["timeout_override"]
        assert direct_identity_binding(
            request, prepared, {"model": "deepseek-flash"}, response_endpoint=ENDPOINT
        ) == expected["accepted_provider_identity_binding"]
