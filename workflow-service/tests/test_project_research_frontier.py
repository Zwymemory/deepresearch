"""H1 finishes only requested text-cap windows; all native truth gates remain."""

import copy
import hashlib
import json
from unittest.mock import AsyncMock

import pytest
from langgraph.checkpoint.memory import MemorySaver

from deepresearch_workflow import project_auto_evidence as auto
from deepresearch_workflow import project_completion_budget as completion
from deepresearch_workflow import project_research_frontier as frontier
from deepresearch_workflow.agent_budget import canonical
from deepresearch_workflow.agent_model import OpenAIAgentModel
from deepresearch_workflow.checkpoint_codec import checkpoint_serializer
from deepresearch_workflow.domain import ToolEvidence, ToolExecutionResult
from deepresearch_workflow.graph import StaleClaimError, WorkflowExecutionError

from .test_agent_json_transport import json_settings
from .test_decision_contract import continuation_wire
from .test_project_auto_evidence import candidate, mcp, native_record, query, receipt, search_once
from .test_project_auto_evidence import runtime_fixture as auto_runtime


def bind(s):
    binding = s["context_snapshot"]["code_workspace_binding"]
    binding.update(
        completion_budget_policy=completion.POLICY,
        research_frontier_policy=frontier.POLICY,
        evidence_capacity_policy="project-evidence-capacity/1",
    )
    return s


def page(first=45, last=47, *, requested_end=73, total=73, **changes):
    return receipt(
        start=first,
        end=last,
        requested_end=requested_end,
        total_lines=total,
        artifact_id="verify-00000000-0000-0000-0000-" + str(first).zfill(12),
        content="\n".join(f"{n}: original😀" for n in range(first, last + 1)),
        next_start=last + 1 if last < total else None,
        **changes,
    )


async def runtime_fixture(*, first=45, last=47, end=73, total=73, cap=10):
    runtime, ledger, model, s = await auto_runtime()
    runtime.budget = runtime.budget.model_copy(
        update={
            "max_output_tokens": 65536,
            "max_input_tokens": 2000000,
            "max_tool_calls": 48,
            "max_model_calls": 64,
            "max_decision_steps": 56,
        }
    )
    bind(s)
    original_summary = ledger.summary

    async def summary(*args):
        old = await original_summary(*args)
        return {
            **old,
            "modelCalls": 2,
            "toolCalls": len(ledger.rows),
            "inputAdmissionTokens": 10000,
            "outputAdmissionTokens": 20000,
        }

    ledger.summary = summary
    parents = {}

    async def execute(request):
        q = json.loads(request.task.query)
        start = q.get("start", 1)
        value = (
            page(first, last, requested_end=end, total=total)
            if not parents
            else page(
                start, min(start + cap - 1, q["end"], total), requested_end=q["end"], total=total
            )
        )
        c = candidate(value, request.call_id)
        parents[request.call_id] = mcp(c)
        return ToolExecutionResult(
            call_id=request.call_id,
            evidence=[
                ToolEvidence(
                    source_id=c["source_id"], source_uri=c["source_id"], content=c["content"]
                )
            ],
        )

    runtime.tools.execute = AsyncMock(side_effect=execute)
    ledger.verified_project_read_parent = AsyncMock(
        side_effect=lambda run, claim, task, parent: copy.deepcopy(parents[parent])
    )

    async def read(state, task, call_id, source_id):
        value = auto.for_source(state, source_id)
        row = native_record(state, value, task)
        row["evidence_id"] = "native-" + hashlib.sha256(source_id.encode()).hexdigest()[:32]
        return {"records": [row]}

    runtime.evidence.read = AsyncMock(side_effect=read)
    s = await search_once(
        runtime, s, requested_query=query(page(first, last, requested_end=end, total=total))
    )
    return runtime, ledger, model, s


async def register(runtime, s):
    selected = await runtime.decide(s)
    assert selected["decision"]["action"] == "read_source"
    s = {**s, **selected}
    return {**s, **await runtime.act(s)}


async def continue_once(runtime, s):
    s = {**s, **await runtime.compress(s)}
    selected = await runtime.decide(s)
    assert "decision_steps" not in selected
    assert selected["decision"]["action"] == "search"
    s = {**s, **selected}
    return {**s, **await runtime.act(s)}


