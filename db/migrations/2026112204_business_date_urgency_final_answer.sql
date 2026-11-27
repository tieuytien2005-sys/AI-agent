BEGIN;

ALTER TABLE purchase_requests
    ADD COLUMN IF NOT EXISTS business_date DATE,
    ADD COLUMN IF NOT EXISTS recommendation_basis VARCHAR(20),
    ADD COLUMN IF NOT EXISTS recommendation_reason TEXT;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_pr_recommendation_basis'
          AND conrelid = 'purchase_requests'::regclass
    ) THEN
        ALTER TABLE purchase_requests
            ADD CONSTRAINT chk_pr_recommendation_basis
            CHECK (recommendation_basis IS NULL OR recommendation_basis IN ('SCORE', 'URGENCY'));
    END IF;
END $$;

ALTER TABLE agent_runs
    ADD COLUMN IF NOT EXISTS business_date DATE,
    ADD COLUMN IF NOT EXISTS final_answer TEXT,
    ADD COLUMN IF NOT EXISTS final_answer_source VARCHAR(20),
    ADD COLUMN IF NOT EXISTS final_answer_unverified_numbers JSONB;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_agent_runs_final_answer_source'
          AND conrelid = 'agent_runs'::regclass
    ) THEN
        ALTER TABLE agent_runs
            ADD CONSTRAINT chk_agent_runs_final_answer_source
            CHECK (final_answer_source IS NULL OR final_answer_source IN ('MODEL', 'SERVER_TEMPLATE'));
    END IF;
END $$;

COMMENT ON COLUMN purchase_requests.business_date IS 'Ngày nghiệp vụ được dùng khi lập phiếu (không backfill dữ liệu cũ)';
COMMENT ON COLUMN purchase_requests.recommendation_basis IS 'Cơ sở khuyến nghị: SCORE (theo điểm tổng hợp) hoặc URGENCY (luật khẩn cấp)';
COMMENT ON COLUMN purchase_requests.recommendation_reason IS 'Giải thích tiếng Việt do server sinh cho phương án khuyến nghị';
COMMENT ON COLUMN agent_runs.business_date IS 'Ngày nghiệp vụ được dùng khi chạy phiên Agent';
COMMENT ON COLUMN agent_runs.final_answer IS 'Câu trả lời cuối cùng của Agent cho người dùng';
COMMENT ON COLUMN agent_runs.final_answer_source IS 'Nguồn câu trả lời cuối: MODEL hoặc SERVER_TEMPLATE';
COMMENT ON COLUMN agent_runs.final_answer_unverified_numbers IS 'Danh sách số trong final_answer chưa đối chiếu được với kết quả tool';

COMMIT;
