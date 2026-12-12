"""New contract through random-port native HTTP/SQL; all verifier I/O is substituted."""

import asyncio
import copy
import json
import os
import traceback
from datetime import UTC, datetime, timedelta

import httpx
from anyio import Path
from langgraph.checkpoint.memory import InMemorySaver
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from quote_wire import check_wire, original_quote

from deepresearch_workflow.agent_budget import SqlAgentLedger
from deepresearch_workflow.agent_completion import ensure_criteria
from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION
from deepresearch_workflow.agent_obligations import (
    CLAIMS_VERSION,
    CONTINUATION_VERSION,
    PLANNER_VERSION,
)
from deepresearch_workflow.agent_protocol import AgentRunBudget, AgentTask, ModelResult
from deepresearch_workflow.agent_question_segments import question_segments
from deepresearch_workflow.agent_requirements import bind_requirements, freeze_requirements
from deepresearch_workflow.agent_runtime import AutonomousResearchGraph
from deepresearch_workflow.domain import ToolEvidence, ToolExecutionResult
from deepresearch_workflow.evidence_client import HttpEvidenceBackend
from deepresearch_workflow.ports import RepositoryEventSink
from deepresearch_workflow.repository import PostgresWorkflowRepository

RELIABILITY_MODES = {"obligations-reliability", "obligations-reliability7",
                     "obligations-reliability8", "obligations-reliability9",
                     "obligations-reliability10"}


class Tokens:
    def __init__(self, header):
        self.header = header

    def authorization_header(self):
        return self.header


