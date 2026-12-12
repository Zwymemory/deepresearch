"""Model-only references to immutable originals; never rewrites evidence or verdicts."""

from __future__ import annotations

import copy
import hashlib

from .agent_budget import canonical

POLICY = "project-working-memory/2"
WORKING_SET_POLICY = "project-bounded-working-set/1"
RECENT_OBSERVATIONS = 2
ACTIVE_CANDIDATES = 6
ACTIVE_FILES = 4


def enabled(state):
    return (
        state.get("context_snapshot", {}).get("code_workspace_binding", {}).get("memory_projection")
        == POLICY
    )


def project(value):
    if isinstance(value, list):
        return [project(row) for row in value]
    if not isinstance(value, dict):
        return value
    result = {key: project(row) for key, row in value.items()}
    quote = value.get("quote")
    text = quote.get("text") if isinstance(quote, dict) else quote
    if isinstance(value.get("evidence_id"), str) and isinstance(text, str):
        digest = hashlib.sha256(text.encode()).hexdigest()
        # An inconsistent quoted hash must remain visible to normal validation.
        if not isinstance(quote, dict) or quote.get("sha256") == digest:
            result["quote"] = {
                **(
                    {k: copy.deepcopy(v) for k, v in quote.items() if k != "text"}
                    if isinstance(quote, dict)
                    else {}
                ),
                "schema_version": "project-quote-reference/1",
                "evidence_id": value["evidence_id"],
                "text_sha256": digest,
                "original_retained": True,
            }
    if (
        value.get("protocol_version")
        in {"evidence-check/2", "evidence-check/3", "evidence-check/4"}
        and isinstance(value.get("response"), dict)
        and isinstance(value.get("model_call_id"), str)
        and value.get("response_sha256")
        == hashlib.sha256(canonical(value["response"]).encode()).hexdigest()
    ):
        result.pop("response")
        result["response_reference"] = {
            "model_call_id": value["model_call_id"],
            "response_sha256": value["response_sha256"],
            "original_retained": True,
        }
        if "planning_alignment" in value["response"]:
            result["planning_alignment"] = copy.deepcopy(value["response"]["planning_alignment"])
    return result


