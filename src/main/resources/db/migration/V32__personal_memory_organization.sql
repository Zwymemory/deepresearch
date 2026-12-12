-- Reviewable proposals are separate from authoritative, explicitly confirmed personal memory.
CREATE TABLE personal_memory_organization (
    batch_id VARCHAR(64) PRIMARY KEY,
    tenant_id VARCHAR(128) NOT NULL,
    owner_id VARCHAR(128) NOT NULL,
    session_id VARCHAR(64) NOT NULL REFERENCES light_conversation_session(session_id),
    project_id VARCHAR(128) REFERENCES research_project(project_id),
    scope_key VARCHAR(128) NOT NULL,
    source_sha VARCHAR(64) NOT NULL,
    sources JSONB NOT NULL,
    coverage JSONB NOT NULL,
    status VARCHAR(16) NOT NULL CHECK(status IN ('RUNNING','READY','FAILED')),
    model_calls INTEGER NOT NULL DEFAULT 0 CHECK(model_calls BETWEEN 0 AND 1),
    model VARCHAR(128), input_tokens BIGINT, output_tokens BIGINT,
    excluded_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(tenant_id,owner_id,session_id,scope_key,source_sha)
);
CREATE INDEX personal_memory_organization_owner ON personal_memory_organization(tenant_id,owner_id,session_id,created_at DESC);
CREATE TABLE personal_memory_candidate (
    candidate_id VARCHAR(64) PRIMARY KEY,
    batch_id VARCHAR(64) NOT NULL REFERENCES personal_memory_organization(batch_id),
    proposal JSONB NOT NULL,
    state VARCHAR(16) NOT NULL DEFAULT 'PENDING' CHECK(state IN ('PENDING','CONFIRMED','REJECTED')),
    saved_memory_id VARCHAR(64) REFERENCES research_personal_memory(memory_id),
    decision_hash VARCHAR(64), decided_at TIMESTAMPTZ
);
