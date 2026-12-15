<#
.SYNOPSIS
    Tạo lại DB demo `procurement_demo` từ DB thật `procurement` (chỉ đọc) và chạy migration 5A.
    Có thể chạy lặp lại nhiều lần để quay về trạng thái ban đầu (2016-05-22).
#>
param(
    [string]$ContainerName = "procurement_db",
    [string]$DbUser = $(if ($env:POSTGRES_USER) { $env:POSTGRES_USER } else { "app" }),
    [string]$SourceDb = "procurement",
    [string]$DemoDb = "procurement_demo"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$MigrationRel = "db/migrations/2026121501_store_ingest.sql"
$MigrationHostPath = Join-Path $RepoRoot $MigrationRel

if (-not (Test-Path $MigrationHostPath)) {
    throw "Không tìm thấy tệp migration: $MigrationHostPath"
}
if ($DemoDb -eq $SourceDb) {
    throw "Tên DB demo không được trùng DB nguồn '$SourceDb'."
}

$DumpInContainer = "/tmp/${DemoDb}_clone.dump"

Write-Host "[tao_lai_db_demo] Sao chép chỉ đọc từ '$SourceDb' sang '$DemoDb' (container: $ContainerName)..."

# 1. Dump DB thật (chỉ đọc)
docker exec $ContainerName pg_dump -U $DbUser -d $SourceDb -Fc -f $DumpInContainer
if ($LASTEXITCODE -ne 0) { throw "pg_dump thất bại." }

try {
    # 2. Ngắt kết nối cũ vào DB demo, xóa nếu có và tạo mới
    docker exec $ContainerName psql -U $DbUser -d postgres -v ON_ERROR_STOP=1 -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$DemoDb' AND pid <> pg_backend_pid();" | Out-Null
    docker exec $ContainerName psql -U $DbUser -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS `"$DemoDb`";" | Out-Null
    docker exec $ContainerName createdb -U $DbUser -O $DbUser $DemoDb
    if ($LASTEXITCODE -ne 0) { throw "createdb '$DemoDb' thất bại." }

    # 3. Khôi phục dữ liệu vào DB demo
    docker exec $ContainerName pg_restore -U $DbUser -d $DemoDb --no-owner $DumpInContainer
    if ($LASTEXITCODE -ne 0) { throw "pg_restore vào '$DemoDb' thất bại." }
}
finally {
    docker exec $ContainerName rm -f $DumpInContainer | Out-Null
}

# 4. Chạy migration 5A CHỈ lên DB demo
Write-Host "[tao_lai_db_demo] Áp dụng migration $MigrationRel lên '$DemoDb'..."
Get-Content -Raw -Encoding UTF8 $MigrationHostPath | docker exec -i $ContainerName psql -U $DbUser -d $DemoDb -v ON_ERROR_STOP=1 | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Chạy migration lên '$DemoDb' thất bại." }

# 5. In ra ngày nghiệp vụ của DB demo
$BizDate = (docker exec $ContainerName psql -U $DbUser -d $DemoDb -t -A -c "SELECT trained_until FROM forecast_runs WHERE is_valid = TRUE AND model_version LIKE '%full%' ORDER BY id DESC LIMIT 1;").Trim()
Write-Host "[tao_lai_db_demo] Hoàn tất! DB demo: $DemoDb | Ngày nghiệp vụ: $BizDate"
if ($BizDate -ne "2016-05-22") {
    Write-Warning "Ngày nghiệp vụ DB demo là '$BizDate' (kỳ vọng 2016-05-22)."
}
