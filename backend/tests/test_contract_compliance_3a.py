"""Bộ 15 test không cần mô hình cho RAG 3A (kiểm tra hợp đồng, ảnh chụp phương án, đổi phương án, cảnh báo import)."""
from __future__ import annotations

import datetime as dt
import io
import uuid
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from backend.agent.tools.purchase_request import create_purchase_request
from backend.agent.tools.stock_risk import get_stock_risk
from backend.agent.tools.supplier_options import evaluate_supplier_options
from backend.core.contract_compliance import check_option_compliance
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
    assert rows, f"Không tìm thấy user active role={role}"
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


def _product_id(sku: str) -> int:
    return int(execute_sql("SELECT id FROM products WHERE sku_code = %(s)s LIMIT 1", {"s": sku})[0]["id"])


def _location_id(code: str) -> int:
    return int(execute_sql("SELECT id FROM locations WHERE code = %(c)s LIMIT 1", {"c": code})[0]["id"])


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


def _create_pr_for_foods_3_795(role: str = "MANAGER") -> Dict[str, Any]:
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
    ev = evaluate_supplier_options("FOODS_3_795", "CA_1", context=ctx)
    pr = create_purchase_request(
        product_id="FOODS_3_795",
        location_id="CA_1",
        recommended_option=ev["recommended_option"],
        summary="Lập phiếu kiểm thử RAG 3A",
        context=ctx,
    )
    assert "error" not in pr, pr
    return pr


def test_foods_3_795_fast_blocked(confirmed_terms):
    """1. FOODS_3_795 @ CA_1: NCC giao nhanh BLOCKED/PRICE_ABOVE_CEILING (trần 1,85 USD, Phụ lục 01 HĐ-2016/FOOD-FAST)."""
    ev = evaluate_supplier_options("FOODS_3_795", "CA_1", context={"business_date": BIZ_DATE.isoformat()})
    assert "error" not in ev

    fast = next(s for s in ev["all_ranked_suppliers"] if s["supplier_code"] == "SUP_FOOD_FAST")
    assert fast["compliance_status"] == "BLOCKED"
    price_chk = next(c for c in fast["compliance_checks"] if c["code"] == "PRICE_ABOVE_CEILING")
    assert price_chk["severity"] == "HARD"
    assert float(price_chk["contract_value"]) == pytest.approx(1.85, abs=1e-6)
    db_quote_price = float(
        execute_sql(
            """SELECT sq.base_unit_price FROM supplier_quotes sq
               JOIN products p ON p.id = sq.product_id
               JOIN locations l ON l.id = sq.location_id
               JOIN suppliers s ON s.id = sq.supplier_id
               WHERE p.sku_code = 'FOODS_3_795' AND l.code = 'CA_1' AND s.code = 'SUP_FOOD_FAST'
                 AND sq.valid_from <= '2016-05-22' AND (sq.valid_to IS NULL OR sq.valid_to >= '2016-05-22')
               ORDER BY sq.valid_from DESC LIMIT 1"""
        )[0]["base_unit_price"]
    )
    assert float(price_chk["actual_value"]) == pytest.approx(db_quote_price, abs=1e-6)
    assert price_chk["contract_no"] == "HĐ-2016/FOOD-FAST"
    assert "Phụ lục 01" in str(price_chk["clause_no"] or "")

    rec_key = ev["recommended_option"]
    assert rec_key is not None
    rec = ev["options"][rec_key]
    assert rec["supplier_code"] != "SUP_FOOD_FAST"
    for opt in ev["options"].values():
        assert opt["supplier_code"] != "SUP_FOOD_FAST"

    print(
        f"\n[Test 1] SUP_FOOD_FAST actual_value={price_chk['actual_value']} USD vs ceiling={price_chk['contract_value']} USD | "
        f"New rec: {rec['supplier_name']}, ETA={rec['expected_delivery_date']}, qty={rec['qty']}, "
        f"before={rec['total_before_discount']}, after={rec['total_after_discount']}"
    )


def test_foods_3_795_unconfirmed_not_blocked():
    """2. Điều khoản PENDING -> NCC giao nhanh WARN với giá trần UNCHECKED và vẫn có thể được khuyến nghị."""
    # Đảm bảo điều khoản ở trạng thái PENDING
    confirmed_cnt = execute_sql("SELECT COUNT(*) AS cnt FROM contract_terms WHERE status = 'CONFIRMED'")[0]["cnt"]
    assert confirmed_cnt == 0

    ev = evaluate_supplier_options("FOODS_3_795", "CA_1", context={"business_date": BIZ_DATE.isoformat()})
    fast = next(s for s in ev["all_ranked_suppliers"] if s["supplier_code"] == "SUP_FOOD_FAST")
    assert fast["compliance_status"] == "WARN"
    assert any(
        c["code"] == "TERMS_UNCONFIRMED" and c["severity"] == "UNCHECKED" and "giá trần" in c["message_vi"]
        for c in fast["compliance_checks"]
    )
    rec = ev["options"][ev["recommended_option"]]
    assert rec["supplier_code"] == "SUP_FOOD_FAST"


