"""Tests bổ sung RAG 1C2: K6 (ngược nghĩa), K7 (SKU lạ), P3 (amendment_changes + K8), P4 (chủ đề có dấu), P0 (mẫu server dùng de_xuat.ly_do)."""
from __future__ import annotations

from backend.agent.answer_slots import (
    build_answer_slots,
    build_contract_not_found_answer,
    build_contract_slots,
    polarity_conflicts,
    validate_contract_answer,
)
from backend.agent.orchestrator import build_server_fallback_answer
from backend.agent.tools.contract_clauses import search_contract_clauses


def test_k6_polarity_a11():
    """1 (P1). Câu A11 cũ vi phạm K6; 'đã bao gồm chi phí vận chuyển' và 'chưa bao gồm thuế GTGT' không vi phạm."""
    clause_22 = (
        "Khoản 2.2. Đơn giá đã bao gồm chi phí vận chuyển đến kho cửa hàng, chưa bao gồm thuế GTGT. "
        "Bên B chịu trách nhiệm bốc xếp hàng lên phương tiện vận tải."
    )
    res = {
        "found": True,
        "reason": None,
        "as_of": "2016-05-22",
        "topic_terms": ["gia", "van chuyen"],
        "topic_covered": True,
        "clauses": [
            {
                "label": "dk_1",
                "chunk_id": 10,
                "contract_id": 5,
                "contract_no": "HĐ-2016/HOUS-BAL",
                "doc_type": "CONTRACT",
                "clause_ref": "Điều 2 · Khoản 2.2",
                "clause_no": "2.2",
                "page_start": 1,
                "text": clause_22,
                "topic_hits": ["van chuyen"],
            }
        ],
    }
    slots, _ = build_contract_slots(res)

    # A11 ngược nghĩa -> vi phạm K6
    bad_ans = "Theo {dk_1.nguon}, giá trong hợp đồng chưa bao gồm vận chuyển đến kho cửa hàng."
    assert polarity_conflicts(bad_ans, [clause_22]) != []
    errs_bad, _ = validate_contract_answer(bad_ans, res, slots)
    assert any(e.startswith("K6:") for e in errs_bad), errs_bad

    # Đúng nghĩa vận chuyển -> không vi phạm
    ok_ship = "Theo {dk_1.nguon}, đơn giá đã bao gồm chi phí vận chuyển đến kho cửa hàng."
    assert polarity_conflicts(ok_ship, [clause_22]) == []
    errs_ship, _ = validate_contract_answer(ok_ship, res, slots)
    assert errs_ship == [], errs_ship

    # Đúng nghĩa thuế GTGT (cùng đoạn có cả 2 dấu cho 2 cụm khác nhau) -> không vi phạm
    ok_vat = "Theo {dk_1.nguon}, đơn giá chưa bao gồm thuế GTGT."
    assert polarity_conflicts(ok_vat, [clause_22]) == []
    errs_vat, _ = validate_contract_answer(ok_vat, res, slots)
    assert errs_vat == [], errs_vat


def test_k7_foreign_sku():
    """2 (P2). Câu A02 cũ gắn FOODS_3_795 vi phạm K7; câu C01 có FOODS_3_795 trong câu hỏi không vi phạm."""
    res_a02 = {
        "found": True,
        "reason": None,
        "as_of": "2016-05-22",
        "topic_terms": ["phat", "tre"],
        "topic_covered": True,
        "clauses": [
            {
                "label": "dk_1",
                "chunk_id": 11,
                "contract_id": 1,
                "contract_no": "HĐ-2016/FOOD-FAST",
                "doc_type": "CONTRACT",
                "clause_ref": "Điều 7 · Khoản 7.1",
                "clause_no": "7.1",
                "page_start": 2,
                "text": "Khoản 7.1. Giao hàng trễ: Bên B chịu phạt 0,5% mỗi ngày trễ, tổng mức phạt không quá 8% giá trị đơn hàng.",
                "topic_hits": ["phat", "tre"],
            }
        ],
    }
    slots_a02, _ = build_contract_slots(res_a02)
    errs_a02, _ = validate_contract_answer(
        "Theo {dk_1.nguon}, FOODS_3_795 chịu phạt 0,5% mỗi ngày trễ, tổng mức phạt không quá 8%.",
        res_a02,
        slots_a02,
        user_prompt="Phạt giao trễ của NCC giao nhanh (FOODS) thế nào?",
    )
    assert any(e.startswith("K7:") for e in errs_a02), errs_a02

    res_c01 = {
        "found": True,
        "reason": None,
        "as_of": "2016-05-22",
        "topic_terms": ["foods_3_795", "đơn giá", "giá trần"],
        "topic_covered": True,
        "clauses": [
            {
                "label": "dk_1",
                "chunk_id": 12,
                "contract_id": 1,
                "contract_no": "HĐ-2016/FOOD-FAST",
                "doc_type": "CONTRACT",
                "clause_ref": "Phụ lục 01 · dòng 11–12",
                "clause_no": None,
                "page_start": 4,
                "text": "STT | Mã hàng | Cửa hàng | Đơn giá trần (USD)\n12 | FOODS_3_795 | CA_1 | 1,85",
                "topic_hits": ["foods_3_795", "đơn giá", "giá trần"],
            }
        ],
    }
    slots_c01, _ = build_contract_slots(res_c01)
    errs_c01, _ = validate_contract_answer(
        "Theo {dk_1.nguon}, đơn giá trần của FOODS_3_795 tại CA_1 là 1,85 USD.",
        res_c01,
        slots_c01,
        user_prompt="Đơn giá trần của FOODS_3_795 tại CA_1 theo hợp đồng NCC giao nhanh (FOODS) là bao nhiêu?",
    )
    assert errs_c01 == [], errs_c01


