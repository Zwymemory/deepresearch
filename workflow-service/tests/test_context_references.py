"""New frozen short markers: exact originals, guarded roots, honest byte costs."""
import copy
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from deepresearch_workflow.agent_budget import AgentBudgetGateway
from deepresearch_workflow.agent_protocol import AgentRunBudget, ModelRequest
from deepresearch_workflow.context_dictionary import (
    FIELD_GUIDANCE,
    attach_field_guidance,
    pack,
    repack_appended_values,
    share_appended_strings,
    unpack,
)
from deepresearch_workflow.context_references import (
    GUIDANCE,
    METADATA,
    POLICY,
    STAGING,
    attach,
    decode,
    expand,
    finish_staging,
    shorten,
    stage_for_append,
)
from deepresearch_workflow.graph import WorkflowExecutionError
from deepresearch_workflow.project_summary import (
    ProjectSummaryCoordinator,
    apply_summary,
    baseline,
    byte_size,
    policy_for,
)

from .test_project_summary import Model, Store, gateway, state


def frozen():
    return {"context_snapshot": {"code_workspace_binding": {"context_reference_policy": POLICY}}}


def material():
    literals = [
        {"r": "v0"}, {"r": ["v0"]}, {"r": {"shared_ref": "v0"}},
        {"r": "literal", "another": 1}, {"shared_ref": "v0"},
        {"shared_literal": {"r": "v0"}}, {"shared_fields": ["f0", "literal"]},
        {"shared_literal": {"shared_ref": "v0"}},
    ]
    return {
        "projection_notes": {"bounded_working_set": {"policy": "project-bounded-working-set/1"}},
        "literal_values": literals,
        "repeated_dictionary_values": [
            {
                "item_id": str(index),
                "literal": literals,
                "condition": "原条件更正与反证 " * 40,
                "current_status": "unresolved",
            }
            for index in range(30)
        ],
        "current_original_pages": [{"content": "甲" * 1400}, {"content": "乙" * 1400}],
        "conditions": ["当前条件", "用户更正", "未解决反证"],
        "failed_attempts": [{"errorCode": "UNCHANGED_FAILURE", "pending": True}],
        "conversation_context": {
            "schema_version": "conversation-referents/2",
            "trusted_as_evidence": False,
        },
    }


def test_short_markers_preserve_every_original_and_dictionary_literal_without_mutation():
    source = material()
    before = copy.deepcopy(source)
    old = pack(source, compact=True)
    encoded = pack(source, compact=True, reference_policy=POLICY)
    assert unpack(encoded) == unpack(old) == source == before
    assert encoded[METADATA] == POLICY
    assert encoded["conversation_context"]["schema_version"] == "conversation-referents/2"
    assert byte_size(encoded) < byte_size(old)
    assert unpack(expand(encoded)) == source
    assert shorten(encoded) is encoded
    assert len(unpack(encoded)["current_original_pages"][0]["content"]) == 1400


def test_legacy_absent_policy_is_identity_and_never_adds_reference_metadata():
    source = material()
    encoded = pack(source, compact=True)
    request = ModelRequest(
        name="AgentDecision", instruction="Return JSON", schema={"type": "object"}, payload=encoded
    )
    assert METADATA not in encoded and STAGING not in encoded
    assert attach(request, {}) is request
    assert stage_for_append(encoded, {}) is encoded
    assert expand(encoded) is encoded
    assert "context_reference_policy" not in policy_for(state())
    assert request.model_dump() == copy.deepcopy(request.model_dump())


@pytest.mark.parametrize(
    "changed",
    [
        {"data": {"r": "missing"}},
        {"data": {"r": []}},
        {"data": {"r": 1}},
        {"shared_context_values": {"v0": {"r": "v0"}}},
        {"shared_context_values": {"v0": {"r": "v1"}, "v1": {"r": "v0"}}},
        {"shared_context_values": {"unused": {"r": "missing"}}},
        {"data": {"shared_ref": "v0"}},
        {"data": {"shared_literal": []}},
        {
            "data": {"shared_fields": ["f0", "one"]},
            "context_field_encoding": "shared-context-fields/1",
            "shared_context_fields": {"f0": ["a", "b"]},
        },
        {
            "context_field_encoding": "shared-context-fields/1",
            "shared_context_fields": {"f0": ["a", "a"]},
        },
        {"context_field_encoding": "unknown"},
        {METADATA: "unknown"},
    ],
)
def test_malformed_missing_cycles_unused_entries_and_field_shapes_fail_closed(changed):
    encoded = {"context_encoding": "shared-context-values/1", METADATA: POLICY,
               "shared_context_values": {"v0": "literal"}, "data": {"r": "v0"}}
    encoded.update(changed)
    with pytest.raises(ValueError):
        unpack(encoded)


