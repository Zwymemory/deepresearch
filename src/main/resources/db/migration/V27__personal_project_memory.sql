-- Explicit user-authored memory, separate from verified research and derived notes.
CREATE TABLE research_personal_memory (
    memory_id VARCHAR(64) PRIMARY KEY,
    tenant_id VARCHAR(128) NOT NULL,
    owner_id VARCHAR(128) NOT NULL,
    project_id VARCHAR(128) REFERENCES research_project(project_id),
    scope VARCHAR(16) NOT NULL CHECK (scope IN ('user','project')),
    scope_key VARCHAR(128) NOT NULL,
    kind VARCHAR(24) NOT NULL CHECK (kind IN ('preference','constraint','project_fact','decision')),
    memory_key VARCHAR(80) NOT NULL,
    content TEXT NOT NULL,
    revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
    archived BOOLEAN NOT NULL DEFAULT false,
    expires_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CHECK ((scope='user' AND project_id IS NULL AND scope_key='__user__') OR
           (scope='project' AND project_id IS NOT NULL AND scope_key=project_id)),
    UNIQUE (tenant_id,owner_id,scope_key,memory_key)
);
CREATE INDEX research_personal_memory_owner ON research_personal_memory(tenant_id,owner_id,scope_key,updated_at DESC);
CREATE TABLE research_personal_memory_revision (
    memory_id VARCHAR(64) NOT NULL REFERENCES research_personal_memory(memory_id),
    revision BIGINT NOT NULL,
    record JSONB NOT NULL,
    PRIMARY KEY(memory_id,revision)
);