def test_amendment_changes_payload(monkeypatch):
    """3 (P3). B08 trả 2 phần tử amendment_changes (4.1, 7.1, đang hiệu lực); H16 ở 22/05/2016 trả 1 phần tử (6.1, chưa hiệu lực)."""
    # Giả lập core search không cần gọi bge-m3 để test phần _load_amendment_changes trực tiếp trên DB test
    def _fake_core_b08(**kwargs):
        return {
            "found": True,
            "reason": None,
            "as_of": "2016-05-22",
            "supplier": {"id": 2, "code": "SUP_FOOD_BAL", "name": "NCC cân bằng (FOODS)"},
            "clauses": [
                {
                    "label": "dk_1",
                    "chunk_id": 1,
                    "contract_id": 11,
                    "contract_no": "PL-SĐ01/HĐ-2016/FOOD-BAL",
                    "doc_type": "AMENDMENT",
                    "clause_ref": "Điều 2 · Khoản 2.2",
                    "clause_no": "2.2",
                    "page_start": 1,
                    "text": "2.2. Các điều khoản khác không được sửa đổi vẫn giữ nguyên hiệu lực.",
                }
            ],
        }

    monkeypatch.setattr("backend.agent.tools.contract_clauses._core_search_contract_clauses", _fake_core_b08)
    res_b08 = search_contract_clauses(
        query="Phụ lục sửa đổi của hợp đồng NCC cân bằng (FOODS) thay đổi những gì?",
        supplier="NCC cân bằng (FOODS)",
        as_of="2016-05-22",
    )
    ch_b08 = res_b08.get("amendment_changes") or []
    assert len(ch_b08) == 2, ch_b08
    assert {c["target_clause_no"] for c in ch_b08} == {"4.1", "7.1"}
    assert all(c["is_effective"] is True for c in ch_b08)
    slots_b08, _ = build_contract_slots(res_b08)
    assert "phu_luc.thay_doi" in slots_b08
    assert "4.1" in slots_b08["phu_luc.thay_doi"]["value"] and "7.1" in slots_b08["phu_luc.thay_doi"]["value"]
    assert "01/03/2016" in slots_b08["phu_luc.thay_doi"]["value"]

    def _fake_core_h16(**kwargs):
        return {
            "found": True,
            "reason": None,
            "as_of": "2016-05-22",
            "supplier": {"id": 7, "code": "SUP_HOBB_FAST", "name": "NCC giao nhanh (HOBBIES)"},
            "clauses": [
                {
                    "label": "dk_1",
                    "chunk_id": 2,
                    "contract_id": 7,
                    "contract_no": "HĐ-2016/HOBB-FAST",
                    "doc_type": "CONTRACT",
                    "clause_ref": "Điều 1 · Khoản 1.2",
                    "clause_no": "1.2",
                    "page_start": 1,
                    "text": "Khoản 1.2. Danh mục mặt hàng và đơn giá trần quy định tại Phụ lục 01.",
                }
            ],
        }

    monkeypatch.setattr("backend.agent.tools.contract_clauses._core_search_contract_clauses", _fake_core_h16)
    res_h16 = search_contract_clauses(
        query="Phụ lục của hợp đồng NCC giao nhanh (HOBBIES) sửa khoản nào, khi nào có hiệu lực?",
        supplier="NCC giao nhanh (HOBBIES)",
        as_of="2016-05-22",
    )
    ch_h16 = res_h16.get("amendment_changes") or []
    assert len(ch_h16) == 1, ch_h16
    assert ch_h16[0]["target_clause_no"] == "6.1"
    assert ch_h16[0]["is_effective"] is False
    assert ch_h16[0]["effective_from"] == "2016-07-01"


