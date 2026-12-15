"""5A (A4 & A5): Bộ điều phối nạp dữ liệu tự động (hàng đợi đơn, gom lô theo debounce) và giám sát cửa hàng chậm."""
from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import backend.core.config as config
from backend.core.business_date import get_active_forecast_run, get_business_context
from backend.core.database import execute_sql
from backend.core.forecaster import (
    evaluate_forecast_action,
    run_forecast_retrain_sync,
    run_forecast_supplement_sync,
)
from backend.core.series_state import refresh_series_state

logger = logging.getLogger("procurement_backend.ingest_pipeline")

_REQUIRED_INGEST_TABLES = (
    "store_connections",
    "ingest_batches",
    "ingest_pipeline_runs",
    "inbound_shipments",
)


def table_exists(table_name: str) -> bool:
    """Kiểm tra bảng có tồn tại trong schema public không (dùng để DB thật chạy an toàn khi thiếu bảng 5A)."""
    try:
        rows = execute_sql(
            "SELECT to_regclass(%(tbl)s) IS NOT NULL AS exists_flag",
            {"tbl": f"public.{table_name}"},
        )
        return bool(rows and rows[0].get("exists_flag"))
    except Exception:
        return False


def store_ingest_tables_ready() -> bool:
    """True khi đầy đủ các bảng kết nối cửa hàng 5A tồn tại trên DB hiện tại."""
    try:
        rows = execute_sql(
            """
            SELECT COUNT(*) AS cnt
            FROM information_schema.tables
            WHERE table_schema = 'public'
              AND table_name = ANY(%(names)s::text[])
            """,
            {"names": list(_REQUIRED_INGEST_TABLES)},
        )
        return bool(rows and int(rows[0]["cnt"]) == len(_REQUIRED_INGEST_TABLES))
    except Exception:
        return False


def inbound_shipments_ready() -> bool:
    """True khi bảng inbound_shipments tồn tại trên DB hiện tại."""
    return table_exists("inbound_shipments")


def _to_date(val: Any) -> Optional[dt.date]:
    if val is None:
        return None
    if isinstance(val, dt.datetime):
        return val.date()
    if isinstance(val, dt.date):
        return val
    return dt.date.fromisoformat(str(val)[:10])


def get_store_statuses() -> List[Dict[str, Any]]:
    """
    A3 & A5: Tổng hợp trạng thái kết nối của từng cửa hàng:
    - NO_KEY: chưa tạo khóa
    - REVOKED: khóa đã thu hồi (is_active = FALSE)
    - LAGGING: đang hoạt động nhưng số ngày chậm >= INGEST_STALE_DAYS
    - ACTIVE: đang hoạt động bình thường
    """
    rows = execute_sql(
        """
        WITH sales_max AS (
            SELECT location_id, MAX(sale_date) AS max_sale_date
            FROM demand_history
            GROUP BY location_id
        )
        SELECT l.id AS location_id,
               l.code AS store_code,
               l.name,
               l.region,
               sc.location_id IS NOT NULL AS has_connection,
               sc.is_active,
               sc.created_at,
               sc.revoked_at,
               sc.last_push_at,
               sc.last_data_date,
               sm.max_sale_date
        FROM locations l
        LEFT JOIN store_connections sc ON sc.location_id = l.id
        LEFT JOIN sales_max sm ON sm.location_id = l.id
        ORDER BY l.code ASC
        """,
        {},
    )
    stale_days = config.get_ingest_stale_days()

    # Ngày dữ liệu hiệu dụng của cửa hàng đang kết nối: ưu tiên last_data_date, fallback max(demand_history.sale_date)
    effective_dates: Dict[int, Optional[dt.date]] = {}
    for r in rows:
        if r["has_connection"] and r["is_active"]:
            eff = _to_date(r["last_data_date"]) or _to_date(r["max_sale_date"])
            effective_dates[int(r["location_id"])] = eff

    non_null_dates = [d for d in effective_dates.values() if d is not None]
    max_date = max(non_null_dates) if non_null_dates else None

    result: List[Dict[str, Any]] = []
    for r in rows:
        lid = int(r["location_id"])
        last_d = _to_date(r["last_data_date"])
        lag_days: Optional[int] = None
        if not r["has_connection"]:
            st = "NO_KEY"
        elif not r["is_active"]:
            st = "REVOKED"
        else:
            eff_d = effective_dates.get(lid)
            if max_date is not None and eff_d is not None:
                lag_days = max(0, (max_date - eff_d).days)
            st = "LAGGING" if (lag_days is not None and lag_days >= stale_days) else "ACTIVE"

        result.append(
            {
                "location_id": lid,
                "store_code": r["store_code"],
                "name": r["name"],
                "region": r["region"],
                "status": st,
                "is_active": bool(r["is_active"]) if r["has_connection"] else False,
                "created_at": r["created_at"].isoformat() if r.get("created_at") else None,
                "revoked_at": r["revoked_at"].isoformat() if r.get("revoked_at") else None,
                "last_push_at": r["last_push_at"].isoformat() if r.get("last_push_at") else None,
                "last_data_date": last_d.isoformat() if last_d else None,
                "lag_days": lag_days,
                "stale_threshold_days": stale_days,
            }
        )
    return result


