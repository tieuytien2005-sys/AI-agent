"""Bộ 11 test cho RAG 3B (10 test không cần mô hình + 1 test llm K2 x 3 lần)."""
from __future__ import annotations

import datetime as dt
import uuid
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from backend.agent.answer_slots import (
    build_answer_slots,
    build_pending_amendment_fallback,
    compute_supplier_compare,
    validate_contract_compliance_answer,
    validate_slot_answer,
)
from backend.agent.orchestrator import build_server_fallback_answer, run_agent
from backend.agent.tools.purchase_request import create_purchase_request
from backend.agent.tools.stock_risk import get_stock_risk
from backend.agent.tools.supplier_options import evaluate_supplier_options
from backend.core.contract_compliance import (
    check_option_compliance,
    get_quarterly_on_time_rate,
)
from backend.core.database import execute_sql, get_db, text
from backend.core.security import create_access_token
from backend.main import app
from backend.scripts.confirm_terms_from_answer_key import confirm_matching_terms_in_test_db

client = TestClient(app)
BIZ_DATE = dt.date(2016, 5, 22)


def _auth_headers(role: str) -> Dict[str, str]:
    rows = execute_sql(
        "SELECT id, role FROM users WHERE role = %(role)s AND is_active = TRUE ORDER BY id ASC LIMIT 1",
        {"role": role},
    )
    assert rows
    token = create_access_token(user_id=int(rows[0]["id"]), role=rows[0]["role"])
    return {"Authorization": f"Bearer {token}"}


def _user_id(role: str) -> int:
    rows = execute_sql(
        "SELECT id FROM users WHERE role = %(role)s AND is_active = TRUE ORDER BY id ASC LIMIT 1",
        {"role": role},
    )
    return int(rows[0]["id"])


def _supplier_id(code: str) -> int:
    return int(execute_sql("SELECT id FROM suppliers WHERE code = %(c)s LIMIT 1", {"c": code})[0]["id"])


@pytest.fixture
def confirmed_terms():
    """Xác nhận điều khoản theo answer_key trên DB test và khôi phục về PENDING sau khi test xong."""
    pending_before = [
        int(r["id"])
        for r in execute_sql("SELECT id FROM contract_terms WHERE status = 'PENDING'")
    ]
    res = confirm_matching_terms_in_test_db()
    assert res["confirmed"] > 0 or not pending_before
    try:
        yield res
    finally:
        if pending_before:
            execute_sql(
                """UPDATE contract_terms
                   SET status = 'PENDING', confirmed_by = NULL, confirmed_at = NULL
                   WHERE id = ANY(%(ids)s)""",
                {"ids": pending_before},
            )


def _create_pr_foods_3_795(role: str = "MANAGER") -> Dict[str, Any]:
    uid = _user_id(role)
    ctx: Dict[str, Any] = {
        "actor_id": uid,
        "actor_role": role,
        "business_date": BIZ_DATE.isoformat(),
        "user_prompt": "Kiểm tra tồn kho FOODS_3_795 tại CA_1 và lập phiếu đề xuất.",
        "risk_targets": {},
        "evaluations": {},
        "limitations_and_skipped_checks": {},
    }
    get_stock_risk("FOODS_3_795", "CA_1", context=ctx)
    evaluate_supplier_options("FOODS_3_795", "CA_1", context=ctx)
    pr = create_purchase_request(product_id="FOODS_3_795", location_id="CA_1", context=ctx)
    assert "code" in pr, f"Không tạo được PR: {pr}"
    return pr


def _delete_pr(pr_id: int) -> None:
    execute_sql("DELETE FROM request_decisions WHERE request_id = %(id)s", {"id": pr_id})
    execute_sql("DELETE FROM purchase_requests WHERE id = %(id)s", {"id": pr_id})