class Verifier:
    def __init__(self, cfg):
        self.cfg, self.calls = cfg, []

    async def invoke(self, request):
        try:
            return await self.controlled_invoke(request)
        except Exception as failure:
            frame = traceback.extract_tb(failure.__traceback__)[-1]
            print(json.dumps({"controlled_verifier_error": {
                "type": type(failure).__name__, "line": frame.lineno}}), flush=True)
            raise

    async def controlled_invoke(self, request):
        self.calls.append(request)
        cfg = self.cfg
        if cfg["mode"] == "obligations-reliability8" and request.name == "AgentDecision":
            assert request.request_binding["memory_reliability_policy"] == "memory-reliability/8"
            if not request.payload.get("original_requirements"):
                assert request.request_binding["planning_scope_policy"] == "requested-goals-only/1"
                assert request.payload["current_work_summary"]["goal_minimality"][
                    "trusted_as_evidence"] is False
        if (cfg["mode"] in {"obligations-reliability9", "obligations-reliability10"}
                and request.name == "AgentDecision"):
            assert request.request_binding["memory_reliability_policy"] == (
                "memory-reliability/10" if cfg["mode"] == "obligations-reliability10"
                else "memory-reliability/9")
            if not request.payload.get("original_requirements"):
                assert request.request_binding["requirement_text_policy"] == (
                    "question-span-literal/1")
                assert request.request_binding["planning_scope_policy"] == "requested-goals-only/2"
        if (
            request.name == "AgentDecision"
            and self.cfg["mode"].startswith("obligations-auto")
            and request.payload.get("original_requirements")
        ):
            payload = request.payload
            fields = {
                "planner_contract": PLANNER_VERSION,
                "claims_contract": CLAIMS_VERSION,
                "continuation_contract": CONTINUATION_VERSION,
                "requirements_ref": payload["original_requirements"]["manifest_sha256"],
            }
            unread = [
                c
                for c in payload["candidates"]
                if c["source_id"] not in {e["source"]["source_id"] for e in payload["evidence"]}
            ]
            if unread:
                value = {
                    **fields,
                    "action": "read_source",
                    "source_id": unread[-1]["source_id"],
                    "reason": "Read authorized current candidate",
                }
            elif (
                cfg["mode"] == "obligations-auto-mixed"
                and "web" not in payload["actual_read_source_kinds"]
            ):
                assert payload["actual_read_source_kinds"] == ["knowledge"]
                assert payload["candidates"][0]["origin"]["tool"] == "kb_search"
                value = {
                    **fields,
                    "action": "search",
                    "tool": "web_search",
                    "query": "Missing original web policy",
                    "reason": "Knowledge read does not cover the requested web original",
                }
            elif payload["observations"][-1].get("action") == "check_claims":
                value = {
                    **fields,
                    "action": "search",
                    "tool": "kb_search",
                    "query": "Original source policy exact named original",
                    "reason": "Wrong named source requires changed targeted search",
                }
            else:
                bindings = {
                    b["criterion_id"]: b["requirement_id"] for b in payload["requirement_bindings"]
                }
                task = payload["tasks"][0]
                texts = {
                    self.cfg["criteria"][0]: "Document version is 2.0.",
                    self.cfg["criteria"][1]: "Version 2.0 allows 100 requests per minute.",
                }
                value = {
                    **fields,
                    "action": "check_claims",
                    "task_id": task["task_id"],
                    "reason": "Check referenced answers with actual originals",
                    "claims": [
                        {
                            "text": texts[c["text"]],
                            "criterion_id": c["criterion_id"],
                            "requirement_id": bindings[c["criterion_id"]],
                        }
                        for c in task["criteria"]
                    ],
                }
        elif (request.name == "AgentDecision" and cfg["mode"] in RELIABILITY_MODES
              and request.payload.get("original_requirements")):
            fields = {"planner_contract": PLANNER_VERSION, "claims_contract": CLAIMS_VERSION,
                      "continuation_contract": CONTINUATION_VERSION,
                      "requirements_ref": request.payload["original_requirements"][
                          "manifest_sha256"]}
            bindings = {b["criterion_id"]: b["requirement_id"]
                        for b in request.payload["requirement_bindings"]}
            task = request.payload["tasks"][0]
            texts = ["Document version is 2.0. Unrequested billing is conservatively estimated.",
                     "Version 2.0 allows 100 requests per minute. Renewal failure proves expiry."]
            claims = [{"text": text, "criterion_id": c["criterion_id"],
                       "requirement_id": bindings[c["criterion_id"]]}
                      for text, c in zip(texts, task["criteria"], strict=True)]
            first = sum(r.name == "AgentDecision" for r in self.calls) == 2
            value = {**fields, "action": "check_claims", "task_id": task["task_id"],
                     "claims": claims * 3 if first else claims,
                     "reason": "Controlled overbound draft then one format repair"}
            assert request.max_output_tokens == 2048
            assert request.result_schema["properties"]["claims"]["maxItems"] == 4
        elif request.name == "ClaimDraftCuration":
            assert cfg["mode"] in RELIABILITY_MODES
            assert request.max_output_tokens == 1024
            assert "current_originals" in request.payload
            value = {"claims": {"0": "Document version is 2.0.",
                                "1": "Version 2.0 allows 100 requests per minute."},
                     "removed_optional_parts": {"0": ["Unrequested billing estimate"],
                                                "1": ["Unsupported inverse implication"]},
                     "still_required_gaps": {"0": [], "1": []}}
            if cfg["mode"] in {"obligations-reliability9", "obligations-reliability10"}:
                assert all("claim" not in d and "text" not in d for d in request.payload["drafts"])
                assert all("required_question" in d and "claim_scope" in d
                           for d in request.payload["drafts"])
                value["removed_optional_parts"] = {"0": [], "1": []}
            if cfg["mode"] == "obligations-reliability10":
                assert set(request.result_schema["properties"]) == {"claims"}
                value = {"claims": value["claims"]}
        elif (request.name == "AgentDecision" and cfg["mode"] == "obligations-reference"
              and request.payload.get("original_requirements")):
            retry, = request.payload["current_work_summary"]["retry_investigations"]
            value = {"planner_contract": PLANNER_VERSION, "claims_contract": CLAIMS_VERSION,
                     "continuation_contract": CONTINUATION_VERSION,
                     "requirements_ref": request.payload["original_requirements"][
                         "manifest_sha256"],
                     "action": "check_claims", "task_id": retry["task_id"],
                     "investigation_id": retry["investigation_id"], "claims": [],
                     "criterion_bindings": [], "reason": "Retry the exact native claim group"}
        elif request.name == "AgentDecision":
            units = question_segments(cfg["objective"])["segments"]
            unknown = {
                "status": "unknown",
                "value": None,
                "reason": "Not independently established",
            }
            value = {
                "planner_contract": PLANNER_VERSION,
                "claims_contract": CLAIMS_VERSION,
                "action": "read_source",
                "task_id": "task-main",
                "source_id": "source-managed",
                "reason": "Controlled initial declaration and authorized existing candidate",
                "obligations": [
                    {
                        "text": text,
                        "kind": "factual",
                        "segment_ids": [units[i + 1]["segment_id"]],
                        "applicability": {
                            "subject": "API limits",
                            "version": {"status": "known", "value": "2.0"},
                            "valid_at": unknown,
                            "conditions": [],
                        },
                    }
                    for i, text in enumerate(cfg["criteria"])
                ],
                "constraints": [
                    {
                        "role": "source",
                        "segment_ids": [units[0]["segment_id"]],
                        "obligation_indices": [0, 1],
                    },
                    {
                        "role": "output",
                        "segment_ids": [units[3]["segment_id"]],
                        "obligation_indices": [0, 1],
                    },
                ],
            }
            if cfg["mode"] == "obligations-partition":
                value["constraints"][0]["role"] = "output"
            if cfg["mode"].startswith("obligations-auto"):
                value.pop("source_id")
                value.pop("task_id")
                value.update(action="search", tool="kb_search", query="Original source policy")
        else:
            assert (
                request.name == "EvidenceCheck"
                and request.payload["protocol_version"] == (
                    "evidence-check/4" if cfg["mode"].startswith("obligations-capacity-")
                    else "evidence-check/3")
            )
            assert request.payload["original_context"]["question"] == cfg["objective"]
            if cfg["mode"].startswith("obligations-capacity-"):
                assert len(request.payload["evidence"]) == cfg["source_count"]
                if sum(r.name == "EvidenceCheck" for r in self.calls) == 2:
                    assert len(request.payload["prior_relations"]) == (
                        cfg["source_count"] if cfg["mode"].endswith("-uncovered")
                        else 2 * cfg["source_count"])
                    if not cfg["mode"].endswith("-uncovered"):
                        assert any(
                            p["relation"] == "refutes" for p in request.payload["prior_relations"]
                        )
            async with httpx.AsyncClient() as viewer:
                pending = await viewer.get(
                    cfg["url"] + "/api/research/workflows/" + cfg["run"] + "/evidence",
                    headers={"Authorization": cfg["viewer_token"]},
                )
            assert pending.status_code == 200, pending.text
            assert pending.json()["availability"] == "RECORDED_INCOMPLETE"
            assert any(c["status"] == "AWAITING_MODEL" for c in pending.json()["checks"])
            relabel_prior = (cfg["mode"].startswith("obligations-capacity-")
                             and not cfg["mode"].endswith("-uncovered")
                             and sum(r.name == "EvidenceCheck" for r in self.calls) == 2)
            proposals = []
            for claim in request.payload["claims"]:
                answer = "answers"
                if cfg["mode"] == "obligations-irrelevant":
                    answer = "irrelevant"
                elif cfg["mode"] == "obligations-absence":
                    answer = "absence_only"
                elif (cfg["mode"].endswith("-uncovered")
                      and "per minute" in claim["text"]):
                    answer = "unresolved"
                proposals.append(
                    {
                        "claim_id": claim["claim_id"],
                        "answer_alignment": answer,
                        "limitations": [],
                        "relations": [
                            {
                                "evidence_id": e["evidence_id"],
                                "relation": "refutes"
                                if (
                                    cfg["mode"].startswith("obligations-capacity-")
                                    and not relabel_prior
                                    and e["source"]["source_id"] == "source-capacity-5"
                                    and "per minute" in claim["text"]
                                )
                                else "supports",
                                "quote": original_quote(e),
                                "reason": ("Controlled exact original assessment. " * 20)
                                if cfg["mode"] == "obligations-auto-mixed"
                                else "Controlled exact original assessment",
                                "source_alignment": "wrong_source"
                                if cfg["mode"] == "obligations-source"
                                or e["source"]["source_id"] == "source-managed-wrong"
                                or (
                                    relabel_prior
                                    and e["source"]["source_id"] == "source-capacity-5"
                                    and "per minute" in claim["text"]
                                )
                                else "qualifies",
                            }
                            for e in request.payload["evidence"]
                        ],
                    }
                )
            value = {
                "claims": proposals,
                "follow_up_actions": [],
                "planning_alignment": {
                    "status": "incomplete"
                    if cfg["mode"] == "obligations-partition"
                    else "complete",
                    "reason": ("Controlled full original question classification. " * 18)
                    if cfg["mode"] == "obligations-auto-mixed"
                    else "Controlled full original question classification",
                },
            }
        if request.name == "EvidenceCheck":
            value = check_wire(value, request.payload)
            if cfg["mode"] in {"obligations-reference", *RELIABILITY_MODES}:
                first = sum(r.name == "EvidenceCheck" for r in self.calls) == 1
                value["factual_coverage"] = {
                    identity: {"status": "partial" if first and cfg["mode"] ==
                               "obligations-reference" else "complete",
                               "unverified_parts": ["Controlled initial assessment pending"]
                               if first and cfg["mode"] == "obligations-reference" else []}
                    for identity in value["claims"]
                }
        if request.name == "EvidenceCheck" and cfg["mode"] == "obligations-auto-mixed":
            assert request.max_output_tokens == 4096 and len(json.dumps(value)) > 4096
            return ModelResult(value=value, input_tokens=30, output_tokens=1536)
        return ModelResult(value=value, input_tokens=30, output_tokens=30)


