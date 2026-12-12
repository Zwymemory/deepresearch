"""Disposable native HTTP/SQL/checkpoint acceptance; no model or external transport."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import TypedDict

import httpx
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from deepresearch_workflow.agent_budget import AgentBudgetGateway, SqlAgentLedger, canonical
from deepresearch_workflow.checkpoint_codec import checkpoint_serializer
from deepresearch_workflow.domain import AgentRunBudget
from deepresearch_workflow.graph import RunCancelledError, StaleClaimError, WorkflowExecutionError
from deepresearch_workflow.long_term_memory import read
from deepresearch_workflow.progress_memory import HttpProgressMemoryClient
from deepresearch_workflow.repository import PostgresWorkflowRepository


class ProbeState(TypedDict, total=False):
    run_id: str
    context_snapshot: dict
    requested_scopes: list
    decision: dict
    page: dict


async def main(config):
    paths = []

    async def record_request(request):
        paths.append((request.method, request.url.path))

    repository = PostgresWorkflowRepository(os.environ["TEST_AGENT_DATABASE_URL"])
    await repository.open()
    try:
        async with httpx.AsyncClient(event_hooks={"request": [record_request]}) as transport:
            memory = HttpProgressMemoryClient(
                client=transport, java_base_url=config["base_url"],
                service_tokens=SimpleNamespace(authorization_header=lambda: config["token"]),
            )

            async def guard(state=None):
                active, cancelled = await repository.assert_active_claim(
                    config["run_id"], config["claim_token"]
                )
                if not active:
                    raise StaleClaimError("Fixture claim is inactive")
                if cancelled:
                    raise RunCancelledError("Fixture run cancelled")

            runtime = SimpleNamespace(
                progress_memory=memory, claim_token=config["claim_token"], guard=guard
            )
            gateway = AgentBudgetGateway(
                run_id=config["run_id"], claim_token=config["claim_token"],
                budget=AgentRunBudget.model_validate(config["budget"]),
                ledger=SqlAgentLedger(repository), model=None, guard=guard,
            )
            record = config["record"]
            query = {
                "profile": "long-term-memory/1",
                "operation": "read",
                **{
                    field: record[field]
                    for field in ("entry_id", "index_revision", "source_version", "original_sha256")
                },
                "start": 0,
                "end": min(1400, record["original_codepoints"]),
            }
            key = "rag-native-http-page-1"
            initial = {
                "run_id": config["run_id"],
                "context_snapshot": config["context_snapshot"],
                "requested_scopes": ["run_verification"],
                "decision": {
                    "action": "search",
                    "tool": "run_verification",
                    "query": canonical(query),
                },
            }

            async def read_node(state):
                return {"page": await read(runtime, state, key, query, gateway)}

            graph = StateGraph(ProbeState)
            graph.add_node("read", read_node)
            graph.add_edge(START, "read")
            graph.add_edge("read", END)
            app = graph.compile(checkpointer=MemorySaver(serde=checkpoint_serializer()))
            thread = {"configurable": {"thread_id": "native-rag-" + config["run_id"]}}
            first = await app.ainvoke(initial, thread)
            page = first["page"]
            assert page["page_sha256"] == hashlib.sha256(page["text"].encode()).hexdigest()
            assert "😀" in page["text"] and "Idempotency" in page["text"]
            snapshots = [snapshot async for snapshot in app.aget_state_history(thread)]
            before_read = next(
                snapshot.config for snapshot in snapshots if snapshot.next == ("read",)
            )
            replay = await app.ainvoke(None, before_read)
            assert replay["page"] == page
            assert paths.count(("POST", "/internal/agent/memory/long-term/read")) == 1

            async with repository.pool.connection() as connection:
                cursor = await connection.execute(
                    "SELECT operation_key,attempt,kind,status,safe_result "
                    "FROM agent_research_operation WHERE run_id=%s ORDER BY operation_key,attempt",
                    (config["run_id"],),
                )
                original_rows = await cursor.fetchall()
            assert len(original_rows) == 1 and original_rows[0]["status"] == "SETTLED"
            assert original_rows[0]["kind"] == "TOOL" and original_rows[0]["safe_result"] == page

            response = await transport.delete(
                config["base_url"]
                + "/api/research/projects/"
                + config["project_id"]
                + "/memory/index/"
                + record["entry_id"],
                params={"indexRevision": record["index_revision"]},
                headers={"Authorization": config["viewer_token"]},
            )
            assert response.status_code == 200, (response.status_code, response.text)
            try:
                await app.ainvoke(None, before_read)
            except WorkflowExecutionError as error:
                assert error.error_code == "RESEARCH_MEMORY_REVOKED", error.error_code
                revoked_error = error.error_code
            else:
                raise AssertionError("A settled checkpoint replay accepted a forgotten original")
            async with repository.pool.connection() as connection:
                cursor = await connection.execute(
                    "SELECT operation_key,attempt,kind,status,safe_result "
                    "FROM agent_research_operation WHERE run_id=%s ORDER BY operation_key,attempt",
                    (config["run_id"],),
                )
                final_rows = await cursor.fetchall()
            assert final_rows == original_rows
            native_reads = paths.count(("POST", "/internal/agent/memory/long-term/read"))
            assert native_reads == 1
            result = {
                "status": "PASS",
                "native_read_posts": native_reads,
                "settled_tool_rows": len(final_rows),
                "models": sum(row["kind"] == "MODEL" for row in final_rows),
                "long_term_validation_posts": paths.count(
                    ("POST", "/internal/agent/memory/long-term/validate")
                ),
                "checkpoint_replays": 2,
                "forget_replay_error": revoked_error,
                "unicode_codepoints": len(page["text"]),
                "page_sha256": page["page_sha256"],
            }
            await asyncio.to_thread(
                Path(config["output"]).write_text, json.dumps(result, indent=2) + "\n"
            )
            print(json.dumps(result))
    finally:
        await repository.close()


if __name__ == "__main__":
    asyncio.run(main(json.loads(Path(sys.argv[1]).read_text())))
