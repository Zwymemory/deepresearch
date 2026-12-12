"""New working set keeps consumed originals readable without granting evidence."""

import copy
import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deepresearch_workflow import project_context_archive as archive
from deepresearch_workflow.agent_budget import canonical
from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION
from deepresearch_workflow.agent_protocol import AgentDecision
from deepresearch_workflow.agent_runtime import AutonomousResearchGraph
from deepresearch_workflow.checkpoint_codec import checkpoint_serializer
from deepresearch_workflow.graph import WorkflowExecutionError
from deepresearch_workflow.project_working_memory import bounded_projection

from .test_decision_contract import context
from .test_project_bounded_working_set import observation, reader, state


def fixture():
    s = state()
    first, second = observation(1), observation(2)
    first["verification"]["content"] = "exact long source😀\n" * 200
    second["verification"].update(
        content="if (applicationFailure != null) {\n  throw applicationFailure;\n}\n",
        start=36,
        end=42,
    )
    s["observations"] = [first, second]
    s["candidates"] = [
        {
            "source_id": "native-" + str(index),
            "content": canonical(row["verification"]),
            "origin": {"tool": "run_verification"},
        }
        for index, row in enumerate(s["observations"], 1)
    ]
    text = canonical(second["verification"])
    e = {
        "record_type": "Evidence",
        "evidence_id": "owned-original",
        "validity": "unassessed",
        "availability": "available",
        "freshness": "fresh",
        "source": {"source_id": "native-2", "locator": {"uri": "owned://original"}},
        "snapshot": {"text": text, "sha256": hashlib.sha256(text.encode()).hexdigest()},
    }
    return s, e


def projected(s, evidence=None):
    return bounded_projection(
        archive.source_previews(
            {
                "projection_notes": {},
                "evidence": copy.deepcopy(evidence or s["evidence"]),
                "candidates": copy.deepcopy(s["candidates"]),
                "observations": copy.deepcopy(s["observations"][-1:]),
                "observation_history": copy.deepcopy(s["observations"]),
                "current_work_summary": {},
            },
            s,
        ),
        s,
    )


def query(action):
    decision = AgentDecision(**action, task_id="owned-task", reason="Read exact frozen page")
    return archive.query_for(decision)


async def test_unverified_project_read_is_direct_code_with_parent_identity_and_budgeted_next_page():
    s, _ = fixture()
    before = copy.deepcopy(s)
    view = projected(s)
    assert s == before and not s["evidence"]
    current, previous = view["current_original_pages"]
    receipt = s["observations"][-1]["verification"]
    digest = hashlib.sha256(canonical(receipt).encode()).hexdigest()
    assert current["content"] == receipt["content"]
    assert current["source_id"] == "context-code-content:" + digest
    assert current["original_source_id"] == archive.object_source_id(digest)
    assert current["original_text_sha256"] == digest
    assert current["text_sha256"] == hashlib.sha256(current["content"].encode()).hexdigest()
    assert current["file_line_range"] == [36, 42]
    assert current["file_sha256"] == receipt["file_sha256"]
    assert current["path"] == receipt["path"]
    assert current["verification_status"] == "unverified_project_read"
    assert current["trusted_as_evidence"] is False and current["navigation_only"] is True
    assert "evidence_ids" not in current and "next_read" not in current
    assert len(previous["content"]) == archive.MAX_PAGE
    runtime, gateway = reader()
    next_page = await archive.read(
        runtime, s, "next-code-page", query(previous["next_read"]), gateway
    )
    assert next_page["content"] == s["observations"][0]["verification"]["content"][1400:2800]
    assert next_page["original_text_sha256"] == previous["original_text_sha256"]
    assert next_page["navigation_only"] and not next_page["trusted_as_evidence"]
    assert query(next_page["next_read"])["start"] == 2800
    assert runtime.progress_memory.validate.await_count == gateway.tool_call.await_count == 1


