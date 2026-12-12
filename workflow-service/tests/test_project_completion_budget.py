"""Pure completion hints use ledger admission totals without becoming a budget gate."""
import copy
import json
from contextlib import asynccontextmanager
from dataclasses import FrozenInstanceError, asdict
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deepresearch_workflow import project_completion_budget as completion
from deepresearch_workflow.agent_budget import SqlAgentLedger
from deepresearch_workflow.domain import AgentRunBudget


def budget(**changes):
    return AgentRunBudget(runtime="agent", projectEngineering=True,
        maxTokens=2400000, maxInputTokens=2000000, maxOutputTokens=65536,
        maxModelCalls=64, maxToolCalls=48, maxDecisionSteps=56, **changes)


def summary(**changes):
    return {"modelCalls": 27, "toolCalls": 29,
        "inputAdmissionTokens": 500000, "outputAdmissionTokens": 59733,
        "inputTokens": 500000, "outputTokens": 59733,
        "inputTokensStatus": "known", "outputTokensStatus": "known", **changes}


def snapshot(**changes):
    return completion.snapshot_from_ledger(run_id="fixture-run", summary=summary(**changes),
                                           budget=budget())


def hint(**changes):
    args = {"frozen_policy": completion.POLICY, "run_id": "fixture-run",
        "snapshot": snapshot(), "stage": "research", "allowed_roles": ["DECISION", "CHECK"]}
    return completion.hint(**(args | changes))


def floor(value):
    return value["if_another_decision_and_one_check_are_needed"]


@pytest.mark.parametrize("flag", [None, "", "unknown", "project-completion-budget/3"])
def test_absent_or_unknown_frozen_policy_emits_nothing(flag):
    assert hint(frozen_policy=flag) is None


def test_actual03b_output_figures_are_below_minimum_without_changing_any_budget():
    raw, limit = summary(), budget()
    before = (copy.deepcopy(raw), limit.model_dump())
    saved = completion.snapshot_from_ledger(run_id="fixture-run", summary=raw, budget=limit)
    result = hint(snapshot=saved, registered_evidence_count=9)
    assert result["ledger"]["remaining"] == {"input_tokens": 1500000, "output_tokens": 5803,
        "model_calls": 37, "tool_calls": 19}
    assert floor(result)["decision_output_reserve"] == 8192
    assert floor(result)["check_output_reserve"] == 4096
    assert floor(result)["output_lower_bound"] == 12288
    assert floor(result)["output_comparison"] == "below_output_minimum"
    assert result["advisory_only"] is True
    assert "action" not in result and "admitted" not in result
    assert (raw, limit.model_dump()) == before


@pytest.mark.parametrize("remaining,expected", [
    (12287, "below_output_minimum"), (12288, "meets_output_minimum_only"),
    (12289, "meets_output_minimum_only"),
])
def test_exact_output_floor_is_only_a_minimum_not_completion_or_admission(remaining, expected):
    result = hint(snapshot=snapshot(outputAdmissionTokens=65536-remaining))
    assert floor(result)["output_comparison"] == expected
    assert "no completion guarantee" in result["guidance"]
    assert "Repairs" in result["guidance"] and "additional claim batches" in result["guidance"]


def test_unknown_measured_tokens_still_use_authoritative_admission_totals():
    saved = snapshot(inputTokens=None, outputTokens=None,
        inputTokensStatus="unknown", outputTokensStatus="unknown",
        inputAdmissionTokens=1800000, outputAdmissionTokens=60000)
    assert hint(snapshot=saved)["ledger"]["remaining"]["output_tokens"] == 5536
    assert hint(snapshot=saved)["ledger"]["remaining"]["input_tokens"] == 200000


def test_reserved_is_already_in_sql_admission_totals_and_not_added_again():
    saved = snapshot(outputAdmissionTokens=50000, outputTokens=40000,
                     outputReservedTokens=10000, reserved_output=10000)
    assert hint(snapshot=saved)["ledger"]["remaining"]["output_tokens"] == 15536


@pytest.mark.parametrize("field", [
    "inputAdmissionTokens", "outputAdmissionTokens", "modelCalls", "toolCalls"
])
def test_missing_admission_or_call_counter_never_falls_back_to_measured_or_zero(field):
    raw = summary()
    raw.pop(field)
    saved = completion.snapshot_from_ledger(run_id="fixture-run", summary=raw, budget=budget())
    assert saved is None
    result = hint(snapshot=saved)
    assert result["ledger"]["remaining"] is None
    assert result["ledger"]["status"] == "unavailable"
    assert floor(result)["output_comparison"] == "unknown"


@pytest.mark.parametrize("invalid", [True, -1, 3.0, "3", Decimal(3), 2**63])
def test_non_json_integer_or_invalid_admission_total_is_unavailable(invalid):
    assert snapshot(outputAdmissionTokens=invalid) is None
    assert hint(snapshot=snapshot(outputAdmissionTokens=invalid))["ledger"]["remaining"] is None


def test_dict_with_self_reported_trust_or_cross_run_snapshot_cannot_supply_remaining():
    claimed = {**asdict(snapshot()), "trusted": True, "source": completion.LEDGER_SOURCE}
    for saved, run_id in ((claimed, "fixture-run"), (snapshot(), "different-run")):
        result = hint(snapshot=saved, run_id=run_id)
        assert result["ledger"]["remaining"] is None
        assert floor(result)["output_comparison"] == "unknown"


