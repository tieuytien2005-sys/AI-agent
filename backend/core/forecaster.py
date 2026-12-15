import asyncio
import datetime as dt
import json
import logging
import os
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("procurement_backend.forecaster")

import backend.core.config as config
from backend.core.database import _clean_dsn, execute_sql
from backend.core.series_state import get_active_run_info
from backend.core.settings import get_setting
from backend.core.vn_format import fmt_date, fmt_date_range


def get_core_series_pairs() -> List[Tuple[int, int]]:
    """
    S5.1: Chuỗi lõi = các chuỗi sản phẩm đang hoạt động có forecast_method = 'LGBM'
    trong lần dự báo đang dùng. Fallback về inventory_levels nếu series_state chưa có dữ liệu.
    """
    active = get_active_run_info()
    active_rid = int(active["id"]) if active else None

    if active_rid is not None:
        try:
            rows = execute_sql(
                """
                SELECT ss.product_id, ss.location_id
                FROM series_state ss
                JOIN products p ON p.id = ss.product_id
                WHERE p.is_active = TRUE
                  AND ss.forecast_method = 'LGBM'
                  AND ss.forecast_run_id = %(rid)s
                ORDER BY ss.product_id, ss.location_id
                """,
                {"rid": active_rid},
            )
            if rows:
                return [(int(r["product_id"]), int(r["location_id"])) for r in rows]
        except Exception:
            pass

    try:
        rows = execute_sql(
            """
            SELECT ss.product_id, ss.location_id
            FROM series_state ss
            JOIN products p ON p.id = ss.product_id
            WHERE p.is_active = TRUE
              AND ss.forecast_method = 'LGBM'
            ORDER BY ss.product_id, ss.location_id
            """,
            {},
        )
        if rows:
            return [(int(r["product_id"]), int(r["location_id"])) for r in rows]
    except Exception:
        pass

    rows = execute_sql(
        """
        SELECT il.product_id, il.location_id
        FROM inventory_levels il
        JOIN products p ON p.id = il.product_id
        WHERE p.is_active = TRUE
        ORDER BY il.product_id, il.location_id
        """,
        {},
    )
    return [(int(r["product_id"]), int(r["location_id"])) for r in rows]


def get_latest_sale_date_sync() -> Optional[str]:
    """S5.3: Trả về MAX(sale_date) chỉ trên các chuỗi lõi (không bị chuỗi lạ chặn M5)."""
    core_pairs = get_core_series_pairs()
    if core_pairs:
        pids = [p for p, _ in core_pairs]
        lids = [l for _, l in core_pairs]
        rows = execute_sql(
            """
            WITH core_pairs AS (
                SELECT * FROM unnest(%(pids)s::bigint[], %(lids)s::bigint[]) AS t(product_id, location_id)
            )
            SELECT MAX(dh.sale_date)::text AS d
            FROM demand_history dh
            JOIN core_pairs cp
              ON cp.product_id = dh.product_id
             AND cp.location_id = dh.location_id
            """,
            {"pids": pids, "lids": lids},
        )
        if rows and rows[0]["d"]:
            return rows[0]["d"]

    rows = execute_sql("SELECT MAX(sale_date)::text AS d FROM demand_history", {})
    return rows[0]["d"] if rows else None


async def get_latest_sale_date() -> str | None:
    """Trả về MAX(sale_date) của các chuỗi lõi."""
    return get_latest_sale_date_sync()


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


def should_retrain_sync(latest_date: str) -> bool:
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