async def test_native_placeholder_routes_survive_a_later_receipt():
    s, e = fixture()
    s["evidence"] = [e]
    s["observations"].append({"action": "read_source", "records": [e]})
    # A later ordinary receipt must not immediately evict the just-read branch.
    receipt = canonical({"operation": "poll_test", "tests": {"passed": 13}})
    test_e = {
        "evidence_id": "test-receipt",
        "source": {"source_id": "native-test"},
        "snapshot": {"text": receipt, "sha256": hashlib.sha256(receipt.encode()).hexdigest()},
    }
    s["evidence"].append(test_e)
    s["observations"].append({"action": "read_source", "records": [test_e]})
    visible = copy.deepcopy(s["evidence"])
    visible[0]["snapshot"]["text"] = "[Archived project receipt]"
    before = copy.deepcopy(s)
    view = projected(s, visible)
    snapshot = view["evidence"][0]["snapshot"]
    assert snapshot["text"] == visible[0]["snapshot"]["text"]
    assert snapshot["context_archive_source_id"] == archive.object_source_id(
        e["snapshot"]["sha256"]
    )
    runtime, gateway = reader()
    whole = archive._read_action(
        snapshot["context_archive_source_id"], 0, min(1400, snapshot["context_archive_codepoints"])
    )
    for action, expected in (
        (whole, e["snapshot"]["text"]),
        (snapshot["context_restore"], s["observations"][1]["verification"]["content"]),
    ):
        assert action["action"] == "search" and action["tool"] == "run_verification"
        page = await archive.read(runtime, s, "original-route", query(action), gateway)
        assert page["content"] == expected[:1400]
    assert len(view["current_original_pages"]) == 2
    branch = view["current_original_pages"][1]
    assert branch["content"] == s["observations"][1]["verification"]["content"]
    assert branch["evidence_ids"] == [e["evidence_id"]]
    assert branch["native_source_id"] == e["source"]["source_id"]
    assert branch["verification_status"] == "unassessed" and branch["navigation_only"]
    assert s == before


async def test_code_reference_survives_checkpoint_rollover_revocation_and_corruption():
    s, _ = fixture()
    s.update(archive.capture(s))
    page = projected(s)["current_original_pages"][0]
    read_query = query(projected(s)["candidates"][-1]["context_restore"])
    for index in range(3, 15):
        s.update(AutonomousResearchGraph.observation(s, observation(index)))
        s.update(archive.capture(s))
    restored = checkpoint_serializer().loads_typed(checkpoint_serializer().dumps_typed(s))
    runtime, gateway = reader()
    result = await archive.read(runtime, restored, "old-decoded-code", read_query, gateway)
    assert result["content"] == page["content"]
    assert result["text_sha256"] == page["text_sha256"]
    found = await archive.read(
        runtime,
        restored,
        "find-branch",
        {
            "profile": archive.PROFILE,
            "source_id": page["source_id"],
            "find": "throw applicationFailure",
            "offset": 0,
        },
        gateway,
    )
    assert found["matched"] and "throw applicationFailure" in found["content"]
    runtime.progress_memory.validate.side_effect = WorkflowExecutionError("revoked")
    with pytest.raises(WorkflowExecutionError, match="revoked"):
        await archive.read(runtime, restored, "old-decoded-code", read_query, gateway)
    assert gateway.tool_call.await_count == 2
    runtime.progress_memory.validate.side_effect = None
    restored["context_archive_objects"][page["original_text_sha256"]] += "tampered"
    with pytest.raises(WorkflowExecutionError, match="changed"):
        await archive.read(runtime, restored, "corrupt", read_query, gateway)
    assert gateway.tool_call.await_count == 2


@pytest.mark.parametrize("change", ["foreign_workspace", "non_read", "arbitrary_prefix"])
async def test_code_content_locators_are_derived_from_owned_reads_only(change):
    s, _ = fixture()
    old_id = projected(s)["current_original_pages"][0]["source_id"]
    if change == "foreign_workspace":
        s["context_snapshot"]["code_workspace_binding"]["workspace_id"] = "foreign"
    elif change == "non_read":
        s["candidates"] = []
        for row in s["observations"]:
            row["verification"]["operation"] = "search"
    else:
        old_id = "context-code-content:" + "a" * 64
    runtime, gateway = reader()
    result = await archive.read(
        runtime,
        s,
        "denied",
        {
            "profile": archive.PROFILE,
            "source_id": old_id,
            "start": 0,
            "end": 1,
        },
        gateway,
    )
    assert result["errorCode"] == "CONTEXT_ARCHIVE_RANGE_DENIED"
    gateway.tool_call.assert_not_called()


