-- Rebuildable project material index. Native progress/Evidence remain authoritative.
-- Forget is a stable source tombstone; on-demand refresh must never clear it.
CREATE TABLE research_memory_index (
    entry_id VARCHAR(44) PRIMARY KEY CHECK (entry_id ~ '^lmi-[a-f0-9]{40}$'),
    tenant_id VARCHAR(128) NOT NULL,
    owner_id VARCHAR(128) NOT NULL,
    project_id VARCHAR(128) NOT NULL,
    source_kind VARCHAR(16) NOT NULL CHECK (source_kind IN ('progress','evidence')),
    source_run_id VARCHAR(64) NOT NULL,
    source_id VARCHAR(128) NOT NULL,
    source_version CHAR(64) NOT NULL CHECK (source_version ~ '^[a-f0-9]{64}$'),
    source_fingerprint VARCHAR(160) NOT NULL,
    original_sha256 CHAR(64) NOT NULL CHECK (original_sha256 ~ '^[a-f0-9]{64}$'),
    original_codepoints INTEGER NOT NULL CHECK (original_codepoints>0),
    topic TEXT NOT NULL CHECK (octet_length(topic)<=1024),
    version_key TEXT NOT NULL CHECK (octet_length(version_key)<=512),
    search_text TEXT NOT NULL CHECK (octet_length(search_text)<=65536),
    index_revision BIGINT NOT NULL DEFAULT 1 CHECK (index_revision>0),
    forgotten BOOLEAN NOT NULL DEFAULT false,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(tenant_id,owner_id,project_id,source_kind,source_run_id,source_id),
    FOREIGN KEY(project_id,tenant_id,owner_id)
        REFERENCES research_project(project_id,tenant_id,owner_id) ON DELETE CASCADE,
    CHECK (NOT forgotten OR (search_text='' AND topic=''))
);
CREATE INDEX research_memory_index_scope
    ON research_memory_index(tenant_id,owner_id,project_id,forgotten,updated_at DESC);
-- No sidecar write grant: only the Java authority can index or forget sources.
-- Deliberately no source-run FK: deleting a native run cannot erase its forget
-- tombstone. Missing sources always fail the use-time native lookup.
