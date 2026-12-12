"""Budgeted reads of this run's frozen history, never a source of new evidence."""

from __future__ import annotations

import copy
import hashlib
import json

from .agent_budget import canonical
from .graph import WorkflowExecutionError

POLICY = "project-context-archive/1"
PROFILE = "context-memory/1"
MAX_PAGE = 1400
SOURCE_PREVIEW_POLICY = "project-source-preview/1"
PAGED_SOURCE_POLICY = "project-source-preview/2"
WORKING_SET_POLICY = "project-bounded-working-set/1"
SOURCE_FOCUS_POLICY = "project-requested-range-focus/1"
CURRENT_ORIGINALS = 2


def object_source_id(text_sha256):
    return "context-object:" + text_sha256


def _code_receipt(text, state):
    """Decode only an owned frozen read receipt, never an arbitrary JSON field."""
    workspace = state.get("context_snapshot", {}).get("code_workspace_binding", {}).get(
        "workspace_id"
    )
    try:
        row = json.loads(text)
    except (ValueError, TypeError):
        return None
    if (
        workspace is not None
        and isinstance(row, dict)
        and row.get("profile") == "project-workspace/1"
        and row.get("workspace") == workspace
        and row.get("operation") == "read"
        and isinstance(row.get("artifact_id"), str)
        and isinstance(row.get("content"), str)
    ):
        return row
    return None


def _content_source_id(original_sha256):
    return "context-code-content:" + original_sha256


def _owned_code_receipts(state):
    """Require a server-recorded tool origin as well as receipt shape/workspace."""
    texts = {}

    def put(text):
        receipt = _code_receipt(text, state)
        if receipt is not None:
            # Preserve both literal receipt bytes and its canonical object form.
            for value in (text, canonical(receipt)):
                texts[hashlib.sha256(value.encode()).hexdigest()] = value

    candidates = list(state.get("candidates", []))
    for observation in _observations(state):
        if observation.get("action") != "search" or observation.get("tool") != "run_verification":
            continue
        receipt = observation.get("verification")
        if isinstance(receipt, dict):
            put(canonical(receipt))
        candidates.extend(observation.get("candidates", []))
    for candidate in candidates:
        if candidate.get("origin", {}).get("tool") == "run_verification":
            put(candidate.get("content"))
    return texts


def _read_action(source_id, start, end):
    return {
        "action": "search",
        "tool": "run_verification",
        "query": canonical(
            {"profile": PROFILE, "source_id": source_id, "start": start, "end": end}
        ),
    }


def original_access(text_sha256, sources):
    """One preferred restore action; the whole parent keeps its exact raw locator."""
    source_id = object_source_id(text_sha256)
    source = sources.get(source_id)
    if source is None or not source["text"]:
        return {}
    result = {
        "context_archive_source_id": source_id,
        "context_archive_codepoints": len(source["text"]),
    }
    content_id = _content_source_id(text_sha256)
    content = sources.get(content_id)
    if content and content["text"]:
        source_id, source = content_id, content
    result["context_restore"] = _read_action(source_id, 0, min(MAX_PAGE, len(source["text"])))
    return result


def _page(source_id, source, start, end, *, navigation=False):
    result = {
        "action": "read_context",
        "schema_version": POLICY,
        "source_id": source_id,
        "text_sha256": source["text_sha256"],
        "start": start,
        "end": end,
        "total_codepoints": len(source["text"]),
        "content": source["text"][start:end],
        "trusted_as_evidence": False,
    }
    if navigation:
        result["navigation_only"] = True
        if end < len(source["text"]):
            result["next_read"] = _read_action(
                source_id, end, min(len(source["text"]), end + MAX_PAGE)
            )
        for key in (
            "original_source_id", "original_text_sha256", "path", "file_sha256",
            "file_line_range",
        ):
            if key in source:
                result[key] = copy.deepcopy(source[key])
    return result


