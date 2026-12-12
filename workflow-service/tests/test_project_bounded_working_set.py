"""New frozen projection: stable archives, bounded process copies, mandatory facts."""

import copy
import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from deepresearch_workflow import project_context_archive as archive
from deepresearch_workflow.agent_budget import AgentBudgetGateway, canonical
from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION
from deepresearch_workflow.agent_protocol import AgentRunBudget, AgentState, ModelRequest
from deepresearch_workflow.agent_runtime import AutonomousResearchGraph
from deepresearch_workflow.checkpoint_codec import checkpoint_serializer
from deepresearch_workflow.context_dictionary import (
    FIELD_GUIDANCE,
    attach_field_guidance,
    pack,
    repack_appended_values,
    share_appended_strings,
    unpack,
)
from deepresearch_workflow.graph import WorkflowExecutionError
from deepresearch_workflow.project_summary import ProjectSummaryCoordinator
from deepresearch_workflow.project_working_memory import bounded_projection

from .test_decision_contract import context
from .test_project_summary import Store


def state():
    return {
        "run_id": "owned",
        "decision": {"action": "search"},
        "observations": [],
        "candidates": [],
        "evidence": [],
        "investigations": {},
        "requested_scopes": ["run_verification"],
        "context_snapshot": {
            "personal_memory_enabled": True,
            "code_workspace_binding": {
                "workspace_id": "owned",
                "memory_projection": "project-working-memory/2",
                "operation_contract": "project-operation/1",
                "context_archive_policy": archive.POLICY,
                "source_preview_policy": archive.PAGED_SOURCE_POLICY,
                "wire_policy": "project-wire-budget/4",
                "working_set_policy": archive.WORKING_SET_POLICY,
            },
        },
    }


def observation(index):
    return {
        "action": "search",
        "tool": "run_verification",
        "query": "registered read",
        "verification": {
            "profile": "project-workspace/1",
            "workspace": "owned",
            "operation": "read",
            "artifact_id": f"verify-{index}",
            "path": "src/current.py",
            "start": 1,
            "end": 10,
            "total_lines": 10,
            "file_sha256": str(index).zfill(64),
            "content": "complete original😀" * 140,
            "workspace_revision": str(index),
        },
        "errorCode": None,
    }


def projected(s):
    return bounded_projection(
        {
            "projection_notes": {},
            "candidates": copy.deepcopy(s["candidates"]),
            "evidence": copy.deepcopy(s["evidence"]),
            "observations": copy.deepcopy(s["observations"][-1:]),
            "observation_history": copy.deepcopy(s["observations"]),
            "current_work_summary": {},
        },
        s,
    )


def reader():
    async def invoke(*args):
        return await args[-1]()

    runtime = SimpleNamespace(
        guard=AsyncMock(),
        claim_token="owned",
        progress_memory=SimpleNamespace(validate=AsyncMock()),
    )
    gateway = SimpleNamespace(tool_call=AsyncMock(side_effect=invoke))
    return runtime, gateway


async def test_references_and_navigation_versions_survive_ring_rollover_checkpoint_and_revocation():
    s = state()
    s["observations"] = [observation(0)]
    before = copy.deepcopy(s)
    updates = archive.capture(s)
    assert s == before
    s.update(updates)
    view = archive.projection(projected(s), s)
    original_id = projected(s)["observations"][0]["verification"]["context_archive_source_id"]
    original_text = archive.catalog(s)[original_id]["text"]
    navigation_id = next(
        row["source_id"]
        for row in view["frozen_context_archive"]["sources"]
        if row["collection"] == "context-project-navigation"
    )
    original_navigation = archive.catalog(s)[navigation_id]["text"]
    for index in range(1, 22):
        s.update(AutonomousResearchGraph.observation(s, observation(index)))
        s.update(archive.capture(s))
    assert len(s["observations"]) == 8 and len(s["context_archive_observation_hashes"]) == 22
    assert archive.catalog(s)[original_id]["text"] == original_text
    assert archive.catalog(s)[navigation_id]["text"] == original_navigation
    restored = checkpoint_serializer().loads_typed(checkpoint_serializer().dumps_typed(s))
    assert restored == s
    runtime, gateway = reader()
    query = {"profile": archive.PROFILE, "source_id": original_id, "start": 0, "end": 1000}
    page = await archive.read(runtime, restored, "old-reference", query, gateway)
    assert page["content"] == original_text[:1000]
    assert page["text_sha256"] == hashlib.sha256(original_text.encode()).hexdigest()
    runtime.progress_memory.validate.side_effect = WorkflowExecutionError("revoked")
    with pytest.raises(WorkflowExecutionError, match="revoked"):
        await archive.read(runtime, restored, "old-reference", query, gateway)
    assert gateway.tool_call.await_count == 1