def test_k8_no_amendment_denial():
    """4 (P3). 'Phụ lục này không sửa đổi bất kỳ điều khoản nào' vi phạm K8 khi amendment_changes không rỗng."""
    res = {
        "found": True,
        "reason": None,
        "as_of": "2016-05-22",
        "topic_terms": ["phu luc", "sua doi"],
        "topic_covered": True,
        "clauses": [
            {
                "label": "dk_1",
                "chunk_id": 20,
                "contract_id": 11,
                "contract_no": "PL-SĐ01/HĐ-2016/FOOD-BAL",
                "doc_type": "AMENDMENT",
                "clause_ref": "Điều 2 · Khoản 2.2",
                "clause_no": "2.2",
                "page_start": 1,
                "effective_from": "2016-03-01",
                "text": "2.2. Các điều khoản khác của Hợp đồng không được sửa đổi tại Phụ lục này vẫn giữ nguyên hiệu lực.",
            }
        ],
        "amendment_changes": [
            {
                "contract_no": "PL-SĐ01/HĐ-2016/FOOD-BAL",
                "effective_from": "2016-03-01",
                "is_effective": True,
                "target_clause_no": "4.1",
                "new_text": "Thời gian giao hàng không quá 5 ngày kể từ ngày Bên B xác nhận đơn.",
            }
        ],
    }
    slots, _ = build_contract_slots(res)
    errs, _ = validate_contract_answer(
        "Theo {dk_1.nguon}, Phụ lục này không sửa đổi bất kỳ điều khoản nào của Hợp đồng.",
        res,
        slots,
    )
    assert any(e.startswith("K8:") for e in errs), errs

    # Dùng {phu_luc.thay_doi} + con số từ amendment_changes -> hợp lệ (K2 & K8 đều qua)
    errs_ok, _ = validate_contract_answer(
        "Theo {dk_1.nguon}, phụ lục thay đổi: {phu_luc.thay_doi} (giao 5 ngày từ 01/03/2016).",
        res,
        slots,
    )
    assert errs_ok == [], errs_ok


def test_not_found_topic_accented():
    """5 (P4). E01 ra «bảo hiểm», không phải «bao hiem»; E04 ra chữ có dấu."""
    ans_e01 = build_contract_not_found_answer(
        {
            "found": False,
            "reason": "NO_RELEVANT_CLAUSE",
            "as_of": "2016-05-22",
            "supplier": {"name": "NCC giao nhanh (FOODS)"},
            "topic_terms": ["bao hiem"],
        },
        user_prompt="Hợp đồng NCC giao nhanh (FOODS) có điều khoản bảo hiểm hàng hóa không?",
    )
    assert "«bảo hiểm»" in ans_e01, ans_e01
    assert "bao hiem" not in ans_e01, ans_e01

    ans_e04 = build_contract_not_found_answer(
        {
            "found": False,
            "reason": "NO_RELEVANT_CLAUSE",
            "as_of": "2016-05-22",
            "supplier": {"name": "NCC cân bằng (FOODS)"},
            "topic_terms": ["thuong", "som"],
        },
        user_prompt="Hợp đồng NCC cân bằng (FOODS) thưởng bao nhiêu khi giao sớm?",
    )
    assert "«thưởng, sớm»" in ans_e04, ans_e04
    assert "thuong" not in ans_e04, ans_e04


def test_server_template_uses_ly_do():
    """6 (P0). Mẫu server dùng de_xuat.ly_do (không in nguyên văn qty_note / '≥ mức đặt lên tới'), và ton.du_hang_ngay ghi rõ 'chỉ tính tồn tại kho'."""
    rk = {
        "sku_code": "FOODS_3_625",
        "store_code": "CA_1",
        "on_hand": 4,
        "on_order": 100,
        "net_inventory": 104,
        "days_of_cover": 2.2,
        "reorder_point": 14.8,
        "order_up_to": 60.4,
        "risk_level": "MEDIUM",
        "recommended_qty": 0,
        "qty_note": (
            "Không cần đặt thêm: tổng tồn 104 ≥ mức đặt lên tới 60,4. "
            "Rủi ro do tồn tại kho chỉ đủ 2,2 ngày, cần kiểm tra ngày về của 100 đv đang về."
        ),
    }
    fc = {
        "store_code": "CA_1",
        "products": [
            {
                "sku_code": "FOODS_3_625",
                "store_code": "CA_1",
                "basis": "MEAN",
                "horizon_days": 28,
                "period_start": "2016-05-23",
                "period_end": "2016-06-19",
                "total_mean": 51.9,
                "total_low": 41.6,
                "total_high": 69.4,
            }
        ],
    }

    slots, _ = build_answer_slots([("get_stock_risk", rk), ("get_forecasts_summary", fc)], has_pr_intent=True)
    assert "chỉ tính tồn tại kho" in slots["ton.du_hang_ngay"]["value"]
    assert "chỉ tính tồn tại kho" in slots["ton.du_hang_ngay"]["desc"]

    fb_both = build_server_fallback_answer([("get_forecasts_summary", fc), ("get_stock_risk", rk)])
    assert "≥ mức đặt lên tới" not in fb_both, fb_both
    assert "100 đv đang về" in fb_both and "60,4 đv" in fb_both, fb_both

    fb_rk = build_server_fallback_answer([("get_stock_risk", rk)])
    assert "≥ mức đặt lên tới" not in fb_rk, fb_rk
    assert "chỉ tính tồn tại kho" in fb_rk, fb_rk
    assert "100 đv đang về" in fb_rk, fb_rk