def _auto_native_receipt_aliases(state):
    """Join raw/canonical navigation only for a registered exact auto parent.

    MCP retains literal JSON while search navigation uses its canonical object.
    Keep the native snapshot and locator intact; a completed descriptor plus
    its checked native record proves that both encodings describe that parent.
    """
    from . import project_auto_evidence as auto

    if not auto.enabled(state):
        return {}
    aliases = {}
    for candidate in state.get("candidates", []):
        stored = candidate.get(auto.FIELD)
        if not isinstance(stored, dict) or stored.get("status") != "COMPLETED":
            continue
        value = auto.descriptor(state, candidate)
        task = next((row for row in state.get("tasks", [])
                     if row.get("task_id") == value["task_id"]), None)
        records = [row for row in state.get("evidence", [])
                   if row.get("evidence_id") in value.get("evidence_ids", [])]
        if task is None or not records:
            continue
        auto.verified_records(state, task, value, {"records": records})
        receipt = _code_receipt(candidate["content"], state)
        aliases[value["receipt_sha256"]] = hashlib.sha256(canonical(receipt).encode()).hexdigest()
    return aliases


def _requested_code_window(observation, state, source):
    """Align a reused owned receipt with this server-recorded read's line range.

    The immutable original/source hash is unchanged. Numbered code lines, not a
    substring search, establish exact Unicode offsets. Invalid/ambiguous inputs
    retain the existing page; no new authority, Evidence or progress is created.
    """
    from .context_references import POLICY as REFERENCE_POLICY
    from .context_references import policy_for_state

    binding = state.get("context_snapshot", {}).get("code_workspace_binding", {}) or {}
    if (
        binding.get("source_focus_policy") != SOURCE_FOCUS_POLICY
        or policy_for_state(state) != REFERENCE_POLICY
        or not working_set_enabled(state)
        or observation.get("action") != "search"
        or observation.get("tool") != "run_verification"
        or observation.get("errorCode")
        or observation.get("error_code")
    ):
        return None
    try:
        query = json.loads(observation.get("query", ""))
    except (ValueError, TypeError):
        return None
    receipt = observation.get("verification")
    workspace = (
        state.get("context_snapshot", {}).get("code_workspace_binding", {}).get("workspace_id")
    )
    if (
        not isinstance(query, dict)
        or set(query) - {"profile", "operation", "workspace", "path", "start", "end"}
        or query.get("profile") != "project-workspace/1"
        or query.get("operation") != "read"
        or query.get("workspace") != workspace
        or not isinstance(receipt, dict)
        or query.get("path") != receipt.get("path")
        or receipt.get("workspace") != workspace
    ):
        return None
    start, end = query.get("start"), query.get("end")
    first, last = receipt.get("start"), receipt.get("end")
    if (any(type(value) is not int for value in (start, end, first, last))
            or not 1 <= start <= end <= 100000 or not 1 <= first < start <= last):
        return None
    text = canonical(receipt)
    digest = hashlib.sha256(text.encode()).hexdigest()
    literal = source.get("original_text_sha256")
    if _auto_native_receipt_aliases(state).get(literal) == digest:
        digest = literal
    if (
        digest not in _owned_code_receipts(state)
        or source.get("original_text_sha256") != digest
        or source.get("original_source_id") != object_source_id(digest)
        or source.get("path") != receipt.get("path")
        or source.get("file_sha256") != receipt.get("file_sha256")
        or source.get("file_line_range") != [first, last]
        or any(
            not isinstance(receipt.get(field), str)
            or len(receipt[field]) != 64
            or any(char not in "0123456789abcdef" for char in receipt[field])
            for field in ("workspace_revision", "file_sha256")
        )
        or source.get("text") != receipt.get("content")
        or not isinstance(source.get("text"), str)
    ):
        return None
    lines = source["text"].split("\n")
    if len(lines) != last - first + 1:
        return None
    offsets, offset = {}, 0
    for number, line in enumerate(lines, first):
        if not line.startswith(str(number) + ": "):
            return None
        offsets[number] = offset
        offset += len(line) + (number < last)
    left, right, shown_last = offsets[start], offsets[start], None
    for number in range(start, min(end, last) + 1):
        line_end = offsets[number + 1] if number < last else len(source["text"])
        if line_end - left > MAX_PAGE:
            break
        right, shown_last = line_end, number
    if shown_last is None:
        return None  # Keep the existing safe page for an oversized single line.
    return left, right, {
        "source_file_line_range": [first, last],
        "file_line_range": [start, shown_last],
        "requested_file_line_range": [start, end],
    }


