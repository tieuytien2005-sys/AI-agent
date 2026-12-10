"""Bộ test Fix 4B — Tổng tiền 2 phạm vi (all / with_snapshot), chặn has_snapshot tự bịa và câu chữ kiểm toán."""
from __future__ import annotations

import pytest

import backend.core.config as config
from backend.agent.answer_slots import (
    build_audit_slots,
    validate_audit_answer,
    validate_duplicate_word_or_cause,
    validate_slot_answer,
    validate_supplier_names_in_audit,
)
from backend.agent.orchestrator import run_agent, sanitize_audit_tool_args
from backend.agent.tools.audit import query_purchase_requests
from backend.core.database import execute_sql
from backend.scripts.make_audit_fixture import build_audit_fixture
from backend.tests.test_agent_timeout import _FakeLLMServer, _tool_call_response


@pytest.fixture(scope="module")
def fix4b_fixture():
    """Dựng bộ dữ liệu mẫu RAG 4 một lần trên DB test (procurement_test_*) và hoàn nguyên sau module."""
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


def _user_id(role: str) -> int:
    row = execute_sql(
        "SELECT id FROM users WHERE role = %(r)s AND is_active = TRUE ORDER BY id ASC LIMIT 1",
        {"r": role},
    )[0]
    return int(row["id"])


# 1. S1: query_purchase_requests luôn trả cả `all` và `with_snapshot`
def test_total_both_scopes(fix4b_fixture):
    res = query_purchase_requests(status=["APPROVED"], supplier="NCC cân bằng (HOUSEHOLD)")
    assert "all" in res and "with_snapshot" in res, res
    assert res["all"]["count"] == 189
    assert res["all"]["total_value_sum"] == pytest.approx(24202.51, abs=0.02)
    assert res["with_snapshot"]["count"] == 1
    assert res["with_snapshot"]["total_value_sum"] == pytest.approx(169.01, abs=0.02)

    # Kể cả khi truyền has_snapshot=True, trường `all` vẫn giữ đủ tổng toàn bộ (189 / 24.202,51)
    res_snap = query_purchase_requests(
        status=["APPROVED"], supplier="NCC cân bằng (HOUSEHOLD)", has_snapshot=True
    )
    assert res_snap["all"]["count"] == 189
    assert res_snap["all"]["total_value_sum"] == pytest.approx(24202.51, abs=0.02)
    assert res_snap["with_snapshot"]["count"] == 1
    assert res_snap["with_snapshot"]["total_value_sum"] == pytest.approx(169.01, abs=0.02)


# 2. S1: Orchestrator bỏ has_snapshot khi câu hỏi không yêu cầu lọc ảnh chụp; giữ khi câu hỏi nêu rõ
def test_has_snapshot_dropped_without_intent(fix4b_fixture):
    a15_prompt = "Tổng tiền các phiếu đã duyệt của NCC cân bằng (HOUSEHOLD) là bao nhiêu?"
    cleaned, notes = sanitize_audit_tool_args(
        "query_purchase_requests",
        {"status": ["APPROVED"], "supplier": "NCC cân bằng (HOUSEHOLD)", "has_snapshot": True},
        a15_prompt,
    )
    assert "has_snapshot" not in cleaned
    assert notes and "has_snapshot" in notes[0]

    # Câu hỏi nêu rõ "có kiểm tra hợp đồng" -> giữ nguyên has_snapshot
    snap_prompt = "Phiếu nào có kiểm tra hợp đồng của NCC cân bằng (HOUSEHOLD) đã được duyệt?"
    kept, kept_notes = sanitize_audit_tool_args(
        "query_purchase_requests",
        {"status": ["APPROVED"], "supplier": "NCC cân bằng (HOUSEHOLD)", "has_snapshot": True},
        snap_prompt,
    )
    assert kept.get("has_snapshot") is True
    assert kept_notes == []

    # Kiểm thử đầu-cuối qua run_agent với FakeLLM truyền has_snapshot=True trên câu A15
    old_base = config.OLLAMA_BASE_URL
    try:
        responses = [
            _tool_call_response(
                "c_a15",
                "query_purchase_requests",
                {"status": ["APPROVED"], "supplier": "NCC cân bằng (HOUSEHOLD)", "has_snapshot": True},
            ),
            {
                "id": "chatcmpl-a15",
                "object": "chat.completion",
                "created": 1700000000,
                "model": config.LLM_MODEL,
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "Tổng hợp phiếu đã duyệt của {kiem_toan.ten_ncc}: {kiem_toan.tong_hop}.\n{kiem_toan.danh_sach}",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 50, "completion_tokens": 25, "total_tokens": 75},
            },
        ]
        with _FakeLLMServer(lambda idx, _p, _e, rs=responses: rs[min(idx - 1, len(rs) - 1)]) as srv:
            config.OLLAMA_BASE_URL = srv.base_url
            res = run_agent(
                prompt=a15_prompt,
                user_id=_user_id("VIEWER"),
                user_role="VIEWER",
            )
        assert res["status"] == "SUCCEEDED", res
        assert any("has_snapshot" in n for n in (res.get("notes") or [])), res
        ans = res["final_answer"] or ""
        assert "189" in ans and "24.202,51" in ans and "169,01" in ans, ans
    finally:
        config.OLLAMA_BASE_URL = old_base