async def test_requested_tail_is_checkpointed_then_two_pages_only_without_a_model():
    runtime, ledger, model, s = await runtime_fixture(end=160, total=200, cap=8)
    jobs = s[completion.STATE_FIELD]["continuations"]
    assert len(jobs) == 1 and jobs[0]["requested_end"] == 160
    assert frontier.pending(s) is None  # Must await ordinary native auto registration.
    calls = len(model.calls)
    s = await register(runtime, s)
    first = frontier.pending(s)
    assert json.loads(first["query"])["start"] == 48
    assert frontier.pending(copy.deepcopy(s)) == first
    s = await continue_once(runtime, s)
    assert not frontier.pending(s)  # This new page also requires native registration.
    s = await register(runtime, s)
    s = await continue_once(runtime, s)
    s = await register(runtime, s)
    assert len(model.calls) == calls
    assert not frontier.pending(s)
    job = s[completion.STATE_FIELD]["continuations"][0]
    assert job["continuation_count"] == 2 and job["status"] == "LIMIT"
    assert job["actual_end"] == 63 and job["next_start"] == 64
    assert frontier.view(s)["requested_window_jobs"][0]["remaining_requested_ranges"] == [[64, 160]]
    assert runtime.tools.execute.await_count == runtime.evidence.read.await_count == 3
    assert all(row["status"] == "SETTLED" for row in ledger.rows.values())
    serializer = checkpoint_serializer()
    restored = serializer.loads_typed(serializer.dumps_typed(s))
    assert restored[completion.STATE_FIELD] == s[completion.STATE_FIELD]
    assert not frontier.pending(restored)


@pytest.mark.parametrize(
    "first,last,end,total,expected",
    [
        (1, 44, 60, 257, (45, 60)),
        (1, 52, 160, 81, (53, 81)),
    ],
)
async def test_continuation_never_crosses_requested_end_or_actual_total(
    first, last, end, total, expected
):
    runtime, _, _, s = await runtime_fixture(first=first, last=last, end=end, total=total)
    s = await register(runtime, s)
    q = json.loads(frontier.pending(s)["query"])
    assert (q["start"], q["end"]) == expected


@pytest.mark.parametrize("change", ["no_flag", "unknown_flag", "no_auto", "read_scope", "memory"])
async def test_ineligible_frozen_policy_never_paginates_or_exposes_navigation(change):
    _runtime, _, _, s = await runtime_fixture()
    b = s["context_snapshot"]["code_workspace_binding"]
    if change == "no_flag":
        b.pop("research_frontier_policy")
    if change == "unknown_flag":
        b["research_frontier_policy"] = "unknown"
    if change == "no_auto":
        b.pop("auto_evidence_policy")
    if change == "read_scope":
        s["requested_scopes"].remove("read_source")
    if change == "memory":
        s["context_snapshot"]["memory_reliability_policy"] = "unknown"
    assert not frontier.pending(s) and frontier.view(s) is None


@pytest.mark.parametrize(
    "change,code",
    [
        ("hash", frontier.CHANGED),
        ("revision", frontier.CHANGED),
        ("path", frontier.CHANGED),
        ("cached", frontier.NO_ADVANCE),
        ("failed", "PROJECT_READ_FAILED"),
        ("metadata", frontier.INVALID),
    ],
)
async def test_changed_failed_or_nonadvancing_continuation_fences_job(change, code):
    runtime, _, _, s = await runtime_fixture()
    s = await register(runtime, s)
    old = runtime.tools.execute.side_effect

    async def bad(request):
        result = await old(request)
        if change == "failed":
            return ToolExecutionResult(call_id=request.call_id, error_code=code)
        text = json.loads(result.evidence[0].content)
        if change == "hash":
            text["file_sha256"] = "e" * 64
        if change == "revision":
            text["workspace_revision"] = "e" * 64
        if change == "path":
            text["path"] = "src/main/Other.java"
        if change == "cached":
            text = page()
        if change == "metadata":
            text["next_start"] += 1
        return ToolExecutionResult(
            call_id=request.call_id,
            evidence=[
                ToolEvidence(
                    source_id="verification:" + text["artifact_id"],
                    source_uri="verification:" + text["artifact_id"],
                    content=canonical(text),
                )
            ],
        )

    runtime.tools.execute.side_effect = bad
    before = copy.deepcopy(s["evidence"])
    s = await continue_once(runtime, s)
    assert s["observations"][-1]["errorCode"] == code
    assert s[completion.STATE_FIELD]["continuations"][0]["status"] == "FAILED"
    assert not frontier.pending(s) and not auto.pending(s)
    assert s["evidence"] == before