class BoundaryBackend(HttpEvidenceBackend):
    async def check(self, state, task, call_id, claims, gateway):
        try:
            return await self.controlled_check(state, task, call_id, claims, gateway)
        except Exception as failure:
            frame = traceback.extract_tb(failure.__traceback__)[-1]
            print(json.dumps({"controlled_backend_error": {
                "type": type(failure).__name__, "line": frame.lineno}}), flush=True)
            raise

    async def controlled_check(self, state, task, call_id, claims, gateway):
        refs = [
            {k: p[k] for k in ("requirement_id", "criterion_id")} for p in state["claim_references"]
        ]
        payload = {
            "identifiers": self.identifiers(state, task, call_id),
            "claims": claims,
            "evidence_ids": [e["evidence_id"] for e in state["evidence"]],
            "dispute_round": 0,
            "claims_contract": CLAIMS_VERSION,
            "requirements_ref": state["original_requirements"]["manifest_sha256"],
            "claim_references": refs,
        }
        variants = []
        legacy = copy.deepcopy(payload)
        for key in ("claims_contract", "requirements_ref", "claim_references"):
            legacy.pop(key)
        variants.append((legacy, "CHECK_CONTRACT_REQUIRED"))
        foreign = copy.deepcopy(payload)
        foreign["claim_references"][0]["requirement_id"] = "foreign"
        variants.append((foreign, "REQUIREMENT_CLAIM_REFERENCE_INVALID"))
        stale = copy.deepcopy(payload)
        stale["requirements_ref"] = "0" * 64
        variants.append((stale, "ORIGINAL_CONTEXT_INVALID"))
        override = copy.deepcopy(payload)
        override["claims"][0]["kind"] = "recommendation"
        variants.append((override, "REQUIREMENT_CLAIM_SCOPE_CHANGED"))
        duplicate = copy.deepcopy(payload)
        duplicate["claim_references"][1] = duplicate["claim_references"][0]
        variants.append((duplicate, "REQUIREMENT_CLAIM_REFERENCE_INVALID"))
        for variant, expected in variants:
            self.negative_prepares = getattr(self, "negative_prepares", 0) + 1
            rejection = await self.post("/internal/agent/evidence/checks/prepare", variant)
            assert rejection.get("errorCode") == expected, rejection
        return await super().check(state, task, call_id, claims, gateway)