async def test_already_read_restores_without_new_evidence_or_progress_and_rejects_wrong_id():
    runtime, _, _, _, frozen = await context(POLICY_VERSION)
    s, e = fixture()
    s.pop("run_id")
    frozen.update(s)
    frozen["evidence"] = [e]
    frozen["requested_scopes"] += ["read_source", "check_claims"]
    runtime.progress_memory = SimpleNamespace(validate=AsyncMock())
    runtime.evidence = SimpleNamespace(
        read=AsyncMock(side_effect=AssertionError("No native reread"))
    )
    runtime.tools = SimpleNamespace(execute=AsyncMock(side_effect=AssertionError("No MCP")))
    decision = AgentDecision(
        action="read_source",
        source_id=e["source"]["source_id"],
        task_id=frozen["tasks"][0]["task_id"],
        reason="Restore prior original",
    )
    frozen["decision"] = runtime.internal_decision(
        decision, frozen["planner_contract"], state=frozen
    )
    frozen["action_sequence"] = 5
    before = copy.deepcopy(frozen)
    update = await runtime.act(frozen)
    obs = update["observations"][-1]
    assert obs["already_read"] and obs["source_id"] == "native-2"
    assert obs["original_restore"][0]["evidence_id"] == e["evidence_id"]
    assert update["no_progress"] == before.get("no_progress", 0) + 1
    assert "evidence" not in update and frozen == before
    runtime.evidence.read.assert_not_called()
    restore = obs["original_restore"][0]["context_restore"]
    decision = AgentDecision(
        **restore, task_id=frozen["tasks"][0]["task_id"], reason="Consume frozen code page"
    )
    resumed = {**frozen, **update, "action_sequence": 6}
    resumed["decision"] = runtime.internal_decision(
        decision, resumed["planner_contract"], state=resumed
    )
    read = await runtime.act(resumed)
    assert (
        read["context_archive_reads"][-1]["content"]
        == s["observations"][-1]["verification"]["content"]
    )
    assert read["observations"][-1]["navigation_only"]
    assert "evidence" not in read and "packet" not in read
    assert runtime.progress_memory.validate.await_count >= 1
    runtime.tools.execute.assert_not_called()
    repeated = {**resumed, **read, "action_sequence": 7}
    second_read = await runtime.act(repeated)
    assert second_read["no_progress"] == read["no_progress"] + 1
    bad = AgentDecision(
        action="read_source",
        source_id=e["evidence_id"],
        task_id=frozen["tasks"][0]["task_id"],
        reason="Reject wrong identity",
    )
    rejected = {**frozen, "action_sequence": 8}
    rejected["decision"] = runtime.internal_decision(
        bad, frozen["planner_contract"], state=rejected
    )
    assert (await runtime.act(rejected))["observations"][-1][
        "errorCode"
    ] == "SOURCE_NOT_IN_CURRENT_SEARCH"
    runtime.evidence.read.assert_not_called()


def test_legacy_working_sets_have_no_new_pages_routes_or_content_catalog():
    s, e = fixture()
    s["context_snapshot"]["code_workspace_binding"].pop("working_set_policy")
    s["evidence"] = [e]
    payload = {"evidence": [copy.deepcopy(e)], "projection_notes": {}}
    payload["evidence"][0]["snapshot"]["text"] = "[Archived project receipt]"
    assert archive.source_previews(payload, s)["evidence"] == payload["evidence"]
    assert not any(key.startswith("context-code-content:") for key in archive.catalog(s))
    assert "current_original_pages" not in archive.source_previews(payload, s)


def test_external_json_cannot_self_declare_project_code_provenance():
    s, e = fixture()
    s["candidates"] = []
    e["source"]["kind"] = "web"
    s["evidence"] = [e]
    s["observations"] = [{"action": "read_source", "records": [e]}]
    s.update(archive.capture(s))
    view = projected(s)
    assert not any(key.startswith("context-code-content:") for key in archive.catalog(s))
    snapshot = view["evidence"][0]["snapshot"]
    assert query(snapshot["context_restore"])["source_id"].startswith("context-object:")
    page = view["current_original_pages"][0]
    assert page["source_id"] == archive.object_source_id(e["snapshot"]["sha256"])
    assert page["content"] == e["snapshot"]["text"][:1400]
    assert "file_sha256" not in page and "file_line_range" not in page
