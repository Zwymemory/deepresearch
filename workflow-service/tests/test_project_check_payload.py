"""CHECK capacity changes serialization only and binds recoverable outer receipts."""

import copy
from types import SimpleNamespace

import pytest

from deepresearch_workflow import evidence_check as check
from deepresearch_workflow import evidence_quotes as quotes
from deepresearch_workflow import project_check_payload as payload
from deepresearch_workflow.agent_budget import canonical
from deepresearch_workflow.evidence_client import HttpEvidenceBackend
from deepresearch_workflow.graph import WorkflowExecutionError

from .test_evidence_capacity_v4 import packet

POLICY = check.PROJECT_PAYLOAD_POLICY
SCOPE = {"tenant_id": "tenant", "owner_id": "owner", "project_id": "project"}


def fixture():
    request, _ = packet(8)
    sources = request["evidence"]
    for row in sources:
        text = row["evidence_id"] + ("🧪" * 1100)
        row.update(
            SCOPE,
            record_type="Evidence",
            run_id="run",
            availability="available",
            freshness="fresh",
            validity="unassessed",
        )
        row["snapshot"].update(text=text, sha256=check.sha(text), offset_unit="unicode_codepoint")
    context = request["original_context"]
    request["claims"].append({**request["claims"][0], "claim_id": "another-claim"})
    context["obligations"].append({"requirement_id": "another-requirement"})
    context["claim_bindings"].append(
        {
            "claim_index": 1,
            "criterion_id": "another-criterion",
            "requirement_id": "another-requirement",
        }
    )
    context["question"] += "x" * 40000
    state = {
        "run_id": "run",
        "claim_token": "claim",
        "evidence": sources,
        "context_snapshot": {
            "agent_scope": SCOPE,
            "code_workspace_binding": {
                "evidence_capacity_policy": "project-evidence-capacity/1",
                payload.POLICY_FIELD: POLICY,
            },
        },
    }
    value = {
        "claims": {
            claim["claim_id"]: {
                "answer_alignment": "unresolved",
                "limitations": [],
                "relations": {
                    row["evidence_id"]: {
                        "relation": "insufficient",
                        "source_alignment": "unresolved",
                        "reason": "Synthetic exact quote",
                        "quote": {"start_paragraph": 0, "end_paragraph": 0},
                    }
                    for row in sources
                },
            }
            for claim in request["claims"]
        },
        "planning_alignment": {"status": "uncertain", "reason": "Fixture only"},
        "follow_up_actions": [],
    }
    return state, request, value


def test_wide_request_response_and_lossless_outer_quote_references():
    state, request, value = fixture()
    request_hash = check.sha(canonical(request))
    assert len(canonical(request).encode()) > 65536
    with pytest.raises(check.EvidenceCheckError, match="CHECK_TOO_LARGE"):
        check.checked_request(request, request_hash)
    assert check.checked_request(request, request_hash, payload_policy=POLICY) == request
    encoding = quotes.KEYED_ENCODING
    response = quotes.expand(value, request, request_hash, encoding=encoding, payload_policy=POLICY)
    assert 65536 < len(canonical(response).encode()) < 131072
    assert (
        check.parse_verifier_response(
            canonical(response),
            request,
            request_hash,
            payload_policy=POLICY,
        ).response
        == response
    )
    records = [
        {"record_type": "Claim", "evidence_links": proposal["relations"]}
        for proposal in response["claims"]
    ]
    # The native response and native Claim links deliberately retain separate exact copies.
    result = {
        "check_id": request["check_id"],
        "investigation_id": request["investigation_id"],
        "records": copy.deepcopy(records),
        "verification": {
            "protocol_version": request["protocol_version"],
            "model_call_id": "model:check",
            "request_sha256": request_hash,
            "response_sha256": check.sha(canonical(response)),
            "response": response,
        },
    }
    assert len(canonical(result).encode()) > 120000
    wrapped = payload.pack_tool_result(state, result)
    assert payload.packed(wrapped)
    assert len(canonical(wrapped).encode()) < 120000
    assert payload.jsonb_text_size_bound(wrapped) <= 131072
    assert payload.restore_tool_result(state, wrapped) == result
    assert wrapped["result"]["verification"]["response_sha256"] == check.sha(canonical(response))
    for key, altered in (
        ("owner_id", "other"),
        ("freshness", "stale"),
        ("availability", "unavailable"),
        ("run_id", "prior-run"),
    ):
        changed = copy.deepcopy(state)
        changed["evidence"][0][key] = altered
        with pytest.raises(WorkflowExecutionError) as rejected:
            payload.restore_tool_result(changed, wrapped)
        assert rejected.value.error_code == payload.INVALID
    wrong_offset = copy.deepcopy(wrapped)
    wrong_offset["result"]["records"][0]["evidence_links"][0]["quote"]["start"] = 1
    with pytest.raises(WorkflowExecutionError):
        payload.restore_tool_result(state, wrong_offset)
    tampered = copy.deepcopy(wrapped)
    changed_result = copy.deepcopy(result)
    changed_result["records"][0]["decision_status"] = "supported"
    tampered["result"]["records"][0]["decision_status"] = "supported"
    tampered["result_sha256"] = check.sha(canonical(changed_result))
    with pytest.raises(WorkflowExecutionError):
        payload.restore_tool_result(state, tampered)
    without = {**state, "evidence": state["evidence"][1:]}
    with pytest.raises(WorkflowExecutionError):
        payload.restore_tool_result(without, wrapped)
    old = {"run_id": "run", "context_snapshot": {}}
    assert payload.pack_tool_result(old, result) is result
    with pytest.raises(WorkflowExecutionError):
        payload.restore_tool_result(old, wrapped)