def bounded_projection(payload, state):
    """Page redundant process copies; retain semantic state without a model summary.

    Only a newly frozen working-set policy opts in. Unknown observation fields,
    corrections, failed attempts, historical gaps and contrary findings stay in
    the active payload. Novel mandatory semantics may still exceed the budget;
    they are never truncated to manufacture admission.
    """
    from .project_context_archive import _observations, object_source_id, working_set_enabled

    if not working_set_enabled(state):
        return payload
    result = copy.deepcopy(payload)
    observations = state.get("observations", [])

    def reference(value, ordinal=None):
        digest = hashlib.sha256(canonical(value).encode()).hexdigest()
        return {"context_archive_source_id": object_source_id(digest), "record_sha256": digest}

    def receipt_view(row, ordinal):
        result = copy.deepcopy(row)
        receipt = row.get("verification")
        if isinstance(receipt, dict) and receipt.get("profile") == "project-workspace/1":
            # Current file hashes, operations, tests and revisions remain in the
            # separate project navigation, derived from these same originals.
            result["verification"] = reference(observations[ordinal], ordinal)
        return result

    history = result.get("observation_history", [])
    retained = []
    seen = set()
    known_records = {canonical(row) for row in state.get("evidence", [])}
    for entry in state.get("investigations", {}).values():
        for packet in [entry.get("packet", {}), *entry.get("history", [])]:
            known_records.update(canonical(row) for row in packet.get("records", []))
    known_records.update(canonical(row) for row in state.get("packet", {}).get("records", []))
    evidence_by_id = {row.get("evidence_id"): row for row in state.get("evidence", [])}

    def known_record(value):
        if canonical(value) in known_records:
            return True
        current = evidence_by_id.get(value.get("evidence_id"))
        if value.get("record_type") != "Evidence" or current is None:
            return False
        previous, latest = value.get("snapshot", {}), current.get("snapshot", {})
        text, old_text = latest.get("text"), previous.get("text")
        if (
            not isinstance(text, str)
            or not isinstance(old_text, str)
            or not text.startswith(old_text)
            or latest.get("sha256") != previous.get("sha256")
            or hashlib.sha256(text.encode()).hexdigest() != latest.get("sha256")
        ):
            return False

        # read_source observations contain an explicit bounded preview of the
        # same full evidence. Only that proven prefix/preview flag may differ;
        # changed versions, corrections or any unknown field remain novel.
        def metadata(row):
            row = copy.deepcopy(row)
            row["snapshot"].pop("text", None)
            row["snapshot"].pop("context_preview_only", None)
            return row

        return metadata(value) == metadata(current)

    all_observations = _observations(state)
    for row in all_observations[:-RECENT_OBSERVATIONS]:
        # These keys describe copies/identities of receipts or current packets.
        # Everything else is conservatively retained, including unknown fields.
        mechanical = {
            "action",
            "tool",
            "query",
            "verification",
            "records",
            "packet",
            "candidates",
            "claim_specs",
            "source_id",
            "evidence_ids",
            "already_read",
            "packet_id",
            "check_id",
            "check_ids",
            "investigation_id",
            "dispute_round",
            "required_evidence_ids",
            "semantic_truth_guaranteed",
            "original_restore",
        }
        neutral_empty = {
            "errorCode",
            "error_code",
            "gaps",
            "follow_up_actions",
            "draft_curation",
            "factual_coverage",
        }
        facts = {
            key: project(value)
            for key, value in row.items()
            if key not in mechanical and not (key in neutral_empty and value in (None, "", [], {}))
        }
        novel_records = [
            project(value) for value in row.get("records", []) if not known_record(value)
        ]
        if novel_records:
            facts["records"] = novel_records
        if facts:
            facts["action"] = row.get("action")
            identity = canonical(facts)
            if identity not in seen:
                retained.append(facts)
                seen.add(identity)
    start = max(0, len(history) - RECENT_OBSERVATIONS)
    result["observation_history"] = [
        receipt_view(row, ordinal) for ordinal, row in enumerate(history[start:], start)
    ]
    if retained:
        result["historical_process_findings"] = retained
    for row in result.get("observations", []):
        receipt = row.get("verification")
        if isinstance(receipt, dict) and receipt.get("profile") == "project-workspace/1":
            row["verification"] = reference(observations[-1], len(observations) - 1)

    # A candidate's untrusted receipt body duplicates the exact observed original
    # and project navigation after it has been read. All unread candidates remain
    # in the paged queue; the newest six are actionable, never marked rejected.
    read_sources = {row.get("source", {}).get("source_id") for row in state.get("evidence", [])}
    candidates = result.get("candidates", [])
    unread = [
        row.get("source_id") for row in candidates if row.get("source_id") not in read_sources
    ]
    keep = set(unread[-ACTIVE_CANDIDATES:]) | {
        row.get("source_id") for row in candidates[-RECENT_OBSERVATIONS:]
    }
    active = []
    for row in candidates:
        # Explicit contrary/correction fields always remain visible, even if this
        # candidate has never been quoted, selected, checked or read.
        protected = any(
            row.get(key)
            for key in (
                "counterevidence",
                "counterevidence_ids",
                "contradictions",
                "correction",
                "refuting_evidence_ids",
                "gaps",
            )
        )
        if row.get("source_id") not in keep and not protected:
            continue
        if row.get("source_id") in read_sources:
            row.pop("content", None)
            row.pop("content_projection", None)
            original = next(
                (
                    value
                    for value in state.get("candidates", [])
                    if value.get("source_id") == row.get("source_id")
                ),
                row,
            )
            row.setdefault("context_archive_source_id", object_source_id(
                hashlib.sha256(canonical(original).encode()).hexdigest()
            ))
        active.append(row)
    result["candidates"] = active

    summary = result.get("current_work_summary", {})
    for row in summary.get("read_originals", []):
        for field in ("preview", "preview_only", "preview_projection"):
            row.pop(field, None)
    for row in summary.get("candidate_progress", {}).get("unread", []):
        row.pop("preview", None)
        row.pop("preview_only", None)
    # The latest archive page remains visible for reasoning; older pages are
    # exact, repeatable reads and remain in the observations collection.
    result["context_archive_pages"] = result.get("context_archive_pages", [])[-1:]
    result.setdefault("projection_notes", {})["bounded_working_set"] = {
        "policy": WORKING_SET_POLICY,
        "recent_observation_limit": RECENT_OBSERVATIONS,
        "active_candidate_limit": ACTIVE_CANDIDATES,
        "archived_observations": max(0, len(all_observations) - RECENT_OBSERVATIONS),
        "archived_candidates": len(candidates) - len(active),
        "pending_unread_candidates": len(unread),
        "boundary": "Current requirements, field versions, scopes, corrections, all known "
        "contrary findings and unfinished goals remain active. Older process copies and "
        "pending candidate leads are exact paged archives, never new evidence or rejected "
        "sources. Read collection indexes or literal-search originals before deciding. "
        "Novel mandatory semantics remain subject to capacity admission; preserve gaps on stop.",
    }
    return result


def bounded_navigation(value, state):
    """A bounded helper over exact archived navigation; no semantic verdict changes."""
    from .project_context_archive import (
        object_source_id,
        working_set_collections,
        working_set_enabled,
    )

    if not working_set_enabled(state):
        return value
    result = copy.deepcopy(value)
    files = result.get("observed_files", {})
    binding = state.get("context_snapshot", {}).get("code_workspace_binding", {})
    selected = set(list(files)[-ACTIVE_FILES:]) | set(binding.get("editable_paths", []))
    result["observed_files"] = {path: row for path, row in files.items() if path in selected}
    for row in result["observed_files"].values():
        ranges = row.pop("ranges", [])
        merged = []
        for span in sorted(ranges, key=lambda item: item["start"]):
            if merged and span["start"] <= merged[-1][1] + 1:
                merged[-1][1] = max(merged[-1][1], span["end"])
            else:
                merged.append([span["start"], span["end"]])
        row["observed_line_ranges"] = merged
    result["historical_files"] = [
        {key: row[key] for key in ("path", "file_sha256", "current_revision") if key in row}
        for row in result.get("historical_files", [])
    ]
    # These are duplicate lexical previews; exact file hashes/ranges and all
    # execution state stay above. The full helper is a single indexed archive.
    result.pop("constructor_read_excerpts", None)
    result["working_set_projection"] = {
        "policy": WORKING_SET_POLICY,
        "context_archive_source_id": object_source_id(
            working_set_collections(state)["context-project-navigation"]["text_sha256"]
        ),
        "archived_observed_files": len(files) - len(result["observed_files"]),
        "instruction": "Older file versions/ranges and exact code are archived; current "
        "file hashes, merged observed coverage, test revisions and failures remain. "
        "Read archived originals for code, never infer text from complete_file_read.",
    }
    return result
