"""Staged /8 inheritance only. No live model, deployment or factual fixture promotion."""

import copy
import hashlib
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from deepresearch_workflow import agent_runtime
from deepresearch_workflow.agent_model import OpenAIAgentModel
from deepresearch_workflow.agent_protocol import ModelRequest
from deepresearch_workflow.context_dictionary import unpack
from deepresearch_workflow.project_summary import (
    ProjectSummaryCoordinator,
    apply_summary,
    baseline,
    byte_size,
    material,
    policy_for,
    shared_payload,
    shared_summary,
)
from tests.test_agent_json_transport import json_settings
from tests.test_candidate_progress import candidate, original
from tests.test_decision_contract import context
from tests.test_decision_format_repair_runtime import Replies, setup
from tests.test_investigation_retry_reference import frozen_retry
from tests.test_learning_notes import learning_context
from tests.test_obligation_alignment import initial_wire
from tests.test_personal_memory import personal_context
from tests.test_project_summary import Store


def effective_bytes(value, payload):
    policy = policy_for(value)
    raw = baseline(value, payload, policy)
    summary = shared_summary(value, raw, material(value, raw, policy), policy)
    return min(byte_size(raw), byte_size(shared_payload(raw, summary)))


def standard_v8_navigation(runtime, value):
    # Isolate the ordinary 256/600 projection before the budget-aware fallback.
    policy = value["context_snapshot"]["project_summary_policy"]
    enabled = policy["enabled"]
    try:
        policy["enabled"] = False
        return runtime.planning_context(value)
    finally:
        policy["enabled"] = enabled


def shared_policy(value):
    value["context_snapshot"].update(memory_reliability_policy="memory-reliability/8",
        project_summary_policy={"enabled": True, "projection_encoding": "shared-context-values/1",
                                "trigger_bytes": 1000, "budget_bytes": 64000})


