"""H2 reserves only ordinary TOOL opportunities and never fabricates completion."""

import copy
from unittest.mock import AsyncMock

import pytest

from deepresearch_workflow import project_auto_evidence as auto
from deepresearch_workflow import project_completion_budget as completion
from deepresearch_workflow import project_completion_tools as seats
from deepresearch_workflow import project_research_frontier as frontier
from deepresearch_workflow.graph import RunBudgetExceededError

from .test_decision_contract import continuation_wire
from .test_project_auto_evidence import native_record, query, search_once
from .test_project_auto_evidence import runtime_fixture as auto_runtime
from .test_project_research_frontier import register, runtime_fixture


def protect(runtime, ledger, state, used):
    runtime.budget = runtime.budget.model_copy(update={"max_tool_calls": 48})
    state["context_snapshot"]["code_workspace_binding"]["completion_budget_policy"] = (
        completion.TOOL_SEATS_POLICY
    )
    old_reserve, old_summary = ledger.reserve, ledger.summary
    ledger.used, ledger.lanes = used, []

    async def reserve(run, claim, key, kind, purpose, digest, ir, out, budget, *, tool_lane=None):
        if kind == "TOOL" and key not in ledger.rows:
            if ledger.used >= budget.max_tool_calls:
                raise RunBudgetExceededError("hard cap")
            if tool_lane is not None and not tool_lane.fits(ledger.used, budget.max_tool_calls):
                raise seats.Reserved(key, tool_lane, ledger.used, budget.max_tool_calls)
            ledger.used += 1
            ledger.lanes.append(tool_lane)
        return await old_reserve(run, claim, key, kind, purpose, digest, ir, out, budget)

    async def summary(*args):
        result = await old_summary(*args)
        return {
            **result,
            "toolCalls": ledger.used,
            "inputAdmissionTokens": 100,
            "outputAdmissionTokens": 100,
        }

    ledger.reserve, ledger.summary = reserve, summary


@pytest.mark.parametrize(
    ("lane", "last_used"),
    [
        (seats.Lane.COLLECT, 45),
        (seats.Lane.FILE_READ, 44),
        (seats.Lane.CHECK, 46),
    ],
)
def test_exact_48_boundaries(lane, last_used):
    assert lane.fits(last_used, 48)
    assert not lane.fits(last_used + 1, 48)


async def test_last_file_read_can_register_at_decision_limit_without_a_model():
    runtime, ledger, model, state = await auto_runtime()
    protect(runtime, ledger, state, 44)

    async def read(state, task, call_id, source_id):
        return {"records": [native_record(state, auto.for_source(state, source_id), task)]}

    runtime.evidence.read = AsyncMock(side_effect=read)
    calls = len(model.calls)
    state = await search_once(runtime, state)
    assert ledger.used == 45 and auto.pending(state) and not state["evidence"]
    state["decision_steps"] = runtime.budget.max_decision_steps
    state = await register(runtime, state)
    assert ledger.used == 46 and len(state["evidence"]) == 1
    assert ledger.lanes == [seats.Lane.FILE_READ, seats.Lane.COLLECT]
    assert len(model.calls) == calls


async def test_first_soft_denial_allows_one_actor_choice_without_faking_progress():
    runtime, ledger, model, state = await auto_runtime()
    protect(runtime, ledger, state, 45)
    state["no_progress"] = 1
    tasks, evidence, rows = map(copy.deepcopy, (state["tasks"], state["evidence"], ledger.rows))
    state = await search_once(runtime, state)
    assert state["observations"][-1]["errorCode"] == seats.DENIED
    assert state["observations"][-1]["required_followup_tools"] == 1
    assert state["observations"][-1]["registered_available_evidence_count"] == 0
    assert "registered_current_evidence_ids" not in state["observations"][-1]
    assert state["no_progress"] == 2 and state["tasks"] == tasks and state["evidence"] == evidence
    assert ledger.rows == rows and ledger.used == 45 and runtime.tools.execute.await_count == 0
    model.following = {
        **continuation_wire(state),
        "action": "search",
        "gaps": [],
        "tool": "run_verification",
        "query": query(),
        "reason": "Retry unchanged file",
    }
    calls = len(model.calls)
    state = {**state, **await runtime.compress(state)}
    state.update(await runtime.decide(state))
    assert len(model.calls) == calls + 1
    state.update(await runtime.act(state))
    assert state["no_progress"] == 3 and ledger.used == 45
    stopped = await runtime.decide(state)
    assert stopped["decision"]["action"] == "stop_with_gaps"
    assert stopped["decision"]["reason"] == seats.DENIED and len(model.calls) == calls + 1


async def test_selected_continuation_soft_denial_preserves_window_and_unblocks_actor():
    runtime, ledger, model, state = await runtime_fixture()
    state = await register(runtime, state)
    protect(runtime, ledger, state, 44)
    wanted = frontier.pending(state)
    assert wanted
    state.update(await runtime.decide(state))
    assert state[completion.STATE_FIELD]["selected_continuation"] == wanted
    # An authoritative total can be tighter than the decide-time advisory view.
    ledger.used = 45
    state.update(await runtime.act(state))
    assert state["observations"][-1]["errorCode"] == seats.DENIED
    assert "selected_continuation" not in state[completion.STATE_FIELD]
    assert frontier.pending(state) == wanted
    calls = len(model.calls)
    state = {**state, **await runtime.compress(state)}
    proposed = await runtime.decide(state)
    assert "selected_continuation" not in proposed.get(completion.STATE_FIELD, {})
    assert len(model.calls) == calls + 1 and ledger.used == 45


async def test_default_gateway_lane_for_nested_read_and_publication_is_separate():
    runtime, ledger, _, state = await auto_runtime()
    protect(runtime, ledger, state, 46)
    gateway = runtime.gateway(state)
    nested = AsyncMock(return_value={"page": "would dispatch"})
    gateway.before_tool = AsyncMock()
    with pytest.raises(seats.Reserved):
        await gateway.tool_call("tool-nested", "TOOL", {"action": "read_context"}, nested)
    nested.assert_not_awaited()
    gateway.before_tool.assert_not_awaited()
    await gateway.tool_call(
        "tool-check",
        "TOOL",
        {"action": "check_claims"},
        AsyncMock(return_value={"errorCode": "NATIVE_PREPARE_REJECTED"}),
        tool_lane=seats.Lane.CHECK,
    )
    with pytest.raises(seats.Reserved):
        await gateway.tool_call(
            "tool-check-retry",
            "TOOL",
            {"action": "check_claims"},
            nested,
            tool_lane=seats.Lane.CHECK,
        )
    await gateway.tool_call(
        "tool-publish",
        "PUBLICATION",
        {"action": "stop_with_gaps"},
        AsyncMock(return_value={"approved": True}),
    )
    assert ledger.used == 48 and ledger.lanes == [seats.Lane.CHECK, None]
    assert not nested.await_count
