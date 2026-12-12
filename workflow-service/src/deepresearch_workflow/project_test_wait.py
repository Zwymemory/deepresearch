"""Continue one observed, owned running test without asking a model whether to poll."""
import json
import re

POLICY = "project-test-wait/1"


def next_poll(state):
    binding = state.get("context_snapshot", {}).get("code_workspace_binding", {})
    if (binding.get("test_polling_policy") != POLICY
            or binding.get("operation_contract") != "project-operation/1"
            or "run_verification" not in state.get("requested_scopes", [])):
        return None
    rows = state.get("observations", [])
    if not rows:
        return None
    last = rows[-1]
    value = last.get("verification")
    if (last.get("action") != "search" or last.get("tool") != "run_verification"
            or last.get("errorCode") or not isinstance(value, dict)
            or value.get("profile") != "project-workspace/1"
            or value.get("workspace") != binding.get("workspace_id")
            or value.get("operation") not in {"start_test", "poll_test"}
            or value.get("state") != "RUNNING"
            or not isinstance(value.get("job_id"), str)
            or not re.fullmatch(r"job-[0-9a-f]{32}", value["job_id"])
            or not isinstance(value.get("artifact_id"), str)
            or not re.fullmatch(r"verify-[0-9a-f-]{36}", value["artifact_id"])):
        return None
    source = "verification:" + value["artifact_id"]
    for row in state.get("candidates", []):
        if row.get("source_id") != source:
            continue
        try:
            matches = json.loads(row.get("content", "")) == value
        except (ValueError, TypeError):
            matches = False
        if matches:
            query = {"profile": "project-workspace/1", "workspace": binding["workspace_id"],
                     "operation": "poll_test", "job_id": value["job_id"]}
            return json.dumps(
                query,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=binding.get("query_encoding") == "project-query-canonical/1",
            )
    return None