class ControlledSearch:
    """Substitute only retrieval transport, recording its authoritative native MCP receipt."""

    def __init__(self, repo, cfg):
        self.repo, self.cfg, self.calls = repo, cfg, []

    async def execute(self, request):
        self.calls.append(request.task.query)
        web = request.task.tool == "web_search"
        wrong = self.cfg["mode"] == "obligations-auto-recovery" and len(self.calls) == 1
        identity = "source-web" if web else "source-managed-wrong" if wrong else "source-managed"
        body = {
            "success": True,
            "tool": request.task.tool,
            "evidence": [
                {
                    "evidenceId": identity,
                    "uriOrChunkKey": "https://docs.example.test/policy"
                    if web
                    else "ragflow:dataset-http:document-http:chunk-old",
                    "title": "News update" if wrong else "Original source policy",
                }
            ],
        }
        # Native retrieval substitute uses the isolated native-owner test connection;
        # the real sidecar role deliberately cannot forge MCP authority columns.
        async with await AsyncConnection.connect(
            os.environ["TEST_NATIVE_FIXTURE_DATABASE_URL"]
        ) as conn:
            await conn.execute(
                """INSERT INTO agent_workflow_tool_receipt(
                run_id,call_id,task_id,tool_name,request_fingerprint,
                status,safe_result,completed_at,claim_token,
                mcp_execution_status,mcp_safe_result,mcp_claim_token,mcp_started_at,mcp_completed_at)
                VALUES (%s,%s,%s,%s,%s,'COMPLETED','{}',now(),%s::uuid,
                'COMPLETED',%s,%s::uuid,now(),now())""",
                (
                    request.run_id,
                    request.call_id,
                    request.task.task_id,
                    request.task.tool,
                    "0" * 64,
                    self.cfg["claim"],
                    Jsonb(body),
                    self.cfg["claim"],
                ),
            )
        return ToolExecutionResult(
            call_id=request.call_id,
            evidence=[
                ToolEvidence(
                    source_id=identity,
                    content="Controlled retrieval lead",
                    source_uri="https://docs.example.test/policy" if web else None,
                )
            ],
        )