def check_stale_stores_once() -> List[Dict[str, Any]]:
    """A5: Kiểm tra định kỳ cửa hàng chậm dữ liệu; bỏ qua an toàn khi DB chưa có bảng 5A."""
    if not store_ingest_tables_ready():
        return []
    stores = get_store_statuses()
    lagging = [s for s in stores if s["status"] == "LAGGING"]
    for s in lagging:
        logger.warning(
            "Cửa hàng chậm dữ liệu (LAGGING): %s — ngày dữ liệu cuối %s, chậm %s ngày (ngưỡng %s ngày).",
            s["store_code"],
            s["last_data_date"] or "chưa gửi",
            s["lag_days"],
            s["stale_threshold_days"],
        )
    return lagging


def _run_alert_scan_default() -> Dict[str, Any]:
    from backend.routers.alerts import run_alert_scan_internal

    return run_alert_scan_internal()


class IngestPipelineCoordinator:
    """
    A4: Một hàng đợi và một tiến trình nền duy nhất (thread + Condition),
    gom lô trong khoảng INGEST_DEBOUNCE_SECONDS; nếu có lô mới trong lúc đang chạy thì xếp thêm đúng một lượt sau.
    """

    def __init__(
        self,
        *,
        retrain_fn: Optional[Callable[[], Dict[str, Any]]] = None,
        supplement_fn: Optional[Callable[[], Dict[str, Any]]] = None,
        alert_scan_fn: Optional[Callable[[], Dict[str, Any]]] = None,
    ) -> None:
        self._cond = threading.Condition()
        self._pending_batch_ids: List[int] = []
        self._pending_rows: int = 0
        self._deadline: Optional[float] = None
        self._running: bool = False
        self._stop: bool = False
        self._worker: Optional[threading.Thread] = None
        self._retrain_fn = retrain_fn
        self._supplement_fn = supplement_fn
        self._alert_scan_fn = alert_scan_fn

    def _ensure_worker_locked(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._stop = False
            self._worker = threading.Thread(
                target=self._worker_loop,
                name="ingest-pipeline-worker",
                daemon=True,
            )
            self._worker.start()

    def enqueue(self, batch_id: int, rows_written: int, *, debounce_seconds: Optional[float] = None) -> None:
        delay = config.get_ingest_debounce_seconds() if debounce_seconds is None else max(0.0, float(debounce_seconds))
        with self._cond:
            self._pending_batch_ids.append(int(batch_id))
            self._pending_rows += max(0, int(rows_written))
            self._deadline = time.monotonic() + delay
            self._ensure_worker_locked()
            self._cond.notify_all()

    def wait_idle(self, timeout: float = 30.0) -> bool:
        """Chờ tới khi hàng đợi trống và không còn lượt chạy nào đang xử lý (hữu ích cho test)."""
        end = time.monotonic() + timeout
        with self._cond:
            while self._running or self._pending_batch_ids:
                rem = end - time.monotonic()
                if rem <= 0:
                    return False
                self._cond.wait(timeout=min(0.2, rem))
            return True

    def shutdown(self, timeout: float = 5.0) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()
            worker = self._worker
        if worker is not None and worker.is_alive():
            worker.join(timeout=timeout)

    def _worker_loop(self) -> None:
        while True:
            with self._cond:
                while not self._pending_batch_ids and not self._stop:
                    self._cond.wait()
                if self._stop and not self._pending_batch_ids:
                    return

                # Chờ hết khoảng gom lô (debounce); nếu có lô mới vào thì deadline đã được dời
                while self._pending_batch_ids and not self._stop:
                    now = time.monotonic()
                    if self._deadline is None or now >= self._deadline:
                        break
                    self._cond.wait(timeout=self._deadline - now)

                if self._stop and not self._pending_batch_ids:
                    return

                batch_ids = list(self._pending_batch_ids)
                rows_written = self._pending_rows
                self._pending_batch_ids.clear()
                self._pending_rows = 0
                self._deadline = None
                self._running = True

            try:
                self.execute_run(batch_ids, rows_written)
            except Exception as exc:
                logger.exception("Lỗi không mong đợi trong bộ điều phối nạp dữ liệu: %s", exc)
            finally:
                with self._cond:
                    self._running = False
                    self._cond.notify_all()

    def execute_run(self, batch_ids: List[int], rows_written: int) -> Optional[int]:
        """Thực thi tuần tự 6 bước A4.3 cho một lượt điều phối và ghi ingest_pipeline_runs."""
        if not store_ingest_tables_ready():
            logger.warning("Bỏ qua lượt điều phối vì DB thiếu bảng 5A.")
            return None

        biz_before = get_business_context()
        active_before = get_active_forecast_run()
        run_id_before = int(active_before["id"]) if active_before else None
        bdate_before = biz_before.get("business_date")

        inserted = execute_sql(
            """
            INSERT INTO ingest_pipeline_runs (
                trigger_batch_ids, forecast_run_id_before, business_date_before, status
            )
            VALUES (%(bids)s::bigint[], %(fr_before)s, %(bd_before)s::date, 'RUNNING')
            RETURNING id
            """,
            {
                "bids": batch_ids,
                "fr_before": run_id_before,
                "bd_before": bdate_before,
            },
        )
        pipeline_run_id = int(inserted[0]["id"])
        timings: Dict[str, int] = {}
        decision = "SKIPPED"
        reason: Optional[str] = None
        alerts_opened = 0
        alerts_closed = 0

        try:
            # Bước 1: cập nhật trạng thái chuỗi
            t0 = time.perf_counter()
            refresh_series_state()
            timings["refresh_before_ms"] = int((time.perf_counter() - t0) * 1000)

            # Bước 2: đánh giá hành động dự báo (dùng lại nguyên hàm có sẵn)
            t1 = time.perf_counter()
            plan = evaluate_forecast_action(max(1, int(rows_written)))
            timings["evaluate_ms"] = int((time.perf_counter() - t1) * 1000)

            raw_status = plan.get("forecast_status")
            auto_forecast = config.get_ingest_auto_forecast()
            if raw_status == "RETRAIN_SCHEDULED":
                if auto_forecast:
                    decision = "RETRAIN"
                    reason = None
                else:
                    decision = "SKIPPED"
                    reason = "INGEST_AUTO_FORECAST đang tắt"
            elif raw_status == "SUPPLEMENT_SCHEDULED":
                if auto_forecast:
                    decision = "SUPPLEMENT"
                    reason = None
                else:
                    decision = "SKIPPED"
                    reason = "INGEST_AUTO_FORECAST đang tắt"
            else:
                decision = "SKIPPED"
                reason = plan.get("forecast_reason")

            # Bước 3: chạy dự báo đồng bộ (chờ xong để bước 4 & 5 dùng dự báo mới)
            t2 = time.perf_counter()
            if decision == "RETRAIN":
                if self._retrain_fn is not None:
                    self._retrain_fn()
                else:
                    run_forecast_retrain_sync(triggered_by="store_ingest", raise_on_error=True)
            elif decision == "SUPPLEMENT":
                if self._supplement_fn is not None:
                    self._supplement_fn()
                else:
                    run_forecast_supplement_sync()
            timings["forecast_ms"] = int((time.perf_counter() - t2) * 1000)

            # Bước 4: cập nhật lại trạng thái chuỗi sau dự báo
            t3 = time.perf_counter()
            refresh_series_state()
            timings["refresh_after_ms"] = int((time.perf_counter() - t3) * 1000)

            # Bước 5: quét cảnh báo nếu INGEST_AUTO_SCAN_ALERTS bật
            t4 = time.perf_counter()
            if config.get_ingest_auto_scan_alerts():
                scan_res = self._alert_scan_fn() if self._alert_scan_fn is not None else _run_alert_scan_default()
                alerts_opened = int(scan_res.get("new_alerts") or 0)
                alerts_closed = int(scan_res.get("resolved_alerts") or 0)
            timings["alert_scan_ms"] = int((time.perf_counter() - t4) * 1000)

            # Bước 6: ghi kết quả hoàn tất
            biz_after = get_business_context()
            active_after = get_active_forecast_run()
            run_id_after = int(active_after["id"]) if active_after else run_id_before
            bdate_after = biz_after.get("business_date")

            execute_sql(
                """
                UPDATE ingest_pipeline_runs
                SET finished_at            = now(),
                    forecast_decision      = %(dec)s,
                    forecast_reason        = %(reason)s,
                    forecast_run_id_after  = %(fr_after)s,
                    business_date_after    = %(bd_after)s::date,
                    alerts_opened          = %(a_open)s,
                    alerts_closed          = %(a_close)s,
                    step_timings           = %(timings)s::jsonb,
                    status                 = 'SUCCEEDED',
                    error                  = NULL
                WHERE id = %(id)s
                """,
                {
                    "dec": decision,
                    "reason": reason,
                    "fr_after": run_id_after,
                    "bd_after": bdate_after,
                    "a_open": alerts_opened,
                    "a_close": alerts_closed,
                    "timings": json.dumps(timings, ensure_ascii=False),
                    "id": pipeline_run_id,
                },
            )
            return pipeline_run_id
        except Exception as exc:
            logger.error("Lượt điều phối #%d thất bại: %s", pipeline_run_id, exc)
            try:
                execute_sql(
                    """
                    UPDATE ingest_pipeline_runs
                    SET finished_at       = now(),
                        forecast_decision = %(dec)s,
                        forecast_reason   = %(reason)s,
                        step_timings      = %(timings)s::jsonb,
                        status            = 'FAILED',
                        error             = %(err)s
                    WHERE id = %(id)s
                    """,
                    {
                        "dec": decision,
                        "reason": reason,
                        "timings": json.dumps(timings, ensure_ascii=False),
                        "err": str(exc)[:2000],
                        "id": pipeline_run_id,
                    },
                )
            except Exception:
                pass
            return pipeline_run_id


# Thực thể điều phối duy nhất dùng chung trong tiến trình backend
pipeline_coordinator = IngestPipelineCoordinator()
