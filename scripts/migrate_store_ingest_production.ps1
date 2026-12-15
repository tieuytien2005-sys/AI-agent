<#
.SYNOPSIS
    5A (A6b): Bật tính năng kết nối cửa hàng trên DB thật (mức b — chỉ tạo 4 bảng rỗng).
    Mặc định KHÔNG làm gì nếu thiếu tham số -Confirm và người dùng không gõ đúng tên DB mục tiêu.
    KHÔNG tạo khóa cửa hàng, KHÔNG gửi dữ liệu, KHÔNG chạy giả lập.
#>
param(
    [switch]$Confirm,
    [string]$TargetDb = "procurement",
    [string]$ContainerName = "procurement_db",
    [string]$DbUser = $(if ($env:POSTGRES_USER) { $env:POSTGRES_USER } else { "app" }),
    [string]$BackupPath = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$MigrationRel = "db/migrations/2026121501_store_ingest.sql"
$MigrationHostPath = Join-Path $RepoRoot $MigrationRel

if (-not $Confirm) {
    Write-Host "[migrate_store_ingest_production] Chế độ an toàn: mặc định KHÔNG làm gì."
    Write-Host "Để chạy migration tạo bảng rỗng 5A lên '$TargetDb', gọi lại kèm tham số -Confirm và xác nhận tên DB khi được hỏi."
    exit 0
}

if (-not (Test-Path $MigrationHostPath)) {
    throw "Không tìm thấy tệp migration: $MigrationHostPath"
}

$Typed = Read-Host "CẢNH BÁO: Bạn sắp chạy migration 5A lên DB '$TargetDb'. Gõ chính xác '$TargetDb' để tiếp tục"
if ($Typed -cne $TargetDb) {
    Write-Host "[migrate_store_ingest_production] Xác nhận không khớp ('$Typed' != '$TargetDb'). Hủy thao tác, DB không thay đổi."
    exit 1
}

function Get-DbCounts([string]$DbName) {
    $sql = @"
SELECT
    (SELECT trained_until::text FROM forecast_runs WHERE is_valid = TRUE AND model_version LIKE '%full%' ORDER BY id DESC LIMIT 1) AS business_date,
    (SELECT COUNT(*) FROM purchase_requests) AS purchase_requests,
    (SELECT COUNT(*) FROM purchase_request_options) AS purchase_request_options,
    (SELECT COUNT(*) FROM demand_history) AS demand_history,
    (SELECT COUNT(*) FROM inventory_levels) AS inventory_levels,
    (SELECT COUNT(*) FROM forecast_runs) AS forecast_runs,
    (SELECT COUNT(*) FROM stock_alerts) AS stock_alerts,
    (SELECT COUNT(*) FROM agent_runs) AS agent_runs,
    (SELECT COUNT(*) FROM system_settings) AS system_settings,
    (SELECT COUNT(*) FROM contracts) AS contracts,
    (SELECT COUNT(*) FROM contract_terms) AS contract_terms,
    (SELECT COUNT(*) FROM users) AS users;
"@
    $raw = (docker exec $ContainerName psql -U $DbUser -d $DbName -t -A -F "|" -c $sql).Trim()
    if ($LASTEXITCODE -ne 0) { throw "Không thể truy vấn số đếm trên DB '$DbName'." }
    return $raw
}

# 1. Sao lưu DB trước khi chạy migration
$Stamp = Get-Date -Format "yyyyMMdd_HHmmss"
if (-not $BackupPath) {
    $BackupDir = Join-Path $RepoRoot "backup"
    New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
    $BackupPath = Join-Path $BackupDir "truoc_bat_ket_noi_${Stamp}.dump"
}
$TmpDump = "/tmp/truoc_bat_ket_noi_${Stamp}.dump"

Write-Host "[migrate_store_ingest_production] 1/3 Sao lưu '$TargetDb' -> $BackupPath..."
docker exec $ContainerName pg_dump -U $DbUser -d $TargetDb -Fc -f $TmpDump
if ($LASTEXITCODE -ne 0) { throw "pg_dump thất bại." }
try {
    docker cp "${ContainerName}:${TmpDump}" $BackupPath
    if ($LASTEXITCODE -ne 0) { throw "docker cp bản sao lưu thất bại." }
}
finally {
    docker exec $ContainerName rm -f $TmpDump | Out-Null
}

# Đếm bảng cũ TRƯỚC migration
$BeforeCounts = Get-DbCounts -DbName $TargetDb
Write-Host "[migrate_store_ingest_production] Số đếm TRƯỚC migration: $BeforeCounts"

# 2. Chạy ĐÚNG migration 2026121501_store_ingest.sql (chỉ tạo bảng rỗng)
Write-Host "[migrate_store_ingest_production] 2/3 Chạy migration $MigrationRel lên '$TargetDb'..."
Get-Content -Raw -Encoding UTF8 $MigrationHostPath | docker exec -i $ContainerName psql -U $DbUser -d $TargetDb -v ON_ERROR_STOP=1 | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Chạy migration thất bại." }

# 3. Kiểm tra lại ngày nghiệp vụ và số đếm các bảng cũ SAU migration
$AfterCounts = Get-DbCounts -DbName $TargetDb
Write-Host "[migrate_store_ingest_production] Số đếm SAU migration  : $AfterCounts"

if ($BeforeCounts -cne $AfterCounts) {
    throw "LỖI: Số đếm hoặc ngày nghiệp vụ trước và sau migration KHÔNG KHỚP! Trước=[$BeforeCounts] Sau=[$AfterCounts]"
}

$NewTableCounts = (docker exec $ContainerName psql -U $DbUser -d $TargetDb -t -A -c "SELECT 'store_connections=' || (SELECT COUNT(*) FROM store_connections) || ', ingest_batches=' || (SELECT COUNT(*) FROM ingest_batches) || ', ingest_pipeline_runs=' || (SELECT COUNT(*) FROM ingest_pipeline_runs) || ', inbound_shipments=' || (SELECT COUNT(*) FROM inbound_shipments);").Trim()
Write-Host "[migrate_store_ingest_production] 3/3 Kiểm tra hoàn tất — số đếm bảng cũ khớp 100%, ngày nghiệp vụ giữ nguyên."
Write-Host "[migrate_store_ingest_production] Bảng mới (phải đều = 0): $NewTableCounts"
