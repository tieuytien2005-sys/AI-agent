BEGIN;

ALTER TABLE forecast_runs
    ADD COLUMN IF NOT EXISTS is_valid BOOLEAN NOT NULL DEFAULT TRUE,
    ADD COLUMN IF NOT EXISTS invalid_reason TEXT;

COMMENT ON COLUMN forecast_runs.is_valid IS 'Lần chạy dự báo có hợp lệ để sử dụng trong sản xuất hay không';
COMMENT ON COLUMN forecast_runs.invalid_reason IS 'Lý do đánh dấu lần chạy dự báo không hợp lệ (khi is_valid = FALSE)';

COMMIT;
