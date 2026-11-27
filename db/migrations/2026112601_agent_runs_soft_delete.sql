-- A1: Thêm cột xóa mềm cho agent_runs và chỉ mục truy vấn lịch sử theo chủ phiên
ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ NULL;
ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS deleted_by INTEGER NULL REFERENCES users(id);

CREATE INDEX IF NOT EXISTS idx_agent_runs_owner_active
    ON agent_runs (triggered_by, deleted_at, started_at DESC);
