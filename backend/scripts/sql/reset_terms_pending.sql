-- FIX 3B2 (S1.4): Đưa các điều khoản hợp đồng CONFIRMED về PENDING để quay lại video demo từ đầu.
-- CHÚ Ý: KHÔNG tự động chạy file này; chỉ chạy thủ công khi chủ dự án chủ đích reset trạng thái xác nhận.
--
-- Cách chạy thủ công:
--   docker compose exec -T db psql -U app -d procurement -f - < backend/scripts/sql/reset_terms_pending.sql

BEGIN;

WITH updated AS (
    UPDATE contract_terms
    SET status = 'PENDING',
        confirmed_by = NULL,
        confirmed_at = NULL,
        updated_at = now()
    WHERE status = 'CONFIRMED'
    RETURNING id
)
SELECT COUNT(*) AS rows_reset_to_pending FROM updated;

COMMIT;