def test_state_graph_persists_both_new_plain_json_archive_fields():
    s = state()
    s["observations"] = [observation(1)]
    graph = StateGraph(AgentState)
    graph.add_node("freeze", lambda value: archive.capture(value))
    graph.add_edge(START, "freeze")
    graph.add_edge("freeze", END)
    compiled = graph.compile(checkpointer=InMemorySaver(serde=checkpoint_serializer()))
    config = {"configurable": {"thread_id": "archive-fields"}}
    result = compiled.invoke(s, config)
    resumed = compiled.get_state(config).values
    assert resumed["context_archive_objects"] == result["context_archive_objects"]
    assert (
        resumed["context_archive_observation_hashes"]
        == result["context_archive_observation_hashes"]
    )


def test_fixed_catalog_preserves_old_corrections_failures_and_novel_counterevidence():
    s = state()
    s["observations"] = [
        {
            "action": "read_source",
            "correction": "负责人改为沈宁，仍是计划",  # noqa: RUF001 - exact Chinese correction.
            "gaps": ["版本2未核验"],
            "cleared_prior_condition": None,
            "errorCode": "RETRY_LATER",
            "records": [
                {
                    "record_type": "Counterexample",
                    "applicability": {"version": "v2"},
                    "counterevidence": "未被引用过的关键反证",
                }
            ],
        }
    ]
    s.update(archive.capture(s))
    for index in range(21):
        s.update(AutonomousResearchGraph.observation(s, observation(index)))
    view = projected(s)
    assert "沈宁" in canonical(view["historical_process_findings"])
    assert "未被引用过的关键反证" in canonical(view["historical_process_findings"])
    assert "RETRY_LATER" in canonical(view["historical_process_findings"])
    assert view["historical_process_findings"][0]["cleared_prior_condition"] is None
    assert len(view["observation_history"]) == 2
    catalog = archive.projection(view, s)["frozen_context_archive"]["sources"]
    assert len(catalog) == 6
    assert (
        next(row for row in catalog if row["collection"] == "context-observations")["record_count"]
        == 22
    )


def test_proven_source_prefix_is_redundant_but_an_unknown_changed_field_remains_visible():
    s = state()
    text = "current exact original😀" * 200
    evidence = {
        "record_type": "Evidence",
        "evidence_id": "owned-evidence",
        "snapshot": {"text": text, "sha256": hashlib.sha256(text.encode()).hexdigest()},
    }
    s["evidence"] = [evidence]
    prefix = copy.deepcopy(evidence)
    prefix["snapshot"].update(text=text[:1600], context_preview_only=True)
    s["observations"] = [
        {"action": "read_source", "records": [prefix]},
        observation(1),
        observation(2),
    ]
    assert "historical_process_findings" not in projected(s)
    prefix["unresolved_counterevidence"] = "new version exception"
    assert "new version exception" in canonical(projected(s)["historical_process_findings"])


async def test_literal_search_finds_off_page_archive_item_and_late_unquoted_exception():
    s = state()
    text = (
        "ordinary original\n" * 3000
        + "尾部反例：仅限v2，非全局支持😀"  # noqa: RUF001 - exact Chinese original.
        + " trailing" * 400
    )
    digest = hashlib.sha256(text.encode()).hexdigest()
    s["evidence"] = [
        {"evidence_id": "unquoted-contrary", "snapshot": {"text": text, "sha256": digest}}
    ]
    s.update(archive.capture(s))
    runtime, gateway = reader()
    query = {
        "profile": archive.PROFILE,
        "source_id": archive.object_source_id(digest),
        "find": "尾部反例",
        "offset": 0,
    }
    page = await archive.read(runtime, s, "late-exception", query, gateway)
    assert page["matched"] and "仅限v2" in page["content"]
    assert page["start"] > 40000 and len(page["content"]) <= archive.MAX_PAGE
    assert page["trusted_as_evidence"] is False and page["text_sha256"] == digest
    query.update(find="absent needle")
    absent = await archive.read(runtime, s, "no-match", query, gateway)
    assert absent["matched"] is False and archive.coverage([absent]) == []


