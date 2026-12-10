"""Bộ test SPM1 (9 test không cần mô hình + test 10 cần Qwen @pytest.mark.llm)."""
from __future__ import annotations

import csv
import hashlib
import io
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

import backend.core.config as config
from backend.agent.answer_slots import (
    build_answer_slots,
    validate_forecast_method_mentioned,
    validate_redundant_prefix_label,
    validate_slot_answer,
)
from backend.agent.orchestrator import build_server_fallback_answer, run_agent
from backend.agent.tools.forecast_summary import get_forecasts_summary
from backend.agent.tools.stock_risk import get_stock_risk
from backend.core.business_date import get_active_forecast_run
from backend.core.database import _clean_dsn, execute_sql
from backend.core.forecaster import check_retrain_readiness
from backend.core.series_state import refresh_series_state
from backend.main import app
from backend.scripts.make_new_product_demo import OUT_DIR as DEMO_DIR, generate_all
from ml.supplement_forecasts import run_supplement_forecasts

client = TestClient(app)


@pytest.fixture(scope="module")
def admin_token() -> str:
    resp = client.post(
        "/api/auth/login",
        data={"username": "admin@poc.local", "password": "admin123"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


@pytest.fixture(scope="module")
def demo_data() -> Path:
    if not (DEMO_DIR / "scenario_A" / "06_sales.csv").exists():
        generate_all(DEMO_DIR)
    return DEMO_DIR


def _read_csv_objects(path: Path) -> List[Dict[str, str]]:
    with open(path, "r", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _import_scenario_via_api(token: str, scenario_dir: Path) -> Dict[str, Any]:
    headers = {"Authorization": f"Bearer {token}"}
    out: Dict[str, Any] = {}

    r_prod = client.post("/api/import/products", headers=headers, json=_read_csv_objects(scenario_dir / "01_products.csv"))
    assert r_prod.status_code == 200, r_prod.text
    out["products"] = r_prod.json()

    r_loc = client.post("/api/import/locations", headers=headers, json=_read_csv_objects(scenario_dir / "02_locations.csv"))
    assert r_loc.status_code == 200, r_loc.text
    out["locations"] = r_loc.json()

    for key, fname in [
        ("suppliers", "03_suppliers.csv"),
        ("quotes", "04_quotes.csv"),
        ("inventory", "05_inventory.csv"),
        ("sales", "06_sales.csv"),
    ]:
        data_bytes = (scenario_dir / fname).read_bytes()
        resp = client.post(
            f"/api/import/{key}",
            headers=headers,
            files={"file": (fname, io.BytesIO(data_bytes), "text/csv")},
        )
        out[key] = {"status_code": resp.status_code, "body": resp.json()}
    return out


def _cleanup_demo_skus() -> None:
    skus = ("FOODS_3_901", "HOBBIES_2_901", "FOODS_3_902", "FOODS_NO_INV_999")
    execute_sql(
        "DELETE FROM purchase_requests WHERE id IN (SELECT DISTINCT prl.request_id FROM purchase_request_lines prl JOIN products p ON p.id = prl.product_id WHERE p.sku_code = ANY(%(skus)s))",
        {"skus": list(skus)},
    )
    execute_sql(
        "DELETE FROM stock_alerts WHERE product_id IN (SELECT id FROM products WHERE sku_code = ANY(%(skus)s))",
        {"skus": list(skus)},
    )
    execute_sql(
        "DELETE FROM demand_forecasts WHERE product_id IN (SELECT id FROM products WHERE sku_code = ANY(%(skus)s))",
        {"skus": list(skus)},
    )
    execute_sql(
        "DELETE FROM demand_history WHERE product_id IN (SELECT id FROM products WHERE sku_code = ANY(%(skus)s))",
        {"skus": list(skus)},
    )
    execute_sql(
        "DELETE FROM supplier_quotes WHERE product_id IN (SELECT id FROM products WHERE sku_code = ANY(%(skus)s))",
        {"skus": list(skus)},
    )
    execute_sql(
        "DELETE FROM inventory_policies WHERE product_id IN (SELECT id FROM products WHERE sku_code = ANY(%(skus)s))",
        {"skus": list(skus)},
    )
    execute_sql(
        "DELETE FROM inventory_levels WHERE product_id IN (SELECT id FROM products WHERE sku_code = ANY(%(skus)s))",
        {"skus": list(skus)},
    )
    execute_sql(
        "DELETE FROM series_state WHERE product_id IN (SELECT id FROM products WHERE sku_code = ANY(%(skus)s))",
        {"skus": list(skus)},
    )
    execute_sql("DELETE FROM products WHERE sku_code = ANY(%(skus)s)", {"skus": list(skus)})
    execute_sql("DELETE FROM locations WHERE code = 'HCM_1'", {})
    execute_sql("DELETE FROM demand_history WHERE sale_date > '2016-05-22'::date", {})
    refresh_series_state()


def _core_forecasts_checksum(run_id: int) -> str:
    rows = execute_sql(
        """
        SELECT df.product_id, df.location_id, df.forecast_date::text AS d,
               df.p10, df.p50, df.p90, df.mean
        FROM demand_forecasts df
        JOIN series_state ss ON ss.product_id = df.product_id AND ss.location_id = df.location_id
        WHERE df.run_id = %(rid)s AND ss.forecast_method = 'LGBM'
        ORDER BY df.product_id, df.location_id, df.forecast_date
        """,
        {"rid": run_id},
    )
    blob = json.dumps(
        [(int(r["product_id"]), int(r["location_id"]), r["d"], float(r["p10"]), float(r["p50"]), float(r["p90"]), float(r["mean"])) for r in rows],
        separators=(",", ":"),
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# 1. Import tồn kho cho SKU mới tạo dòng tồn kho và inventory_policies theo trung vị; rows_inserted = 1
def test_inventory_upsert_creates_row_and_policy(admin_token: str):
    _cleanup_demo_skus()
    headers = {"Authorization": f"Bearer {admin_token}"}
    try:
        r_p = client.post(
            "/api/import/products",
            headers=headers,
            json=[{"sku_code": "FOODS_3_901", "name": "Sản phẩm thử nghiệm A", "category": "FOODS", "unit": "pcs"}],
        )
        assert r_p.status_code == 200, r_p.text

        csv_bytes = b"item_id,store_id,on_hand,on_order\nFOODS_3_901,CA_1,3,0\n"
        r_inv = client.post(
            "/api/import/inventory",
            headers=headers,
            files={"file": ("inv_a.csv", io.BytesIO(csv_bytes), "text/csv")},
        )
        assert r_inv.status_code == 200, r_inv.text
        body = r_inv.json()
        assert body["rows_inserted"] == 1
        assert body["rows_updated"] == 0
        assert len(body["created_policies"]) == 1
        pol = body["created_policies"][0]
        assert pol["sku_code"] == "FOODS_3_901"
        assert pol["store_code"] == "CA_1"
        assert pol["safety_days"] == 7.0
        assert pol["target_cover_days"] == 21.0
        assert pol["max_stock_days"] == 60.0
        assert pol["lead_time_days"] == 3  # trung vị FOODS tại CA_1
        assert pol["default_supplier_id"] is None
        assert "FOODS" in pol["median_source"] and "CA_1" in pol["median_source"]

        inv_db = execute_sql(
            """SELECT il.on_hand, il.on_order, ip.lead_time_days, ip.default_supplier_id
               FROM inventory_levels il
               JOIN inventory_policies ip ON ip.product_id = il.product_id AND ip.location_id = il.location_id
               JOIN products p ON p.id = il.product_id
               JOIN locations l ON l.id = il.location_id
               WHERE p.sku_code = 'FOODS_3_901' AND l.code = 'CA_1'""",
            {},
        )
        assert len(inv_db) == 1
        assert inv_db[0]["on_hand"] == 3
        assert inv_db[0]["lead_time_days"] == 3
        assert inv_db[0]["default_supplier_id"] is None
    finally:
        _cleanup_demo_skus()


# 2. Ngày 2026-11-30 bị từ chối 422, không ghi dòng nào
def test_sales_far_future_rejected(admin_token: str):
    headers = {"Authorization": f"Bearer {admin_token}"}
    cnt_before = execute_sql("SELECT COUNT(*) AS cnt FROM demand_history", {})[0]["cnt"]
    csv_bytes = (
        b"item_id,store_id,date,qty_sold,sell_price\n"
        b"FOODS_2_074,CA_1,2016-05-22,4,2.50\n"
        b"FOODS_2_074,CA_1,2026-11-30,5,2.50\n"
    )
    resp = client.post(
        "/api/import/sales",
        headers=headers,
        files={"file": ("far_future.csv", io.BytesIO(csv_bytes), "text/csv")},
    )
    assert resp.status_code == 422, resp.text
    detail_str = json.dumps(resp.json(), ensure_ascii=False)
    assert "2026-11-30" in detail_str and "35 ngày" in detail_str, detail_str
    cnt_after = execute_sql("SELECT COUNT(*) AS cnt FROM demand_history", {})[0]["cnt"]
    assert cnt_after == cnt_before


# 3. forecast_status: import sales của A -> SUPPLEMENT_SCHEDULED; import 1 ngày 23/05 của 1 chuỗi lõi -> SKIPPED nêu "1/30"
def test_forecast_status_reason(admin_token: str, demo_data: Path):
    _cleanup_demo_skus()
    headers = {"Authorization": f"Bearer {admin_token}"}
    try:
        # Import products của A rồi import sales của A
        r_p = client.post(
            "/api/import/products",
            headers=headers,
            json=_read_csv_objects(demo_data / "scenario_A" / "01_products.csv"),
        )
        assert r_p.status_code == 200
        sales_bytes = (demo_data / "scenario_A" / "06_sales.csv").read_bytes()
        r_s = client.post(
            "/api/import/sales",
            headers=headers,
            files={"file": ("06_sales.csv", io.BytesIO(sales_bytes), "text/csv")},
        )
        assert r_s.status_code == 200, r_s.text
        body_a = r_s.json()
        assert body_a["forecast_status"] == "SUPPLEMENT_SCHEDULED", body_a
        assert body_a["forecast_supplement_count"] >= 1

        # Bây giờ import 1 ngày 23/05 của 1 chuỗi lõi (sau khi A đã có forecast từ background task)
        one_core_csv = b"item_id,store_id,date,qty_sold,sell_price\nFOODS_2_074,CA_1,2016-05-23,5,2.50\n"
        r_one = client.post(
            "/api/import/sales",
            headers=headers,
            files={"file": ("one_core.csv", io.BytesIO(one_core_csv), "text/csv")},
        )
        assert r_one.status_code == 200, r_one.text
        body_one = r_one.json()
        assert body_one["forecast_status"] == "SKIPPED", body_one
        assert "1/30" in str(body_one.get("forecast_reason") or ""), body_one
        assert any("1/30" in str(w.get("message_vi") or "") for w in (body_one.get("warnings") or [])), body_one
    finally:
        _cleanup_demo_skus()


# 4. A -> LGBM_SUPPLEMENT, B -> FALLBACK_MEAN7, D -> FALLBACK_MEAN7 / LAGGING; mỗi chuỗi đúng 28 ngày
def test_supplement_lgbm_vs_fallback(admin_token: str, demo_data: Path):
    _cleanup_demo_skus()
    try:
        _import_scenario_via_api(admin_token, demo_data / "scenario_A")
        _import_scenario_via_api(admin_token, demo_data / "scenario_B")
        _import_scenario_via_api(admin_token, demo_data / "scenario_D")

        # Chạy supplement tường minh (idempotent)
        run_supplement_forecasts(dsn=_clean_dsn(config.get_database_url()))

        active = get_active_forecast_run()
        assert active is not None
        rid = int(active["id"])

        states = execute_sql(
            """SELECT p.sku_code, l.code AS store_code, ss.forecast_method, ss.data_status,
                      ss.lag_days, ss.forecast_run_id,
                      (SELECT COUNT(*) FROM demand_forecasts df
                       WHERE df.run_id = %(rid)s AND df.product_id = ss.product_id AND df.location_id = ss.location_id) AS fc_cnt
               FROM series_state ss
               JOIN products p ON p.id = ss.product_id
               JOIN locations l ON l.id = ss.location_id
               WHERE p.sku_code IN ('FOODS_3_901', 'HOBBIES_2_901', 'FOODS_3_902')""",
            {"rid": rid},
        )
        by_sku = {r["sku_code"]: r for r in states}
        assert by_sku["FOODS_3_901"]["forecast_method"] == "LGBM_SUPPLEMENT", by_sku
        assert by_sku["FOODS_3_901"]["data_status"] == "FRESH"
        assert by_sku["FOODS_3_901"]["fc_cnt"] == 28

        assert by_sku["HOBBIES_2_901"]["forecast_method"] == "FALLBACK_MEAN7", by_sku
        assert by_sku["HOBBIES_2_901"]["data_status"] == "FRESH"
        assert by_sku["HOBBIES_2_901"]["fc_cnt"] == 28

        assert by_sku["FOODS_3_902"]["forecast_method"] == "FALLBACK_MEAN7", by_sku
        assert by_sku["FOODS_3_902"]["data_status"] == "LAGGING"
        assert by_sku["FOODS_3_902"]["lag_days"] == 7
        assert by_sku["FOODS_3_902"]["fc_cnt"] == 28
    finally:
        _cleanup_demo_skus()


# 5. 30 chuỗi M5 có demand_forecasts giống hệt trước khi bổ sung (checksum không đổi)
def test_core_series_untouched(admin_token: str, demo_data: Path):
    _cleanup_demo_skus()
    active = get_active_forecast_run()
    assert active is not None
    rid = int(active["id"])
    checksum_before = _core_forecasts_checksum(rid)
    try:
        _import_scenario_via_api(admin_token, demo_data / "scenario_A")
        _import_scenario_via_api(admin_token, demo_data / "scenario_B")
        _import_scenario_via_api(admin_token, demo_data / "scenario_D")
        run_supplement_forecasts(dsn=_clean_dsn(config.get_database_url()))

        checksum_after = _core_forecasts_checksum(rid)
        assert checksum_after == checksum_before
    finally:
        _cleanup_demo_skus()


# 6. Có A, B trong bảng tồn kho, nhưng ngày 23–29/05 đủ 30 chuỗi lõi thì sẵn sàng; thiếu 1 chuỗi lõi thì không
def test_readiness_core_only(admin_token: str, demo_data: Path):
    _cleanup_demo_skus()
    try:
        _import_scenario_via_api(admin_token, demo_data / "scenario_A")
        _import_scenario_via_api(admin_token, demo_data / "scenario_B")

        # Chèn đủ 30 chuỗi lõi cho 2016-05-23..2016-05-29 (không chèn cho A, B)
        e_rows = _read_csv_objects(demo_data / "scenario_E" / "A01_hop_le_23-29_05_2016.csv")
        prod_map = {r["sku_code"]: int(r["id"]) for r in execute_sql("SELECT id, sku_code FROM products", {})}
        loc_map = {r["code"]: int(r["id"]) for r in execute_sql("SELECT id, code FROM locations", {})}
        for r in e_rows:
            execute_sql(
                """INSERT INTO demand_history (product_id, location_id, sale_date, qty_sold, sell_price)
                   VALUES (%(p)s, %(l)s, %(d)s::date, %(q)s, %(pr)s)
                   ON CONFLICT (product_id, location_id, sale_date) DO UPDATE SET qty_sold = EXCLUDED.qty_sold""",
                {
                    "p": prod_map[r["item_id"]],
                    "l": loc_map[r["store_id"]],
                    "d": r["date"],
                    "q": int(r["qty_sold"]),
                    "pr": float(r["sell_price"]),
                },
            )

        ready_full, reason_full = check_retrain_readiness("2016-05-29")
        assert ready_full is True, reason_full
        assert reason_full is None

        # Xóa 1 chuỗi lõi ngày 2016-05-29 -> không sẵn sàng
        execute_sql(
            """DELETE FROM demand_history
               WHERE product_id = %(p)s AND location_id = %(l)s AND sale_date = '2016-05-29'::date""",
            {"p": prod_map["FOODS_2_074"], "l": loc_map["CA_1"]},
        )
        ready_miss, reason_miss = check_retrain_readiness("2016-05-29")
        assert ready_miss is False
        assert "29/30" in (reason_miss or ""), reason_miss
    finally:
        _cleanup_demo_skus()


# 7. get_stock_risk cho chuỗi chưa có tồn kho trả NO_INVENTORY, không có risk_level
def test_no_inventory_not_zero(admin_token: str):
    _cleanup_demo_skus()
    headers = {"Authorization": f"Bearer {admin_token}"}
    try:
        client.post(
            "/api/import/products",
            headers=headers,
            json=[{"sku_code": "FOODS_NO_INV_999", "name": "SKU chưa có tồn", "category": "FOODS", "unit": "pcs"}],
        )
        pid = execute_sql("SELECT id FROM products WHERE sku_code = 'FOODS_NO_INV_999'", {})[0]["id"]
        lid = execute_sql("SELECT id FROM locations WHERE code = 'CA_1'", {})[0]["id"]
        execute_sql(
            """INSERT INTO demand_history (product_id, location_id, sale_date, qty_sold, sell_price)
               VALUES (%(p)s, %(l)s, '2016-05-22'::date, 5, 2.0)""",
            {"p": pid, "l": lid},
        )
        run_supplement_forecasts(dsn=_clean_dsn(config.get_database_url()))

        rk = get_stock_risk("FOODS_NO_INV_999", "CA_1")
        assert rk.get("error") == "NO_INVENTORY", rk
        assert "risk_level" not in rk
        assert "FOODS_NO_INV_999" in rk.get("message", "") and "CA_1" in rk.get("message", "")
    finally:
        _cleanup_demo_skus()


# 8. Câu trả lời có số dự báo của B mà thiếu {du_bao.cach} thì vi phạm FORECAST_METHOD_NOT_MENTIONED (kèm kiểm tra S7b)
def test_forecast_method_slot_required(admin_token: str, demo_data: Path):
    _cleanup_demo_skus()
    try:
        _import_scenario_via_api(admin_token, demo_data / "scenario_B")
        run_supplement_forecasts(dsn=_clean_dsn(config.get_database_url()))

        fc_b = get_forecasts_summary(["HOBBIES_2_901"], "HCM_1", horizon_days=7)
        assert "error" not in fc_b, fc_b
        slots, _ = build_answer_slots([("get_forecasts_summary", fc_b)])
        assert "du_bao.cach" in slots, slots
        assert "trung bình 7 ngày" in slots["du_bao.cach"]["value"].lower()

        raw_missing = "Dự báo nhu cầu cho HOBBIES_2_901 tại HCM_1 là {du_bao_7.tb}, khoảng {du_bao_7.khoang}."
        errs_miss = validate_forecast_method_mentioned(raw_missing, raw_missing, slots=slots, is_slot_mode=True)
        assert any("FORECAST_METHOD_NOT_MENTIONED" in e for e in errs_miss), errs_miss

        raw_ok = "Dự báo nhu cầu cho HOBBIES_2_901 tại HCM_1 là {du_bao_7.tb}, khoảng {du_bao_7.khoang}. Cách dự báo: {du_bao.cach}."
        errs_ok = validate_slot_answer(
            raw_ok,
            slots,
            user_prompt="Tuần sau HOBBIES_2_901 ở HCM_1 bán bao nhiêu?",
        )
        assert errs_ok == [], errs_ok

        # Phần 0.2: {du_bao.cach} trong ngoặc hoặc lặp từ liền nhau bị chặn METHOD_SLOT_PLACEMENT
        raw_paren = "Dự báo nhu cầu cho HOBBIES_2_901 tại HCM_1 là {du_bao_7.tb}, khoảng {du_bao_7.khoang} ({du_bao.cach})."
        errs_paren = validate_slot_answer(
            raw_paren,
            slots,
            user_prompt="Tuần sau HOBBIES_2_901 ở HCM_1 bán bao nhiêu?",
        )
        assert any("METHOD_SLOT_PLACEMENT" in e for e in errs_paren), errs_paren

        raw_dup = "Dự báo nhu cầu cho HOBBIES_2_901 tại HCM_1 là {du_bao_7.tb}, với khoảng ngày dự báo {du_bao.cach}."
        errs_dup = validate_slot_answer(
            raw_dup,
            slots,
            user_prompt="Tuần sau HOBBIES_2_901 ở HCM_1 bán bao nhiêu?",
        )
        assert any("METHOD_SLOT_PLACEMENT" in e for e in errs_dup), errs_dup

        # Kiểm tra S7b.2: nhãn đầu câu "Dự báo tuần: Dự báo nhu cầu..." phải bị chặn
        lbl_errs = validate_redundant_prefix_label("Dự báo tuần: Dự báo nhu cầu cho FOODS_3_795 tại CA_1 là 22,9 đv.")
        assert any("REDUNDANT_PREFIX_LABEL" in e for e in lbl_errs), lbl_errs

        # Kiểm tra S7b.1: câu hỏi K2 không hỏi dự báo -> mẫu server không thêm câu dự báo mở đầu
        rk_795 = get_stock_risk("FOODS_3_795", "CA_1")
        fc_795 = get_forecasts_summary(["FOODS_3_795"], "CA_1", horizon_days=28)
        fb_k2 = build_server_fallback_answer(
            [("get_forecasts_summary", fc_795), ("get_stock_risk", rk_795)],
            user_prompt="Vì sao không chọn NCC giao nhanh cho FOODS_3_795 ở CA_1?",
        )
        assert not fb_k2.startswith("Dự báo"), fb_k2
    finally:
        _cleanup_demo_skus()


# 9. Import lại SUP_FOOD_BAL với lead_time_days = 5 thì có cảnh báo "7 → 5"; khôi phục sau test
def test_supplier_overwrite_warning(admin_token: str):
    headers = {"Authorization": f"Bearer {admin_token}"}
    orig = execute_sql(
        "SELECT code, name, category, lead_time_days, moq, payment_terms_days FROM suppliers WHERE code = 'SUP_FOOD_BAL'",
        {},
    )[0]
    assert int(orig["lead_time_days"]) == 7
    try:
        csv_bytes = (
            "supplier_code,name,lead_time_days,moq,category,payment_terms_days\n"
            f"SUP_FOOD_BAL,{orig['name']},5,{orig['moq']},{orig['category']},{orig['payment_terms_days']}\n"
        ).encode("utf-8")
        resp = client.post(
            "/api/import/suppliers",
            headers=headers,
            files={"file": ("sup_overwrite.csv", io.BytesIO(csv_bytes), "text/csv")},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        warns = [w for w in (body.get("warnings") or []) if w.get("code") == "SUPPLIER_OVERWRITE"]
        assert len(warns) == 1, body
        assert "7 → 5" in warns[0]["message_vi"], warns
    finally:
        execute_sql(
            """UPDATE suppliers
               SET name = %(name)s, category = %(cat)s, lead_time_days = %(lt)s,
                   moq = %(moq)s, payment_terms_days = %(pt)s
               WHERE code = 'SUP_FOOD_BAL'""",
            {
                "name": orig["name"],
                "cat": orig["category"],
                "lt": orig["lead_time_days"],
                "moq": orig["moq"],
                "pt": orig["payment_terms_days"],
            },
        )


# 10. Luồng LLM với Qwen cho kịch bản A và kịch bản B (3 lần mỗi câu)
@pytest.mark.llm
def test_llm_new_product_flow(admin_token: str, demo_data: Path):
    _cleanup_demo_skus()
    try:
        _import_scenario_via_api(admin_token, demo_data / "scenario_A")
        _import_scenario_via_api(admin_token, demo_data / "scenario_B")
        run_supplement_forecasts(dsn=_clean_dsn(config.get_database_url()))

        fc_b_7 = get_forecasts_summary(["HOBBIES_2_901"], "HCM_1", horizon_days=7)
        exp_b_mean = fc_b_7["products"][0]["total_mean_display"]

        purchaser_id = int(
            execute_sql("SELECT id FROM users WHERE role = 'PURCHASER' ORDER BY id ASC LIMIT 1", {})[0]["id"]
        )

        # Kịch bản A: 3 lần lập phiếu
        for attempt in range(3):
            res_a = run_agent(
                prompt="Kiểm tra FOODS_3_901 ở CA_1, nếu thiếu hàng thì lập phiếu đề xuất",
                user_id=purchaser_id,
                user_role="PURCHASER",
            )
            assert res_a.get("status") == "SUCCEEDED", f"A attempt {attempt+1}: {res_a}"
            pr_code = res_a.get("purchase_request_code")
            assert pr_code, f"A attempt {attempt+1} không lập được phiếu: {res_a}"
            assert not (res_a.get("final_answer_unverified_numbers") or []), f"A attempt {attempt+1} số chưa đối chiếu: {res_a}"
            execute_sql("DELETE FROM purchase_requests WHERE code = %(c)s", {"c": pr_code})

        # Kịch bản B: 3 lần hỏi dự báo tuần sau -> khớp DB và nêu cách dự báo
        for attempt in range(3):
            res_b = run_agent(
                prompt="Tuần sau HOBBIES_2_901 ở HCM_1 bán bao nhiêu?",
                user_id=purchaser_id,
                user_role="PURCHASER",
            )
            ans_b = str(res_b.get("final_answer") or "")
            assert res_b.get("status") == "SUCCEEDED", f"B attempt {attempt+1}: {res_b}"
            assert exp_b_mean in ans_b, f"B attempt {attempt+1} thiếu {exp_b_mean}: {ans_b}"
            assert "trung bình 7 ngày" in ans_b.lower(), f"B attempt {attempt+1} thiếu cách dự báo: {ans_b}"
            assert not (res_b.get("final_answer_unverified_numbers") or []), f"B attempt {attempt+1} số chưa đối chiếu: {res_b}"
    finally:
        _cleanup_demo_skus()