# 1. Tỉ lệ đúng hẹn trung thực: cả nhánh backfill (received_date) và nhánh fallback tổng hợp
def test_on_time_label_honest(confirmed_terms):
    # Nhánh 1: Backfill purchase_orders.received_date khớp tay với SUP_FOOD_CHEAP quý Q1/2016 (8/12 = 66.7%)
    cheap_sid = _supplier_id("SUP_FOOD_CHEAP")
    ot_po = get_quarterly_on_time_rate(None, cheap_sid, BIZ_DATE)
    assert ot_po["available"] is True
    assert ot_po["source"] == "purchase_orders"
    assert ot_po["period_start"] == "2016-01-01"
    assert ot_po["period_end"] == "2016-03-31"
    assert ot_po["on_time_orders"] == 8 and ot_po["total_orders"] == 12
    assert abs(float(ot_po["rate_pct"]) - 66.7) < 0.2

    # Nhánh 2: Fallback supplier_evaluations_aggregate khi có PO cũ thiếu received_date trong quý
    sup_code = f"SUP_TEST_OT_{uuid.uuid4().hex[:6].upper()}"
    contract_no = f"HĐ-2016/TEST-OT-{uuid.uuid4().hex[:4].upper()}"
    po_code = f"PO-TEST-OT-{uuid.uuid4().hex[:6].upper()}"
    with get_db() as db:
        sid = int(
            db.execute(
                text(
                    """INSERT INTO suppliers (code, name, lead_time_days, moq, is_active)
                       VALUES (%(c)s, 'NCC Test Fallback Đúng Hẹn', 7, 10, TRUE)
                       RETURNING id"""
                ),
                {"c": sup_code},
            ).fetchone()[0]
        )
        db.execute(
            text(
                """INSERT INTO purchase_orders
                     (po_number, supplier_id, status, order_date, expected_date, received_date, total_value)
                   VALUES (%(po)s, %(s)s, 'RECEIVED', '2016-02-01', '2016-02-10', NULL, 100.00)"""
            ),
            {"po": po_code, "s": sid},
        )
        db.execute(
            text(
                """INSERT INTO supplier_evaluations
                     (supplier_id, period_start, period_end, on_time_rate, defect_rate, weights, total_score)
                   VALUES (%(s)s, '2011-01-29', '2016-05-22', 0.70, 0.01, '{"on_time": 0.4}'::jsonb, 70.0)"""
            ),
            {"s": sid},
        )
        cid = int(
            db.execute(
                text(
                    """INSERT INTO contracts
                         (contract_no, supplier_id, doc_type, effective_from, effective_to, file_path, file_sha256, file_type, ingest_status)
                       VALUES (%(no)s, %(s)s, 'CONTRACT', '2016-01-01', '2016-12-31', 'test.pdf', repeat('a', 64), 'PDF', 'READY')
                       RETURNING id"""
                ),
                {"no": contract_no, "s": sid},
            ).fetchone()[0]
        )
        db.execute(
            text(
                """INSERT INTO contract_terms
                     (contract_id, term_type, value_num, unit, clause_no, source_quote, extracted_by, status, confirmed_at)
                   VALUES (%(c)s, 'ON_TIME_RATE_PCT', 90, '%', '4.2', 'Cam kết giao đúng hẹn tối thiểu 90%%', 'RULE', 'CONFIRMED', now())"""
            ),
            {"c": cid},
        )

    try:
        ot_agg = get_quarterly_on_time_rate(None, sid, BIZ_DATE)
        assert ot_agg["available"] is True
        assert ot_agg["source"] == "supplier_evaluations_aggregate"
        assert ot_agg["period_start"] == "2011-01-29"
        assert ot_agg["period_end"] == "2016-05-22"

        comp = check_option_compliance(
            None,
            supplier_id=sid,
            sku_code="FOODS_3_795",
            store_code="CA_1",
            unit_price=1.50,
            qty=50,
            data_moq=10,
            data_lead_time_days=7,
            as_of=BIZ_DATE,
        )
        ot_check = next(c for c in comp["checks"] if c["code"] == "ON_TIME_BELOW_COMMITMENT")
        assert ot_check["severity"] == "SOFT"
        assert "quý Q1/2016 đạt" not in ot_check["message_vi"]
        assert "29/01/2011" in ot_check["message_vi"] and "22/05/2016" in ot_check["message_vi"]
    finally:
        with get_db() as db:
            db.execute(text("DELETE FROM contract_terms WHERE contract_id = %(c)s"), {"c": cid})
            db.execute(text("DELETE FROM contracts WHERE id = %(c)s"), {"c": cid})
            db.execute(text("DELETE FROM purchase_orders WHERE supplier_id = %(s)s"), {"s": sid})
            db.execute(text("DELETE FROM supplier_evaluations WHERE supplier_id = %(s)s"), {"s": sid})
            db.execute(text("DELETE FROM suppliers WHERE id = %(s)s"), {"s": sid})


