"""Tests đồng bộ thời gian giao hàng, kiểm tra nhất quán và kiểm tra lại rủi ro trước khi lập phiếu (A7.1–A7.7)."""

import datetime as dt
import pytest
from fastapi.testclient import TestClient

from backend.agent.tools.purchase_request import (
    compute_order_plan,
    create_purchase_request,
    load_order_plan_inputs,
)
from backend.agent.tools.stock_risk import get_stock_risk
from backend.agent.tools.supplier_options import evaluate_supplier_options
from backend.core.database import execute_sql, get_db, text
from backend.core.lead_time import (
    check_policy_consistency,
    resolve_lead_time,
    resolve_order_option,
    sync_policy_lead_times,
)
from backend.main import app

client = TestClient(app)


def _login_headers(email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/login", data={"username": email, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_policy_consistent_after_sync():
    """A7.1: Sau migration, check_policy_consistency('2016-05-22') trả danh sách rỗng (mọi 30 SKU đều có báo giá hiệu lực)."""
    sync_res = sync_policy_lead_times("2016-05-22")
    assert sync_res["no_valid_quotes"] == []

    issues = check_policy_consistency("2016-05-22")
    assert issues == [], f"Còn lệch chính sách sau đồng bộ: {issues}"

    # Kiểm tra endpoint chỉ đọc GET /api/system/policy-consistency (ADMIN & MANAGER)
    for email, pwd in (("admin@poc.local", "admin123"), ("manager@poc.local", "manager123")):
        r = client.get("/api/system/policy-consistency", headers=_login_headers(email, pwd))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["consistent"] is True
        assert body["inconsistent_count"] == 0
        assert body["issues"] == []


def test_migration_idempotent():
    """A7.2: Chạy migration lần 2 không thay đổi gì và không thêm dòng log vào inventory_policy_changes."""
    sync_policy_lead_times("2016-05-22")
    cnt_before = execute_sql("SELECT COUNT(*) AS cnt FROM inventory_policy_changes")[0]["cnt"]

    res_second = sync_policy_lead_times("2016-05-22")
    cnt_after = execute_sql("SELECT COUNT(*) AS cnt FROM inventory_policy_changes")[0]["cnt"]

    assert res_second["changes_count"] == 0
    assert res_second["changes"] == []
    assert cnt_after == cnt_before


def test_policy_changes_logged():
    """A7.3: Mỗi giá trị bị đổi có đúng 1 dòng log trong inventory_policy_changes với old_value và new_value đúng."""
    sync_policy_lead_times("2016-05-22")

    row = execute_sql(
        """SELECT ip.product_id, ip.location_id, ip.lead_time_days, ip.default_supplier_id, p.category
           FROM inventory_policies ip
           JOIN products p ON p.id = ip.product_id
           WHERE p.sku_code = 'FOODS_3_706'
           LIMIT 1"""
    )[0]
    pid, lid = int(row["product_id"]), int(row["location_id"])
    orig_lt = int(row["lead_time_days"])
    orig_sup = int(row["default_supplier_id"])

    # Trường hợp 2: làm lệch lead_time_days thành 99
    with get_db() as session:
        session.execute(
            text("UPDATE inventory_policies SET lead_time_days = 99 WHERE product_id = %(p)s AND location_id = %(l)s"),
            {"p": pid, "l": lid},
        )

    before_id = execute_sql("SELECT COALESCE(MAX(id), 0) AS mid FROM inventory_policy_changes")[0]["mid"]
    res_case2 = sync_policy_lead_times("2016-05-22")
    assert res_case2["changes_count"] == 1
    new_logs = execute_sql(
        "SELECT * FROM inventory_policy_changes WHERE id > %(mid)s ORDER BY id",
        {"mid": before_id},
    )
    assert len(new_logs) == 1
    assert new_logs[0]["product_id"] == pid
    assert new_logs[0]["location_id"] == lid
    assert new_logs[0]["field"] == "lead_time_days"
    assert new_logs[0]["old_value"] == "99"
    assert new_logs[0]["new_value"] == str(orig_lt)

    # Trường hợp 3: gán default_supplier_id sang NCC nhóm hàng khác (không có báo giá hiệu lực cho FOODS_3_706)
    other_sup = execute_sql(
        "SELECT id FROM suppliers WHERE category <> %(cat)s ORDER BY id LIMIT 1",
        {"cat": row["category"]},
    )[0]["id"]
    with get_db() as session:
        session.execute(
            text(
                "UPDATE inventory_policies SET default_supplier_id = %(sid)s, lead_time_days = 99 "
                "WHERE product_id = %(p)s AND location_id = %(l)s"
            ),
            {"sid": int(other_sup), "p": pid, "l": lid},
        )
    before_id2 = execute_sql("SELECT COALESCE(MAX(id), 0) AS mid FROM inventory_policy_changes")[0]["mid"]
    res_case3 = sync_policy_lead_times("2016-05-22")
    logs_case3 = execute_sql(
        "SELECT * FROM inventory_policy_changes WHERE id > %(mid)s ORDER BY id",
        {"mid": before_id2},
    )
    assert res_case3["changes_count"] == 2
    by_field = {lg["field"]: lg for lg in logs_case3}
    assert set(by_field.keys()) == {"default_supplier_id", "lead_time_days"}
    assert by_field["default_supplier_id"]["old_value"] == str(other_sup)
    assert by_field["lead_time_days"]["old_value"] == "99"

    # Khôi phục lại dữ liệu ban đầu trong DB test
    with get_db() as session:
        session.execute(
            text(
                "UPDATE inventory_policies SET default_supplier_id = %(sid)s, lead_time_days = %(lt)s "
                "WHERE product_id = %(p)s AND location_id = %(l)s"
            ),
            {"sid": orig_sup, "lt": orig_lt, "p": pid, "l": lid},
        )


def test_resolve_lead_time_single_source():
    """A7.4 (cập nhật báo cáo 12): stock_risk và alert scan dùng cùng lead_time từ resolve_order_option(); resolve_lead_time & compute_order_plan(default) dùng cùng NCC mặc định."""
    sync_policy_lead_times("2016-05-22")
    headers = _login_headers("manager@poc.local", "manager123")
    scan_resp = client.post("/api/alerts/scan", headers=headers)
    assert scan_resp.status_code == 200, scan_resp.text

    alerts_rows = execute_sql(
        "SELECT product_id, location_id, details FROM stock_alerts WHERE status = 'OPEN'"
    )
    alerts_map = {(int(r["product_id"]), int(r["location_id"])): r["details"] for r in alerts_rows}

    pairs = execute_sql("SELECT product_id, location_id FROM inventory_policies ORDER BY product_id, location_id")
    assert len(pairs) >= 30

    biz_date = dt.date(2016, 5, 22)
    for pair in pairs:
        pid, lid = int(pair["product_id"]), int(pair["location_id"])
        lt_src = resolve_lead_time(pid, lid, biz_date)
        opt = resolve_order_option(pid, lid, biz_date)
        risk = get_stock_risk(pid, lid, context={"business_date": "2016-05-22"})
        inputs = load_order_plan_inputs(pid, lid, biz_date)
        plan = compute_order_plan(
            daily_demand=inputs["daily_demand"],
            safety_days=inputs["safety_days"],
            target_cover_days=inputs["target_cover_days"],
            net_inventory=inputs["net_inventory"],
            interval_calibration=inputs["interval_calibration"],
            use_mean=inputs["use_mean"],
            product_id=pid,
            location_id=lid,
            business_date=biz_date,
        )

        expected_pol_lt = int(lt_src["lead_time_days"])
        expected_rec_lt = int(opt["lead_time_days"])
        assert lt_src["source"] == "DEFAULT_SUPPLIER_QUOTE"
        assert plan["lead_days"] == expected_pol_lt
        assert plan["lead_time_source"]["lead_time_days"] == expected_pol_lt

        assert risk["lead_time_days"] == expected_rec_lt
        assert risk["lead_time_source"]["source"] == "RECOMMENDED_OPTION"
        assert risk["lead_time_source"]["lead_time_days"] == expected_rec_lt
        assert risk["lead_time_source"]["quote_id"] == opt["quote_id"]

        if (pid, lid) in alerts_map:
            det = alerts_map[(pid, lid)]
            assert det["lead_time_days"] == expected_rec_lt
            assert det["lead_time_source"]["source"] == "RECOMMENDED_OPTION"
            assert det["lead_time_source"]["lead_time_days"] == expected_rec_lt
            assert det["lead_time_source"]["quote_id"] == opt["quote_id"]


def test_recheck_blocks_unneeded_pr(caplog):
    """A7.5 (cập nhật A2.3): Lưới an toàn risk_recheck vẫn chặn khi cảnh báo cũ (MEDIUM) lệch với mức tính lại theo PA khuyến nghị (NONE) và ghi log ERROR."""
    sync_policy_lead_times("2016-05-22")
    pr_before = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]
    mgr_id = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local'")[0]["id"]

    pol = execute_sql(
        """SELECT ip.product_id, ip.location_id
           FROM inventory_policies ip
           JOIN products p ON p.id = ip.product_id
           JOIN locations l ON l.id = ip.location_id
           WHERE p.sku_code = 'FOODS_3_706' AND l.code = 'TX_1'"""
    )[0]
    pid, lid = int(pol["product_id"]), int(pol["location_id"])

    # Giả lập risk_targets có cảnh báo cũ MEDIUM (như khi tồn/chính sách vừa thay đổi giữa bước cảnh báo và lập phiếu)
    ctx: dict = {
        "actor_id": mgr_id,
        "actor_role": "MANAGER",
        "business_date": "2016-05-22",
        "risk_targets": {
            (pid, lid): {
                "product_id": pid,
                "location_id": lid,
                "sku_code": "FOODS_3_706",
                "store_code": "TX_1",
                "risk_level": "MEDIUM",
                "recommended_qty": 52,
                "forecast_run_id": 16,
            }
        },
        "evaluations": {},
        "limitations_and_skipped_checks": {},
    }
    ev = evaluate_supplier_options("FOODS_3_706", "TX_1", context=ctx)
    assert "error" not in ev
    rec_opt = ev["recommended_option"]
    assert ev["options"][rec_opt]["lead_time_days"] == 3

    with caplog.at_level("ERROR", logger="procurement_backend"):
        pr_res = create_purchase_request(
            product_id="FOODS_3_706",
            location_id="TX_1",
            recommended_option=rec_opt,
            summary="Kiểm tra lưới an toàn risk_recheck FOODS_3_706",
            context=ctx,
        )
    pr_after = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]

    assert "code" not in pr_res
    assert pr_res["error"] == "PR_SKIPPED_RISK_RECHECK"
    assert pr_res.get("purchase_request_skipped_reason")
    assert "Chưa cần đặt" in pr_res["purchase_request_skipped_reason"]
    assert "66" in pr_res["purchase_request_skipped_reason"]
    assert pr_res["risk_recheck"]["alert_level"] == "MEDIUM"
    assert pr_res["risk_recheck"]["recheck_level"] == "NONE"
    assert pr_res["risk_recheck"]["lead_time_days"] == 3
    assert pr_after == pr_before
    assert any("risk_recheck lệch mức" in rec.message for rec in caplog.records)