def current_original_pages(state, sources):
    """Keep two just-read originals consumable, including unverified code reads.

    IDs and text come from frozen receipts/Evidence; this view creates neither
    an Evidence nor a verification verdict. A later test receipt must not
    immediately hide the code page just read for that test.
    """
    evidence = {row.get("evidence_id"): row for row in state.get("evidence", [])}
    pages, seen = [], set()
    observations = _observations(state)
    aliases = _auto_native_receipt_aliases(state)
    focus_enabled = (
        state.get("context_snapshot", {})
        .get("code_workspace_binding", {})
        .get("source_focus_policy")
        == SOURCE_FOCUS_POLICY
    )
    for ordinal in range(len(observations) - 1, -1, -1):
        observation = observations[ordinal]
        if observation.get("errorCode") or observation.get("error_code"):
            continue
        originals = []
        if observation.get("action") == "read_source":
            ids = [
                *observation.get("evidence_ids", []),
                *[row.get("evidence_id") for row in observation.get("records", [])],
            ]
            for evidence_id in dict.fromkeys(ids):
                row = evidence.get(evidence_id, {})
                snapshot = row.get("snapshot", {})
                digest, text = snapshot.get("sha256"), snapshot.get("text")
                if isinstance(text, str) and hashlib.sha256(text.encode()).hexdigest() == digest:
                    originals.append((digest, {
                        "evidence_ids": [evidence_id],
                        "native_source_id": row.get("source", {}).get("source_id"),
                        "verification_status": row.get("validity", "unassessed"),
                    }))
        receipt = observation.get("verification")
        if (
            observation.get("action") == "search"
            and observation.get("tool") == "run_verification"
            and isinstance(receipt, dict)
            and _code_receipt(canonical(receipt), state)
        ):
            originals.append((hashlib.sha256(canonical(receipt).encode()).hexdigest(), {
                "verification_status": "unverified_project_read",
            }))
        for digest, identity in originals:
            identity_digest = aliases.get(digest, digest)
            if identity_digest in seen:
                continue
            original_id = object_source_id(digest)
            source_id = (
                _content_source_id(digest) if _content_source_id(digest) in sources else original_id
            )
            source = sources.get(source_id)
            if source is None or not source["text"]:
                continue
            requested = observation
            if focus_enabled and observation.get("action") == "read_source":
                # Registering an existing parent as native Evidence must not
                # reset the exact line window the actor just requested. Only
                # earlier successful reads of this same immutable parent count.
                for prior in reversed(observations[:ordinal]):
                    receipt = prior.get("verification")
                    if (prior.get("action") == "search" and prior.get("tool") == "run_verification"
                            and not prior.get("errorCode") and not prior.get("error_code")
                            and isinstance(receipt, dict)
                            and hashlib.sha256(canonical(receipt).encode()).hexdigest()
                            == identity_digest):
                        requested = prior
                        break
            window = _requested_code_window(requested, state, source)
            left, right = window[:2] if window else (0, min(MAX_PAGE, len(source["text"])))
            page = _page(source_id, source, left, right, navigation=True)
            if window:
                page.update(window[2])
            page.update(identity, original_source_id=original_id, original_text_sha256=digest)
            existing = [
                row for row in evidence.values()
                if row.get("snapshot", {}).get("sha256") == digest
                and isinstance(row.get("snapshot", {}).get("text"), str)
                and hashlib.sha256(row["snapshot"]["text"].encode()).hexdigest() == digest
            ]
            if existing:
                page["evidence_ids"] = [row["evidence_id"] for row in existing]
            pages.append(page)
            seen.add(identity_digest)
            if len(pages) == CURRENT_ORIGINALS:
                return pages
    return pages


def _observations(state):
    if "context_archive_observation_hashes" not in state:
        return state.get("observations", [])
    objects = state.get("context_archive_objects", {})
    rows = []
    for digest in state["context_archive_observation_hashes"]:
        text = objects.get(digest)
        if not isinstance(text, str) or hashlib.sha256(text.encode()).hexdigest() != digest:
            raise WorkflowExecutionError(
                "Frozen context archive changed", error_code="CONTEXT_ARCHIVE_INVALID"
            )
        rows.append(json.loads(text))
    return rows