async def should_retrain(latest_date: str) -> bool:
    return should_retrain_sync(latest_date)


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
    S5.1: Kiểm tra dữ liệu trước khi huấn luyện lại với latest_date — CHỈ xét các chuỗi lõi:
    1. latest_date phải có đủ mọi chuỗi lõi.
    2. Không có ngày trống giữa trained_until hợp lệ gần nhất và latest_date của chuỗi lõi.
    """
    core_pairs = get_core_series_pairs()
    total_core = len(core_pairs)
    if total_core == 0:
        return True, None

    pids = [p for p, _ in core_pairs]
    lids = [l for _, l in core_pairs]

    present_rows = execute_sql(
        """
        WITH core_pairs AS (
            SELECT * FROM unnest(%(pids)s::bigint[], %(lids)s::bigint[]) AS t(product_id, location_id)
        )
        SELECT COUNT(*) AS cnt
        FROM core_pairs cp
        JOIN demand_history dh
          ON dh.product_id = cp.product_id
         AND dh.location_id = cp.location_id
         AND dh.sale_date = %(d)s::date
        """,
        {"pids": pids, "lids": lids, "d": latest_date},
    )
    present = int(present_rows[0]["cnt"]) if present_rows else 0

    reasons: list[str] = []
    if present < total_core:
        reasons.append(f"Ngày {fmt_date(latest_date)} chỉ có {present}/{total_core} SKU (chuỗi lõi)")

    prev_trained = _get_latest_valid_trained_until()
    if prev_trained and latest_date > prev_trained:
        gap_rows = execute_sql(
            """
            WITH core_pairs AS (
                SELECT * FROM unnest(%(pids)s::bigint[], %(lids)s::bigint[]) AS t(product_id, location_id)
            ),
            expected_days AS (
                SELECT gs::date AS sale_date
                FROM generate_series(%(prev_d)s::date + 1, %(new_d)s::date - 1, interval '1 day') AS gs
            )
            SELECT ed.sale_date::text AS sale_date, COUNT(*) AS missing_series
            FROM expected_days ed
            CROSS JOIN core_pairs cp
            LEFT JOIN demand_history dh
              ON dh.product_id = cp.product_id
             AND dh.location_id = cp.location_id
             AND dh.sale_date = ed.sale_date
            WHERE dh.sale_date IS NULL
            GROUP BY ed.sale_date
            ORDER BY ed.sale_date
            """,
            {"pids": pids, "lids": lids, "prev_d": prev_trained, "new_d": latest_date},
        )
        if gap_rows:
            gap_dates = [dt.date.fromisoformat(r["sale_date"]) for r in gap_rows]
            max_missing = max(int(r["missing_series"]) for r in gap_rows)
            reasons.append(f"thiếu {_format_gap_ranges(gap_dates)} cho {max_missing} chuỗi lõi")

    if reasons:
        return False, "; ".join(reasons)
    return True, None


def count_supplement_pending() -> int:
    """Đếm số chuỗi hoạt động có lịch sử bán (last_sales_date <= trained_until) nhưng chưa có dự báo trong run đang dùng."""
    active = get_active_run_info()
    if not active:
        return 0
    rows = execute_sql(
        """
        SELECT COUNT(*) AS cnt
        FROM (
            SELECT dh.product_id, dh.location_id, MAX(dh.sale_date) AS max_d
            FROM demand_history dh
            JOIN products p ON p.id = dh.product_id
            WHERE p.is_active = TRUE
              AND NOT EXISTS (
                  SELECT 1 FROM demand_forecasts df
                  WHERE df.run_id = %(rid)s
                    AND df.product_id = dh.product_id
                    AND df.location_id = dh.location_id
              )
            GROUP BY dh.product_id, dh.location_id
        ) t
        WHERE t.max_d <= %(t_until)s::date
        """,
        {"rid": int(active["id"]), "t_until": str(active["trained_until"])[:10]},
    )
    return int(rows[0]["cnt"]) if rows else 0


def evaluate_forecast_action(rows_written: int, *, allow_retrain: bool = True) -> Dict[str, Any]:
    """
    S3.3: Đánh giá điều kiện chạy dự báo ngay trong request (truy vấn nhẹ).
    Trả về forecast_status ('RETRAIN_SCHEDULED' | 'SUPPLEMENT_SCHEDULED' | 'SKIPPED'),
    forecast_reason (tiếng Việt khi SKIPPED) và forecast_supplement_count.
    """
    if rows_written <= 0:
        return {
            "forecast_status": "SKIPPED",
            "forecast_reason": "Không có dòng dữ liệu nào được ghi",
            "forecast_supplement_count": 0,
            "latest_core_date": None,
        }

    retrain_skip_reason: Optional[str] = None
    latest_core = get_latest_sale_date_sync()
    if allow_retrain and latest_core and should_retrain_sync(latest_core):
        ready, skip_reason = check_retrain_readiness(latest_core)
        if ready:
            return {
                "forecast_status": "RETRAIN_SCHEDULED",
                "forecast_reason": None,
                "forecast_supplement_count": 0,
                "latest_core_date": latest_core,
            }
        retrain_skip_reason = skip_reason

    sup_cnt = count_supplement_pending()
    if sup_cnt > 0:
        return {
            "forecast_status": "SUPPLEMENT_SCHEDULED",
            "forecast_reason": None,
            "forecast_supplement_count": sup_cnt,
            "latest_core_date": latest_core,
        }

    if retrain_skip_reason:
        return {
            "forecast_status": "SKIPPED",
            "forecast_reason": retrain_skip_reason,
            "forecast_supplement_count": 0,
            "latest_core_date": latest_core,
        }

    prev_trained = _get_latest_valid_trained_until()
    reason = (
        f"Đã có lần dự báo hợp lệ đến ngày {fmt_date(prev_trained)} và không có chuỗi mới cần bổ sung"
        if prev_trained
        else "Chưa có lần dự báo nền để bổ sung"
    )
    return {
        "forecast_status": "SKIPPED",
        "forecast_reason": reason,
        "forecast_supplement_count": 0,
        "latest_core_date": latest_core,
    }


def run_forecast_supplement_sync() -> Dict[str, Any]:
    """S4 + 5A: Chạy đồng bộ dự báo bổ sung và chờ hoàn tất."""
    from ml.supplement_forecasts import run_supplement_forecasts

    dsn = _clean_dsn(config.get_database_url())
    min_hist = int(get_setting("forecast.min_history_days_lgbm"))
    return run_supplement_forecasts(dsn=dsn, min_history=min_hist)


async def trigger_forecast_supplement():
    """S4: Chạy dự báo bổ sung ở nền cho các chuỗi chưa có dự báo trong run đang dùng."""
    try:
        await asyncio.to_thread(run_forecast_supplement_sync)
    except Exception as e:
        _write_audit("FORECAST_SUPPLEMENT_ERROR", {"error": str(e)})


def run_forecast_retrain_sync(*, triggered_by: str = "import_sales", raise_on_error: bool = False) -> Dict[str, Any]:
    """Chạy đồng bộ pipeline huấn luyện lại LightGBM và chờ hoàn tất."""
    latest_date = get_latest_sale_date_sync()
    if latest_date is None:
        return {"status": "SKIPPED", "reason": "no_sales_data"}

    if not should_retrain_sync(latest_date):
        _write_audit(
            "FORECAST_SKIP",
            {"reason": "run already exists", "trained_until": latest_date},
        )
        return {"status": "SKIPPED", "reason": "run already exists", "trained_until": latest_date}

    ready, skip_reason = check_retrain_readiness(latest_date)
    if not ready:
        _write_audit(
            "FORECAST_SKIP",
            {"reason": skip_reason, "trained_until": latest_date},
        )
        return {"status": "SKIPPED", "reason": skip_reason, "trained_until": latest_date}

    dsn = _clean_dsn(config.get_database_url())
    min_hist = int(get_setting("forecast.min_history_days_lgbm"))
    # Ép UTF-8 cho cả tiến trình con lẫn bộ giải mã đầu ra (tránh lỗi cp1252 trên PowerShell Windows)
    child_env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}

    result = subprocess.run(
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
            str(min_hist),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=child_env,
        timeout=300,
    )

    stdout_tail = (result.stdout or "")[-500:]
    stderr_tail = (result.stderr or "")[-500:]

    if result.returncode == 0:
        try:
            _write_audit(
                "FORECAST_RETRAIN",
                {
                    "trained_until": latest_date,
                    "triggered_by": triggered_by,
                    "source": "db",
                    "stdout_tail": stdout_tail,
                },
            )
        except Exception as audit_err:
            logger.warning("Ghi audit FORECAST_RETRAIN thất bại sau khi huấn luyện xong: %s", audit_err)
        return {"status": "SUCCEEDED", "trained_until": latest_date}

    err_tail = stderr_tail or stdout_tail or f"returncode={result.returncode}"
    _write_audit(
        "FORECAST_RETRAIN_FAILED",
        {
            "trained_until": latest_date,
            "stderr_tail": err_tail,
        },
    )
    if raise_on_error:
        raise RuntimeError(f"Huấn luyện lại thất bại (code={result.returncode}): {err_tail}")
    return {"status": "FAILED", "trained_until": latest_date, "error": err_tail}


async def trigger_forecast_rerun():
    """
    Chạy lại pipeline ML sau khi import dữ liệu mới.
    Chạy trong BackgroundTasks, không block request.
    """
    try:
        await asyncio.to_thread(run_forecast_retrain_sync, triggered_by="import_sales", raise_on_error=False)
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