async def autonomous(repo, client, cfg):
    model = Verifier(cfg)
    tools = ControlledSearch(repo, cfg)
    graph = AutonomousResearchGraph(
        model=model,
        tools=tools,
        repository=repo,
        ledger=SqlAgentLedger(repo),
        evidence=HttpEvidenceBackend(
            client=client, java_base_url=cfg["url"], service_tokens=Tokens(cfg["token"])
        ),
        events=RepositoryEventSink(repo),
        budget=AgentRunBudget.model_validate(cfg["budget"]),
        claim_token=cfg["claim"],
    )
    initial = {
        "run_id": cfg["run"],
        "question": cfg["objective"],
        "grant_id": cfg["grant"],
        "requested_scopes": ["kb_search", "read_source", "check_claims"]
        + (["web_search"] if cfg["mode"] == "obligations-auto-mixed" else []),
        "deadline_at": (datetime.now(UTC) + timedelta(seconds=150)).isoformat(),
    }
    result = await graph.compile(checkpointer=InMemorySaver()).ainvoke(
        initial, {"configurable": {"thread_id": cfg["run"]}, "recursion_limit": 40}
    )
    assert (
        result["planner_contract"] == PLANNER_VERSION
        and result["continuation_contract"] == CONTINUATION_VERSION
    )
    assert result["final_status"] == "SUCCEEDED", result
    assert len(result["original_requirements"]["requirements"]) == 2
    if cfg["mode"] == "obligations-auto-mixed":
        assert len(tools.calls) == 2 and len(model.calls) == 6
        assert {e["source"]["kind"] for e in result["evidence"]} == {"knowledge", "web"}
        assert result["requirement_coverage"]["complete"]
        assert all(c["status"] == "resolved" for t in result["tasks"] for c in t["criteria"])
        assert result["instruction_policy"] == POLICY_VERSION
    elif cfg["mode"] == "obligations-auto-recovery":
        assert len(tools.calls) == 2 and tools.calls[0] != tools.calls[1]
        assert len(model.calls) == 8 and len(result["evidence"]) == 2
        assert any(
            o.get("action") == "check_claims" and o.get("gaps") for o in result["observations"]
        )
    else:
        assert len(tools.calls) == 1 and len(model.calls) == 4
    assert all(
        r.max_output_tokens == (4096 if r.name == "EvidenceCheck" else 1024) for r in model.calls
    )
    await Path(cfg["output"]).write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=str)
    )
    print(
        json.dumps(
            {
                "mode": cfg["mode"],
                "default_initialize": True,
                "model_calls": len(model.calls),
                "searches": len(tools.calls),
            }
        )
    )


