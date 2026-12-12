"""Advance guidance only: never trim source material or rewrite the native capacity decision."""
import copy

from deepresearch_workflow.agent_protocol import AgentDecision
from deepresearch_workflow.project_check_sources import GUIDANCE, POLICY, apply

from .test_project_reasoning import request


def test_all_five_originals_contradictions_and_frozen_scope_remain_available():
    value = request().model_copy(
        update={
            "result_schema": AgentDecision.model_json_schema(),
            "payload": {
                "evidence": [
                    {"evidence_id": "e" + str(i), "text": "contradiction" if i == 4 else "original"}
                    for i in range(5)
                ],
                "original_requirements": {"scope": "immutable"},
                "packet": {"required_evidence_ids": ["e4"], "status": "contested"},
            },
        }
    )
    state = {"evidence": value.payload["evidence"], "context_snapshot": {"code_workspace_binding": {
        "evidence_selection_policy": POLICY}}}
    old = copy.deepcopy(value)
    revised = apply(value, state)
    assert value == old
    for key in ["evidence", "original_requirements", "packet"]:
        assert revised.payload[key] == value.payload[key]
    assert revised.payload["native_check_source_policy"]["read_originals_in_current_run"] == 5
    assert revised.payload["native_check_source_policy"]["max_originals_per_investigation"] == 4
    assert revised.result_schema["properties"]["evidence_ids"]["maxItems"] == 32
    assert revised.result_schema["properties"]["evidence_ids"]["description"] == GUIDANCE
    assert revised.max_output_tokens == value.max_output_tokens
    assert "retained prior/contrary" in GUIDANCE and "capacity gap honestly" in GUIDANCE


def test_old_binding_and_native_verdict_policy_remain_unchanged():
    value = request()
    assert apply(value, {"context_snapshot": {}}) is value
    assert apply(value, {"context_snapshot": {"code_workspace_binding": {
        "evidence_selection_policy": "unknown"}}}) is value