# 3. S1: TOTAL_SCOPE_MISMATCH — câu A15 lượt 2 nguyên văn (chỉ nêu 1 phiếu / 169,01 USD) bị chặn
def test_total_scope_mismatch():
    a15_prompt = "Tổng tiền các phiếu đã duyệt của NCC cân bằng (HOUSEHOLD) là bao nhiêu?"
    tool_hist = [
        (
            "query_purchase_requests",
            {
                "total_count": 189,
                "total_value_sum": 24202.51,
                "all": {"count": 189, "total_value_sum": 24202.51},
                "with_snapshot": {"count": 1, "total_value_sum": 169.01},
                "currency": "USD",
                "legacy_excluded_count": 0,
                "rows": [
                    {
                        "code": "PR-20261207-0001",
                        "status": "APPROVED",
                        "status_vi": "Đã duyệt",
                        "sku_code": "HOUSEHOLD_1_473",
                        "store_code": "CA_1",
                        "selected_supplier_name": "NCC cân bằng (HOUSEHOLD)",
                        "has_snapshot": True,
                        "selected_compliance": "OK",
                        "compliance_checks": [],
                        "total_value": 169.01,
                        "currency": "USD",
                    }
                ],
                "filters_applied": {"status": ["APPROVED"], "supplier": "NCC cân bằng (HOUSEHOLD)"},
            },
        )
    ]
    slots, meta = build_audit_slots(tool_hist, user_prompt=a15_prompt)
    assert "189 phiếu, tổng 24.202,51 USD; trong đó 1 phiếu (169,01 USD)" in slots["kiem_toan.tong_hop"]["value"]

    # Câu A15 lượt 2 nguyên văn (chỉ nêu số with_snapshot 1 phiếu / 169,01 USD) -> vi phạm TOTAL_SCOPE_MISMATCH
    bad_a15_run2 = (
        "Tổng tiền các phiếu đã duyệt của NCC cân bằng (HOUSEHOLD) là 169,01 USD trên 1 phiếu:\n"
        "- PR-20261207-0001 (Đã duyệt) — HOUSEHOLD_1_473 @ CA_1 — NCC cân bằng (HOUSEHOLD) — trạng thái hợp đồng OK — 169,01 USD"
    )
    errs = validate_audit_answer(bad_a15_run2, slots, meta, user_prompt=a15_prompt, is_slot_mode=False)
    assert any("TOTAL_SCOPE_MISMATCH" in e for e in errs), errs

    # Dùng {kiem_toan.tong_hop} -> hợp lệ
    ok_errs = validate_audit_answer(
        "Tổng hợp phiếu đã duyệt của {kiem_toan.ten_ncc}: {kiem_toan.tong_hop}.\n{kiem_toan.danh_sach}",
        slots,
        meta,
        user_prompt=a15_prompt,
        is_slot_mode=True,
    )
    assert ok_errs == [], ok_errs


# 4. S2.1: Lặp từ liên tiếp toàn cục ("1 phiếu phiếu")
def test_dup_word_global():
    errs_dup = validate_duplicate_word_or_cause("Tìm thấy 1 phiếu phiếu có cảnh báo đổi phương án.")
    assert any("CONSECUTIVE_DUP_WORD" in e for e in errs_dup), errs_dup

    # validate_slot_answer (không có du_bao.cach) cũng bắt lặp từ liên tiếp
    slots_min = {"ton.tai_kho": {"value": "5 đv", "desc": "tồn tại kho"}}
    errs_slot_dup = validate_slot_answer("Tồn kho kho hiện còn {ton.tai_kho}.", slots_min)
    assert any("CONSECUTIVE_DUP_WORD" in e for e in errs_slot_dup), errs_slot_dup


# 5. S2.3: Tên NCC rút gọn ("NCC FOODS") vi phạm SUPPLIER_NAME_INVALID
def test_supplier_name_invalid():
    errs_sup_bad = validate_supplier_names_in_audit("Tổng giá trị phiếu đã duyệt với NCC FOODS là 18.649,56 USD.")
    assert any("SUPPLIER_NAME_INVALID" in e for e in errs_sup_bad), errs_sup_bad

    errs_sup_short = validate_supplier_names_in_audit("Phiếu đổi sang NCC giao chậm do giá thấp.")
    assert any("SUPPLIER_NAME_INVALID" in e for e in errs_sup_short), errs_sup_short

    # Tên NCC đầy đủ khớp suppliers.name và cụm danh từ chung ("NCC nào", "NCC chọn:") -> hợp lệ
    assert validate_supplier_names_in_audit("Tổng giá trị phiếu đã duyệt với NCC giao chậm (FOODS) là 18.649,56 USD.") == []
    assert validate_supplier_names_in_audit("NCC nào đang lệch dữ liệu: NCC cân bằng (FOODS) và NCC giá rẻ (HOBBIES).") == []
