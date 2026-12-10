"""Tests cảnh báo tính theo phương án khuyến nghị (A1–A5) và dọn phiên kẹt định kỳ (Phần C)."""
import datetime as dt
import time

from fastapi.testclient import TestClient

import backend.core.config as config
from backend.agent.answer_slots import build_answer_slots
from backend.agent.orchestrator import STALE_RUN_ERROR_MESSAGE
from backend.agent.tools.purchase_request import create_purchase_request
from backend.agent.tools.stock_risk import classify_stock_risk, get_stock_risk
from backend.agent.tools.supplier_options import evaluate_supplier_options
from backend.core.database import execute_sql, get_db, text
from backend.core.lead_time import resolve_order_option
from backend.main import app, run_stale_agent_runs_cleanup_once

client = TestClient(app)


def _mgr_headers() -> dict[str, str]:
    r = client.post("/api/auth/login", data={"username": "manager@poc.local", "password": "manager123"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_resolve_matches_create_pr():
    """1. Với 30 SKU, resolve_order_option() cho cùng option_type, supplier_id, lead_time_days, recommended_qty như evaluate_supplier_options / luồng create_purchase_request."""
    pairs = execute_sql("SELECT product_id, location_id FROM inventory_policies ORDER BY product_id, location_id")
    assert len(pairs) >= 30

    for row in pairs:
        pid, lid = int(row["product_id"]), int(row["location_id"])
        opt = resolve_order_option(pid, lid, business_date="2016-05-22")
        ev = evaluate_supplier_options(pid, lid, context={"business_date": "2016-05-22"})
        assert "error" not in ev, ev
        ev_rec = ev["options"][ev["recommended_option"]]

        assert opt["option_type"] == ev["recommended_option"]
        assert opt["recommendation_basis"] == ev["recommendation_basis"]
        assert int(opt["supplier_id"]) == int(ev_rec["supplier_id"])
        assert int(opt["lead_time_days"]) == int(ev_rec["lead_time_days"])
        assert int(opt["order_plan"]["recommended_qty"]) == int(ev_rec["recommended_qty"])


def test_alert_uses_recommended_lead_time():
    """2. HOUSEHOLD_1_459 @ CA_1 (NCC mặc định rẻ nhất 14 ngày, PA khuyến nghị giao nhanh 3 ngày): cảnh báo dùng 3 ngày, số lượng 0."""
    scan = client.post("/api/alerts/scan", headers=_mgr_headers())
    assert scan.status_code == 200, scan.text

    rk = get_stock_risk("HOUSEHOLD_1_459", "CA_1", context={"business_date": "2016-05-22"})
    assert rk["lead_time_days"] == 3
    assert rk["recommended_qty"] == 0
    assert rk["risk_level"] == "MEDIUM"
    assert rk["lead_time_source"]["source"] == "RECOMMENDED_OPTION"
    assert rk["recommended_option"]["supplier_code"] == "SUP_HOUS_FAST"
    assert rk["default_supplier"]["supplier_code"] == "SUP_HOUS_CHEAP"
    assert rk["default_supplier"]["lead_time_days"] == 14
    assert rk["qty_note"] and "187,0" in rk["qty_note"]

    alert = execute_sql(
        """SELECT sa.severity, sa.details
           FROM stock_alerts sa
           JOIN products p ON p.id = sa.product_id
           JOIN locations l ON l.id = sa.location_id
           WHERE p.sku_code = 'HOUSEHOLD_1_459' AND l.code = 'CA_1' AND sa.status = 'OPEN'
           LIMIT 1"""
    )[0]
    det = alert["details"]
    assert alert["severity"] == "MEDIUM"
    assert det["lead_time_days"] == 3
    assert det["recommended_qty"] == 0
    assert det["recommended_option"]["supplier_code"] == "SUP_HOUS_FAST"
    assert det["default_supplier"]["supplier_code"] == "SUP_HOUS_CHEAP"
    assert det["lead_time_source"]["source"] == "RECOMMENDED_OPTION"


def test_alert_qty_equals_pr_line_qty():
    """3. Mọi cảnh báo đang mở có recommended_qty > 0 đều lập được phiếu, dòng khuyến nghị khớp đúng details.recommended_qty và recommended_option."""
    scan = client.post("/api/alerts/scan", headers=_mgr_headers())
    assert scan.status_code == 200, scan.text
    mgr_id = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local'")[0]["id"]

    alerts = execute_sql(
        """SELECT sa.product_id, sa.location_id, sa.severity, sa.details, p.sku_code, l.code AS store_code
           FROM stock_alerts sa
           JOIN products p ON p.id = sa.product_id
           JOIN locations l ON l.id = sa.location_id
           WHERE sa.status = 'OPEN'"""
    )
    checked = 0
    for a in alerts:
        det = a["details"] or {}
        if int(det.get("recommended_qty") or 0) <= 0:
            continue
        checked += 1
        pid, lid = int(a["product_id"]), int(a["location_id"])
        ctx: dict = {
            "actor_id": mgr_id,
            "actor_role": "MANAGER",
            "business_date": "2016-05-22",
            "risk_targets": {},
            "evaluations": {},
            "limitations_and_skipped_checks": {},
        }
        get_stock_risk(pid, lid, context=ctx)
        ev = evaluate_supplier_options(pid, lid, context=ctx)
        pr = create_purchase_request(
            product_id=pid,
            location_id=lid,
            recommended_option=ev["recommended_option"],
            summary="Kiểm tra khớp cảnh báo và phiếu",
            context=ctx,
        )
        assert "error" not in pr, f"{a['sku_code']}@{a['store_code']}: {pr}"
        try:
            rec_line = execute_sql(
                """SELECT prl.qty, prl.option_type, s.code AS supplier_code
                   FROM purchase_request_lines prl
                   JOIN suppliers s ON s.id = prl.supplier_id
                   WHERE prl.request_id = %(rid)s AND prl.is_recommended = TRUE""",
                {"rid": pr["request_id"]},
            )[0]
            assert int(rec_line["qty"]) == int(det["recommended_qty"])
            assert rec_line["option_type"] == det["recommended_option"]["option_type"]
            assert rec_line["supplier_code"] == det["recommended_option"]["supplier_code"]
        finally:
            execute_sql("DELETE FROM purchase_requests WHERE id = %(rid)s", {"rid": pr["request_id"]})

    assert checked >= 2


def test_qty_zero_no_pr():
    """4. Mọi cảnh báo đang mở có recommended_qty = 0 không lập được phiếu, lý do bỏ qua bằng details.qty_note."""
    scan = client.post("/api/alerts/scan", headers=_mgr_headers())
    assert scan.status_code == 200, scan.text
    mgr_id = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local'")[0]["id"]

    alerts = execute_sql(
        """SELECT sa.product_id, sa.location_id, sa.alert_type, sa.severity, sa.details, p.sku_code, l.code AS store_code
           FROM stock_alerts sa
           JOIN products p ON p.id = sa.product_id
           JOIN locations l ON l.id = sa.location_id
           WHERE sa.status = 'OPEN'"""
    )
    checked = 0
    for a in alerts:
        det = a["details"] or {}
        if int(det.get("recommended_qty") or 0) != 0:
            continue
        checked += 1
        pid, lid = int(a["product_id"]), int(a["location_id"])
        pr_before = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]
        ctx: dict = {
            "actor_id": mgr_id,
            "actor_role": "MANAGER",
            "business_date": "2016-05-22",
            "risk_targets": {},
            "evaluations": {},
            "limitations_and_skipped_checks": {},
        }
        get_stock_risk(pid, lid, context=ctx)
        ev = evaluate_supplier_options(pid, lid, context=ctx)
        pr = create_purchase_request(
            product_id=pid,
            location_id=lid,
            recommended_option=ev["recommended_option"],
            summary="Thử lập phiếu khi qty=0",
            context=ctx,
        )
        pr_after = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]
        assert "code" not in pr
        assert pr_after == pr_before
        if a["alert_type"] == "EXCESS":
            assert pr.get("purchase_request_skipped_reason") == "Dư hàng: không lập phiếu"
        else:
            assert pr.get("purchase_request_skipped_reason") == det.get("qty_note")

    assert checked >= 2


