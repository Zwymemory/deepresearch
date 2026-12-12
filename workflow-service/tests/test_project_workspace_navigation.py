"""H2 workspace projection keeps exact ranges and current native references."""

import copy

import pytest

from deepresearch_workflow import project_auto_evidence as auto
from deepresearch_workflow import project_context_archive as archive
from deepresearch_workflow import project_workspace_navigation as nav
from deepresearch_workflow.agent_budget import canonical
from deepresearch_workflow.agent_protocol import AgentDecision
from deepresearch_workflow.checkpoint_codec import checkpoint_serializer

from .test_project_auto_evidence import bind, candidate, native_record, receipt, search_once
from .test_project_auto_evidence import runtime_fixture as auto_runtime


def enable(state):
    state["context_snapshot"]["code_workspace_binding"]["navigation_policy"] = nav.POLICY
    return state


def state_for_navigation():
    return enable(
        bind(
            {
                "run_id": "wf-navigation",
                "tasks": [{"task_id": "native-goal", "status": "running"}],
                "candidates": [],
                "evidence": [],
            }
        )
    )


def operation(n, op, **changes):
    value = receipt(artifact_id=f"verify-00000000-0000-0000-0000-{n:012x}", operation=op, **changes)
    if op == "read":
        value["content"] = "\n".join(
            f"{i}: exact 源码😀" for i in range(value["start"], value["end"] + 1)
        )
    return value


def step(state, n, op, *, value=None, error=None, request=None):
    task = state["tasks"][0]
    call_id = f"tool-{n:032x}"
    decision = AgentDecision(
        action="search",
        tool="run_verification",
        task_id=task["task_id"],
        reason="Test operation",
        query=canonical(
            {
                "profile": nav.PROFILE,
                "workspace": "owned-project",
                "operation": op,
                **(
                    {"path": value["path"], "start": value["start"], "end": value["requested_end"]}
                    if value is not None and op == "read"
                    else {}
                ),
                **(request or {}),
            }
        ),
    )
    candidates = [candidate(value, call_id)] if value else []
    result = {
        "call_id": call_id,
        "error_code": error,
        "evidence": [
            {k: row[k] for k in ("source_id", "source_uri", "content")} for row in candidates
        ],
    }
    update = nav.record(state, task, call_id, decision, result, candidates)
    return {
        **state,
        **update,
        "candidates": auto.queue(state, task, call_id, decision, result, candidates),
    }


def register(state, value, n):
    source_id = "verification:" + value["artifact_id"]
    descriptor = auto.for_source(state, source_id)
    record = native_record(state, descriptor, state["tasks"][0])
    record["evidence_id"] = f"evidence-00000000-0000-0000-0000-{n:012x}"
    return {
        **state,
        "candidates": auto.completed_candidates(state, descriptor, records=[record]),
        "evidence": [*state["evidence"], record],
    }


def test_policy_is_frozen_and_open_comes_from_successful_workspace_receipt():
    state = state_for_navigation()
    assert nav.view(state)["open_state"] == "open_required"
    assert (
        nav.view(state)["next_step"]
        == "Choose project_operation open before accessing this workspace."
    )
    history = step(state, 1, "history", value=operation(1, "history"))
    assert nav.STATE_FIELD not in history and nav.view(history)["open_state"] == "open_required"
    no_flag = copy.deepcopy(state)
    no_flag["context_snapshot"]["code_workspace_binding"].pop("navigation_policy")
    assert nav.view(no_flag) is None
    assert nav.STATE_FIELD not in step(no_flag, 2, "open", value=operation(2, "open"))
    wrong_workspace = step(state, 3, "open", value=operation(3, "open", workspace="other"))
    assert nav.STATE_FIELD not in wrong_workspace
    opened = step(state, 4, "open", value=operation(4, "open"))
    result = nav.view(opened)
    assert (
        result["open_state"] == "opened_at_last_receipt"
        and result["workspace_revision"] == "a" * 64
    )
    assert result["receipt_source_id"] == "verification:" + operation(4, "open")["artifact_id"]
    assert "Reserve open for explicit native recovery" in result["next_step"]
    assert "lease" in result["authorization"] and not result["trusted_as_evidence"]
    assert nav.view({**opened, "candidates": []})["open_state"] == "workspace_state_unavailable"
    serializer = checkpoint_serializer()
    assert nav.view(serializer.loads_typed(serializer.dumps_typed(opened))) == result