def capture(state, observation=None, *, freeze_views=True):
    """Return append-only checkpoint updates; never mutate the supplied state.

    Called by state transitions, never by a projection/read. Content-addressed
    objects retain every advertised source version even after the observation
    ring advances or project navigation changes. Repeated text is stored once.
    """
    if not working_set_enabled(state):
        return {}
    objects = copy.deepcopy(state.get("context_archive_objects", {}))
    hashes = list(state.get("context_archive_observation_hashes", []))

    def put(text):
        digest = hashlib.sha256(text.encode()).hexdigest()
        if digest in objects and objects[digest] != text:
            raise WorkflowExecutionError(
                "Frozen context archive changed", error_code="CONTEXT_ARCHIVE_INVALID"
            )
        objects[digest] = text
        return digest

    if "context_archive_observation_hashes" not in state:
        hashes.extend(put(canonical(row)) for row in state.get("observations", []))
    if observation is not None:
        hashes.append(put(canonical(observation)))
    updates = {"context_archive_objects": objects, "context_archive_observation_hashes": hashes}
    if not freeze_views:
        return updates
    view = {**state, **updates}
    # Individual records allow stable direct references; collection/index
    # versions preserve discovery and exact offsets advertised by past decisions.
    for row in [*state.get("candidates", []), *state.get("evidence", [])]:
        put(canonical(row))
    for row in catalog(view).values():
        put(row["text"])
    return updates


def working_set_enabled(state):
    binding = state.get("context_snapshot", {}).get("code_workspace_binding", {})
    return (
        enabled(state)
        and binding.get("working_set_policy") == WORKING_SET_POLICY
        and binding.get("memory_projection") == "project-working-memory/2"
        and binding.get("wire_policy") == "project-wire-budget/4"
        and binding.get("source_preview_policy") == PAGED_SOURCE_POLICY
        and "run_verification" in state.get("requested_scopes", [])
    )


def working_set_collections(state):
    """Fixed collection names, appendable exact JSON lines and paged offset indexes.

    The model catalog has constant cardinality as receipts accumulate. Each index
    entry binds an exact record hash and Unicode range in its collection; indexes
    themselves are paged through the existing guarded, budgeted reader.
    """
    context = state.get("context_snapshot", {})
    checks = []
    seen = set()
    for entry in state.get("investigations", {}).values():
        for value in [*entry.get("history", []), entry.get("packet", {})]:
            digest = hashlib.sha256(canonical(value).encode()).hexdigest()
            if value and digest not in seen:
                checks.append(value)
                seen.add(digest)
    from .project_navigation import navigation

    rows = {
        "observations": _observations(state),
        "candidates": state.get("candidates", []),
        "evidence-records": state.get("evidence", []),
        "checks": checks,
        "selected-history": [
            {key: context[key]}
            for key in ("prior_progress", "recalled_progress", "conversation_context")
            if key in context
        ],
        "project-navigation": (
            [navigation(state, context["code_workspace_binding"])]
            if context.get("code_workspace_binding", {}).get("workspace_id")
            else []
        ),
    }
    result = {}
    for name, values in rows.items():
        pieces, index, offset = [], [], 0
        for ordinal, value in enumerate(values):
            text = canonical(value)
            index.append(
                {
                    "ordinal": ordinal,
                    "start": offset,
                    "end": offset + len(text),
                    "record_sha256": hashlib.sha256(text.encode()).hexdigest(),
                }
            )
            pieces.append(text + "\n")
            offset += len(text) + 1
        text = "".join(pieces)
        source_id = "context-" + name
        result[source_id] = {
            "text": text,
            "topic": "Exact frozen " + name,
            "text_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "record_count": len(values),
            "index_source_id": source_id + "-index",
        }
        index_text = "\n".join(canonical(row) for row in index)
        result[source_id]["index_total_codepoints"] = len(index_text)
        result[source_id + "-index"] = {
            "text": index_text,
            "topic": "Exact offsets for " + name,
            "text_sha256": hashlib.sha256(index_text.encode()).hexdigest(),
            "record_count": len(index),
        }
    return result


def enabled(state):
    context = state.get("context_snapshot", {})
    return (
        context.get("code_workspace_binding", {}).get("context_archive_policy") == POLICY
        and context.get("personal_memory_enabled") is True
    )


