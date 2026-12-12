"""Current CHECK authority, exact historical restoration and conservative frontier."""
import copy
import hashlib
import json

import pytest

from deepresearch_workflow import project_check_working_set as working
from deepresearch_workflow import project_context_archive as archive
from deepresearch_workflow.agent_budget import canonical
from deepresearch_workflow.agent_context import decision_context
from deepresearch_workflow.agent_protocol import AgentDecision, AgentRunBudget
from deepresearch_workflow.context_references import POLICY as REFERENCES
from deepresearch_workflow.graph import WorkflowExecutionError

from .test_agent_context import context
from .test_project_bounded_working_set import reader
from .test_project_bounded_working_set import state as archive_state


def fixture(rounds=3):
    state = context()
    state.update(
        run_id="owned",
        decision={"action": "search"},
        context_snapshot=archive_state()["context_snapshot"],
        evidence=[],
        requested_scopes=["run_verification"],
    )
    binding = state["context_snapshot"]["code_workspace_binding"]
    binding.update(context_reference_policy=REFERENCES, check_working_set_policy=working.POLICY)
    original = copy.deepcopy(state["packet"])
    packets = []
    for index in range(rounds):
        packet = copy.deepcopy(original)
        packet.update(
            check_id=f"check-round-{index}", investigation_id="native-group", dispute_round=index
        )
        packet["records"][0]["claim_id"] = f"claim-version-{index}"
        packet["records"][1].update(
            claim_id=f"claim-version-{index}",
            decision_id=f"decision-{index}",
            rationale=f"Unresolved contrary rationale😀 {index}",
        )
        packet["gaps"] = [f"Still unresolved condition {index}"]
        packet["follow_up_actions"] = [{"action": "search", "query": f"Missing original {index}"}]
        packets.append(packet)
    state["packet"] = packets[-1]
    state["investigations"] = {
        "investigation-one": {
            "claim_specs": copy.deepcopy(original["claim_specs"]),
            "task_ids": ["task-one"],
            "packet": packets[-1],
            "history": packets,
        }
    }
    state["observations"] = [
        {"action": "check_claims", **copy.deepcopy(packet)} for packet in packets
    ]
    state["observations"][-1]["draft_curation"] = {"status": "unchanged frozen claims"}
    state.update(archive.capture(state))
    return state


def projected(state):
    return decision_context(state, AgentRunBudget(runtime="agent"))


def missing_fixture(rounds=3):
    """Known native missing-support shape, with distinct non-droppable gaps."""
    state = fixture(rounds)
    entry = state["investigations"]["investigation-one"]
    for index, packet in enumerate(entry["history"]):
        claim, decision = packet["records"]
        quote = f"Exact original evidence {index}😀"
        claim.update(
            decision_status="insufficient",
            freshness="fresh",
            evidence_links=[
                {
                    "evidence_id": "evidence-one",
                    "relation": "insufficient",
                    "assessment_method": "model_proposal",
                    "assessment_ref": f"assessment-{index}",
                    "quote": {
                        "text": quote,
                        "start": 0,
                        "end": len(quote),
                        "sha256": hashlib.sha256(quote.encode()).hexdigest(),
                    },
                }
            ],
        )
        decision.update(
            decision_status="insufficient",
            adopted_evidence_ids=[],
            dismissed_evidence=[
                {"evidence_id": "evidence-one", "reason": f"Historical dismissal condition {index}"}
            ],
            unresolved_evidence_ids=[f"unresolved-evidence-{index}"],
            rationale=working.RATIONALE_PREFIX
            + canonical(
                {
                    "public_basis": [
                        {
                            "evidence_id": "evidence-one",
                            "reason": f"Historical public explanation {index}😀",
                        }
                    ],
                    "limitations": [f"Historical limitation {index}"],
                }
            ),
            gaps=[f"Unique native gap {index}"],
        )
        packet["records"].append(
            {
                "record_type": "Challenge",
                "schema_version": "0.1.0",
                "claim_id": claim["claim_id"],
                "challenge_id": f"challenge-{index}",
                "kind": "missing_support",
                "status": "open",
                "task_id": "task-one",
                "evidence_ids": ["evidence-one"],
                "requested_actions": ["search"],
                "response_decision_id": None,
                "remaining_gaps": [f"Unique challenge gap {index}"],
            }
        )
    state["packet"] = entry["packet"] = entry["history"][-1]
    state["observations"] = [
        {"action": "check_claims", **copy.deepcopy(packet)} for packet in entry["history"]
    ]
    state.update(archive.capture(state))
    return state


