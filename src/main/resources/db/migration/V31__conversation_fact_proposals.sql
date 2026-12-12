-- Keep the model's proposed delta for auditing rejected/ambiguous candidates.
-- Only separately validated field versions are ever selected as conversation facts.
ALTER TABLE light_conversation_summary ADD COLUMN fact_proposal JSONB NOT NULL DEFAULT '[]'::jsonb;
