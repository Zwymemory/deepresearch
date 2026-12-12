-- Field memory is independent of lossy narrative summaries. Ordinary chat facts
-- remain session scoped; this does not promote them into global/project evidence.
CREATE TABLE light_conversation_topic (
    session_id VARCHAR(64) NOT NULL REFERENCES light_conversation_session(session_id),
    topic_key VARCHAR(64) NOT NULL,
    name VARCHAR(160) NOT NULL,
    aliases JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(session_id,topic_key)
);
CREATE TABLE light_conversation_fact_version (
    session_id VARCHAR(64) NOT NULL,
    topic_key VARCHAR(64) NOT NULL,
    field_key VARCHAR(160) NOT NULL,
    revision INTEGER NOT NULL CHECK(revision>0),
    value TEXT NOT NULL,
    state VARCHAR(16) NOT NULL CHECK(state IN ('plan','reported','unknown','hypothesis','retracted')),
    source_turn_id VARCHAR(64) NOT NULL REFERENCES light_conversation_turn(turn_id),
    source_seq BIGINT NOT NULL,
    source_quote TEXT NOT NULL,
    source_start INTEGER NOT NULL CHECK(source_start>=0),
    source_end INTEGER NOT NULL CHECK(source_end>source_start),
    source_sha256 CHAR(64) NOT NULL,
    summary_id VARCHAR(64) NOT NULL REFERENCES light_conversation_summary(summary_id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(session_id,topic_key,field_key,revision),
    UNIQUE(session_id,topic_key,field_key,source_turn_id),
    FOREIGN KEY(session_id,topic_key) REFERENCES light_conversation_topic(session_id,topic_key)
);
CREATE INDEX light_conversation_fact_current ON light_conversation_fact_version(session_id,topic_key,field_key,revision DESC);
ALTER TABLE light_conversation_summary ADD COLUMN fact_rejections JSONB NOT NULL DEFAULT '[]'::jsonb;