async def test_live_parent_reauthorization_before_continuation_prevents_even_reserve():
    runtime, ledger, _, s = await runtime_fixture()
    s = await register(runtime, s)
    s.update(await runtime.decide(s))
    rows = copy.deepcopy(ledger.rows)
    ledger.verified_project_read_parent.side_effect = WorkflowExecutionError(
        "revoked", error_code=auto.DENIED
    )
    update = await runtime.act(s)
    assert update["observations"][-1]["errorCode"] == auto.DENIED
    assert ledger.rows == rows and runtime.tools.execute.await_count == 1
    assert not frontier.pending({**s, **update})


async def test_budget_is_sampled_after_summary_checkpointed_and_request_binding_carries_it():
    runtime, ledger, model, s = await runtime_fixture()
    s = await register(runtime, s)
    # No continuation in this request: observe projection of a completed job.
    s[completion.STATE_FIELD]["continuations"][0]["status"] = "LIMIT"
    assert completion.view(s)["ledger"]["status"] == "unavailable"
    s = {**s, **await runtime.compress(s)}
    frozen = copy.deepcopy(completion.view(s))
    assert frozen["ledger"]["status"] == "known"
    assert (
        frozen["ledger"]["remaining"]["output_tokens"] == runtime.budget.max_output_tokens - 20000
    )
    ledger.summary = AsyncMock(
        return_value={
            "modelCalls": 63,
            "toolCalls": 47,
            "inputTokens": 999,
            "outputTokens": 65535,
            "inputAdmissionTokens": 999,
            "outputAdmissionTokens": 65535,
        }
    )
    await runtime.decide(s)
    request = model.calls[-1]
    assert request.payload["project_completion_budget"] == frozen
    assert (
        request.request_binding["project_completion_budget_snapshot_sha256"]
        == frozen["snapshot_sha256"]
    )
    assert request.request_binding["project_research_frontier_policy"] == frontier.POLICY
    nav = request.payload["project_research_frontier"]
    assert (
        request.request_binding["project_research_frontier_sha256"]
        == hashlib.sha256(canonical(nav).encode()).hexdigest()
    )
    wire = OpenAIAgentModel(json_settings(), None).prepare(request).wire.decode()
    assert "project_completion_budget" in wire and "project_research_frontier" in wire
    assert completion.view(s) == frozen


async def test_no_flag_preserves_exact_decision_request_wire_with_even_a_stored_snapshot():
    runtime, _, model, s = await runtime_fixture()
    s = await register(runtime, s)
    s[completion.STATE_FIELD]["continuations"][0]["status"] = "LIMIT"
    for key in ("completion_budget_policy", "research_frontier_policy"):
        s["context_snapshot"]["code_workspace_binding"].pop(key)
    original = copy.deepcopy(s)
    original.pop(completion.STATE_FIELD)
    await runtime.decide(s)
    saved = model.calls[-1]
    other, _, other_model, _ = await auto_runtime()
    other.budget = runtime.budget
    await other.decide(original)
    adapter = OpenAIAgentModel(json_settings(), None)
    assert adapter.prepare(saved).identity == adapter.prepare(other_model.calls[-1]).identity
    assert adapter.prepare(saved).wire == adapter.prepare(other_model.calls[-1]).wire


async def test_frontier_projection_keeps_raw_evidence_conditions_and_distinct_source_types():
    runtime, _, _, s = await runtime_fixture()
    s = await register(runtime, s)
    before = copy.deepcopy(s)
    nav = frontier.view(s)
    assert s == before
    material = nav["file_materials"][0]
    assert material["actual_returned_ranges"] == [[45, 47]]
    assert material["native_evidence_ids"] == [s["evidence"][0]["evidence_id"]]
    assert "record-index JSON" in material["source_type"]
    assert "same outward result does not prove same cause" in nav["next_action_contract"]
    assert nav["obligations"] and all(
        row["native_status"] != "resolved" for row in nav["obligations"]
    )


