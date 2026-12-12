"""Version 4 has a shallower sibling coverage map and preserves old provider bytes."""

import copy
import hashlib
import json
from pathlib import Path

import httpx
import pytest

from deepresearch_workflow import evidence_coverage as coverage
from deepresearch_workflow.agent_model import OpenAIAgentModel
from deepresearch_workflow.agent_protocol import ModelRequest
from deepresearch_workflow.agent_verifier import FLAT_RELIABILITY_POLICY, flat_reliability_request
from deepresearch_workflow.evidence_check import canonical, sha
from deepresearch_workflow.evidence_quotes import KEYED_ENCODING, expand

from .test_agent_json_transport import envelope, json_settings
from .test_agent_verifier_reliability import mapped_response, scenario
from .test_evidence_coverage import fixture
from .test_learning_notes import learning_context


def flat_fixture(*args, **kwargs):
    request, wire, digest = fixture(*args, **kwargs)
    wire["factual_coverage"] = {
        identity: proposal.pop("factual_coverage") for identity, proposal in wire["claims"].items()
    }
    return request, wire, digest


def run_for(data, responses=None):
    return scenario(
        responses or [data[1]], fixture_data=data, reliability_policy=FLAT_RELIABILITY_POLICY
    )


async def test_four_siblings_have_exact_claim_keys_and_replay_with_full_raw_coverage():
    data = flat_fixture()
    run = run_for(data)
    first = await run.check()
    second = await run.check()
    assert first == second and len(run.calls) == 1
    request = run.calls[0]
    assert set(request.result_schema["required"]) == {
        "claims",
        "factual_coverage",
        "follow_up_actions",
        "planning_alignment",
    }
    properties = request.result_schema["properties"]
    assert properties["claims"]["required"] == properties["factual_coverage"]["required"]
    assert properties["factual_coverage"]["additionalProperties"] is False
    assert (
        "factual_coverage"
        not in properties["claims"]["properties"]["claim-controlled"]["properties"]
    )
    binding = next(iter(run.ledger.rows.values()))["result"]["request_binding"]
    raw = json.loads(binding["encoded_response"])
    assert raw["factual_coverage"]["claim-controlled"]["status"] == "complete"
    assert "factual_coverage" not in raw["claims"]["claim-controlled"]
    assert binding["factual_coverage_encoding"] == coverage.TOP_LEVEL_VERSION
    assert (
        hashlib.sha256(binding["encoded_response"].encode()).hexdigest()
        == binding["wire_response_sha256"]
    )
    native = expand(
        raw,
        data[0],
        data[2],
        encoding=KEYED_ENCODING,
        factual_coverage=True,
        coverage_encoding=coverage.TOP_LEVEL_VERSION,
    )
    assert native == first["proposal"]
    assert "factual_coverage" not in native
    assert "FOUR sibling top-level fields" in request.instruction
    assert "factual_coverage belongs OUTSIDE" in request.instruction
    assert "schema: claims, follow_up_actions and planning_alignment." not in request.instruction
    # The full illustrative skeleton itself is valid JSON, without repairing any response.
    example = coverage.enclosing_shape().split('{"claims":', 1)[1]
    parsed = json.loads('{"claims":' + example)
    assert set(parsed) == {"claims", "factual_coverage", "follow_up_actions", "planning_alignment"}


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_top",
        "missing_coverage_key",
        "extra_coverage_key",
        "nested_in_claim",
        "inside_plan",
        "coverage_array",
        "wrong_sibling",
        "extra_claim",
        "missing_relation",
    ],
)
async def test_missing_extra_or_misplaced_sibling_fields_are_not_native_evidence(mutation):
    data = flat_fixture()
    bad = copy.deepcopy(data[1])
    if mutation == "missing_top":
        bad.pop("factual_coverage")
    elif mutation == "missing_coverage_key":
        bad["factual_coverage"].pop("claim-controlled")
    elif mutation == "extra_coverage_key":
        bad["factual_coverage"]["foreign-claim"] = {"status": "complete", "unverified_parts": []}
    elif mutation == "nested_in_claim":
        bad["claims"]["claim-controlled"]["factual_coverage"] = bad.pop("factual_coverage")[
            "claim-controlled"
        ]
    elif mutation == "inside_plan":
        bad["planning_alignment"]["factual_coverage"] = bad.pop("factual_coverage")
    elif mutation == "coverage_array":
        bad["factual_coverage"] = list(bad["factual_coverage"].values())
    elif mutation == "wrong_sibling":
        bad["unverified_parts"] = bad.pop("factual_coverage")
    elif mutation == "extra_claim":
        bad["claims"]["foreign-claim"] = copy.deepcopy(bad["claims"]["claim-controlled"])
    else:
        bad["claims"]["claim-controlled"]["relations"].pop("evidence-controlled")
    run = run_for(data, [bad, data[1]])
    result = await run.check()
    assert result["verifier_repair"]["status"] == "VALIDATED"
    assert len(run.calls) == 2 and len(run.completions) == 1
    assert "REPAIR OUTER SHAPE" in run.calls[1].instruction
    assert all(len(request.instruction) <= 12000 for request in run.calls)
    failed, settled = run.ledger.rows.values()
    assert failed["result"] is None and settled["result"] is not None
    assert sum(row["usage"]["input_tokens"] for row in run.ledger.rows.values()) == 62


