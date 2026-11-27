BEGIN;

ALTER TABLE agent_runs
    ADD COLUMN IF NOT EXISTS timed_out BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS timeout_stage TEXT NULL,
    ADD COLUMN IF NOT EXISTS duration_ms INTEGER NULL;

ALTER TABLE purchase_requests
    ADD COLUMN IF NOT EXISTS order_plan JSONB NULL;

COMMENT ON COLUMN agent_runs.timed_out IS 'Cờ đánh dấu phiên Agent bị quá hạn chờ LLM hoặc tổng thời gian phiên';
COMMENT ON COLUMN agent_runs.timeout_stage IS 'Giai đoạn quá hạn: LLM_CALL hoặc RUN_TOTAL';
COMMENT ON COLUMN agent_runs.duration_ms IS 'Tổng thời lượng thực thi phiên Agent (mili-giây)';
COMMENT ON COLUMN purchase_requests.order_plan IS 'Ảnh chụp kết quả compute_order_plan() tại thời điểm lập phiếu';

COMMIT;
