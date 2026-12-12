"""Server-owned admission lanes within the existing ordinary TOOL ceiling."""

from enum import Enum

from .graph import WorkflowExecutionError

DENIED = "PROJECT_TOOL_COMPLETION_RESERVED"
DENIAL_FIELD = "completion_tool_denial"


class Lane(Enum):
    COLLECT = (2, 0)
    FILE_READ = (2, 1)
    CHECK = (1, 0)

    @property
    def protected(self):
        return self.value[0]

    @property
    def followup(self):
        return self.value[1]

    def fits(self, used, cap):
        return used + 1 + self.followup + self.protected <= cap


class Reserved(WorkflowExecutionError):
    """A new ordinary reservation would take a completion seat; no row was inserted."""

    def __init__(self, key, lane, used, cap):
        super().__init__(
            "Tool capacity is reserved for checking and publication", error_code=DENIED
        )
        self.key, self.lane, self.used, self.cap = key, lane, used, cap


def search_lane(state, decision):
    import json

    from .project_auto_evidence import enabled

    if decision.tool == "run_verification" and enabled(state):
        try:
            query = json.loads(decision.query)
        except (TypeError, ValueError):
            query = None
        if (
            type(query) is dict
            and query.get("profile") == "project-workspace/1"
            and query.get("operation") == "read"
        ):
            return Lane.FILE_READ
    return Lane.COLLECT


def mechanical_room(summary, budget, lane):
    # Only for choosing NEW mechanical actions, never for admitting/rejecting a
    # reservation or classifying an already checkpointed act-node recovery.
    used = summary.get("toolCalls")
    return type(used) is not int or used < 0 or lane.fits(used, budget.max_tool_calls)


def hint(snapshot, applicable):
    known = applicable and snapshot is not None
    return {
        "applicable": applicable,
        "ordinary_tool_limit": snapshot.max_tool_calls if known else None,
        "charged_tool_calls": snapshot.tool_calls if known else None,
        "reserved_from_collection": {"check": 1, "outer_publication": 1} if applicable else None,
        "new_collection_tool_calls": max(0, snapshot.max_tool_calls - snapshot.tool_calls - 2)
        if known
        else None,
        "ordinary_collection_minimum": 1,
        "file_read_with_auto_registration_minimum": 2,
        "one_check_outer_tool_minimum": 1,
        "guidance": (
            "Use already registered current originals for supported unresolved claims, or stop "
            "with explicit gaps. Collection cannot spend the two completion seats. One native "
            "check uses one outer tool and still needs normal MODEL/input/output admission. "
            "Every check leaves an outer publication seat. This does not cover extra knowledge "
            "source rereads during publication or guarantee checking or publication succeeds."
        ),
    }


def observation(state, denied, coverage):
    available_evidence = sum(
        1
        for row in state.get("evidence", [])
        if row.get("record_type") == "Evidence" and row.get("availability") == "available"
    )
    unresolved = [
        row["requirement_id"]
        for row in coverage.get("requirements", [])
        if row.get("status") != "resolved"
    ]
    return {
        "action": state["decision"].get("action"),
        "errorCode": DENIED,
        "lane": denied.lane.name.lower(),
        "charged_tools": denied.used,
        "tool_limit": denied.cap,
        "this_tool": 1,
        "required_followup_tools": denied.lane.followup,
        "protected_tools": denied.lane.protected,
        "registered_available_evidence_count": available_evidence,
        "unresolved_requirement_ids": unresolved[:8],
        "unresolved_requirement_count": len(unresolved),
        "guidance": "No external action was started. Find relevant registered originals in the "
        "workspace navigation by path, actual interval and current revision. The available "
        "count is not a current-revision or relevance claim. Submit an admissible native check "
        "or stop with explicit gaps. Do not retry collection against reserved seats.",
    }


def denial_checkpoint(state, denied, step):
    from .project_completion_budget import STATE_FIELD, container

    saved = container(state)
    first = saved.get(DENIAL_FIELD, {}).get("first_step", step)
    saved[DENIAL_FIELD] = {"first_step": first, "last_key": denied.key}
    # The unreserved continuation may still be needed later. Drop only the
    # selected action, not the requested window or its prior progress.
    saved.pop("selected_continuation", None)
    return {STATE_FIELD: saved}


def denial(state):
    from .project_completion_budget import container

    return container(state).get(DENIAL_FIELD, {})


def last_denied(state):
    observations = state.get("observations", [])
    return bool(observations and observations[-1].get("errorCode") == DENIED)


def first_denial_choice(state):
    step = state.get("action_progress_step")
    return type(step) is int and last_denied(state) and denial(state).get("first_step") == step