def test_hous_cheap_no_contract(confirmed_terms):
    """3. HOUSEHOLD_1_459 @ CA_1: NCC giá rẻ (HOUSEHOLD) bị BLOCKED/NO_ACTIVE_CONTRACT, nêu HĐ-2015/HOUS-CHEAP hết hạn 31/03/2016."""
    ev = evaluate_supplier_options("HOUSEHOLD_1_459", "CA_1", context={"business_date": BIZ_DATE.isoformat()})
    cheap = next(s for s in ev["all_ranked_suppliers"] if s["supplier_code"] == "SUP_HOUS_CHEAP")
    assert cheap["compliance_status"] == "BLOCKED"
    chk = next(c for c in cheap["compliance_checks"] if c["code"] == "NO_ACTIVE_CONTRACT")
    assert chk["severity"] == "HARD"
    assert "HĐ-2015/HOUS-CHEAP" in chk["message_vi"]
    assert "31/03/2016" in chk["message_vi"]
    for opt in ev["options"].values():
        assert opt["supplier_code"] != "SUP_HOUS_CHEAP"


def test_food_bal_lead_time_mismatch(confirmed_terms):
    """4. NCC cân bằng (FOODS): LEAD_TIME_MISMATCH (HĐ/PL-SĐ01 khoản 4.1 = 5 ngày, dữ liệu = 7 ngày), lead_time_used = 7."""
    ev = evaluate_supplier_options("FOODS_3_795", "CA_1", context={"business_date": BIZ_DATE.isoformat()})
    bal = next(s for s in ev["all_ranked_suppliers"] if s["supplier_code"] == "SUP_FOOD_BAL")
    lt_chk = next(c for c in bal["compliance_checks"] if c["code"] == "LEAD_TIME_MISMATCH")
    assert lt_chk["severity"] == "SOFT"
    assert int(lt_chk["contract_value"]) == 5
    assert int(lt_chk["actual_value"]) == 7
    assert "PL-SĐ01" in str(lt_chk["contract_no"] or "")
    assert str(lt_chk["clause_no"] or "") == "4.1"
    assert bal["lead_time_used"] == 7
    assert bal["lead_time_days"] == 7
    assert bal["expected_delivery_date"] == str(BIZ_DATE + dt.timedelta(days=7))


def test_hobb_cheap_moq_150(confirmed_terms):
    """5. NCC giá rẻ (HOBBIES): MOQ_MISMATCH (HĐ 150 vs dữ liệu 100), moq_used = 150, số lượng >= 150."""
    ev = evaluate_supplier_options("HOBBIES_1_134", "TX_1", context={"business_date": BIZ_DATE.isoformat()})
    cheap = next(s for s in ev["all_ranked_suppliers"] if s["supplier_code"] == "SUP_HOBB_CHEAP")
    moq_chk = next(c for c in cheap["compliance_checks"] if c["code"] == "MOQ_MISMATCH")
    assert moq_chk["severity"] == "SOFT"
    assert int(moq_chk["contract_value"]) == 150
    assert int(moq_chk["actual_value"]) == 100
    assert cheap["moq_used"] == 150
    assert cheap["qty"] >= 150


