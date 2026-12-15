#!/usr/bin/env python
"""
5A (A6): Bộ giả lập điểm bán CA_1 và TX_1.
Chỉ đọc tồn đầu & inbound_shipments từ DB (--dsn), gửi toàn bộ dữ liệu qua API (--api), không ghi thẳng DB.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx
import psycopg
from psycopg.rows import dict_row

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_CSV_PATH = ROOT_DIR / "ml" / "eval" / "data" / "m5_that_2305_1906.csv"
DEFAULT_OUT_DIR = ROOT_DIR / "out"
STORES_ORDER = ("CA_1", "TX_1")
MAX_SIM_DATE = dt.date(2016, 6, 19)
FIRST_SIM_DATE = dt.date(2016, 5, 23)


def parse_dsn_db_name(dsn: str) -> str:
    clean = dsn.replace("postgresql+psycopg://", "postgresql://", 1)
    return urlparse(clean).path.lstrip("/")


def assert_safe_target_db(
    dsn_db: Optional[str],
    api_db: Optional[str],
    *,
    allow_production: bool = False,
) -> None:
    """Chốt an toàn: từ chối chạy nếu --dsn hoặc backend trỏ vào DB 'procurement' khi thiếu --allow-production."""
    if allow_production:
        return
    if (dsn_db or "").strip() == "procurement":
        raise RuntimeError(
            "TỪ CHỐI CHẠY: --dsn đang trỏ vào DB thật 'procurement'. "
            "Chỉ chạy trên DB demo (procurement_demo) hoặc thêm --allow-production nếu thực sự chủ ý."
        )
    if (api_db or "").strip() == "procurement":
        raise RuntimeError(
            "TỪ CHỐI CHẠY: Backend API đang kết nối DB thật 'procurement'. "
            "Hãy chạy backend demo trên cổng 8001 với POSTGRES_DB=procurement_demo hoặc thêm --allow-production."
        )


def _default_dsn() -> str:
    user = os.getenv("POSTGRES_USER", "app")
    pwd = os.getenv("DB_PASSWORD", "postgreSQL123")
    host = os.getenv("DB_HOST", "localhost")
    port = os.getenv("DB_PORT", "5432")
    db = os.getenv("POSTGRES_DB", "procurement_demo")
    return f"postgresql://{user}:{pwd}@{host}:{port}/{db}"


def _load_m5_csv(csv_path: Path) -> Dict[str, Dict[str, Dict[str, int]]]:
    """Đọc CSV M5 -> {date_iso: {store_code: {sku: qty_sold}}}."""
    data: Dict[str, Dict[str, Dict[str, int]]] = defaultdict(lambda: defaultdict(dict))
    with csv_path.open("r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            d = row["date"].strip()
            st = row["store_id"].strip()
            sku = row["item_id"].strip()
            qty = int(float(row["qty_sold"]))
            data[d][st][sku] = qty
    return data


def _read_db_readonly_info(dsn: str) -> Tuple[str, Dict[str, Dict[str, int]], Dict[str, Optional[str]]]:
    """Đọc chỉ đọc từ DB: tên DB thực, tồn đầu (on_hand) và ngày bán cuối theo cửa hàng."""
    clean = dsn.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(clean, row_factory=dict_row, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
            cur.execute("SELECT current_database() AS db")
            db_name = str(cur.fetchone()["db"])

            cur.execute(
                """
                SELECT l.code AS store_code, p.sku_code, il.on_hand
                FROM inventory_levels il
                JOIN products p ON p.id = il.product_id
                JOIN locations l ON l.id = il.location_id
                ORDER BY l.code, p.sku_code
                """
            )
            inv: Dict[str, Dict[str, int]] = defaultdict(dict)
            for r in cur.fetchall():
                inv[str(r["store_code"])][str(r["sku_code"])] = int(r["on_hand"])

            cur.execute(
                """
                SELECT l.code AS store_code,
                       GREATEST(
                           sc.last_data_date,
                           (SELECT MAX(dh.sale_date) FROM demand_history dh WHERE dh.location_id = l.id)
                       ) AS last_d
                FROM locations l
                LEFT JOIN store_connections sc ON sc.location_id = l.id
                """
            )
            last_dates: Dict[str, Optional[str]] = {}
            for r in cur.fetchall():
                val = r.get("last_d")
                last_dates[str(r["store_code"])] = val.isoformat() if hasattr(val, "isoformat") else (str(val)[:10] if val else None)

    return db_name, dict(inv), last_dates


def _read_open_inbound_shipments(dsn: str) -> List[Dict[str, Any]]:
    """Đọc chỉ đọc các lô hàng đang về (inbound_shipments.status = 'OPEN') trong DB demo."""
    clean = dsn.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(clean, row_factory=dict_row, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
            cur.execute(
                """
                SELECT s.id AS shipment_id,
                       s.pr_id,
                       pr.code AS pr_code,
                       p.sku_code AS sku,
                       l.code AS store_code,
                       s.qty_ordered,
                       s.qty_received,
                       s.eta_date
                FROM inbound_shipments s
                JOIN purchase_requests pr ON pr.id = s.pr_id
                JOIN products p ON p.id = s.product_id
                JOIN locations l ON l.id = s.location_id
                WHERE s.status = 'OPEN'
                  AND pr.status = 'APPROVED'
                  AND pr.code NOT LIKE 'PR-SIM-%%'
                ORDER BY s.eta_date ASC, s.id ASC
                """
            )
            return list(cur.fetchall())


def _admin_login(client: httpx.Client, api_base: str, email: str, password: str) -> str:
    resp = client.post(
        f"{api_base}/api/auth/login",
        data={"username": email, "password": password},
        timeout=15.0,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Đăng nhập quản trị thất bại ({resp.status_code}): {resp.text}")
    return str(resp.json()["access_token"])


def _ensure_store_keys(
    client: httpx.Client,
    api_base: str,
    admin_headers: Dict[str, str],
    state: Dict[str, Any],
) -> Dict[str, str]:
    keys: Dict[str, str] = state.setdefault("store_keys", {})
    for sc in STORES_ORDER:
        if not keys.get(sc):
            resp = client.post(f"{api_base}/api/ingest/stores/{sc}/key", headers=admin_headers, timeout=15.0)
            if resp.status_code != 200:
                raise RuntimeError(f"Không tạo được khóa cho {sc} ({resp.status_code}): {resp.text}")
            keys[sc] = str(resp.json()["api_key"])
    return keys


def _get_latest_pipeline_run(client: httpx.Client, api_base: str, admin_headers: Dict[str, str]) -> Optional[Dict[str, Any]]:
    resp = client.get(f"{api_base}/api/ingest/pipeline-runs", params={"limit": 1}, headers=admin_headers, timeout=15.0)
    if resp.status_code != 200:
        return None
    items = resp.json().get("items") or []
    return items[0] if items else None


def _wait_for_pipeline_run(
    client: httpx.Client,
    api_base: str,
    admin_headers: Dict[str, str],
    expected_batch_ids: List[int],
    timeout_s: float = 360.0,
) -> Optional[Dict[str, Any]]:
    """Chờ bộ điều phối chạy xong lượt có chứa các ingest_batch_id vừa gửi."""
    if not expected_batch_ids:
        return None
    target_set = set(expected_batch_ids)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            resp = client.get(f"{api_base}/api/ingest/pipeline-runs", params={"limit": 10}, headers=admin_headers, timeout=15.0)
        except httpx.HTTPError:
            time.sleep(1.5)
            continue
        if resp.status_code == 200:
            items = resp.json().get("items") or []
            for run in items:
                run_bids = set(run.get("trigger_batch_ids") or [])
                if target_set.issubset(run_bids) and run.get("status") in ("SUCCEEDED", "FAILED"):
                    return run
            # Nếu 2 batch rơi vào 2 lượt liên tiếp, chấp nhận khi tất cả batch đã nằm trong các lượt hoàn tất
            done_bids = set()
            latest_matched = None
            for run in items:
                if run.get("status") in ("SUCCEEDED", "FAILED"):
                    rb = set(run.get("trigger_batch_ids") or [])
                    if rb & target_set:
                        done_bids |= (rb & target_set)
                        if latest_matched is None:
                            latest_matched = run
            if target_set.issubset(done_bids) and latest_matched is not None:
                return latest_matched
        time.sleep(1.5)
    raise TimeoutError(f"Quá thời gian chờ ({timeout_s}s) lượt điều phối cho các lô {expected_batch_ids}.")


def _save_state(state_path: Path, state: Dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run_simulation(args: argparse.Namespace) -> Dict[str, Any]:
    api_base = args.api.rstrip("/")
    dsn = args.dsn or _default_dsn()

    # 1. Kiểm tra an toàn trước khi làm bất kỳ thao tác nào
    parsed_dsn_db = parse_dsn_db_name(dsn)
    assert_safe_target_db(parsed_dsn_db, None, allow_production=args.allow_production)

    actual_dsn_db, initial_inv, db_last_dates = _read_db_readonly_info(dsn)
    assert_safe_target_db(actual_dsn_db, None, allow_production=args.allow_production)

    client = httpx.Client(timeout=30.0)
    try:
        token = _admin_login(client, api_base, args.admin_email, args.admin_password)
        admin_headers = {"Authorization": f"Bearer {token}"}

        bdate_resp = client.get(f"{api_base}/api/system/business-date", headers=admin_headers, timeout=15.0)
        if bdate_resp.status_code != 200:
            raise RuntimeError(f"Không đọc được /api/system/business-date ({bdate_resp.status_code}): {bdate_resp.text}")
        bdate_info = bdate_resp.json()
        api_db_name = bdate_info.get("database_name")
        assert_safe_target_db(actual_dsn_db, api_db_name, allow_production=args.allow_production)

        # 2. Nạp trạng thái tồn kho nội bộ của script
        state_path = Path(args.state_file)
        if args.reset_state and state_path.exists():
            state_path.unlink()

        if state_path.exists():
            state = json.loads(state_path.read_text(encoding="utf-8"))
        else:
            state = {
                "inventory": initial_inv,
                "sent_shipment_ids": [],
                "store_keys": {},
                "last_sim_date": None,
            }

        # Nếu khóa trong state bị 401/403 (ví dụ sau khi tạo lại DB demo), đảm bảo tạo lại khóa khi reset
        store_keys = _ensure_store_keys(client, api_base, admin_headers, state)
        _save_state(state_path, state)

        # 3. Xác định ngày bắt đầu liên tục kế tiếp last_data_date
        m5_data = _load_m5_csv(Path(args.csv_path))
        latest_existing: Optional[dt.date] = None
        for d_str in db_last_dates.values():
            if d_str:
                cand = dt.date.fromisoformat(d_str[:10])
                if latest_existing is None or cand > latest_existing:
                    latest_existing = cand
        if state.get("last_sim_date"):
            cand = dt.date.fromisoformat(str(state["last_sim_date"])[:10])
            if latest_existing is None or cand > latest_existing:
                latest_existing = cand

        start_date = (latest_existing + dt.timedelta(days=1)) if latest_existing else FIRST_SIM_DATE
        if start_date < FIRST_SIM_DATE:
            start_date = FIRST_SIM_DATE

        lag_store = (args.lag_store or "").strip() or None
        lag_days = max(0, int(args.lag_days or 0)) if lag_store else 0
        lag_buffer: List[Tuple[str, Dict[str, Any], List[int]]] = []

        daily_logs: List[Dict[str, Any]] = []
        special_events: List[Dict[str, Any]] = []
        inv_state: Dict[str, Dict[str, int]] = state["inventory"]
        sent_ship_ids: set[int] = set(int(x) for x in state.get("sent_shipment_ids") or [])

        for day_idx in range(args.days):
            sim_date = start_date + dt.timedelta(days=day_idx)
            if sim_date > MAX_SIM_DATE:
                print(f"[sim] Đã tới ngày cuối dữ liệu M5 ({MAX_SIM_DATE}), dừng giả lập.")
                break

            d_iso = sim_date.isoformat()
            day_sales_map = m5_data.get(d_iso, {})

            # Đọc chỉ đọc inbound_shipments OPEN trước khi tính hàng về ngày d
            open_ships = _read_open_inbound_shipments(dsn)
            day_arrivals_by_store: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
            for sh in open_ships:
                sid = int(sh["shipment_id"])
                eta = sh["eta_date"]
                eta_d = eta if isinstance(eta, dt.date) else dt.date.fromisoformat(str(eta)[:10])
                rem = int(sh["qty_ordered"]) - int(sh["qty_received"])
                if sid not in sent_ship_ids and rem > 0 and eta_d <= sim_date:
                    day_arrivals_by_store[str(sh["store_code"])].append(
                        {
                            "shipment_id": sid,
                            "pr_code": str(sh["pr_code"]),
                            "sku": str(sh["sku"]),
                            "qty": rem,
                            "eta_date": eta_d.isoformat(),
                        }
                    )

            day_entry: Dict[str, Any] = {
                "day_index": day_idx + 1,
                "date": d_iso,
                "batches": [],
                "arrivals": [],
                "lost_demand_total": 0,
                "lost_demand_items": [],
                "pipeline_run": None,
                "store_statuses": [],
            }
            accepted_batch_ids: List[int] = []

            for store_code in STORES_ORDER:
                store_inv = inv_state.setdefault(store_code, {})
                store_demand = day_sales_map.get(store_code, {})
                arrivals_for_store = day_arrivals_by_store.get(store_code, [])
                arrived_by_sku: Dict[str, int] = defaultdict(int)
                receipts_payload: List[Dict[str, Any]] = []
                shipment_ids_in_batch: List[int] = []

                for arr in arrivals_for_store:
                    arrived_by_sku[arr["sku"]] += int(arr["qty"])
                    receipts_payload.append(
                        {"pr_code": arr["pr_code"], "sku": arr["sku"], "qty": int(arr["qty"])}
                    )
                    shipment_ids_in_batch.append(int(arr["shipment_id"]))
                    day_entry["arrivals"].append({"store_code": store_code, **arr})

                sales_payload: List[Dict[str, Any]] = []
                inv_payload: List[Dict[str, Any]] = []
                skus = sorted(set(store_demand.keys()) | set(arrived_by_sku.keys()))
                for sku in skus:
                    demand = int(store_demand.get(sku, 0))
                    on_hand_start = int(store_inv.get(sku, 0))
                    sold = min(demand, on_hand_start)
                    lost = max(0, demand - sold)
                    arrived = int(arrived_by_sku.get(sku, 0))
                    on_hand_end = on_hand_start - sold + arrived
                    store_inv[sku] = on_hand_end

                    if sku in store_demand:
                        sales_payload.append({"sku": sku, "qty": sold})
                    inv_payload.append({"sku": sku, "on_hand": on_hand_end})
                    if lost > 0:
                        day_entry["lost_demand_total"] += lost
                        day_entry["lost_demand_items"].append(
                            {
                                "store_code": store_code,
                                "sku": sku,
                                "demand": demand,
                                "sold": sold,
                                "lost": lost,
                            }
                        )

                payload: Dict[str, Any] = {
                    "batch_id": f"{store_code}-{d_iso}",
                    "date": d_iso,
                    "sales": sales_payload,
                    "inventory": inv_payload,
                }
                if receipts_payload:
                    payload["receipts"] = receipts_payload

                # Tùy chọn --lag-store / --lag-days: tạm giữ lô trong lag_days ngày đầu
                if lag_store == store_code and day_idx < lag_days:
                    lag_buffer.append((store_code, payload, shipment_ids_in_batch))
                    day_entry["batches"].append(
                        {
                            "store_code": store_code,
                            "batch_id": payload["batch_id"],
                            "skipped_due_to_lag": True,
                        }
                    )
                    continue

                # Tùy chọn --bad-row (ngày đầu, cửa hàng đầu): gửi lô có dòng lỗi trước -> mong đợi 422 REJECTED
                if args.bad_row and day_idx == 0 and store_code == STORES_ORDER[0]:
                    bad_payload = {
                        "batch_id": f"{store_code}-{d_iso}-bad",
                        "date": d_iso,
                        "sales": list(sales_payload) + [{"sku": "SKU_KHONG_TON_TAI", "qty": -5}],
                        "inventory": inv_payload,
                    }
                    bad_resp = client.post(
                        f"{api_base}/api/ingest/{store_code}/daily",
                        headers={"X-Store-Key": store_keys[store_code]},
                        json=bad_payload,
                    )
                    special_events.append(
                        {
                            "event": "BAD_ROW",
                            "date": d_iso,
                            "store_code": store_code,
                            "batch_id": bad_payload["batch_id"],
                            "status_code": bad_resp.status_code,
                            "response": bad_resp.json(),
                        }
                    )
                    print(f"  [bad-row] {bad_payload['batch_id']} -> HTTP {bad_resp.status_code}: {bad_resp.json()}")

                # Nếu cửa hàng vừa hết giai đoạn trễ, gửi bù các lô đã giữ trước khi gửi ngày hiện tại
                to_send: List[Tuple[str, Dict[str, Any], List[int]]] = []
                if lag_store == store_code and day_idx == lag_days and lag_buffer:
                    to_send.extend(lag_buffer)
                    lag_buffer.clear()
                to_send.append((store_code, payload, shipment_ids_in_batch))

                for sc_send, pl_send, sids_send in to_send:
                    resp = client.post(
                        f"{api_base}/api/ingest/{sc_send}/daily",
                        headers={"X-Store-Key": store_keys[sc_send]},
                        json=pl_send,
                    )
                    body = resp.json()
                    day_entry["batches"].append(
                        {
                            "store_code": sc_send,
                            "batch_id": pl_send["batch_id"],
                            "sales_rows": len(pl_send["sales"]),
                            "inventory_rows": len(pl_send["inventory"]),
                            "receipts_rows": len(pl_send.get("receipts") or []),
                            "status_code": resp.status_code,
                            "response": body,
                        }
                    )
                    if resp.status_code == 202 and body.get("ingest_batch_id"):
                        accepted_batch_ids.append(int(body["ingest_batch_id"]))
                        for sid in sids_send:
                            sent_ship_ids.add(sid)

                    # Tùy chọn --resend (ngày đầu, cửa hàng đầu): gửi lại đúng lô vừa gửi -> mong đợi 200 DUPLICATE
                    if args.resend and day_idx == 0 and sc_send == STORES_ORDER[0] and pl_send["batch_id"] == payload["batch_id"]:
                        dup_resp = client.post(
                            f"{api_base}/api/ingest/{sc_send}/daily",
                            headers={"X-Store-Key": store_keys[sc_send]},
                            json=pl_send,
                        )
                        special_events.append(
                            {
                                "event": "RESEND_DUPLICATE",
                                "date": d_iso,
                                "store_code": sc_send,
                                "batch_id": pl_send["batch_id"],
                                "status_code": dup_resp.status_code,
                                "response": dup_resp.json(),
                            }
                        )
                        print(f"  [resend] {pl_send['batch_id']} -> HTTP {dup_resp.status_code}: {dup_resp.json()}")

            # Lưu state sau mỗi ngày
            state["sent_shipment_ids"] = sorted(sent_ship_ids)
            state["last_sim_date"] = d_iso
            _save_state(state_path, state)

            # Chờ bộ điều phối xong (mặc định) hoặc nghỉ --pause S giây
            if args.pause is not None:
                time.sleep(max(0.0, float(args.pause)))
                prun = _get_latest_pipeline_run(client, api_base, admin_headers)
            else:
                prun = _wait_for_pipeline_run(client, api_base, admin_headers, accepted_batch_ids)

            day_entry["pipeline_run"] = prun
            st_resp = client.get(f"{api_base}/api/ingest/stores", headers=admin_headers, timeout=15.0)
            if st_resp.status_code == 200:
                day_entry["store_statuses"] = st_resp.json().get("items") or []

            dec = prun.get("forecast_decision") if prun else "NONE"
            bd_b = prun.get("business_date_before") if prun else None
            bd_a = prun.get("business_date_after") if prun else None
            ao = prun.get("alerts_opened") if prun else 0
            ac = prun.get("alerts_closed") if prun else 0
            fc_ms = (prun.get("step_timings") or {}).get("forecast_ms") if prun else None
            print(
                f"[sim {d_iso}] batches={len(accepted_batch_ids)} | decision={dec} ({fc_ms}ms) "
                f"| biz_date: {bd_b} -> {bd_a} | alerts: +{ao}/-{ac} "
                f"| lost={day_entry['lost_demand_total']} | arrivals={len(day_entry['arrivals'])}"
            )
            daily_logs.append(day_entry)

        summary = {
            "api": api_base,
            "database_name": api_db_name,
            "days_requested": args.days,
            "days_executed": len(daily_logs),
            "options": {
                "lag_store": lag_store,
                "lag_days": lag_days,
                "resend": bool(args.resend),
                "bad_row": bool(args.bad_row),
                "pause": args.pause,
            },
            "special_events": special_events,
            "daily_logs": daily_logs,
        }
        log_path = Path(args.log_out) if args.log_out else (
            DEFAULT_OUT_DIR / f"sim_store_log_{dt.datetime.now():%Y%m%d_%H%M%S}.json"
        )
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"[sim] Đã lưu nhật ký tại: {log_path}")
        return summary
    finally:
        client.close()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Bộ giả lập điểm bán CA_1 và TX_1 gửi dữ liệu hằng ngày qua API 5A.")
    p.add_argument("--api", default="http://localhost:8001", help="URL backend demo (mặc định http://localhost:8001)")
    p.add_argument("--dsn", default=None, help="Chuỗi kết nối PostgreSQL chỉ đọc (trỏ vào procurement_demo)")
    p.add_argument("--days", type=int, default=7, help="Số ngày giả lập (tối đa tới 2016-06-19)")
    p.add_argument("--pause", type=float, default=None, help="Nghỉ S giây giữa các ngày; mặc định chờ pipeline xong")
    p.add_argument("--lag-store", default=None, help="Mã cửa hàng tạm ngưng gửi (ví dụ TX_1)")
    p.add_argument("--lag-days", type=int, default=0, help="Số ngày ngưng gửi trước khi gửi bù")
    p.add_argument("--resend", action="store_true", help="Gửi lại 1 lô đã gửi để kiểm tra DUPLICATE")
    p.add_argument("--bad-row", action="store_true", help="Chèn 1 dòng lỗi để kiểm tra REJECTED cả lô rồi gửi lại lô đúng")
    p.add_argument("--allow-production", action="store_true", help="Cho phép chạy trên DB 'procurement' (mặc định tắt)")
    p.add_argument("--csv-path", default=str(DEFAULT_CSV_PATH), help="Đường dẫn file CSV số bán thật M5")
    p.add_argument("--state-file", default=str(DEFAULT_OUT_DIR / "sim_store_state.json"), help="File JSON lưu trạng thái tồn kho")
    p.add_argument("--reset-state", action="store_true", help="Xóa state cũ để đọc lại tồn đầu từ DB demo")
    p.add_argument("--log-out", default=None, help="Đường dẫn file JSON lưu nhật ký giả lập")
    p.add_argument("--admin-email", default="admin@poc.local")
    p.add_argument("--admin-password", default="admin123")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        run_simulation(args)
        return 0
    except RuntimeError as exc:
        print(f"LỖI: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
