"""Initial formatting effort and question coverage; no extra semantic retries or facts."""
import copy
import json

import pytest

from deepresearch_workflow.agent_model import OpenAIAgentModel
from deepresearch_workflow.agent_obligations import ObligationDecision, obligation_drafts
from deepresearch_workflow.agent_question_segments import question_segments
from deepresearch_workflow.agent_requirements import RequirementError, freeze_requirements
from deepresearch_workflow.project_initial_planning import GUIDANCE, POLICY, apply

from .test_agent_json_transport import json_settings
from .test_project_reasoning import request


def fixture():
    value = request().model_copy(
        update={
            "result_schema": ObligationDecision.model_json_schema(),
            "payload": {
                "personal_memory": {"format": "ʕง•ᴥ•ʔง."},
                "original_question": "继续上次研究。",
            },
        }
    )
    return value, {
        "context_snapshot": {"code_workspace_binding": {"initial_planning_policy": POLICY}}
    }


def test_initial_low_effort_retains_output_cap_original_inputs_and_legacy_high_bytes():
    value, state = fixture()
    original = copy.deepcopy(value)
    adapter = OpenAIAgentModel(json_settings(), None)
    old_wire = adapter.prepare(value).wire
    revised = apply(value, state, continuation=False)
    body = json.loads(adapter.prepare(revised).wire)
    assert body["reasoning_effort"] == "low" and body["thinking"] == {"type": "enabled"}
    assert body["max_tokens"] == value.max_output_tokens == 8192
    assert revised.payload == value.payload and revised.instruction == value.instruction
    assert revised.result_schema["properties"]["constraints"]["description"] == GUIDANCE
    assert value == original and adapter.prepare(value).wire == old_wire
    assert json.loads(old_wire)["reasoning_effort"] == "high"
    # Later diagnosis/patch/check decisions retain their original high effort.
    assert apply(value, state, continuation=True) is value
    assert (
        json.loads(adapter.prepare(apply(value, state, continuation=True)).wire)["reasoning_effort"]
        == "high"
    )


@pytest.mark.parametrize("change", ["legacy", "other_policy", "frozen_manifest", "existing_tasks"])
def test_new_policy_cannot_change_old_or_already_frozen_planning(change):
    value, state = fixture()
    if change == "legacy":
        state["context_snapshot"] = {}
    elif change == "other_policy":
        state["context_snapshot"]["code_workspace_binding"]["initial_planning_policy"] = "unknown"
    elif change == "frozen_manifest":
        state["original_requirements"] = {"manifest_sha256": "frozen"}
    else:
        state["tasks"] = [{"task_id": "frozen"}]
    assert apply(value, state, continuation=False) is value


def test_context_leadin_can_be_assigned_without_adding_fact_goal_and_omission_still_fails():
    question = "继续上次研究。核实数据库连接故障是否返回503。"
    segments = question_segments(question)["segments"]
    assert len(segments) == 2
    unknown = {
        "status": "unknown",
        "value": None,
        "reason": "no effective release/date established",
    }
    obligations = [
        {
            "text": "核实数据库连接故障是否返回503",
            "segment_ids": [segments[1]["segment_id"]],
            "kind": "factual",
            "applicability": {
                "subject": "database connection failure",
                "version": unknown,
                "valid_at": unknown,
                "conditions": [],
            },
        }
    ]
    constraints = [
        {"role": "source", "segment_ids": [segments[0]["segment_id"]], "obligation_indices": [0]}
    ]
    drafts = obligation_drafts(question, obligations, constraints)
    manifest = freeze_requirements("owned", question, drafts)
    assert len(manifest["requirements"]) == 1
    assert "继续上次研究" in json.dumps(manifest, ensure_ascii=False)
    with pytest.raises(RequirementError, match="REQUIREMENT_QUESTION_REGION_UNASSIGNED"):
        freeze_requirements("owned", question, obligation_drafts(question, obligations, []))