@pytest.mark.parametrize("status", ["partial", "uncertain"])
async def test_partial_flat_coverage_cannot_promote_but_contrary_source_is_preserved(status):
    data = flat_fixture(
        status,
        ["A named release adds an unverified recovery guarantee."],
        second_source="The original forbids preview deployments.",
        second_relation="refutes",
    )
    result = await run_for(data).check()
    relations = result["proposal"]["claims"][0]["relations"]
    assert [r["relation"] for r in relations] == ["insufficient", "refutes"]
    assert relations[0]["reason"] == coverage.INCOMPLETE_REASON
    assert relations[1]["quote"]["text"] == data[0]["evidence"][1]["snapshot"]["text"]
    assert result["factual_coverage"]["schema_version"] == coverage.TOP_LEVEL_VERSION
    assert result["gaps"] and result["follow_up_actions"]


async def test_flat_union_complete_preserves_each_original_quote_and_its_hash():
    data = flat_fixture(second_source="A retry preserves the same creation request.")
    result = await run_for(data).check()
    relations = result["proposal"]["claims"][0]["relations"]
    assert [r["relation"] for r in relations] == ["supports", "supports"]
    for relation, evidence in zip(relations, data[0]["evidence"], strict=True):
        quote = relation["quote"]
        assert quote["text"] == evidence["snapshot"]["text"]
        assert quote["sha256"] == hashlib.sha256(quote["text"].encode()).hexdigest()


async def test_unread_version_detail_is_partial_even_when_the_core_answer_is_supported():
    unsupported = "This project uses release 9.7.3 and migration series R31-R36."
    data = flat_fixture("partial", [unsupported])
    run = run_for(data)
    result = await run.check()
    assert result["proposal"]["claims"][0]["relations"][0]["relation"] == "insufficient"
    assert unsupported in result["follow_up_actions"][0]["query"]
    assert "Version/release identifiers" in run.calls[0].instruction
    assert "conversation history are leads only" in run.calls[0].instruction
    assert "applicability is not permission" in run.calls[0].instruction