async def test_v8_inherits_v7_planning_inputs_and_repair_but_binds_its_own_provider_policy():
    runtime, ledger, value, bad, good = await setup("memory-reliability/7")
    runtime.model = Replies(bad, good)
    original = copy.deepcopy(value)
    selected = await runtime.decide(value)
    inherited = copy.deepcopy(original)
    inherited["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/8"
    new_nav = runtime.planning_context(inherited)
    assert new_nav["current_work_summary"]["draft_scope"].pop("fresh_scope_conditions")
    assert new_nav == runtime.planning_context(original)
    new_runtime, new_ledger, new_value, new_bad, new_good = await setup("memory-reliability/8")
    new_runtime.model = Replies(new_bad, new_good)
    assert (await new_runtime.decide(new_value))["decision"] == selected["decision"]
    assert len(runtime.model.calls) == len(new_runtime.model.calls) == 2
    for old_request, request in zip(runtime.model.calls, new_runtime.model.calls, strict=True):
        assert request.instruction == old_request.instruction
        new_payload = copy.deepcopy(request.payload)
        old_payload = copy.deepcopy(old_request.payload)
        new_payload["current_work_summary"]["draft_scope"].pop("fresh_scope_conditions")
        # The repair's source-request hash properly changes with /8's trusted binding.
        new_payload.pop("decision_format_repair", None)
        old_payload.pop("decision_format_repair", None)
        assert new_payload == old_payload
        assert request.request_binding["memory_reliability_policy"] == "memory-reliability/8"
        assert "memory_reliability_policy" not in old_request.request_binding
        ModelRequest.model_validate(request.model_dump(by_alias=True))
        assert request.result_schema["properties"]["claims"]["maxItems"] == 4
        assert request.max_output_tokens == 2048
        assert len(request.instruction) <= 12000
        assert byte_size(request.payload) <= 24000
    assert len([r for r in ledger.rows.values() if r["status"] == "UNKNOWN"]) == 1
    assert len([r for r in new_ledger.rows.values() if r["status"] == "UNKNOWN"]) == 1
    calls = len(new_runtime.model.calls)
    await new_runtime.decide(copy.deepcopy(new_value))
    assert len(new_runtime.model.calls) == calls


async def test_v8_preserves_whole_group_reference_exact_scope_and_existing_criterion_status():
    runtime, _, _, value, _, _ = await frozen_retry()
    value["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/7"
    value["tasks"][0]["criteria"][0].update(status="resolved", gaps=[])
    expected = runtime.planning_context(value)
    value["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/8"
    before = copy.deepcopy(value)
    inherited = runtime.planning_context(value)
    assert inherited == expected
    retry, = inherited["current_work_summary"]["retry_investigations"]
    parsed = runtime.planning_decision(retry["retry_action"], value)
    assert len(parsed.claims) == 2  # supported sibling is retained in the frozen group
    assert {c.text for c in parsed.claims} == {c["text"] for c in value["packet"]["claim_specs"]}
    assert value == before and value["tasks"][0]["status"] == "blocked"


@pytest.mark.parametrize("policy", [f"memory-reliability/{i}" for i in range(1, 8)])
async def test_all_previous_policies_still_follow_their_original_array_limits(policy):
    runtime, _, value, _, good = await setup(policy)
    runtime.model = Replies(good)
    await runtime.decide(value)
    request, = runtime.model.calls
    assert request.result_schema["properties"]["claims"]["maxItems"] == (
        4 if policy in {"memory-reliability/6", "memory-reliability/7"} else 2)
    assert request.max_output_tokens == 2048


async def previous_policy_request(policy, initial_phase):
    runtime, ledger, _, initial, frozen = await context(agent_runtime.POLICY_VERSION)
    value = initial if initial_phase else frozen
    ledger.rows.clear()
    value["context_snapshot"].update(memory_reliability_policy=policy,
        project_summary_policy={"enabled": True, "projection_encoding": "shared-context-values/1",
                                "trigger_bytes": 1000, "budget_bytes": 64000})
    value["context_snapshot"].update(personal_context())
    value["context_snapshot"].update(learning_context())
    value["context_snapshot"]["recentConversation"] = ["Earlier exact observation. " * 30] * 8
    runtime.progress_memory = type("Memory", (), {"validate": AsyncMock()})()
    runtime.project_summaries = ProjectSummaryCoordinator(Store())
    from tests.test_decision_contract import continuation_wire

    runtime.model = Replies(initial_wire() if initial_phase else continuation_wire(frozen))
    value.update(await runtime.compress(value))
    await runtime.decide(value)
    request, = runtime.model.calls
    return request


@pytest.mark.parametrize("policy", [f"memory-reliability/{i}" for i in range(1, 8)])
@pytest.mark.parametrize("initial_phase", [True, False])
async def test_previous_policies_preserve_pre_upgrade_static_provider_wire_witness(
    policy, initial_phase,
):
    witness = json.loads((Path(__file__).parent / "fixtures" /
                         "runtime-reliability1to7-wire-witness.json").read_text())
    key = f"{policy}:{'initial' if initial_phase else 'continuation'}"
    expected = witness["requests"][key]
    request = await previous_policy_request(policy, initial_phase)
    prepared = OpenAIAgentModel(json_settings(), None).prepare(request)
    assert hashlib.sha256(prepared.identity).hexdigest() == expected["request_sha256"]
    assert hashlib.sha256(prepared.wire).hexdigest() == expected["wire_sha256"]
    assert len(prepared.wire) == expected["wire_bytes"]
    assert len(request.instruction) == expected["instruction_codepoints"]


async def test_v8_bounds_only_duplicate_navigation_and_candidate_leads_not_native_check_inputs():
    runtime, _, _, value, _, _ = await frozen_retry()
    source = "Current original with a mandatory exception. " * 100
    lead = "Untrusted search lead with a possible relevant detail. " * 100
    value["evidence"] = [original("read-source", snapshot={"text": source,
        "sha256": hashlib.sha256(source.encode()).hexdigest()})]
    value["candidates"] = [{**candidate("candidate-source", lead),
                            "origin": {"tool": "kb_search", "call_id": "same-native-call"}}]
    value["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/7"
    old = runtime.planning_context(value)
    value["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/8"
    before = copy.deepcopy(value)
    new = runtime.planning_context(value)
    assert len(new["current_work_summary"]["read_originals"][0]["preview"]) == 256
    assert new["current_work_summary"]["read_originals"][0]["preview_only"] is True
    assert len(old["current_work_summary"]["read_originals"][0]["preview"]) == 1600
    current = new["candidates"][0]
    assert current["content"] == lead[:600]
    assert current["content_projection"] == {
        "shown_codepoints": [0, 600], "total_codepoints": len(lead),
        "omitted_codepoints": len(lead) - 600,
        "full_text_sha256": hashlib.sha256(lead.encode()).hexdigest(),
        "trusted_as_evidence": False,
    }
    assert current["source_id"] == "candidate-source"
    assert current["origin"] == value["candidates"][0]["origin"]
    for name in ("evidence", "canonical_objects", "tasks", "original_requirements",
                 "requirement_bindings", "prior_context", "investigations"):
        assert new[name] == old[name]
    for name in ("retry_claim_specs", "verifier_gaps", "retry_investigations"):
        assert new["current_work_summary"][name] == old["current_work_summary"][name]
    assert value == before  # full original, lead, scopes/history survive in checkpoint
    assert byte_size(new) < byte_size(old) - 5000
    policy = policy_for(value)
    raw = baseline(value, new, policy)
    summary = shared_summary(value, raw, material(value, raw, policy), policy)
    packed = shared_payload(raw, summary)
    restored = unpack(packed)
    restored.pop("project_summary")
    assert restored == raw  # all retained projected input remains lossless


@pytest.mark.parametrize("policy", [f"memory-reliability/{i}" for i in range(1, 8)])
async def test_v1_through_v7_keep_full_candidate_leads_and_old_read_navigation(policy):
    runtime, _, _, value, _, _ = await frozen_retry()
    text = "原始资料与完整限定。" * 300
    value["context_snapshot"]["memory_reliability_policy"] = policy
    value["evidence"] = [original("same", snapshot={"text": text, "sha256": "unchanged"})]
    value["candidates"] = [candidate("same", text)]
    payload = runtime.planning_context(value)
    assert payload["candidates"][0]["content"] == text
    assert "content_projection" not in payload["candidates"][0]
    assert payload["current_work_summary"]["read_originals"][0]["preview"] == text[:1600]


async def test_v8_keeps_short_lead_whole_when_omission_metadata_would_increase_input():
    runtime, _, _, value, _, _ = await frozen_retry()
    value["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/8"
    value["candidates"] = [candidate("near-limit", "x" * 601)]
    payload = runtime.planning_context(value)
    assert payload["candidates"][0]["content"] == "x" * 601
    assert "content_projection" not in payload["candidates"][0]


async def test_v8_near_budget_shrinks_only_navigation_with_exact_omission_hashes_and_headroom():
    runtime, _, _, value, _, _ = await frozen_retry()
    shared_policy(value)
    value["evidence"] = [original("read-" + str(i), snapshot={
        "text": chr(0x4e00 + i) * 3000, "sha256": "native-original-" + str(i)})
        for i in range(3)]
    value["candidates"] = [candidate("lead-" + str(i), chr(0x5100 + i) * 900)
                           for i in range(5)]
    empty = standard_v8_navigation(runtime, value)
    # One distinct saved context string remains whole in the lossless input.
    filler = max(0, (62500 - effective_bytes(value, empty)) // 3)
    value["context_snapshot"]["sessionSummary"] = "".join(chr(0x6000 + i) for i in range(filler))
    before = copy.deepcopy(value)
    ordinary = standard_v8_navigation(runtime, value)
    compact = runtime.planning_context(value)
    assert 61000 < effective_bytes(value, ordinary) < 64000
    assert effective_bytes(value, compact) <= 64000 - 4096
    assert effective_bytes(value, ordinary) - effective_bytes(value, compact) >= 3000
    for nav, evidence in zip(compact["current_work_summary"]["read_originals"],
                             value["evidence"], strict=True):
        full = evidence["snapshot"]["text"]
        assert nav["preview"] == full[:128] and nav["preview_only"] is True
        assert nav["preview_projection"] == {"shown_codepoints": [0, 128],
            "total_codepoints": len(full), "omitted_codepoints": len(full) - 128,
            "full_text_sha256": hashlib.sha256(full.encode()).hexdigest()}
    for lead, raw in zip(compact["candidates"], value["candidates"], strict=True):
        limit = len(lead["content"])
        assert limit in {256, 400}
        assert lead["content"] == raw["content"][:limit]
        assert lead["content_projection"]["omitted_codepoints"] == len(raw["content"]) - limit
        assert lead["content_projection"]["full_text_sha256"] == hashlib.sha256(
            raw["content"].encode()).hexdigest()
        assert lead["trusted_as_evidence"] is False
    for field in ("evidence", "canonical_objects", "tasks", "original_requirements",
                  "requirement_bindings", "investigations", "prior_context"):
        assert compact[field] == ordinary[field]
    for field in ("retry_claim_specs", "verifier_gaps", "retry_investigations"):
        assert compact["current_work_summary"][field] == ordinary["current_work_summary"][field]
    assert value == before


async def test_v8_unique_current_originals_remain_over_budget_and_stop_without_model_or_check():
    runtime, _, _, value, _, _ = await frozen_retry()
    shared_policy(value)
    rows = [original("unique-" + str(i), snapshot={
        "text": "".join(chr(0x4e00 + i * 9000 + j) for j in range(9000)),
        "sha256": "native-unique-" + str(i)}) for i in range(3)]
    value["evidence"] = rows
    value["packet"]["records"].extend(copy.deepcopy(rows))
    for entry in value["investigations"].values():
        entry["packet"]["records"].extend(copy.deepcopy(rows))
    before = copy.deepcopy(value)
    payload = runtime.planning_context(value)
    assert effective_bytes(value, payload) > 64000
    assert value == before
    runtime.progress_memory = type("Memory", (), {"validate": AsyncMock()})()
    runtime.project_summaries = ProjectSummaryCoordinator(Store())
    runtime.model = Replies()  # Any unplanned provider call would fail this test.
    update = await runtime.compress(value)
    assert update["project_summary_view"]["status"] == "FAILED"
    assert update["project_summary_view"]["within_budget"] is False
    value.update(update)
    assert byte_size(apply_summary(value, runtime.planning_context(value))) > 64000
    result = await runtime.decide(value)
    assert result["decision"]["action"] == "stop_with_gaps"
    assert result["decision"]["reason"] == "CONTEXT_BUDGET"
    assert runtime.model.calls == [] and len(runtime.evidence.calls) == 1
    assert value["evidence"] == rows
    for field in ("packet", "tasks", "original_requirements", "investigations"):
        assert value[field] == before[field]


@pytest.mark.parametrize("policy", [f"memory-reliability/{i}" for i in range(1, 9)])
async def test_initial_goal_minimality_is_v8_only_visible_bound_guidance_not_new_fact(policy):
    runtime, ledger, _, initial, _ = await context(agent_runtime.POLICY_VERSION)
    ledger.rows.clear()
    initial["context_snapshot"].update(memory_reliability_policy=policy,
        project_summary_policy={"projection_encoding": "shared-context-values/1"})
    runtime.model = Replies(initial_wire())
    await runtime.decide(initial)
    request, = runtime.model.calls
    nav = request.payload["current_work_summary"]
    assert len(request.instruction) <= 12000
    assert request.result_schema["properties"]["claims"]["maxItems"] == (
        4 if policy in {"memory-reliability/6", "memory-reliability/7", "memory-reliability/8"}
        else 2)
    if policy == "memory-reliability/8":
        assert request.request_binding["memory_reliability_policy"] == "memory-reliability/8"
        assert request.request_binding["planning_scope_policy"] == "requested-goals-only/1"
        assert nav["goal_minimality"]["trusted_as_evidence"] is False
        assert "direct difference" in nav["goal_minimality"]["criterion_scope"]
        assert "every requested point" in nav["goal_minimality"]["preserve"]
        assert "not an answer outline" in nav["draft_scope"]["fresh_scope_conditions"]
        assert "native-frozen scope" in nav["draft_scope"]["fresh_scope_conditions"]
    else:
        assert "memory_reliability_policy" not in request.request_binding
        assert "planning_scope_policy" not in request.request_binding
        assert "goal_minimality" not in nav


@pytest.mark.parametrize("initial_phase", [True, False])
async def test_v8_combined_learning_personal_history_inputs_fit_instruction_and_payload_caps(
    initial_phase,
):
    runtime, ledger, _, value, raw, _ = await frozen_retry()
    if initial_phase:
        runtime, ledger, _, value, _ = await context(agent_runtime.POLICY_VERSION)
        ledger.rows.clear()
        raw = initial_wire()
    shared_policy(value)
    value["context_snapshot"].update(personal_context())
    value["context_snapshot"].update(learning_context())
    value["context_snapshot"]["recentConversation"] = ["Earlier exact observation. " * 30] * 8
    runtime.progress_memory = type("Memory", (), {"validate": AsyncMock()})()
    runtime.project_summaries = ProjectSummaryCoordinator(Store())
    runtime.model = Replies(raw)
    value.update(await runtime.compress(value))
    await runtime.decide(value)
    request, = runtime.model.calls
    ModelRequest.model_validate(request.model_dump(by_alias=True))
    assert len(request.instruction) <= 12000
    assert byte_size(request.payload) <= 64000
    assert request.request_binding["memory_reliability_policy"] == "memory-reliability/8"
    assert request.payload["context_encoding"] == "shared-context-values/1"
    assert "personal_memory" in request.payload and "conversation_context" in request.payload
    assert request.max_output_tokens == 2048
