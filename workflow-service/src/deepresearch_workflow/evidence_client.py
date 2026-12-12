"""Calls B's authenticated evidence protocol; all verifier requests use A's ledger."""

from __future__ import annotations

import hashlib

from .agent_budget import canonical
from .agent_decision_instruction import CHECK_CAPACITY_POLICIES, POLICY_VERSION, SUPPORTED_POLICIES
from .agent_protocol import ModelRequest
from .graph import ModelCallError, WorkflowExecutionError


class HttpEvidenceBackend:
    def __init__(self, *, client, java_base_url, service_tokens):
        self.client, self.base, self.tokens = client, java_base_url.rstrip("/"), service_tokens

    def identifiers(self, state, task, call_id):
        return {
            "project_id": state["context_snapshot"]["agent_scope"]["project_id"],
            "run_id": state["run_id"],
            "task_id": task["task_id"],
            "call_id": call_id,
            "claim_token": state["claim_token"],
        }

    async def post(self, path, payload):
        response = await self.client.post(
            self.base + path,
            json=payload,
            headers={"Authorization": self.tokens.authorization_header()},
            timeout=30,
        )
        if response.status_code >= 400:
            # Stable rejection is an observation; the ledger handles transport ambiguity.
            try:
                code = response.json().get("errorCode") or response.json().get("code")
            except Exception:
                code = None
            return {
                "errorCode": code
                if isinstance(code, str) and len(code) <= 64
                else "EVIDENCE_REQUEST_REJECTED"
            }
        value = response.json()
        if not isinstance(value, dict):
            raise WorkflowExecutionError(
                "证据服务返回格式错误", error_code="EVIDENCE_PROTOCOL_INVALID"
            )
        return value

    async def read(self, state, task, call_id, source_id):
        from .project_auto_evidence import read_parent

        parent = read_parent(state, task, call_id, source_id)
        data = await self.post(
            "/internal/agent/evidence/read",
            {"identifiers": self.identifiers(state, task, call_id), "source_id": source_id,
             **({"section": state["decision"]["source_section"]}
                if state.get("decision", {}).get("source_section") else {}),
             **({"parent_receipt_id": parent} if parent is not None else {})},
        )
        if data.get("errorCode"):
            return data
        if data.get("record_type") != "Evidence":
            raise WorkflowExecutionError(
                "原文读取缺少 Evidence", error_code="EVIDENCE_PROTOCOL_INVALID"
            )
        return {"records": [data]}

    async def authorize_tool_result(self, state, task, call_id, receipt):
        from .project_check_payload import enabled, packed

        def denied():
            return WorkflowExecutionError("CHECK result authorization unavailable",
                                          error_code="CHECK_TOOL_RESULT_AUTHORIZATION_DENIED")

        if not enabled(state) or not packed(receipt) or receipt.get("run_id") != state["run_id"]:
            raise denied()
        try:
            result = receipt["result"]
            identity = {key: result[key] for key in ("check_id", "investigation_id")}
            hashes = {key: result["verification"][key]
                      for key in ("request_sha256", "response_sha256")}
            hashes.update({key: receipt[key] for key in ("result_sha256", "records_sha256")})
        except (TypeError, KeyError):
            raise denied() from None
        metadata = await self.post("/internal/agent/evidence/investigations", {
            "identifiers": self.identifiers(state, task, call_id), **identity,
        })
        if metadata != {**identity, **hashes, "status": "COMPLETED"}:
            raise denied()

    async def check(self, state, task, call_id, claims, gateway):
        policy = state.get("instruction_policy")
        if policy is not None and policy not in SUPPORTED_POLICIES:
            raise WorkflowExecutionError(
                "Agent instruction policy unknown",
                error_code="AGENT_INSTRUCTION_POLICY_INVALID",
            )
        identifiers = self.identifiers(state, task, call_id)
        current = state.get("packet", {})
        investigation_id = current.get("investigation_id")
        if investigation_id:
            current = await self.post(
                "/internal/agent/evidence/investigations",
                {"identifiers": identifiers, "investigation_id": investigation_id},
            )
            if current.get("errorCode"):
                return current
        parent = current.get("check_id")
        round_number = current.get("dispute_round", -1) + 1
        if round_number > 2:
            return {"gaps": ["争议补查上限已到"], "errorCode": "DISPUTE_LIMIT"}
        original = current.get("claim_specs")
        if original and canonical(original) != canonical(claims):
            return {"gaps": ["补查必须保持原结论的适用条件"], "errorCode": "CLAIM_SCOPE_CHANGED"}
        available = {e["evidence_id"] for e in state.get("evidence", [])}
        selected = (
            state.get("selected_evidence_ids") or task.get("evidence_ids") or sorted(available)
        )
        # Keep selection explicit and task-local. The supplement preflight and B
        # compare the prior CHECK input, never all unrelated evidence in this run.
        from . import evidence_supplement
        if evidence_supplement.enabled(state):
            selected = evidence_supplement.selected_ids(
                state, task, state.get("selected_evidence_ids")
            )
        if set(selected) - available:
            return {"errorCode": "EVIDENCE_NOT_IN_CURRENT_RUN"}
        # Explicitly carry prior contrary material. B independently computes this
        # set from its immutable check chain, so a client cannot omit it.
        evidence_ids = list(dict.fromkeys([*current.get("required_evidence_ids", []), *selected]))
        # B persists capacity failures. Rejecting locally would let a later
        # subset erase newly encountered material from the authoritative report.
        prepared = await self.post(
            "/internal/agent/evidence/checks/prepare",
            {
                "identifiers": identifiers,
                "claims": claims,
                "evidence_ids": evidence_ids,
                "dispute_round": round_number,
                "parent_check_id": parent,
                "investigation_id": investigation_id,
                **(
                    {
                        "claims_contract": state["claims_contract"],
                        "requirements_ref": state["original_requirements"]["manifest_sha256"],
                        "claim_references": [
                            {k: r[k] for k in ("requirement_id", "criterion_id")}
                            for r in state["claim_references"]
                        ],
                    }
                    if state.get("claims_contract") == "agent-obligation-claims/1"
                    else {}
                ),
            },
        )
        if prepared.get("errorCode"):
            return prepared
        repair_metadata = {}
        coverage_metadata = {}
        if prepared["requires_model"]:
            from .agent_verifier import (
                CALIBRATED_RELIABILITY_POLICY,
                ENTAILMENT_RELIABILITY_POLICY,
                FLAT_RELIABILITY_POLICY,
                GROUNDED_RELIABILITY_POLICY,
                KEYED_RELIABILITY_POLICY,
                MINIMAL_RELIABILITY_POLICY,
                PROJECT_REPAIR_PAYLOAD_POLICY,
                RECOVERABLE_RELIABILITY_POLICY,
                RELIABILITY_POLICIES,
                SOURCE_FIRST_RELIABILITY_POLICY,
                TEXT_ONLY_RELIABILITY_POLICY,
                reliability_request,
                repair_request,
            )

            # B owns the request builder/parser. Absence is a visible integration error.
            from .evidence_check import (
                PROJECT_PAYLOAD_POLICY,
                checked_request,
                parse_verifier_response,
                response_schema,
                verifier_instruction,
            )
            from .project_check_payload import enabled as payload_capacity_enabled

            if (prepared['request'].get('protocol_version') == 'evidence-check/4'
                    and state.get('context_snapshot', {}).get('code_workspace_binding', {}).get(
                        'evidence_capacity_policy') != 'project-evidence-capacity/1'):
                raise WorkflowExecutionError('Expanded check does not match frozen policy',
                                             error_code='EVIDENCE_PROTOCOL_INVALID')
            payload_policy = PROJECT_PAYLOAD_POLICY if payload_capacity_enabled(state) else None
            repair_policy = (payload_policy == PROJECT_PAYLOAD_POLICY
                and prepared["request"].get("protocol_version") == "evidence-check/4"
                and state["context_snapshot"]["code_workspace_binding"].get("check_repair_policy")
                == PROJECT_REPAIR_PAYLOAD_POLICY)
            checked_request(prepared["request"], prepared["request_sha256"],
                            payload_policy=payload_policy)
            request = ModelRequest(
                name="EvidenceCheck",
                instruction=verifier_instruction(prepared["request"]),
                payload=prepared["request"],
                schema=response_schema(prepared["request"]),
                max_output_tokens=4096 if policy in CHECK_CAPACITY_POLICIES else 1024,
                request_binding={
                    "check_id": prepared["check_id"],
                    "request_sha256": prepared["request_sha256"],
                    **({"instruction_policy": policy} if policy in CHECK_CAPACITY_POLICIES else {}),
                    **(
                        {"project_check_payload_capacity_policy": payload_policy}
                        if payload_policy
                        else {}
                    ),
                    **(
                        {"project_check_repair_policy": PROJECT_REPAIR_PAYLOAD_POLICY}
                        if repair_policy
                        else {}
                    ),
                },
            )
            if (
                state.get("context_snapshot", {})
                .get("project_summary_policy", {})
                .get("projection_encoding")
                == "shared-context-values/1"
            ):
                request = request.model_copy(
                    update={
                        "instruction": request.instruction
                        + "\nJSON outer shape (empty arrays illustrate syntax only; include "
                        "EVERY requested claim row in the actual result): "
                        '{"claims": [], "follow_up_actions": [], "planning_alignment": '
                        '{"status": "complete", "reason": "Explain the plan assessment"}}. '
                        "The three fields belong to the SAME top-level object. Close the "
                        "claims array with ] before follow_up_actions; close the outer object "
                        "with } ONLY after planning_alignment. Do not emit standalone claim "
                        "objects or separate objects for follow-up actions. "
                        "JSON syntax: return exactly ONE enclosing object. Put all claim "
                        "rows inside its claims array; never append another object or a comma "
                        "after the enclosing object. Escape embedded double quotes, backslashes "
                        "and newlines inside quote strings. Preserve the decoded exact source "
                        "text; JSON escaping must not change the quotation. "
                        "planning_alignment assesses only whether the frozen plan contains ALL "
                        "original substantive questions and classifies source/output constraints "
                        "correctly. Do not mark the PLAN incomplete merely because the currently "
                        "read evidence supports only some criteria, because few sources were "
                        "read, or because some claims lack support. Report those evidence gaps "
                        "through relations, answer_alignment, source_alignment and follow-ups. "
                        "A genuinely omitted question, lost condition or misclassified "
                        "citation/output instruction still makes planning_alignment incomplete. "
                        "Judge every explicitly named failure condition separately: process "
                        "restart is not client connection/stream recovery. Model/tool attempt "
                        "reservation and replay do not alone establish idempotent creation of "
                        "a research task/run. Reject a claim that substitutes those adjacent "
                        "behaviors for the original requested behavior unless read originals "
                        "explicitly establish that relationship.",
                        "request_binding": {
                            **request.request_binding,
                            "context_encoding": "shared-context-values/1",
                        },
                    }
                )
                evidence_ids = [e["evidence_id"] for e in prepared["request"]["evidence"]]
                request = request.model_copy(
                    update={
                        "instruction": request.instruction
                        + f"\nFor EACH claim, relations must contain exactly {len(evidence_ids)} "
                        f"rows, one for EACH evidence_id in {canonical(evidence_ids)}. "
                        "Do not assign just one source to a claim and omit the other selected "
                        "sources. For an irrelevant source include an insufficient relation "
                        "with an exact complete paragraph. Keep reasons concise."
                    }
                )
            model_id = (
                "model:agent:check-"
                + hashlib.sha256(prepared["check_id"].encode()).hexdigest()[:32]
            )
            compact_quotes = policy == POLICY_VERSION
            reliability_policy = state.get("context_snapshot", {}).get("memory_reliability_policy")
            reliability = policy == POLICY_VERSION and reliability_policy in RELIABILITY_POLICIES
            factual_coverage = reliability and reliability_policy in {
                GROUNDED_RELIABILITY_POLICY, FLAT_RELIABILITY_POLICY,
                CALIBRATED_RELIABILITY_POLICY, RECOVERABLE_RELIABILITY_POLICY,
                ENTAILMENT_RELIABILITY_POLICY,
                MINIMAL_RELIABILITY_POLICY,
                SOURCE_FIRST_RELIABILITY_POLICY,
                TEXT_ONLY_RELIABILITY_POLICY,
            }
            coverage_encoding = None
            if factual_coverage:
                from . import evidence_coverage

                coverage_encoding = (
                    evidence_coverage.TOP_LEVEL_VERSION
                    if reliability_policy in {
                        FLAT_RELIABILITY_POLICY, CALIBRATED_RELIABILITY_POLICY,
                        RECOVERABLE_RELIABILITY_POLICY,
                        ENTAILMENT_RELIABILITY_POLICY,
                        MINIMAL_RELIABILITY_POLICY,
                        SOURCE_FIRST_RELIABILITY_POLICY,
                        TEXT_ONLY_RELIABILITY_POLICY,
                    }
                    else evidence_coverage.VERSION
                )
            if compact_quotes:
                from . import evidence_quotes

                quote_encoding = (
                    evidence_quotes.KEYED_ENCODING
                    if reliability_policy in {
                        KEYED_RELIABILITY_POLICY, GROUNDED_RELIABILITY_POLICY,
                        FLAT_RELIABILITY_POLICY,
                        CALIBRATED_RELIABILITY_POLICY,
                        RECOVERABLE_RELIABILITY_POLICY,
                        ENTAILMENT_RELIABILITY_POLICY,
                        MINIMAL_RELIABILITY_POLICY,
                        SOURCE_FIRST_RELIABILITY_POLICY,
                        TEXT_ONLY_RELIABILITY_POLICY,
                    }
                    else evidence_quotes.encoding_for(prepared["request"])
                )
                request = request.model_copy(
                    update={
                        "payload": evidence_quotes.model_payload(
                            prepared["request"],
                            prepared["request_sha256"],
                            encoding=quote_encoding,
                            payload_policy=payload_policy,
                        ),
                        "result_schema": evidence_quotes.model_schema(
                            prepared["request"],
                            encoding=quote_encoding,
                            factual_coverage=factual_coverage,
                            coverage_encoding=coverage_encoding,
                        ),
                        "instruction": evidence_quotes.instruction(
                            verifier_instruction(prepared["request"]),
                            prepared["request"],
                            encoding=quote_encoding,
                        )
                        + "\nplanning_alignment assesses the frozen plan, not whether every "
                        "obligation has already been checked. Evidence gaps belong in the "
                        "individual relations and alignments. Return one enclosing JSON object.",
                        "request_binding": {
                            **request.request_binding,
                            "evidence_quote_encoding": quote_encoding,
                        },
                    }
                )
            if reliability:
                request = reliability_request(request, policy=reliability_policy)
            from .project_check_partition import partition_notice
            request = partition_notice(request, prepared['request'], state)

            async def invoke_verifier(key, verifier_request):
                if compact_quotes:

                    def expand(value):
                        return evidence_quotes.expand(
                            value, prepared["request"], prepared["request_sha256"],
                            encoding=quote_encoding,
                            factual_coverage=factual_coverage,
                            coverage_encoding=coverage_encoding,
                            payload_policy=payload_policy,
                        )

                    return await gateway.model_call(
                        key, "CHECK", verifier_request, expand, canonicalize=expand
                    )
                return await gateway.model_call(
                    key,
                    "CHECK",
                    verifier_request,
                    lambda value: parse_verifier_response(
                        canonical(value), prepared["request"], prepared["request_sha256"],
                        payload_policy=payload_policy,
                    ),
                )

            def terminal_failure(failed):
                non_retryable = (
                    isinstance(failed, ModelCallError) and failed.retryable is False
                ) or failed.error_code == "AGENT_MODEL_NOT_RETRYABLE"
                return policy in CHECK_CAPACITY_POLICIES and non_retryable

            try:
                result = await invoke_verifier(model_id, request)
            except WorkflowExecutionError as failed:
                if not terminal_failure(failed):
                    raise
                read_failure = getattr(gateway, "recorded_check_failure", None)
                failure = (
                    await read_failure(model_id)
                    if reliability and callable(read_failure)
                    else None
                )
                if failure is not None:
                    # A separate deterministic identity preserves the original UNKNOWN
                    # fence and accounts for both calls. On resume the stored failure
                    # produces the same repair bytes; a settled repair replays normally.
                    original_model_id = model_id
                    model_id = original_model_id + "-repair-1"
                    request = repair_request(request, failure, original_model_id)
                    repair_metadata = {
                        "verifier_repair": {
                            "status": "FAILED",
                            "original_model_call_id": original_model_id,
                            "repair_model_call_id": model_id,
                        }
                    }
                    try:
                        result = await invoke_verifier(model_id, request)
                    except WorkflowExecutionError as repair_failed:
                        if not terminal_failure(repair_failed):
                            raise
                        failed = repair_failed
                    else:
                        failed = None
                        repair_metadata["verifier_repair"]["status"] = "VALIDATED"
                # The MODEL receipt remains UNKNOWN with its measured usage. A
                # settled TOOL receipt makes this terminal observation replayable.
                if failed is not None:
                    error_code = failed.error_code
                    if (
                        reliability
                        and error_code == "AGENT_MODEL_NOT_RETRYABLE"
                        and callable(read_failure)
                        and await read_failure(model_id) is not None
                    ):
                        error_code = "MODEL_SCHEMA_INVALID"
                    return {
                        "errorCode": error_code,
                        "non_retryable_check": True,
                        "check_call_id": call_id,
                        "check_id": prepared["check_id"],
                        "model_call_id": model_id,
                        "investigation_id": prepared.get("investigation_id"),
                        "request_sha256": prepared["request_sha256"],
                        "gaps": ["核查模型结果不可用且不可重试"],
                        **repair_metadata,
                    }
            if factual_coverage:
                from . import evidence_coverage

                coverage_metadata = evidence_coverage.observation(
                    evidence_quotes.replay_wire(result), prepared["request"],
                    coverage_encoding=coverage_encoding,
                )
            checked = await self.post(
                "/internal/agent/evidence/checks/complete",
                {
                    "identifiers": identifiers,
                    "check_id": prepared["check_id"],
                    "model_call_id": model_id,
                    "response": result.value,
                },
            )
        else:
            checked = prepared["immediate_result"]
        if checked.get("errorCode"):
            return checked
        check_ids = list(dict.fromkeys([*current.get("check_ids", []), prepared["check_id"]]))
        packet = await self.post(
            "/internal/agent/evidence/packets", {"identifiers": identifiers, "check_ids": check_ids}
        )
        if packet.get("errorCode"):
            return packet
        return {
            **checked,
            **repair_metadata,
            **(
                {
                    "factual_coverage": coverage_metadata["factual_coverage"],
                    "follow_up_actions": [
                        *coverage_metadata["follow_up_actions"],
                        *checked.get("follow_up_actions", []),
                    ],
                }
                if coverage_metadata else {}
            ),
            "packet_id": packet["packet_id"],
            "check_id": prepared["check_id"],
            "check_ids": check_ids,
            "dispute_round": round_number,
            "claim_specs": claims,
            "investigation_id": prepared.get("investigation_id"),
            "required_evidence_ids": prepared.get("required_evidence_ids", evidence_ids),
            "gaps": [*packet.get("gaps", []), *coverage_metadata.get("gaps", [])],
        }

    async def publish(self, state, task, call_id, decision):
        return await self.post(
            "/internal/agent/publication",
            {"identifiers": self.identifiers(state, task, call_id)},
        )
