#!/usr/bin/env bash
set -euo pipefail

DB_SERVICE="${DB_SERVICE:-db}"
DB_USER="${POSTGRES_USER:-app}"
SRC_DB="${POSTGRES_DB:-procurement}"
TEMPLATE_DB="${TEST_TEMPLATE_DB:-procurement_test_template}"
DUMP_PATH="/tmp/${TEMPLATE_DB}.dump"

echo "[make_test_template] Đang tạo lại DB mẫu '${TEMPLATE_DB}' từ '${SRC_DB}'..."

# Ngắt các kết nối còn mở vào DB mẫu (nếu có) rồi drop và tạo lại (idempotent)
docker compose exec -T "${DB_SERVICE}" psql -U "${DB_USER}" -d postgres -v ON_ERROR_STOP=1 -c "
SELECT pg_terminate_backend(pid)
FROM pg_stat_activity
WHERE datname = '${TEMPLATE_DB}' AND pid <> pg_backend_pid();
" >/dev/null

docker compose exec -T "${DB_SERVICE}" psql -U "${DB_USER}" -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS \"${TEMPLATE_DB}\";"
docker compose exec -T "${DB_SERVICE}" psql -U "${DB_USER}" -d postgres -v ON_ERROR_STOP=1 -c "CREATE DATABASE \"${TEMPLATE_DB}\" OWNER \"${DB_USER}\";"

# Dùng pg_dump/pg_restore thay vì CREATE DATABASE ... TEMPLATE procurement để không bị chặn khi backend đang kết nối
docker compose exec -T "${DB_SERVICE}" sh -c "
set -e
trap 'rm -f \"${DUMP_PATH}\"' EXIT
pg_dump -U \"${DB_USER}\" -d \"${SRC_DB}\" -Fc -f \"${DUMP_PATH}\"
pg_restore -U \"${DB_USER}\" -d \"${TEMPLATE_DB}\" --no-owner \"${DUMP_PATH}\"
"

echo "[make_test_template] Hoàn tất: DB mẫu '${TEMPLATE_DB}' đã sẵn sàng."