def test_field_dictionary_is_lossless_for_scopes_contrary_findings_and_literal_markers():
    payload = {
        "projection_notes": {"bounded_working_set": {"policy": archive.WORKING_SET_POLICY}},
        "literal": {"shared_fields": ["f0", "literal user marker"]},
        "literal_scalar": {"shared_fields": "ordinary user text"},
        "nested_literal": {"shared_literal": {"shared_fields": ["f0", "again"]}},
        "records": [
            {
                "record_version": index,
                "application_conditions": ["tenant scoped", "v2 only"],
                "contrary_findings": ["not globally supported"],
                "field_correction": "latest owner",
                "unfinished_requirements": ["still pending"],
            }
            for index in range(30)
        ],
    }
    before = copy.deepcopy(payload)
    encoded = pack(payload, compact=True)
    assert encoded["context_field_encoding"] == "shared-context-fields/1"
    assert unpack(encoded) == payload == before
    extended = share_appended_strings(encoded, compact_identifiers=True)
    assert unpack(extended) == before
    assert unpack(repack_appended_values(extended)) == before
    assert pack({"shared_context_fields": {"literal": "ordinary old data"}})[
        "shared_context_fields"
    ] == {"literal": "ordinary old data"}
    broken = copy.deepcopy(encoded)
    broken["shared_context_fields"] = {}
    with pytest.raises(ValueError, match="shared field reference"):
        unpack(broken)


@pytest.mark.parametrize("method", ["model_call", "settled_model_receipt"])
@pytest.mark.parametrize("conversation_count", [9, 64])
async def test_field_sharing_keeps_root_memory_gate_visible(method, conversation_count):
    def conversation(index):
        return {
            "schema_version": "conversation-referents/2",
            "trusted_as_evidence": False,
            "reports": [{"run_id": str(index), "question": "owned selected project"}],
            "learning_notes": [{"text": "correction " + str(index)}],
        }

    source = {
        "projection_notes": {"bounded_working_set": {"policy": archive.WORKING_SET_POLICY}},
        "conversation_context": conversation(0),
        "historical_process_findings": [
            conversation(index) for index in range(1, conversation_count)
        ],
    }
    encoded = pack(source, compact=True)
    assert unpack(encoded) == source
    assert set(encoded["conversation_context"]) == set(source["conversation_context"])
    assert encoded["conversation_context"]["schema_version"] == "conversation-referents/2"
    request = ModelRequest(
        name="AgentDecision", instruction="Return JSON", schema={"type": "object"}, payload=encoded
    )
    validator = AsyncMock(
        side_effect=WorkflowExecutionError("revoked", error_code="RESEARCH_MEMORY_REVOKED")
    )
    ledger = SimpleNamespace(reserve=AsyncMock(), settled_model_receipt=AsyncMock())
    model = SimpleNamespace(invoke=AsyncMock())
    gateway = AgentBudgetGateway(
        run_id="owned",
        claim_token="owned",
        budget=AgentRunBudget(runtime="agent"),
        ledger=ledger,
        model=model,
        guard=AsyncMock(),
        validate_memory=validator,
    )
    ledger.settled_model_receipt.return_value = {
        "request_hash": gateway._decision_request_hash(request),
        "result": {},
    }
    with pytest.raises(WorkflowExecutionError, match="revoked"):
        await getattr(gateway, method)("decision", "DECISION", request)
    validator.assert_awaited_once()
    ledger.reserve.assert_not_awaited()
    model.invoke.assert_not_awaited()


@pytest.mark.parametrize("unavailable", ["memory", "reader", "scope"])
async def test_unreadable_archives_preserve_full_bodies_and_stop_before_model(unavailable):
    runtime, _, model, _, frozen = await context(POLICY_VERSION)
    settings = state()
    frozen["context_snapshot"] = settings["context_snapshot"]
    frozen["requested_scopes"] = settings["requested_scopes"]
    frozen["observations"] = [observation(1)]
    frozen["evidence"] = [{"evidence_id": "original", "snapshot": {"text": "original😀" * 1000}}]
    runtime.progress_memory = SimpleNamespace(validate=AsyncMock())
    if unavailable == "memory":
        # Disabling after an archive has been advertised is revocation, not an
        # initial opt-out. Those references must never become unreadable silently.
        frozen.update(archive.capture(frozen))
        frozen["context_snapshot"]["personal_memory_enabled"] = False
    elif unavailable == "reader":
        runtime.progress_memory = None
    else:
        frozen["requested_scopes"] = []
    before, calls = copy.deepcopy(frozen), len(model.calls)
    view = runtime.planning_context(frozen)
    assert view["evidence"] == frozen["evidence"]
    assert view["observation_history"] == frozen["observations"]
    assert (await runtime.compress(frozen))["project_summary_view"][
        "error_code"
    ] == "CONTEXT_ARCHIVE_UNAVAILABLE"
    update = await runtime.decide(frozen)
    assert update["decision"]["reason"] == "CONTEXT_ARCHIVE_UNAVAILABLE"
    assert frozen == before and len(model.calls) == calls


def test_old_frozen_policies_do_not_capture_archive_or_encode_object_fields():
    s = state()
    s["context_snapshot"]["code_workspace_binding"].pop("working_set_policy")
    assert archive.capture(s, observation(2)) == {}
    payload = {"projection_notes": {}, "records": [observation(2)] * 20}
    assert bounded_projection(payload, s) is payload
    assert "context_field_encoding" not in pack(payload, compact=True)


