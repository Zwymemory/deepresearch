"""Checkpointed native registration of a newly returned, owned project file read.

Descriptors are internal checkpoint data, never model-supplied authority. The
live ledger and B independently authorize the exact immutable parent receipt.
Only B creates Evidence; this module checks and returns its records unchanged.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re

from .agent_budget import canonical
from .graph import WorkflowExecutionError

POLICY = "project-read-evidence/1"
FIELD = "project_read_evidence"
INVALID = "PROJECT_READ_EVIDENCE_INVALID"
DENIED = "PROJECT_READ_AUTHORIZATION_DENIED"
_HASH = re.compile(r"[0-9a-f]{64}")
_CALL = re.compile(r"tool-[0-9a-f]{32}")
_ARTIFACT = re.compile(r"verify-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _error(code=INVALID):
    return WorkflowExecutionError("Project original registration rejected", error_code=code)


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _object(text):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate field")
            result[key] = value
        return result

    try:
        value = json.loads(text, object_pairs_hook=unique)
    except (ValueError, TypeError):
        raise _error() from None
    if type(value) is not dict:
        raise _error()
    return value


def enabled(state):
    binding = state.get("context_snapshot", {}).get("code_workspace_binding", {}) or {}
    return (
        binding.get("auto_evidence_policy") == POLICY
        and binding.get("schema_version") == "code-workspace-binding/1"
        and binding.get("operation_contract") == "project-operation/1"
        and binding.get("permission_mode") in {"inspect", "repair"}
        and type(binding.get("workspace_id")) is str
        and bool(binding["workspace_id"])
        and type(binding.get("registration_sha256")) is str
        and _HASH.fullmatch(binding["registration_sha256"]) is not None
        and state.get("instruction_policy") == "agent-obligation-instruction/4"
        and state.get("context_snapshot", {}).get("memory_reliability_policy")
        == "memory-reliability/10"
        and {"run_verification", "read_source"} <= set(state.get("requested_scopes", []))
    )


def _base(state, task_id, parent, candidate, query):
    if not enabled(state) or type(parent) is not str or not _CALL.fullmatch(parent):
        raise _error()
    task = next((row for row in state.get("tasks", []) if row.get("task_id") == task_id), None)
    if not task or task.get("status") == "cancelled":
        raise _error(DENIED)
    binding = state["context_snapshot"]["code_workspace_binding"]
    receipt, request = _object(candidate.get("content")), _object(query)
    artifact, source = receipt.get("artifact_id"), candidate.get("source_id")
    origin = candidate.get("origin", {})
    if (
        receipt.get("schema_version") != "verification-receipt/1"
        or receipt.get("profile") != "project-workspace/1"
        or receipt.get("operation") != "read"
        or receipt.get("state") != "OBSERVED"
        or receipt.get("test_executed") is not False
        or receipt.get("workspace") != binding["workspace_id"]
        or type(artifact) is not str
        or not _ARTIFACT.fullmatch(artifact)
        or source != "verification:" + artifact
        or candidate.get("source_uri") != source
        or candidate.get("parent_call_id") != parent
        or origin.get("tool") != "run_verification"
        or origin.get("receipt_call_id") != parent
        or origin.get("source_id") != source
        or any(
            type(receipt.get(key)) is not str or not _HASH.fullmatch(receipt[key])
            for key in ("workspace_revision", "file_sha256", "base_snapshot_sha256")
        )
    ):
        raise _error()
    path = receipt.get("path")
    if (
        type(path) is not str
        or not path
        or path.startswith("/")
        or "\\" in path
        or any(part in {"", ".", ".."} for part in path.split("/"))
    ):
        raise _error()
    if (
        set(request) - {"profile", "workspace", "operation", "path", "start", "end"}
        or request.get("profile") != "project-workspace/1"
        or request.get("operation") != "read"
        or request.get("workspace") != binding["workspace_id"]
        or request.get("path") != path
    ):
        raise _error()
    start, end = request.get("start", 1), request.get("end", 20)
    first, last, total = receipt.get("start"), receipt.get("end"), receipt.get("total_lines")
    if (
        any(type(value) is not int for value in (start, end, first, last, total))
        or not 1 <= start <= end <= 100000
        or not 1 <= first <= start <= last <= total
    ):
        # A cached parent may contain a larger range. A new bounded read may
        # legitimately return fewer lines than requested because of its text cap.
        raise _error()
    content = receipt.get("content")
    if type(content) is not str or not content or len(content) > 3000:
        raise _error()
    lines = content.split("\n")
    if len(lines) != last - first + 1 or any(
        not line.startswith(str(number) + ": ") for number, line in enumerate(lines, first)
    ):
        raise _error()
    value = {
        "policy": POLICY,
        "run_id": state["run_id"],
        "task_id": task_id,
        "parent_call_id": parent,
        "source_id": source,
        "receipt_sha256": _sha(candidate["content"]),
        "query": query,
        "registration_sha256": binding["registration_sha256"],
        "workspace_revision": receipt["workspace_revision"],
        "file_sha256": receipt["file_sha256"],
    }
    # Neither lease/attempt/decision step nor a later cached read can change this
    # child identity. It is checkpointed before the first native call.
    identity = {key: value[key] for key in value if key != "query"}
    value["child_call_id"] = "tool-" + _sha(canonical(identity))[:32]
    return value


def descriptor(state, candidate):
    stored = candidate.get(FIELD)
    if type(stored) is not dict:
        raise _error()
    value = _base(
        state, stored.get("task_id"), stored.get("parent_call_id"), candidate, stored.get("query")
    )
    status = stored.get("status")
    if (
        status not in {"PENDING", "COMPLETED", "FAILED"}
        or any(stored.get(key) != item for key, item in value.items())
        or set(stored) - {*value, "status", "errorCode", "evidence_ids"}
    ):
        raise _error()
    return copy.deepcopy(stored)


def queue(state, task, parent_call_id, decision, result, candidates):
    """Attach one pending descriptor to this returned file read, never backfill."""
    merged = {row["source_id"]: copy.deepcopy(row) for row in state.get("candidates", [])}
    for candidate in candidates:
        merged[candidate["source_id"]] = copy.deepcopy(candidate)
    if (
        not enabled(state)
        or decision.tool != "run_verification"
        or result.get("call_id") != parent_call_id
        or result.get("error_code")
        or len(candidates) != 1
    ):
        return list(merged.values())
    candidate = candidates[0]
    try:
        value = _base(
            {**state, "tasks": [*state.get("tasks", []), task]},
            task["task_id"],
            parent_call_id,
            candidate,
            decision.query,
        )
    except WorkflowExecutionError:
        return list(merged.values())  # An untrusted/malformed lead gets no automatic authority.
    previous = next(
        (
            row
            for row in state.get("candidates", [])
            if row.get("source_id") == candidate["source_id"] and FIELD in row
        ),
        None,
    )
    if previous:
        descriptor(state, previous)
        if previous.get("content") != candidate.get("content"):
            raise _error()
        # Same immutable artifact reuses its original parent and native child,
        # including an earlier FAILED/UNKNOWN fence. Preserve the new query only
        # in the ordinary search observation for requested-range navigation.
        merged[candidate["source_id"]] = copy.deepcopy(previous)
    else:
        merged[candidate["source_id"]][FIELD] = {**value, "status": "PENDING"}
    return list(merged.values())


def for_source(state, source_id):
    if not enabled(state):
        return None
    candidate = next(
        (row for row in state.get("candidates", []) if row.get("source_id") == source_id), None
    )
    return descriptor(state, candidate) if candidate and FIELD in candidate else None


def pending(state):
    if enabled(state):
        for candidate in state.get("candidates", []):
            if type(candidate.get(FIELD)) is dict and candidate[FIELD].get("status") == "PENDING":
                return descriptor(state, candidate)
    return None


def read_parent(state, task, call_id, source_id):
    """Client wire gate: a model field cannot supply an expected native parent."""
    value = for_source(state, source_id)
    if value is None:
        return None
    decision = state.get("decision", {})
    if (
        value["status"] != "PENDING"
        or value["task_id"] != task["task_id"]
        or value["child_call_id"] != call_id
        or decision.get("action") != "read_source"
        or decision.get("source_id") != source_id
        or decision.get("task_id") != task["task_id"]
        or decision.get("source_section")
    ):
        raise _error()
    return value["parent_call_id"]


def child_payload(value):
    return {
        "action": "read_source",
        "source_id": value["source_id"],
        "auto_evidence_policy": POLICY,
        "parent_receipt_id": value["parent_call_id"],
        "task_id": value["task_id"],
        "receipt_sha256": value["receipt_sha256"],
    }


async def verify_parent(runtime, state, value):
    read = getattr(runtime.ledger, "verified_project_read_parent", None)
    if not callable(read):
        raise _error(DENIED)
    body = await read(
        state["run_id"], runtime.claim_token, value["task_id"], value["parent_call_id"]
    )
    if (
        type(body) is not dict
        or body.get("success") is not True
        or body.get("tool") != "run_verification"
        or type(body.get("evidence")) is not list
    ):
        raise _error(DENIED)
    matches = [
        row
        for row in body["evidence"]
        if type(row) is dict and row.get("evidenceId") == value["source_id"]
    ]
    if (
        len(matches) != 1
        or matches[0].get("uriOrChunkKey") != value["source_id"]
        or type(matches[0].get("excerpt")) is not str
        or _sha(matches[0]["excerpt"]) != value["receipt_sha256"]
    ):
        raise _error(DENIED)


def verified_records(state, task, value, result):
    records = result.get("records")
    if type(records) is not list or len(records) != 1 or type(records[0]) is not dict:
        raise _error()
    row = records[0]
    source, snapshot = row.get("source", {}), row.get("snapshot", {})
    if type(source) is not dict or type(snapshot) is not dict:
        raise _error()
    candidate = next(row for row in state["candidates"] if row["source_id"] == value["source_id"])
    receipt = _object(candidate["content"])
    scope = state.get("context_snapshot", {}).get("agent_scope", {})
    if (
        row.get("record_type") != "Evidence"
        or not row.get("evidence_id")
        or not row.get("receipt_id")
        or row.get("run_id") != state["run_id"]
        or row.get("task_id") != task["task_id"]
        or any(
            not scope.get(key) or row.get(key) != scope[key]
            for key in ("tenant_id", "owner_id", "project_id")
        )
        or source.get("source_id") != value["source_id"]
        or source.get("kind") != "controlled_test"
        or source.get("locator") != {"kind": "test_result", "artifact_id": receipt["artifact_id"]}
        or snapshot.get("kind") != "test_observation"
        or snapshot.get("text") != candidate["content"]
        or snapshot.get("sha256") != value["receipt_sha256"]
        or row.get("availability") != "available"
        or row.get("freshness") != "fresh"
        or row.get("validity") != "unassessed"
    ):
        raise _error()
    return records


def completed_candidates(state, value, *, records=(), error_code=None):
    result = copy.deepcopy(state["candidates"])
    candidate = next(row for row in result if row["source_id"] == value["source_id"])
    candidate[FIELD] = {**value, "status": "FAILED" if error_code else "COMPLETED"}
    if error_code:
        candidate[FIELD]["errorCode"] = error_code
    else:
        candidate[FIELD]["evidence_ids"] = [row["evidence_id"] for row in records]
    return result