def test_on_time_quarter_window(confirmed_terms):
    """6. Q3 theo quý Q1/2016: kiểm tra NCC giao chậm (FOODS) và NCC giả 2/4 đơn đúng hạn trong Q1/2016."""
    sid_slow = _supplier_id("SUP_FOOD_CHEAP")
    comp_slow = check_option_compliance(
        None,
        supplier_id=sid_slow,
        sku_code="FOODS_3_795",
        store_code="CA_1",
        unit_price=2.22,
        qty=149,
        data_moq=100,
        data_lead_time_days=14,
        as_of=BIZ_DATE,
    )
    ot_slow = next(c for c in comp_slow["checks"] if c["code"] == "ON_TIME_BELOW_COMMITMENT")
    assert ot_slow["severity"] == "SOFT"
    assert float(ot_slow["contract_value"]) == 90
    assert "Q1/2016" in ot_slow["message_vi"]
    print(f"\n[Test 6] SUP_FOOD_CHEAP Q1/2016 actual={ot_slow['actual_value']}% status={ot_slow['code']} ({ot_slow['severity']})")

    # Dựng NCC giả có hợp đồng + cam kết 90% + 2/4 đơn đúng hạn trong Q1/2016
    tag = uuid.uuid4().hex[:6].upper()
    sup_code = f"SUP_Q3_{tag}"
    sup_id = int(
        execute_sql(
            """INSERT INTO suppliers (code, name, category, lead_time_days, moq, payment_terms_days, is_active)
               VALUES (%(c)s, 'NCC giả Q3', 'FOODS', 5, 10, 30, TRUE) RETURNING id""",
            {"c": sup_code},
        )[0]["id"]
    )
    c_id = int(
        execute_sql(
            """INSERT INTO contracts (supplier_id, contract_no, doc_type, effective_from, effective_to,
                                      file_path, file_sha256, file_type, ingest_status)
               VALUES (%(sid)s, %(cno)s, 'CONTRACT', '2016-01-01', '2016-12-31',
                       'test.pdf', %(sha)s, 'PDF', 'READY') RETURNING id""",
            {"sid": sup_id, "cno": f"HĐ-2016/Q3-{tag}", "sha": (tag * 11)[:64]},
        )[0]["id"]
    )
    try:
        execute_sql(
            """INSERT INTO contract_terms (contract_id, term_type, value_num, unit, clause_no,
                                           source_quote, extracted_by, status)
               VALUES (%(cid)s, 'ON_TIME_RATE_PCT', 90, '%%', '4.2', 'cam kết 90%%', 'MANUAL', 'CONFIRMED')""",
            {"cid": c_id},
        )

        # Trước khi thêm PO -> chưa đủ dữ liệu trong quý (UNCHECKED)
        comp_empty = check_option_compliance(
            None,
            supplier_id=sup_id,
            sku_code="FOODS_3_795",
            store_code="CA_1",
            unit_price=1.50,
            qty=20,
            data_moq=10,
            data_lead_time_days=5,
            as_of=BIZ_DATE,
        )
        assert any(
            c["severity"] == "UNCHECKED" and "chưa đủ dữ liệu giao hàng trong quý" in c["message_vi"]
            for c in comp_empty["checks"]
        )

        # Thêm 4 đơn RECEIVED trong Q1/2016: 2 đúng hạn, 2 trễ
        po_specs = [
            ("2016-01-10", "2016-01-15", "2016-01-15"),  # đúng hạn
            ("2016-01-20", "2016-01-25", "2016-01-24"),  # đúng hạn
            ("2016-02-10", "2016-02-15", "2016-02-20"),  # trễ
            ("2016-03-10", "2016-03-15", "2016-03-22"),  # trễ
        ]
        for idx, (od, ed, rd) in enumerate(po_specs, start=1):
            execute_sql(
                """INSERT INTO purchase_orders (po_number, supplier_id, order_date, expected_date, received_date, total_value, status, source)
                   VALUES (%(pno)s, %(sid)s, %(od)s::date, %(ed)s::date, %(rd)s::date, 100.00, 'RECEIVED', 'APP')""",
                {"pno": f"PO-Q3-{tag}-{idx}", "sid": sup_id, "od": od, "ed": ed, "rd": rd},
            )

        comp_fake = check_option_compliance(
            None,
            supplier_id=sup_id,
            sku_code="FOODS_3_795",
            store_code="CA_1",
            unit_price=1.50,
            qty=20,
            data_moq=10,
            data_lead_time_days=5,
            as_of=BIZ_DATE,
        )
        ot_fake = next(c for c in comp_fake["checks"] if c["code"] == "ON_TIME_BELOW_COMMITMENT")
        assert ot_fake["severity"] == "SOFT"
        assert float(ot_fake["actual_value"]) == pytest.approx(50.0, abs=0.1)
        assert "Q1/2016" in ot_fake["message_vi"]
        assert "2/4" in ot_fake["message_vi"]
    finally:
        execute_sql("DELETE FROM purchase_orders WHERE supplier_id = %(sid)s", {"sid": sup_id})
        execute_sql("DELETE FROM contracts WHERE id = %(cid)s", {"cid": c_id})
        execute_sql("DELETE FROM suppliers WHERE id = %(sid)s", {"sid": sup_id})


def test_discount_tiers(confirmed_terms):
    """7. Chiết khấu bậc 99->0%, 100->3%, 500->6%; giá trần so trước chiết khấu; không tự tăng số lượng."""
    sid = _supplier_id("SUP_FOOD_FAST")
    # Đơn giá 1,80 USD <= trần 1,85 USD -> hợp lệ ở cả 3 mức số lượng
    c99 = check_option_compliance(
        None, supplier_id=sid, sku_code="FOODS_3_795", store_code="CA_1",
        unit_price=1.80, qty=99, data_moq=10, data_lead_time_days=3, as_of=BIZ_DATE,
    )
    assert c99["discount_pct"] == 0
    assert c99["total_before_discount"] == round(99 * 1.80, 2)
    assert c99["total_after_discount"] == c99["total_before_discount"]

    c100 = check_option_compliance(
        None, supplier_id=sid, sku_code="FOODS_3_795", store_code="CA_1",
        unit_price=1.80, qty=100, data_moq=10, data_lead_time_days=3, as_of=BIZ_DATE,
    )
    assert c100["discount_pct"] == 3
    assert c100["total_before_discount"] == 180.00
    assert c100["total_after_discount"] == round(180.00 * 0.97, 2)

    c500 = check_option_compliance(
        None, supplier_id=sid, sku_code="FOODS_3_795", store_code="CA_1",
        unit_price=1.80, qty=500, data_moq=10, data_lead_time_days=3, as_of=BIZ_DATE,
    )
    assert c500["discount_pct"] == 6
    assert c500["total_before_discount"] == 900.00
    assert c500["total_after_discount"] == round(900.00 * 0.94, 2)

    # Giá 1,90 > trần 1,85: dù qty=500 chiết khấu 6% còn 1,79 < 1,85 vẫn phải BLOCKED vì so giá TRƯỚC chiết khấu
    c_over = check_option_compliance(
        None, supplier_id=sid, sku_code="FOODS_3_795", store_code="CA_1",
        unit_price=1.90, qty=500, data_moq=10, data_lead_time_days=3, as_of=BIZ_DATE,
    )
    assert c_over["status"] == "BLOCKED"
    assert any(c["code"] == "PRICE_ABOVE_CEILING" for c in c_over["checks"])