async def test_actual_graph_checkpoint_retains_selected_continuation_and_page_count_across_lease():
    runtime, _, model, s = await runtime_fixture()
    s = await register(runtime, s)
    saver = MemorySaver(serde=checkpoint_serializer())
    graph = runtime.compile(checkpointer=saver, interrupt_after=["decide"])
    config = {"configurable": {"thread_id": "h1-continuation"}}
    await graph.ainvoke(s, config)
    saved = await graph.aget_state(config)
    assert saved.next == ("act",)
    selected = saved.values[completion.STATE_FIELD]["selected_continuation"]
    runtime.claim_token = "new-lease"
    resumed = runtime.compile(checkpointer=saver, interrupt_after=["act"])
    calls = len(model.calls)
    await resumed.ainvoke(None, config)
    after = await resumed.aget_state(config)
    job = after.values[completion.STATE_FIELD]["continuations"][0]
    assert job["continuation_count"] == 1
    assert selected["child_call_id"] == runtime.tools.execute.call_args.args[0].call_id
    assert len(model.calls) == calls and runtime.tools.execute.await_count == 2


async def test_late_cached_page_does_not_move_union_frontier_backwards():
    runtime, _, _, s = await runtime_fixture(first=1, last=44, end=120, total=160, cap=36)
    s = await register(runtime, s)
    s = await continue_once(runtime, s)
    s = await register(runtime, s)
    s["candidates"] = list(reversed(s["candidates"]))
    nav = frontier.view(s)["file_materials"][0]
    assert nav["actual_returned_ranges"] == [[1, 80]]
    assert nav["next_start"] == 81 and nav["unreturned_requested_ranges"] == [[81, 120]]
    assert nav["next_unreturned_action"]["project_operation"]["start"] == 81
    assert json.loads(frontier.pending(s)["query"])["start"] == 81


async def test_nonlossless_summary_combination_keeps_old_path_without_sampling_hint():
    runtime, ledger, _, s = await runtime_fixture()
    current = {
        "modelCalls": 2,
        "toolCalls": 2,
        "inputTokens": 100,
        "outputTokens": None,
        "inputAdmissionTokens": 100,
        "outputAdmissionTokens": 50000,
    }
    ledger.summary = AsyncMock(side_effect=lambda *_: copy.deepcopy(current))
    s["context_snapshot"]["project_summary_policy"]["enabled"] = True
    s["context_snapshot"]["project_summary_policy"].pop("projection_encoding")

    class Summary:
        async def prepare(self, state, payload, gateway):
            assert completion.view(state) is None
            current["outputAdmissionTokens"] += 1024
            return {"project_summary_view": {"status": "SKIPPED", "summary": None}}

    runtime.project_summaries = Summary()
    update = await runtime.compress(s)
    assert completion.view({**s, **update}) is None
    assert "budget" not in update.get(completion.STATE_FIELD, {})
    ledger.summary.assert_not_awaited()


