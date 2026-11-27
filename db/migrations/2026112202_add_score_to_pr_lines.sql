BEGIN;
ALTER TABLE purchase_request_lines ADD COLUMN IF NOT EXISTS score NUMERIC(5,2);
COMMENT ON COLUMN purchase_request_lines.score IS 'Điểm tổng hợp 0–100 từ evaluate_supplier_options (giá 40%, lead time 30%, đúng hạn 30%)';
COMMIT;