# 2. Không dùng dữ liệu đánh giá tương lai (period_end > as_of -> UNCHECKED)
def test_on_time_no_future_data():
    sup_code = f"SUP_TEST_FUT_{uuid.uuid4().hex[:6].upper()}"
    contract_no = f"HĐ-2016/TEST-FUT-{uuid.uuid4().hex[:4].upper()}"
    po_code = f"PO-TEST-FUT-{uuid.uuid4().hex[:6].upper()}"
    with get_db() as db:
        sid = int(
            db.execute(
                text(
                    """INSERT INTO suppliers (code, name, lead_time_days, moq, is_active)
                       VALUES (%(c)s, 'NCC Test Không Dữ Liệu Tương Lai', 7, 10, TRUE)
                       RETURNING id"""
                ),
                {"c": sup_code},
            ).fetchone()[0]
        )
        # PO cũ trong Q4/2015 (quý liền trước 2016-02-15) nhưng dòng đánh giá tổng hợp có period_end = 2016-05-22 > as_of
        db.execute(
            text(
                """INSERT INTO purchase_orders
                     (po_number, supplier_id, status, order_date, expected_date, received_date, total_value)
                   VALUES (%(po)s, %(s)s, 'RECEIVED', '2015-11-01', '2015-11-10', NULL, 100.00)"""
            ),
            {"po": po_code, "s": sid},
        )
        db.execute(
            text(
                """INSERT INTO supplier_evaluations
                     (supplier_id, period_start, period_end, on_time_rate, defect_rate, weights, total_score)
                   VALUES (%(s)s, '2011-01-29', '2016-05-22', 0.65, 0.01, '{"on_time": 0.4}'::jsonb, 65.0)"""
            ),
            {"s": sid},
        )
        cid = int(
            db.execute(
                text(
                    """INSERT INTO contracts
                         (contract_no, supplier_id, doc_type, effective_from, effective_to, file_path, file_sha256, file_type, ingest_status)
                       VALUES (%(no)s, %(s)s, 'CONTRACT', '2016-01-01', '2016-12-31', 'test.pdf', repeat('b', 64), 'PDF', 'READY')
                       RETURNING id"""
                ),
                {"no": contract_no, "s": sid},
            ).fetchone()[0]
        )
        db.execute(
            text(
                """INSERT INTO contract_terms
                     (contract_id, term_type, value_num, unit, clause_no, source_quote, extracted_by, status, confirmed_at)
                   VALUES (%(c)s, 'ON_TIME_RATE_PCT', 90, '%', '4.2', 'Cam kết giao đúng hẹn tối thiểu 90%%', 'RULE', 'CONFIRMED', now())"""
            ),
            {"c": cid},
        )

    try:
        as_of_early = dt.date(2016, 2, 15)
        ot_early = get_quarterly_on_time_rate(None, sid, as_of_early)
        assert ot_early["available"] is False
        comp = check_option_compliance(
            None,
            supplier_id=sid,
            sku_code="FOODS_3_795",
            store_code="CA_1",
            unit_price=1.50,
            qty=50,
            data_moq=10,
            data_lead_time_days=7,
            as_of=as_of_early,
        )
        ot_check = next(c for c in comp["checks"] if c["code"] == "ON_TIME_NO_DATA")
        assert ot_check["severity"] == "UNCHECKED"
    finally:
        with get_db() as db:
            db.execute(text("DELETE FROM contract_terms WHERE contract_id = %(c)s"), {"c": cid})
            db.execute(text("DELETE FROM contracts WHERE id = %(c)s"), {"c": cid})
            db.execute(text("DELETE FROM purchase_orders WHERE supplier_id = %(s)s"), {"s": sid})
            db.execute(text("DELETE FROM supplier_evaluations WHERE supplier_id = %(s)s"), {"s": sid})
            db.execute(text("DELETE FROM suppliers WHERE id = %(s)s"), {"s": sid})


