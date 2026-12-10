BEGIN;

CREATE TABLE IF NOT EXISTS contract_terms (
    id              BIGSERIAL PRIMARY KEY,
    contract_id     BIGINT       NOT NULL REFERENCES contracts(id) ON DELETE CASCADE,
    term_type       TEXT         NOT NULL CHECK (term_type IN (
                        'PRICE_CEILING', 'MOQ', 'LEAD_TIME_DAYS', 'ON_TIME_RATE_PCT',
                        'DEFECT_RATE_PCT', 'RETURN_DAYS', 'PAYMENT_DAYS',
                        'LATE_PENALTY_PCT_PER_DAY', 'LATE_PENALTY_CAP_PCT',
                        'NOTICE_DAYS', 'DISCOUNT_TIER'
                    )),
    sku_code        TEXT,
    store_code      TEXT,
    min_qty         INTEGER,
    value_num       NUMERIC      NOT NULL,
    unit            TEXT         NOT NULL CHECK (unit IN ('USD', 'đv', 'ngày', '%', 'giờ')),
    clause_no       TEXT,
    source_chunk_id BIGINT       REFERENCES contract_chunks(id) ON DELETE SET NULL,
    source_quote    TEXT         NOT NULL CHECK (char_length(source_quote) <= 200),
    extracted_by    TEXT         NOT NULL CHECK (extracted_by IN ('RULE', 'LLM', 'MANUAL')),
    status          TEXT         NOT NULL DEFAULT 'PENDING'
                    CHECK (status IN ('PENDING', 'CONFIRMED', 'REJECTED')),
    confirmed_by    BIGINT       REFERENCES users(id),
    confirmed_at    TIMESTAMPTZ,
    note            TEXT,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT now()
);

-- Bao gồm status trong chỉ mục duy nhất để giữ tối đa 1 bản CONFIRMED và 1 bản PENDING cho cùng khóa
-- (cho phép rút lại tạo bản PENDING mới khi khác giá trị đã xác nhận mà không đè bản CONFIRMED).
CREATE UNIQUE INDEX IF NOT EXISTS uq_contract_terms_active_key
    ON contract_terms (
        contract_id,
        term_type,
        COALESCE(sku_code, ''),
        COALESCE(store_code, ''),
        COALESCE(min_qty, 0),
        status
    )
    WHERE status <> 'REJECTED';

CREATE INDEX IF NOT EXISTS idx_contract_terms_contract_status
    ON contract_terms (contract_id, status);

CREATE INDEX IF NOT EXISTS idx_contract_terms_type
    ON contract_terms (term_type, status);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_svc') THEN
        GRANT SELECT ON contract_terms TO agent_svc;
    END IF;
END$$;

COMMIT;
