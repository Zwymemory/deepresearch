"""Model-only CHECK history projection; native packets and checkpoints stay exact.

Every investigation's current packet is complete. Prior packets have immutable
archive reads; structured contrary records, corrections and unfinished actions
remain active. Arbitrary older explanatory prose is not semantically classified.
Unknown fields/differences stay in the active payload.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from types import SimpleNamespace

from .agent_budget import canonical

POLICY = "project-check-working-set/1"
REFERENCE = "project-archived-check/1"
OVERLAY = "project-check-overlay/1"
CLAIM_FIELDS = {
    "record_type",
    "claim_id",
    "claim_spec_ref",
    "decision_status",
    "freshness",
    "evidence_links",
}
DECISION_FIELDS = {
    "record_type",
    "decision_id",
    "claim_id",
    "decision_status",
    "adopted_evidence_ids",
    "dismissed_evidence",
    "unresolved_evidence_ids",
    "rationale",
    "gaps",
    "policy_version",
    "recorded_at",
    "assessment_method",
}
PACKET_FIELDS = {
    "records",
    "follow_up_actions",
    "semantic_truth_guaranteed",
    "verification",
    "factual_coverage",
    "packet_id",
    "check_id",
    "check_ids",
    "dispute_round",
    "claim_specs",
    "investigation_id",
    "required_evidence_ids",
    "gaps",
    "draft_curation",
    "status",
}
OBSERVATION_FIELDS = PACKET_FIELDS | {"action", "errorCode", "error_code"}
STATUSES = {"supported", "refuted", "contested", "insufficient"}
LINK_FIELDS = {"evidence_id", "relation", "quote", "assessment_method", "assessment_ref"}
QUOTE_FIELDS = {
    "start",
    "end",
    "sha256",
    "schema_version",
    "evidence_id",
    "text_sha256",
    "original_retained",
}
CHALLENGE_FIELDS = {
    "record_type",
    "schema_version",
    "tenant_id",
    "owner_id",
    "project_id",
    "run_id",
    "challenge_id",
    "claim_id",
    "task_id",
    "kind",
    "status",
    "evidence_ids",
    "requested_actions",
    "response_decision_id",
    "remaining_gaps",
    "recorded_at",
}
RATIONALE_PREFIX = (
    "Budgeted verifier proposal; original context/scope checked;"
    " observations limited to their recorded test. "
)
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
VERIFICATION_FIELDS = {"protocol_version", "request_sha256", "response_sha256", "model_call_id",
    "response_reference", "planning_alignment"}


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def enabled(state):
    from .context_references import POLICY as REFERENCES
    from .context_references import policy_for_state
    from .project_context_archive import working_set_enabled
    binding = state.get("context_snapshot", {}).get("code_workspace_binding") or {}
    return (binding.get("check_working_set_policy") == POLICY
        and policy_for_state(state) == REFERENCES and working_set_enabled(state))


def _refs(value, field):
    found = set()
    def walk(item):
        if isinstance(item, dict):
            if isinstance(item.get(field), str):
                found.add(item[field])
            for child in item.values():
                walk(child)
        elif isinstance(item, list):
            for child in item:
                walk(child)
    walk(value)
    return found


def _history_sources(state):
    from .project_context_archive import MAX_PAGE, PROFILE, catalog, object_source_id
    sources = catalog(state)
    collection = sources["context-checks"]
    source_id = object_source_id(collection["text_sha256"])
    if sources[source_id]["text"] != collection["text"]:
        raise ValueError("CHECK archive source mismatch")
    entries, seen, offset = {}, set(), 0
    for entry in state.get("investigations", {}).values():
        for packet in [*entry.get("history", []), entry.get("packet", {})]:
            key = digest(packet)
            if not packet or key in seen:
                continue
            seen.add(key)
            text = canonical(packet)
            right = offset + len(text)
            if collection["text"][offset:right] != text:
                raise ValueError("CHECK archive range mismatch")
            entries[key] = {
                "context_archive_source_id": source_id, "record_sha256": key,
                "record_codepoints": [offset, right],
                "context_restore": {"action": "search", "tool": "run_verification",
                    "query": canonical({"profile": PROFILE, "source_id": source_id,
                        "start": offset, "end": min(right, offset + MAX_PAGE)})},
            }
            offset = right + 1
    return entries


def _semantic_record(record, claim_specs):
    """Historical opaque decision/call IDs are provenance, not claim semantics.

    All rationale, statuses, gaps, dismissed/refuting evidence and quote offsets
    remain. A stable claim_spec_ref replaces the obsolete historical claim ID;
    the archived original retains the exact native identity and version.
    """
    item = copy.deepcopy(record)
    identity = item.pop("claim_id", None)
    if identity in claim_specs:
        item["claim_spec_ref"] = claim_specs[identity]
    elif identity is not None:
        item["claim_id"] = identity
    for key in ("decision_id", "recorded_at", "policy_version", "assessment_method"):
        item.pop(key, None)
    for link in item.get("evidence_links", []):
        # The outer link already supplies evidence_id; sha256/text_sha256 in
        # the existing quote projection are exact duplicate hashes.
        link.pop("assessment_ref", None)
        link.pop("assessment_method", None)
        quote = link.get("quote")
        if isinstance(quote, dict) and quote.get("sha256") == quote.get("text_sha256"):
            quote.pop("sha256")
            if quote.get("evidence_id") == link.get("evidence_id"):
                quote.pop("evidence_id")
            if quote.get("schema_version") == "project-quote-reference/1":
                quote.pop("schema_version")
                quote.pop("original_retained", None)
    return item


def _proposal_limitations(record):
    """Only the known server-produced proposal envelope is explanatory prose.

    Unknown/free-form rationale is not classified as harmless by its verdict.
    Explicit limitations remain active verbatim, even for an old insufficiency.
    """
    text = record.get("rationale")
    if not isinstance(text, str) or not text.startswith(RATIONALE_PREFIX):
        return None
    try:
        body = json.loads(text[len(RATIONALE_PREFIX):])
    except (ValueError, TypeError):
        return None
    if (
        not isinstance(body, dict)
        or set(body) != {"public_basis", "limitations"}
        or not isinstance(body["public_basis"], list)
        or any(
            not isinstance(row, dict)
            or set(row) != {"evidence_id", "reason"}
            or any(not isinstance(value, str) for value in row.values())
            for row in body["public_basis"]
        )
        or not isinstance(body["limitations"], list)
        or any(not isinstance(row, str) for row in body["limitations"])
    ):
        return None
    return body["limitations"]


def _simple_missing_challenge(record):
    return (
        set(record) <= CHALLENGE_FIELDS
        and record.get("kind") == "missing_support"
        and record.get("status") in {"open", "responded", "resolved", "unresolved"}
        and record.get("response_decision_id") is None
        and all(
            isinstance(record.get(field), list)
            and all(isinstance(row, str) for row in record[field])
            for field in ("evidence_ids", "requested_actions", "remaining_gaps")
        )
    )


def _known_link(link):
    if (not isinstance(link, dict) or set(link) - LINK_FIELDS
        or link.get("relation") not in {"supports", "insufficient"}
        or not isinstance(link.get("evidence_id"), str)):
        return False
    quote = link.get("quote")
    return (
        isinstance(quote, dict)
        and not set(quote) - QUOTE_FIELDS
        and quote.get("schema_version") == "project-quote-reference/1"
        and isinstance(quote.get("sha256"), str)
        and SHA256.fullmatch(quote["sha256"]) is not None
        and quote.get("text_sha256") == quote["sha256"]
        and quote.get("evidence_id") == link["evidence_id"]
        and quote.get("original_retained") is True
        and type(quote.get("start")) is int
        and type(quote.get("end")) is int
        and 0 <= quote["start"] < quote["end"]
    )


def _known_verification(packet):
    value = packet.get("verification", {})
    if not isinstance(value, dict) or set(value) - VERIFICATION_FIELDS:
        return False
    reference = value.get("response_reference", {})
    alignment = value.get("planning_alignment", {})
    return (isinstance(reference, dict)
        and not set(reference) - {"model_call_id", "response_sha256", "original_retained"}
        and isinstance(alignment, dict) and not set(alignment) - {"status", "reason"})


def _missing_frontier(packet, current, records, claim_specs):
    """Known old missing-support explanations, same exact frozen claim scope.

    A status alone is never sufficient: relations, nested fields, challenges and
    the server-generated rationale shape must all be understood. Contrary or
    unknown material keeps its complete semantic record instead.
    """
    if (packet.get("claim_specs") != current.get("claim_specs")
        or packet.get("check_id") == current.get("check_id")):
        return {}
    old_rows = [records.get(row.get("record_ref"), row) for row in packet.get("records", [])]
    latest = {records[row["record_ref"]].get("claim_spec_ref"): records[row["record_ref"]]
        for row in current.get("records", []) if row.get("record_ref") in records
        and records[row["record_ref"]].get("record_type") == "Claim"}
    result = {}
    for claim in old_rows:
        if (claim.get("record_type") != "Claim" or set(claim) - CLAIM_FIELDS
            or claim.get("decision_status") != "insufficient"):
            continue
        spec = claim.get("claim_spec_ref")
        if (latest.get(spec, {}).get("decision_status") not in {"supported", "insufficient"}
            or claim.get("freshness") != "fresh"):
            continue
        links = claim.get("evidence_links")
        if not isinstance(links, list) or not all(_known_link(link) for link in links):
            continue
        associated = [row for row in old_rows if row.get("claim_id") == claim.get("claim_id")]
        decisions = [row for row in associated if row.get("record_type") == "DecisionRecord"]
        if len(decisions) != 1:
            continue
        decision = decisions[0]
        limitations = _proposal_limitations(decision)
        if (set(decision) - DECISION_FIELDS or decision.get("decision_status") != "insufficient"
            or limitations is None or any(not isinstance(row, dict)
                or set(row) != {"evidence_id", "reason"}
                or any(not isinstance(value, str) for value in row.values())
                for row in decision.get("dismissed_evidence", []))
            or any(not isinstance(decision.get(field, []), list)
                or any(not isinstance(row, str) for row in decision.get(field, []))
                for field in ("adopted_evidence_ids", "unresolved_evidence_ids", "gaps"))
            or any(row.get("record_type") not in {"Claim", "DecisionRecord", "Challenge"}
                or (row.get("record_type") == "Challenge" and not _simple_missing_challenge(row))
                for row in associated)):
            continue
        item = {
            "claim_spec_ref": spec,
            "decision_status": "insufficient",
            "freshness": claim["freshness"],
        }
        for field in (
            "adopted_evidence_ids",
            "dismissed_evidence",
            "unresolved_evidence_ids",
            "gaps",
        ):
            if decision.get(field):
                item[field] = copy.deepcopy(decision[field])
        if limitations:
            item["limitations"] = copy.deepcopy(limitations)
        if links:
            item["evidence_links"] = [
                {"evidence_id": row["evidence_id"], "relation": row["relation"]} for row in links
            ]
        result[claim["claim_id"]] = item
    return result


def apply(payload, state):
    if not enabled(state):
        return payload
    from .agent_context import decision_context

    expected = decision_context(state, SimpleNamespace(max_decision_steps=0))
    tables = payload.get("canonical_objects")
    if not isinstance(tables, dict) or tables != expected["canonical_objects"]:
        # A projection not produced from these native records is not authority
        # to elide anything. Preserve it and let normal admission fail if needed.
        return payload
    if not tables.get("checks"):
        return payload
    result = copy.deepcopy(payload)
    checks = result["canonical_objects"]["checks"]
    records = result["canonical_objects"]["records"]
    original_records = copy.deepcopy(records)
    current = {row.get("packet", {}).get("check_ref") for row in expected.get("investigations", [])}
    current.add(expected.get("packet", {}).get("check_ref"))
    current.discard(None)
    if not current or any(key not in checks for key in current):
        return payload
    sources = _history_sources(state)
    origins, scope_current = {}, {}
    for view in expected.get("investigations", []):
        native = state.get("investigations", {}).get(view.get("investigation_key"))
        if native is None:
            return payload
        for pointer, packet in zip(view.get("history", []), native.get("history", []), strict=True):
            origins[pointer["check_ref"]] = packet
            scope_current[pointer["check_ref"]] = view.get("packet", {}).get("check_ref")
        if native.get("packet"):
            origins[view["packet"]["check_ref"]] = native["packet"]
    if state.get("packet"):
        origins[expected["packet"]["check_ref"]] = state["packet"]
    by_identity = {
        checks[key].get("check_id"): key for key in current if checks[key].get("check_id")
    }
    frontier = {}

    def pin(field, value, check_key=None):
        if value not in (None, "", [], {}):
            item = {field: copy.deepcopy(value)}
            group = frontier.setdefault(check_key, {})
            group.setdefault(digest(item), item)

    archived, overlays = 0, 0
    archived_ids = set()
    record_checks, missing = {}, {}
    claim_specs = {row["claim_id"]: row["claim_spec_ref"] for row in original_records.values()
        if row.get("record_type") == "Claim" and isinstance(row.get("claim_spec_ref"), str)}
    for key, packet in list(checks.items()):
        if key in current:
            continue
        parent_key = by_identity.get(packet.get("check_id"))
        if parent_key and "draft_curation" in packet and (
            {name: value for name, value in packet.items() if name != "draft_curation"}
            == checks[parent_key]
        ):
            checks[key] = {
                "schema_version": OVERLAY,
                "check_ref": parent_key,
                "draft_curation": copy.deepcopy(packet["draft_curation"]),
                "projected_record_sha256": key.removeprefix("check-"),
            }
            overlays += 1
            continue
        native = origins.get(key)
        current_key = scope_current.get(key)
        if (native is None or set(packet) - PACKET_FIELDS or not _known_verification(packet)
            or current_key not in tables["checks"]
            or packet.get("claim_specs") != tables["checks"][current_key].get("claim_specs")):
            continue  # Unknown differences remain complete, including their records.
        locator = sources.get(digest(native))
        if locator is None:
            return payload
        missing[key] = _missing_frontier(
            packet, tables["checks"].get(current_key, {}), original_records, claim_specs
        )
        for field in ("gaps", "follow_up_actions", "factual_coverage", "draft_curation"):
            pin(field, packet.get(field), key)
        pin("planning_alignment", packet.get("verification", {}).get("planning_alignment"), key)
        for pointer in packet.get("records", []):
            if pointer.get("record_ref"):
                record_checks.setdefault(pointer["record_ref"], set()).add(key)
            record = pointer
            if record.get("record_type") == "Challenge":
                if record.get("claim_id") in missing[key] and _simple_missing_challenge(record):
                    record = {name: copy.deepcopy(value) for name, value in record.items()
                        if name in {"record_type", "task_id", "kind", "status", "evidence_ids",
                            "requested_actions", "remaining_gaps"}}
                    record["claim_spec_ref"] = claim_specs[pointer["claim_id"]]
                pin("challenge", record, key)
        checks[key] = {
            "schema_version": REFERENCE,
            "check_id": packet.get("check_id"),
            "investigation_id": packet.get("investigation_id"),
            "dispute_round": packet.get("dispute_round"),
            "claim_statuses": [
                row.get("decision_status")
                for row in native.get("records", [])
                if row.get("record_type") == "Claim"
            ],
            **copy.deepcopy(locator),
        }
        archived += 1
        archived_ids.add(packet.get("check_id"))
    if not archived and not overlays:
        return payload

    # The same validated packet is also copied into recent/older observations.
    # Its complete current body or exact historical frontier is already above.
    known_packet_fields = {key: {name: value for name, value in packet.items() if name != "records"}
        for key, packet in tables["checks"].items()}
    for field in ("observation_history", "historical_process_findings"):
        rows = []
        for row in result.get(field, []):
            facts = {name: value for name, value in row.items() if name != "action"}
            if row.get("action") == "check_claims" and set(row) <= OBSERVATION_FIELDS:
                target = next((key for key, packet in known_packet_fields.items()
                    if all(name in packet and value == packet[name] for name, value in facts.items()
                           if name != "draft_curation")), None)
                if target:
                    pin("draft_curation", facts.get("draft_curation"), target)
                    rows.append({"action": "check_claims", "check_ref": target})
                else:
                    rows.append(row)
            else:
                rows.append(row)
        result[field] = rows

    outside = {key: value for key, value in result.items() if key != "canonical_objects"}
    active = _refs(outside, "record_ref") | _refs(checks, "record_ref")
    latest_status = {
        claim_specs[row["claim_id"]]: row.get("decision_status")
        for key, row in original_records.items()
        if key in active
        and row.get("record_type") == "Claim"
        and row.get("claim_id") in claim_specs
    }
    active_semantics = {
        digest(_semantic_record(row, claim_specs))
        for key, row in original_records.items()
        if key in active and row.get("record_type") in {"Claim", "DecisionRecord"}
    }
    protected_claims = {row.get("claim_id") for row in original_records.values()
        if row.get("record_type") == "Claim" and (set(row) - CLAIM_FIELDS
            or row.get("decision_status") in {"refuted", "contested"}
            or any(not _known_link(link) for link in row.get("evidence_links", [])))}
    for key, record in list(records.items()):
        if key in active:
            continue
        allowed = CLAIM_FIELDS if record.get("record_type") == "Claim" else (
            DECISION_FIELDS if record.get("record_type") == "DecisionRecord" else set())
        if (not allowed or set(record) - allowed or record.get("decision_status") not in STATUSES):
            for check_key in record_checks.get(key, {None}):
                pin("record", {"record_ref": key}, check_key)
            continue
        historical_checks = record_checks.get(key, set())
        simple_missing = historical_checks and all(record.get("claim_id") in missing[check_key]
            for check_key in historical_checks)
        if simple_missing:
            for check_key in historical_checks:
                pin("missing_support", missing[check_key][record["claim_id"]], check_key)
            records.pop(key)
            continue
        contrary = (
            record.get("decision_status") != "supported"
            or record.get("claim_id") in protected_claims
            or latest_status.get(claim_specs.get(record.get("claim_id"))) != "supported"
            or any(
                record.get(name)
                for name in ("gaps", "dismissed_evidence", "unresolved_evidence_ids")
            )
            or any(link.get("relation") != "supports" for link in record.get("evidence_links", []))
        )
        if contrary:
            semantics = _semantic_record(record, claim_specs)
            if digest(semantics) not in active_semantics:
                for check_key in historical_checks or {None}:
                    pin("record", semantics, check_key)
        records.pop(key)

    result["prior_check_constraints"] = [
        {**({"check_ref": key} if key else {}), "constraints": list(group.values())}
        for key, group in frontier.items()]
    result.setdefault("projection_notes", {})["check_working_set"] = {
        "policy": POLICY,
        "archived_check_objects": archived,
        "current_check_objects": len(current),
        "validated_overlays": overlays,
        "historical_constraint_count": sum(map(len, frontier.values())),
        "boundary": "Current native semantics remain complete. Overlay=check_ref plus "
        "draft_curation. Prior constraints are historical, not a new verdict. Known superseded "
        "missing-support prose/quotes are archived; gaps, limitations and dismissal reasons stay. "
        "Structured contrary/conflict/unknown fields stay complete; "
        "arbitrary old public_basis prose is "
        "not semantically classified and remains exactly recoverable. "
        "Archives preserve obsolete IDs/versions; claim_statuses follows "
        "native Claim order. context_restore reads Unicode offsets until record_codepoints.end. "
        "Unknown fields stay active. Navigation never creates Evidence or completion.",
    }
    return result