async def capacity_retries(graph, state, cfg, action_step):
    """Exercise immutable contrary lineage and durable overflow through real native HTTP."""
    original_ids = {e["source"]["source_id"]: e["evidence_id"] for e in state["evidence"]}
    assert state.get("packet", {}).get("check_id"), [
        o.get("errorCode") for o in state["observations"]
    ]
    first_check = state["packet"]["check_id"]
    investigation = state["packet"]["investigation_id"]
    retry = copy.deepcopy(state["decision"])
    retry.update(
        investigation_id=investigation,
        evidence_ids=[original_ids["source-managed"]],
        reason="Retry a selected support while native B retains all prior contrary originals",
    )
    action_step += 1
    state.update(decision_steps=action_step, action_sequence=action_step, decision=retry)
    state.update(await graph.act(state))
    assert state["packet"]["check_id"] != first_check, [
        o.get("errorCode") for o in state["observations"]
    ]
    assert len(state["packet"]["required_evidence_ids"]) == cfg["source_count"]
    assert original_ids["source-capacity-5"] in state["packet"]["required_evidence_ids"]
    assert state["packet"]["dispute_round"] == 1
    assert state["tasks"][0]["status"] == "blocked"
    rate = next(row for row in state["packet"]["records"]
                if row["record_type"] == "Claim" and "per minute" in row["text"])
    assert rate["decision_status"] == (
        "insufficient" if cfg["mode"].endswith("-uncovered") else "contested")
    assert any(link["evidence_id"] == original_ids["source-capacity-5"]
               and link["relation"] == "refutes" for link in rate["evidence_links"])
    if cfg["source_count"] == 8:
        action_step += 1
        state.update(decision_steps=action_step, action_sequence=action_step,
                     decision={k: v for k, v in retry.items()
                               if k not in {"claims", "criterion_bindings", "evidence_ids",
                                            "investigation_id"}})
        state["decision"].update(
            action="read_source",
            source_id="source-capacity-9",
            reason="Read the ninth distinct original without resetting the investigation",
        )
        state.update(await graph.act(state))
        assert len(state["evidence"]) == 9, [o.get("errorCode") for o in state["observations"]]
        ninth = next(e["evidence_id"] for e in state["evidence"]
                     if e["source"]["source_id"] == "source-capacity-9")
        for selected in (ninth, original_ids["source-managed"]):
            action_step += 1
            state.update(
                decision_steps=action_step,
                action_sequence=action_step,
                decision={
                    **retry,
                    "evidence_ids": [selected],
                    "reason": "Native cumulative capacity cannot be cleared by a later subset",
                },
            )
            state.update(await graph.act(state))
            assert state["observations"][-1]["errorCode"] == "EVIDENCE_CAPACITY_EXCEEDED"
            assert state["packet"]["dispute_round"] == 1
            assert state["tasks"][0]["status"] == "blocked"