def test_field_guidance_preserves_bounded_instruction_and_existing_initial_schema_contract():
    source = {
        "projection_notes": {"bounded_working_set": {"policy": archive.WORKING_SET_POLICY}},
        "records": [
            {"long_repeated_field_name": index, "second_long_repeated_field_name": "owned context"}
            for index in range(20)
        ],
    }
    payload = pack(source, compact=True)
    assert payload["shared_context_fields"]
    original = ModelRequest(
        name="AgentDecision",
        instruction="x" * 12000,
        schema={"type": "object", "description": "Initial planning guidance retained exactly."},
        payload=payload,
        request_binding={"project_working_set_policy": archive.WORKING_SET_POLICY},
    )
    before = original.model_copy(deep=True)
    revised = attach_field_guidance(original)
    assert original == before and revised.instruction == original.instruction
    assert (
        revised.result_schema["description"]
        == original.result_schema["description"] + FIELD_GUIDANCE
    )
    ModelRequest.model_validate(revised.model_dump(by_alias=True))
    from deepresearch_workflow.schema_projection import reachable_schema

    assert reachable_schema(revised.result_schema)["description"].endswith(FIELD_GUIDANCE)
    for policy in ("", "project-working-memory/2"):
        legacy = original.model_copy(
            update={"request_binding": {"project_working_set_policy": policy}}
        )
        assert attach_field_guidance(legacy) is legacy


async def test_new_mandatory_counterevidence_is_not_swallowed_to_fit_capacity():
    runtime, _, model, _, frozen = await context(POLICY_VERSION)
    frozen["context_snapshot"] = state()["context_snapshot"]
    frozen["context_snapshot"]["project_summary_policy"] = {
        "enabled": True,
        "projection_encoding": "shared-context-values/1",
        "budget_bytes": 81920,
        "trigger_bytes": 1000,
    }
    frozen["requested_scopes"] = ["run_verification"]
    critical = "".join(hashlib.sha256(str(index).encode()).hexdigest() for index in range(1600))
    frozen["observations"] = [
        {"action": "search", "unresolved_counterevidence": critical},
        observation(1),
        observation(2),
    ]
    runtime.progress_memory = SimpleNamespace(validate=AsyncMock())
    runtime.project_summaries = ProjectSummaryCoordinator(Store())
    before, calls = copy.deepcopy(frozen), len(model.calls)
    update = await runtime.compress(frozen)
    assert frozen == before
    assert update["project_summary_view"]["within_budget"] is False
    current = {**frozen, **update}
    assert critical in canonical(runtime.planning_context(current)["historical_process_findings"])
    stopped = await runtime.decide(current)
    assert stopped["decision"]["reason"] == "CONTEXT_BUDGET"
    assert len(model.calls) == calls
    assert current["original_requirements"] == before["original_requirements"]


@pytest.mark.parametrize("oversized", [False, True])
async def test_initial_memory_opt_out_uses_full_plaintext_and_normal_capacity_admission(oversized):
    runtime, _, model, _, frozen = await context(POLICY_VERSION)
    # context() has already settled its first continuation. Exercise a new
    # decision instead of changing the identity of that recorded receipt.
    frozen["decision_steps"] += 1
    frozen["context_snapshot"] = state()["context_snapshot"]
    frozen["context_snapshot"]["personal_memory_enabled"] = False
    frozen["context_snapshot"]["project_summary_policy"] = {
        "enabled": True,
        "projection_encoding": "shared-context-values/1",
        "budget_bytes": 81920,
        "trigger_bytes": 1000,
    }
    frozen["requested_scopes"] = ["run_verification"]
    text = (
        "".join(hashlib.sha256(str(index).encode()).hexdigest() for index in range(1600))
        if oversized
        else "small current project original"
    )
    frozen["evidence"] = [{"evidence_id": "owned", "snapshot": {"text": text}}]
    runtime.progress_memory = None  # An initial opt-out needs no history reader.
    runtime.project_summaries = ProjectSummaryCoordinator(Store())
    before, calls = copy.deepcopy(frozen), len(model.calls)
    assert runtime.working_set_plaintext(frozen) and not runtime.working_set_unavailable(frozen)
    assert runtime.planning_context(frozen)["evidence"] == frozen["evidence"]
    update = await runtime.compress(frozen)
    assert frozen == before and "context_archive_objects" not in update
    current = {**frozen, **update}
    decision = await runtime.decide(current)
    if oversized:
        assert decision["decision"]["reason"] == "CONTEXT_BUDGET"
        assert len(model.calls) == calls
    else:
        assert decision["decision"]["reason"] == "Controlled continuation"
        assert len(model.calls) == calls + 1
    assert current["original_requirements"] == before["original_requirements"]
