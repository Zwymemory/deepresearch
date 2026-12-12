"""Versioned project navigation from settled workspace receipts and native Evidence."""

from __future__ import annotations

import hashlib
import json
import re

from . import project_auto_evidence as auto
from . import project_context_archive as archive
from .agent_budget import canonical
from .agent_json import decode_json
from .graph import WorkflowExecutionError
from .project_research_frontier import _merge, _missing

POLICY = "project-workspace-navigation/1"
STATE_FIELD = "project_workspace_navigation"
PROFILE = "project-workspace/1"
MAX_BYTES = 8192
MAX_FILES = 8
MAX_INTERVALS = 12
MAX_PAGE_REFS = 16
_OPERATIONS = {
    "open",
    "status",
    "list",
    "search",
    "read",
    "diff",
    "patch",
    "start_test",
    "poll_test",
    "cancel_test",
    "read_log",
    "history",
}
_WORKSPACE_ERRORS = {
    "PROJECT_REGISTRATION_CHANGED",
    "PROJECT_RUN_WORKSPACE_NOT_BOUND",
    "PROJECT_SCOPE_DENIED",
    "PROJECT_SNAPSHOT_INCOMPLETE",
    "PROJECT_SNAPSHOT_TAMPERED",
    "PROJECT_WORKSPACE_DENIED",
    "PROJECT_ARTIFACT_CHANGED",
    "PROJECT_ARTIFACT_OWNER_MISMATCH",
}
_HASH = re.compile(r"[0-9a-f]{64}")
_CALL = re.compile(r"tool-[0-9a-f]{32}")
_SOURCE = re.compile(r"verification:verify-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def enabled(state):
    return auto.enabled(state) and _binding(state).get("navigation_policy") == POLICY


def _binding(state):
    return state["context_snapshot"]["code_workspace_binding"]


def _identity(state):
    binding = _binding(state)
    return {
        "policy": POLICY,
        "run_id": state["run_id"],
        "workspace": binding["workspace_id"],
        "registration_sha256": binding["registration_sha256"],
    }


def _checkpoint(state):
    stored = state.get(STATE_FIELD, {})
    if isinstance(stored, dict) and all(stored.get(k) == v for k, v in _identity(state).items()):
        return stored
    return {}


def _object(text, limit):
    if not isinstance(text, str):
        return None
    try:
        value = decode_json(text.encode(), limit)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _receipt(candidate, workspace):
    text = candidate.get("content")
    value = _object(text, 24000)
    source, origin = candidate.get("source_id"), candidate.get("origin")
    parent = candidate.get("parent_call_id")
    if (
        value is None
        or not isinstance(source, str)
        or not _SOURCE.fullmatch(source)
        or not isinstance(parent, str)
        or not _CALL.fullmatch(parent)
        or origin != {"tool": "run_verification", "receipt_call_id": parent, "source_id": source}
        or candidate.get("source_uri") != source
        or value.get("schema_version") != "verification-receipt/1"
        or value.get("profile") != PROFILE
        or value.get("workspace") != workspace
        or source != "verification:" + str(value.get("artifact_id"))
        or not isinstance(value.get("operation"), str)
        or value["operation"] not in _OPERATIONS
        or any(
            not isinstance(value.get(k), str) or not _HASH.fullmatch(value[k])
            for k in ("workspace_revision", "base_snapshot_sha256")
        )
    ):
        return None, None
    return value, hashlib.sha256(text.encode()).hexdigest()


def _requested_window(request, value):
    start, end = request.get("start", 1), request.get("end", 20)
    first, last, total = (value.get(k) for k in ("start", "end", "total_lines"))
    if (
        value.get("state") != "OBSERVED"
        or value.get("test_executed") is not False
        or not isinstance(request.get("path"), str)
        or request["path"] != value.get("path")
        or any(type(n) is not int for n in (start, end, first, last, total))
        or not (1 <= start <= end <= 100000 and 1 <= first <= start <= last <= total)
    ):
        return None
    return [start, min(end, total)]


def record(state, task, call_id, decision, result, candidates):
    """Capture in act after the ordinary TOOL gateway returns a settled result."""
    if (
        not enabled(state)
        or decision.action != "search"
        or decision.tool != "run_verification"
        or not isinstance(call_id, str)
        or not _CALL.fullmatch(call_id)
        or result.get("call_id") != call_id
        or task.get("status") == "cancelled"
    ):
        return {}
    identity = _identity(state)
    workspace = identity["workspace"]
    request = _object(decision.query, 4096)
    if (
        not request
        or request.get("profile") != PROFILE
        or request.get("workspace") != workspace
        or not isinstance(request.get("operation"), str)
        or request["operation"] not in _OPERATIONS
    ):
        return {}
    operation, error = request["operation"], result.get("error_code")
    if error:
        if error == "PROJECT_OPEN_FIRST":
            return {STATE_FIELD: {**identity, "open_state": "open_required"}}
        if error in _WORKSPACE_ERRORS or operation == "patch":
            return {STATE_FIELD: {**identity, "open_state": "workspace_state_unavailable"}}
        return {}
    if len(candidates) != 1 or len(result.get("evidence", [])) != 1:
        return {}
    candidate, item = candidates[0], result["evidence"][0]
    if candidate.get("parent_call_id") != call_id or any(
        candidate.get(k) != item.get(k) for k in ("source_id", "source_uri", "content")
    ):
        return {}
    value, digest = _receipt(candidate, workspace)
    if not value or value["operation"] != operation or operation == "history":
        return {}
    window = _requested_window(request, value) if operation == "read" else None
    if operation == "read" and window is None:
        return {}
    if operation in {"open", "status"} and (
        value.get("state") != "OBSERVED" or value.get("test_executed") is not False
    ):
        return {}
    revision = {k: value[k] for k in ("workspace_revision", "base_snapshot_sha256")}
    old = _checkpoint(state)
    read_sources = (
        dict(old.get("read_sources", {}))
        if all(old.get(k) == v for k, v in revision.items())
        else {}
    )
    source = candidate["source_id"]
    if window is not None:
        previous = read_sources.get(source, {})
        if previous.get("receipt_sha256") != digest:
            previous = {}
        read_sources[source] = {
            "receipt_sha256": digest,
            "requested_ranges": _merge([*previous.get("requested_ranges", []), window]),
        }
    return {
        STATE_FIELD: {
            **identity,
            **revision,
            "open_state": "opened_at_last_receipt",
            "receipt_source_id": source,
            "receipt_sha256": digest,
            "read_sources": read_sources,
        }
    }


def _native_evidence(state, descriptor, records, tasks):
    if descriptor["status"] != "COMPLETED":
        return None
    task = tasks.get(descriptor["task_id"])
    evidence_ids = descriptor.get("evidence_ids")
    if (
        task is None
        or not isinstance(evidence_ids, list)
        or len(evidence_ids) != 1
        or not isinstance(evidence_ids[0], str)
        or not evidence_ids[0]
    ):
        return None
    evidence = records.get(evidence_ids[0])
    if evidence is None:
        return None
    try:
        auto.verified_records(state, task, descriptor, {"records": [evidence]})
    except WorkflowExecutionError:
        return None
    return evidence_ids[0]


def _files(state, checkpoint, candidates):
    groups = {}
    records = {row["evidence_id"]: row for row in state.get("evidence", [])}
    tasks = {row["task_id"]: row for row in state.get("tasks", [])}
    with_archive = archive.working_set_enabled(state)
    for source, read in checkpoint.get("read_sources", {}).items():
        candidate = candidates.get(source)
        if candidate is None or auto.FIELD not in candidate:
            continue
        try:
            descriptor = auto.descriptor(state, candidate)
        except WorkflowExecutionError:
            continue
        if descriptor["receipt_sha256"] != read.get("receipt_sha256"):
            continue
        value = json.loads(candidate["content"])  # The exact bytes passed auto.descriptor.
        if any(
            value[k] != checkpoint[k]
            for k in (
                "workspace_revision",
                "base_snapshot_sha256",
            )
        ):
            continue
        path, digest = value["path"], value["file_sha256"]
        group = groups.setdefault(
            path,
            {
                "path": path,
                "file_sha256": digest,
                "total_lines": value["total_lines"],
                "requested_ranges": [],
                "pages": [],
            },
        )
        if group["file_sha256"] != digest or group["total_lines"] != value["total_lines"]:
            return []  # A single trusted revision has exactly one file version per path.
        page = {"lines": [value["start"], value["end"]]}
        evidence_id = _native_evidence(state, descriptor, records, tasks)
        if evidence_id is not None:
            page.update(evidence_id=evidence_id, task_id=descriptor["task_id"])
        else:
            status = descriptor["status"]
            page.update(
                source_id=source, registration="UNAVAILABLE" if status == "COMPLETED" else status
            )
        if with_archive and evidence_id is not None:
            # The existing catalog derives this exact content locator from the same raw receipt.
            page["archive_code_source_id"] = archive._content_source_id(
                descriptor["receipt_sha256"]
            )
            page["archive_codepoints"] = len(value["content"])
        group["pages"].append(page)
        group["requested_ranges"].extend(read["requested_ranges"])
    return list(groups.values())


def _file_view(group):
    pages = group["pages"]
    read = _merge([page["lines"] for page in pages])
    unread = _missing([[1, group["total_lines"]]], read)
    requested_unread = _missing(group["requested_ranges"], read)
    result = {k: group[k] for k in ("path", "file_sha256", "total_lines")}
    for key, ranges in (
        ("read_ranges", read),
        ("unread_ranges", unread),
        ("requested_unread_ranges", requested_unread),
    ):
        result[key] = ranges[:MAX_INTERVALS]
        if len(ranges) > MAX_INTERVALS:
            result["omitted_" + key] = len(ranges) - MAX_INTERVALS
    result.update(pages=[], omitted_pages=len(pages))
    if requested_unread:
        start, end = requested_unread[0]
        result["next_requested_read"] = {
            "action": "project_operation",
            "project_operation": {
                "operation": "read",
                "path": group["path"],
                "start": start,
                "end": min(end, start + 59),
            },
        }
    return result


def _pack_files(result, groups):
    # Keep coverage across distinct files before spending the envelope on page IDs.
    recent = list(reversed(groups[-MAX_FILES:]))
    files = result["files"]
    for group in recent:
        files.append(_file_view(group))
        result["omitted_files"] -= 1
    while files and len(canonical(result).encode()) > MAX_BYTES:
        files.pop()
        result["omitted_files"] += 1
    for depth in range(1, MAX_PAGE_REFS + 1):
        for file, group in zip(files, recent, strict=False):
            if depth <= len(group["pages"]):
                file["pages"].insert(0, group["pages"][-depth])
                file["omitted_pages"] -= 1
                if len(canonical(result).encode()) > MAX_BYTES:
                    file["pages"].pop(0)
                    file["omitted_pages"] += 1


def view(state):
    """Bounded checkpoint view. It has no authority to execute, read or CHECK."""
    if not enabled(state):
        return None
    checkpoint = _checkpoint(state)
    candidates = {row["source_id"]: row for row in state.get("candidates", [])}
    anchor = candidates.get(checkpoint.get("receipt_source_id"), {})
    receipt, digest = _receipt(anchor, _binding(state)["workspace_id"])
    status = checkpoint.get("open_state", "open_required")
    current = (
        status == "opened_at_last_receipt"
        and receipt is not None
        and digest == checkpoint.get("receipt_sha256")
        and all(
            receipt[k] == checkpoint.get(k)
            for k in (
                "workspace_revision",
                "base_snapshot_sha256",
            )
        )
    )
    if status == "opened_at_last_receipt" and not current:
        status = "workspace_state_unavailable"
    groups = _files(state, checkpoint, candidates) if current else []
    selectable = sum("evidence_id" in page for group in groups for page in group["pages"])
    check_requested = "check_claims" in state.get("requested_scopes", [])
    result = {
        "policy": POLICY,
        "trusted_as_evidence": False,
        "workspace": _binding(state)["workspace_id"],
        "open_state": status,
        "authorization": "Original grant, source and lease gates apply on each action.",
        "line_ranges": "1-based inclusive lines; archive offsets are 0-based half-open codepoints.",
        "files": [],
        "omitted_files": len(groups),
        "check_claims": {
            "scope_requested": check_requested,
            "current_code_available_for_selection": check_requested and selectable > 0,
            "registered_current_code_pages": selectable,
            "instruction": "Choose check_claims for an unresolved criterion once the current "
            "originals support its exact scope. Select relevant evidence_ids and retain all "
            "required prior and contrary material. Native CHECK determines support.",
        },
    }
    if current:
        result.update(
            {
                k: checkpoint[k]
                for k in (
                    "workspace_revision",
                    "base_snapshot_sha256",
                    "receipt_source_id",
                )
            }
        )
        result["next_step"] = (
            "The workspace was opened for the observed revision. Reserve open for explicit "
            "native recovery. Reuse registered pages from current_original_pages by path/range or "
            "evidence_id. For hidden relevant text, use the existing frozen archive read "
            "template with archive_code_source_id. Use requested_unread_ranges for outstanding "
            "requested lines; request additional lines for a concrete unresolved requirement."
        )
    elif status == "open_required":
        result["next_step"] = "Choose project_operation open before accessing this workspace."
    else:
        result["next_step"] = "Use the native error and current authorization to diagnose access."
    _pack_files(result, groups)
    return result
