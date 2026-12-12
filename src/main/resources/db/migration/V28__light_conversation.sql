-- Lightweight messages are independent of research runs and their execution ledger.
CREATE TABLE light_conversation_session (
    session_id VARCHAR(64) PRIMARY KEY,
    tenant_id VARCHAR(128) NOT NULL,
    owner_id VARCHAR(128) NOT NULL,
    source_run_id VARCHAR(128) REFERENCES agent_workflow_run(run_id),
    active_turn_id VARCHAR(64),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX light_conversation_owner ON light_conversation_session(tenant_id,owner_id,updated_at DESC);
CREATE TABLE light_conversation_turn (
    turn_id VARCHAR(64) PRIMARY KEY,
    session_id VARCHAR(64) NOT NULL REFERENCES light_conversation_session(session_id),
    tenant_id VARCHAR(128) NOT NULL,
    owner_id VARCHAR(128) NOT NULL,
    idempotency_key VARCHAR(160) NOT NULL,
    request_hash CHAR(64) NOT NULL,
    message TEXT NOT NULL,
    status VARCHAR(32) NOT NULL CHECK(status IN ('executing','completed','research_required','clarification_required','failed')),
    result JSONB,
    model_calls INTEGER NOT NULL DEFAULT 0 CHECK(model_calls BETWEEN 0 AND 1),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    deadline_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()+interval '40 seconds',
    completed_at TIMESTAMPTZ,
    UNIQUE(tenant_id,owner_id,idempotency_key)
);
CREATE INDEX light_conversation_recent ON light_conversation_turn(session_id,created_at DESC,turn_id);
