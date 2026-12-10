-- FIX 3C2 (B1): Lưu kế hoạch đặt hàng theo từng phương án trên purchase_request_options.

ALTER TABLE purchase_request_options
    ADD COLUMN IF NOT EXISTS order_plan JSONB;
