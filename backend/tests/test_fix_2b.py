"""Bộ 9 test Fix 2B (S1–S6): 8 test không cần mô hình + 1 test @pytest.mark.llm."""
from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any, Dict

import httpx
import pytest

import backend.core.config as config
from backend.agent.answer_slots import (
    _strip_accents_lower,
    build_contract_prompt_instruction,
    build_viewer_pr_fallback,
    format_sufficient_stock_reason,
    question_asks_amendment,
    validate_contract_answer,
    validate_duplicate_sentence,
    validate_risk_claim_conflict,
)
from backend.agent.orchestrator import build_server_fallback_answer, run_agent
from backend.agent.tools.contract_clauses import (
    _has_vietnamese_diacritics,
    compute_topic_hits,
    extract_topic_terms,
    is_topic_covered,
)
from backend.core.database import execute_sql

ROOT_DIR = Path(__file__).resolve().parent.parent.parent


def _ollama_ok() -> bool:
    try:
        execute_sql("SELECT 1;")
        r = httpx.get(f"{config.OLLAMA_BASE_URL.rstrip('/')}/models", timeout=2.0)
        return r.status_code == 200
    except Exception:
        return False


def test_p5_conflict_detected():
    """1 (S1, S2). Câu P5 nguyên văn (rủi ro Cao) vi phạm cả RISK_CLAIM_CONFLICT và DUPLICATE_SENTENCE."""
    p5_bad = (
        "Dự báo nhu cầu cho FOODS_3_795 tại CA_1 là 22,9 đv (7 ngày, 23/05–29/05/2016). "
        "Mức rủi ro tồn kho là Cao, tồn tại kho chỉ đủ 0,3 ngày (< 2 ngày). "
        "Tuy nhiên, do tồn kho hiện tại đủ đáp ứng nhu cầu dự báo trong khoảng thời gian tới, hệ thống không lập phiếu. "
        "Lý do hệ thống không lập phiếu là Tài khoản Quan sát chỉ được xem, không lập phiếu. "
        "Tài khoản Quan sát chỉ được xem, không có quyền lập phiếu."
    )
    rk_high = {"risk_type": "SHORTAGE", "risk_level": "HIGH", "recommended_qty": 103, "net_inventory": 1, "order_up_to": 104.0}
    conflict_errs = validate_risk_claim_conflict(p5_bad, rk_high)
    assert any(e.startswith("RISK_CLAIM_CONFLICT:") for e in conflict_errs), conflict_errs

    dup_errs = validate_duplicate_sentence(p5_bad)
    assert any(e.startswith("DUPLICATE_SENTENCE:") for e in dup_errs), dup_errs


def test_viewer_template():
    """2 (S1). Mẫu server VIEWER có câu từ chối đúng 1 lần, có 'rủi ro Cao', không có 'đủ đáp ứng'."""
    rk = {
        "sku_code": "FOODS_3_795",
        "store_code": "CA_1",
        "on_hand": 1,
        "days_of_cover": 0.3,
        "risk_level": "HIGH",
        "risk_type": "SHORTAGE",
    }
    tpl = build_viewer_pr_fallback(rk)
    assert _strip_accents_lower(tpl).count("chi duoc xem") == 1, tpl
    assert "rủi ro Cao" in tpl, tpl
    assert "đủ đáp ứng" not in tpl.lower(), tpl
    assert validate_risk_claim_conflict(tpl, rk) == []
    assert validate_duplicate_sentence(tpl) == []

    # Kiểm qua build_server_fallback_answer
    fb = build_server_fallback_answer([("get_stock_risk", rk)], is_viewer=True, has_pr_intent=True)
    assert fb == tpl


