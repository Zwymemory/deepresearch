"""Offline frozen-engineering pass-through; no live model or task acceptance claim."""

import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from deepresearch_workflow import agent_draft as draft
from deepresearch_workflow.agent_budget import canonical
from deepresearch_workflow.agent_model import OpenAIAgentModel
from deepresearch_workflow.agent_obligations import resolve_claims
from deepresearch_workflow.agent_protocol import AgentRunBudget
from deepresearch_workflow.graph import WorkflowExecutionError
from tests.test_agent_draft import gateway_for, native, native_rows
from tests.test_agent_draft_policy8 import rows2, values2
from tests.test_agent_draft_policy10 import state10
from tests.test_agent_json_transport import json_settings


def engineering(state, gateway):
    state["context_snapshot"]["code_workspace_binding"] = {
        "schema_version": "code-workspace-binding/1",
        "workspace_id": "registered-project",
        "registration_sha256": "a" * 64,
        "operation_contract": "project-operation/1",
        "implementation_policy": "project-experimental-code/1",
        "draft_curation_policy": "project-draft-preserve/1",
    }
    state["requested_scopes"] = ["read_source", "check_claims", "run_verification"]
    gateway.budget = AgentRunBudget(runtime="agent", projectEngineering=True)
    gateway.run_id = state["run_id"]
    return state, gateway


def project_fixture():
    state, task, claims, refs, response = state10()
    gateway = native(gateway_for(response))
    engineering(state, gateway)
    return state, task, claims, refs, gateway


async def test_preserves_exact_claim_identity_and_nested_copy_without_paid_call_or_verdict():
    state, task, claims, refs, gateway = project_fixture()
    before = copy.deepcopy((state, task, claims, refs))
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result == claims and result is not claims and result[0] is not claims[0]
    assert result[0]["applicability"] is not claims[0]["applicability"]
    assert result[0]["applicability"]["conditions"] is not claims[0]["applicability"]["conditions"]
    assert audit["status"] == "PRESERVED" and audit["policy"] == draft.PROJECT_PRESERVE_POLICY
    assert audit["draft_sha256"] == audit["preserved_sha256"] == draft._digest(claims)
    assert audit["claim_text_sha256"] == [
        hashlib.sha256(c["text"].encode()).hexdigest() for c in claims
    ]
    assert audit["trusted_as_evidence"] is False
    assert audit["source_first_applied"] is False and audit["compact_applied"] is False
    assert "model_call_id" not in audit and "decision_status" not in result[0]
    assert not gateway.calls and gateway.native_criterion_freeze.await_count == 2
    gateway.settled_model_receipt.assert_not_awaited()
    assert (state, task, claims, refs) == before
    result[0]["applicability"]["conditions"].append("output mutation")
    assert (state, task, claims, refs) == before


async def test_actual_correct_actor_claim_cannot_be_replaced_with_observed_wrong_curation():
    witness = json.loads(
        (Path(__file__).parent / "fixtures/project-draft-preserve-witness.json").read_text()
    )
    assert (
        hashlib.sha256(witness["actor_text"].encode()).hexdigest()
        == ("67c7702a9fda2c72c25fa3f839242fad779b0a5ff994e1a06f84077c17d7a4d1")
        == witness["actor_text_sha256"]
    )
    assert (
        hashlib.sha256(witness["incorrect_curated_text"].encode()).hexdigest()
        == ("0e50c5ad9c084b29dcc66f36a170a00852017b5f372a2bc1ceac1d3a9cfbc143")
        == witness["incorrect_curated_text_sha256"]
    )
    state, task, _, refs, _ = state10("解释 RegisteredVerificationService 的三类尾随输入拒绝路径。")
    refs[0]["text"] = witness["actor_text"]
    claims, _ = resolve_claims(state, task["task_id"], refs)
    gateway = native(gateway_for({"claims": {"0": witness["incorrect_curated_text"]}}))
    engineering(state, gateway)
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result[0]["text"] == witness["actor_text"]
    assert result[0]["text"] != witness["incorrect_curated_text"]
    assert "无效文本" in result[0]["text"] and "解析异常" in result[0]["text"]
    assert audit["claim_text_sha256"] == [witness["actor_text_sha256"]]
    assert not gateway.calls


