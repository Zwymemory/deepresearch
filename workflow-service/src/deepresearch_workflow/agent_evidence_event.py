"""Bound only duplicate CHECK attestations in observation events, never their records."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal

from .agent_budget import canonical
from .graph import WorkflowExecutionError

MAX_EVENT_BYTES = 32768  # V8: octet_length(safe_payload::text), not compact JSON.
REFERENCE_VERSION = "native-check-event-reference/1"
PROTOCOLS = frozenset(f"evidence-check/{version}" for version in range(1, 5))
ATTESTATION_FIELDS = frozenset(
    {"protocol_version", "model_call_id", "request_sha256", "response_sha256", "response"}
)


def jsonb_text_size_bound(value):
    """Include PostgreSQL's separator spaces, UTF-8 and numeric exponent expansion."""
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)

    def numeric_growth(item):
        if isinstance(item, float):
            token = json.dumps(item, allow_nan=False)
            return max(0, len(format(Decimal(token), "f")) - len(token))
        if isinstance(item, dict):
            return sum(numeric_growth(child) for child in item.values())
        if isinstance(item, list):
            return sum(numeric_growth(child) for child in item)
        return 0

    return len(encoded.encode()) + numeric_growth(value)


def project_check_event(payload, observation):
    """Keep old small events exact; reference a large, already completed native check.

    The caller retains the complete observation/packet in its update and archive.
    This output is event navigation only and cannot serve as a verifier attestation.
    Invalid or still oversized metadata fails visibly instead of swallowing an error.
    """
    if payload.get("action") != "check_claims" or jsonb_text_size_bound(payload) <= MAX_EVENT_BYTES:
        return payload
    verification = payload.get("verification")
    check_id = observation.get("check_id")
    check_ids = observation.get("check_ids", [check_id])
    if (
        not isinstance(verification, dict)
        or set(verification) != ATTESTATION_FIELDS
        or verification.get("protocol_version") not in PROTOCOLS
        or not isinstance(verification.get("response"), dict)
        or verification != observation.get("verification")
        or observation.get("errorCode")
        or not isinstance(check_id, str)
        or not check_id
        or not isinstance(check_ids, list)
        or check_id not in check_ids
        or any(not isinstance(value, str) or not value for value in check_ids)
        or any(
            not isinstance(verification.get(key), str) or not verification[key]
            for key in ("model_call_id", "request_sha256", "response_sha256")
        )
        or hashlib.sha256(canonical(verification["response"]).encode()).hexdigest()
        != verification["response_sha256"]
    ):
        raise WorkflowExecutionError(
            "Large check event has no intact native reference",
            error_code="CHECK_EVENT_REFERENCE_INVALID",
        )
    result = {
        **payload,
        "verification": {
            key: verification[key]
            for key in ("protocol_version", "model_call_id", "request_sha256", "response_sha256")
        },
    }
    result["verification"]["response_ref"] = {
        "schema_version": REFERENCE_VERSION,
        "check_id": check_id,
        "check_ids": list(dict.fromkeys(check_ids)),
        "status": "COMPLETED",
        "trusted_as_evidence": False,
    }
    if jsonb_text_size_bound(result) > MAX_EVENT_BYTES:
        raise WorkflowExecutionError(
            "Check event reference exceeds event capacity", error_code="CHECK_EVENT_CAPACITY"
        )
    return result
