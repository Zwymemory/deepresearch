"""Historical IDs do not bind a current task; all semantic history and sources survive."""

import copy

from deepresearch_workflow.project_history_projection import (
    POLICY,
    history_view,
    project_history_view,
)


def fixture():
    goal = {
        "task_id": "old-task",
        "goal": "保留当前问题及原始条件",
        "status": "blocked",
        "completion_verified": False,
        "historical": True,
        "source_run_id": "original-run",
        "gaps": ["版本冲突仍未解决"],
        "example": {"task_id": "example-is-semantic-data"},
        "criteria": [
            {
                "criterionId": "old-criterion",
                "text": "v2.1 时仅保留已确认条件",
                "status": "contested",
                "checkIds": ["old-check"],
                "claimIds": ["old-claim"],
                "gaps": ["不能把计划当作已部署事实"],
                "applicability": {
                    "version": "v2.1",
                    "valid_at": "2026-10-01T00:00:00Z",
                    "conditions": ["tenant boundary"],
                },
            }
        ],
    }
    snapshot = {
        "original_goal": "original",
        "current_question": "latest question",
        "user_correction": "负责人改为沈宁; 周期10个月; 当前仍是计划",
        "completed_work": [copy.deepcopy(goal)],
        "unresolved_questions": [copy.deepcopy(goal)],
        "historical_completed_work": [copy.deepcopy(goal)],
        "source_evidence": [{"evidence_id": "actual-original", "snapshot_sha256": "f" * 64}],
        "source_claims": [{"claim_id": "old-claim", "decision_status": "contested"}],
        "prior_memory_refs": [{"source_run_id": "ancestor", "snapshot_sha256": "a" * 64}],
    }
    return {
        "schema_version": "research-progress-context/1",
        "trusted_as_evidence": False,
        "context_kind": "prior_progress",
        "project_id": "owned",
        "records": [
            {"source_run_id": "original-run", "snapshot_sha256": "b" * 64, "snapshot": snapshot}
        ],
    }


def test_only_obsolete_native_binding_metadata_is_removed_and_originals_remain_unchanged():
    source = fixture()
    before = copy.deepcopy(source)
    view = history_view(source, "c" * 64)
    record = view["records"][0]
    snapshot = record["snapshot_view"]
    assert source == before and view["trusted_as_evidence"] is False
    assert view["schema_version"] == "research-progress-model-view/1"
    assert view["source_envelope_sha256"] == "c" * 64
    assert record["source_snapshot_sha256"] == "b" * 64 and "snapshot_sha256" not in record
    assert record["view_sha256"] != record["source_snapshot_sha256"]
    assert record["omitted_native_binding_fields"] == 12
    for field in [
        "user_correction",
        "source_evidence",
        "source_claims",
        "prior_memory_refs",
        "original_goal",
        "current_question",
    ]:
        assert snapshot[field] == before["records"][0]["snapshot"][field]
    for field in ["completed_work", "unresolved_questions", "historical_completed_work"]:
        goal = snapshot[field][0]
        old = before["records"][0]["snapshot"][field][0]
        assert "task_id" not in goal and goal["goal"] == old["goal"]
        assert goal["example"] == old["example"]  # A literal example's task_id must survive.
        assert goal["source_run_id"] == old["source_run_id"]
        assert goal["completion_verified"] is False and goal["gaps"] == old["gaps"]
        criterion = goal["criteria"][0]
        assert set(criterion) == {"text", "status", "gaps", "applicability"}
        assert criterion["text"] == old["criteria"][0]["text"]
        assert criterion["status"] == "contested"
        assert criterion["applicability"] == old["criteria"][0]["applicability"]
        assert criterion["gaps"] == old["criteria"][0]["gaps"]


def test_new_project_policy_only_does_not_touch_current_requirements_evidence_or_personal_memory():
    payload = {
        "prior_progress": fixture(),
        "original_requirements": {"native": "current"},
        "personal_memory": {"format": "ʕง•ᴥ•ʔง."},
        "evidence": [{"full": "current original"}],
    }
    state = {
        "context_snapshot": {
            "code_workspace_binding": {"history_projection": POLICY},
            "prior_progress_binding": {"projection_sha256": "c" * 64},
        }
    }
    old = copy.deepcopy(payload)
    view = project_history_view(payload, state)
    assert payload == old
    for key in ["original_requirements", "personal_memory", "evidence"]:
        assert view[key] == old[key]
    assert project_history_view(payload, {"context_snapshot": {}}) is payload
