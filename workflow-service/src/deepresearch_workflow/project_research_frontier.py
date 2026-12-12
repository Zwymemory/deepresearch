"""Bounded completion of requested file windows, plus source-typed navigation.

The checkpoint owns jobs; model/source text never grants an operation. A job
only finishes the unread part of an earlier explicit read, at most two pages.
Semantic relevance, claims, CHECK and publication keep their existing gates.
"""

from __future__ import annotations

import copy
import hashlib
import json

from . import project_auto_evidence as auto
from . import project_completion_budget as completion
from .agent_budget import canonical
from .graph import WorkflowExecutionError

POLICY = "project-research-frontier/1"
MAX_CONTINUATIONS = 2
INVALID = "PROJECT_FRONTIER_INVALID"
CHANGED = "PROJECT_FRONTIER_SOURCE_CHANGED"
NO_ADVANCE = "PROJECT_FRONTIER_NO_ADVANCE"


def enabled(state):
    return completion.project_binding(state).get(
        "research_frontier_policy"
    ) == POLICY and auto.enabled(state)


def _sha(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def _jobs(state):
    return completion.container(state).get("continuations", [])


def _save(state, jobs, selected=None):
    saved = completion.container(state)
    saved["continuations"] = jobs
    saved.pop("selected_continuation", None)
    if selected:
        saved["selected_continuation"] = selected
    return {completion.STATE_FIELD: saved}


def _receipt(state, source_id):
    value = auto.for_source(state, source_id)
    if not value:
        return None, None
    candidate = next(row for row in state["candidates"] if row["source_id"] == source_id)
    return value, json.loads(candidate["content"])


def _merge(ranges):
    merged = []
    for first, last in sorted(ranges):
        if merged and first <= merged[-1][1] + 1:
            merged[-1][1] = max(last, merged[-1][1])
        else:
            merged.append([first, last])
    return merged


def _missing(wanted, returned):
    missing = []
    for first, last in _merge(wanted):
        cursor = first
        for lo, hi in _merge(returned):
            if hi < cursor:
                continue
            if lo > last:
                break
            if lo > cursor:
                missing.append([cursor, min(last, lo - 1)])
            cursor = max(cursor, hi + 1)
        if cursor <= last:
            missing.append([cursor, last])
    return missing


def _known_ranges(state, job):
    ranges = []
    for candidate in state.get("candidates", []):
        value, receipt = _receipt(state, candidate["source_id"])
        if value and all(
            receipt.get(key) == job[key] for key in ("path", "workspace_revision", "file_sha256")
        ):
            ranges.append([receipt["start"], receipt["end"]])
    return _merge(ranges)


def _request(job, start=None, end=None):
    start = job["next_start"] if start is None else start
    return canonical(
        {
            "profile": "project-workspace/1",
            "workspace": job["workspace"],
            "operation": "read",
            "path": job["path"],
            "start": start,
            "end": min(
                start + 59,
                job["requested_end"],
                job["total_lines"],
                job["requested_end"] if end is None else end,
            ),
        }
    )


def _selection(job, start, end):
    query = _request(job, start, end)
    identity = {
        "policy": POLICY,
        "job_id": job["job_id"],
        "query": query,
        "continuation_count": job["continuation_count"],
    }
    return {
        "job_id": job["job_id"],
        "task_id": job["task_id"],
        "query": query,
        "child_call_id": "tool-" + _sha(identity)[:32],
    }


def pending(state):
    if not enabled(state):
        return None
    for job in _jobs(state):
        if job.get("status") != "PENDING" or job["continuation_count"] >= MAX_CONTINUATIONS:
            continue
        task = next(
            (
                row
                for row in state.get("tasks", [])
                if row["task_id"] == job["task_id"] and row.get("status") != "cancelled"
            ),
            None,
        )
        value, receipt = _receipt(state, job["last_source_id"])
        if (
            task is None
            or value is None
            or value["status"] != "COMPLETED"
            or value["task_id"] != job["task_id"]
            or value["parent_call_id"] != job["last_parent_call_id"]
            or receipt["workspace_revision"] != job["workspace_revision"]
            or receipt["file_sha256"] != job["file_sha256"]
            or receipt["end"] != job["actual_end"]
        ):
            continue
        records = [
            row
            for row in state.get("evidence", [])
            if row.get("evidence_id") in value.get("evidence_ids", [])
        ]
        auto.verified_records(state, task, value, {"records": records})
        gaps = _missing(
            [[job["requested_start"], min(job["requested_end"], job["total_lines"])]],
            _known_ranges(state, job),
        )
        if gaps:
            return _selection(job, *gaps[0])
    return None


def select(state, value):
    """Returned by decide and checkpointed before the ordinary search act node."""
    if pending(state) != value:
        raise WorkflowExecutionError("Read continuation changed", error_code=INVALID)
    return _save(state, copy.deepcopy(_jobs(state)), value)


def selected(state, decision):
    if not enabled(state):
        return None
    value = completion.container(state).get("selected_continuation")
    if not value:
        return None
    if (
        value != pending(state)
        or decision.action != "search"
        or decision.tool != "run_verification"
        or decision.query != value["query"]
        or decision.task_id != value["task_id"]
    ):
        raise WorkflowExecutionError("Read continuation changed", error_code=INVALID)
    return value


async def authorize(runtime, state, value):
    job = next(row for row in _jobs(state) if row["job_id"] == value["job_id"])
    parent, _ = _receipt(state, job["last_source_id"])
    # Reauthorization precedes even a settled mechanical child replay.
    await auto.verify_parent(runtime, state, parent)


def failed(state, value, error_code):
    jobs = copy.deepcopy(_jobs(state))
    job = next(row for row in jobs if row["job_id"] == value["job_id"])
    job.update(status="FAILED", error_code=error_code)
    return _save(state, jobs)


def result_error(state, value, result, candidates):
    if value is None:
        return None
    if result.get("error_code"):
        return result["error_code"]
    if result.get("call_id") != value["child_call_id"] or len(candidates) != 1:
        return INVALID
    try:
        receipt = json.loads(candidates[0]["content"])
        job = next(row for row in _jobs(state) if row["job_id"] == value["job_id"])
        query = json.loads(value["query"])
        if (
            receipt.get("schema_version") != "verification-receipt/1"
            or receipt.get("profile") != "project-workspace/1"
            or receipt.get("operation") != "read"
            or receipt.get("state") != "OBSERVED"
            or receipt.get("test_executed") is not False
        ):
            return INVALID
        if any(
            receipt.get(key) != job[key]
            for key in ("workspace", "path", "workspace_revision", "file_sha256", "total_lines")
        ):
            return CHANGED
        first, last = receipt.get("start"), receipt.get("end")
        if (
            type(first) is not int
            or type(last) is not int
            or not first <= query["start"] <= last
            or last > query["end"]
            or last <= job["actual_end"]
        ):
            return NO_ADVANCE
        if receipt.get("requested_end") != query["end"]:
            return INVALID
        if (
            last < min(job["requested_end"], job["total_lines"])
            and receipt.get("next_start") != last + 1
        ):
            return INVALID
    except (KeyError, TypeError, ValueError, StopIteration):
        return INVALID
    return None


def record(
    state, task, call_id, decision, result, candidates, *, selected_value=None, error_code=None
):
    """Run after normal auto queue validation; never creates an Evidence record."""
    if not enabled(state) or decision.tool != "run_verification":
        return {}
    if selected_value and error_code:
        return failed(state, selected_value, error_code)
    if result.get("error_code") or len(candidates) != 1:
        return {}
    candidate = candidates[0]
    try:
        value, receipt = _receipt(state, candidate["source_id"])
        request = json.loads(decision.query)
        if value is None or request.get("operation") != "read":
            return failed(state, selected_value, INVALID) if selected_value else {}
        jobs = copy.deepcopy(_jobs(state))
        if selected_value:
            job = next(row for row in jobs if row["job_id"] == selected_value["job_id"])
            job["continuation_count"] += 1
            job.update(
                last_source_id=value["source_id"],
                last_parent_call_id=value["parent_call_id"],
                actual_end=receipt["end"],
                next_start=receipt.get("next_start"),
            )
            job["status"] = (
                "COMPLETE"
                if receipt["end"] >= min(job["requested_end"], job["total_lines"])
                else "LIMIT"
                if job["continuation_count"] >= MAX_CONTINUATIONS
                else "PENDING"
            )
            return _save(state, jobs)
        start, end = request.get("start", 1), request.get("end", 20)
        if (
            value["parent_call_id"] != call_id
            or result.get("call_id") != call_id
            or any(row["root_source_id"] == value["source_id"] for row in jobs)
            or any(type(v) is not int for v in (start, end))
            or receipt.get("requested_end") != end
            or receipt.get("next_start") != receipt["end"] + 1
            or not receipt["end"] < min(end, receipt["total_lines"])
        ):
            return {}
        job = {
            "policy": POLICY,
            "run_id": state["run_id"],
            "task_id": task["task_id"],
            "root_source_id": value["source_id"],
            "root_parent_call_id": call_id,
            "root_receipt_sha256": value["receipt_sha256"],
            "requested_start": start,
            "requested_end": end,
            "continuation_count": 0,
            "status": "PENDING",
            "last_source_id": value["source_id"],
            "last_parent_call_id": call_id,
            **{
                key: receipt[key]
                for key in (
                    "workspace",
                    "path",
                    "workspace_revision",
                    "file_sha256",
                    "total_lines",
                    "next_start",
                )
            },
            "actual_end": receipt["end"],
        }
        job["job_id"] = "frontier-" + _sha(job)[:32]
        return _save(state, [*jobs, job])
    except (KeyError, TypeError, ValueError, StopIteration):
        return failed(state, selected_value, INVALID) if selected_value else {}


def view(state):
    if not enabled(state):
        return None
    from . import project_context_archive as archive

    sources = archive.catalog(state)
    requirements = {
        row["requirement_id"]: row
        for row in state.get("original_requirements", {}).get("requirements", [])
    }
    bindings = {
        row["criterion_id"]: row["requirement_id"] for row in state.get("requirement_bindings", [])
    }
    obligations = []
    for task in state.get("tasks", []):
        for criterion in task.get("criteria", []):
            identity = bindings.get(criterion["criterion_id"])
            requirement = requirements.get(identity, {})
            obligations.append(
                {
                    "task_id": task["task_id"],
                    "requirement_id": identity,
                    "criterion_id": criterion["criterion_id"],
                    "native_status": criterion.get("status", "uncovered"),
                    "claim_frozen": bool(
                        criterion.get("expected_claim") or criterion.get("investigation_id")
                    ),
                    "scope_ref": {"requirement_id": identity, "field": "applicability"},
                    "condition_count": len(
                        requirement.get("applicability", {}).get("conditions", [])
                    ),
                    "gap_count": len(criterion.get("gaps", [])),
                    "proof_status": (
                        "Native status only; source facts/inferences/"
                        "test assertions/execution are distinct"
                    ),
                }
            )
    groups = {}
    for candidate in state.get("candidates", []):
        value, receipt = _receipt(state, candidate["source_id"])
        if value is None:
            continue
        key = (receipt["path"], receipt["workspace_revision"], receipt["file_sha256"])
        group = groups.setdefault(
            key,
            {
                "path": key[0],
                "workspace_revision": key[1],
                "file_sha256": key[2],
                "actual_returned_ranges": [],
                "requested_ranges": [],
                "native_evidence_ids": [],
                "total_lines": receipt["total_lines"],
            },
        )
        line_range = [receipt["start"], receipt["end"]]
        if line_range not in group["actual_returned_ranges"]:
            group["actual_returned_ranges"].append(line_range)
        requested = json.loads(value["query"])
        group["requested_ranges"].append(
            [requested.get("start", 1), min(requested.get("end", 20), receipt["total_lines"])]
        )
        if value["status"] == "COMPLETED":
            group["native_evidence_ids"] = list(
                dict.fromkeys([*group["native_evidence_ids"], *value.get("evidence_ids", [])])
            )
        access = archive.original_access(value["receipt_sha256"], sources)
        group.update(
            last_source_id=value["source_id"],
            native_registration=value["status"],
            returned_original_access=access,
            source_type=(
                "owned_file_content; raw receipt and record-index JSON are different sources"
            ),
        )
    for group in groups.values():
        group["actual_returned_ranges"] = _merge(group["actual_returned_ranges"])
        group["requested_ranges"] = _merge(group["requested_ranges"])
        missing = _missing(group["requested_ranges"], group["actual_returned_ranges"])
        group["unreturned_requested_ranges"] = missing
        unread_file = _missing([[1, group["total_lines"]]], group["actual_returned_ranges"])
        group["unrequested_or_unreturned_file_ranges"] = unread_file
        group["actual_end"] = max(row[1] for row in group["actual_returned_ranges"])
        group["next_start"] = (missing or unread_file or [[None]])[0][0]
        group["next_start_was_requested"] = bool(missing)
        group["requested_range_fulfilled"] = not missing
        group["semantic_relevance"] = (
            "Unassessed; fulfilled requested ranges are not claim coverage"
        )
        if missing:
            first, last = missing[0]
            group["next_unreturned_action"] = {
                "action": "project_operation",
                "project_operation": {
                    "operation": "read",
                    "path": group["path"],
                    "start": first,
                    "end": min(last, first + 59),
                },
            }
    jobs = [
        {
            key: copy.deepcopy(job.get(key))
            for key in (
                "job_id",
                "task_id",
                "path",
                "requested_start",
                "requested_end",
                "actual_end",
                "next_start",
                "total_lines",
                "continuation_count",
                "status",
                "error_code",
            )
        }
        for job in _jobs(state)
    ]
    for job, stored in zip(jobs, _jobs(state), strict=True):
        missing = _missing(
            [[job["requested_start"], min(job["requested_end"], job["total_lines"])]],
            _known_ranges(state, stored),
        )
        job["remaining_requested_ranges"] = missing
        parent, _ = _receipt(state, stored["last_source_id"])
        if parent and parent["status"] == "FAILED":
            job.update(status="FAILED", error_code=parent.get("errorCode") or auto.INVALID)
    native_executions = []
    for evidence in state.get("evidence", []):
        try:
            row = json.loads(evidence.get("snapshot", {}).get("text", ""))
        except (ValueError, TypeError):
            continue
        scope = state.get("context_snapshot", {}).get("agent_scope", {})
        if (
            type(row) is dict
            and row.get("profile") == "project-workspace/1"
            and row.get("workspace") == completion.project_binding(state).get("workspace_id")
            and row.get("operation") == "poll_test"
            and row.get("state") == "COMPLETED"
            and row.get("test_executed") is True
            and evidence.get("record_type") == "Evidence"
            and evidence.get("run_id") == state["run_id"]
            and evidence.get("source", {}).get("kind") == "controlled_test"
            and all(
                scope.get(key) and evidence.get(key) == scope[key]
                for key in ("tenant_id", "owner_id", "project_id")
            )
            and evidence.get("availability") == "available"
            and evidence.get("freshness") == "fresh"
            and hashlib.sha256(evidence["snapshot"]["text"].encode()).hexdigest()
            == evidence["snapshot"].get("sha256")
        ):
            native_executions.append(
                {
                    "evidence_id": evidence["evidence_id"],
                    **{
                        key: row.get(key)
                        for key in (
                            "test_profile",
                            "tested_revision",
                            "tests",
                            "failures",
                            "errors",
                            "skipped",
                            "passed",
                            "test_executed",
                            "applies_to_current_workspace",
                        )
                    },
                    "covers_obligation": False,
                    "basis": (
                        "Execution receipt; not proof of every mechanism "
                        "or exact hypothetical input"
                    ),
                }
            )
    protected_checks = []
    for identity, investigation in state.get("investigations", {}).items():
        packet = investigation.get("packet", {})
        contrary = sorted(
            {
                link["evidence_id"]
                for row in packet.get("records", [])
                for link in row.get("evidence_links", [])
                if link.get("relation") == "refutes" and link.get("evidence_id")
            }
        )
        protected_checks.append(
            {
                "investigation_key": identity,
                "investigation_id": packet.get("investigation_id"),
                "required_evidence_ids": copy.deepcopy(packet.get("required_evidence_ids", [])),
                "refuting_evidence_ids": contrary,
                "gap_count": len(packet.get("gaps", [])),
                "full_context_ref": {"investigation_key": identity, "field": "packet"},
                "scope_rule": "Frozen claims and all prior/contrary material stay mandatory",
            }
        )
    return {
        "policy": POLICY,
        "trusted_as_evidence": False,
        "obligations": obligations[:8],
        "omitted_obligations": max(0, len(obligations) - 8),
        "file_materials": list(groups.values())[-8:],
        "omitted_file_versions": max(0, len(groups) - 8),
        "requested_window_jobs": jobs[-8:],
        "omitted_jobs": max(0, len(jobs) - 8),
        "execution_facts": native_executions[-4:],
        "omitted_execution_facts": max(0, len(native_executions) - 4),
        "protected_checks": protected_checks[:8],
        "omitted_protected_checks": max(0, len(protected_checks) - 8),
        "next_action_contract": (
            "File names/registration do not prove relevant ranges read or claims checked. "
            "actual_returned_ranges are observed; next_start_was_requested distinguishes "
            "an outstanding request from unrequested file lines. returned_original_access "
            "restores already returned CODE content. Archive record indexes contain no code. "
            "A literal miss in an index is not absence from source. After two continuation "
            "pages decide whether remaining lines are relevant; never blindly read entire files. "
            "Choose normal check_claims for a supported unresolved criterion with its exact "
            "IDs and relevant originals; keep other criteria uncovered. Preserve ALL original "
            "conditions, unknowns, native gaps and counterevidence in full canonical context. "
            "Separate direct facts, conditional control-flow inferences, test assertions "
            "(including helpers), and current execution receipts. An inferred case is not "
            "an executed test; same outward result does not prove same cause. "
            "These navigation rows grant no support, permission, relevance or task completion."
        ),
    }