def test_all_blocked_no_pr(confirmed_terms):
    """8. Q8: SKU chỉ có báo giá từ NCC hết hợp đồng -> recommended=None, có lý do, create_purchase_request trả lỗi."""
    tag = uuid.uuid4().hex[:6].upper()
    sku_code = f"HOUSEHOLD_9_{tag[:4]}"
    lid = _location_id("CA_1")
    sid_expired = _supplier_id("SUP_HOUS_CHEAP")

    pid = int(
        execute_sql(
            "INSERT INTO products (sku_code, name, category, unit, is_active) VALUES (%(s)s, 'SKU Blocked Test', 'HOUSEHOLD', 'pcs', TRUE) RETURNING id",
            {"s": sku_code},
        )[0]["id"]
    )
    try:
        execute_sql(
            "INSERT INTO inventory_levels (product_id, location_id, on_hand, on_order) VALUES (%(p)s, %(l)s, 0, 0)",
            {"p": pid, "l": lid},
        )
        execute_sql(
            "INSERT INTO inventory_policies (product_id, location_id, safety_days, target_cover_days, max_stock_days, default_supplier_id, lead_time_days) VALUES (%(p)s, %(l)s, 7, 21, 60, %(s)s, 14)",
            {"p": pid, "l": lid, "s": sid_expired},
        )
        execute_sql(
            """INSERT INTO supplier_quotes (supplier_id, product_id, location_id, base_unit_price, currency, lead_time_days, moq, valid_from, valid_to)
               VALUES (%(s)s, %(p)s, %(l)s, 1.20, 'USD', 14, 100, '2016-05-01', '2016-05-31')""",
            {"s": sid_expired, "p": pid, "l": lid},
        )
        execute_sql(
            """INSERT INTO demand_forecasts (run_id, product_id, location_id, forecast_date, p10, p50, p90, mean)
               SELECT (SELECT id FROM forecast_runs WHERE is_valid = TRUE ORDER BY trained_until DESC, id DESC LIMIT 1),
                      %(p)s, %(l)s, gs::date, 2.0, 4.0, 6.0, 4.0
               FROM generate_series('2016-05-23'::date, '2016-06-19'::date, interval '1 day') AS gs""",
            {"p": pid, "l": lid},
        )

        ctx: Dict[str, Any] = {
            "actor_id": _user_id("MANAGER"),
            "actor_role": "MANAGER",
            "business_date": BIZ_DATE.isoformat(),
            "risk_targets": {},
            "evaluations": {},
            "limitations_and_skipped_checks": {},
        }
        get_stock_risk(pid, lid, context=ctx)
        ev = evaluate_supplier_options(pid, lid, context=ctx)
        assert ev["recommended"] is None
        assert ev["recommended_option"] is None
        assert ev["no_valid_option_reason"]
        assert "NCC giá rẻ (HOUSEHOLD)" in ev["no_valid_option_reason"]

        pr_before = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]
        pr_res = create_purchase_request(product_id=pid, location_id=lid, summary="Thử lập phiếu khi tất cả bị chặn", context=ctx)
        assert "error" in pr_res
        pr_after = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]
        assert pr_after == pr_before
    finally:
        execute_sql("DELETE FROM demand_forecasts WHERE product_id = %(p)s", {"p": pid})
        execute_sql("DELETE FROM supplier_quotes WHERE product_id = %(p)s", {"p": pid})
        execute_sql("DELETE FROM inventory_policies WHERE product_id = %(p)s", {"p": pid})
        execute_sql("DELETE FROM inventory_levels WHERE product_id = %(p)s", {"p": pid})
        execute_sql("DELETE FROM products WHERE id = %(p)s", {"p": pid})