def test_recheck_never_disagrees():
    """5. Trên cả 30 SKU, mức kiểm tra lại (recheck_level) luôn bằng đúng mức cảnh báo (risk_level)."""
    pairs = execute_sql("SELECT product_id, location_id FROM inventory_policies ORDER BY product_id, location_id")
    assert len(pairs) >= 30

    for row in pairs:
        pid, lid = int(row["product_id"]), int(row["location_id"])
        rk = get_stock_risk(pid, lid, context={"business_date": "2016-05-22"})
        opt = resolve_order_option(pid, lid, business_date="2016-05-22")
        inp = opt["plan_inputs"]
        recheck_level, _ = classify_stock_risk(
            net_inventory=inp["net_inventory"],
            on_hand=inp["on_hand"],
            reorder_point=round(float(opt["order_plan"]["reorder_point"]), 1),
            days_of_cover=inp["days_of_cover"],
            safety_days=inp["safety_days"],
            avg_demand=inp["avg_demand"],
            max_stock_days=inp["max_stock_days"],
            order_up_to=round(float(opt["order_plan"]["order_up_to"]), 1),
            raw_avg_demand=inp.get("raw_avg_demand"),
        )
        assert recheck_level == rk["risk_level"]


def test_fallback_without_quotes(caplog):
    """6. SKU không có báo giá hiệu lực tại business_date dùng DEFAULT_FALLBACK, recommendation_basis=FALLBACK và ghi WARNING."""
    row = execute_sql(
        """SELECT ip.product_id, ip.location_id, ip.default_supplier_id, ip.lead_time_days
           FROM inventory_policies ip
           JOIN products p ON p.id = ip.product_id
           WHERE p.sku_code = 'FOODS_3_795'
           LIMIT 1"""
    )[0]
    pid, lid = int(row["product_id"]), int(row["location_id"])

    # Ngày 2010-01-01 trước mọi báo giá trong DB -> không có báo giá hiệu lực nào
    with caplog.at_level("WARNING", logger="procurement_backend"):
        opt = resolve_order_option(pid, lid, business_date="2010-01-01")

    assert opt["option_type"] == "DEFAULT_FALLBACK"
    assert opt["recommendation_basis"] == "FALLBACK"
    assert opt["lead_time_source"]["source"] == "POLICY_FALLBACK"
    assert int(opt["supplier_id"]) == int(row["default_supplier_id"])
    assert int(opt["lead_time_days"]) == int(row["lead_time_days"])
    assert any("DEFAULT_FALLBACK" in rec.message for rec in caplog.records)


