import asyncio
import datetime as dt
import json
import subprocess
import sys
from typing import Optional

import backend.core.config as config
from backend.core.database import _clean_dsn, execute_sql
from backend.core.vn_format import fmt_date, fmt_date_range


async def get_latest_sale_date() -> str | None:
    """Trả về MAX(sale_date) từ demand_history."""
    rows = execute_sql(
        "SELECT MAX(sale_date)::text AS d FROM demand_history", {}
    )
    return rows[0]["d"] if rows else None


def _get_latest_valid_trained_until() -> Optional[str]:
    rows = execute_sql(
        """
        SELECT MAX(trained_until)::text AS d
        FROM forecast_runs
        WHERE is_valid = TRUE
          AND model_version LIKE '%%full%%'
        """,
        {},
    )
    if rows and rows[0]["d"]:
        return rows[0]["d"]
    rows = execute_sql(
        "SELECT MAX(trained_until)::text AS d FROM forecast_runs WHERE is_valid = TRUE",
        {},
    )
    return rows[0]["d"] if rows else None


async def should_retrain(latest_date: str) -> bool:
    """
    Trả về True nếu chưa có forecast_run hợp lệ với
    trained_until >= latest_date VÀ model_version LIKE '%full%'.
    """
    rows = execute_sql(
        """
        SELECT id FROM forecast_runs
        WHERE trained_until >= %(d)s::date
          AND model_version LIKE '%%full%%'
          AND is_valid = TRUE
        LIMIT 1
        """,
        {"d": latest_date},
    )
    return len(rows) == 0


def _format_gap_ranges(dates: list[dt.date]) -> str:
    if not dates:
        return ""
    ranges = []
    start = prev = dates[0]
    for cur in dates[1:]:
        if (cur - prev).days == 1:
            prev = cur
        else:
            ranges.append((start, prev))
            start = prev = cur
    ranges.append((start, prev))
    return ", ".join(fmt_date(s) if s == e else fmt_date_range(s, e) for s, e in ranges)


def check_retrain_readiness(latest_date: str) -> tuple[bool, Optional[str]]:
    """
    Kiểm tra dữ liệu trước khi huấn luyện lại với latest_date:
    1. latest_date phải có đủ mọi cặp SKU x cửa hàng đang hoạt động.
    2. Không có ngày trống giữa trained_until hợp lệ gần nhất và latest_date.
    """
    total_rows = execute_sql(
        """
        SELECT COUNT(*) AS cnt
        FROM inventory_levels il
        JOIN products p ON p.id = il.product_id
        WHERE p.is_active = TRUE
        """,
        {},
    )
    total_active = int(total_rows[0]["cnt"]) if total_rows else 0
    if total_active == 0:
        return True, None

    present_rows = execute_sql(
        """
        SELECT COUNT(*) AS cnt
        FROM inventory_levels il
        JOIN products p ON p.id = il.product_id
        JOIN demand_history dh
          ON dh.product_id = il.product_id
         AND dh.location_id = il.location_id
         AND dh.sale_date = %(d)s::date
        WHERE p.is_active = TRUE
        """,
        {"d": latest_date},
    )
    present = int(present_rows[0]["cnt"]) if present_rows else 0

    reasons: list[str] = []
    if present < total_active:
        reasons.append(f"Ngày {latest_date} chỉ có {present}/{total_active} SKU")

    prev_trained = _get_latest_valid_trained_until()
    if prev_trained and latest_date > prev_trained:
        gap_rows = execute_sql(
            """
            WITH active_pairs AS (
                SELECT il.product_id, il.location_id
                FROM inventory_levels il
                JOIN products p ON p.id = il.product_id
                WHERE p.is_active = TRUE
            ),
            expected_days AS (
                SELECT gs::date AS sale_date
                FROM generate_series(%(prev_d)s::date + 1, %(new_d)s::date - 1, interval '1 day') AS gs
            )
            SELECT ed.sale_date::text AS sale_date, COUNT(*) AS missing_series
            FROM expected_days ed
            CROSS JOIN active_pairs ap
            LEFT JOIN demand_history dh
              ON dh.product_id = ap.product_id
             AND dh.location_id = ap.location_id
             AND dh.sale_date = ed.sale_date
            WHERE dh.sale_date IS NULL
            GROUP BY ed.sale_date
            ORDER BY ed.sale_date
            """,
            {"prev_d": prev_trained, "new_d": latest_date},
        )
        if gap_rows:
            gap_dates = [dt.date.fromisoformat(r["sale_date"]) for r in gap_rows]
            max_missing = max(int(r["missing_series"]) for r in gap_rows)
            reasons.append(f"thiếu {_format_gap_ranges(gap_dates)} cho {max_missing} chuỗi")

    if reasons:
        return False, "; ".join(reasons)
    return True, None


async def trigger_forecast_rerun():
    """
    Chạy lại pipeline ML sau khi import dữ liệu mới.
    Chạy trong BackgroundTasks, không block request.
    """
    try:
        latest_date = await get_latest_sale_date()
        if latest_date is None:
            return

        if not await should_retrain(latest_date):
            _write_audit(
                "FORECAST_SKIP",
                {"reason": "run already exists", "trained_until": latest_date},
            )
            return

        ready, skip_reason = check_retrain_readiness(latest_date)
        if not ready:
            _write_audit(
                "FORECAST_SKIP",
                {"reason": skip_reason, "trained_until": latest_date},
            )
            return

        dsn = _clean_dsn(config.get_database_url())

        result = await asyncio.to_thread(
            subprocess.run,
            [
                sys.executable,
                "ml/save_forecasts.py",
                "--dsn",
                dsn,
                "--mode",
                "production",
                "--source",
                "db",
                "--train-until",
                latest_date,
                "--horizon",
                "28",
                "--min-history",
                "90",
            ],
            capture_output=True,
            text=True,
            timeout=300,
        )

        if result.returncode == 0:
            _write_audit(
                "FORECAST_RETRAIN",
                {
                    "trained_until": latest_date,
                    "triggered_by": "import_sales",
                    "source": "db",
                    "stdout_tail": result.stdout[-500:],
                },
            )
        else:
            _write_audit(
                "FORECAST_RETRAIN_FAILED",
                {
                    "trained_until": latest_date,
                    "stderr_tail": result.stderr[-500:],
                },
            )

    except subprocess.TimeoutExpired:
        _write_audit("FORECAST_RETRAIN_TIMEOUT", {"timeout_seconds": 300})
    except Exception as e:
        _write_audit("FORECAST_RETRAIN_ERROR", {"error": str(e)})


def _write_audit(action: str, data: dict):
    execute_sql(
        """
        INSERT INTO audit_logs
          (actor_type, action, entity, after_data)
        VALUES ('SYSTEM', %(action)s, 'forecast_runs', %(data)s::jsonb)
        """,
        {"action": action, "data": json.dumps(data, ensure_ascii=False)},
    )