def test_plaintext_append_stage_escapes_new_and_legacy_marker_shapes_before_sharing():
    source = material()
    short = pack(source, compact=True, reference_policy=POLICY)
    staged = stage_for_append(short, frozen())
    assert staged[STAGING] == POLICY and staged["shared_context_values"] == {}
    with pytest.raises(ValueError, match="staging"):
        unpack(staged)
    navigation = {
        "r": "v0",
        "literals": source["literal_values"],
        "scope": "exact appended scope " * 40,
    }
    staged["appended_navigation"] = copy.deepcopy(navigation)
    staged["appended_copies"] = [copy.deepcopy(navigation)] * 4
    expected = {**source, "appended_navigation": navigation, "appended_copies": [navigation] * 4}
    long = share_appended_strings(staged, compact_identifiers=True)
    revised = repack_appended_values(long)
    assert unpack(revised) == expected
    assert unpack(shorten(revised)) == expected
    assert STAGING not in revised
    assert decode(shorten(revised))["conditions"] == source["conditions"]
    broken = copy.deepcopy(staged)
    broken["shared_context_values"] = {"v0": "ambiguous"}
    with pytest.raises(ValueError, match="staging"):
        finish_staging(broken)


def test_append_string_sharing_and_repack_preserve_existing_short_graph_and_literal_values():
    source = material()
    encoded = pack(source, compact=True, reference_policy=POLICY)
    encoded["appended_strings"] = ["exact long original source ID " * 6] * 5
    expected = {**source, "appended_strings": encoded["appended_strings"]}
    result = repack_appended_values(share_appended_strings(encoded, compact_identifiers=True))
    assert result[METADATA] == POLICY and unpack(result) == expected


def test_final_guidance_preserves_schema_and_dto_identity_and_cannot_use_unfrozen_policy():
    source = material()
    encoded = pack(source, compact=True)
    request = ModelRequest(
        name="AgentDecision",
        instruction='Decode {"shared_ref":"vN"}; never shared_ref values',
        schema={
            "type": "object",
            "description": "Original planning guidance",
            "properties": {"action": {"type": "string"}},
        },
        payload=encoded,
        request_binding={
            "context_encoding": "shared-context-values/1",
            "project_working_set_policy": "project-bounded-working-set/1",
            "personal_context_hash": "a" * 64,
        },
        max_output_tokens=2048,
    )
    request = attach_field_guidance(request)
    before = request.model_dump()
    revised = attach(request, frozen())
    assert request.model_dump() == before
    assert unpack(revised.payload) == source
    assert revised.result_schema["description"].startswith("Original planning guidance")
    assert revised.result_schema["description"].endswith(GUIDANCE)
    assert FIELD_GUIDANCE.replace("shared_ref", "r") in revised.result_schema["description"]
    assert '{"r":"vN"}' in revised.instruction and "shared_ref" not in revised.instruction
    assert revised.request_binding["personal_context_hash"] == "a" * 64
    assert revised.request_binding["project_context_reference_policy"] == POLICY
    assert ModelRequest.model_validate(revised.model_dump(by_alias=True)) == revised
    assert attach(revised, frozen()) == revised
    from deepresearch_workflow.agent_model import OpenAIAgentModel

    from .test_agent_json_transport import json_settings
    adapter = OpenAIAgentModel(json_settings(), None)
    assert (
        hashlib.sha256(adapter.prepare(request).identity).hexdigest()
        != hashlib.sha256(adapter.prepare(revised).identity).hexdigest()
    )
    assert STAGING not in revised.payload
    with pytest.raises(ValueError, match="not frozen"):
        attach(revised, {})


