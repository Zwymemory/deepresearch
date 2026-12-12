"""CHECK event capacity is separate from immutable evidence and checkpoint authority."""

import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deepresearch_workflow.agent_budget import canonical
from deepresearch_workflow.agent_evidence_event import (
    MAX_EVENT_BYTES,
    REFERENCE_VERSION,
    jsonb_text_size_bound,
    project_check_event,
)
from deepresearch_workflow.agent_runtime import AutonomousResearchGraph
from deepresearch_workflow.checkpoint_codec import checkpoint_serializer
from deepresearch_workflow.evidence_check import (
    checked_request,
    parse_verifier_response,
    sha,
)
from deepresearch_workflow.graph import WorkflowExecutionError

from .test_evidence_capacity_v4 import packet


def check_event_fixture(source_count=4, *, quote_bytes=36000):
    request, response = packet(source_count)
    for index, (original, relation) in enumerate(
        zip(request["evidence"], response["claims"][0]["relations"], strict=True)
    ):
        text = "Original " + str(index) + ". " + "中😀" * (quote_bytes // source_count // 7)
        original["snapshot"].update(text=text, sha256=sha(text))
        relation["quote"] = text
    request_hash = sha(canonical(request))
    checked_request(request, request_hash)
    parse_verifier_response(canonical(response), request, request_hash)
    verification = {
        "protocol_version": request["protocol_version"],
        "model_call_id": "model:agent:check-owned",
        "request_sha256": request_hash,
        "response_sha256": sha(canonical(response)),
        "response": response,
    }
    observation = {
        "action": "check_claims",
        "check_id": "check-owned",
        "check_ids": ["check-prior", "check-owned"],
        "verification": verification,
    }
    payload = {
        "action": "check_claims",
        "taskId": "owned-task",
        "newEvidence": True,
        "errorCode": None,
        "verification": verification,
        "planVersion": 1,
    }
    return payload, observation


def separator_boundary_fixture():
    payload, observation = check_event_fixture(2)
    response = payload["verification"]["response"]
    first = response["claims"][0]["relations"][0]
    first["quote"] = ""
    # All substitutions below have a fixed-width digest. Target compact JSON
    # at exactly 32768; PostgreSQL's required separator spaces take it over.
    payload["verification"]["response_sha256"] = sha(canonical(response))
    first["quote"] = "A" * (MAX_EVENT_BYTES - len(canonical(payload).encode()))
    payload["verification"]["response_sha256"] = sha(canonical(response))
    assert len(canonical(payload).encode()) == MAX_EVENT_BYTES
    assert jsonb_text_size_bound(payload) > MAX_EVENT_BYTES
    return payload, observation


@pytest.mark.parametrize("source_count", [2, 4, 8])
def test_large_valid_long_quotes_only_project_event_and_keep_contrary_original(source_count):
    payload, observation = check_event_fixture(source_count)
    before = copy.deepcopy((payload, observation))
    assert jsonb_text_size_bound(payload) > MAX_EVENT_BYTES
    result = project_check_event(payload, observation)
    assert (payload, observation) == before
    assert jsonb_text_size_bound(result) <= MAX_EVENT_BYTES
    verification = result["verification"]
    assert "response" not in verification
    for field in ("protocol_version", "model_call_id", "request_sha256", "response_sha256"):
        assert verification[field] == payload["verification"][field]
    assert verification["response_ref"] == {
        "schema_version": REFERENCE_VERSION,
        "check_id": "check-owned",
        "check_ids": ["check-prior", "check-owned"],
        "status": "COMPLETED",
        "trusted_as_evidence": False,
    }
    if source_count == 8:
        assert observation["verification"]["response"]["claims"][0]["relations"][4][
            "relation"
        ] == "refutes"


@pytest.mark.parametrize(
    "protocol", ["evidence-check/1", "evidence-check/2", "evidence-check/3", "evidence-check/4"]
)
def test_legacy_protocol_metadata_and_small_event_bytes_are_preserved(protocol):
    payload, observation = check_event_fixture(2, quote_bytes=140)
    payload["verification"]["protocol_version"] = protocol
    before = canonical(payload)
    assert project_check_event(payload, observation) is payload
    assert canonical(payload) == before
    large, observation = check_event_fixture(2)
    large["verification"]["protocol_version"] = protocol
    assert project_check_event(large, observation)["verification"]["protocol_version"] == protocol


def test_compact_fits_but_jsonb_separator_spaces_exceed_limit():
    payload, observation = separator_boundary_fixture()
    assert "response_ref" in project_check_event(payload, observation)["verification"]


@pytest.mark.parametrize("change", ["changed_hash", "missing_check", "foreign_verification"])
def test_invalid_native_reference_cannot_hide_in_large_event(change):
    payload, observation = check_event_fixture()
    if change == "changed_hash":
        payload["verification"]["response_sha256"] = "0" * 64
    elif change == "missing_check":
        observation.pop("check_id")
    else:
        observation["verification"] = {}
    with pytest.raises(WorkflowExecutionError) as error:
        project_check_event(payload, observation)
    assert error.value.error_code == "CHECK_EVENT_REFERENCE_INVALID"


def test_oversized_other_metadata_still_fails_instead_of_swallowing_error():
    payload, observation = check_event_fixture()
    payload["taskId"] = "x" * MAX_EVENT_BYTES
    with pytest.raises(WorkflowExecutionError) as error:
        project_check_event(payload, observation)
    assert error.value.error_code == "CHECK_EVENT_CAPACITY"


async def test_actual_act_returns_complete_checkpoint_update_and_projects_only_event():
    _, observation = check_event_fixture(8)
    state = {
        "run_id": "owned-run",
        "decision_steps": 1,
        "decision": {"action": "check_claims", "task_id": "owned-task"},
        "plan_version": 1,
        "evidence": [],
        "candidates": [],
        "packet": {},
    }
    packet = {**copy.deepcopy(observation), "records": []}
    update = {
        "observations": [observation],
        "packet": packet,
        "investigations": {"owned": {"packet": packet, "history": [copy.deepcopy(packet)]}},
    }
    runtime = SimpleNamespace(
        guard=AsyncMock(),
        _act=AsyncMock(return_value=update),
        progress_marker=AutonomousResearchGraph.progress_marker,
        ledger=SimpleNamespace(summary=AsyncMock(return_value={})),
        claim_token="owned-claim",
        emit=AsyncMock(),
    )
    original = copy.deepcopy((state, observation, packet))
    result = await AutonomousResearchGraph.act(runtime, state)
    event = runtime.emit.await_args.args[2]
    assert "response_ref" in event["verification"]
    assert (state, observation, packet) == original
    assert result["packet"]["verification"]["response"] == observation["verification"]["response"]
    assert result["investigations"]["owned"]["history"][0]["verification"] == observation[
        "verification"
    ]
    serializer = checkpoint_serializer()
    restored = serializer.loads_typed(serializer.dumps_typed(result))
    assert restored == result
    assert sha(canonical(restored["packet"]["verification"]["response"])) == observation[
        "verification"
    ]["response_sha256"]


def test_jsonb_size_bound_includes_utf8_and_numeric_expansion():
    value = {"text": "中😀\n\t\"\\", "positive": 1e30, "negative": -1e-20}
    assert jsonb_text_size_bound(value) > len(canonical(value).encode())