@pytest.mark.parametrize("frozen_opt_in", [False, True])
async def test_actual_inspect_binding_uses_preserve_only_with_new_server_opt_in(frozen_opt_in):
    witness = json.loads(
        (Path(__file__).parent / "fixtures/project-draft-preserve-witness.json").read_text()
    )
    state, task, claims, refs, response = state10()
    gateway = native(gateway_for(response))
    engineering(state, gateway)
    binding = copy.deepcopy(witness["inspect_binding"])
    assert binding["permission_mode"] == "inspect"
    assert "implementation_policy" not in binding
    if frozen_opt_in:
        binding["draft_curation_policy"] = draft.PROJECT_PRESERVE_POLICY
    state["context_snapshot"]["code_workspace_binding"] = binding
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    if frozen_opt_in:
        assert result == claims and audit["status"] == "PRESERVED" and not gateway.calls
    else:
        assert result[0]["text"] == response["claims"]["0"]
        assert audit["status"] == "PROPOSED" and len(gateway.calls) == 1


@pytest.mark.parametrize(
    "mutation",
    [
        lambda s, g: setattr(g, "budget", AgentRunBudget(runtime="agent")),
        lambda s, g: setattr(g, "budget", SimpleNamespace(project_engineering=True)),
        lambda s, g: setattr(g, "run_id", "foreign-run"),
        lambda s, g: s["context_snapshot"]["code_workspace_binding"].pop("draft_curation_policy"),
        lambda s, g: s["context_snapshot"]["code_workspace_binding"].update(
            draft_curation_policy="project-draft-preserve/2"
        ),
        lambda s, g: s["context_snapshot"]["code_workspace_binding"].update(
            operation_contract="self-declared"
        ),
        lambda s, g: s["context_snapshot"]["code_workspace_binding"].update(
            schema_version="other-binding"
        ),
        lambda s, g: s["context_snapshot"]["code_workspace_binding"].update(workspace_id=""),
        lambda s, g: s["context_snapshot"]["code_workspace_binding"].update(
            registration_sha256="not-a-hash"
        ),
    ],
)
async def test_opt_in_requires_this_runs_server_engineering_budget_and_frozen_binding(mutation):
    state, task, claims, refs, response = state10()
    gateway = native(gateway_for(response))
    engineering(state, gateway)
    mutation(state, gateway)
    state["draft_curation_policy"] = draft.PROJECT_PRESERVE_POLICY
    state["context_snapshot"]["draft_curation_policy"] = draft.PROJECT_PRESERVE_POLICY
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result[0]["text"] == response["claims"]["0"]
    assert audit["status"] == "PROPOSED" and len(gateway.calls) == 1


async def test_native_scope_or_revocation_failure_propagates_before_copy_acceptance():
    state, task, claims, refs, gateway = project_fixture()
    gateway.native_criterion_freeze.side_effect = WorkflowExecutionError(
        "revoked", error_code="RESEARCH_MEMORY_REVOKED"
    )
    with pytest.raises(WorkflowExecutionError) as raised:
        await draft.curate_draft(state, task, claims, refs, gateway)
    assert raised.value.error_code == "RESEARCH_MEMORY_REVOKED" and not gateway.calls


async def test_matching_native_freeze_needs_no_fabricated_paid_receipt():
    state, task, claims, refs, gateway = project_fixture()
    gateway.native_criterion_freeze.return_value = native_rows(claims)
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result == claims and audit["status"] == "PRESERVED"
    assert gateway.native_criterion_freeze.await_count == 2 and not gateway.calls
    gateway.settled_model_receipt.assert_not_awaited()


async def test_changed_native_scope_is_skipped_without_rewriting_or_paid_receipt():
    state, task, claims, refs, gateway = project_fixture()
    frozen = copy.deepcopy(claims)
    frozen[0]["text"] += " Previously frozen text."
    gateway.native_criterion_freeze.return_value = native_rows(frozen)
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result == claims and audit["status"] == "SKIPPED"
    assert audit["reason"] == "native_criterion_already_frozen"
    assert gateway.native_criterion_freeze.await_count == 1 and not gateway.calls