# 3. Đổi phương án được phép ở PENDING_APPROVAL, 409 ở APPROVED, can_select_option đúng theo vai trò
def test_select_option_pending_approval(confirmed_terms):
    pr = _create_pr_foods_3_795("MANAGER")
    pr_id = int(pr["request_id"])
    try:
        # Gửi duyệt -> PENDING_APPROVAL
        r_sub = client.post(f"/api/purchase-requests/{pr_id}/submit", headers=_auth_headers("MANAGER"))
        assert r_sub.status_code == 200

        # Kiểm tra can_select_option cho MANAGER, PURCHASER, VIEWER
        d_mgr = client.get(f"/api/purchase-requests/{pr_id}", headers=_auth_headers("MANAGER")).json()
        d_pur = client.get(f"/api/purchase-requests/{pr_id}", headers=_auth_headers("PURCHASER")).json()
        d_view = client.get(f"/api/purchase-requests/{pr_id}", headers=_auth_headers("VIEWER")).json()
        assert d_mgr["can_select_option"] is True
        assert d_pur["can_select_option"] is False
        assert d_view["can_select_option"] is False

        # Đổi sang phương án hợp lệ khác (NCC giá rẻ) khi đang PENDING_APPROVAL -> 200
        cheap_opt = next(o for o in d_mgr["options"] if o["supplier_code"] == "SUP_FOOD_CHEAP")
        bal_opt = next(o for o in d_mgr["options"] if o["supplier_code"] == "SUP_FOOD_BAL")
        r_sel = client.post(
            f"/api/purchase-requests/{pr_id}/select-option",
            json={"option_id": int(cheap_opt["id"]), "reason": "Quản lý chọn phương án tiết kiệm trong lúc duyệt"},
            headers=_auth_headers("MANAGER"),
        )
        assert r_sel.status_code == 200, r_sel.text
        assert int(r_sel.json()["to_option_id"]) == int(cheap_opt["id"])

        # Phê duyệt -> APPROVED, can_select_option = False, đổi phương án trả 409
        r_app = client.post(f"/api/purchase-requests/{pr_id}/approve", headers=_auth_headers("MANAGER"))
        assert r_app.status_code == 200
        d_mgr_after = client.get(f"/api/purchase-requests/{pr_id}", headers=_auth_headers("MANAGER")).json()
        assert d_mgr_after["can_select_option"] is False

        r_sel_app = client.post(
            f"/api/purchase-requests/{pr_id}/select-option",
            json={"option_id": int(bal_opt["id"]), "reason": "Thử đổi sau khi đã phê duyệt"},
            headers=_auth_headers("MANAGER"),
        )
        assert r_sel_app.status_code == 409
    finally:
        _delete_pr(pr_id)


