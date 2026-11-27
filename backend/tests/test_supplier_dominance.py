"""Tests xử lý nhà cung cấp mặc định bị lấn át và đồng bộ cảnh báo – phiếu (A9: #1–#4)."""
import datetime as dt

from fastapi.testclient import TestClient

from backend.agent.tools.purchase_request import compute_order_plan, load_order_plan_inputs
from backend.agent.tools.stock_risk import classify_stock_risk, get_stock_risk
from backend.agent.tools.supplier_options import evaluate_supplier_options
from backend.core.database import execute_sql, get_db, text
from backend.core.lead_time import (
    check_policy_consistency,
    replace_dominated_default_suppliers,
)
from backend.main import app

client = TestClient(app)


def _mgr_headers() -> dict[str, str]:
    r = client.post("/api/auth/login", data={"username": "manager@poc.local", "password": "manager123"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_dominated_default_replaced():
    """#1: Dựng 3 báo giá như FOODS_3_706 (NCC mặc định chậm hơn & đắt hơn) -> đổi sang bên giao nhanh, có dòng log."""
    row = execute_sql(
        """SELECT ip.product_id, ip.location_id, ip.default_supplier_id, ip.lead_time_days
           FROM inventory_policies ip
           JOIN products p ON p.id = ip.product_id
           JOIN locations l ON l.id = ip.location_id
           WHERE p.sku_code = 'FOODS_3_706' AND l.code = 'TX_1'"""
    )[0]
    pid, lid = int(row["product_id"]), int(row["location_id"])
    orig_sup, orig_lt = int(row["default_supplier_id"]), int(row["lead_time_days"])

    cheap_id = execute_sql("SELECT id FROM suppliers WHERE code = 'SUP_FOOD_CHEAP'")[0]["id"]
    fast_id = execute_sql("SELECT id FROM suppliers WHERE code = 'SUP_FOOD_FAST'")[0]["id"]

    try:
        # Đặt lại FOODS_3_706 về trạng thái bị lấn át (SUP_FOOD_CHEAP, 14 ngày)
        with get_db() as session:
            session.execute(
                text(
                    "UPDATE inventory_policies SET default_supplier_id = %(sid)s, lead_time_days = 14 "
                    "WHERE product_id = %(p)s AND location_id = %(l)s"
                ),
                {"sid": cheap_id, "p": pid, "l": lid},
            )

        issues_before = check_policy_consistency("2016-05-22")
        assert any(
            i["sku_code"] == "FOODS_3_706" and i["issue"] == "DEFAULT_SUPPLIER_DOMINATED"
            for i in issues_before
        )

        before_log_id = execute_sql("SELECT COALESCE(MAX(id), 0) AS mid FROM inventory_policy_changes")[0]["mid"]
        res = replace_dominated_default_suppliers("2016-05-22")

        assert res["replaced_skus"] >= 1
        pol_after = execute_sql(
            "SELECT default_supplier_id, lead_time_days FROM inventory_policies WHERE product_id = %(p)s AND location_id = %(l)s",
            {"p": pid, "l": lid},
        )[0]
        assert int(pol_after["default_supplier_id"]) == int(fast_id)
        assert int(pol_after["lead_time_days"]) == 3

        new_logs = execute_sql(
            "SELECT * FROM inventory_policy_changes WHERE id > %(mid)s AND product_id = %(p)s AND location_id = %(l)s",
            {"mid": before_log_id, "p": pid, "l": lid},
        )
        by_field = {lg["field"]: lg for lg in new_logs}
        assert "default_supplier_id" in by_field
        assert by_field["default_supplier_id"]["old_value"] == str(cheap_id)
        assert by_field["default_supplier_id"]["new_value"] == str(fast_id)
        assert "bị lấn át" in by_field["default_supplier_id"]["reason"]
        assert "lead_time_days" in by_field
        assert by_field["lead_time_days"]["old_value"] == "14"
        assert by_field["lead_time_days"]["new_value"] == "3"
    finally:
        with get_db() as session:
            session.execute(
                text(
                    "UPDATE inventory_policies SET default_supplier_id = %(sid)s, lead_time_days = %(lt)s "
                    "WHERE product_id = %(p)s AND location_id = %(l)s"
                ),
                {"sid": orig_sup, "lt": orig_lt, "p": pid, "l": lid},
            )


def test_not_dominated_kept():
    """#2: NCC mặc định đắt hơn nhưng giao nhanh hơn (FOODS_3_795: SUP_FOOD_FAST 1,95 USD / 3 ngày vs BAL 1,63 USD / 7 ngày) -> giữ nguyên."""
    row_before = execute_sql(
        """SELECT ip.default_supplier_id, ip.lead_time_days, s.code AS sup_code
           FROM inventory_policies ip
           JOIN products p ON p.id = ip.product_id
           JOIN locations l ON l.id = ip.location_id
           JOIN suppliers s ON s.id = ip.default_supplier_id
           WHERE p.sku_code = 'FOODS_3_795' AND l.code = 'CA_1'"""
    )[0]
    assert row_before["sup_code"] == "SUP_FOOD_FAST"
    assert int(row_before["lead_time_days"]) == 3

    res = replace_dominated_default_suppliers("2016-05-22")
    sku_row = next(r for r in res["rows"] if r["sku_code"] == "FOODS_3_795" and r["store_code"] == "CA_1")
    assert sku_row["dominated"] is False
    assert sku_row["new_supplier_code"] == "SUP_FOOD_FAST"
    assert sku_row["new_lead_time_days"] == 3


def test_dominance_migration_idempotent():
    """#3: Chạy migration thay NCC mặc định bị lấn át lần 2 không đổi gì và không thêm dòng log."""
    replace_dominated_default_suppliers("2016-05-22")
    cnt_before = execute_sql("SELECT COUNT(*) AS cnt FROM inventory_policy_changes")[0]["cnt"]

    res2 = replace_dominated_default_suppliers("2016-05-22")
    cnt_after = execute_sql("SELECT COUNT(*) AS cnt FROM inventory_policy_changes")[0]["cnt"]

    assert res2["changes_count"] == 0
    assert res2["replaced_skus"] == 0
    assert cnt_after == cnt_before
    assert check_policy_consistency("2016-05-22") == []


def test_alert_matches_pr_after_sync():
    """#4: Sau đồng bộ và quét lại cảnh báo, không cảnh báo Cao/Trung bình (qty > 0) nào bị bước kiểm tra lại rủi ro (recheck=NONE) chặn."""
    replace_dominated_default_suppliers("2016-05-22")
    scan_r = client.post("/api/alerts/scan", headers=_mgr_headers())
    assert scan_r.status_code == 200, scan_r.text

    alerts = execute_sql(
        """SELECT sa.product_id, sa.location_id, sa.severity, sa.details,
                  p.sku_code, l.code AS store_code
           FROM stock_alerts sa
           JOIN products p ON p.id = sa.product_id
           JOIN locations l ON l.id = sa.location_id
           WHERE sa.status = 'OPEN' AND sa.severity IN ('HIGH', 'MEDIUM')"""
    )
    biz = dt.date(2016, 5, 22)
    checked = 0
    for a in alerts:
        det = a["details"] or {}
        if int(det.get("recommended_qty") or 0) <= 0:
            continue
        checked += 1
        pid, lid = int(a["product_id"]), int(a["location_id"])
        ctx = {"business_date": "2016-05-22", "risk_targets": {}, "evaluations": {}}
        rk = get_stock_risk(pid, lid, context=ctx)
        ev = evaluate_supplier_options(pid, lid, context=ctx)
        rec_opt = ev["options"][ev["recommended_option"]]
        inputs = load_order_plan_inputs(pid, lid, biz)
        rec_plan = compute_order_plan(
            daily_demand=inputs["daily_demand"],
            lead_time_days=int(rec_opt["lead_time_days"]),
            safety_days=inputs["safety_days"],
            target_cover_days=inputs["target_cover_days"],
            net_inventory=inputs["net_inventory"],
            interval_calibration=inputs["interval_calibration"],
            use_mean=inputs["use_mean"],
        )
        avg_d = max(sum(inputs["daily_demand"]) / len(inputs["daily_demand"]), 0.05)
        doc = round(inputs["on_hand"] / avg_d, 1)
        recheck_lvl, _ = classify_stock_risk(
            net_inventory=inputs["net_inventory"],
            on_hand=inputs["on_hand"],
            reorder_point=round(float(rec_plan["reorder_point"]), 1),
            days_of_cover=doc,
            safety_days=inputs["safety_days"],
            avg_demand=avg_d,
            max_stock_days=inputs.get("max_stock_days", 60.0),
        )
        assert recheck_lvl != "NONE", f"{a['sku_code']}@{a['store_code']} bị bước kiểm tra lại chặn (recheck=NONE)"

    assert checked >= 2
    # Kiểm tra FOODS_3_795 @ CA_1 giữ nguyên sau đồng bộ
    rk795 = get_stock_risk("FOODS_3_795", "CA_1", context={"business_date": "2016-05-22"})
    assert rk795["lead_time_days"] == 3
    assert rk795["reorder_point"] == 13.0
    assert rk795["risk_level"] == "HIGH"
    assert rk795["recommended_qty"] == 103