def test_only_effective_server_engineering_budget_is_accepted():
    raw = summary()
    assert completion.snapshot_from_ledger(run_id="fixture-run", summary=raw,
        budget=budget().model_dump()) is None
    assert completion.snapshot_from_ledger(run_id="fixture-run", summary=raw,
        budget=AgentRunBudget(runtime="agent")) is None
    forged = budget().model_copy(update={"max_output_tokens": True})
    assert completion.snapshot_from_ledger(run_id="fixture-run", summary=raw, budget=forged) is None


def test_zero_call_input_or_tool_remaining_does_not_turn_output_floor_into_admission():
    saved = snapshot(modelCalls=64, toolCalls=48, inputAdmissionTokens=2000000,
                     outputAdmissionTokens=0)
    result = hint(snapshot=saved)
    assert floor(result)["output_comparison"] == "meets_output_minimum_only"
    assert result["ledger"]["remaining"] == {"input_tokens": 0, "output_tokens": 65536,
        "model_calls": 0, "tool_calls": 0}
    assert "Input, model/tool counts, deadlines" in result["guidance"]


def test_overcommitted_ledger_keeps_zero_remaining_and_explicit_excess_marker():
    result = hint(snapshot=snapshot(outputAdmissionTokens=70000, toolCalls=49))
    assert result["ledger"]["remaining"]["output_tokens"] == 0
    assert result["ledger"]["remaining"]["tool_calls"] == 0
    assert result["ledger"]["oversubscribed"] is True
    assert floor(result)["output_comparison"] == "below_output_minimum"


@pytest.mark.parametrize("stage,roles", [
    ("publication", ["DECISION", "CHECK"]), ("research", ["DECISION"]),
    ("adjudication", ["CHECK"]), ("planning", []),
])
def test_no_new_model_for_mechanical_publication_and_no_unpermitted_check_plan(stage, roles):
    result = hint(stage=stage, allowed_roles=roles)
    assert floor(result)["applicable"] is False
    assert floor(result)["output_comparison"] == "not_applicable"
    assert "existing mechanical path" in result["guidance"]


@pytest.mark.parametrize("changes", [
    {"stage": "model-invented"}, {"allowed_roles": "DECISION,CHECK"},
    {"allowed_roles": ["DECISION", "CHECK", "SUMMARY"]},
    {"allowed_roles": ["EXECUTE"]}, {"allowed_roles": [True]},
    {"check_source_limit": True}, {"check_source_limit": 9},
])
def test_invalid_server_stage_roles_or_source_capacity_emits_nothing(changes):
    assert hint(**changes) is None


@pytest.mark.parametrize("count", [None, 0, 8, 9, 11, 2**63-1])
def test_registration_count_never_becomes_automatic_selection_or_discards_counterevidence(count):
    result = hint(registered_evidence_count=count)
    selected = result["check_source_selection"]
    assert selected == {"registered_count": count, "per_check_limit": 8,
        "explicit_relevant_selection_required": True, "registration_never_selects_all": True}
    assert "evidence_ids" not in selected
    assert "counterevidence" in result["guidance"]


def test_unknown_evidence_count_is_not_fabricated_and_old_four_source_cap_is_explicit():
    result = hint(registered_evidence_count="model says 5", check_source_limit=4)
    assert result["check_source_selection"]["registered_count"] is None
    assert result["check_source_selection"]["per_check_limit"] == 4


def test_snapshot_is_immutable_and_hint_uses_frozen_values_across_later_ledger_change():
    raw = summary()
    saved = completion.snapshot_from_ledger(
        run_id="fixture-run", summary=raw, budget=budget())
    before = hint(snapshot=saved)
    raw["outputAdmissionTokens"] = 65536
    assert hint(snapshot=saved) == before
    assert hint(snapshot=snapshot(outputAdmissionTokens=65536)) != before
    with pytest.raises(FrozenInstanceError):
        saved.output_admission_tokens = 0
    restored = completion.LedgerSnapshot(**json.loads(json.dumps(asdict(saved))))
    assert hint(snapshot=restored) == before


def test_bounded_public_json_does_not_echo_unrelated_body_reasoning_or_cost():
    raw = summary(secret_body="PRIVATE_BODY", reasoning="PRIVATE_REASONING",
        estimatedCost=123, deadlineSeconds=999999)
    saved = completion.snapshot_from_ledger(run_id="fixture-run", summary=raw, budget=budget())
    result = hint(snapshot=saved, registered_evidence_count=2**63-1)
    encoded = json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert len(encoded.encode()) <= 2048
    assert "PRIVATE_" not in encoded and "fixture-run" not in encoded
    assert "estimatedCost" not in result and "deadlineSeconds" not in result


async def test_real_sql_ledger_summary_adapter_preserves_admission_when_measurement_is_unknown():
    totals = {"model_calls": 27, "tool_calls": 29, "decision_steps": 27,
        "input_unknown": 1, "output_unknown": 1,
        "input_measured": Decimal(400000), "output_measured": Decimal(50000),
        "input_charged": Decimal(500000), "output_charged": Decimal(59733)}
    cursor = SimpleNamespace(fetchone=AsyncMock(return_value=totals))
    conn = SimpleNamespace(execute=AsyncMock(return_value=cursor))

    class Pool:
        @asynccontextmanager
        async def connection(self):
            yield conn

    repository = SimpleNamespace(pool=Pool(), _lock_active_budget_run=AsyncMock())
    actual_api = await SqlAgentLedger(repository).summary("fixture-run", "fixture-lease")
    assert actual_api["inputTokens"] is None and actual_api["outputTokens"] is None
    saved = completion.snapshot_from_ledger(run_id="fixture-run", summary=actual_api,
                                           budget=budget())
    assert hint(snapshot=saved)["ledger"]["remaining"]["output_tokens"] == 5803
    repository._lock_active_budget_run.assert_awaited_once_with(
        conn, "fixture-run", "fixture-lease")