async def test_actual_json_transport_rejects_extra_data_then_uses_one_accounted_shape_repair():
    data = flat_fixture()
    run = run_for(data)
    replies = [canonical(data[1]) + ',"follow_up_actions":[]', canonical(data[1])]
    calls = []

    def provider(req):
        calls.append(json.loads(req.content))
        return httpx.Response(
            200,
            json=envelope(
                replies[len(calls) - 1],
                usage={
                    "prompt_tokens": 31,
                    "completion_tokens": 17,
                },
            ),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        run.gateway.model = OpenAIAgentModel(json_settings(), client)
        result = await run.check()
        replay = await run.check()
    assert result == replay and len(calls) == 2
    assert result["verifier_repair"]["status"] == "VALIDATED"
    failed, repaired = run.ledger.rows.values()
    failure = failed["usage"]["model_failure"]
    assert failure["error_class"] == "result_json"
    assert failure["json_diagnostic"]["decoder_code"] == "extra_data"
    assert failure["json_diagnostic"]["structural_hint"] == "trailing_data"
    assert repaired["result"]["request_binding"]["repair_of"]
    assert len(run.completions) == 2


@pytest.mark.parametrize(
    "policy", ["memory-reliability/1", "memory-reliability/2", "memory-reliability/3"]
)
async def test_older_provider_wire_and_identity_are_byte_frozen_including_repair(policy):
    witnesses = json.loads(
        (Path(__file__).parent / "fixtures" / "verifier-policies123-wire-witness.json").read_text()
    )
    request, wire, digest = fixture()
    if policy != "memory-reliability/3":
        native = expand(wire, request, digest, encoding=KEYED_ENCODING, factual_coverage=True)
        for claim in native["claims"]:
            for relation in claim["relations"]:
                relation["quote"] = {"start_paragraph": 0, "end_paragraph": 0}
        wire = native if policy == "memory-reliability/1" else mapped_response(native)
    invalid = copy.deepcopy(wire)
    invalid["claims"] = [] if policy == "memory-reliability/1" else {}
    run = scenario([invalid, wire], fixture_data=(request, wire, digest), reliability_policy=policy)
    await run.check()
    adapter = OpenAIAgentModel(json_settings(), None)
    assert len(run.calls) == len(witnesses[policy]) == 2
    for request, witness in zip(run.calls, witnesses[policy], strict=True):
        prepared = adapter.prepare(request)
        assert hashlib.sha256(prepared.wire).hexdigest() == witness["wire_sha256"]
        assert hashlib.sha256(prepared.identity).hexdigest() == witness["identity_sha256"]
        assert (
            hashlib.sha256(request.instruction.encode()).hexdigest()
            == witness["instruction_sha256"]
        )


def full_capacity_followup_fixture():
    request, wire, _ = flat_fixture()
    context = request["original_context"]
    context.update(
        contract_version="agent-obligation-context/2",
        conversation_context=learning_context()["conversation_context"],
    )
    base_claim = request["claims"][0]
    base_source = request["evidence"][0]
    base_proposal = wire["claims"]["claim-controlled"]
    base_relation = base_proposal["relations"]["evidence-controlled"]
    request["claims"], request["evidence"] = [], []
    context["obligations"], context["claim_bindings"] = [], []
    wire["claims"], wire["factual_coverage"] = {}, {}
    for index in range(4):
        claim_id = ("claim-" + str(index) * 128)[:128]
        evidence_id = ("evidence-" + str(index) * 128)[:128]
        requirement_id = "requirement-" + str(index)
        request["claims"].append({**copy.deepcopy(base_claim), "claim_id": claim_id})
        source = copy.deepcopy(base_source)
        source["evidence_id"] = evidence_id
        request["evidence"].append(source)
        context["obligations"].append({"requirement_id": requirement_id})
        context["claim_bindings"].append(
            {
                "requirement_id": requirement_id,
                "criterion_id": "criterion-" + str(index),
                "claim_index": index,
            }
        )
        wire["claims"][claim_id] = {**copy.deepcopy(base_proposal), "relations": {}}
        wire["factual_coverage"][claim_id] = {"status": "complete", "unverified_parts": []}
    for proposal in wire["claims"].values():
        proposal["relations"] = {
            source["evidence_id"]: copy.deepcopy(base_relation) for source in request["evidence"]
        }
    context["constraints"][0]["requirement_ids"] = [
        row["requirement_id"] for row in context["obligations"]
    ]
    return request, wire, sha(canonical(request))


async def test_maximum_native_modern_followup_and_repair_keep_500_character_margin():
    data = full_capacity_followup_fixture()
    invalid = copy.deepcopy(data[1])
    invalid["factual_coverage"].pop(next(iter(invalid["factual_coverage"])))
    run = run_for(data, [invalid, data[1]])
    result = await run.check()
    assert result["verifier_repair"]["status"] == "VALIDATED"
    assert len(run.calls) == 2
    for request in run.calls:
        ModelRequest.model_validate(request.model_dump(by_alias=True))
        assert len(request.instruction) <= 11500
        assert "ALL three top-level keys" not in request.instruction
        assert "EXACT RESULT CARDINALITY" not in request.instruction
        assert "ALL 4 top-level keys: claims, factual_coverage" in request.instruction
        assert (
            "schema: claims, follow_up_actions and planning_alignment." not in request.instruction
        )


@pytest.mark.parametrize("protocol", ["evidence-check/1", "evidence-check/2"])
async def test_generic_protocol_shape_omits_unrequested_alignment_fields(protocol):
    request, wire, _ = flat_fixture()
    request["protocol_version"] = protocol
    request.pop("original_context")
    if protocol == "evidence-check/1":
        request.pop("investigation_id")
        request.pop("prior_relations")
    wire.pop("planning_alignment")
    wire["claims"]["claim-controlled"].pop("answer_alignment")
    wire["claims"]["claim-controlled"]["relations"]["evidence-controlled"].pop("source_alignment")
    run = run_for((request, wire, sha(canonical(request))))
    await run.check()
    instruction = run.calls[0].instruction
    skeleton = instruction.split('{"claims":', 1)[1]
    skeleton = json.loads('{"claims":' + skeleton)
    assert set(skeleton) == {"claims", "factual_coverage", "follow_up_actions"}
    assert "answer_alignment" not in skeleton["claims"]["CLAIM_ID"]
    assert "source_alignment" not in skeleton["claims"]["CLAIM_ID"]["relations"]["EVIDENCE_ID"]
    assert "THREE sibling top-level fields" in instruction
    assert "schema: claims, factual_coverage and follow_up_actions." in instruction


async def test_zero_source_syntax_example_does_not_invent_an_evidence_slot():
    request, wire, _ = flat_fixture("uncertain", ["No original is available for this claim."])
    request["evidence"] = []
    wire["claims"]["claim-controlled"]["relations"] = {}
    run = run_for((request, wire, sha(canonical(request))))
    await run.check()
    instruction = run.calls[0].instruction
    skeleton = json.loads('{"claims":' + instruction.split('{"claims":', 1)[1])
    assert skeleton["claims"]["CLAIM_ID"]["relations"] == {}


@pytest.mark.parametrize("learning_tail", [False, True])
async def test_cardinality_compaction_preserves_all_unrelated_semantic_tail(learning_tail):
    run = run_for(flat_fixture())
    await run.check()
    tail = "\nSENTINEL: original quote, teaching and semantic restrictions remain in force."
    if learning_tail:
        tail = "\nLEARNING CONTEXT: keep the entire original history boundary." + tail
    instruction = (
        "Prefix semantic restriction.\nEXACT RESULT CARDINALITY: redundant long ID list. "
        "Missing support must be explicit; do not manufacture support to fill a row." + tail
    )
    request = run.calls[0].model_copy(update={"instruction": instruction})
    compacted = flat_reliability_request(request)
    assert "Prefix semantic restriction." in compacted.instruction
    assert tail in compacted.instruction
    assert "EXACT RESULT CARDINALITY:" not in compacted.instruction