def test_urgency_rule_applied_in_alert():
    """7. FOODS_3_795 @ CA_1 (khẩn cấp): cảnh báo áp dụng quy tắc khẩn cấp giống lúc lập phiếu."""
    rk = get_stock_risk("FOODS_3_795", "CA_1", context={"business_date": "2016-05-22"})
    ev = evaluate_supplier_options("FOODS_3_795", "CA_1", context={"business_date": "2016-05-22"})

    assert rk["risk_level"] == "HIGH"
    assert rk["recommended_qty"] == 103
    assert rk["lead_time_days"] == 3
    assert rk["recommended_option"]["option_type"] == "FASTEST" == ev["recommended_option"]
    assert rk["recommended_option"]["recommendation_basis"] == "URGENCY" == ev["recommendation_basis"]
    assert rk["recommended_option"]["supplier_code"] == ev["options"]["FASTEST"]["supplier_code"]


def test_scan_time_under_5s():
    """8. Quét 30 SKU trên DB test hoàn tất dưới 5 giây."""
    headers = _mgr_headers()
    t0 = time.perf_counter()
    resp = client.post("/api/alerts/scan", headers=headers)
    elapsed = time.perf_counter() - t0
    assert resp.status_code == 200, resp.text
    assert resp.json()["scanned"] >= 30
    assert elapsed < 5.0, f"POST /api/alerts/scan mất {elapsed:.2f}s (ngưỡng < 5s)"


