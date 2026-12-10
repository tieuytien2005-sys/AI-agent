"""Bộ test cài đặt hệ thống (S7: 9 test chuẩn + kiểm tra Phần 0.1 G11 và API Dashboard theo cửa hàng)."""
from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from backend.agent.answer_slots import format_excess_reason
from backend.agent.orchestrator import verify_answer_numbers
from backend.agent.tools.purchase_request import create_purchase_request
from backend.agent.tools.stock_risk import get_stock_risk
from backend.agent.tools.supplier_options import evaluate_supplier_options
from backend.core.database import execute_sql
from backend.core.lead_time import resolve_order_option
from backend.core.security import create_access_token
from backend.core.settings import (
    DEFAULT_SETTINGS,
    assert_default_settings_or_exit,
    get_current_settings_version,
    invalidate_settings_cache,
)
from backend.main import app
from backend.routers.alerts import run_alert_scan_internal
from backend.scripts.confirm_terms_from_answer_key import confirm_matching_terms_in_test_db

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
client = TestClient(app)
BIZ_DATE = dt.date(2016, 5, 22)


def _auth_headers(role: str) -> Dict[str, str]:
    rows = execute_sql(
        "SELECT id, role FROM users WHERE role = %(role)s AND is_active = TRUE ORDER BY id ASC LIMIT 1",
        {"role": role},
    )
    assert rows, f"Không tìm thấy user active role={role}"
    token = create_access_token(user_id=int(rows[0]["id"]), role=rows[0]["role"])
    return {"Authorization": f"Bearer {token}"}


def _user_id(role: str) -> int:
    rows = execute_sql(
        "SELECT id FROM users WHERE role = %(role)s AND is_active = TRUE ORDER BY id ASC LIMIT 1",
        {"role": role},
    )
    return int(rows[0]["id"])


def _pid(sku: str) -> int:
    return int(execute_sql("SELECT id FROM products WHERE sku_code = %(s)s LIMIT 1", {"s": sku})[0]["id"])


def _lid(store: str) -> int:
    return int(execute_sql("SELECT id FROM locations WHERE code = %(c)s LIMIT 1", {"c": store})[0]["id"])


def _restore_default_settings_and_rescan() -> None:
    """Khôi phục cấu hình về mặc định và quét lại cảnh báo sau các test thay đổi cấu hình."""
    resp = client.post(
        "/api/settings/reset",
        headers=_auth_headers("ADMIN"),
        json={"keys": "ALL", "reason": "Khôi phục mặc định sau kiểm thử tự động", "rescan": True},
    )
    assert resp.status_code == 200, resp.text
    invalidate_settings_cache()
    if resp.json().get("no_changes"):
        run_alert_scan_internal()


@pytest.fixture
def confirmed_terms():
    pending_before = [
        int(r["id"])
        for r in execute_sql("SELECT id FROM contract_terms WHERE status = 'PENDING'")
    ]
    confirm_matching_terms_in_test_db()
    try:
        yield
    finally:
        if pending_before:
            execute_sql(
                """UPDATE contract_terms
                   SET status = 'PENDING', confirmed_by = NULL, confirmed_at = NULL
                   WHERE id = ANY(%(ids)s)""",
                {"ids": pending_before},
            )


