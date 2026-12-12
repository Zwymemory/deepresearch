"""Whole plan vs batch navigation changes neither request scope nor semantic verdicts."""

import copy

from deepresearch_workflow.agent_protocol import ModelRequest
from deepresearch_workflow.project_check_partition import POLICY, partition_notice


def test_bounded_check_is_explicitly_different_from_the_full_unchanged_plan():
    original = {
        "protocol_version": "evidence-check/3",
        "claims": [{"text": "one"}, {"text": "two"}],
        "original_context": {
            "question": "Explain all four conditions.",
            "obligations": [
                {"requirement_id": "r" + str(i), "text": "condition " + str(i)} for i in range(4)
            ],
            "constraints": [{"role": "source", "text": "actual"}],
            "claim_bindings": [
                {"requirement_id": "r0", "claim_index": 0},
                {"requirement_id": "r2", "claim_index": 1},
            ],
        },
    }
    request = ModelRequest(
        name="EvidenceCheck",
        instruction="Original semantic gates.",
        payload=original,
        schema={"type": "object"},
        max_output_tokens=4096,
        request_binding={"instruction_policy": "agent-obligation-instruction/4"},
    )
    before = copy.deepcopy(request)
    state = {"context_snapshot": {"code_workspace_binding": {"verifier_partition_policy": POLICY}}}
    value = partition_notice(request, original, state)
    assert value.payload["original_context"] == before.payload["original_context"]
    assert value.payload["claims"] == before.payload["claims"]
    assert value.result_schema == before.result_schema
    assert value.max_output_tokens == before.max_output_tokens and request == before
    nav = value.payload["project_check_partition"]
    assert nav["full_plan_obligation_count"] == 4
    assert nav["current_batch_obligation_indexes"] == [0, 2]
    assert nav["outside_this_batch_obligation_indexes"] == [1, 3]
    assert nav["trusted_as_evidence"] is False
    assert "missing or misclassified obligation/condition" in value.instruction
    assert (
        "Neither this navigation nor a complete plan proves evidence support" in value.instruction
    )
    assert partition_notice(request, original, {"context_snapshot": {}}) is request