def test_create_pr_rejects_blocked(confirmed_terms):
    """9. S2.5: Gọi thẳng create_purchase_request với phương án BLOCKED bị từ chối, không tạo phiếu."""
    pid = _product_id("FOODS_3_795")
    lid = _location_id("CA_1")
    sid_fast = _supplier_id("SUP_FOOD_FAST")

    pr_before = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]

    # Cách 1: Truyền thẳng supplier_id BLOCKED trong context chuẩn
    ctx: Dict[str, Any] = {
        "actor_id": _user_id("MANAGER"),
        "actor_role": "MANAGER",
        "business_date": BIZ_DATE.isoformat(),
        "risk_targets": {},
        "evaluations": {},
        "limitations_and_skipped_checks": {},
    }
    get_stock_risk(pid, lid, context=ctx)
    evaluate_supplier_options(pid, lid, context=ctx)
    res1 = create_purchase_request(
        product_id=pid,
        location_id=lid,
        supplier_id=sid_fast,
        summary="Cố chọn NCC giao nhanh đang bị chặn",
        context=ctx,
    )
    assert res1.get("error") == "OPTION_BLOCKED"
    assert res1.get("status_code") == 422

    # Cách 2: Gọi legacy lines với phương án vượt giá trần
    res2 = create_purchase_request(
        lines=[{
            "product_id": pid,
            "location_id": lid,
            "supplier_id": sid_fast,
            "option_type": "FASTEST",
            "qty": 103,
            "unit_price": 1.95,
            "needed_by_date": "2016-05-25",
            "is_recommended": True,
            "reason": "Thử vượt chốt chặn",
        }],
        summary="Thử legacy blocked",
    )
    assert res2.get("error") == "OPTION_BLOCKED"
    assert res2.get("status_code") == 422

    pr_after = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]
    assert pr_after == pr_before


def test_pr_snapshot_saved(confirmed_terms):
    """10. S3.1: Phiếu mới lưu đủ tất cả phương án kể cả BLOCKED; đúng 1 is_recommended và 1 is_selected."""
    pr = _create_pr_for_foods_3_795()
    rid = int(pr["request_id"])
    try:
        opts = execute_sql(
            """SELECT o.*, s.code AS supplier_code
               FROM purchase_request_options o
               JOIN suppliers s ON s.id = o.supplier_id
               WHERE o.purchase_request_id = %(rid)s
               ORDER BY o.id ASC""",
            {"rid": rid},
        )
        assert len(opts) == 3
        blocked_opts = [o for o in opts if o["compliance_status"] == "BLOCKED"]
        assert len(blocked_opts) == 1
        assert blocked_opts[0]["supplier_code"] == "SUP_FOOD_FAST"

        rec_opts = [o for o in opts if o["is_recommended"]]
        sel_opts = [o for o in opts if o["is_selected"]]
        assert len(rec_opts) == 1
        assert len(sel_opts) == 1
        assert rec_opts[0]["id"] == sel_opts[0]["id"]
        assert rec_opts[0]["supplier_code"] != "SUP_FOOD_FAST"

        det = client.get(f"/api/purchase-requests/{rid}", headers=_auth_headers("MANAGER"))
        assert det.status_code == 200, det.text
        body = det.json()
        assert body["options_snapshot_available"] is True
        assert len(body["options"]) == 3
        assert body["option_changes"] == []
    finally:
        execute_sql("DELETE FROM purchase_requests WHERE id = %(rid)s", {"rid": rid})


def test_select_option_flow(confirmed_terms):
    """11. S3.2: MANAGER đổi sang phương án hợp lệ khác -> phiếu nhận đúng số liệu ảnh chụp, có 1 dòng lịch sử."""
    pr = _create_pr_for_foods_3_795()
    rid = int(pr["request_id"])
    try:
        det = client.get(f"/api/purchase-requests/{rid}", headers=_auth_headers("MANAGER")).json()
        opts = det["options"]
        current_sel = next(o for o in opts if o["is_selected"])
        target_opt = next(o for o in opts if not o["is_selected"] and o["compliance_status"] != "BLOCKED")

        reason_txt = "Ưu tiên đa dạng hóa nhà cung cấp theo kế hoạch quý này"
        resp = client.post(
            f"/api/purchase-requests/{rid}/select-option",
            headers=_auth_headers("MANAGER"),
            json={"option_id": target_opt["id"], "reason": reason_txt},
        )
        assert resp.status_code == 200, resp.text

        after = client.get(f"/api/purchase-requests/{rid}", headers=_auth_headers("MANAGER")).json()
        assert float(after["total_value"]) == pytest.approx(float(target_opt["total_after_discount"]), abs=0.01)

        sel_after = [o for o in after["options"] if o["is_selected"]]
        assert len(sel_after) == 1
        assert sel_after[0]["id"] == target_opt["id"]

        sel_lines = [l for l in after["lines"] if l["is_selected"]]
        assert len(sel_lines) == 1
        assert int(sel_lines[0]["supplier_id"]) == int(target_opt["supplier_id"])
        assert int(sel_lines[0]["qty"]) == int(target_opt["qty"])
        assert float(sel_lines[0]["unit_price"]) == pytest.approx(float(target_opt["unit_price"]), abs=0.01)
        assert str(sel_lines[0]["needed_by_date"]) == str(target_opt["eta_date"])

        assert len(after["option_changes"]) == 1
        chg = after["option_changes"][0]
        assert chg["from_option_id"] == current_sel["id"]
        assert chg["to_option_id"] == target_opt["id"]
        assert chg["reason"] == reason_txt
    finally:
        execute_sql("DELETE FROM purchase_requests WHERE id = %(rid)s", {"rid": rid})