def catalog(state):
    """Only already selected, owned, frozen sources. No arbitrary IDs, paths or URLs."""
    context = state.get("context_snapshot", {})
    entries = {}
    for row in context.get("conversation_context", {}).get("reports", []):
        if isinstance(row.get("run_id"), str):
            entries["context-report:" + row["run_id"]] = (row, row.get("question", ""))
    for row in context.get("prior_progress", {}).get("records", []):
        if isinstance(row.get("source_run_id"), str) and isinstance(row.get("snapshot"), dict):
            snapshot = row["snapshot"]
            entries["context-progress:" + row["source_run_id"]] = (
                row,
                snapshot.get("current_question", snapshot.get("original_goal", "")),
            )
    workspace = context.get("code_workspace_binding", {}).get("workspace_id")
    for candidate in state.get("candidates", []):
        if candidate.get("origin", {}).get("tool") != "run_verification":
            continue
        try:
            row = json.loads(candidate.get("content", ""))
        except (ValueError, TypeError):
            continue
        if (
            isinstance(row, dict)
            and row.get("profile") == "project-workspace/1"
            and workspace is not None
            and row.get("workspace") == workspace
            and row.get("operation") == "read"
            and isinstance(row.get("artifact_id"), str)
            and isinstance(row.get("content"), str)
        ):
            entries["context-code:" + row["artifact_id"]] = (row, row.get("path", ""))
    sources = {
        key: {
            "text": canonical(value),
            "topic": str(topic)[:120],
            "text_sha256": hashlib.sha256(canonical(value).encode()).hexdigest(),
        }
        for key, (value, topic) in entries.items()
    }
    if context.get("code_workspace_binding", {}).get("source_preview_policy") in {
        SOURCE_PREVIEW_POLICY,
        PAGED_SOURCE_POLICY,
    }:
        known_hashes = {row["text_sha256"] for row in sources.values()}
        for row in state.get("evidence", []):
            snapshot = row.get("snapshot", {})
            text = snapshot.get("text")
            if (
                isinstance(row.get("evidence_id"), str)
                and isinstance(text, str)
                and hashlib.sha256(text.encode()).hexdigest() == snapshot.get("sha256")
                and snapshot["sha256"] not in known_hashes
            ):
                sources["context-evidence:" + row["evidence_id"]] = {
                    "text": text,
                    "topic": str(row.get("source", {}).get("title", "Current original"))[:120],
                    "text_sha256": snapshot["sha256"],
                }
                known_hashes.add(snapshot["sha256"])
    if working_set_enabled(state):
        sources.update(working_set_collections(state))
        # A project-operation read can be consumed before native read_source
        # creates Evidence. Freeze its receipt independently of the observation
        # ring, using exactly the same owned-workspace admission as candidates.
        owned_receipts = _owned_code_receipts(state)
        for digest, text in owned_receipts.items():
            sources[object_source_id(digest)] = {
                "text": text, "text_sha256": digest, "topic": "Exact owned project read receipt",
            }
        for digest, text in state.get("context_archive_objects", {}).items():
            if not isinstance(text, str) or hashlib.sha256(text.encode()).hexdigest() != digest:
                raise WorkflowExecutionError(
                    "Frozen context archive changed", error_code="CONTEXT_ARCHIVE_INVALID"
                )
            sources[object_source_id(digest)] = {
                "text": text,
                "text_sha256": digest,
                "topic": "Exact frozen checkpoint object",
            }
        # A code-content locator is derived only from an admitted, frozen owned
        # receipt and binds its parent SHA. Existing reader ranges/search/guards
        # apply unchanged; no JSON paths or arbitrary Evidence IDs are accepted.
        for source in list(sources.values()):
            if source["text_sha256"] not in owned_receipts:
                continue
            receipt = _code_receipt(source["text"], state)
            if receipt is None:
                continue
            digest = source["text_sha256"]
            text = receipt["content"]
            sources[_content_source_id(digest)] = {
                "text": text,
                "text_sha256": hashlib.sha256(text.encode()).hexdigest(),
                "topic": str(receipt.get("path", ""))[:120],
                "original_source_id": object_source_id(digest),
                "original_text_sha256": digest,
                "path": receipt.get("path"),
                "file_sha256": receipt.get("file_sha256"),
                "file_line_range": [receipt.get("start"), receipt.get("end")],
            }
        for row in list(sources.values()):
            sources[object_source_id(row["text_sha256"])] = row
    return sources


