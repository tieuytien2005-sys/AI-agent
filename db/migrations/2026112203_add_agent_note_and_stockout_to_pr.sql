BEGIN;
ALTER TABLE purchase_requests ADD COLUMN IF NOT EXISTS agent_note TEXT;
ALTER TABLE purchase_requests ADD COLUMN IF NOT EXISTS stockout_date_estimate DATE;
COMMENT ON COLUMN purchase_requests.agent_note IS 'Ghi chú bổ sung do mô hình LLM viết (tối đa 300 ký tự, đã kiểm tra không mâu thuẫn NCC khuyến nghị)';
COMMENT ON COLUMN purchase_requests.stockout_date_estimate IS 'Ngày dự kiến hết hàng = ngày tạo phiếu + floor(days_of_cover)';
COMMIT;