def test_select_option_guards(confirmed_terms):
    """12. Kiểm đủ 403 (PURCHASER/VIEWER), 422 (BLOCKED), 422 (lý do 5 ký tự), 409 (không Nháp), 409 (phiếu cũ), 404 (option phiếu khác)."""
    pr1 = _create_pr_for_foods_3_795()
    pr2 = _create_pr_for_foods_3_795()
    rid1, rid2 = int(pr1["request_id"]), int(pr2["request_id"])
    old_draft_code = f"PR-OLD-{uuid.uuid4().hex[:6]}"
    old_draft_id = int(
        execute_sql(
            "INSERT INTO purchase_requests (code, status, total_value, currency, summary, created_by_user) VALUES (%(c)s, 'DRAFT', 100, 'USD', 'Phiếu cũ không ảnh chụp', %(u)s) RETURNING id",
            {"c": old_draft_code, "u": _user_id("MANAGER")},
        )[0]["id"]
    )
    try:
        opts1 = client.get(f"/api/purchase-requests/{rid1}", headers=_auth_headers("MANAGER")).json()["options"]
        opts2 = client.get(f"/api/purchase-requests/{rid2}", headers=_auth_headers("MANAGER")).json()["options"]

        sel1 = next(o for o in opts1 if o["is_selected"])
        valid_other1 = next(o for o in opts1 if not o["is_selected"] and o["compliance_status"] != "BLOCKED")
        blocked1 = next(o for o in opts1 if o["compliance_status"] == "BLOCKED")
        other_pr_opt = opts2[0]

        good_reason = "Lý do hợp lệ dài hơn mười ký tự"

        # 403 PURCHASER và VIEWER
        for role in ("PURCHASER", "VIEWER"):
            r = client.post(
                f"/api/purchase-requests/{rid1}/select-option",
                headers=_auth_headers(role),
                json={"option_id": valid_other1["id"], "reason": good_reason},
            )
            assert r.status_code == 403, f"role={role}: {r.status_code} {r.text}"

        # 422 phương án BLOCKED
        r_blk = client.post(
            f"/api/purchase-requests/{rid1}/select-option",
            headers=_auth_headers("MANAGER"),
            json={"option_id": blocked1["id"], "reason": good_reason},
        )
        assert r_blk.status_code == 422, r_blk.text

        # 422 lý do 5 ký tự
        r_short = client.post(
            f"/api/purchase-requests/{rid1}/select-option",
            headers=_auth_headers("MANAGER"),
            json={"option_id": valid_other1["id"], "reason": "12345"},
        )
        assert r_short.status_code == 422, r_short.text

        # 409 chọn lại đúng phương án đang chọn
        r_same = client.post(
            f"/api/purchase-requests/{rid1}/select-option",
            headers=_auth_headers("MANAGER"),
            json={"option_id": sel1["id"], "reason": good_reason},
        )
        assert r_same.status_code == 409, r_same.text

        # 404 phương án của phiếu khác
        r_404 = client.post(
            f"/api/purchase-requests/{rid1}/select-option",
            headers=_auth_headers("MANAGER"),
            json={"option_id": other_pr_opt["id"], "reason": good_reason},
        )
        assert r_404.status_code == 404, r_404.text

        # 409 phiếu cũ không có ảnh chụp
        old_det = client.get(f"/api/purchase-requests/{old_draft_id}", headers=_auth_headers("MANAGER")).json()
        assert old_det["options_snapshot_available"] is False
        r_old = client.post(
            f"/api/purchase-requests/{old_draft_id}/select-option",
            headers=_auth_headers("MANAGER"),
            json={"option_id": valid_other1["id"], "reason": good_reason},
        )
        assert r_old.status_code == 409, r_old.text
        assert "ảnh chụp" in r_old.json()["detail"].lower()

        # RAG 3B 0.2: PENDING_APPROVAL được phép đổi; sau khi APPROVED mới trả 409
        sub = client.post(f"/api/purchase-requests/{rid1}/submit", headers=_auth_headers("PURCHASER"))
        assert sub.status_code == 200
        r_pending_ok = client.post(
            f"/api/purchase-requests/{rid1}/select-option",
            headers=_auth_headers("MANAGER"),
            json={"option_id": valid_other1["id"], "reason": good_reason},
        )
        assert r_pending_ok.status_code == 200, r_pending_ok.text

        app_r = client.post(
            f"/api/purchase-requests/{rid1}/approve",
            headers=_auth_headers("MANAGER"),
            json={"reason": "Phê duyệt để kiểm tra chốt 409"},
        )
        assert app_r.status_code == 200, app_r.text
        r_approved = client.post(
            f"/api/purchase-requests/{rid1}/select-option",
            headers=_auth_headers("MANAGER"),
            json={"option_id": sel1["id"], "reason": good_reason},
        )
        assert r_approved.status_code == 409, r_approved.text
    finally:
        execute_sql("DELETE FROM request_decisions WHERE request_id IN (%(r1)s, %(r2)s, %(r3)s)", {"r1": rid1, "r2": rid2, "r3": old_draft_id})
        execute_sql("DELETE FROM purchase_requests WHERE id IN (%(r1)s, %(r2)s, %(r3)s)", {"r1": rid1, "r2": rid2, "r3": old_draft_id})