def test_current_packet_and_native_records_complete_once_with_exact_overlay():
    state = fixture()
    payload = projected(state)
    before = copy.deepcopy(state)
    current = payload["packet"]["check_ref"]
    records = working._refs(payload["canonical_objects"]["checks"][current], "record_ref")
    result = working.apply(payload, state)
    assert (
        result["canonical_objects"]["checks"][current]
        == payload["canonical_objects"]["checks"][current]
    )
    assert all(
        result["canonical_objects"]["records"][key] == payload["canonical_objects"]["records"][key]
        for key in records
    )
    assert len(result["canonical_objects"]["records"]) == len(records)
    assert (
        sum(
            row.get("schema_version") == working.OVERLAY
            for row in result["canonical_objects"]["checks"].values()
        )
        == 1
    )
    text = canonical(result)
    for index in range(2):
        assert f"Unresolved contrary rationale😀 {index}" in text
        assert f"Still unresolved condition {index}" in text
        assert f"Missing original {index}" in text
    assert result["tasks"] == payload["tasks"] and state == before


@pytest.mark.parametrize(
    "missing",
    [
        "check_working_set_policy",
        "context_reference_policy",
        "working_set_policy",
        "source_preview_policy",
    ],
)
def test_old_policy_or_missing_prerequisite_returns_identical_object(missing):
    state = fixture()
    state["context_snapshot"]["code_workspace_binding"].pop(missing)
    payload = projected(state)
    assert working.apply(payload, state) is payload


def test_opt_out_does_not_externalize_and_unexpected_canonical_table_is_untouched():
    state = fixture()
    payload = projected(state)
    altered = copy.deepcopy(payload)
    altered["canonical_objects"]["unexpected"] = {"must": "remain"}
    assert working.apply(altered, state) is altered
    state["context_snapshot"]["personal_memory_enabled"] = False
    assert working.apply(payload, state) is payload


def test_unknown_packet_difference_and_curation_overlay_difference_stay_complete():
    state = fixture()
    state["investigations"]["investigation-one"]["history"][0]["counterevidence"] = {
        "text": "Old unquoted contrary original"
    }
    state["observations"][-1]["correction"] = (
        "A current correction must not be folded into curation"
    )
    payload = projected(state)
    result = working.apply(payload, state)
    old = payload["investigations"][0]["history"][0]["check_ref"]
    latest_observation = payload["observations"][0]["check_ref"]
    assert result["canonical_objects"]["checks"][old] == payload["canonical_objects"]["checks"][old]
    assert (
        result["canonical_objects"]["checks"][latest_observation]
        == payload["canonical_objects"]["checks"][latest_observation]
    )
    assert "Old unquoted contrary original" in canonical(result)
    assert "A current correction" in canonical(result)


def test_supported_old_claim_with_refuting_link_is_still_active():
    state = fixture(2)
    for packet in state["investigations"]["investigation-one"]["history"]:
        packet["records"][0]["decision_status"] = "supported"
        packet["records"][1]["decision_status"] = "supported"
    old = state["investigations"]["investigation-one"]["history"][0]["records"][0]
    old["evidence_links"][0]["relation"] = "refutes"
    old["evidence_links"][0]["condition"] = "Only under the historical countercondition"
    state["packet"] = state["investigations"]["investigation-one"]["packet"]
    payload = projected(state)
    result = working.apply(payload, state)
    assert "refutes" in canonical(result["prior_check_constraints"])
    assert "Only under the historical countercondition" in canonical(
        result["prior_check_constraints"]
    )