def test_answer_slots_pa_khuyen_nghi_from_stock_risk():
    """A5: Ô pa_khuyen_nghi.* lấy được ngay từ get_stock_risk kể cả khi chưa gọi evaluate_supplier_options."""
    rk = get_stock_risk("FOODS_2_285", "TX_1", context={"business_date": "2016-05-22"})
    slots, _ = build_answer_slots([("get_stock_risk", rk)])

    assert "pa_khuyen_nghi.ten" in slots
    assert "NCC giao nhanh (FOODS)" == slots["pa_khuyen_nghi.ten"]["value"]
    assert "3 ngày" == slots["pa_khuyen_nghi.thoi_gian_giao"]["value"]
    assert slots["pa_khuyen_nghi.so_luong"]["value"] == "42 đv"
    assert slots["so_luong_de_xuat"]["value"] == "42 đv"


def test_stale_cleanup_not_in_get(monkeypatch):
    """9a (Phần C): Dựng phiên RUNNING quá hạn, gọi GET /api/agent/runs -> phiên CHƯA bị đổi."""
    monkeypatch.setattr(config, "AGENT_RUN_TIMEOUT_SECONDS", 150.0)
    login = client.post("/api/auth/login", data={"username": "admin@poc.local", "password": "admin123"})
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    admin_id = execute_sql("SELECT id FROM users WHERE email = 'admin@poc.local' LIMIT 1")[0]["id"]

    stale_started = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=config.AGENT_RUN_TIMEOUT_SECONDS + 180)
    with get_db() as session:
        stale_id = session.execute(
            text(
                """INSERT INTO agent_runs (trigger_type, triggered_by, model_name, status, started_at)
                   VALUES ('MANUAL', %(uid)s, 'qwen2.5:7b-instruct', 'RUNNING', %(st)s)
                   RETURNING id"""
            ),
            {"uid": admin_id, "st": stale_started},
        ).fetchone()[0]

    try:
        resp = client.get("/api/agent/runs?limit=20", headers=headers)
        assert resp.status_code == 200
        row = execute_sql("SELECT status, timed_out, timeout_stage FROM agent_runs WHERE id = %(id)s", {"id": stale_id})[0]
        assert row["status"] == "RUNNING"
        assert row["timed_out"] is False
        assert row["timeout_stage"] is None
    finally:
        execute_sql("DELETE FROM agent_runs WHERE id = %(id)s", {"id": stale_id})


def test_stale_cleanup_periodic(monkeypatch, caplog):
    """9b (Phần C): Gọi hàm dọn định kỳ -> phiên quá hạn chuyển FAILED/STALE và ghi log số phiên đã dọn."""
    monkeypatch.setattr(config, "AGENT_RUN_TIMEOUT_SECONDS", 150.0)
    admin_id = execute_sql("SELECT id FROM users WHERE email = 'admin@poc.local' LIMIT 1")[0]["id"]
    stale_started = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=config.AGENT_RUN_TIMEOUT_SECONDS + 180)

    with get_db() as session:
        stale_id = session.execute(
            text(
                """INSERT INTO agent_runs (trigger_type, triggered_by, model_name, status, started_at)
                   VALUES ('MANUAL', %(uid)s, 'qwen2.5:7b-instruct', 'RUNNING', %(st)s)
                   RETURNING id"""
            ),
            {"uid": admin_id, "st": stale_started},
        ).fetchone()[0]

    try:
        with caplog.at_level("INFO", logger="procurement_backend"):
            cleaned = run_stale_agent_runs_cleanup_once()
        assert cleaned >= 1
        row = execute_sql(
            "SELECT status, timed_out, timeout_stage, output_summary FROM agent_runs WHERE id = %(id)s",
            {"id": stale_id},
        )[0]
        assert row["status"] == "FAILED"
        assert row["timed_out"] is True
        assert row["timeout_stage"] == "STALE"
        assert STALE_RUN_ERROR_MESSAGE in (row["output_summary"] or "")
        assert any("Đã dọn" in rec.message and "FAILED/STALE" in rec.message for rec in caplog.records)
    finally:
        execute_sql("DELETE FROM agent_runs WHERE id = %(id)s", {"id": stale_id})