def test_recheck_keeps_needed_pr():
    """A7.6: FOODS_3_795 @ CA_1 vẫn lập phiếu được với số lượng 103 đv và lưu risk_recheck vào order_plan."""
    sync_policy_lead_times("2016-05-22")
    pr_before = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]
    mgr_id = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local'")[0]["id"]

    ctx: dict = {
        "actor_id": mgr_id,
        "actor_role": "MANAGER",
        "business_date": "2016-05-22",
        "risk_targets": {},
        "evaluations": {},
        "limitations_and_skipped_checks": {},
    }
    rk = get_stock_risk("FOODS_3_795", "CA_1", context=ctx)
    assert rk["risk_level"] == "HIGH"
    assert rk["lead_time_days"] == 3
    assert rk["reorder_point"] == 13.0
    assert rk["recommended_qty"] == 103

    ev = evaluate_supplier_options("FOODS_3_795", "CA_1", context=ctx)
    pr_res = create_purchase_request(
        product_id="FOODS_3_795",
        location_id="CA_1",
        recommended_option=ev["recommended_option"],
        summary="Lập phiếu FOODS_3_795",
        context=ctx,
    )
    pr_after = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]

    assert "error" not in pr_res, pr_res
    assert pr_after == pr_before + 1
    pr_row = execute_sql(
        "SELECT id, order_plan FROM purchase_requests WHERE code = %(code)s",
        {"code": pr_res["code"]},
    )[0]
    rec_lines = execute_sql(
        "SELECT qty FROM purchase_request_lines WHERE request_id = %(rid)s AND is_recommended = TRUE",
        {"rid": pr_row["id"]},
    )
    assert rec_lines[0]["qty"] == 103
    rr = pr_row["order_plan"]["risk_recheck"]
    assert rr["alert_level"] == "HIGH"
    assert rr["recheck_level"] == "HIGH"
    assert rr["lead_time_days"] == 3
    assert rr["reorder_point"] == 13.0


def test_qty_zero_no_pr():
    """A7.7: FOODS_3_625 @ CA_1 (recommended_qty = 0) không lập phiếu."""
    sync_policy_lead_times("2016-05-22")
    pr_before = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]
    mgr_id = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local'")[0]["id"]

    ctx: dict = {
        "actor_id": mgr_id,
        "actor_role": "MANAGER",
        "business_date": "2016-05-22",
        "risk_targets": {},
        "evaluations": {},
        "limitations_and_skipped_checks": {},
    }
    rk = get_stock_risk("FOODS_3_625", "CA_1", context=ctx)
    assert rk["recommended_qty"] == 0
    ev = evaluate_supplier_options("FOODS_3_625", "CA_1", context=ctx)
    pr_res = create_purchase_request(
        product_id="FOODS_3_625",
        location_id="CA_1",
        recommended_option=ev["recommended_option"],
        summary="Thử lập phiếu FOODS_3_625",
        context=ctx,
    )
    pr_after = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]

    assert "code" not in pr_res
    assert "error" in pr_res
    assert pr_res.get("purchase_request_skipped_reason")
    assert pr_after == pr_before
