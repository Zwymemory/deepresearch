"""Deterministic model-only projection; checkpoint/server evidence remains authoritative."""

from __future__ import annotations

import copy
import hashlib

from .agent_budget import canonical
from .agent_decision_instruction import CHECK_CAPACITY_POLICIES, POLICY_VERSION
from .agent_investigations import investigation_state

CONTEXT_VERSION = "agent-decision-context/2"
PREVIEW_CHARACTERS = 1600


def decision_context(state, budget):
    """Intern repeated objects, retain every check history and explicit omission metadata.

    Only checkpoint data affects bytes. A fresh ledger summary must never change a
    settled decision's identity after a crash before checkpointing.
    """
    records, checks, specs = {}, {}, {}
    from .project_working_memory import enabled
    from .project_working_memory import project as working_view
    compact_originals = enabled(state)

    def intern(table, prefix, value):
        identity = prefix + hashlib.sha256(canonical(value).encode()).hexdigest()
        table.setdefault(identity, value)
        return identity

    def spec(value):
        return {"claim_spec_ref": intern(specs, "spec-", copy.deepcopy(value))}

    def record(value):
        item = working_view(value) if compact_originals else copy.deepcopy(value)
        # Shared authorization envelope remains server-owned and is never delegated.
        for key in ("tenant_id", "owner_id", "project_id", "run_id", "schema_version"):
            item.pop(key, None)
        if item.get("record_type") == "Claim":
            draft = {key: item.pop(key) for key in ("text", "kind", "applicability")}
            item.update(spec(draft))
        return {"record_ref": intern(records, "record-", item)}

    def packet(value):
        if not value:
            return {}
        projected = project(value)
        return {
            "check_ref": intern(checks, "check-", projected),
            **({"status": value["status"]} if "status" in value else {}),
        }

    def project(value):
        if isinstance(value, list):
            return [project(item) for item in value]
        if not isinstance(value, dict):
            return value
        if compact_originals:
            value = working_view(value)
        if value.get("record_type") in {"Claim", "DecisionRecord"}:
            return record(value)
        result = {}
        for key, item in value.items():
            if key == "claim_specs":
                result[key] = [spec(claim) for claim in item]
            elif key == "expected_claim" and item:
                result[key] = spec(item)
            elif key == "packet":
                result[key] = packet(item)
            else:
                result[key] = project(item)
        return result

    evidence = []
    for value in state.get("evidence", []):
        item = copy.deepcopy(value)
        for key in ("tenant_id", "owner_id", "project_id", "run_id", "schema_version"):
            item.pop(key, None)
        snapshot = item.get("snapshot", {})
        text = snapshot.get("text")
        if isinstance(text, str):
            preview = text[:PREVIEW_CHARACTERS]
            snapshot["text"] = preview
            snapshot["context_preview_only"] = len(preview) < len(text)
            snapshot["projection"] = {
                "shown_codepoints": [0, len(preview)],
                "total_codepoints": len(text),
                "omitted_codepoints": len(text) - len(preview),
                "full_text_sha256": hashlib.sha256(text.encode()).hexdigest(),
                "authority": "full original retained by evidence service and checkpoint",
            }
        evidence.append(item)

    investigations, _ = investigation_state(state)
    investigation_views = []
    for key, entry in sorted(investigations.items()):
        view = project({name: value for name, value in entry.items() if name != "history"})
        view["investigation_key"] = key
        view["history"] = [packet(value) for value in entry.get("history", [])]
        investigation_views.append(view)
    latest = state.get("observations", [])[-1:]
    observations = []
    for value in latest:
        if value.get("check_id") or value.get("packet_id"):
            observations.append(
                {
                    "action": value.get("action"),
                    **packet({key: item for key, item in value.items() if key != "action"}),
                }
            )
        elif value.get("action") == "read_source":
            observations.append(
                {key: project(item) for key, item in value.items() if key != "records"}
                | {"evidence_ids": [item.get("evidence_id") for item in value.get("records", [])]}
            )
        elif value.get("action") == "search":
            observations.append(
                {key: project(item) for key, item in value.items() if key != "candidates"}
                | {
                    "candidates": [
                        {"source_id": item["source_id"]} for item in value.get("candidates", [])
                    ]
                }
            )
        else:
            observations.append(project(value))
    payload = {
        "context_version": CONTEXT_VERSION,
        "phase": "planning"
        if not state.get("tasks")
        else "adjudication"
        if investigations
        else "research",
        "original_question": state["question"],
        "plan_version": state["plan_version"],
        "tasks": project(state["tasks"]),
        "observations": observations,
        "action_gaps": [
            project(
                {
                    key: item
                    for key, item in value.items()
                    if key not in {"records", "claim_specs", "candidates"}
                }
            )
            for value in state.get("observations", [])
            if value.get("errorCode")
        ],
        "candidates": project(state.get("candidates", [])),
        "evidence": evidence,
        "packet": packet(state.get("packet", {})),
        "investigations": investigation_views,
        "allowed_tools": state["requested_scopes"],
        "remaining_decisions": budget.max_decision_steps - state["decision_steps"],
        "budget_usage": copy.deepcopy(state.get("agent_usage", {})),
        "prior_context": {
            key: state.get("context_snapshot", {}).get(key)
            for key in ["sessionSummary", "recentConversation", "memories", "truncated"]
        },
        "projection_notes": {
            "references": "Resolve claim_spec_ref, record_ref, check_ref in canonical_objects",
            "shared_record_envelope": (
                "tenant/owner/project/run/schema envelope omitted; server "
                "authoritative"
            ),
            "latest_action_only": True,
            "source_text": (
                "Explicit bounded previews; checked quotes and offsets retained "
                "in records"
            ),
            "closure": (
                "Use the next budgeted decision to finish when all original "
                "obligations are verified; "
                "publication is mechanical and tool-budgeted. Preserve unresolved gaps."
            ),
        },
    }
    if state.get("context_snapshot", {}).get("project_summary_policy", {}).get(
        "projection_encoding") == "shared-context-values/1":
        read_ids = {row.get("source", {}).get("source_id") for row in state.get("evidence", [])}
        payload["candidates"] = [{**row,
            "read_status": "ORIGINAL_READ" if row.get("source_id") in read_ids else "NOT_READ",
            "trusted_as_evidence": False} for row in payload["candidates"]]
    if state.get("instruction_policy") in CHECK_CAPACITY_POLICIES:
        payload["actual_read_source_kinds"] = sorted({
            item["source"]["kind"] for item in evidence
            if isinstance(item.get("source", {}).get("kind"), str)
        })
    from .agent_requirements import evaluate_coverage

    payload["original_requirements"] = copy.deepcopy(state.get("original_requirements"))
    payload["requirement_bindings"] = copy.deepcopy(state.get("requirement_bindings", []))
    payload["requirement_coverage"] = evaluate_coverage(
        state.get("original_requirements"),
        state["tasks"],
        state.get("investigations", {}),
        state.get("requirement_bindings", []),
    )
    if state.get("context_snapshot", {}).get("project_summary_policy", {}).get(
        "projection_encoding") == "shared-context-values/1":
        # A compact navigation aid derived from the same checked coverage, not
        # another completion decision. Full scopes/history remain above.
        criterion_tasks = {c["criterion_id"]: t.get("task_id")
                           for t in state["tasks"] for c in t.get("criteria", [])}
        payload["research_checklist"] = [{
            "requirement_id": r["requirement_id"], "criterion_id": r["criterion_id"],
            "task_id": criterion_tasks.get(r["criterion_id"]), "question": r["text"],
            "current_status": r["status"], "current_gaps": r["gaps"],
        } for r in payload["requirement_coverage"]["requirements"]]
    if state.get("instruction_policy") == POLICY_VERSION:
        # Keep a small navigation aid outside lossless string interning so the
        # model does not mistake previously completed criteria for new work.
        criterion_tasks = {
            c["criterion_id"]: t["task_id"]
            for t in state["tasks"]
            for c in t.get("criteria", [])
        }
        payload["current_work_summary"] = {
            "verified_criterion_ids": [
                r["criterion_id"]
                for r in payload["requirement_coverage"]["requirements"]
                if r["status"] == "resolved" and not r["gaps"]
            ],
            "remaining": [
                {
                    "criterion_id": r["criterion_id"],
                    "requirement_id": r["requirement_id"],
                    "task_id": criterion_tasks.get(r["criterion_id"]),
                    "question": r["text"],
                    "status": r["status"],
                }
                for r in payload["requirement_coverage"]["requirements"]
                if r["status"] != "resolved" or r["gaps"]
            ],
            "read_originals": [
                {
                    "evidence_id": row["evidence_id"],
                    "source_id": row.get("source", {}).get("source_id"),
                    "title": row.get("source", {}).get("title"),
                    "availability": row.get("availability"),
                    "freshness": row.get("freshness"),
                    "preview": row.get("snapshot", {}).get("text", "")[:PREVIEW_CHARACTERS],
                    "preview_only": len(row.get("snapshot", {}).get("text", ""))
                    > PREVIEW_CHARACTERS,
                }
                for row in state.get("evidence", [])
            ],
        }
    # Build last: interning packet/tasks may add canonical objects.
    binding = state.get("context_snapshot", {}).get("code_workspace_binding") or {}
    if binding.get("memory_projection") in {"project-working-memory/1", "project-working-memory/2"}:
        payload["projection_notes"]["working_memory"] = binding["memory_projection"]
        if compact_originals:
            payload["projection_notes"]["source_text"] = (
                "Quote references identify full current evidence retained "
                "by evidence_id/hash/offsets. "
                "B receives full originals; no verdict, scope, gap or counterevidence is omitted. "
                "Raw B responses remain in the operation ledger/checkpoint, not repeated here."
            )
        # Use the same reversible record references as current observations. A
        # raw duplicate check packet can otherwise consume the entire budget.
        payload["observation_history"] = [
            project({key: value for key, value in row.items()
                     if key not in {"records", "packet", "candidates", "claim_specs"}})
            for row in state.get("observations", [])
        ]
    payload["canonical_objects"] = {"claim_specs": specs, "records": records, "checks": checks}
    from .progress_memory import frozen_progress, frozen_recall

    selected = frozen_progress(state.get("context_snapshot", {}))
    if selected is not None:
        payload["context_version"] = "agent-decision-context/3"
        payload["prior_progress"] = selected[0]
    recalled = frozen_recall(state.get("context_snapshot", {}))
    if recalled is not None and recalled[0]["records"]:
        payload["context_version"] = "agent-decision-context/4"
        payload["recalled_progress"] = recalled[0]
    conversation = state.get("context_snapshot", {}).get("conversation_context")
    if conversation is not None:
        from .conversation_context import checked_conversation
        payload["conversation_context"] = checked_conversation(conversation)
    from .personal_memory import frozen_personal

    personal = frozen_personal(state.get("context_snapshot", {}))
    if personal is not None:
        payload["personal_memory"] = personal[0]
    if getattr(budget, "project_engineering", False) is True:
        from . import project_completion_budget as completion
        from . import project_research_frontier as frontier
        from . import project_workspace_navigation as workspace_navigation
        budget_view = completion.view(state)
        if budget_view is not None:
            payload["project_completion_budget"] = budget_view
        frontier_view = frontier.view(state)
        if frontier_view is not None:
            payload["project_research_frontier"] = frontier_view
        workspace_view = workspace_navigation.view(state)
        if workspace_view is not None:
            payload["project_workspace_navigation"] = workspace_view
    return payload