# 1. S7.1: Cấu hình mặc định giữ nguyên hành vi resolve_order_option cho 8 SKU bảng R2 (3A) và tập cảnh báo
def test_defaults_preserve_behavior(confirmed_terms):
    _restore_default_settings_and_rescan()

    expected_r2 = [
        ("FOODS_3_795", "CA_1", "SUP_FOOD_BAL", 119, "2016-05-29", 188.15),
        ("FOODS_3_625", "CA_1", "SUP_FOOD_BAL", 0, "2016-05-29", None),
        ("FOODS_2_285", "TX_1", "SUP_FOOD_FAST", 42, "2016-05-25", 126.42),
        ("FOODS_3_706", "TX_1", "SUP_FOOD_FAST", 16, "2016-05-25", 20.32),
        ("HOBBIES_1_134", "TX_1", "SUP_HOBB_CHEAP", 150, "2016-06-05", 180.42),
        ("HOBBIES_1_329", "CA_1", "SUP_HOBB_FAST", 0, "2016-05-25", None),
        ("HOUSEHOLD_1_459", "CA_1", "SUP_HOUS_FAST", 0, "2016-05-25", None),
        ("HOUSEHOLD_1_473", "CA_1", "SUP_HOUS_BAL", 121, "2016-05-29", 169.01),
    ]
    for sku, store, exp_sup, exp_rec_qty, exp_eta, exp_total in expected_r2:
        opt = resolve_order_option(_pid(sku), _lid(store), business_date=BIZ_DATE)
        assert opt["supplier_code"] == exp_sup, (sku, store, opt["supplier_code"])
        assert int(opt["recommended_qty"]) == exp_rec_qty, (sku, store, opt["recommended_qty"])
        assert opt["expected_delivery_date"] == exp_eta, (sku, store, opt["expected_delivery_date"])
        if exp_total is not None:
            assert float(opt["total_after_discount"]) == pytest.approx(exp_total, abs=0.02), (sku, store, opt["total_after_discount"])

    # Tập cảnh báo không đổi khi preview bằng chính giá trị mặc định
    prev = client.post(
        "/api/settings/preview",
        headers=_auth_headers("ADMIN"),
        json={"changes": dict(DEFAULT_SETTINGS)},
    )
    assert prev.status_code == 200, prev.text
    pbody = prev.json()
    assert pbody["before"] == pbody["after"], pbody
    assert pbody["changed_count"] == 0, pbody


# 2. S7.2: Validation giới hạn & phân quyền (422 và 403)
def test_validation():
    admin_hdr = _auth_headers("ADMIN")
    mgr_hdr = _auth_headers("MANAGER")
    viewer_hdr = _auth_headers("VIEWER")

    # excess_high_days <= excess_medium_days -> 422
    r1 = client.put(
        "/api/settings",
        headers=admin_hdr,
        json={
            "changes": {"alerts.excess_medium_days": 60, "alerts.excess_high_days": 60},
            "reason": "Kiểm tra ràng buộc ngưỡng dư hàng cao <= trung bình",
            "rescan": False,
        },
    )
    assert r1.status_code == 422, r1.text
    assert "alerts.excess_high_days" in (r1.json().get("detail") or {}).get("errors", {}), r1.json()

    # Tổng trọng số != 100 -> 422
    r2 = client.put(
        "/api/settings",
        headers=admin_hdr,
        json={
            "changes": {"scoring.weight_price": 50, "scoring.weight_lead": 30, "scoring.weight_reliability": 30},
            "reason": "Kiểm tra tổng trọng số khác 100",
            "rescan": False,
        },
    )
    assert r2.status_code == 422, r2.text
    assert "scoring.weight_price" in (r2.json().get("detail") or {}).get("errors", {}), r2.json()

    # Thiếu / quá ngắn lý do -> 422
    r3 = client.put(
        "/api/settings",
        headers=admin_hdr,
        json={
            "changes": {"alerts.excess_medium_days": 50},
            "reason": "ngắn",
            "rescan": False,
        },
    )
    assert r3.status_code == 422, r3.text
    assert "reason" in (r3.json().get("detail") or {}).get("errors", {}), r3.json()

    # MANAGER được xem GET /api/settings và /history, nhưng gọi PUT -> 403
    assert client.get("/api/settings", headers=mgr_hdr).status_code == 200
    assert client.get("/api/settings/history", headers=mgr_hdr).status_code == 200
    r4 = client.put(
        "/api/settings",
        headers=mgr_hdr,
        json={"changes": {"alerts.excess_medium_days": 50}, "reason": "Thử sửa bằng quyền MANAGER", "rescan": False},
    )
    assert r4.status_code == 403, r4.text
    assert client.get("/api/settings", headers=viewer_hdr).status_code == 403


