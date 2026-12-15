-- 5A (A2): Bảng kết nối cửa hàng, nhật ký lô nạp tự động và nhật ký bộ điều phối.
-- Chỉ áp dụng lên DB demo (procurement_demo) và DB test; KHÔNG chạy lên DB thật trong prompt 5A.

CREATE TABLE IF NOT EXISTS store_connections (
    location_id    BIGINT PRIMARY KEY REFERENCES locations(id) ON DELETE CASCADE,
    api_key_hash   VARCHAR(128) NOT NULL,
    is_active      BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at     TIMESTAMPTZ  NOT NULL DEFAULT now(),
    revoked_at     TIMESTAMPTZ,
    last_push_at   TIMESTAMPTZ,
    last_data_date DATE
);

CREATE TABLE IF NOT EXISTS ingest_batches (
    id              BIGSERIAL PRIMARY KEY,
    location_id     BIGINT       NOT NULL REFERENCES locations(id) ON DELETE CASCADE,
    batch_id        VARCHAR(100) NOT NULL,
    payload_sha256  CHAR(64)     NOT NULL,
    data_date       DATE,
    sales_rows      INTEGER      NOT NULL DEFAULT 0 CHECK (sales_rows >= 0),
    inventory_rows  INTEGER      NOT NULL DEFAULT 0 CHECK (inventory_rows >= 0),
    status          VARCHAR(20)  NOT NULL CHECK (status IN ('ACCEPTED', 'REJECTED', 'DUPLICATE')),
    errors          JSONB,
    received_at     TIMESTAMPTZ  NOT NULL DEFAULT now(),
    UNIQUE (location_id, batch_id)
);

CREATE INDEX IF NOT EXISTS idx_ingest_batches_loc_received
    ON ingest_batches (location_id, received_at DESC);

CREATE TABLE IF NOT EXISTS ingest_pipeline_runs (
    id                      BIGSERIAL PRIMARY KEY,
    started_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at             TIMESTAMPTZ,
    trigger_batch_ids       BIGINT[]    NOT NULL DEFAULT '{}',
    forecast_decision       VARCHAR(30),
    forecast_reason         TEXT,
    forecast_run_id_before  BIGINT,
    forecast_run_id_after   BIGINT,
    business_date_before    DATE,
    business_date_after     DATE,
    alerts_opened           INTEGER     NOT NULL DEFAULT 0,
    alerts_closed           INTEGER     NOT NULL DEFAULT 0,
    step_timings            JSONB,
    status                  VARCHAR(20) NOT NULL DEFAULT 'RUNNING'
                            CHECK (status IN ('RUNNING', 'SUCCEEDED', 'FAILED')),
    error                   TEXT
);

CREATE INDEX IF NOT EXISTS idx_ingest_pipeline_runs_started
    ON ingest_pipeline_runs (started_at DESC);

CREATE TABLE IF NOT EXISTS inbound_shipments (
    id            BIGSERIAL PRIMARY KEY,
    pr_id         BIGINT      NOT NULL REFERENCES purchase_requests(id) ON DELETE CASCADE,
    product_id    BIGINT      NOT NULL REFERENCES products(id),
    location_id   BIGINT      NOT NULL REFERENCES locations(id),
    qty_ordered   INTEGER     NOT NULL CHECK (qty_ordered > 0),
    eta_date      DATE        NOT NULL,
    qty_received  INTEGER     NOT NULL DEFAULT 0 CHECK (qty_received >= 0),
    status        VARCHAR(20) NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'RECEIVED')),
    approved_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    received_at   TIMESTAMPTZ,
    UNIQUE (pr_id, product_id, location_id)
);

CREATE INDEX IF NOT EXISTS idx_inbound_shipments_open_loc
    ON inbound_shipments (location_id, status, eta_date);
