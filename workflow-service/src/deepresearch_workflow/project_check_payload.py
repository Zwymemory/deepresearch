"""Frozen CHECK capacity and lossless TOOL-ledger references to native quotes."""

from __future__ import annotations

import copy
import hashlib
import re

from .agent_budget import canonical
from .agent_evidence_event import ATTESTATION_FIELDS, jsonb_text_size_bound
from .evidence_check import PROJECT_PAYLOAD_BYTES, PROJECT_PAYLOAD_POLICY
from .graph import WorkflowExecutionError

PROTOCOL = "evidence-check/4"
POLICY_FIELD = "check_payload_capacity_policy"
TOOL_REFERENCE = "project-check-tool-result/1"
INVALID = "CHECK_TOOL_RESULT_REFERENCE_INVALID"
_LEDGER_BYTES = 120000
_HASH = re.compile(r"[0-9a-f]{64}")


def enabled(state):
    binding = state.get("context_snapshot", {}).get("code_workspace_binding", {})
    return (
        binding.get("evidence_capacity_policy") == "project-evidence-capacity/1"
        and binding.get(POLICY_FIELD) == PROJECT_PAYLOAD_POLICY
    )


def packed(result):
    return result.get("schema_version") == TOOL_REFERENCE


def _reject():
    return WorkflowExecutionError("Invalid scoped CHECK result reference", error_code=INVALID)


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _fits_tool(result, encoded):
    return len(encoded.encode()) <= _LEDGER_BYTES and jsonb_text_size_bound(result) <= 131072


def _verified_response(result):
    proof = result["verification"]
    response = proof["response"]
    encoded = canonical(response)
    if (
        set(proof) != ATTESTATION_FIELDS
        or proof.get("protocol_version") != PROTOCOL
        or _sha(encoded) != proof.get("response_sha256")
        or len(encoded.encode()) > PROJECT_PAYLOAD_BYTES
    ):
        raise _reject()


def _snapshot(state, evidence):
    scope = state["context_snapshot"]["agent_scope"]
    snapshot = evidence["snapshot"]
    if (
        any(
            not scope[key] or scope[key] != evidence[key]
            for key in ("tenant_id", "owner_id", "project_id")
        )
        or evidence["run_id"] != state["run_id"]
        or evidence["record_type"] != "Evidence"
        or evidence["availability"] != "available"
        or evidence["freshness"] != "fresh"
        or evidence["validity"] != "unassessed"
        or snapshot["offset_unit"] != "unicode_codepoint"
        or _sha(snapshot["text"]) != snapshot["sha256"]
    ):
        raise _reject()
    return snapshot


def _transform(state, result, *, unpack):
    """Rewrite only native CHECK quote fields. The complete result hash guards replay."""
    result = copy.deepcopy(result)
    if not unpack:
        _verified_response(result)
    evidence = {row["evidence_id"]: row for row in state["evidence"]}
    snapshots = {}
    proof = result["verification"]
    links = [link for proposal in proof["response"]["claims"] for link in proposal["relations"]]
    links += [
        link
        for row in result["records"]
        if row["record_type"] == "Claim"
        for link in row["evidence_links"]
    ]
    if not links:
        raise _reject()
    for link in links:
        identity = link["evidence_id"]
        if identity not in snapshots:
            snapshots[identity] = _snapshot(state, evidence[identity])
        snapshot = snapshots[identity]
        quote = link["quote"]
        expected = {"start", "end", "sha256", "snapshot_sha256" if unpack else "text"}
        start, end = quote["start"], quote["end"]
        if (
            set(quote) != expected
            or type(start) is not int
            or type(end) is not int
            or not 0 <= start < end <= len(snapshot["text"])
        ):
            raise _reject()
        text = snapshot["text"][start:end]
        if _sha(text) != quote["sha256"]:
            raise _reject()
        if unpack:
            if quote.pop("snapshot_sha256") != snapshot["sha256"]:
                raise _reject()
            quote["text"] = text
        else:
            if quote.pop("text") != text:
                raise _reject()
            quote["snapshot_sha256"] = snapshot["sha256"]
    if unpack:
        _verified_response(result)
    return result


def pack_tool_result(state, result):
    """Store one reversible reference envelope only if the exact result exceeds TOOL bounds."""
    if not enabled(state) or result.get("errorCode"):
        return result
    encoded = canonical(result)
    if _fits_tool(result, encoded):
        return result
    try:
        value = {
            "schema_version": TOOL_REFERENCE,
            "run_id": state["run_id"],
            "result_sha256": _sha(encoded),
            "records_sha256": _sha(canonical(result["records"])),
            "result": _transform(state, result, unpack=False),
        }
        if _fits_tool(value, canonical(value)):
            return value
    except (TypeError, KeyError, ValueError, AttributeError):
        pass
    raise _reject()


def restore_tool_result(state, result):
    """Restore exactly the same JSON after initial settlement or immutable TOOL replay."""
    if not packed(result):
        return result
    try:
        digest = result["result_sha256"]
        if (
            enabled(state)
            and result["run_id"] == state["run_id"]
            and set(result)
            == {"schema_version", "run_id", "result_sha256", "records_sha256", "result"}
            and _HASH.fullmatch(digest)
        ):
            value = _transform(state, result["result"], unpack=True)
            if (
                _sha(canonical(value)) == digest
                and _sha(canonical(value["records"])) == result["records_sha256"]
            ):
                return value
    except (TypeError, KeyError, ValueError, AttributeError):
        pass
    raise _reject()