# 3. S7.3: preview không ghi gì vào stock_alerts và system_settings
def test_preview_no_write():
    _restore_default_settings_and_rescan()
    admin_hdr = _auth_headers("ADMIN")

    settings_before = execute_sql("SELECT key, value FROM system_settings ORDER BY key")
    alerts_before = execute_sql(
        "SELECT id, alert_type, severity, settings_version FROM stock_alerts WHERE status = 'OPEN' ORDER BY id"
    )
    ver_before = get_current_settings_version()

    resp = client.post(
        "/api/settings/preview",
        headers=admin_hdr,
        json={"changes": {"alerts.excess_medium_days": 45}},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "before" in body and "after" in body and "changes" in body
    assert body["after"]["EXCESS_MEDIUM"] >= body["before"]["EXCESS_MEDIUM"]

    settings_after = execute_sql("SELECT key, value FROM system_settings ORDER BY key")
    alerts_after = execute_sql(
        "SELECT id, alert_type, severity, settings_version FROM stock_alerts WHERE status = 'OPEN' ORDER BY id"
    )
    assert settings_after == settings_before
    assert alerts_after == alerts_before
    assert get_current_settings_version() == ver_before


# 4. S7.4: Lưu excess_medium_days = 45 kèm rescan=true -> cảnh báo có settings_version mới & rescan_result khớp preview
def test_save_and_rescan():
    _restore_default_settings_and_rescan()
    admin_hdr = _auth_headers("ADMIN")
    try:
        prev = client.post(
            "/api/settings/preview",
            headers=admin_hdr,
            json={"changes": {"alerts.excess_medium_days": 45}},
        )
        assert prev.status_code == 200, prev.text
        prev_body = prev.json()

        save = client.put(
            "/api/settings",
            headers=admin_hdr,
            json={
                "changes": {"alerts.excess_medium_days": 45},
                "reason": "Hạ ngưỡng dư hàng Trung bình xuống 45 ngày để kiểm thử",
                "rescan": True,
            },
        )
        assert save.status_code == 200, save.text
        sbody = save.json()
        new_ver = int(sbody["version"])
        assert sbody["rescan_result"] is not None
        assert sbody["rescan_result"]["before"] == prev_body["before"], (sbody["rescan_result"], prev_body)
        assert sbody["rescan_result"]["after"] == prev_body["after"], (sbody["rescan_result"], prev_body)

        # Cảnh báo OPEN có settings_version mới
        alerts_res = client.get("/api/alerts?status=OPEN", headers=admin_hdr)
        assert alerts_res.status_code == 200
        abody = alerts_res.json()
        assert abody["settings_version"] == new_ver
        assert abody["current_settings_version"] == new_ver

        # Kiểm tra nhật ký kiểm toán S6
        aud = execute_sql(
            "SELECT action FROM audit_logs WHERE entity_id = %(v)s ORDER BY id DESC LIMIT 5",
            {"v": new_ver},
        )
        actions = {r["action"] for r in aud}
        assert "SETTINGS_UPDATE" in actions and "ALERTS_RESCAN" in actions, actions
    finally:
        _restore_default_settings_and_rescan()


# 5. S7.5: Đặt ON_TIME_BELOW_COMMITMENT = HARD -> FOODS_3_795 @ CA_1 cả 3 NCC bị chặn (Q8), khôi phục mặc định -> trở lại NCC cân bằng
def test_severity_on_time_hard(confirmed_terms):
    _restore_default_settings_and_rescan()
    admin_hdr = _auth_headers("ADMIN")
    try:
        r_upd = client.put(
            "/api/settings",
            headers=admin_hdr,
            json={
                "changes": {"contract.severity.ON_TIME_BELOW_COMMITMENT": "HARD"},
                "reason": "Nâng mức kiểm tra giao đúng hạn dưới cam kết lên HARD",
                "rescan": True,
            },
        )
        assert r_upd.status_code == 200, r_upd.text

        ev = evaluate_supplier_options("FOODS_3_795", "CA_1", context={"business_date": BIZ_DATE.isoformat()})
        assert ev["recommended_option"] is None, ev
        assert ev["no_valid_option_reason"], ev
        assert len(ev["all_ranked_suppliers"]) == 3
        assert all(s["compliance_status"] == "BLOCKED" for s in ev["all_ranked_suppliers"]), ev["all_ranked_suppliers"]

        # Chốt chặn lập phiếu (Q8)
        uid = _user_id("MANAGER")
        ctx: Dict[str, Any] = {
            "actor_id": uid,
            "actor_role": "MANAGER",
            "business_date": BIZ_DATE.isoformat(),
            "user_prompt": "Lập phiếu FOODS_3_795 tại CA_1",
            "risk_targets": {},
            "evaluations": {},
            "limitations_and_skipped_checks": {},
        }
        get_stock_risk("FOODS_3_795", "CA_1", context=ctx)
        evaluate_supplier_options("FOODS_3_795", "CA_1", context=ctx)
        pr_blocked = create_purchase_request(
            product_id="FOODS_3_795",
            location_id="CA_1",
            recommended_option="BALANCED",
            summary="Kiểm thử Q8 khi ON_TIME = HARD",
            context=ctx,
        )
        assert pr_blocked.get("error") == "ALL_OPTIONS_BLOCKED", pr_blocked

        # Khôi phục mặc định -> trở lại NCC cân bằng (SUP_FOOD_BAL)
        _restore_default_settings_and_rescan()
        ev_back = evaluate_supplier_options("FOODS_3_795", "CA_1", context={"business_date": BIZ_DATE.isoformat()})
        rec_k = ev_back["recommended_option"]
        assert rec_k is not None
        assert ev_back["options"][rec_k]["supplier_code"] == "SUP_FOOD_BAL", ev_back
    finally:
        _restore_default_settings_and_rescan()


# 6. S7.6: Lập phiếu ở phiên bản X, đổi cấu hình lên X+1 -> phiếu giữ nguyên settings_version = X và ảnh chụp không đổi
def test_pr_keeps_settings_version(confirmed_terms):
    _restore_default_settings_and_rescan()
    admin_hdr = _auth_headers("ADMIN")
    created_pr_id = None
    try:
        ver_at_create = get_current_settings_version()
        uid = _user_id("MANAGER")
        ctx: Dict[str, Any] = {
            "actor_id": uid,
            "actor_role": "MANAGER",
            "business_date": BIZ_DATE.isoformat(),
            "user_prompt": "Kiểm tra tồn kho FOODS_3_795 tại CA_1 và lập phiếu",
            "risk_targets": {},
            "evaluations": {},
            "limitations_and_skipped_checks": {},
        }
        get_stock_risk("FOODS_3_795", "CA_1", context=ctx)
        ev = evaluate_supplier_options("FOODS_3_795", "CA_1", context=ctx)
        pr = create_purchase_request(
            product_id="FOODS_3_795",
            location_id="CA_1",
            recommended_option=ev["recommended_option"],
            summary="Kiểm thử lưu phiên bản cấu hình trên phiếu",
            context=ctx,
        )
        assert "error" not in pr, pr
        created_pr_id = int(pr["request_id"])

        detail_before = client.get(f"/api/requests/{created_pr_id}", headers=admin_hdr).json()
        assert detail_before["settings_version"] == ver_at_create
        opts_before = detail_before["options"]

        # Đổi cấu hình lên phiên bản mới
        r_upd = client.put(
            "/api/settings",
            headers=admin_hdr,
            json={
                "changes": {"scoring.weight_price": 60, "scoring.weight_lead": 20, "scoring.weight_reliability": 20},
                "reason": "Thay đổi trọng số chấm điểm sau khi đã lập phiếu",
                "rescan": False,
            },
        )
        assert r_upd.status_code == 200, r_upd.text
        new_ver = int(r_upd.json()["version"])
        assert new_ver > ver_at_create

        detail_after = client.get(f"/api/requests/{created_pr_id}", headers=admin_hdr).json()
        assert detail_after["settings_version"] == ver_at_create
        assert detail_after["current_settings_version"] == new_ver
        assert detail_after["options"] == opts_before
    finally:
        if created_pr_id is not None:
            execute_sql("DELETE FROM purchase_requests WHERE id = %(id)s", {"id": created_pr_id})
        _restore_default_settings_and_rescan()


# 7. S7.7: Đặt approval.min_reason_chars = 20 -> lý do đổi phương án 15 ký tự trả 422
def test_min_reason_chars_applied(confirmed_terms):
    _restore_default_settings_and_rescan()
    admin_hdr = _auth_headers("ADMIN")
    mgr_hdr = _auth_headers("MANAGER")
    created_pr_id = None
    try:
        uid = _user_id("MANAGER")
        ctx: Dict[str, Any] = {
            "actor_id": uid,
            "actor_role": "MANAGER",
            "business_date": BIZ_DATE.isoformat(),
            "user_prompt": "Lập phiếu FOODS_3_795 tại CA_1",
            "risk_targets": {},
            "evaluations": {},
            "limitations_and_skipped_checks": {},
        }
        get_stock_risk("FOODS_3_795", "CA_1", context=ctx)
        ev = evaluate_supplier_options("FOODS_3_795", "CA_1", context=ctx)
        pr = create_purchase_request(
            product_id="FOODS_3_795",
            location_id="CA_1",
            recommended_option=ev["recommended_option"],
            summary="Kiểm thử approval.min_reason_chars",
            context=ctx,
        )
        assert "error" not in pr, pr
        created_pr_id = int(pr["request_id"])
        detail = client.get(f"/api/requests/{created_pr_id}", headers=mgr_hdr).json()
        alt_opt = next(o for o in detail["options"] if not o["is_selected"] and o["compliance_status"] != "BLOCKED")

        # Đặt min_reason_chars = 20
        r_upd = client.put(
            "/api/settings",
            headers=admin_hdr,
            json={
                "changes": {"approval.min_reason_chars": 20},
                "reason": "Tăng độ dài lý do tối thiểu lên 20 ký tự",
                "rescan": False,
            },
        )
        assert r_upd.status_code == 200, r_upd.text

        # Lý do 15 ký tự -> 422
        short_reason = "Lý do 15 ký tự!"  # đúng 15 ký tự
        assert len(short_reason) == 15
        r_sel = client.post(
            f"/api/requests/{created_pr_id}/select-option",
            headers=mgr_hdr,
            json={"option_id": alt_opt["id"], "reason": short_reason},
        )
        assert r_sel.status_code == 422, r_sel.text
        assert "20" in str(r_sel.json().get("detail", "")), r_sel.json()

        # Lý do >= 20 ký tự -> 200
        long_reason = "Đổi sang nhà cung cấp này theo yêu cầu điều phối kho"
        r_sel_ok = client.post(
            f"/api/requests/{created_pr_id}/select-option",
            headers=mgr_hdr,
            json={"option_id": alt_opt["id"], "reason": long_reason},
        )
        assert r_sel_ok.status_code == 200, r_sel_ok.text
    finally:
        if created_pr_id is not None:
            execute_sql("DELETE FROM purchase_requests WHERE id = %(id)s", {"id": created_pr_id})
        # Lưu ý: min_reason_chars đang = 20 nên lý do khôi phục phải >= 20 ký tự
        _restore_default_settings_and_rescan()


# 8. S7.8: Bộ đo dừng với lỗi khi cấu hình khác mặc định
def test_bench_refuses_nondefault():
    _restore_default_settings_and_rescan()
    admin_hdr = _auth_headers("ADMIN")
    try:
        r_upd = client.put(
            "/api/settings",
            headers=admin_hdr,
            json={
                "changes": {"alerts.excess_medium_days": 45},
                "reason": "Đổi cấu hình để kiểm tra khóa bộ đo S5",
                "rescan": False,
            },
        )
        assert r_upd.status_code == 200, r_upd.text

        # 1. Trực tiếp qua assert_default_settings_or_exit
        with pytest.raises(SystemExit) as exc_info:
            assert_default_settings_or_exit(allow_nondefault=False)
        assert exc_info.value.code != 0

        # Truyền allow_nondefault=True thì cho qua và ghi is_default=False
        meta_allow = assert_default_settings_or_exit(allow_nondefault=True)
        assert meta_allow["is_default"] is False
        assert "alerts.excess_medium_days" in meta_allow["nondefault_keys"]

        # 2. Qua CLI thật của eval_contract_qa.py trên cùng DB test
        env = dict(os.environ)
        proc = subprocess.run(
            [sys.executable, str(ROOT_DIR / "backend" / "scripts" / "eval_contract_qa.py"), "--search-only"],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode != 0, (proc.stdout, proc.stderr)
        assert "khác mặc định" in (proc.stderr + proc.stdout)
    finally:
        _restore_default_settings_and_rescan()


# 9. S7.9: Với excess_medium_days = 45, câu mẫu dư hàng ghi "45 ngày", không ghi "56"
def test_agent_text_uses_setting():
    _restore_default_settings_and_rescan()
    admin_hdr = _auth_headers("ADMIN")
    try:
        r_upd = client.put(
            "/api/settings",
            headers=admin_hdr,
            json={
                "changes": {"alerts.excess_medium_days": 45},
                "reason": "Đặt ngưỡng dư hàng trung bình 45 ngày kiểm tra câu mẫu Agent",
                "rescan": False,
            },
        )
        assert r_upd.status_code == 200, r_upd.text

        rk_excess = {
            "risk_type": "EXCESS",
            "risk_level": "MEDIUM",
            "net_inventory": 120,
            "on_order": 0,
            "days_of_supply": 50.0,
            "order_up_to": 60.0,
        }
        txt = format_excess_reason(rk_excess) or ""
        assert "45 ngày" in txt, txt
        assert "56" not in txt, txt
    finally:
        _restore_default_settings_and_rescan()


# 10. Phần 0.1: Bộ tách số verify_answer_numbers với đúng câu G11 (unverified=[]) và câu có số bịa thật (bị bắt)
def test_verify_answer_numbers_g11_and_fabricated():
    g11_prompt = "Dự báo bán hàng 7 ngày tới cho FOODS_3_706 tại TX_1"
    g11_answer = (
        "Dự báo trung bình cho kỳ 7 ngày 18,9 đv (7 ngày, 23/05–29/05/2016) "
        "cho SKU FOODS_3_706 tại cửa hàng TX_1, với khoảng thấp–cao 12,6–28,9 đv (khoảng 80%, 7 ngày)."
    )
    tool_res = [
        {
            "products": [
                {
                    "sku_code": "FOODS_3_706",
                    "store_code": "TX_1",
                    "horizon_days": 7,
                    "total_mean": 18.9,
                    "total_low": 12.6,
                    "total_high": 28.9,
                }
            ]
        }
    ]
    assert verify_answer_numbers(g11_answer, tool_res, user_prompt=g11_prompt) == []

    fabricated_answer = (
        "Dự báo trung bình cho kỳ 7 ngày 99,5 đv (7 ngày, 23/05–29/05/2016) "
        "cho SKU FOODS_3_706 tại cửa hàng TX_1."
    )
    unv_fab = verify_answer_numbers(fabricated_answer, tool_res, user_prompt=g11_prompt)
    assert 99.5 in unv_fab, unv_fab


# 11. S4 Dashboard API: store-summary và series?location=&scope=ALERTS|ALL
def test_dashboard_store_summary_and_series():
    _restore_default_settings_and_rescan()
    viewer_hdr = _auth_headers("VIEWER")

    r_sum = client.get("/api/dashboard/store-summary", headers=viewer_hdr)
    assert r_sum.status_code == 200, r_sum.text
    sdata = r_sum.json()
    assert len(sdata["stores"]) >= 2
    assert sdata["totals"]["sku_count"] >= 30
    assert sdata["display_defaults"]["dashboard_default_scope"] == "ALERTS"

    r_all = client.get("/api/dashboard/series?scope=ALL", headers=viewer_hdr)
    assert r_all.status_code == 200, r_all.text
    all_items = r_all.json()["items"]
    assert len(all_items) >= 30
    assert any(i["risk_level"] == "NONE" for i in all_items)

    first_store = sdata["stores"][0]["store_code"]
    r_loc = client.get(f"/api/dashboard/series?location={first_store}&scope=ALL", headers=viewer_hdr)
    assert r_loc.status_code == 200, r_loc.text
    loc_items = r_loc.json()["items"]
    assert loc_items and all(i["store_code"] == first_store for i in loc_items)