async def test_mixed_native_group_still_rejected_without_a_paid_call():
    state, task, claims, refs, _ = values2()
    state["context_snapshot"]["memory_reliability_policy"] = draft.TEXT_ONLY_POLICY
    gateway = native(gateway_for({}), rows=[rows2(claims)[0], rows2()[1]])
    engineering(state, gateway)
    with pytest.raises(WorkflowExecutionError) as raised:
        await draft.curate_draft(state, task, claims, refs, gateway)
    assert raised.value.error_code == "AGENT_DRAFT_STATE_CHANGED" and not gateway.calls


@pytest.mark.parametrize("change", ["source", "policy", "scope"])
async def test_input_binding_and_permission_changes_while_guard_waits_cannot_be_accepted(change):
    state, task, claims, refs, gateway = project_fixture()

    async def mutate(*_):
        if change == "source":
            text = "A newly replaced original."
            state["evidence"][0]["snapshot"] = {
                "text": text,
                "sha256": hashlib.sha256(text.encode()).hexdigest(),
            }
        elif change == "policy":
            state["context_snapshot"]["code_workspace_binding"].pop("draft_curation_policy")
        else:
            state["requested_scopes"].remove("run_verification")
        return native_rows()

    gateway.native_criterion_freeze.side_effect = mutate
    with pytest.raises(WorkflowExecutionError) as raised:
        await draft.curate_draft(state, task, claims, refs, gateway)
    assert raised.value.error_code == "AGENT_DRAFT_STATE_CHANGED" and not gateway.calls


async def test_native_freeze_race_after_input_validation_is_not_reported_as_preserved():
    state, task, claims, refs, gateway = project_fixture()
    frozen = copy.deepcopy(claims)
    frozen[0]["text"] += " Different native freeze."
    gateway.native_criterion_freeze.side_effect = [native_rows(), native_rows(frozen)]
    with pytest.raises(WorkflowExecutionError) as raised:
        await draft.curate_draft(state, task, claims, refs, gateway)
    assert raised.value.error_code == "AGENT_DRAFT_STATE_CHANGED" and not gateway.calls


async def test_guard_cannot_mutate_text_and_return_a_preserved_audit():
    state, task, claims, refs, gateway = project_fixture()

    async def mutate_copy(key, request, preserved):
        preserved[0]["text"] += " A rewritten clause."
        return None

    with pytest.raises(WorkflowExecutionError) as raised:
        await draft.curate_draft(state, task, claims, refs, gateway, native_guard=mutate_copy)
    assert raised.value.error_code == "AGENT_DRAFT_STATE_CHANGED" and not gateway.calls


async def test_preserve_does_not_bypass_requirement_membership():
    state, task, claims, refs, gateway = project_fixture()
    refs[0]["criterion_id"] = "foreign-criterion"
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result == claims and audit["status"] == "SKIPPED"
    assert audit["reason"] == "not_unfrozen_current_criteria" and not gateway.calls


async def test_preserve_does_not_bypass_original_hash_validation():
    state, task, claims, refs, gateway = project_fixture()
    state["evidence"][0]["snapshot"]["sha256"] = "0" * 64
    with pytest.raises(WorkflowExecutionError) as raised:
        await draft.curate_draft(state, task, claims, refs, gateway)
    assert raised.value.error_code == "AGENT_DRAFT_INVALID" and not gateway.calls


async def test_no_native_reader_never_becomes_a_preserved_success():
    state, task, claims, refs, gateway = project_fixture()
    del gateway.native_criterion_freeze
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result == claims and audit["status"] == "SKIPPED" and not gateway.calls


def test_legacy_policy10_request_wire_and_identity_match_prechange_frozen_runtime():
    state, task, claims, refs, _ = state10()
    _, request, skipped = draft.prepare(state, task, claims, refs)
    wire = OpenAIAgentModel(json_settings(), None).prepare(request)
    assert skipped is None
    assert hashlib.sha256(
        canonical(request.model_dump(mode="json", by_alias=True)).encode()
    ).hexdigest() == ("387f925c8f4841c9f26eecb93c7b3bc8327321b8a5fad3ae7aeb46c2e0508a42")
    assert hashlib.sha256(wire.wire).hexdigest() == (
        "75d13647fccfc0297cdb07e123487435ca86548e1bcf8e46e558a7ff7c653c08"
    )
    assert hashlib.sha256(wire.identity).hexdigest() == (
        "a9e326e26730f26596171c957a28e655768202fc9a9c6ce4d3994694a1da0372"
    )