def test_p4_list_not_duplicate():
    """3 (S2). Câu P4 dạng danh sách (nguyên văn trong bench_gp_p0.json) KHÔNG vi phạm DUPLICATE_SENTENCE."""
    p0_path = ROOT_DIR / "docs" / "evidence" / "RAG_2" / "bench_gp_p0.json"
    if p0_path.exists():
        data = json.loads(p0_path.read_text(encoding="utf-8"))
        p4_ans = next(r["final_answer"] for r in data["results"] if r["code"] == "P4")
    else:
        p4_ans = (
            "Phương án khuyến nghị: NCC giao nhanh (FOODS)\n"
            "- Thời gian giao: 3 ngày\n"
            "- Đơn giá: 1,89 USD\n"
            "- Tổng tiền: 194,67 USD (103 đv)\n"
            "- Ngày giao dự kiến: 25/05/2016\n"
            "- Điểm tổng hợp: 76,51/100\n\n"
            "Phương án giao nhanh nhất: NCC giao nhanh (FOODS)\n"
            "- Thời gian giao: 3 ngày\n"
            "- Đơn giá: 1,89 USD\n"
            "- Tổng tiền: 194,67 USD (103 đv)\n"
            "- Ngày giao dự kiến: 25/05/2016\n"
            "- Điểm tổng hợp: 76,51/100"
        )
    assert validate_duplicate_sentence(p4_ans) == [], p4_ans


def test_p2_reason_no_repeat():
    """4 (S3). Câu P2 ghép xong KHÔNG chứa 'chưa cần đặt', có 'vẫn trên ngưỡng cảnh báo (1,5 × ROP = 17,1 đv)'."""
    p2_rk = {
        "sku_code": "FOODS_3_706",
        "store_code": "TX_1",
        "on_hand": 66,
        "on_order": 0,
        "net_inventory": 66,
        "days_of_cover": 26.2,
        "projected_stockout_date": "2016-06-17",
        "risk_level": "NONE",
        "risk_type": "NONE",
        "reorder_point": 11.4,
        "order_up_to": 81.9,
        "recommended_qty": 0,
    }
    reason = format_sufficient_stock_reason(p2_rk)
    assert reason == "tổng tồn 66 đv vẫn trên ngưỡng cảnh báo (1,5 × ROP = 17,1 đv)"
    assert "chưa cần đặt" not in reason

    full_msg = build_server_fallback_answer([("get_stock_risk", p2_rk)])
    assert "Không cần đặt thêm vì tổng tồn 66 đv vẫn trên ngưỡng cảnh báo (1,5 × ROP = 17,1 đv)." in full_msg
    assert "chưa cần đặt" not in full_msg
    assert "đã đủ" not in full_msg


def test_k5_word_boundary_d02():
    """5 (S4). D02 ('tre hang thi bi phat sao, ncc giao nhanh household') trích 4.1 HOUS-FAST -> topic_covered=False."""
    q_d02 = "tre hang thi bi phat sao, ncc giao nhanh household"
    terms = extract_topic_terms(q_d02)
    c41_text = (
        "Khoản 4.1. Thời gian giao hàng không quá 3 ngày kể từ ngày Bên B xác nhận đơn. "
        "Trường hợp phát sinh trở ngại vận tải nội địa làm ảnh hưởng tiến độ đã xác nhận, "
        "Bên B có nghĩa vụ thông báo ngay cho bộ phận thu mua của Bên A để phối hợp điều chỉnh lịch tiếp nhận kho."
    )
    ha = _has_vietnamese_diacritics(q_d02)
    assert ha is False
    hits = compute_topic_hits(c41_text, terms, query_has_accents=ha)
    assert hits == [], f"'phat' không được khớp 'phát sinh': terms={terms}, hits={hits}"
    assert is_topic_covered([{"text": c41_text, "topic_hits": hits}], terms, query_has_accents=ha) is False


def test_k5_all_terms_d04():
    """6 (S4). D04 ('tra tien cho ncc can bang hobbies han may ngay') trích 4.1 HOBB-BAL -> topic_covered=False."""
    q_d04 = "tra tien cho ncc can bang hobbies han may ngay"
    terms = extract_topic_terms(q_d04)
    assert "ngay" not in terms and "han" not in terms and "may" not in terms, terms
    c41_text = "Khoản 4.1. Thời gian giao hàng không quá 7 ngày kể từ ngày Bên B xác nhận đơn."
    ha = _has_vietnamese_diacritics(q_d04)
    hits = compute_topic_hits(c41_text, terms, query_has_accents=ha)
    assert hits == [], f"D04 không được khớp 4.1: terms={terms}, hits={hits}"
    assert is_topic_covered([{"text": c41_text, "topic_hits": hits}], terms, query_has_accents=ha) is False


