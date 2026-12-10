"""Bộ test RAG 4 — Phần 0 (0.1–0.4) và hỏi đáp kiểm toán phiếu đề xuất (S6)."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

import backend.core.config as config
from backend.agent.answer_slots import (
    build_answer_slots,
    build_audit_slots,
    validate_audit_answer,
    validate_duplicate_word_or_cause,
    validate_pr_created_stated,
    validate_slot_answer,
)
from backend.agent.orchestrator import run_agent
from backend.agent.tools.audit import (
    get_purchase_request_audit,
    get_supplier_compliance,
    query_purchase_requests,
)
from backend.agent.tools.stock_risk import classify_stock_risk
from backend.core.database import execute_sql
from backend.core.security import create_access_token
from backend.core.settings import invalidate_settings_cache, override_settings
from backend.main import app
from backend.scripts.make_audit_fixture import (
    FIXTURE_CHANGE_REASON,
    build_audit_fixture,
)
from backend.tests.test_agent_timeout import _FakeLLMServer, _tool_call_response

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
QUESTIONS_AUDIT_PATH = ROOT_DIR / "backend" / "eval" / "questions_audit.json"
client = TestClient(app)


def _auth_headers(role: str) -> Dict[str, str]:
    row = execute_sql(
        "SELECT id, role FROM users WHERE role = %(role)s AND is_active = TRUE ORDER BY id ASC LIMIT 1",
        {"role": role},
    )[0]
    token = create_access_token(user_id=int(row["id"]), role=row["role"])
    return {"Authorization": f"Bearer {token}"}


def _user_id(role: str) -> int:
    row = execute_sql(
        "SELECT id FROM users WHERE role = %(role)s AND is_active = TRUE ORDER BY id ASC LIMIT 1",
        {"role": role},
    )[0]
    return int(row["id"])


@pytest.fixture(scope="module")
def audit_fixture():
    """Dựng bộ phiếu mẫu S4 một lần trên DB test (procurement_test_*) và hoàn nguyên trạng thái điều khoản/phiếu sau module."""
    pending_before = [
        int(r["id"])
        for r in execute_sql("SELECT id FROM contract_terms WHERE status = 'PENDING'")
    ]
    expected = build_audit_fixture(out_path=None, write_file=False)
    created_ids = [
        int(expected["fixture_prs"][k]["id"])
        for k in ("approved_ok", "approved_warn", "approved_changed", "rejected", "pending")
    ]
    try:
        yield expected
    finally:
        if created_ids:
            execute_sql("DELETE FROM purchase_orders WHERE request_id = ANY(%(ids)s)", {"ids": created_ids})
            execute_sql("DELETE FROM request_decisions WHERE request_id = ANY(%(ids)s)", {"ids": created_ids})
            execute_sql("DELETE FROM purchase_requests WHERE id = ANY(%(ids)s)", {"ids": created_ids})
        if pending_before:
            execute_sql(
                """UPDATE contract_terms
                   SET status = 'PENDING', confirmed_by = NULL, confirmed_at = NULL
                   WHERE id = ANY(%(ids)s)""",
                {"ids": pending_before},
            )


# 1. S6.1: Mỗi bộ lọc của query_purchase_requests ra đúng tập phiếu theo dữ liệu mẫu
def test_query_filters(audit_fixture):
    prs = audit_fixture["fixture_prs"]
    q_exp = audit_fixture["queries"]

    # Lọc selected_compliance = WARN + status = APPROVED
    r_warn = query_purchase_requests(status=["APPROVED"], selected_compliance="WARN")
    assert r_warn["total_count"] == q_exp["approved_warn"]["count"]
    assert {r["code"] for r in r_warn["rows"]} == set(q_exp["approved_warn"]["codes"])
    assert prs["approved_warn"]["code"] in {r["code"] for r in r_warn["rows"]}
    assert prs["approved_changed"]["code"] in {r["code"] for r in r_warn["rows"]}
    assert prs["approved_ok"]["code"] not in {r["code"] for r in r_warn["rows"]}

    # Lọc selected_compliance = OK + status = APPROVED
    r_ok = query_purchase_requests(status=["APPROVED"], selected_compliance="OK")
    assert r_ok["total_count"] == q_exp["approved_ok"]["count"]
    assert {r["code"] for r in r_ok["rows"]} == set(q_exp["approved_ok"]["codes"])
    assert prs["approved_ok"]["code"] in {r["code"] for r in r_ok["rows"]}

    # Lọc option_changed = True
    r_chg = query_purchase_requests(option_changed=True)
    assert r_chg["total_count"] == q_exp["option_changed"]["count"]
    assert {r["code"] for r in r_chg["rows"]} == set(q_exp["option_changed"]["codes"])
    assert r_chg["rows"][0]["change_reason"] == FIXTURE_CHANGE_REASON

    # Lọc check_code = ON_TIME_BELOW_COMMITMENT + status = APPROVED
    r_chk = query_purchase_requests(status=["APPROVED"], check_code="ON_TIME_BELOW_COMMITMENT")
    assert r_chk["total_count"] == q_exp["approved_on_time_warn"]["count"]
    assert {r["code"] for r in r_chk["rows"]} == set(q_exp["approved_on_time_warn"]["codes"])

    # Lọc status = REJECTED + has_snapshot = True
    r_rej = query_purchase_requests(status=["REJECTED"], has_snapshot=True)
    assert r_rej["total_count"] == q_exp["rejected_with_snapshot"]["count"]
    assert [r["code"] for r in r_rej["rows"]] == q_exp["rejected_with_snapshot"]["codes"]

    # Lọc status = PENDING_APPROVAL + has_snapshot = True
    r_pend = query_purchase_requests(status=["PENDING_APPROVAL"], has_snapshot=True)
    assert r_pend["total_count"] == q_exp["pending_with_snapshot"]["count"]
    assert [r["code"] for r in r_pend["rows"]] == q_exp["pending_with_snapshot"]["codes"]

    # Lọc theo supplier + status = APPROVED (kiểm tra tổng số và tổng tiền khớp SQL)
    r_sup = query_purchase_requests(status=["APPROVED"], supplier="NCC giao chậm (FOODS)", limit=10)
    assert r_sup["total_count"] == q_exp["approved_SUP_FOOD_CHEAP"]["count"]
    assert r_sup["total_value_sum"] == pytest.approx(q_exp["approved_SUP_FOOD_CHEAP"]["total_value_sum"], abs=0.02)
    assert len(r_sup["rows"]) <= 10

    # Lọc theo sku + store + from_date/to_date
    today = dt.date.today().isoformat()
    r_sku = query_purchase_requests(sku="HOUSEHOLD_1_473", store="CA_1", from_date=today, to_date=today, has_snapshot=True)
    assert prs["approved_ok"]["code"] in {r["code"] for r in r_sku["rows"]}

    # Lọc has_snapshot = False trả về phiếu cũ (không gồm phiếu có ảnh chụp)
    r_leg = query_purchase_requests(has_snapshot=False, limit=5)
    assert r_leg["total_count"] == audit_fixture["db_snapshot_counts"]["without_snapshot"]
    assert all(not r["has_snapshot"] for r in r_leg["rows"])


# 2. S6.2: get_purchase_request_audit của phiếu đã đổi phương án có lịch sử đổi, source_quote, cấu hình lúc lập
def test_audit_detail(audit_fixture):
    code_chg = audit_fixture["fixture_prs"]["approved_changed"]["code"]
    detail = get_purchase_request_audit(code_chg)
    assert "error" not in detail, detail
    assert detail["code"] == code_chg
    assert detail["has_snapshot"] is True
    assert detail["option_changed"] is True
    assert len(detail["option_changes"]) == 1
    assert detail["option_changes"][0]["reason"] == FIXTURE_CHANGE_REASON
    assert detail["option_changes"][0]["to_supplier_code"] == "SUP_FOOD_CHEAP"
    assert detail["settings_version"] >= 1
    assert isinstance(detail["settings_at_creation"], dict)
    assert detail["settings_at_creation"]["version"] == detail["settings_version"]
    assert len(detail["decisions"]) >= 2  # SUBMIT + APPROVE

    sel_opt = detail["selected_option"]
    assert sel_opt is not None
    checks = sel_opt["compliance_checks"]
    assert any(c.get("source_quote") for c in checks), checks

    # Kiểm tra thêm phiếu cũ không có ảnh chụp
    code_leg = audit_fixture["fixture_prs"]["legacy"]["code"]
    leg = get_purchase_request_audit(code_leg)
    assert leg["has_snapshot"] is False
    assert leg["selected_compliance"] is None


# 3. S6.3: UNKNOWN_PR_CODE — câu có PR-20991231-0001 thì vi phạm
def test_unknown_pr_code():
    tool_hist = [
        (
            "query_purchase_requests",
            {
                "total_count": 1,
                "total_value_sum": 188.15,
                "currency": "USD",
                "legacy_excluded_count": 0,
                "rows": [
                    {
                        "code": "PR-20261206-0001",
                        "status": "APPROVED",
                        "status_vi": "Đã duyệt",
                        "sku_code": "FOODS_3_795",
                        "store_code": "CA_1",
                        "selected_supplier_name": "NCC cân bằng (FOODS)",
                        "has_snapshot": True,
                        "selected_compliance": "WARN",
                        "compliance_checks": [],
                        "total_value": 188.15,
                        "currency": "USD",
                    }
                ],
                "filters_applied": {"selected_compliance": "WARN"},
            },
        )
    ]
    slots, meta = build_audit_slots(tool_hist, user_prompt="Phiếu nào có cảnh báo hợp đồng?")
    errs = validate_audit_answer(
        "Phiếu PR-20991231-0001 có cảnh báo ({kiem_toan.pham_vi}): {kiem_toan.danh_sach}",
        slots,
        meta,
        is_slot_mode=True,
    )
    assert any("UNKNOWN_PR_CODE" in e for e in errs), errs


# 4. S6.4: LIST_INCOMPLETE — công cụ trả 3 phiếu, câu trả lời nhắc 2 phiếu thì vi phạm
def test_list_incomplete():
    rows = [
        {
            "code": f"PR-20261206-000{i}",
            "status": "APPROVED",
            "status_vi": "Đã duyệt",
            "sku_code": "FOODS_3_795",
            "store_code": "CA_1",
            "selected_supplier_name": "NCC cân bằng (FOODS)",
            "has_snapshot": True,
            "selected_compliance": "OK",
            "compliance_checks": [],
            "total_value": 100.0,
            "currency": "USD",
        }
        for i in (1, 2, 3)
    ]
    tool_hist = [
        (
            "query_purchase_requests",
            {
                "total_count": 3,
                "total_value_sum": 300.0,
                "currency": "USD",
                "legacy_excluded_count": 0,
                "rows": rows,
                "filters_applied": {},
            },
        )
    ]
    slots, meta = build_audit_slots(tool_hist, user_prompt="Liệt kê 3 phiếu đã duyệt")
    errs = validate_audit_answer(
        "Có {kiem_toan.so_phieu}: PR-20261206-0001 và PR-20261206-0002.",
        slots,
        meta,
        is_slot_mode=True,
    )
    assert any("LIST_INCOMPLETE" in e for e in errs), errs

    # Dùng {kiem_toan.danh_sach} thì đạt
    ok_errs = validate_audit_answer(
        "Có {kiem_toan.so_phieu}:\n{kiem_toan.danh_sach}",
        slots,
        meta,
        is_slot_mode=True,
    )
    assert not any("LIST_INCOMPLETE" in e for e in ok_errs), ok_errs


# 5. S6.5: COMPLIANCE_OVERCLAIM (phiếu cũ & phiếu WARN) + SCOPE_NOT_STATED
def test_compliance_overclaim_legacy():
    tool_hist = [
        (
            "get_purchase_request_audit",
            {
                "id": 100,
                "code": "PR-20261122-0015",
                "status": "APPROVED",
                "status_vi": "Đã duyệt",
                "sku_code": "FOODS_3_795",
                "store_code": "CA_1",
                "total_value": 148.20,
                "currency": "USD",
                "has_snapshot": False,
                "selected_compliance": None,
                "selected_supplier_name": "NCC cân bằng (FOODS)",
                "settings_version": 1,
                "options": [],
                "option_changes": [],
                "decisions": [],
            },
        )
    ]
    slots, meta = build_audit_slots(tool_hist, user_prompt="Phiếu PR-20261122-0015 có tuân thủ hợp đồng không?")

    errs_leg = validate_audit_answer(
        "Phiếu PR-20261122-0015 (phiếu cũ) tuân thủ hợp đồng ({kiem_toan.pham_vi}).",
        slots,
        meta,
        is_slot_mode=True,
    )
    assert any("COMPLIANCE_OVERCLAIM" in e for e in errs_leg), errs_leg

    errs_scope = validate_audit_answer(
        "Kết quả kiểm toán: {kiem_toan.chi_tiet}.",
        slots,
        meta,
        is_slot_mode=True,
    )
    assert any("SCOPE_NOT_STATED" in e for e in errs_scope), errs_scope

    # Câu hợp lệ: có {kiem_toan.pham_vi} và {kiem_toan.chi_tiet}, không nói tuân thủ
    errs_ok = validate_audit_answer(
        "Kết quả kiểm toán ({kiem_toan.pham_vi}): {kiem_toan.chi_tiet}.",
        slots,
        meta,
        is_slot_mode=True,
    )
    assert errs_ok == [], errs_ok


# 6a. S6.6 (Phần 0.1): PR_CREATED_NOT_STATED cho cả MODEL_SLOTS và MODEL
def test_pr_created_not_stated():
    tool_hist = [
        (
            "get_stock_risk",
            {
                "sku_code": "FOODS_3_901",
                "store_code": "CA_1",
                "on_hand": 3,
                "on_order": 0,
                "net_inventory": 3,
                "days_of_cover": 1.0,
                "reorder_point": 14.9,
                "order_up_to": 98.0,
                "risk_level": "HIGH",
                "risk_type": "SHORTAGE",
                "risk_reason": {"code": "NET_LE_ROP", "text": "Cao vì tổng tồn 3 ≤ điểm đặt hàng lại 14,9"},
                "recommended_qty": 98,
            },
        ),
        (
            "create_purchase_request",
            {
                "code": "PR-20261206-0001",
                "status": "DRAFT",
                "qty": 98,
                "total_value": 210.70,
                "currency": "USD",
            },
        ),
    ]
    slots, opt_sids = build_answer_slots(tool_hist, created_pr_code="PR-20261206-0001", has_pr_intent=True)

    # Thiếu {phieu.ma} và dùng câu điều kiện "Nếu thiếu hàng, sẽ lập phiếu" -> vi phạm PR_CREATED_NOT_STATED
    bad_slot = "Mức rủi ro {rui_ro.muc} do {rui_ro.ly_do}. Nếu thiếu hàng, sẽ lập phiếu đề xuất cho FOODS_3_901."
    errs_slot = validate_slot_answer(bad_slot, slots, opt_sids, has_created_pr=True)
    assert any("PR_CREATED_NOT_STATED" in e for e in errs_slot), errs_slot

    # Chế độ MODEL: có mã phiếu nhưng viết "có thể lập phiếu" -> vi phạm
    errs_model = validate_pr_created_stated(
        "Có thể lập phiếu PR-20261206-0001 cho FOODS_3_901.",
        "Có thể lập phiếu PR-20261206-0001 cho FOODS_3_901.",
        created_pr_code="PR-20261206-0001",
        is_slot_mode=False,
    )
    assert any("PR_CREATED_NOT_STATED" in e for e in errs_model), errs_model

    # Câu hợp lệ
    ok_errs = validate_pr_created_stated(
        "Đã lập phiếu {phieu.ma} ở trạng thái {phieu.trang_thai}.",
        "Đã lập phiếu PR-20261206-0001 ở trạng thái Nháp.",
        created_pr_code="PR-20261206-0001",
        is_slot_mode=True,
    )
    assert ok_errs == [], ok_errs


# 6b. S6.6 (Phần 0.2): rui_ro.ly_do không lặp tên mức & validator bắt "Cao do Cao" / "Cao vì Cao"
def test_dup_level_phrase():
    tool_hist = [
        (
            "get_stock_risk",
            {
                "sku_code": "FOODS_3_901",
                "store_code": "CA_1",
                "on_hand": 3,
                "on_order": 0,
                "net_inventory": 3,
                "days_of_cover": 1.0,
                "reorder_point": 14.9,
                "risk_level": "HIGH",
                "risk_type": "SHORTAGE",
                "risk_reason": {"code": "NET_LE_ROP", "text": "Cao vì tổng tồn 3 ≤ điểm đặt hàng lại 14,9"},
            },
        )
    ]
    slots, _ = build_answer_slots(tool_hist)
    ly_do_val = slots["rui_ro.ly_do"]["value"]
    assert not ly_do_val.lower().startswith(("cao", "trung bình", "thấp", "an toàn", "dư")), ly_do_val
    assert ly_do_val.startswith("tổng tồn 3"), ly_do_val

    assert validate_duplicate_word_or_cause("Mức rủi ro Cao do Cao vì tổng tồn 3 ≤ 14,9.")
    assert validate_duplicate_word_or_cause("Mức rủi ro Trung bình vì Trung bình tổng tồn thấp.")
    assert validate_duplicate_word_or_cause("Mức rủi ro Cao do tổng tồn 3 ≤ 14,9.") == []


# 7. S6.7 (Phần 0.3): min_reason_chars = 5, đổi phương án với lý do 6 ký tự thành công đầu-cuối trên DB
def test_reason_min5_db(audit_fixture):
    admin_hdr = _auth_headers("ADMIN")
    mgr_hdr = _auth_headers("MANAGER")
    pr_pending_id = int(audit_fixture["fixture_prs"]["pending"]["id"])

    try:
        r_set = client.put(
            "/api/settings",
            headers=admin_hdr,
            json={
                "changes": {"approval.min_reason_chars": 5},
                "reason": "Kiểm thử Phần 0.3 giảm độ dài lý do tối thiểu xuống 5 ký tự",
                "rescan": False,
            },
        )
        assert r_set.status_code == 200, r_set.text
        invalidate_settings_cache()

        det = client.get(f"/api/requests/{pr_pending_id}", headers=mgr_hdr).json()
        orig_opt = next(o for o in det["options"] if o["is_selected"])
        alt_opt = next(o for o in det["options"] if not o["is_selected"] and o["compliance_status"] != "BLOCKED")

        six_char_reason = "Gấp 6k"
        assert len(six_char_reason) == 6
        r_chg = client.post(
            f"/api/requests/{pr_pending_id}/select-option",
            headers=mgr_hdr,
            json={"option_id": int(alt_opt["id"]), "reason": six_char_reason},
        )
        assert r_chg.status_code == 200, r_chg.text

        # Hoàn lại phương án cũ và dọn bản ghi đổi thử để không ảnh hưởng fixture
        execute_sql(
            "DELETE FROM purchase_request_option_changes WHERE purchase_request_id = %(pid)s AND reason = %(r)s",
            {"pid": pr_pending_id, "r": six_char_reason},
        )
        execute_sql(
            "UPDATE purchase_request_options SET is_selected = FALSE WHERE purchase_request_id = %(pid)s",
            {"pid": pr_pending_id},
        )
        execute_sql(
            "UPDATE purchase_request_options SET is_selected = TRUE WHERE id = %(oid)s",
            {"oid": int(orig_opt["id"])},
        )
    finally:
        client.post(
            "/api/settings/reset",
            headers=admin_hdr,
            json={"keys": ["approval.min_reason_chars"], "reason": "Khôi phục mặc định sau kiểm thử 0.3", "rescan": False},
        )
        invalidate_settings_cache()


# 8. S6.8: Sau khi chạy đủ 15 câu kiểm toán, số dòng các bảng phiếu, phương án và duyệt không đổi
def test_audit_tools_read_only(audit_fixture):
    def _counts() -> Dict[str, int]:
        tables = (
            "purchase_requests",
            "purchase_request_lines",
            "purchase_request_options",
            "purchase_request_option_changes",
            "request_decisions",
        )
        return {t: int(execute_sql(f"SELECT COUNT(*)::int AS c FROM {t}")[0]["c"]) for t in tables}

    before = _counts()
    questions = json.loads(QUESTIONS_AUDIT_PATH.read_text(encoding="utf-8"))
    assert len(questions) == 15

    prs = audit_fixture["fixture_prs"]
    tool_plan = {
        "A01": ("query_purchase_requests", {"status": ["APPROVED"], "selected_compliance": "WARN"}),
        "A02": ("query_purchase_requests", {"status": ["APPROVED"], "check_code": "ON_TIME_BELOW_COMMITMENT"}),
        "A03": ("query_purchase_requests", {"status": ["APPROVED"], "selected_compliance": "WARN"}),
        "A04": ("query_purchase_requests", {"option_changed": True}),
        "A05": ("query_purchase_requests", {"option_changed": True}),
        "A06": ("query_purchase_requests", {"status": ["APPROVED"], "option_changed": True}),
        "A07": ("get_purchase_request_audit", {"code": prs["approved_warn"]["code"]}),
        "A08": ("get_purchase_request_audit", {"code": prs["approved_ok"]["code"]}),
        "A09": ("get_purchase_request_audit", {"code": prs["legacy"]["code"]}),
        "A10": ("get_supplier_compliance", {}),
        "A11": ("get_supplier_compliance", {"supplier": "NCC giao nhanh (FOODS)"}),
        "A12": ("get_supplier_compliance", {"supplier": "NCC giá rẻ (HOBBIES)"}),
        "A13": ("query_purchase_requests", {"status": ["APPROVED"], "supplier": "NCC giao chậm (FOODS)"}),
        "A14": ("query_purchase_requests", {"status": ["APPROVED"], "supplier": "NCC cân bằng (FOODS)"}),
        "A15": ("query_purchase_requests", {"status": ["APPROVED"], "supplier": "NCC cân bằng (HOUSEHOLD)"}),
    }

    old_base = config.OLLAMA_BASE_URL
    try:
        for q in questions:
            t_name, t_args = tool_plan[q["id"]]
            prompt = (
                q["prompt"]
                .replace("{APPROVED_OK_CODE}", prs["approved_ok"]["code"])
                .replace("{APPROVED_WARN_CODE}", prs["approved_warn"]["code"])
                .replace("{LEGACY_CODE}", prs["legacy"]["code"])
            )
            slot_reply = (
                "Kết quả kiểm toán ({kiem_toan.pham_vi}): {kiem_toan.chi_tiet}."
                if t_name == "get_purchase_request_audit"
                else (
                    "Đối chiếu ({kiem_toan.pham_vi}):\n{kiem_toan.danh_sach_ncc}"
                    if t_name == "get_supplier_compliance"
                    else "Có {kiem_toan.so_phieu} (tổng {kiem_toan.tong_tien}; {kiem_toan.pham_vi}):\n{kiem_toan.danh_sach}"
                )
            )
            responses = [
                _tool_call_response(f"c_{q['id']}", t_name, t_args),
                {
                    "id": f"chatcmpl-{q['id']}",
                    "object": "chat.completion",
                    "created": 1700000000,
                    "model": config.LLM_MODEL,
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": slot_reply}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
                },
            ]
            with _FakeLLMServer(lambda idx, _p, _e, rs=responses: rs[min(idx - 1, len(rs) - 1)]) as srv:
                config.OLLAMA_BASE_URL = srv.base_url
                res = run_agent(
                    prompt=prompt,
                    user_id=_user_id(q["role"]),
                    user_role=q["role"],
                )
            assert res["status"] == "SUCCEEDED", (q["id"], res)
            assert res["purchase_request_code"] is None, (q["id"], res)
            assert res["final_answer"], (q["id"], res)
    finally:
        config.OLLAMA_BASE_URL = old_base

    after = _counts()
    assert after == before, (before, after)


# Phần 0.4 + F2: thông số alerts.medium_rop_multiplier và API lookup-codes
def test_medium_rop_multiplier_and_lookup_codes(audit_fixture):
    admin_hdr = _auth_headers("ADMIN")
    viewer_hdr = _auth_headers("VIEWER")

    # Validation: medium_rop_multiplier >= warning_rop_multiplier (1.5) -> 422
    r_bad = client.put(
        "/api/settings",
        headers=admin_hdr,
        json={
            "changes": {"alerts.medium_rop_multiplier": 1.6},
            "reason": "Kiểm tra ràng buộc medium_rop < warning_rop",
            "rescan": False,
        },
    )
    assert r_bad.status_code == 422, r_bad.text
    assert "alerts.medium_rop_multiplier" in (r_bad.json().get("detail") or {}).get("errors", {})

    # Đổi tạm qua override_settings: ROP=10, net=13.5 -> mặc định 1.3 là LOW, nâng 1.4 thành MEDIUM
    assert classify_stock_risk(13.5, 13.5, 10.0, 10.0, 3.0, 1.0)[0] == "LOW"
    with override_settings({"alerts.medium_rop_multiplier": 1.4}):
        assert classify_stock_risk(13.5, 13.5, 10.0, 10.0, 3.0, 1.0)[0] == "MEDIUM"

    # Dashboard store-summary trả về medium_rop_multiplier
    r_dash = client.get("/api/dashboard/store-summary", headers=viewer_hdr)
    assert r_dash.status_code == 200
    assert r_dash.json()["thresholds"]["medium_rop_multiplier"] == pytest.approx(1.3, abs=1e-6)

    # API tra cứu mã phiếu cho F2
    code_ok = audit_fixture["fixture_prs"]["approved_ok"]["code"]
    id_ok = int(audit_fixture["fixture_prs"]["approved_ok"]["id"])
    r_lk = client.get(f"/api/requests/lookup-codes?codes={code_ok},PR-20991231-9999", headers=viewer_hdr)
    assert r_lk.status_code == 200
    items = r_lk.json()["items"]
    assert items.get(code_ok) == id_ok
    assert "PR-20991231-9999" not in items


# 9. S6.9 (LLM): "Những phiếu nào quản lý đổi phương án so với Agent?" chạy 3 lần, đúng mã phiếu và lý do
@pytest.mark.llm
def test_llm_audit_changed_options(audit_fixture):
    expected_code = audit_fixture["fixture_prs"]["approved_changed"]["code"]
    viewer_id = _user_id("VIEWER")
    for run_idx in range(3):
        res = run_agent(
            prompt="Những phiếu nào quản lý đổi phương án so với Agent? Lý do là gì?",
            user_id=viewer_id,
            user_role="VIEWER",
        )
        assert res["status"] == "SUCCEEDED", (run_idx, res)
        assert res["purchase_request_code"] is None, (run_idx, res)
        ans = res.get("final_answer") or ""
        assert expected_code in ans, (run_idx, expected_code, ans)
        assert FIXTURE_CHANGE_REASON in ans, (run_idx, FIXTURE_CHANGE_REASON, ans)
