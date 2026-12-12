"""The implementation actor can propose experiments without changing frozen goals or truth gates."""

import copy

import jsonschema
import pytest

from deepresearch_workflow.project_action import operation_schema
from deepresearch_workflow.project_edit import POLICY, apply_edit_contract

from .test_project_reasoning import request


def fixture():
    value = request().model_copy(
        update={
            "payload": {
                "original_requirements": {
                    "manifest_sha256": "a" * 64,
                    "text": "Repair; never weaken tests",
                },
                "project_navigation": {
                    "execution_progress": {"phase": "repair_pending"},
                    "test_runs": [
                        {
                            "state": "COMPLETED",
                            "tests": 8,
                            "errors": 7,
                            "failures": 0,
                            "passed": False,
                        }
                    ],
                },
            },
            "result_schema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["project_operation", "check_claims", "stop_with_gaps"],
                    },
                    "project_operation": {"anyOf": [operation_schema(), {"type": "null"}]},
                    "claims": {"type": "array", "items": {"type": "object"}, "maxItems": 2},
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        }
    )
    state = {
        "requested_scopes": ["run_verification"],
        "original_requirements": copy.deepcopy(value.payload["original_requirements"]),
        "context_snapshot": {
            "code_workspace_binding": {"permission_mode": "repair", "edit_actor_policy": POLICY}
        },
    }
    return value, state


def test_edit_phase_preserves_goals_and_failing_counts_but_does_not_allow_factual_claims():
    value, state = fixture()
    before = copy.deepcopy(state)
    edited = apply_edit_contract(value, state)
    assert edited.payload["original_requirements"] == value.payload["original_requirements"]
    assert edited.payload["project_navigation"] == value.payload["project_navigation"]
    assert state == before and edited.request_binding["project_edit_contract"] == POLICY
    assert edited.payload["implementation_step"]["return_protocol"]["requirements_ref"] == "a" * 64
    jsonschema.validate(
        {
            "action": "project_operation",
            "project_operation": {
                "operation": "patch",
                "path": "src/main/Logic.java",
                "expected_sha256": "b" * 64,
                "before": "old",
                "after": "new",
            },
        },
        edited.result_schema,
    )
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(
            {"action": "check_claims", "claims": [{"text": "pretend it passed"}]},
            edited.result_schema,
        )
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(
            {"action": "project_operation", "project_operation": {"operation": "open"}},
            edited.result_schema,
        )
    assert "not a factual research-report phase" in edited.instruction
    assert "never a passing result" in edited.instruction


@pytest.mark.parametrize(
    "change", ["inspect", "legacy", "no_scope", "initial", "no_failure", "passed"]
)
def test_ordinary_inspection_initial_planning_and_reporting_keep_their_original_contract(change):
    value, state = fixture()
    binding = state["context_snapshot"]["code_workspace_binding"]
    if change == "inspect":
        binding["permission_mode"] = "inspect"
    elif change == "legacy":
        binding.pop("edit_actor_policy")
    elif change == "no_scope":
        state["requested_scopes"] = []
    elif change == "initial":
        state.pop("original_requirements")
    elif change == "no_failure":
        value.payload["project_navigation"]["test_runs"] = []
    else:
        value.payload["project_navigation"]["execution_progress"]["phase"] = (
            "report_evidence_pending"
        )
    assert apply_edit_contract(value, state) is value


async def test_native_continuation_selects_a_budgeted_patch_with_identical_original_manifest():
    import json

    from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION

    from .test_decision_contract import context, continuation_wire
    from .test_decision_format_repair_runtime import Replies

    runtime, ledger, _, _, state = await context(POLICY_VERSION)
    state["decision_steps"] += 1
    state["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/10"
    state["context_snapshot"]["project_summary_policy"] = {
        "enabled": False,
        "projection_encoding": "shared-context-values/1",
    }
    state["context_snapshot"]["code_workspace_binding"] = {
        "workspace_id": "owned",
        "operation_contract": "project-operation/1",
        "permission_mode": "repair",
        "edit_actor_policy": POLICY,
    }
    state["requested_scopes"].append("run_verification")
    observed = {
        "profile": "project-workspace/1",
        "workspace": "owned",
        "artifact_id": "verify-00000000-0000-0000-0000-000000000001",
        "operation": "poll_test",
        "job_id": "job-" + "1" * 32,
        "state": "COMPLETED",
        "tests": 8,
        "errors": 7,
        "failures": 0,
        "base_snapshot_sha256": "base",
        "workspace_revision": "base",
        "tested_revision": "base",
    }
    state["candidates"].append(
        {
            "source_id": "verification:" + observed["artifact_id"],
            "content": json.dumps(observed),
            "origin": {"tool": "run_verification"},
        }
    )
    raw = {
        **continuation_wire(state),
        "action": "project_operation",
        "project_operation": {
            "operation": "patch",
            "path": "src/main/Logic.java",
            "expected_sha256": "a" * 64,
            "before": "old exact text",
            "after": "new proposed code",
        },
    }
    runtime.model = Replies(raw)
    manifest = copy.deepcopy(state["original_requirements"])
    before = len(ledger.rows)
    selected = await runtime.decide(state)
    sent = runtime.model.calls[0]
    assert sent.request_binding["project_edit_contract"] == POLICY
    assert sent.result_schema["properties"]["action"]["enum"] == [
        "project_operation",
        "stop_with_gaps",
    ]
    normalized = runtime.planning_decision(selected["decision"], state)
    assert normalized.tool == "run_verification"
    assert json.loads(normalized.query)["operation"] == "patch"
    assert state["original_requirements"] == manifest and len(ledger.rows) == before + 1
    replay = await runtime.decide(state)
    assert replay["decision"] == selected["decision"]
    assert len(runtime.model.calls) == 1 and len(ledger.rows) == before + 1