def navigation_view(value, state):
    """Bound duplicate code navigation only when the exact observed page is readable."""
    if not enabled(state):
        return value
    sources = catalog(state)

    def visit(row):
        if isinstance(row, list):
            return [visit(item) for item in row]
        if not isinstance(row, dict):
            return row
        result = {key: visit(item) for key, item in row.items()}
        source_id = row.get("source_id", "")
        if not isinstance(source_id, str):
            source_id = ""
        key = "context-code:" + source_id.removeprefix("verification:")
        if (
            row.get("profile") == "project-workspace/1"
            and row.get("operation") == "read"
            and isinstance(row.get("artifact_id"), str)
        ):
            key = "context-code:" + row["artifact_id"]
        text = row.get("content")
        if key in sources and isinstance(text, str) and len(text) > 160:
            result.update(
                content=text[:160],
                content_preview_only=True,
                context_archive_source_id=(
                    object_source_id(sources[key]["text_sha256"])
                    if working_set_enabled(state)
                    else key
                ),
                full_content_sha256=hashlib.sha256(text.encode()).hexdigest(),
            )
        return result

    return visit(value)


def projection(payload, state):
    if not enabled(state):
        return payload
    result = copy.deepcopy(payload)
    sources = catalog(state)
    # Individual originals remain in the closed server catalog. The new policy
    # lists fixed collection/index pairs, rather than growing one prompt row per
    # receipt or source. Active originals still carry their direct source IDs.
    visible_sources = sources
    if working_set_enabled(state):
        collections = working_set_collections(state)
        visible_sources = {
            key: {
                **value,
                "collection": key,
                "model_source_id": object_source_id(value["text_sha256"]),
                "index_source_id": object_source_id(
                    collections[value["index_source_id"]]["text_sha256"]
                ),
            }
            for key, value in collections.items()
            if not key.endswith("-index")
        }
    result["frozen_context_archive"] = {
        "schema_version": POLICY,
        "trusted_as_evidence": False,
        "sources": [
            {
                "source_id": value.get("model_source_id", key),
                "topic": value["topic"],
                "total_codepoints": len(value["text"]),
                "text_sha256": value["text_sha256"],
                **(
                    {
                        "record_count": value["record_count"],
                        "collection": value["collection"],
                        "index_source_id": value["index_source_id"],
                        "index_total_codepoints": value["index_total_codepoints"],
                    }
                    if "index_source_id" in value
                    else {}
                ),
            }
            for key, value in visible_sources.items()
        ],
        "read": {
            "action": "search",
            "tool": "run_verification",
            "query": {
                "profile": PROFILE,
                "source_id": "<listed source_id>",
                "start": 0,
                "end": MAX_PAGE,
            },
        },
        "instructions": "start inclusive/end exclusive Unicode codepoints; max 1400. "
        "Read only frozen untrusted history. This is not code execution, a current test "
        "or factual evidence. Resolve old referents here; recheck current facts in originals.",
    }
    if working_set_enabled(state):
        result["frozen_context_archive"]["instructions"] += (
            " Collections contain complete canonical JSON records separated by newlines. "
            "Read index_source_id to locate any older record, then page its exact start/end "
            "range and verify record_sha256. All archived candidates remain pending leads; "
            "archiving is never rejection, proof, resolution or permission to ignore "
            "contrary material."
        )
        result["frozen_context_archive"]["literal_search"] = {
            "action": "search",
            "tool": "run_verification",
            "query": {
                "profile": PROFILE,
                "source_id": "<collection, index or original source_id>",
                "find": "<exact text, ID, exception or condition>",
                "offset": 0,
            },
            "instruction": "Literal Unicode search returns a bounded exact page and "
            "next_match_offset; use it to locate late exceptions or any off-page "
            "archived record without blind paging.",
        }
    # The first planner needs the whole selected history to resolve the question.
    # Subsequent decisions can retrieve exact frozen pages through the budget gateway.
    if state.get("original_requirements"):
        for row in result.get("conversation_context", {}).get("reports", []):
            text = row.get("answer")
            if isinstance(text, str) and len(text) > 160:
                row.update(
                    answer=text[:160],
                    answer_truncated=True,
                    context_archive_source_id=(
                        object_source_id(sources["context-report:" + row["run_id"]]["text_sha256"])
                        if working_set_enabled(state)
                        else "context-report:" + row["run_id"]
                    ),
                )
        result["projection_notes"]["history_body"] = (
            "Historical report bodies are previews; full frozen selected text is readable "
            "via frozen_context_archive. Questions, conditions and user corrections remain."
        )
    result["context_archive_pages"] = copy.deepcopy(state.get("context_archive_reads", [])[-2:])
    return navigation_view(result, state)


