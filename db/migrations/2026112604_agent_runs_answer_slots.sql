BEGIN;

ALTER TABLE agent_runs
    ADD COLUMN IF NOT EXISTS final_answer_raw TEXT,
    ADD COLUMN IF NOT EXISTS final_answer_slots_used JSONB,
    ADD COLUMN IF NOT EXISTS final_answer_rewrites INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS final_answer_validation_errors JSONB;

ALTER TABLE agent_runs
    DROP CONSTRAINT IF EXISTS chk_agent_runs_final_answer_source;

-- Drop any unnamed inline check constraint on final_answer_source created from schema.sql
DO $$
DECLARE
    c_name TEXT;
BEGIN
    FOR c_name IN
        SELECT conname
        FROM pg_constraint
        WHERE conrelid = 'agent_runs'::regclass
          AND contype = 'c'
          AND pg_get_constraintdef(oid) LIKE '%final_answer_source%'
    LOOP
        EXECUTE format('ALTER TABLE agent_runs DROP CONSTRAINT %I', c_name);
    END LOOP;
END $$;

ALTER TABLE agent_runs
    ADD CONSTRAINT chk_agent_runs_final_answer_source
    CHECK (final_answer_source IS NULL OR final_answer_source IN ('MODEL', 'MODEL_SLOTS', 'SERVER_TEMPLATE'));

COMMIT;
