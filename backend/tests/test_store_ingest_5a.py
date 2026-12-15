"""5A (A7.1): Bộ test cho kết nối cửa hàng, on_order, inbound_shipments, bộ điều phối và bộ giả lập (không gọi LLM)."""
from __future__ import annotations

import datetime as dt
import io
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Dict

import pytest
from fastapi.testclient import TestClient

from backend.agent.answer_slots import build_answer_slots
from backend.agent.orchestrator import build_server_fallback_answer
from backend.agent.tools.forecast_summary import get_forecasts_summary
from backend.agent.tools.stock_risk import get_stock_risk
from backend.core.business_date import get_business_context
from backend.core.database import execute_sql
from backend.core.ingest_pipeline import (
    IngestPipelineCoordinator,
    check_stale_stores_once,
    pipeline_coordinator,
    store_ingest_tables_ready,
)
from backend.main import app
from backend.scripts.simulate_store_push import assert_safe_target_db

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
MIGRATION_SQL_PATH = ROOT_DIR / "db" / "migrations" / "2026121501_store_ingest.sql"

client = TestClient(app)


def _login_headers(email: str, password: str) -> Dict[str, str]:
    resp = client.post("/api/auth/login", data={"username": email, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _drop_5a_tables() -> None:
    execute_sql(
        """
        DROP TABLE IF EXISTS inbound_shipments CASCADE;
        DROP TABLE IF EXISTS ingest_pipeline_runs CASCADE;
        DROP TABLE IF EXISTS ingest_batches CASCADE;
        DROP TABLE IF EXISTS store_connections CASCADE;
        """,
        {},
    )


def _apply_5a_migration() -> None:
    sql_text = MIGRATION_SQL_PATH.read_text(encoding="utf-8")
    execute_sql(sql_text, {})


def _create_pending_pr_for_sku(sku: str, store: str, qty: int, eta_date: str) -> tuple[int, str]:
    """Tạo 1 phiếu PENDING_APPROVAL kèm option được chọn để test duyệt phiếu."""
    uid = execute_sql("SELECT id FROM users WHERE email = 'purchaser@poc.local' LIMIT 1", {})[0]["id"]
    pid = execute_sql("SELECT id FROM products WHERE sku_code = %(s)s LIMIT 1", {"s": sku})[0]["id"]
    lid = execute_sql("SELECT id FROM locations WHERE code = %(c)s LIMIT 1", {"c": store})[0]["id"]
    sid = execute_sql("SELECT id FROM suppliers ORDER BY id ASC LIMIT 1", {})[0]["id"]
    code = f"PR-5ATEST-{uuid.uuid4().hex[:8].upper()}"

    pr_id = execute_sql(
        """
        INSERT INTO purchase_requests (code, status, total_value, currency, business_date, created_by_user)
        VALUES (%(code)s, 'PENDING_APPROVAL', %(val)s, 'USD', '2016-05-22', %(uid)s)
        RETURNING id
        """,
        {"code": code, "val": qty * 2.0, "uid": uid},
    )[0]["id"]
    execute_sql(
        """
        INSERT INTO purchase_request_lines
          (request_id, product_id, location_id, supplier_id, option_type, qty, unit_price,
           needed_by_date, is_recommended, is_selected, reason)
        VALUES
          (%(rid)s, %(pid)s, %(lid)s, %(sid)s, 'BALANCED', %(qty)s, 2.0,
           %(eta)s::date, TRUE, TRUE, 'Test 5A')
        """,
        {"rid": pr_id, "pid": pid, "lid": lid, "sid": sid, "qty": qty, "eta": eta_date},
    )
    execute_sql(
        """
        INSERT INTO purchase_request_options
          (purchase_request_id, supplier_id, unit_price, qty, eta_date,
           total_before_discount, total_after_discount, compliance_status, is_recommended, is_selected)
        VALUES
          (%(rid)s, %(sid)s, 2.0, %(qty)s, %(eta)s::date,
           %(tot)s, %(tot)s, 'OK', TRUE, TRUE)
        """,
        {"rid": pr_id, "sid": sid, "qty": qty, "eta": eta_date, "tot": qty * 2.0},
    )
    return int(pr_id), code


def test_missing_5a_tables_graceful_and_approve_preserves_old_behavior():
    """DB thiếu bảng 5A -> API trả 503 thông báo 'chưa bật' (không 500), stale monitor bỏ qua, duyệt phiếu không đổi on_order."""
    _drop_5a_tables()
    assert store_ingest_tables_ready() is False

    admin_hdr = _login_headers("admin@poc.local", "admin123")
    mgr_hdr = _login_headers("manager@poc.local", "manager123")

    for method, path in [
        ("GET", "/api/ingest/stores"),
        ("GET", "/api/ingest/batches"),
        ("GET", "/api/ingest/pipeline-runs"),
        ("POST", "/api/ingest/stores/CA_1/key"),
        ("POST", "/api/ingest/stores/CA_1/revoke"),
    ]:
        r = client.request(method, path, headers=admin_hdr)
        assert r.status_code != 500, f"{method} {path} returned 500: {r.text}"
        assert r.status_code == 503
        assert "chưa bật" in r.text.lower()

    r_push = client.post(
        "/api/ingest/CA_1/daily",
        headers={"X-Store-Key": "sk_dummy"},
        json={"batch_id": "CA_1-nobang", "date": "2016-05-23", "sales": [{"sku": "FOODS_2_074", "qty": 1}]},
    )
    assert r_push.status_code == 503
    assert "chưa bật" in r_push.text.lower()

    assert check_stale_stores_once() == []

    # Duyệt phiếu khi DB thiếu bảng 5A -> on_order không thay đổi (hành vi cũ)
    sku, store = "FOODS_2_074", "CA_1"
    before_oo = execute_sql(
        """SELECT il.on_order FROM inventory_levels il
           JOIN products p ON p.id = il.product_id JOIN locations l ON l.id = il.location_id
           WHERE p.sku_code = %(s)s AND l.code = %(c)s""",
        {"s": sku, "c": store},
    )[0]["on_order"]
    pr_id, _ = _create_pending_pr_for_sku(sku, store, qty=25, eta_date="2016-05-26")
    r_app = client.post(f"/api/requests/{pr_id}/approve", headers=mgr_hdr, json={"reason": "Duyệt test không bảng 5A"})
    assert r_app.status_code == 200, r_app.text
    after_oo = execute_sql(
        """SELECT il.on_order FROM inventory_levels il
           JOIN products p ON p.id = il.product_id JOIN locations l ON l.id = il.location_id
           WHERE p.sku_code = %(s)s AND l.code = %(c)s""",
        {"s": sku, "c": store},
    )[0]["on_order"]
    assert after_oo == before_oo


@pytest.fixture(scope="module", autouse=True)
def _cleanup_5a_tables_after_module():
    yield
    _drop_5a_tables()


@pytest.fixture
def migrated_5a(monkeypatch):
    """Áp migration 5A lên DB test, tắt auto-retrain nền trong HTTP push test để chạy nhanh và xác định."""
    _apply_5a_migration()
    assert store_ingest_tables_ready() is True
    # Không để worker toàn cục chạy LightGBM thật trong các unit test HTTP
    monkeypatch.setattr(pipeline_coordinator, "enqueue", lambda *a, **kw: None)
    yield


def test_business_date_returns_db_name_and_is_demo(migrated_5a):
    """A1.3: GET /api/system/business-date trả thêm database_name và is_demo_db=True trên DB test."""
    hdr = _login_headers("viewer@poc.local", "viewer123")
    r = client.get("/api/system/business-date", headers=hdr)
    assert r.status_code == 200
    body = r.json()
    assert body["database_name"].startswith("procurement_test_")
    assert body["is_demo_db"] is True


def test_auth_keys_rotation_revoke_and_cross_store_rejected(migrated_5a):
    """Sai khóa -> 401; khóa của cửa hàng khác -> 403; khóa đã thu hồi -> 403; DB chỉ lưu hash."""
    admin_hdr = _login_headers("admin@poc.local", "admin123")

    r_ca = client.post("/api/ingest/stores/CA_1/key", headers=admin_hdr)
    assert r_ca.status_code == 200
    ca_key = r_ca.json()["api_key"]
    assert ca_key.startswith("sk_")

    r_tx = client.post("/api/ingest/stores/TX_1/key", headers=admin_hdr)
    assert r_tx.status_code == 200
    tx_key = r_tx.json()["api_key"]

    # Không lưu khóa gốc trong DB
    stored = execute_sql(
        "SELECT api_key_hash FROM store_connections sc JOIN locations l ON l.id = sc.location_id WHERE l.code = 'CA_1'",
        {},
    )[0]["api_key_hash"]
    assert stored != ca_key and len(stored) == 64

    sample = {"batch_id": "AUTH-TEST-1", "date": "2016-05-23", "sales": [{"sku": "FOODS_2_074", "qty": 2}]}
    # Thiếu / sai khóa -> 401
    assert client.post("/api/ingest/CA_1/daily", json=sample).status_code == 401
    assert client.post("/api/ingest/CA_1/daily", headers={"X-Store-Key": "sk_wrong"}, json=sample).status_code == 401
    # Khóa của TX_1 gửi sang CA_1 -> 403
    assert client.post("/api/ingest/CA_1/daily", headers={"X-Store-Key": tx_key}, json=sample).status_code == 403

    # Thu hồi khóa TX_1 -> 403
    r_rev = client.post("/api/ingest/stores/TX_1/revoke", headers=admin_hdr)
    assert r_rev.status_code == 200 and r_rev.json()["status"] == "REVOKED"
    assert client.post("/api/ingest/TX_1/daily", headers={"X-Store-Key": tx_key}, json=sample).status_code == 403


def test_daily_ingest_valid_duplicate_conflict_bad_row_and_date_bounds(migrated_5a):
    """Lô hợp lệ 202, trùng 200 DUPLICATE, khác nội dung 409, 1 dòng lỗi 422 cả lô, ngày quá cũ/xa 422."""
    admin_hdr = _login_headers("admin@poc.local", "admin123")
    ca_key = client.post("/api/ingest/stores/CA_1/key", headers=admin_hdr).json()["api_key"]
    hdr = {"X-Store-Key": ca_key}

    # 1. Lô hợp lệ -> 202 và ghi demand_history + inventory_levels
    bid = f"CA_1-2016-05-23-{uuid.uuid4().hex[:6]}"
    payload = {
        "batch_id": bid,
        "date": "2016-05-23",
        "sales": [{"sku": "FOODS_2_074", "qty": 7}],
        "inventory": [{"sku": "FOODS_2_074", "on_hand": 33}],
    }
    r1 = client.post("/api/ingest/CA_1/daily", headers=hdr, json=payload)
    assert r1.status_code == 202, r1.text
    assert r1.json()["status"] == "ACCEPTED"

    dh = execute_sql(
        """SELECT qty_sold FROM demand_history dh
           JOIN products p ON p.id = dh.product_id JOIN locations l ON l.id = dh.location_id
           WHERE p.sku_code = 'FOODS_2_074' AND l.code = 'CA_1' AND dh.sale_date = '2016-05-23'""",
        {},
    )
    assert dh and int(dh[0]["qty_sold"]) == 7

    # 2. Gửi trùng cùng batch_id + cùng payload -> 200 DUPLICATE
    r_dup = client.post("/api/ingest/CA_1/daily", headers=hdr, json=payload)
    assert r_dup.status_code == 200
    assert r_dup.json()["status"] == "DUPLICATE"
    assert r_dup.json()["ingest_batch_id"] == r1.json()["ingest_batch_id"]

    # 3. Cùng batch_id nhưng khác nội dung -> 409
    payload_diff = {**payload, "sales": [{"sku": "FOODS_2_074", "qty": 9}]}
    r_conf = client.post("/api/ingest/CA_1/daily", headers=hdr, json=payload_diff)
    assert r_conf.status_code == 409

    # 4. Một dòng lỗi -> từ chối cả lô (422), không ghi dòng hợp lệ cùng lô
    bad_bid = f"CA_1-BAD-{uuid.uuid4().hex[:6]}"
    bad_payload = {
        "batch_id": bad_bid,
        "date": "2016-05-24",
        "sales": [
            {"sku": "FOODS_2_074", "qty": 5},
            {"sku": "SKU_KHONG_TON_TAI_5A", "qty": -1},
        ],
        "inventory": [{"sku": "FOODS_2_074", "on_hand": 28}],
    }
    r_bad = client.post("/api/ingest/CA_1/daily", headers=hdr, json=bad_payload)
    assert r_bad.status_code == 422
    assert r_bad.json()["detail"]["status"] == "REJECTED"
    dh_24 = execute_sql(
        """SELECT qty_sold FROM demand_history dh
           JOIN products p ON p.id = dh.product_id JOIN locations l ON l.id = dh.location_id
           WHERE p.sku_code = 'FOODS_2_074' AND l.code = 'CA_1' AND dh.sale_date = '2016-05-24'""",
        {},
    )
    assert dh_24 == []

    # 5. Ngày quá cũ (> 14 ngày trước last_data_date=2016-05-23) -> 422
    r_old = client.post(
        "/api/ingest/CA_1/daily",
        headers=hdr,
        json={"batch_id": f"CA_1-OLD-{uuid.uuid4().hex[:6]}", "date": "2016-05-01", "sales": [{"sku": "FOODS_2_074", "qty": 1}]},
    )
    assert r_old.status_code == 422

    # 6. Ngày quá xa (> trained_until + 35 ngày) -> 422
    r_far = client.post(
        "/api/ingest/CA_1/daily",
        headers=hdr,
        json={"batch_id": f"CA_1-FAR-{uuid.uuid4().hex[:6]}", "date": "2016-08-15", "sales": [{"sku": "FOODS_2_074", "qty": 1}]},
    )
    assert r_far.status_code == 422


def test_on_order_preserved_on_daily_ingest_and_csv_still_writes_both(migrated_5a):
    """A3: Gửi daily chỉ có on_hand KHÔNG làm mất on_order > 0; nạp CSV vẫn ghi cả on_hand và on_order."""
    admin_hdr = _login_headers("admin@poc.local", "admin123")
    ca_key = client.post("/api/ingest/stores/CA_1/key", headers=admin_hdr).json()["api_key"]

    # Đặt sẵn on_order = 77 cho FOODS_2_074 @ CA_1
    execute_sql(
        """UPDATE inventory_levels il SET on_hand = 20, on_order = 77
           FROM products p, locations l
           WHERE il.product_id = p.id AND il.location_id = l.id
             AND p.sku_code = 'FOODS_2_074' AND l.code = 'CA_1'""",
        {},
    )

    r = client.post(
        "/api/ingest/CA_1/daily",
        headers={"X-Store-Key": ca_key},
        json={
            "batch_id": f"CA_1-KEEP-OO-{uuid.uuid4().hex[:6]}",
            "date": "2016-05-23",
            "inventory": [{"sku": "FOODS_2_074", "on_hand": 18}],
        },
    )
    assert r.status_code == 202, r.text
    row = execute_sql(
        """SELECT il.on_hand, il.on_order FROM inventory_levels il
           JOIN products p ON p.id = il.product_id JOIN locations l ON l.id = il.location_id
           WHERE p.sku_code = 'FOODS_2_074' AND l.code = 'CA_1'""",
        {},
    )[0]
    assert int(row["on_hand"]) == 18
    assert int(row["on_order"]) == 77  # Giữ nguyên!

    # Trang Nạp dữ liệu tồn kho bằng CSV vẫn ghi cả on_hand và on_order như cũ
    csv_bytes = b"item_id,store_id,on_hand,on_order\nFOODS_2_074,CA_1,25,12\n"
    r_csv = client.post(
        "/api/import/inventory",
        headers=admin_hdr,
        files={"file": ("inv.csv", io.BytesIO(csv_bytes), "text/csv")},
    )
    assert r_csv.status_code == 200, r_csv.text
    row2 = execute_sql(
        """SELECT il.on_hand, il.on_order FROM inventory_levels il
           JOIN products p ON p.id = il.product_id JOIN locations l ON l.id = il.location_id
           WHERE p.sku_code = 'FOODS_2_074' AND l.code = 'CA_1'""",
        {},
    )[0]
    assert int(row2["on_hand"]) == 25 and int(row2["on_order"]) == 12


def test_inbound_shipments_approve_adds_on_order_and_receipts_subtract(migrated_5a):
    """A3b: Duyệt phiếu cộng on_order đúng 1 lần; gửi receipts trừ on_order (không âm); nhận quá số đặt -> 422."""
    admin_hdr = _login_headers("admin@poc.local", "admin123")
    mgr_hdr = _login_headers("manager@poc.local", "manager123")
    tx_key = client.post("/api/ingest/stores/TX_1/key", headers=admin_hdr).json()["api_key"]
    hdr = {"X-Store-Key": tx_key}

    sku, store = "FOODS_2_285", "TX_1"
    execute_sql(
        """UPDATE inventory_levels il SET on_hand = 10, on_order = 5
           FROM products p, locations l
           WHERE il.product_id = p.id AND il.location_id = l.id
             AND p.sku_code = %(s)s AND l.code = %(c)s""",
        {"s": sku, "c": store},
    )

    pr_id, pr_code = _create_pending_pr_for_sku(sku, store, qty=40, eta_date="2016-05-25")
    r_app = client.post(f"/api/requests/{pr_id}/approve", headers=mgr_hdr, json={"reason": "Duyệt test 5A A3b"})
    assert r_app.status_code == 200, r_app.text

    # on_order tăng 5 -> 45, inbound_shipments tạo OPEN
    row_after_app = execute_sql(
        """SELECT il.on_order FROM inventory_levels il
           JOIN products p ON p.id = il.product_id JOIN locations l ON l.id = il.location_id
           WHERE p.sku_code = %(s)s AND l.code = %(c)s""",
        {"s": sku, "c": store},
    )[0]
    assert int(row_after_app["on_order"]) == 45
    ship = execute_sql("SELECT qty_ordered, qty_received, status FROM inbound_shipments WHERE pr_id = %(id)s", {"id": pr_id})[0]
    assert int(ship["qty_ordered"]) == 40 and int(ship["qty_received"]) == 0 and ship["status"] == "OPEN"

    # Nhận quá số đặt (41 > 40) -> từ chối cả lô (422), không trừ on_order
    r_over = client.post(
        "/api/ingest/TX_1/daily",
        headers=hdr,
        json={
            "batch_id": f"TX_1-OVER-{uuid.uuid4().hex[:6]}",
            "date": "2016-05-25",
            "inventory": [{"sku": sku, "on_hand": 50}],
            "receipts": [{"pr_code": pr_code, "sku": sku, "qty": 41}],
        },
    )
    assert r_over.status_code == 422
    assert "vượt quá số đặt" in str(r_over.json())

    # Nhận đủ 40 -> 202, on_order giảm 45 -> 5, on_hand = 48, inbound_shipments -> RECEIVED
    r_ok = client.post(
        "/api/ingest/TX_1/daily",
        headers=hdr,
        json={
            "batch_id": f"TX_1-RECV-{uuid.uuid4().hex[:6]}",
            "date": "2016-05-25",
            "inventory": [{"sku": sku, "on_hand": 48}],
            "receipts": [{"pr_code": pr_code, "sku": sku, "qty": 40}],
        },
    )
    assert r_ok.status_code == 202, r_ok.text
    row_after_rec = execute_sql(
        """SELECT il.on_hand, il.on_order FROM inventory_levels il
           JOIN products p ON p.id = il.product_id JOIN locations l ON l.id = il.location_id
           WHERE p.sku_code = %(s)s AND l.code = %(c)s""",
        {"s": sku, "c": store},
    )[0]
    assert int(row_after_rec["on_hand"]) == 48
    assert int(row_after_rec["on_order"]) == 5
    ship2 = execute_sql("SELECT qty_received, status, received_at FROM inbound_shipments WHERE pr_id = %(id)s", {"id": pr_id})[0]
    assert int(ship2["qty_received"]) == 40 and ship2["status"] == "RECEIVED" and ship2["received_at"] is not None

    # Nhận thêm lần nữa trên phiếu đã đủ -> từ chối 422
    r_again = client.post(
        "/api/ingest/TX_1/daily",
        headers=hdr,
        json={
            "batch_id": f"TX_1-RECV2-{uuid.uuid4().hex[:6]}",
            "date": "2016-05-25",
            "receipts": [{"pr_code": pr_code, "sku": sku, "qty": 1}],
        },
    )
    assert r_again.status_code == 422


def test_pipeline_debounce_coalescing_and_rerun_while_running(migrated_5a, monkeypatch):
    """A4: Hai lô trong khoảng chờ -> chỉ 1 lượt; lô đến khi đang chạy -> thêm đúng 1 lượt sau khi xong."""
    monkeypatch.setenv("INGEST_AUTO_FORECAST", "false")
    monkeypatch.setenv("INGEST_AUTO_SCAN_ALERTS", "true")

    execute_sql("DELETE FROM ingest_pipeline_runs", {})

    # 1. Hai lô trong khoảng debounce 0.3s -> chỉ 1 lượt
    scan_calls = []
    coord = IngestPipelineCoordinator(alert_scan_fn=lambda: (scan_calls.append(1) or {"new_alerts": 0, "resolved_alerts": 0}))
    try:
        coord.enqueue(101, 5, debounce_seconds=0.35)
        time.sleep(0.08)
        coord.enqueue(102, 5, debounce_seconds=0.35)
        assert coord.wait_idle(timeout=10.0) is True
        assert len(scan_calls) == 1
        runs = execute_sql("SELECT trigger_batch_ids, status FROM ingest_pipeline_runs ORDER BY id ASC", {})
        assert len(runs) == 1
        assert runs[0]["trigger_batch_ids"] == [101, 102]
        assert runs[0]["status"] == "SUCCEEDED"
    finally:
        coord.shutdown(timeout=5.0)

    # 2. Lô mới đến trong lúc đang chạy -> không hủy lượt đang chạy, xếp thêm đúng 1 lượt
    execute_sql("DELETE FROM ingest_pipeline_runs", {})
    started_evt = threading.Event()
    release_evt = threading.Event()
    run_counter = [0]

    def slow_scan():
        run_counter[0] += 1
        if run_counter[0] == 1:
            started_evt.set()
            release_evt.wait(timeout=5.0)
        return {"new_alerts": 0, "resolved_alerts": 0}

    coord2 = IngestPipelineCoordinator(alert_scan_fn=slow_scan)
    try:
        coord2.enqueue(201, 5, debounce_seconds=0.05)
        assert started_evt.wait(timeout=5.0) is True
        # Gửi 2 lô trong khi lượt 1 đang chạy -> sẽ gộp thành đúng 1 lượt thứ 2
        coord2.enqueue(202, 5, debounce_seconds=0.05)
        coord2.enqueue(203, 5, debounce_seconds=0.05)
        release_evt.set()
        assert coord2.wait_idle(timeout=10.0) is True
        assert run_counter[0] == 2
        runs2 = execute_sql("SELECT trigger_batch_ids, status FROM ingest_pipeline_runs ORDER BY id ASC", {})
        assert len(runs2) == 2
        assert runs2[0]["trigger_batch_ids"] == [201]
        assert runs2[1]["trigger_batch_ids"] == [202, 203]
    finally:
        coord2.shutdown(timeout=5.0)


def test_lagging_store_detection_and_agent_lagging_note(migrated_5a, monkeypatch):
    """A5: Phát hiện cửa hàng chậm dữ liệu (LAGGING) và Agent có ghi chú 'dữ liệu đến ngày X' khi series_state=LAGGING."""
    monkeypatch.setenv("INGEST_STALE_DAYS", "2")
    admin_hdr = _login_headers("admin@poc.local", "admin123")
    client.post("/api/ingest/stores/CA_1/key", headers=admin_hdr)
    client.post("/api/ingest/stores/TX_1/key", headers=admin_hdr)

    execute_sql(
        """
        UPDATE store_connections sc SET last_data_date = '2016-05-25'
        FROM locations l WHERE sc.location_id = l.id AND l.code = 'CA_1';
        UPDATE store_connections sc SET last_data_date = '2016-05-22'
        FROM locations l WHERE sc.location_id = l.id AND l.code = 'TX_1';
        """,
        {},
    )
    lagging = check_stale_stores_once()
    assert [s["store_code"] for s in lagging] == ["TX_1"]
    assert lagging[0]["lag_days"] == 3

    r_st = client.get("/api/ingest/stores", headers=admin_hdr)
    assert r_st.status_code == 200
    by_code = {x["store_code"]: x for x in r_st.json()["items"]}
    assert by_code["CA_1"]["status"] == "ACTIVE" and by_code["CA_1"]["lag_days"] == 0
    assert by_code["TX_1"]["status"] == "LAGGING" and by_code["TX_1"]["lag_days"] == 3

    # Kiểm tra Agent khi chuỗi ở trạng thái LAGGING trong series_state -> có 'dữ liệu đến ngày 20/05/2016'
    execute_sql(
        """
        UPDATE series_state ss
        SET data_status = 'LAGGING', last_sales_date = '2016-05-20', lag_days = 2
        FROM products p, locations l
        WHERE ss.product_id = p.id AND ss.location_id = l.id
          AND p.sku_code = 'FOODS_2_285' AND l.code = 'TX_1'
        """,
        {},
    )
    fc_res = get_forecasts_summary(product_ids=["FOODS_2_285"], location_id="TX_1", horizon_days=7)
    assert fc_res["products"][0]["data_status"] == "LAGGING"
    assert "dữ liệu đến ngày 20/05/2016" in (fc_res["products"][0].get("forecast_method_note") or "")

    rk_res = get_stock_risk("FOODS_2_285", "TX_1")
    assert rk_res["data_status"] == "LAGGING"
    assert "dữ liệu đến ngày 20/05/2016" in (rk_res.get("forecast_method_note") or "")

    slots, _ = build_answer_slots([("get_forecasts_summary", fc_res), ("get_stock_risk", rk_res)])
    assert "du_bao.cach" in slots
    assert "dữ liệu đến ngày 20/05/2016" in slots["du_bao.cach"]["value"]
    fb = build_server_fallback_answer(
        [("get_forecasts_summary", fc_res), ("get_stock_risk", rk_res)],
        created_pr_code=None,
        biz_ctx=get_business_context(),
        user_prompt="Dự báo nhu cầu FOODS_2_285 tại TX_1 tuần sau",
    )
    assert "dữ liệu đến ngày 20/05/2016" in fb


def test_simulator_refuses_production_db_without_flag():
    """A6: Bộ giả lập từ chối chạy trên DB 'procurement' khi thiếu --allow-production."""
    with pytest.raises(RuntimeError, match="procurement"):
        assert_safe_target_db("procurement", "procurement_demo", allow_production=False)
    with pytest.raises(RuntimeError, match="procurement"):
        assert_safe_target_db("procurement_demo", "procurement", allow_production=False)
    # Có cờ --allow-production -> cho phép
    assert_safe_target_db("procurement", "procurement", allow_production=True)

    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT_DIR / "backend" / "scripts" / "simulate_store_push.py"),
            "--dsn",
            "postgresql://app:dummy@localhost:5432/procurement",
            "--days",
            "1",
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 2
    assert "procurement" in (proc.stderr + proc.stdout)