@pytest.mark.parametrize("budget_policy", [completion.POLICY, completion.TOOL_SEATS_POLICY])
async def test_settled_model_before_checkpoint_replays_original_snapshot_with_new_lease(
    budget_policy,
):
    from deepresearch_workflow.project_summary import ProjectSummaryCoordinator

    from .test_project_summary import Store

    runtime, ledger, model, s = await runtime_fixture()
    s = await register(runtime, s)
    s["context_snapshot"]["code_workspace_binding"]["completion_budget_policy"] = budget_policy
    s[completion.STATE_FIELD]["continuations"][0]["status"] = "LIMIT"
    s["context_snapshot"]["project_summary_policy"].update(
        enabled=True, trigger_bytes=1000, budget_bytes=64000
    )
    runtime.project_summaries = ProjectSummaryCoordinator(Store())
    model.following = continuation_wire(s)
    saver = MemorySaver(serde=checkpoint_serializer())
    config = {"configurable": {"thread_id": "h1-model-settled"}}
    graph = runtime.compile(checkpointer=saver, interrupt_after=["compress"])
    await graph.ainvoke(s, config)
    prepared = await graph.aget_state(config)
    frozen = copy.deepcopy(prepared.values[completion.STATE_FIELD]["budget"])
    old_settle = ledger.settle
    lost = False

    async def settle(*args, **kwargs):
        nonlocal lost
        await old_settle(*args, **kwargs)
        if args[2].startswith("model:") and not lost:
            lost = True
            raise StaleClaimError("after MODEL settlement before checkpoint")

    ledger.settle = settle
    graph = runtime.compile(checkpointer=saver, interrupt_after=["decide"])
    with pytest.raises(StaleClaimError):
        await graph.ainvoke(None, config)
    checkpoint = await graph.aget_state(config)
    assert checkpoint.next == ("decide",)
    assert checkpoint.values[completion.STATE_FIELD]["budget"] == frozen
    calls, rows = len(model.calls), copy.deepcopy(ledger.rows)
    if budget_policy == completion.TOOL_SEATS_POLICY:
        request = model.calls[-1]
        assert request.request_binding["project_completion_budget_policy"] == budget_policy
        assert (
            request.request_binding["project_completion_budget_snapshot_sha256"] == frozen["sha256"]
        )
        wire = OpenAIAgentModel(json_settings(), None).prepare(request).wire
        assert b"tool_completion_seats" in wire
    runtime.claim_token = "recovered-model-lease"
    ledger.summary = AsyncMock(
        return_value={
            "modelCalls": 63,
            "toolCalls": 47,
            "inputTokens": 999,
            "outputTokens": 65000,
            "inputAdmissionTokens": 999,
            "outputAdmissionTokens": 65000,
        }
    )
    await runtime.compile(checkpointer=saver, interrupt_after=["decide"]).ainvoke(None, config)
    recovered = await graph.aget_state(config)
    assert recovered.values[completion.STATE_FIELD]["budget"] == frozen
    assert len(model.calls) == calls and ledger.rows == rows


async def test_settled_continuation_before_checkpoint_keeps_same_key_and_no_second_file_read():
    runtime, ledger, model, s = await runtime_fixture()
    s = await register(runtime, s)
    s.update(await runtime.decide(s))
    saved = copy.deepcopy(s)
    selected = saved[completion.STATE_FIELD]["selected_continuation"]
    execute = runtime.tools.execute.side_effect

    async def commit_then_lose(request):
        result = await execute(request)
        ledger.rows[request.call_id].update(
            status="SETTLED", result=result.model_dump(mode="json"), usage={}
        )
        raise StaleClaimError("parent native MCP settled")

    runtime.tools.execute.side_effect = commit_then_lose
    with pytest.raises(StaleClaimError):
        await runtime.act(s)
    calls = len(model.calls)
    runtime.claim_token = "new-continuation-lease"
    update = await runtime.act(saved)
    assert runtime.tools.execute.await_count == 2
    assert len(model.calls) == calls
    job = update[completion.STATE_FIELD]["continuations"][0]
    assert job["continuation_count"] == 1
    assert job["last_parent_call_id"] == selected["child_call_id"]


async def test_unknown_continuation_keeps_same_checkpoint_key_without_new_native_call():
    runtime, ledger, _, s = await runtime_fixture()
    s = await register(runtime, s)
    s.update(await runtime.decide(s))
    saved = copy.deepcopy(s)
    key = saved[completion.STATE_FIELD]["selected_continuation"]["child_call_id"]
    reserve = ledger.reserve

    async def fenced(run, claim, call_id, *args):
        if call_id == key and call_id in ledger.rows:
            raise WorkflowExecutionError(
                "unknown external action", error_code="AGENT_OPERATION_UNKNOWN"
            )
        return await reserve(run, claim, call_id, *args)

    ledger.reserve = fenced
    ledger.rows[key] = {"status": "UNKNOWN", "digest": "unknown", "result": {}}
    calls = runtime.tools.execute.await_count
    for claim in ("recovered-a", "recovered-b"):
        runtime.claim_token = claim
        with pytest.raises(WorkflowExecutionError) as failed:
            await runtime.act(saved)
        assert failed.value.error_code == "AGENT_OPERATION_UNKNOWN"
        assert (
            frontier.selected(saved, runtime.planning_decision(saved["decision"], saved))[
                "child_call_id"
            ]
            == key
        )
    assert runtime.tools.execute.await_count == calls
    assert saved[completion.STATE_FIELD]["continuations"][0]["continuation_count"] == 0


