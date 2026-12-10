-- RAG 3B (0.3): Ghi rõ nguồn chiết khấu và đơn giá gốc/sau chiết khấu trên purchase_request_options.

ALTER TABLE purchase_request_options
    ADD COLUMN IF NOT EXISTS base_unit_price NUMERIC,
    ADD COLUMN IF NOT EXISTS discount_source TEXT CHECK (discount_source IS NULL OR discount_source IN ('CONTRACT', 'QUOTE_BREAK', 'NONE')),
    ADD COLUMN IF NOT EXISTS discount_clause TEXT,
    ADD COLUMN IF NOT EXISTS net_unit_price NUMERIC;

