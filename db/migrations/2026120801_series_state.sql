-- SPM1 S1: Bảng trạng thái từng chuỗi (product_id, location_id)
CREATE TABLE IF NOT EXISTS series_state (
    product_id          BIGINT NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    location_id         BIGINT NOT NULL REFERENCES locations(id) ON DELETE CASCADE,
    first_sales_date    DATE,
    last_sales_date     DATE,
    history_days        INTEGER NOT NULL DEFAULT 0,
    has_inventory       BOOLEAN NOT NULL DEFAULT false,
    data_status         TEXT NOT NULL CHECK (data_status IN ('NO_SALES','FRESH','LAGGING')),
    forecast_method     TEXT NOT NULL CHECK (forecast_method IN ('NONE','LGBM','LGBM_SUPPLEMENT','FALLBACK_MEAN7')),
    forecast_run_id     BIGINT REFERENCES forecast_runs(id) ON DELETE SET NULL,
    lag_days            INTEGER,
    note                TEXT,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (product_id, location_id)
);

CREATE INDEX IF NOT EXISTS idx_series_state_method_run
    ON series_state (forecast_method, forecast_run_id);