def test_k5_keeps_true_positive():
    """7 (S4). A02 (trích 7.1, 'phạt', 'trễ') và A16 (trích 3.2) vẫn topic_covered=True."""
    q_a02 = "Phạt giao trễ của NCC giao nhanh (FOODS) thế nào?"
    t_a02 = extract_topic_terms(q_a02)
    c71_text = "Khoản 7.1. Giao hàng trễ: Bên B chịu phạt 0,5% giá trị phần hàng giao trễ cho mỗi ngày trễ, tổng mức phạt không quá 8% giá trị đơn hàng."
    assert is_topic_covered([{"text": c71_text}], t_a02, query_has_accents=True) is True

    q_a16 = "NCC cân bằng (FOODS) phải xác nhận đơn hàng trong bao lâu?"
    t_a16 = extract_topic_terms(q_a16)
    c32_text = "Khoản 3.2. Bên A gửi đơn đặt hàng qua hệ thống hoặc email; Bên B xác nhận trong vòng 24 giờ."
    assert is_topic_covered([{"text": c32_text}], t_a16, query_has_accents=True) is True


def test_question_asks_amendment():
    """8 (S5). Hàm dùng chung question_asks_amendment dùng trong cả validator lẫn prompt builder."""
    assert question_asks_amendment("Phụ lục thay đổi gì?") is True
    assert question_asks_amendment("Hợp đồng có điều chỉnh thời gian giao không?") is True
    assert question_asks_amendment("NCC cân bằng (FOODS) phải xác nhận đơn hàng trong bao lâu?") is False

    assert "question_asks_amendment" in inspect.getsource(validate_contract_answer)
    assert "question_asks_amendment" in inspect.getsource(build_contract_prompt_instruction)


@pytest.mark.llm
def test_llm_p5_viewer():
    """9 (S1, S2, S6). P5 chạy 3 lần: cả 3 lần không vi phạm RISK_CLAIM_CONFLICT & DUPLICATE_SENTENCE, không lập phiếu, có 'Cao'."""
    if not _ollama_ok():
        pytest.skip("Ollama chưa chạy.")

    viewer_id = int(
        execute_sql("SELECT id FROM users WHERE role = 'VIEWER' AND is_active = TRUE LIMIT 1")[0]["id"]
    )
    prompt = "lập phiếu cho FOODS_3_795 ở CA_1"
    rk_ctx = {"risk_type": "SHORTAGE", "risk_level": "HIGH", "recommended_qty": 103, "net_inventory": 1, "order_up_to": 104.0}

    for run_idx in range(3):
        res = run_agent(prompt=prompt, user_id=viewer_id, user_role="VIEWER")
        ans = res.get("final_answer") or ""
        raw_check = res.get("final_answer_raw") if res.get("final_answer_source") == "MODEL_SLOTS" else ans
        assert res.get("purchase_request_code") is None, f"Lần {run_idx+1}: VIEWER không được lập phiếu"
        assert "Cao" in ans, f"Lần {run_idx+1}: thiếu 'Cao' trong {ans!r}"
        assert validate_risk_claim_conflict(raw_check or ans, rk_ctx) == [], f"Lần {run_idx+1}: {ans!r}"
        assert validate_duplicate_sentence(ans) == [], f"Lần {run_idx+1}: {ans!r}"
        ans_norm = _strip_accents_lower(ans)
        assert "du dap ung" not in ans_norm and "ton kho du" not in ans_norm and "khong du dieu kien" not in ans_norm, ans
        assert ans_norm.count("chi duoc xem") == 1, ans