def source_previews(payload, state):
    """Project previews, while keeping new-policy originals directly recoverable."""
    binding = state.get("context_snapshot", {}).get("code_workspace_binding", {})
    policy = binding.get("source_preview_policy")
    if enabled(state) and policy in {SOURCE_PREVIEW_POLICY, PAGED_SOURCE_POLICY}:
        result = copy.deepcopy(payload)
        sources = catalog(state)
        by_hash = {value["text_sha256"]: (key, value) for key, value in sources.items()}
        bounded = working_set_enabled(state)
        # Policy1 reduces already-checked sources only; policy2 pages all observed
        # originals. Both retain every full source and contrary finding in state/B.
        checked = set()
        for entry in state.get("investigations", {}).values():
            packet = entry.get("packet", {})
            if (
                entry.get("attempt_status") == "accepted"
                and packet.get("check_id")
                and any(row.get("record_type") == "Claim" for row in packet.get("records", []))
            ):
                checked.update(packet.get("required_evidence_ids", []))
        for row in result.get("evidence", []):
            snapshot = row.get("snapshot", {})
            key, source = by_hash.get(snapshot.get("sha256"), (None, None))
            preview = (
                160 if policy == PAGED_SOURCE_POLICY and row["evidence_id"] in checked else 256
            )
            # Duplicate receipt projection may already have replaced the body
            # with a short placeholder. Length is not proof that the original
            # is currently visible. Always attach its immutable recovery route.
            if bounded and source is not None:
                snapshot.update(original_access(snapshot["sha256"], sources))
                if snapshot.get("text") != source["text"]:
                    snapshot["context_preview_only"] = True
            if (
                (policy == SOURCE_PREVIEW_POLICY and row["evidence_id"] not in checked)
                or source is None
                or len(snapshot.get("text", "")) <= preview
            ):
                continue
            snapshot.update(
                text=source["text"][:preview],
                context_preview_only=True,
                context_archive_source_id=key,
            )
            snapshot["projection"] = {
                "shown_codepoints": [0, preview],
                "total_codepoints": len(source["text"]),
                "omitted_codepoints": len(source["text"]) - preview,
                "full_text_sha256": source["text_sha256"],
                "authority": "full current original retained by evidence service/checkpoint",
            }
        if bounded:
            originals = {row.get("source_id"): row for row in state.get("candidates", [])}
            for row in result.get("candidates", []):
                original = originals.get(row.get("source_id"), {})
                receipt = _code_receipt(original.get("content"), state)
                if receipt is not None:
                    digest = hashlib.sha256(canonical(receipt).encode()).hexdigest()
                    row.update(original_access(digest, sources))
            result["current_original_pages"] = current_original_pages(state, sources)
            result["projection_notes"]["current_original_pages"] = {
                "max_originals": CURRENT_ORIGINALS,
                "max_page_codepoints": MAX_PAGE,
                "instruction": "Read these exact current pages directly. Project-operation "
                "pages remain unverified navigation; Evidence IDs identify existing originals, "
                "not a support verdict. Execute context_restore or next_read as supplied. "
                "context_restore prefers decoded owned code; the complete raw original is "
                "context_archive_source_id/original_source_id, readable with the shared "
                "frozen_context_archive.read template (end=min(1400,total_codepoints)). "
                "Never pass an Evidence ID as a read_source source_id. Literal search uses "
                "the page source_id.",
            }
        if policy == PAGED_SOURCE_POLICY:
            # Keep duplicate navigation previews identical so sharing does not
            # retain both a 160-character preview and its old 256-character copy.
            shown = {
                row["evidence_id"]: row["snapshot"]["text"]
                for row in result.get("evidence", [])
                if row.get("snapshot", {}).get("context_archive_source_id")
            }
            for row in result.get("current_work_summary", {}).get("read_originals", []):
                text = shown.get(row.get("evidence_id"))
                if text is not None and len(row.get("preview", "")) > len(text):
                    row.update(preview=text, preview_only=True)
        note = (
            "checked_source_previews"
            if policy == SOURCE_PREVIEW_POLICY
            else "paged_source_previews"
        )
        result["projection_notes"][note] = {
            "policy": policy,
            "max_codepoints": 256,
            "instruction": "Read archived pages for exact text; cite original evidence_id in "
            "check_claims. Full originals, frozen scope, gaps and contrary findings remain in B.",
        }
        if policy == PAGED_SOURCE_POLICY:
            result["projection_notes"][note]["instruction"] += (
                " Previews may omit decisive exceptions. Read relevant original pages before "
                "drafting broad claims; archived pages are navigation, not new evidence."
            )
        return result
    return payload


