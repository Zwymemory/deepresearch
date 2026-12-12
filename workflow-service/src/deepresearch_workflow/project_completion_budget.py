"""Optional model navigation from a frozen, server-owned ledger snapshot.

This module never reads a database, reserves budget, or selects an action. The
caller must obtain ``summary`` from SqlAgentLedger.summary for the active run,
use the effective server AgentRunBudget, and checkpoint the snapshot before it
can affect a model request. A typed snapshot is a caller boundary, not proof of
database provenance; model payloads and model-reported usage are not adapters.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass

from pydantic import ValidationError

from .domain import AgentRunBudget

POLICY = "project-completion-budget/1"
TOOL_SEATS_POLICY = "project-completion-budget/2"
LEDGER_SOURCE = "SqlAgentLedger.summary"
DECISION_OUTPUT_RESERVE = 8192
CHECK_OUTPUT_RESERVE = 4096
COMPLETION_OUTPUT_FLOOR = DECISION_OUTPUT_RESERVE + CHECK_OUTPUT_RESERVE
_MAX_COUNTER = 2**63 - 1
_STAGES = frozenset({"planning", "research", "adjudication", "publication"})
_ROLES = frozenset({"DECISION", "CHECK"})
_NOTES = (
    "Navigation only; this snapshot admits no call and forces no action. The floor "
    "covers one further DECISION and one CHECK only. Repairs, missing-original reads "
    "and additional claim batches cost extra. Input, model/tool counts, deadlines, "
    "scope and original ledger admission still apply. Verified publication uses the "
    "existing mechanical path; no extra synthesis model is assumed. Preserve "
    "conditions, counterevidence and unresolved gaps; a floor is no completion guarantee."
)
STATE_FIELD = "project_research_snapshot"
SNAPSHOT_VERSION = "project-research-snapshot/1"


def project_binding(state):
    """Only a frozen server project binding enables either new navigation policy."""
    binding = state.get("context_snapshot", {}).get("code_workspace_binding", {}) or {}
    if (
        binding.get("schema_version") != "code-workspace-binding/1"
        or binding.get("operation_contract") != "project-operation/1"
        or binding.get("permission_mode") not in {"inspect", "repair"}
        or not isinstance(binding.get("workspace_id"), str)
        or not binding["workspace_id"]
        or state.get("instruction_policy") != "agent-obligation-instruction/4"
        or state.get("context_snapshot", {}).get("memory_reliability_policy")
        != "memory-reliability/10"
    ):
        return {}
    return binding


def selected_policy(state):
    policy = project_binding(state).get("completion_budget_policy")
    if (
        policy in (POLICY, TOOL_SEATS_POLICY)
        and state.get("context_snapshot", {})
        .get("project_summary_policy", {})
        .get("projection_encoding")
        == "shared-context-values/1"
    ):
        return policy
    return None


def enabled(state):
    return selected_policy(state) is not None


def tool_seats_enabled(state, budget):
    return (
        budget.project_engineering
        and selected_policy(state) == TOOL_SEATS_POLICY
        and "check_claims" in state.get("requested_scopes", [])
    )


def epoch(state):
    """Checkpoint action identity, independent of mutable ledger/lease/summary data."""
    result = {
        key: state.get(key, 0)
        for key in ("decision_steps", "action_sequence", "action_progress_step", "plan_version")
    }
    return result if all(_counter(value) for value in result.values()) else None


def _digest(value):
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def container(state):
    stored = state.get(STATE_FIELD)
    if (
        type(stored) is dict
        and stored.get("schema_version") == SNAPSHOT_VERSION
        and stored.get("run_id") == state.get("run_id")
    ):
        return copy.deepcopy(stored)
    return {"schema_version": SNAPSHOT_VERSION, "run_id": state["run_id"]}


def freeze(state, summary, budget):
    """Called after charged calls, returned for the graph checkpoint.

    Store the already-derived public hint rather than accepting actor dictionaries
    as LedgerSnapshot objects. Only the runtime's ledger adapter calls this helper.
    The lossless shared summary has no MODEL charge and must include this hint.
    """
    if not enabled(state) or not budget.project_engineering:
        return {}
    current = epoch(state)
    if current is None:
        return {}
    stage = (
        "planning"
        if not state.get("tasks")
        else ("adjudication" if state.get("investigations") else "research")
    )
    roles = [
        "DECISION",
        *(["CHECK"] if "check_claims" in state.get("requested_scopes", []) else []),
    ]
    binding = project_binding(state)
    value = {
        "epoch": current,
        "hint": hint(
            frozen_policy=selected_policy(state),
            run_id=state["run_id"],
            snapshot=snapshot_from_ledger(run_id=state["run_id"], summary=summary, budget=budget),
            stage=stage,
            allowed_roles=roles,
            registered_evidence_count=len(state.get("evidence", [])),
            check_source_limit=(
                8 if binding.get("evidence_capacity_policy") == "project-evidence-capacity/1" else 4
            ),
        ),
        "as_of": (
            "After preceding charged calls, before this checkpointed DECISION; not live admission"
        ),
    }
    saved = container(state)
    saved["budget"] = {**value, "sha256": _digest(value)}
    return {STATE_FIELD: saved}


def view(state):
    """Consume only the runtime-frozen checkpoint view; never reread live usage."""
    policy = selected_policy(state)
    if policy is None:
        return None
    saved = container(state).get("budget", {})
    raw = {key: saved.get(key) for key in ("epoch", "hint", "as_of")}
    if (
        saved.get("epoch") != epoch(state)
        or not isinstance(saved.get("hint"), dict)
        or saved["hint"].get("policy") != policy
        or not saved.get("sha256")
        or _digest(raw) != saved["sha256"]
    ):
        return {
            "policy": policy,
            "advisory_only": True,
            "ledger": {"source": LEDGER_SOURCE, "status": "unavailable", "remaining": None},
            "reason": "No matching checkpointed ledger snapshot; never infer remaining usage",
        }
    return {
        **copy.deepcopy(saved["hint"]),
        "as_of": saved["as_of"],
        "snapshot_sha256": saved["sha256"],
    }


def _counter(value):
    return type(value) is int and 0 <= value <= _MAX_COUNTER


@dataclass(frozen=True)
class LedgerSnapshot:
    """Scalar-only snapshot; construct only from the trusted server adapter below."""

    run_id: str
    input_admission_tokens: int
    output_admission_tokens: int
    model_calls: int
    tool_calls: int
    max_input_tokens: int
    max_output_tokens: int
    max_model_calls: int
    max_tool_calls: int

    def __post_init__(self):
        if type(self.run_id) is not str or not 1 <= len(self.run_id) <= 128:
            raise ValueError("Invalid ledger run identity")
        for name in self.__dataclass_fields__:
            if name != "run_id" and not _counter(getattr(self, name)):
                raise ValueError("Invalid ledger counter")
        if any(
            getattr(self, name) < 1
            for name in (
                "max_input_tokens",
                "max_output_tokens",
                "max_model_calls",
                "max_tool_calls",
            )
        ):
            raise ValueError("Invalid server budget limit")


def snapshot_from_ledger(*, run_id, summary, budget):
    """Adapt actual summary fields, never measured-only usage or a 'trusted' flag.

    AdmissionTokens already sum COALESCE(actual_usage, reservation) per operation
    in the SQL ledger, including unknown/reserved operations. Do not add reserved
    tokens again or replace an absent admission total with zero/measured usage.
    Effective limits must be from the server's active, persisted run budget.
    """
    if type(summary) is not dict or type(budget) is not AgentRunBudget:
        return None
    try:
        checked = AgentRunBudget.model_validate(budget.model_dump(by_alias=True))
        if not checked.project_engineering:
            return None
        return LedgerSnapshot(
            run_id=run_id,
            input_admission_tokens=summary["inputAdmissionTokens"],
            output_admission_tokens=summary["outputAdmissionTokens"],
            model_calls=summary["modelCalls"],
            tool_calls=summary["toolCalls"],
            max_input_tokens=checked.max_input_tokens,
            max_output_tokens=checked.max_output_tokens,
            max_model_calls=checked.max_model_calls,
            max_tool_calls=checked.max_tool_calls,
        )
    except (KeyError, TypeError, ValueError, ValidationError):
        return None


def hint(
    *,
    frozen_policy,
    run_id,
    snapshot,
    stage,
    allowed_roles,
    registered_evidence_count=None,
    check_source_limit=8,
):
    """Return a bounded advisory view; no flag means no additional model fields.

    All parameters are server-owned. ``allowed_roles`` describes permission, not
    an actor declaration. Evidence count is optional metadata, never source IDs
    to select. A missing/mismatched typed snapshot yields unknown remaining budget.
    Neither a numeric floor nor a favorable comparison is an admission decision.
    """
    if frozen_policy not in (POLICY, TOOL_SEATS_POLICY):
        return None
    if (
        type(stage) is not str
        or stage not in _STAGES
        or type(allowed_roles) not in (list, tuple, set, frozenset)
        or len(allowed_roles) > len(_ROLES)
        or any(type(role) is not str or role not in _ROLES for role in allowed_roles)
        or type(check_source_limit) is not int
        or check_source_limit not in (4, 8)
    ):
        return None
    remaining = None
    oversubscribed = None
    if type(snapshot) is LedgerSnapshot and type(run_id) is str and snapshot.run_id == run_id:
        pairs = {
            "input_tokens": (snapshot.max_input_tokens, snapshot.input_admission_tokens),
            "output_tokens": (snapshot.max_output_tokens, snapshot.output_admission_tokens),
            "model_calls": (snapshot.max_model_calls, snapshot.model_calls),
            "tool_calls": (snapshot.max_tool_calls, snapshot.tool_calls),
        }
        remaining = {name: max(0, limit - used) for name, (limit, used) in pairs.items()}
        oversubscribed = any(used > limit for limit, used in pairs.values())
    applicable = stage != "publication" and _ROLES.issubset(allowed_roles)
    comparison = "not_applicable" if not applicable else "unknown"
    if applicable and remaining is not None:
        comparison = (
            "below_output_minimum"
            if remaining["output_tokens"] < COMPLETION_OUTPUT_FLOOR
            else "meets_output_minimum_only"
        )
    result = {
        "policy": frozen_policy,
        "advisory_only": True,
        "stage": stage,
        "ledger": {
            "source": LEDGER_SOURCE,
            "status": "known" if remaining is not None else "unavailable",
            "remaining": remaining,
            "oversubscribed": oversubscribed,
        },
        "if_another_decision_and_one_check_are_needed": {
            "applicable": applicable,
            "decision_output_reserve": DECISION_OUTPUT_RESERVE,
            "check_output_reserve": CHECK_OUTPUT_RESERVE,
            "output_lower_bound": COMPLETION_OUTPUT_FLOOR,
            "output_comparison": comparison,
        },
        "check_source_selection": {
            "registered_count": (
                registered_evidence_count if _counter(registered_evidence_count) else None
            ),
            "per_check_limit": check_source_limit,
            "explicit_relevant_selection_required": True,
            "registration_never_selects_all": True,
        },
        "guidance": _NOTES,
    }
    if frozen_policy == TOOL_SEATS_POLICY:
        from .project_completion_tools import hint as tool_hint

        result["tool_completion_seats"] = tool_hint(
            snapshot if remaining is not None else None, applicable
        )
    return result
