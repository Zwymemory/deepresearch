-- Reconcile derived field indexes from saved, source-bound proposals once.
-- Original messages, answers, proposals and old versions remain unchanged.
ALTER TABLE light_conversation_summary ADD COLUMN fact_policy_version INTEGER NOT NULL DEFAULT 1 CHECK(fact_policy_version>0);
ALTER TABLE light_conversation_summary ADD COLUMN fact_policy_audit JSONB NOT NULL DEFAULT '{}'::jsonb;