def test_exact_observed_ranges_suffix_and_registered_page_reuse():
    state = state_for_navigation()
    binding = state["context_snapshot"]["code_workspace_binding"]
    binding.update(
        context_archive_policy=archive.POLICY,
        working_set_policy=archive.WORKING_SET_POLICY,
        memory_projection="project-working-memory/2",
        wire_policy="project-wire-budget/4",
        source_preview_policy=archive.PAGED_SOURCE_POLICY,
    )
    state["context_snapshot"]["personal_memory_enabled"] = True
    first = operation(1, "read")
    state = step(state, 1, "read", value=first)
    pending = nav.view(state)
    assert pending["open_state"] == "opened_at_last_receipt"
    assert pending["files"][0]["pages"][0]["registration"] == "PENDING"
    assert pending["check_claims"]["registered_current_code_pages"] == 0
    state = register(state, first, 1)
    second = operation(2, "read", start=62, end=65, requested_end=65, next_start=66)
    state = register(step(state, 2, "read", value=second), second, 2)
    # A native cache hit can cover the start of a broader request with an unread suffix.
    state = step(state, 3, "read", value=first, request={"start": 46, "end": 73})
    before = copy.deepcopy(state)
    result = nav.view(state)
    assert state == before
    row = result["files"][0]
    assert row["read_ranges"] == [[45, 47], [62, 65]]
    assert row["unread_ranges"] == [[1, 44], [48, 61], [66, 73]]
    assert row["requested_unread_ranges"] == [[48, 61], [66, 73]]
    assert row["next_requested_read"]["project_operation"] == {
        "operation": "read",
        "path": first["path"],
        "start": 48,
        "end": 61,
    }
    assert result["check_claims"]["current_code_available_for_selection"]
    assert result["check_claims"]["registered_current_code_pages"] == 2
    sources = archive.catalog(state)
    for page, value in zip(row["pages"], [first, second], strict=True):
        assert sources[page["archive_code_source_id"]]["text"] == value["content"]
        assert page["archive_codepoints"] == len(value["content"])
        assert page["lines"] == [value["start"], value["end"]]
    assert (
        "1-based inclusive" in result["line_ranges"]
        and "0-based half-open" in result["line_ranges"]
    )


@pytest.mark.parametrize(
    "change", ["revoked", "stale", "foreign", "modified", "forgotten", "historical"]
)
def test_native_page_requires_available_fresh_owned_unchanged_current_evidence(change):
    value = operation(1, "read")
    state = register(step(state_for_navigation(), 1, "read", value=value), value, 1)
    row = state["evidence"][0]
    if change == "revoked":
        row["availability"] = "unavailable"
    elif change == "stale":
        row["freshness"] = "stale"
    elif change == "foreign":
        row["owner_id"] = "elsewhere"
    elif change == "modified":
        row["snapshot"]["text"] += "changed"
    elif change == "forgotten":
        state["evidence"] = []
    else:
        row["run_id"] = "historical-run"
        state["long_term_memory_pages"] = [copy.deepcopy(row)]
    result = nav.view(state)
    page = result["files"][0]["pages"][0]
    assert "evidence_id" not in page and "archive_code_source_id" not in page
    assert page["registration"] == "UNAVAILABLE" and page["lines"] == [45, 47]
    assert not result["check_claims"]["current_code_available_for_selection"]


def test_version_change_recovery_and_later_reopen_never_promote_old_read():
    value = operation(1, "read")
    original = register(step(state_for_navigation(), 1, "read", value=value), value, 1)
    patched = step(original, 2, "patch", value=operation(2, "patch", workspace_revision="e" * 64))
    assert nav.view(patched)["workspace_revision"] == "e" * 64
    assert (
        nav.view(patched)["files"] == []
        and nav.view(patched)["check_claims"]["registered_current_code_pages"] == 0
    )
    # A missing workspace clears the epoch even when a re-open creates the same bytes.
    missing = step(original, 3, "read", error="PROJECT_OPEN_FIRST")
    assert nav.view(missing)["open_state"] == "open_required" and nav.view(missing)["files"] == []
    reopened = step(missing, 4, "open", value=operation(4, "open"))
    assert nav.view(reopened)["open_state"] == "opened_at_last_receipt"
    assert (
        nav.view(reopened)["workspace_revision"] == "a" * 64 and nav.view(reopened)["files"] == []
    )
    denied = step(original, 5, "status", error="PROJECT_REGISTRATION_CHANGED")
    assert nav.view(denied)["open_state"] == "workspace_state_unavailable"
    assert not nav.view(denied)["files"]


def test_unicode_projection_is_bounded_in_bytes_with_explicit_omissions():
    state = state_for_navigation()
    for n in range(1, 49):
        line = (n - 1) // 9 * 2 + 1
        path = f"src/main/{n % 9}-{'😀' * 190}.java"
        value = operation(
            n,
            "read",
            path=path,
            start=line,
            end=line,
            total_lines=100,
            requested_end=line,
            next_start=line + 1,
        )
        state = register(step(state, n, "read", value=value), value, n)
    result = nav.view(state)
    assert len(canonical(result).encode()) <= nav.MAX_BYTES
    assert len(result["files"]) <= nav.MAX_FILES and result["omitted_files"] >= 1
    assert result["check_claims"]["registered_current_code_pages"] == 48
    assert nav.view(copy.deepcopy(state)) == result


async def test_search_integration_exposes_navigation_only_for_frozen_policy():
    runtime, _, model, state = await auto_runtime()
    unflagged = await search_once(runtime, state)
    assert nav.STATE_FIELD not in unflagged and nav.STATE_FIELD not in runtime.planning_context(
        unflagged
    )
    calls = len(model.calls)
    flagged = await search_once(runtime, enable(unflagged))
    assert runtime.planning_context(flagged)[nav.STATE_FIELD] == nav.view(flagged)
    assert nav.view(flagged)["open_state"] == "opened_at_last_receipt"
    assert len(model.calls) == calls