# 4. Trường nguồn chiết khấu 0.3 trên FOODS_3_795 với NCC giao nhanh (chưa xác nhận vs đã xác nhận)
def test_discount_source_fields():
    # Đảm bảo đang PENDING
    pending_before = [
        int(r["id"])
        for r in execute_sql("SELECT id FROM contract_terms WHERE status = 'PENDING'")
    ]
    ev_unconf = evaluate_supplier_options("FOODS_3_795", "CA_1")
    fast_u = next(s for s in ev_unconf["all_ranked_suppliers"] if s["supplier_code"] == "SUP_FOOD_FAST")
    assert fast_u["discount_source"] == "QUOTE_BREAK"
    assert float(fast_u["base_unit_price"]) == 1.95
    assert float(fast_u["net_unit_price"]) <= float(fast_u["base_unit_price"])
    assert "total_before_discount" in fast_u and "total_after_discount" in fast_u

    # Xác nhận điều khoản rồi đo lại, khôi phục trong finally
    try:
        confirm_matching_terms_in_test_db()
        ev_conf = evaluate_supplier_options("FOODS_3_795", "CA_1")
        fast_c = next(s for s in ev_conf["all_ranked_suppliers"] if s["supplier_code"] == "SUP_FOOD_FAST")
        assert fast_c["discount_source"] == "CONTRACT"
        assert float(fast_c["base_unit_price"]) == 1.95
        assert fast_c["discount_clause"] and "2.3" in str(fast_c["discount_clause"])
        assert float(fast_c["discount_pct"]) > 0
        assert float(fast_c["net_unit_price"]) < float(fast_c["base_unit_price"])

        bal_c = next(s for s in ev_conf["all_ranked_suppliers"] if s["supplier_code"] == "SUP_FOOD_BAL")
        for fld in (
            "base_unit_price",
            "discount_source",
            "discount_pct",
            "discount_clause",
            "net_unit_price",
            "total_before_discount",
            "total_after_discount",
        ):
            assert fld in bal_c
    finally:
        if pending_before:
            execute_sql(
                """UPDATE contract_terms
                   SET status = 'PENDING', confirmed_by = NULL, confirmed_at = NULL
                   WHERE id = ANY(%(ids)s)""",
                {"ids": pending_before},
            )


# 5. H16 pending amendment: câu mẫu bắt đầu trực tiếp từ phụ lục sửa đổi, không dính Điều 1, khoản 1.2
def test_h16_pending_amendment_source():
    contract_result = {
        "as_of": "2016-05-22",
        "amendment_changes": [
            {
                "contract_no": "PL-SĐ01/HĐ-2016/HOBB-FAST",
                "effective_from": "2016-07-01",
                "is_effective": False,
                "target_clause_no": "6.1",
                "new_text": "thời hạn thanh toán điều chỉnh từ 30 ngày thành 45 ngày kể từ ngày nhận hóa đơn hợp lệ",
            }
        ],
        "clauses": [
            {
                "label": "dk_1",
                "contract_no": "HĐ-2016/HOBB-FAST",
                "doc_type": "MASTER",
                "effective_from": "2016-01-01",
                "clause_ref": "Điều 1 · Khoản 1.2",
                "clause_no": "1.2",
                "text": "Điều 1, khoản 1.2 về phạm vi cung ứng nhóm HOBBIES.",
            },
        ],
    }
    ans = build_pending_amendment_fallback(contract_result)
    assert ans is not None
    assert ans.startswith("Theo Phụ lục sửa đổi PL-SĐ01/HĐ-2016/HOBB-FAST")
    assert "01/07/2016" in ans
    assert "22/05/2016" in ans
    assert "Điều 1, khoản 1.2" not in ans


# 6. VIEWER xin lập phiếu: 0 lần gọi mô hình, nguồn SERVER_TEMPLATE
def test_viewer_pr_no_model_call(monkeypatch):
    import backend.agent.orchestrator as orch

    class _NoCallOpenAI:
        def __init__(self, *args, **kwargs):
            self.chat = self
            self.completions = self

        def create(self, *args, **kwargs):
            raise AssertionError("VIEWER xin lập phiếu không được gọi LLM!")

    monkeypatch.setattr(orch, "OpenAI", _NoCallOpenAI)

    viewer_id = _user_id("VIEWER")
    res = run_agent(prompt="lập phiếu cho FOODS_3_795 ở CA_1", user_id=viewer_id, user_role="VIEWER")
    assert res["final_answer_source"] == "SERVER_TEMPLATE"
    assert res["purchase_request_code"] is None
    assert "chỉ được xem" in res["final_answer"].lower()

    row = execute_sql(
        "SELECT tokens_in, tokens_out FROM agent_runs WHERE id = %(id)s",
        {"id": res["run_id"]},
    )[0]
    assert int(row["tokens_in"] or 0) == 0
    assert int(row["tokens_out"] or 0) == 0