async def test_summary_measures_short_bytes_and_policy_is_in_source_cache_identity():
    s = state()
    s["context_snapshot"]["project_summary_policy"]["projection_encoding"] = (
        "shared-context-values/1"
    )
    s["context_snapshot"]["code_workspace_binding"] = {"context_reference_policy": POLICY}
    payload = {**material(), "observation_history": []}
    store = Store()
    model = Model()
    view = (await ProjectSummaryCoordinator(store).prepare(s, payload, gateway(model)))[
        "project_summary_view"
    ]
    s["project_summary_view"] = view
    actual = apply_summary(s, payload)
    assert actual[METADATA] == POLICY
    assert byte_size(actual) == view["measurement"]["after_bytes"]
    assert policy_for(s)["context_reference_policy"] == POLICY
    assert view["summary"]["context_reference_policy"] == POLICY
    assert not model.calls
    legacy = copy.deepcopy(s)
    legacy["context_snapshot"]["code_workspace_binding"].pop("context_reference_policy")
    with pytest.raises(WorkflowExecutionError, match="differs"):
        apply_summary(legacy, payload)


@pytest.mark.parametrize("method", ["model_call", "settled_model_receipt"])
async def test_short_root_schema_keeps_revocation_before_reservation_or_provider(method):
    source = material()
    source.pop("projection_notes")  # Also protect roots without field sharing.
    source["historical_process_findings"] = [copy.deepcopy(source["conversation_context"])] * 8
    encoded = pack(source, compact=True, reference_policy=POLICY)
    assert encoded["conversation_context"]["schema_version"] == "conversation-referents/2"
    request = ModelRequest(
        name="AgentDecision", instruction="Return JSON", schema={"type": "object"}, payload=encoded
    )
    validator = AsyncMock(
        side_effect=WorkflowExecutionError("revoked", error_code="RESEARCH_MEMORY_REVOKED")
    )
    ledger = SimpleNamespace(reserve=AsyncMock(), settled_model_receipt=AsyncMock())
    model = SimpleNamespace(invoke=AsyncMock())
    g = AgentBudgetGateway(
        run_id="owned",
        claim_token="owned",
        budget=AgentRunBudget(runtime="agent"),
        ledger=ledger,
        model=model,
        guard=AsyncMock(),
        validate_memory=validator,
    )
    ledger.settled_model_receipt.return_value = {
        "request_hash": g._decision_request_hash(request),
        "result": {},
    }
    with pytest.raises(WorkflowExecutionError, match="revoked"):
        await getattr(g, method)("decision", "DECISION", request)
    validator.assert_awaited_once()
    ledger.reserve.assert_not_awaited()
    model.invoke.assert_not_awaited()


async def test_runtime_final_wire_uses_short_summary_bytes_and_includes_complete_guidance():
    from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION
    from deepresearch_workflow.agent_obligations import CLAIMS_VERSION, PLANNER_VERSION

    from .test_agent_first_planning import PlanningLedger, graph
    from .test_agent_first_planning import state as planning_state
    from .test_agent_json_transport import envelope, json_settings
    from .test_question_segments import RecordingAdapter

    s = planning_state()
    s["instruction_policy"] = POLICY_VERSION
    s["planner_contract"] = PLANNER_VERSION
    s["context_snapshot"] = {
        "code_workspace_binding": {"context_reference_policy": POLICY},
        "project_summary_policy": {
            "enabled": True,
            "projection_encoding": "shared-context-values/1",
            "trigger_bytes": 1000,
            "budget_bytes": 24000,
        },
        "recentConversation": ["Scope/correction/contrary material preserved " * 18] * 6,
    }
    raw = __import__(
        "deepresearch_workflow.agent_context", fromlist=["decision_context"]
    ).decision_context(s, AgentRunBudget(runtime="agent"))
    s.update(await ProjectSummaryCoordinator(Store()).prepare(s, raw, gateway(Model())))
    value = {
        "planner_contract": PLANNER_VERSION,
        "claims_contract": CLAIMS_VERSION,
        "action": "stop_with_gaps",
        "reason": "Offline short-reference wire test",
        "gaps": ["No current source"],
        "obligations": [],
        "constraints": [],
    }
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json=envelope(json.dumps(value)))
        )
    ) as client:
        adapter = RecordingAdapter(json_settings(), client)
        await graph(adapter, PlanningLedger(), legacy_fixture=False).decide(s)
    body = json.loads(adapter.prepared.wire)
    actual = json.loads(body["messages"][1]["content"])
    assert actual[METADATA] == POLICY and STAGING not in actual
    assert actual == apply_summary(s, raw)
    assert byte_size(actual) == s["project_summary_view"]["measurement"]["after_bytes"]
    actual.pop("project_summary")
    assert unpack(actual) == baseline(s, raw, policy_for(s))
    schema = json.loads(body["messages"][0]["content"].rsplit("Result JSON Schema:\n", 1)[1])
    assert GUIDANCE in schema["description"]
    assert len(adapter.prepared.wire) <= 131072