def test_annotated_record_reference_preserves_full_unknown_active_record():
    state = fixture()
    payload = projected(state)
    current = working._refs(
        payload["canonical_objects"]["checks"][payload["packet"]["check_ref"]], "record_ref"
    )
    old = next(key for key in payload["canonical_objects"]["records"] if key not in current)
    payload["unknown_current_binding"] = {
        "record_ref": old,
        "annotation": "A semantic field not understood by this policy",
    }
    result = working.apply(payload, state)
    assert (
        result["canonical_objects"]["records"][old] == payload["canonical_objects"]["records"][old]
    )
    assert result["unknown_current_binding"] == payload["unknown_current_binding"]


async def test_historical_locator_executes_guarded_reader_and_survives_another_check():
    state = fixture(2)
    result = working.apply(projected(state), state)
    reference = next(
        row
        for row in result["canonical_objects"]["checks"].values()
        if row.get("schema_version") == working.REFERENCE
    )
    decision = AgentDecision.model_validate(
        {**reference["context_restore"], "reason": "Read the exact prior packet"}
    )
    query = archive.query_for(decision)
    source = archive.catalog(state)[query["source_id"]]
    old_text = source["text"]
    first, last = reference["record_codepoints"]
    packet = json.loads(old_text[first:last])
    assert working.digest(packet) == reference["record_sha256"]
    entry = state["investigations"]["investigation-one"]
    appended = copy.deepcopy(entry["packet"])
    appended["check_id"] = "check-third"
    entry["history"].append(appended)
    entry["packet"] = appended
    state["packet"] = appended
    state.update(archive.capture(state))
    assert archive.catalog(state)[query["source_id"]]["text"] == old_text
    runtime, gateway = reader()
    before = copy.deepcopy(state)
    page = await archive.read(runtime, state, "old-check", query, gateway)
    assert page["content"] == old_text[query["start"]:query["end"]]
    assert not page["trusted_as_evidence"] and state == before
    runtime.progress_memory.validate.side_effect = WorkflowExecutionError("revoked")
    with pytest.raises(WorkflowExecutionError, match="revoked"):
        await archive.read(runtime, state, "old-check-again", query, gateway)
    assert gateway.tool_call.await_count == 1


def test_typed_old_insufficiency_archives_only_explanation_and_quote_with_exact_scope():
    state = missing_fixture()
    payload = projected(state)
    before = copy.deepcopy(state)
    result = working.apply(payload, state)
    current = payload["packet"]["check_ref"]
    assert (
        result["canonical_objects"]["checks"][current]
        == payload["canonical_objects"]["checks"][current]
    )
    for ref in working._refs(payload["canonical_objects"]["checks"][current], "record_ref"):
        assert (
            result["canonical_objects"]["records"][ref]
            == payload["canonical_objects"]["records"][ref]
        )
    text = canonical(result)
    assert "Historical public explanation 2😀" in text
    for index in range(2):
        assert f"Historical public explanation {index}😀" not in text
        for fragment in (
            "Unique native gap",
            "Unique challenge gap",
            "Historical dismissal condition",
            "Historical limitation",
        ):
            assert f"{fragment} {index}" in text
        assert f"unresolved-evidence-{index}" in text
        old_ref = payload["investigations"][0]["history"][index]["check_ref"]
        frontier = next(
            row for row in result["prior_check_constraints"] if row.get("check_ref") == old_ref
        )
        assert "missing_support" in canonical(frontier)
        archived = result["canonical_objects"]["checks"][old_ref]
        source = archive.catalog(state)[archived["context_archive_source_id"]]
        start, end = archived["record_codepoints"]
        exact = source["text"][start:end]
        assert json.loads(exact) == state["investigations"]["investigation-one"]["history"][index]
        assert hashlib.sha256(exact.encode()).hexdigest() == archived["record_sha256"]
    assert "enterprise production" in text and state == before