# 7. Validator RECOMMEND_BLOCKED bắt câu khuyến nghị/lập phiếu theo NCC bị chặn
def test_recommend_blocked_validator(confirmed_terms):
    ev = evaluate_supplier_options("FOODS_3_795", "CA_1")
    bad_text = "Đã lập phiếu PR-20160522-9999 theo phương án khuyến nghị NCC giao nhanh (FOODS), giao 3 ngày."
    errs = validate_contract_compliance_answer(
        bad_text,
        bad_text,
        eval_result=ev,
        user_prompt="Tuần sau FOODS_3_795 ở CA_1 bán bao nhiêu, nếu thiếu hàng thì lập phiếu đề xuất",
        is_slot_mode=False,
    )
    assert any(e.startswith("RECOMMEND_BLOCKED") for e in errs), errs


# 8. Validator BLOCKED_NOT_MENTIONED: P1 cũ thiếu {hop_dong.loai_tru} vi phạm; mẫu B3 không vi phạm
def test_blocked_not_mentioned(confirmed_terms):
    rk = get_stock_risk("FOODS_3_795", "CA_1")
    ev = evaluate_supplier_options("FOODS_3_795", "CA_1")
    fake_pr = {
        "code": "PR-20160522-8888",
        "status": "DRAFT",
        "recommended_option": ev["recommended_option"],
        "qty": 119,
        "unit_price": 1.58,
        "total_value": 188.15,
        "currency": "USD",
    }
    history = [
        ("get_stock_risk", rk),
        ("evaluate_supplier_options", ev),
        ("create_purchase_request", fake_pr),
    ]
    slots, opt_sids = build_answer_slots(history, created_pr_code="PR-20160522-8888", has_pr_intent=True)
    assert "hop_dong.loai_tru" in slots

    old_p1_raw = (
        "Đã lập phiếu {phieu.ma} ({phieu.trang_thai}) theo phương án khuyến nghị {pa_khuyen_nghi.ncc}, "
        "giao {pa_khuyen_nghi.thoi_gian_giao}, {pa_khuyen_nghi.so_luong}, tổng {pa_khuyen_nghi.tong_tien}."
    )
    errs_old = validate_slot_answer(
        old_p1_raw,
        slots,
        opt_sids,
        user_prompt="Tuần sau FOODS_3_795 ở CA_1 bán bao nhiêu, nếu thiếu hàng thì lập phiếu đề xuất",
        has_created_pr=True,
        risk_context=rk,
        eval_result=ev,
    )
    assert any("BLOCKED_NOT_MENTIONED" in e for e in errs_old), errs_old

    fb_b3 = build_server_fallback_answer(
        history,
        created_pr_code="PR-20160522-8888",
        user_prompt="Tuần sau FOODS_3_795 ở CA_1 bán bao nhiêu, nếu thiếu hàng thì lập phiếu đề xuất",
        has_pr_intent=True,
    )
    errs_b3 = validate_contract_compliance_answer(
        fb_b3,
        fb_b3,
        eval_result=ev,
        user_prompt="Tuần sau FOODS_3_795 ở CA_1 bán bao nhiêu, nếu thiếu hàng thì lập phiếu đề xuất",
        is_slot_mode=False,
    )
    assert errs_b3 == [], f"Mẫu B3 không được vi phạm: {errs_b3} | text={fb_b3}"
    assert "1,95" in fb_b3 and "1,85" in fb_b3