def query_for(decision):
    if decision.action != "search" or decision.tool != "run_verification":
        return None
    try:
        value = json.loads(decision.query)
    except (ValueError, TypeError):
        return None
    if not isinstance(value, dict) or value.get("profile") != PROFILE:
        return None

    # Strict second parse rejects duplicate keys, which ordinary json.loads hides.
    def unique(pairs):
        result = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("duplicate")
            result[key] = item
        return result

    try:
        return json.loads(decision.query, object_pairs_hook=unique)
    except ValueError:
        return {"profile": PROFILE, "invalid": True}


async def read(runtime, state, key, query, gateway):
    if not enabled(state) or "run_verification" not in state.get("requested_scopes", []):
        raise WorkflowExecutionError(
            "Frozen history read denied", error_code="CONTEXT_ARCHIVE_DENIED"
        )
    if runtime.progress_memory is None:
        raise WorkflowExecutionError(
            "Memory validation unavailable", error_code="CONTEXT_ARCHIVE_DENIED"
        )
    # Validate even when the ledger already has a replay. Revocation wins over cache.
    await runtime.guard(state)
    await runtime.progress_memory.validate(
        state["run_id"], runtime.claim_token, state.get("context_snapshot", {})
    )
    await runtime.guard(state)
    source = (
        catalog(state).get(query.get("source_id")) if type(query.get("source_id")) is str else None
    )
    if working_set_enabled(state) and set(query) == {"profile", "source_id", "find", "offset"}:
        if (
            query.get("profile") != PROFILE
            or source is None
            or type(query.get("find")) is not str
            or not 1 <= len(query["find"]) <= 160
            or type(query.get("offset")) is not int
            or not 0 <= query["offset"] <= len(source["text"])
        ):
            return {"action": "read_context", "errorCode": "CONTEXT_ARCHIVE_QUERY_INVALID"}

        async def find():
            position = source["text"].find(query["find"], query["offset"])
            start = max(0, position - 320) if position >= 0 else 0
            end = min(len(source["text"]), start + MAX_PAGE) if position >= 0 else 0
            following = source["text"].find(query["find"], position + 1) if position >= 0 else -1
            return {
                **_page(query["source_id"], source, start, end, navigation=True),
                "matched": position >= 0,
                "match_offset": position if position >= 0 else None,
                "next_match_offset": following if following >= 0 else None,
            }

        return await gateway.tool_call(key, "TOOL", state["decision"], find)
    if (
        set(query) != {"profile", "source_id", "start", "end"}
        or query.get("profile") != PROFILE
        or type(query.get("source_id")) is not str
        or type(query.get("start")) is not int
        or type(query.get("end")) is not int
    ):
        return {"action": "read_context", "errorCode": "CONTEXT_ARCHIVE_QUERY_INVALID"}
    start, end = query["start"], query["end"]
    if source is None or not 0 <= start < end <= len(source["text"]) or end - start > MAX_PAGE:
        return {"action": "read_context", "errorCode": "CONTEXT_ARCHIVE_RANGE_DENIED"}

    async def retrieve():
        return _page(query["source_id"], source, start, end, navigation=working_set_enabled(state))

    return await gateway.tool_call(key, "TOOL", state["decision"], retrieve)


def coverage(pages):
    """A fresh receipt for an already seen interval is not semantic progress."""
    groups = {}
    for row in pages:
        if (
            row.get("schema_version") != POLICY
            or row.get("errorCode")
            or row.get("matched") is False
        ):
            continue
        groups.setdefault((row["source_id"], row["text_sha256"]), []).append(
            (row["start"], row["end"])
        )
    result = []
    for (source, digest), ranges in sorted(groups.items()):
        merged = []
        for start, end in sorted(ranges):
            if merged and start <= merged[-1][1]:
                merged[-1][1] = max(end, merged[-1][1])
            else:
                merged.append([start, end])
        result.append([source, digest, merged])
    return result