def test_payload_exact_utf8_limits_and_protocol_binding():
    _, request, value = fixture()
    question = request["original_context"]["question"]
    request["original_context"]["question"] = question + "x" * (
        131072 - len(canonical(request).encode())
    )
    full = canonical(request)
    assert len(full.encode()) == 131072
    assert check.checked_request(request, check.sha(full), payload_policy=POLICY) == request
    response = quotes.expand(
        value, request, check.sha(full), encoding=quotes.KEYED_ENCODING, payload_policy=POLICY
    )
    response_bytes = canonical(response)
    raw = response_bytes + " " * (131072 - len(response_bytes.encode()))
    assert check.parse_verifier_response(raw, request, check.sha(full), payload_policy=POLICY)
    with pytest.raises(check.EvidenceCheckError, match="CHECK_TOO_LARGE"):
        check.parse_verifier_response(raw + " ", request, check.sha(full), payload_policy=POLICY)
    request["original_context"]["question"] += "x"
    with pytest.raises(check.EvidenceCheckError, match="CHECK_TOO_LARGE"):
        check.checked_request(request, check.sha(canonical(request)), payload_policy=POLICY)
    request["protocol_version"] = "evidence-check/3"
    with pytest.raises(check.EvidenceCheckError, match="CHECK_REQUEST_BINDING_INVALID"):
        check.checked_request(request, check.sha(canonical(request)), payload_policy=POLICY)


async def test_packed_result_requires_live_native_exact_authorization_metadata():
    state, request, _ = fixture()
    result = {
        "schema_version": payload.TOOL_REFERENCE,
        "run_id": state["run_id"],
        "result_sha256": "e" * 64,
        "records_sha256": "f" * 64,
        "result": {
            "check_id": request["check_id"],
            "investigation_id": request["investigation_id"],
            "verification": {"request_sha256": "a" * 64, "response_sha256": "b" * 64},
        },
    }
    backend = HttpEvidenceBackend(
        client=None, java_base_url="http://fixture.test", service_tokens=SimpleNamespace()
    )
    metadata = {
        **result["result"]["verification"],
        "check_id": request["check_id"],
        "investigation_id": request["investigation_id"],
        "status": "COMPLETED",
        "result_sha256": result["result_sha256"],
        "records_sha256": result["records_sha256"],
    }

    async def post(path, body):
        assert path.endswith("/investigations")
        assert body == {
            "identifiers": backend.identifiers(state, {"task_id": "task"}, "call"),
            "check_id": request["check_id"],
            "investigation_id": request["investigation_id"],
        }
        return metadata

    backend.post = post
    await backend.authorize_tool_result(state, {"task_id": "task"}, "call", result)
    tampered = {**result, "records_sha256": "d" * 64, "result_sha256": "c" * 64}
    with pytest.raises(WorkflowExecutionError):
        await backend.authorize_tool_result(state, {"task_id": "task"}, "call", tampered)
    metadata["response_sha256"] = "c" * 64
    with pytest.raises(WorkflowExecutionError) as denied:
        await backend.authorize_tool_result(state, {"task_id": "task"}, "call", result)
    assert denied.value.error_code == "CHECK_TOOL_RESULT_AUTHORIZATION_DENIED"
