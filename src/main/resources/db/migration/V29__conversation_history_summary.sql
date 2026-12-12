CREATE SEQUENCE light_conversation_turn_turn_seq_seq;
ALTER TABLE light_conversation_turn ADD COLUMN turn_seq BIGINT;
WITH ordered AS (
    SELECT turn_id,row_number() OVER (ORDER BY created_at,turn_id) AS seq FROM light_conversation_turn
)
UPDATE light_conversation_turn t SET turn_seq=o.seq FROM ordered o WHERE o.turn_id=t.turn_id;
SELECT setval('light_conversation_turn_turn_seq_seq',greatest(coalesce(max(turn_seq),0),1),count(*)>0) FROM light_conversation_turn;
ALTER TABLE light_conversation_turn ALTER COLUMN turn_seq SET DEFAULT nextval('light_conversation_turn_turn_seq_seq');
ALTER TABLE light_conversation_turn ALTER COLUMN turn_seq SET NOT NULL;
ALTER SEQUENCE light_conversation_turn_turn_seq_seq OWNED BY light_conversation_turn.turn_seq;
CREATE UNIQUE INDEX light_conversation_turn_seq ON light_conversation_turn(turn_seq);
CREATE INDEX light_conversation_page ON light_conversation_turn(session_id,turn_seq DESC);

-- Summary work is accounted independently of the one-call answer ledger. Originals stay intact.
CREATE TABLE light_conversation_summary (
    summary_id VARCHAR(64) PRIMARY KEY,
    session_id VARCHAR(64) NOT NULL REFERENCES light_conversation_session(session_id),
    revision INTEGER NOT NULL,
    status VARCHAR(16) NOT NULL CHECK(status IN ('queued','running','ready','failed','stale')),
    covered_through BIGINT NOT NULL,
    covered_turns INTEGER NOT NULL,
    source_turn_ids JSONB NOT NULL,
    source_fingerprint CHAR(32) NOT NULL,
    previous_summary_id VARCHAR(64) REFERENCES light_conversation_summary(summary_id),
    input JSONB NOT NULL,
    document JSONB,
    summary_text TEXT,
    model VARCHAR(160),
    model_calls SMALLINT NOT NULL DEFAULT 0 CHECK(model_calls BETWEEN 0 AND 1),
    input_tokens BIGINT,
    output_tokens BIGINT,
    error_code VARCHAR(80),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    lease_until TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()+interval '5 minutes',
    cooldown_until TIMESTAMPTZ,
    UNIQUE(session_id,revision)
);
CREATE UNIQUE INDEX light_conversation_summary_active ON light_conversation_summary(session_id)
    WHERE status IN ('queued','running');
CREATE INDEX light_conversation_summary_latest ON light_conversation_summary(session_id,revision DESC);
