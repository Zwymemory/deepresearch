"""The new source locator is strict; existing locator contracts remain byte-stable."""

import copy
import hashlib
import json
from pathlib import Path

import jsonschema
import pytest

SCHEMA_PATH = next(
    parent / "contracts/agent/v1/knowledge.schema.json"
    for parent in Path(__file__).resolve().parents
    if (parent / "contracts/agent/v1/knowledge.schema.json").is_file()
)
LOCATOR = json.loads(SCHEMA_PATH.read_text())["$defs"]["Evidence"]["properties"]["source"][
    "properties"
]["locator"]
SHA = "a" * 64


def test_window_extension_does_not_change_the_frozen_v0_contract():
    old = SCHEMA_PATH.parent.parent / 'v0/knowledge.schema.json'
    freeze = json.loads((old.parent / 'freeze.json').read_text())
    assert hashlib.sha256(old.read_bytes()).hexdigest() == freeze['file_sha256'][
        'contracts/agent/v0/knowledge.schema.json']
    old_locator = json.loads(old.read_text())['$defs']['Evidence']['properties']['source'][
        'properties']['locator']
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(window(), old_locator)


def window():
    return {
        "kind": "knowledge_document_window",
        "schema_version": "knowledge-window/1",
        "dataset_id": "dataset",
        "document_id": "document",
        "chunk_id": "target",
        "included_chunk_ids": ["target"],
        "included_chunks": [
            {
                "chunk_id": "target",
                "positions_sha256": SHA,
                "snapshot_start_codepoint": 0,
                "snapshot_end_codepoint": 10,
                "original_sha256": SHA,
            }
        ],
        "extent": "all_available_noncompiled_parsed_chunks",
        "document_chunk_total": 1,
        "start_chunk_index": 0,
        "end_chunk_index_exclusive": 1,
        "complete_available_parsed_document": True,
        "truncated": False,
        "separator": "\n\n",
        "snapshot_sha256": SHA,
        "raw_response_sha256": SHA,
    }


def test_complete_and_partial_locators_validate_without_relaxing_old_locator():
    jsonschema.validate(window(), LOCATOR)
    partial = window()
    partial.update(
        extent="target_outside_bounded_scan",
        start_chunk_index=None,
        end_chunk_index_exclusive=None,
        complete_available_parsed_document=False,
        truncated=True,
        document_chunk_total=1000,
    )
    jsonschema.validate(partial, LOCATOR)
    jsonschema.validate(
        {"kind": "knowledge_chunk", "dataset_id": "d", "document_id": "o", "chunk_id": "c"}, LOCATOR
    )


@pytest.mark.parametrize("key", list(window()))
def test_every_window_provenance_field_is_required(key):
    value = window()
    value.pop(key)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(value, LOCATOR)


@pytest.mark.parametrize(
    "change",
    [
        {"extra": "untrusted"},
        {"snapshot_sha256": "broken"},
        {"included_chunk_ids": []},
        {"included_chunk_ids": ["target", "target"]},
        {"included_chunk_ids": [str(i) for i in range(33)]},
        {"document_chunk_total": 0},
        {"start_chunk_index": 256},
        {"end_chunk_index_exclusive": 257},
        {"extent": "entire_uploaded_file"},
        {"schema_version": "knowledge-window/unknown"},
        {"separator": "invented explanation"},
    ],
)
def test_unknown_fields_and_bounded_provenance_are_rejected(change):
    value = window() | change
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(value, LOCATOR)


def test_per_chunk_proof_rejects_unbounded_positions_and_offsets():
    for change in (
        {"positions": [[1, 2, 3]]},
        {"snapshot_end_codepoint": 10001},
        {"positions_sha256": "broken"},
    ):
        value = copy.deepcopy(window())
        value["included_chunks"][0].update(change)
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(value, LOCATOR)


def test_old_locator_branches_match_static_prechange_witnesses():
    branches = [
        branch
        for branch in LOCATOR["oneOf"]
        if branch["properties"]["kind"]["const"] != "knowledge_document_window"
    ]
    actual = [
        hashlib.sha256(
            json.dumps(branch, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        for branch in branches
    ]
    assert actual == OLD_BRANCH_WITNESSES


OLD_BRANCH_WITNESSES = [
    "bb3eb2d81777c73e7fa88849c6a5a475dc0be4c05342e6f9f5dcbc66fc87b855",
    "433b51d4143678f5095a5243e2702bed164e60218440cf1037215b7bfb246b81",
    "83ad735725e71003160543b389944e09c1a80bb67062ac9c35e4e2626a8c053b",
    "7efec1ec4e5e54463c258ebc9159ec09d5577683288970e1303c2c0f305a138e",
]