@pytest.mark.parametrize("change", ["missing_request_end", "wrong_next", "complete"])
async def test_initial_native_metadata_must_prove_an_unfinished_requested_window(change):
    runtime, _, _, s = await auto_runtime()
    bind(s)
    value = page()
    if change == "missing_request_end":
        value.pop("requested_end")
    if change == "wrong_next":
        value["next_start"] += 1
    if change == "complete":
        value = page(45, 73)
    runtime.tools.execute = AsyncMock(
        return_value=ToolExecutionResult(call_id="unused", evidence=[])
    )

    async def execute(request):
        c = candidate(value, request.call_id)
        return ToolExecutionResult(
            call_id=request.call_id,
            evidence=[
                ToolEvidence(
                    source_id=c["source_id"], source_uri=c["source_uri"], content=c["content"]
                )
            ],
        )

    runtime.tools.execute.side_effect = execute
    s = await search_once(runtime, s, requested_query=query(page()))
    assert not s.get(completion.STATE_FIELD, {}).get("continuations")


async def test_native_registration_failure_blocks_continuation_and_is_an_explicit_gap():
    runtime, _, _, s = await runtime_fixture()
    runtime.evidence.read = AsyncMock(return_value={"errorCode": "READ_RESULT_UNKNOWN"})
    s = await register(runtime, s)
    assert frontier.pending(s) is None
    job = frontier.view(s)["requested_window_jobs"][0]
    assert job["status"] == "FAILED" and job["error_code"] == "READ_RESULT_UNKNOWN"


@pytest.mark.parametrize("change", ["epoch", "cross_run", "hint_tamper", "missing_admission"])
async def test_budget_snapshot_unknown_or_mismatched_state_cannot_claim_remaining(change):
    runtime, ledger, _, s = await runtime_fixture()
    if change == "missing_admission":
        ledger.summary = AsyncMock(
            return_value={"modelCalls": 2, "toolCalls": 2, "inputTokens": 1, "outputTokens": 1}
        )
    s.update(await runtime.compress(s))
    if change == "epoch":
        s["action_sequence"] += 1
    if change == "cross_run":
        s[completion.STATE_FIELD]["run_id"] = "other"
    if change == "hint_tamper":
        s[completion.STATE_FIELD]["budget"]["hint"]["ledger"]["remaining"]["output_tokens"] = 65536
    result = completion.view(s)
    assert result["ledger"]["status"] == "unavailable"
    assert result["ledger"]["remaining"] is None


async def test_no_flag_compress_adds_no_ledger_sample_or_snapshot():
    runtime, ledger, _, s = await runtime_fixture()
    s["context_snapshot"]["code_workspace_binding"].pop("completion_budget_policy")
    ledger.summary = AsyncMock(side_effect=AssertionError("No live hint sample without flag"))
    update = await runtime.compress(s)
    assert completion.STATE_FIELD not in update
    ledger.summary.assert_not_awaited()


async def test_native_gaps_counterevidence_and_scope_remain_visible_without_new_verdicts():
    _runtime, _, _, s = await runtime_fixture()
    s["investigations"] = {
        "scope-exact": {
            "packet": {
                "investigation_id": "investigation-exact",
                "required_evidence_ids": ["e-pro", "e-contra"],
                "gaps": ["Missing called helper definition"],
                "records": [
                    {
                        "record_type": "Claim",
                        "evidence_links": [{"evidence_id": "e-contra", "relation": "refutes"}],
                    }
                ],
            }
        }
    }
    before = copy.deepcopy(s)
    nav = frontier.view(s)
    protected = nav["protected_checks"][0]
    assert protected["required_evidence_ids"] == ["e-pro", "e-contra"]
    assert protected["refuting_evidence_ids"] == ["e-contra"] and protected["gap_count"] == 1
    assert s == before