@pytest.mark.parametrize(
    "change", ["refutes", "unknown_link", "unknown_rationale", "correction", "conflict_challenge"]
)
def test_insufficient_verdict_never_hides_structured_contrary_or_unknown_material(change):
    state = missing_fixture(2)
    old = state["investigations"]["investigation-one"]["history"][0]
    if change == "refutes":
        old["records"][0]["evidence_links"][0]["relation"] = "refutes"
    elif change == "unknown_link":
        old["records"][0]["evidence_links"][0]["unrecognized_condition"] = (
            "Retain the countercondition"
        )
    elif change == "unknown_rationale":
        old["records"][1]["rationale"] = working.RATIONALE_PREFIX + canonical(
            {
                "public_basis": [],
                "limitations": [],
                "unrecognized_correction": "Keep this explanation",
            }
        )
    elif change == "correction":
        old["records"][1]["correction"] = "Do not externalize this changed conclusion"
    else:
        old["records"][2]["kind"] = "direct_conflict"
    payload = projected(state)
    result = working.apply(payload, state)
    assert not any("missing_support" in item for group in result["prior_check_constraints"]
        for item in group["constraints"])
    assert canonical(old["records"][1]["rationale"]) in canonical(result)
    if change == "refutes":
        assert "refutes" in canonical(result["prior_check_constraints"])
    elif change == "unknown_link":
        assert "Retain the countercondition" in canonical(result)
    elif change == "correction":
        assert "Do not externalize this changed conclusion" in canonical(result)


@pytest.mark.parametrize("change", ["scope", "verification"])
def test_unmatched_scope_and_unknown_receipt_fields_keep_historical_packet_complete(change):
    state = missing_fixture(2)
    old = state["investigations"]["investigation-one"]["history"][0]
    if change == "scope":
        old["claim_specs"][0]["applicability"]["conditions"] = ["A different applicable condition"]
    else:
        old["verification"] = {
            "unrecognized_correction": "A receipt addition not understood by this policy"
        }
    payload = projected(state)
    result = working.apply(payload, state)
    ref = payload["investigations"][0]["history"][0]["check_ref"]
    assert result["canonical_objects"]["checks"][ref] == payload["canonical_objects"]["checks"][ref]


async def test_externalized_old_explanation_pages_restore_verbatim_and_hash_tamper_is_rejected():
    state = missing_fixture(2)
    result = working.apply(projected(state), state)
    ref = next(
        row
        for row in result["canonical_objects"]["checks"].values()
        if row.get("schema_version") == working.REFERENCE
    )
    action = AgentDecision.model_validate(
        {**ref["context_restore"], "reason": "Restore the exact historical explanation"}
    )
    initial = archive.query_for(action)
    runtime, gateway = reader()
    start, end = ref["record_codepoints"]
    chunks = []
    while start < end:
        query = {**initial, "start": start, "end": min(end, start + archive.MAX_PAGE)}
        page = await archive.read(runtime, state, f"page-{start}", query, gateway)
        chunks.append(page["content"])
        assert page["trusted_as_evidence"] is False
        start = query["end"]
    exact = "".join(chunks)
    assert hashlib.sha256(exact.encode()).hexdigest() == ref["record_sha256"]
    assert json.loads(exact) == state["investigations"]["investigation-one"]["history"][0]
    assert "Historical public explanation 0😀" in exact and gateway.tool_call.await_count == len(
        chunks
    )
    state["context_archive_objects"][
        ref["context_archive_source_id"].removeprefix("context-object:")
    ] += "changed"
    with pytest.raises(WorkflowExecutionError) as failure:
        await archive.read(runtime, state, "tampered", initial, gateway)
    assert failure.value.error_code == "CONTEXT_ARCHIVE_INVALID"
    assert gateway.tool_call.await_count == len(chunks)
