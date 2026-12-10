-- RAG 3A: Ảnh chụp phương án trên phiếu đề xuất, lịch sử đổi phương án và ngày nhận hàng thực tế trên PO.

CREATE TABLE IF NOT EXISTS purchase_request_options (
    id                    BIGSERIAL PRIMARY KEY,
    purchase_request_id   BIGINT NOT NULL REFERENCES purchase_requests(id) ON DELETE CASCADE,
    supplier_id           BIGINT NOT NULL REFERENCES suppliers(id),
    role_labels           TEXT[] NOT NULL DEFAULT '{}',
    unit_price            NUMERIC NOT NULL,
    qty                   INTEGER NOT NULL,
    moq_used              INTEGER,
    lead_time_used        INTEGER,
    eta_date              DATE,
    discount_pct          NUMERIC NOT NULL DEFAULT 0,
    total_before_discount NUMERIC NOT NULL,
    total_after_discount  NUMERIC NOT NULL,
    score                 NUMERIC,
    compliance_status     TEXT NOT NULL CHECK (compliance_status IN ('OK','WARN','BLOCKED')),
    compliance_checks     JSONB NOT NULL DEFAULT '[]',
    no_history            BOOLEAN NOT NULL DEFAULT false,
    is_recommended        BOOLEAN NOT NULL DEFAULT false,
    is_selected           BOOLEAN NOT NULL DEFAULT false,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_pr_option_selected
    ON purchase_request_options(purchase_request_id) WHERE is_selected;

CREATE UNIQUE INDEX IF NOT EXISTS uq_pr_option_recommended
    ON purchase_request_options(purchase_request_id) WHERE is_recommended;

CREATE INDEX IF NOT EXISTS idx_pr_options_request
    ON purchase_request_options(purchase_request_id);

CREATE TABLE IF NOT EXISTS purchase_request_option_changes (
    id                  BIGSERIAL PRIMARY KEY,
    purchase_request_id BIGINT NOT NULL REFERENCES purchase_requests(id) ON DELETE CASCADE,
    from_option_id      BIGINT NOT NULL REFERENCES purchase_request_options(id),
    to_option_id        BIGINT NOT NULL REFERENCES purchase_request_options(id),
    changed_by          BIGINT NOT NULL REFERENCES users(id),
    reason              TEXT NOT NULL CHECK (char_length(btrim(reason)) >= 10),
    changed_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_pr_option_changes_request
    ON purchase_request_option_changes(purchase_request_id, changed_at);

-- Bổ sung ngày nhận hàng thực tế (nullable) để tính tỉ lệ giao đúng hạn theo quý từ purchase_orders
ALTER TABLE purchase_orders
    ADD COLUMN IF NOT EXISTS received_date DATE;