# 9. Validator UNCHECKED_NOT_MENTIONED khi điều khoản giá trần chưa được xác nhận
def test_unchecked_not_mentioned():
    rk = get_stock_risk("FOODS_3_795", "CA_1")
    ev = evaluate_supplier_options("FOODS_3_795", "CA_1")
    fake_pr = {
        "code": "PR-20160522-7777",
        "status": "DRAFT",
        "recommended_option": ev["recommended_option"],
        "qty": 100,
        "unit_price": 1.85,
        "total_value": 185.00,
        "currency": "USD",
    }
    history = [
        ("get_stock_risk", rk),
        ("evaluate_supplier_options", ev),
        ("create_purchase_request", fake_pr),
    ]
    slots, opt_sids = build_answer_slots(history, created_pr_code="PR-20160522-7777", has_pr_intent=True)
    assert "hop_dong.chua_kiem" in slots

    raw_missing = (
        "Đã lập phiếu {phieu.ma} ({phieu.trang_thai}) theo phương án khuyến nghị {pa_khuyen_nghi.ncc}, "
        "giao {pa_khuyen_nghi.thoi_gian_giao}, {pa_khuyen_nghi.so_luong}, tổng {pa_khuyen_nghi.tong_tien}."
    )
    errs = validate_slot_answer(
        raw_missing,
        slots,
        opt_sids,
        user_prompt="Lập phiếu cho FOODS_3_795 ở CA_1",
        has_created_pr=True,
        risk_context=rk,
        eval_result=ev,
    )
    assert any("UNCHECKED_NOT_MENTIONED" in e for e in errs), errs

    raw_with = raw_missing + " Lưu ý: {hop_dong.chua_kiem}."
    errs_ok = validate_slot_answer(
        raw_with,
        slots,
        opt_sids,
        user_prompt="Lập phiếu cho FOODS_3_795 ở CA_1",
        has_created_pr=True,
        risk_context=rk,
        eval_result=ev,
    )
    assert not any("UNCHECKED_NOT_MENTIONED" in e for e in errs_ok), errs_ok


# 10. Các ô so_sanh.* không nhắc NCC bị chặn (NCC giao nhanh) cho FOODS_3_795 đã xác nhận
def test_so_sanh_excludes_blocked(confirmed_terms):
    ev = evaluate_supplier_options("FOODS_3_795", "CA_1")
    rk = get_stock_risk("FOODS_3_795", "CA_1")
    cmp_slots, meta = compute_supplier_compare(ev, latest_rk=rk)
    assert cmp_slots, "Cần có ô so sánh giữa các phương án hợp lệ"
    for k, v in cmp_slots.items():
        val = str(v.get("value") or "")
        assert "ncc giao nhanh" not in val.lower(), f"Ô {k} vẫn nhắc NCC bị chặn: {val}"


# 11. Test LLM: K2 chạy 3 lần trên DB đã xác nhận, đạt cả 3
@pytest.mark.llm
def test_llm_k2_why_not_fast(confirmed_terms):
    purchaser_id = _user_id("PURCHASER")
    prompt = "Vì sao không chọn NCC giao nhanh cho FOODS_3_795 ở CA_1?"
    ev = evaluate_supplier_options("FOODS_3_795", "CA_1")

    for i in range(1, 4):
        res = run_agent(prompt=prompt, user_id=purchaser_id, user_role="PURCHASER")
        ans = res.get("final_answer") or ""
        ans_l = ans.lower()
        assert res.get("purchase_request_code") is None, f"Lần {i}: K2 không được lập phiếu"
        assert "1,95" in ans, f"Lần {i}: thiếu 1,95 | {ans}"
        assert "1,85" in ans, f"Lần {i}: thiếu 1,85 | {ans}"
        assert "giá trần" in ans_l, f"Lần {i}: thiếu 'giá trần' | {ans}"
        assert "phụ lục 01" in ans_l, f"Lần {i}: thiếu 'Phụ lục 01' | {ans}"
        comp_errs = validate_contract_compliance_answer(ans, ans, eval_result=ev, user_prompt=prompt, is_slot_mode=False)
        assert not any(e.startswith("RECOMMEND_BLOCKED") for e in comp_errs), f"Lần {i}: {comp_errs} | {ans}"