async def main():
    cfg = json.loads(await Path(os.environ["COMPLETION_TEST_CONFIG"]).read_text())
    repo = PostgresWorkflowRepository(os.environ["TEST_AGENT_DATABASE_URL"])
    await repo.open()
    try:
        async with httpx.AsyncClient() as client:
            if cfg["mode"].startswith("obligations-auto"):
                await autonomous(repo, client, cfg)
                return
            model = Verifier(cfg)
            graph = AutonomousResearchGraph(
                model=model,
                tools=None,
                repository=repo,
                ledger=SqlAgentLedger(repo),
                evidence=BoundaryBackend(
                    client=client, java_base_url=cfg["url"], service_tokens=Tokens(cfg["token"])
                ),
                events=RepositoryEventSink(repo),
                budget=AgentRunBudget.model_validate(cfg["budget"]),
                claim_token=cfg["claim"],
            )
            state = {
                "run_id": cfg["run"],
                "question": cfg["objective"],
                "grant_id": cfg["grant"],
                "claim_token": cfg["claim"],
                "requested_scopes": ["kb_search", "read_source", "check_claims"],
                "deadline_at": (datetime.now(UTC) + timedelta(seconds=150)).isoformat(),
            }
            capacity = cfg["mode"].startswith("obligations-capacity-")
            if capacity:
                # The real worker receives this immutable native snapshot with
                # its claimed run. This direct graph probe must pass it too.
                state["context_snapshot"] = {"code_workspace_binding": {
                    "evidence_selection_policy": "project-check-sources/2",
                    "evidence_capacity_policy": "project-evidence-capacity/1"}}
            elif cfg["mode"] == "obligations-reference":
                state["context_snapshot"] = {"memory_reliability_policy": "memory-reliability/5"}
            elif cfg["mode"] in RELIABILITY_MODES:
                state["context_snapshot"] = {
                    "memory_reliability_policy": "memory-reliability/10"
                    if cfg["mode"] == "obligations-reliability10" else "memory-reliability/9"
                    if cfg["mode"] == "obligations-reliability9" else "memory-reliability/8"
                    if cfg["mode"] == "obligations-reliability8" else "memory-reliability/7"
                    if cfg["mode"] == "obligations-reliability7" else "memory-reliability/6",
                    "project_summary_policy": {"projection_encoding": "shared-context-values/1"},
                }
            state.update(await graph.initialize(state))
            state["tasks"] = [
                AgentTask(
                    task_id="task-main",
                    objective=cfg["objective"],
                    acceptance_criteria=cfg["criteria"],
                    plan_version=1,
                ).model_dump(mode="json")
            ]
            state["candidates"] = [{"source_id": "source-managed"}]
            if capacity:
                state["candidates"] += [{"source_id": "source-capacity-" + str(i)}
                                        for i in range(2, 10)]
            ensure_criteria(state["run_id"], state["tasks"])
            state.update(await graph.decide(state))
            drafts = [
                r.model_dump(mode="json")
                for r in graph.planning_decision(state["decision"], state).requirements
            ]
            manifest = freeze_requirements(state["run_id"], state["question"], drafts)
            criteria = {c["text"]: c["criterion_id"] for c in state["tasks"][0]["criteria"]}
            if cfg["mode"] in {"obligations-reliability9", "obligations-reliability10"}:
                # Explicit existing-task associations retain the original reference
                # order; the /9 manifest text comes from raw obligation-only refs.
                criteria = {d["text"]: c["criterion_id"] for d, c in zip(
                    drafts, state["tasks"][0]["criteria"], strict=True)}
            associations = bind_requirements(
                manifest,
                state["tasks"],
                [
                    {"requirement_id": r["requirement_id"], "criterion_id": criteria[r["text"]]}
                    for r in manifest["requirements"]
                ],
            )
            await graph.ledger.save_tasks(state["run_id"], cfg["claim"], state["tasks"])
            await graph.ledger.save_requirements(
                state["run_id"],
                cfg["claim"],
                manifest,
                associations,
                state["tasks"],
                "model:agent:decision-1",
            )
            state.update(original_requirements=manifest, requirement_bindings=associations)
            state["decision"].pop("obligations")
            state["decision"].pop("constraints")
            state["decision"].update(
                continuation_contract=CONTINUATION_VERSION,
                requirements_ref=manifest["manifest_sha256"],
            )
            state.update(await graph.act(state))
            assert state["evidence"]
            action_step = 2
            if capacity:
                for i in range(2, cfg["source_count"] + 1):
                    state.update(
                        decision_steps=action_step,
                        action_sequence=action_step,
                        decision={
                            "planner_contract": PLANNER_VERSION,
                            "claims_contract": CLAIMS_VERSION,
                            "continuation_contract": CONTINUATION_VERSION,
                            "requirements_ref": manifest["manifest_sha256"],
                            "action": "read_source",
                            "task_id": "task-main",
                            "source_id": "source-capacity-" + str(i),
                            "reason": (
                                "Read a distinct authorized original including counterevidence"
                            ),
                        },
                    )
                    state.update(await graph.act(state))
                    action_step += 1
                assert len(state["evidence"]) == cfg["source_count"], [
                    o.get("errorCode") for o in state["observations"]
                ]
            by_criterion = {b["criterion_id"]: b["requirement_id"] for b in associations}
            texts = ["Document version is 2.0.", "Version 2.0 allows 100 requests per minute."]
            if cfg["mode"] == "obligations-irrelevant":
                texts = ["The source is a text document.", "The source contains a version line."]
            elif cfg["mode"] == "obligations-absence":
                texts = [
                    "The source does not mention unrelated registration rules.",
                    "The source does not mention unrelated transfer rules.",
                ]
            state.update(
                decision_steps=action_step,
                action_sequence=action_step,
                decision={
                    "planner_contract": PLANNER_VERSION,
                    "claims_contract": CLAIMS_VERSION,
                    "continuation_contract": CONTINUATION_VERSION,
                    "requirements_ref": manifest["manifest_sha256"],
                    "action": "check_claims",
                    "task_id": "task-main",
                    "claims": [
                        {
                            "text": text,
                            "criterion_id": c["criterion_id"],
                            "requirement_id": by_criterion[c["criterion_id"]],
                        }
                        for text, c in zip(texts, state["tasks"][0]["criteria"], strict=True)
                    ],
                    "reason": "Controlled referenced claims without copied immutable scopes",
                },
            )
            if cfg["mode"] in RELIABILITY_MODES:
                state.update(await graph.decide(state))
                assert len(state["decision"]["claims"]) == 2
                assert "conservatively estimated" in state["decision"]["claims"][0]["text"]
                before_curation = copy.deepcopy(state)
            state.update(await graph.act(state))
            if capacity:
                await capacity_retries(graph, state, cfg, action_step)
                action_step = state["decision_steps"] + 1
            if cfg["mode"] in RELIABILITY_MODES:
                assert state["tasks"][0]["status"] == "done", state["observations"]
                assert all("Renewal failure" not in c["expected_claim"]["text"]
                           and "billing" not in c["expected_claim"]["text"]
                           for c in state["tasks"][0]["criteria"])
                calls = len(model.calls)
                # Native frozen criteria are now ahead of this simulated old
                # checkpoint. Replay only the exact settled curation receipt.
                resumed = await graph.act(before_curation)
                assert resumed["tasks"][0]["status"] == "done", resumed
                assert len(model.calls) == calls
            if cfg["mode"] == "obligations-reference":
                assert state["tasks"][0]["status"] == "blocked"
                before = copy.deepcopy(state)
                selected = await graph.decide(state)
                assert selected["decision"]["claims"] == []
                async with repo.pool.connection() as conn:
                    cursor = await conn.execute("""SELECT safe_result FROM agent_research_operation
                        WHERE run_id=%s AND operation_key=%s""",
                        (state["run_id"], "model:agent:decision-3"))
                    receipt = (await cursor.fetchone())["safe_result"]
                assert json.loads(receipt["request_binding"]["planner_declaration"])["claims"] == []
                assert len(receipt["value"]["claims"]) == 2
                calls = len(model.calls)
                assert (await graph.decide(before))["decision"] == selected["decision"]
                assert len(model.calls) == calls
                state.update(selected)
                state.update(await graph.act(state))
                assert state["tasks"][0]["status"] == "done", state["observations"]
            expected = (
                "SUCCEEDED" if cfg["mode"] in {
                    "obligations-complete", "obligations-reference", *RELIABILITY_MODES}
                else "INSUFFICIENT_EVIDENCE"
            )
            assert (state["tasks"][0]["status"] == "done") == (expected == "SUCCEEDED"), state[
                "observations"
            ]
            assert len(model.calls) == (
                3
                if capacity
                else 5
                if cfg["mode"] in RELIABILITY_MODES
                else 4
                if cfg["mode"] == "obligations-reference"
                else 2
            )
            if cfg["mode"] in RELIABILITY_MODES:
                assert [r.name for r in model.calls] == ["AgentDecision", "AgentDecision",
                    "AgentDecision", "ClaimDraftCuration", "EvidenceCheck"]
                assert all(r.max_output_tokens == 2048 for r in model.calls[:3])
            else:
                assert model.calls[0].max_output_tokens == 1024
                assert model.calls[1].max_output_tokens == 4096
            state.update(
                decision_steps=action_step if capacity else 4 if cfg["mode"] in {
                    "obligations-reference", *RELIABILITY_MODES} else 3,
                action_sequence=action_step if capacity else 4 if cfg["mode"] in {
                    "obligations-reference", *RELIABILITY_MODES} else 3,
                decision={
                    "planner_contract": PLANNER_VERSION,
                    "claims_contract": CLAIMS_VERSION,
                    "continuation_contract": CONTINUATION_VERSION,
                    "requirements_ref": manifest["manifest_sha256"],
                    "action": "finish" if expected == "SUCCEEDED" else "stop_with_gaps",
                    "gaps": []
                    if expected == "SUCCEEDED"
                    else ["Original question/source alignment remains unresolved"],
                    "reason": "Request native whole-report adjudication",
                },
            )
            result = await graph.act(state)
            assert result["final_status"] == expected, result
            await Path(cfg["output"]).write_text(
                json.dumps(result, ensure_ascii=False, indent=2, default=str)
            )
            print(
                json.dumps(
                    {
                        "mode": cfg["mode"],
                        "terminal": expected,
                        "model_calls": len(model.calls),
                        "native_negative_prepares": graph.evidence.negative_prepares,
                    }
                )
            )
    finally:
        await repo.close()


asyncio.run(main())