def test_no_history_neutral(confirmed_terms):
    """13. Q10: NCC mới chưa có lịch sử có điểm <= NCC cùng giá & lead time với tỉ lệ đúng hạn 95%, và no_history=True."""
    tag = uuid.uuid4().hex[:6].upper()
    sku_code = f"FOODS_9_{tag[:4]}"
    lid = _location_id("CA_1")

    pid = int(
        execute_sql(
            "INSERT INTO products (sku_code, name, category, unit, is_active) VALUES (%(s)s, 'SKU Q10 Test', 'FOODS', 'pcs', TRUE) RETURNING id",
            {"s": sku_code},
        )[0]["id"]
    )
    sup_hist_id = int(
        execute_sql(
            "INSERT INTO suppliers (code, name, category, lead_time_days, moq, payment_terms_days, is_active) VALUES (%(c)s, 'NCC có lịch sử 95%%', 'FOODS', 5, 10, 30, TRUE) RETURNING id",
            {"c": f"SUP_H95_{tag}"},
        )[0]["id"]
    )
    sup_new_id = int(
        execute_sql(
            "INSERT INTO suppliers (code, name, category, lead_time_days, moq, payment_terms_days, is_active) VALUES (%(c)s, 'NCC mới chưa lịch sử', 'FOODS', 5, 10, 30, TRUE) RETURNING id",
            {"c": f"SUP_NEW_{tag}"},
        )[0]["id"]
    )
    try:
        execute_sql(
            "INSERT INTO inventory_levels (product_id, location_id, on_hand, on_order) VALUES (%(p)s, %(l)s, 5, 0)",
            {"p": pid, "l": lid},
        )
        execute_sql(
            "INSERT INTO inventory_policies (product_id, location_id, safety_days, target_cover_days, max_stock_days, default_supplier_id, lead_time_days) VALUES (%(p)s, %(l)s, 7, 21, 60, %(s)s, 5)",
            {"p": pid, "l": lid, "s": sup_hist_id},
        )
        execute_sql(
            """INSERT INTO supplier_evaluations (supplier_id, period_start, period_end, on_time_rate, defect_rate, avg_lead_time, weights, total_score)
               VALUES (%(s)s, '2016-01-01', '2016-03-31', 0.9500, 0.0100, 5.0, '{"on_time":0.5,"defect":0.5}'::jsonb, 97.0)""",
            {"s": sup_hist_id},
        )
        for idx, sid in enumerate((sup_hist_id, sup_new_id), start=1):
            execute_sql(
                """INSERT INTO contracts (supplier_id, contract_no, doc_type, effective_from, effective_to,
                                          file_path, file_sha256, file_type, ingest_status)
                   VALUES (%(sid)s, %(cno)s, 'CONTRACT', '2016-01-01', '2016-12-31',
                           'test.pdf', %(sha)s, 'PDF', 'READY')""",
                {"sid": sid, "cno": f"HĐ-2016/Q10-{tag}-{idx}", "sha": (f"{tag}{idx}" * 10)[:64]},
            )
            execute_sql(
                """INSERT INTO supplier_quotes (supplier_id, product_id, location_id, base_unit_price, currency, lead_time_days, moq, valid_from, valid_to)
                   VALUES (%(sid)s, %(p)s, %(l)s, 2.00, 'USD', 5, 10, '2016-05-01', '2016-05-31')""",
                {"sid": sid, "p": pid, "l": lid},
            )
        execute_sql(
            """INSERT INTO demand_forecasts (run_id, product_id, location_id, forecast_date, p10, p50, p90, mean)
               SELECT (SELECT id FROM forecast_runs WHERE is_valid = TRUE ORDER BY trained_until DESC, id DESC LIMIT 1),
                      %(p)s, %(l)s, gs::date, 2.0, 4.0, 6.0, 4.0
               FROM generate_series('2016-05-23'::date, '2016-06-19'::date, interval '1 day') AS gs""",
            {"p": pid, "l": lid},
        )

        ev = evaluate_supplier_options(pid, lid, qty=50, context={"business_date": BIZ_DATE.isoformat()})
        s_hist = next(s for s in ev["all_ranked_suppliers"] if int(s["supplier_id"]) == sup_hist_id)
        s_new = next(s for s in ev["all_ranked_suppliers"] if int(s["supplier_id"]) == sup_new_id)

        assert s_hist["no_history"] is False
        assert s_new["no_history"] is True
        assert float(s_new["composite_score"]) <= float(s_hist["composite_score"])
        assert float(s_new["on_time_rate"]) < 0.95
    finally:
        execute_sql("DELETE FROM demand_forecasts WHERE product_id = %(p)s", {"p": pid})
        execute_sql("DELETE FROM supplier_quotes WHERE product_id = %(p)s", {"p": pid})
        execute_sql("DELETE FROM contracts WHERE supplier_id IN (%(s1)s, %(s2)s)", {"s1": sup_hist_id, "s2": sup_new_id})
        execute_sql("DELETE FROM supplier_evaluations WHERE supplier_id IN (%(s1)s, %(s2)s)", {"s1": sup_hist_id, "s2": sup_new_id})
        execute_sql("DELETE FROM inventory_policies WHERE product_id = %(p)s", {"p": pid})
        execute_sql("DELETE FROM inventory_levels WHERE product_id = %(p)s", {"p": pid})
        execute_sql("DELETE FROM products WHERE id = %(p)s", {"p": pid})
        execute_sql("DELETE FROM suppliers WHERE id IN (%(s1)s, %(s2)s)", {"s1": sup_hist_id, "s2": sup_new_id})


