BEGIN;

ALTER TABLE demand_forecasts
    ADD COLUMN IF NOT EXISTS mean NUMERIC(12,2) NULL;

ALTER TABLE forecast_runs
    ADD COLUMN IF NOT EXISTS interval_calibration JSONB NULL;

COMMENT ON COLUMN demand_forecasts.mean IS 'Dự báo trung bình (mean, Tweedie) theo ngày; NULL với các lần chạy cũ trước khi bổ sung';
COMMENT ON COLUMN forecast_runs.interval_calibration IS 'Hệ số hiệu chỉnh khoảng tổng nhiều ngày (h7, h28) tính từ kỳ kiểm định';

COMMIT;