def test_import_warnings(confirmed_terms):
    """14. S4.3: Import báo giá FOODS_3_795 @ CA_1 cho NCC giao nhanh giá 1,95 -> thành công và có cảnh báo PRICE_ABOVE_CEILING."""
    # Dùng tháng 2016-07 để không ảnh hưởng báo giá tháng 05/06 hiện có, vẫn trong hiệu lực HĐ-2016/FOOD-FAST
    csv_bytes = (
        b"supplier_code,item_id,store_id,unit_cost,month,lead_time_days,moq\n"
        b"SUP_FOOD_FAST,FOODS_3_795,CA_1,1.95,2016-07,3,10\n"
    )
    try:
        resp = client.post(
            "/api/import/quotes",
            headers=_auth_headers("ADMIN"),
            files={"file": ("quotes_3a_warn.csv", io.BytesIO(csv_bytes), "text/csv")},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["rows_inserted"] == 1
        assert body["status"] == "SUCCESS"
        warnings = body.get("warnings") or []
        assert any(w["code"] == "PRICE_ABOVE_CEILING" and w["row"] == 2 for w in warnings), warnings
    finally:
        execute_sql(
            """DELETE FROM supplier_quotes
               WHERE supplier_id = (SELECT id FROM suppliers WHERE code = 'SUP_FOOD_FAST')
                 AND product_id = (SELECT id FROM products WHERE sku_code = 'FOODS_3_795')
                 AND location_id = (SELECT id FROM locations WHERE code = 'CA_1')
                 AND valid_from = DATE '2016-07-01'"""
        )


def test_acceptance_stats(confirmed_terms):
    """15. S3.5: 3 phiếu đã duyệt có ảnh chụp (2 giữ, 1 đổi) -> tỉ lệ giữ = 2/3."""
    created_ids: List[int] = []
    try:
        for idx in range(3):
            pr = _create_pr_for_foods_3_795()
            rid = int(pr["request_id"])
            created_ids.append(rid)

            if idx == 2:
                det = client.get(f"/api/purchase-requests/{rid}", headers=_auth_headers("MANAGER")).json()
                other = next(o for o in det["options"] if not o["is_selected"] and o["compliance_status"] != "BLOCKED")
                sw = client.post(
                    f"/api/purchase-requests/{rid}/select-option",
                    headers=_auth_headers("MANAGER"),
                    json={"option_id": other["id"], "reason": "Đổi sang nhà cung cấp dự phòng để tối ưu chi phí"},
                )
                assert sw.status_code == 200, sw.text

            r_sub = client.post(f"/api/purchase-requests/{rid}/submit", headers=_auth_headers("PURCHASER"))
            assert r_sub.status_code == 200, r_sub.text
            r_app = client.post(
                f"/api/purchase-requests/{rid}/approve",
                headers=_auth_headers("MANAGER"),
                json={"reason": "Phê duyệt kiểm thử thống kê"},
            )
            assert r_app.status_code == 200, r_app.text

        st_resp = client.get(
            "/api/purchase-requests/stats/recommendation-acceptance",
            headers=_auth_headers("MANAGER"),
        )
        assert st_resp.status_code == 200, st_resp.text
        st = st_resp.json()
        assert st["total_approved_with_snapshot"] == 3
        assert st["kept_count"] == 2
        assert st["changed_count"] == 1
        assert st["acceptance_rate"] == pytest.approx(2 / 3, abs=1e-4)
        assert any("nhà cung cấp dự phòng" in r["reason"] for r in st["change_reasons"])
    finally:
        if created_ids:
            execute_sql("DELETE FROM request_decisions WHERE request_id = ANY(%(ids)s)", {"ids": created_ids})
            execute_sql("DELETE FROM purchase_requests WHERE id = ANY(%(ids)s)", {"ids": created_ids})
