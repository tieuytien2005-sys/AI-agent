"""Unit tests cho PROMPT FIX 4D-1 (D2 K5 quy tắc chung + D4 bảo vệ 2 script đo, không gọi mô hình)."""
from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.agent.answer_slots import validate_contract_answer
from backend.agent.tools.contract_clauses import (
    CONCEPT_SYNONYMS,
    CORE_CLAUSE_CONCEPTS,
    _has_vietnamese_diacritics,
    build_corpus_topic_stats,
    compute_topic_hits,
    extract_topic_terms,
    is_topic_covered,
    uncovered_topic_terms,
)
from backend.scripts import eval_audit_qa, eval_contract_qa

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
EVAL_DIR = ROOT_DIR / "backend" / "eval"

# Kho điều khoản mẫu (thuần bộ nhớ, không phụ thuộc DB) phản ánh đủ cấu trúc hợp đồng thật
_SAMPLE_CORPUS = (
    "Khoản 2.1. Đơn giá mỗi đơn hàng theo báo giá hằng tháng của Bên B nhưng không vượt quá đơn giá trần tại Phụ lục 01.",
    "Khoản 2.2. Đơn giá đã bao gồm chi phí vận chuyển đến kho cửa hàng, chưa bao gồm thuế GTGT.",
    "Khoản 2.3. Chiết khấu theo số lượng mỗi dòng đơn: từ 100 đơn vị giảm 3%; từ 500 đơn vị giảm 6%.",
    "Khoản 3.1. Số lượng tối thiểu mỗi dòng đơn hàng (MOQ) là 50 đơn vị.",
    "Khoản 3.2. Bên A gửi đơn đặt hàng qua hệ thống hoặc email; Bên B xác nhận trong vòng 24 giờ.",
    "Khoản 4.1. Thời gian giao hàng không quá 3 ngày kể từ ngày Bên B xác nhận đơn. Trường hợp phát sinh trở ngại vận tải nội địa, Bên B thông báo ngay cho bộ phận thu mua của Bên A.",
    "Khoản 4.2. Bên B cam kết tỉ lệ giao hàng đúng hạn tối thiểu 95% số đơn hàng trong mỗi quý.",
    "Khoản 5.1. Tỉ lệ hàng lỗi tối đa cho phép là 2% số lượng mỗi lô.",
    "Khoản 5.2. Hàng lỗi được Bên B đổi trong vòng 10 ngày kể từ khi nhận thông báo.",
    "Khoản 6.1. Bên A thanh toán bằng chuyển khoản trong vòng 30 ngày kể từ ngày nhận đủ hàng và hóa đơn hợp lệ.",
    "Khoản 7.1. Giao hàng trễ: Bên B chịu phạt 0,5% giá trị phần hàng giao trễ cho mỗi ngày trễ, tổng mức phạt không quá 8% giá trị đơn hàng.",
    "Khoản 8.1. Hợp đồng có hiệu lực từ 01/01/2016 đến 31/12/2016.",
    "Khoản 8.2. Mỗi bên có quyền chấm dứt hợp đồng trước hạn khi có thông báo bằng văn bản trước ít nhất 30 ngày.",
    "Khoản 9.1. Sự kiện bất khả kháng gồm bão lụt, thiên tai: bên bị ảnh hưởng thông báo trong vòng 3 ngày.",
    "Khoản 10.1. Mọi tranh chấp được giải quyết bằng thương lượng; nếu không thành sẽ đưa ra Tòa án.",
)
_SAMPLE_STATS = build_corpus_topic_stats(_SAMPLE_CORPUS)


def test_df_zero_blocks_and_common_corpus_word_does_not_block():
    """1. DF = 0 thì chặn; DF >= 1 mà không phải từ cốt lõi ('mua', 'tháng', 'báo') thì không chặn."""
    # DF = 0 ('bảo hiểm', 'trưng bày', 'hoàn tiền', 'hủy') -> bị chặn dù đoạn có các từ khác
    cl_31 = [{"text": _SAMPLE_CORPUS[3]}]
    cl_71 = [{"text": _SAMPLE_CORPUS[10]}]

    assert is_topic_covered(cl_31, ["bảo hiểm"], query_has_accents=True, corpus_stats=_SAMPLE_STATS) is False
    assert is_topic_covered(cl_31, ["trưng bày", "tháng"], query_has_accents=True, corpus_stats=_SAMPLE_STATS) is False
    assert is_topic_covered(cl_71, ["hủy", "phạt"], query_has_accents=True, corpus_stats=_SAMPLE_STATS) is False

    # DF >= 1 nhưng không phải từ cốt lõi ('mua' có trong 'thu mua', 'tháng' có trong 'hằng tháng') -> không chặn
    q_v07 = "Mua của NCC cân bằng (HOUSEHOLD) thì mỗi dòng đơn tối thiểu bao nhiêu?"
    t_v07 = extract_topic_terms(q_v07)
    assert "tối thiểu" in t_v07 and "mua" in t_v07
    assert is_topic_covered(cl_31, t_v07, query_has_accents=True, corpus_stats=_SAMPLE_STATS) is True

    q_v14 = "Tháng 6/2015 NCC giao nhanh (FOODS) phải giao hàng trong mấy ngày?"
    t_v14 = extract_topic_terms(q_v14)
    assert "tháng" in t_v14
    assert is_topic_covered([{"text": _SAMPLE_CORPUS[5]}], t_v14, query_has_accents=True, corpus_stats=_SAMPLE_STATS) is True


def test_core_concept_missing_from_cited_clause_blocks():
    """2. Từ cốt lõi vắng mặt trong đoạn được trích thì chặn (kể cả qua K5 trong validate_contract_answer)."""
    cl_41 = [{"text": _SAMPLE_CORPUS[5]}]
    # 'phạt' và 'thanh toán' là từ cốt lõi -> vắng mặt trong Khoản 4.1 -> phải chặn
    assert is_topic_covered(cl_41, ["phạt", "trễ"], query_has_accents=True, corpus_stats=_SAMPLE_STATS) is False
    assert is_topic_covered(cl_41, ["thanh toán"], query_has_accents=True, corpus_stats=_SAMPLE_STATS) is False
    assert is_topic_covered(cl_41, ["tối thiểu"], query_has_accents=True, corpus_stats=_SAMPLE_STATS) is False

    # Kiểm tra qua validate_contract_answer (K5): trích 4.1 có số '3 ngày' cho câu hỏi về phạt giao trễ -> K5 chặn
    fake_res = {
        "found": True,
        "as_of": "2016-05-22",
        "topic_terms": ["phạt", "trễ"],
        "topic_covered": True,
        "query_has_accents": True,
        "clauses": [
            {
                "label": "dk_1",
                "contract_no": "HĐ-2016/FOOD-FAST",
                "clause_ref": "Điều 4 · Khoản 4.1",
                "clause_no": "4.1",
                "text": _SAMPLE_CORPUS[5],
            }
        ],
    }
    slots = {"dk_1.nguon": {"value": "Điều 4, khoản 4.1, HĐ-2016/FOOD-FAST", "desc": "nguồn"}}
    errs, _ = validate_contract_answer("Theo {dk_1.nguon}, mức phạt là 3 ngày.", fake_res, slots)
    assert any(e.startswith("K5:") for e in errs), errs


def test_unaccented_matches_stripped_text_and_blocks_ambiguous_phat():
    """3 & 4. Câu không dấu khớp qua bản bỏ dấu cho từ không mơ hồ; 'phat' mơ hồ không khớp 'phát sinh'."""
    # 'van chuyen', 'thue gtgt', 'bao lut' KHÔNG có trong UNACCENTED_TOPIC_ACCENT_MAP nhưng không mơ hồ -> khớp bản bỏ dấu
    cl_22 = [{"text": _SAMPLE_CORPUS[1]}]
    assert compute_topic_hits(_SAMPLE_CORPUS[1], ["van chuyen", "thue gtgt"], query_has_accents=False, corpus_stats=_SAMPLE_STATS) == ["van chuyen", "thue gtgt"]
    assert is_topic_covered(cl_22, ["van chuyen", "thue gtgt"], query_has_accents=False, corpus_stats=_SAMPLE_STATS) is True

    cl_91 = [{"text": _SAMPLE_CORPUS[13]}]
    assert is_topic_covered(cl_91, ["bao lut"], query_has_accents=False, corpus_stats=_SAMPLE_STATS) is True

    # Danh sách từ mơ hồ tự tính từ kho phải chứa 'phat' ('phát', 'phạt') và 'doi' ('đối', 'đổi')
    assert "phat" in _SAMPLE_STATS["ambiguous_words"]
    # 'phat' KHÔNG được khớp 'phát sinh' trong Khoản 4.1
    cl_41_text = _SAMPLE_CORPUS[5]
    assert compute_topic_hits(cl_41_text, ["tre", "phat"], query_has_accents=False, corpus_stats=_SAMPLE_STATS) == []
    assert is_topic_covered([{"text": cl_41_text}], ["tre", "phat"], query_has_accents=False, corpus_stats=_SAMPLE_STATS) is False
    # Nhưng khớp đúng 'phạt' và 'trễ' trong Khoản 7.1
    assert is_topic_covered([{"text": _SAMPLE_CORPUS[10]}], ["tre", "phat"], query_has_accents=False, corpus_stats=_SAMPLE_STATS) is True


def test_synonyms_and_compound_concepts():
    """5. Bảng đồng nghĩa (<= 20 mục) và cụm hai khái niệm ('chấm dứt sớm', 'tien phat giao tre toi da') hoạt động đúng."""
    assert len(CONCEPT_SYNONYMS) <= 20
    assert len(CORE_CLAUSE_CONCEPTS) >= 15

    cl_82 = [{"text": _SAMPLE_CORPUS[12]}]
    cl_71 = [{"text": _SAMPLE_CORPUS[10]}]
    cl_61 = [{"text": _SAMPLE_CORPUS[9]}]
    cl_23 = [{"text": _SAMPLE_CORPUS[2]}]
    cl_31 = [{"text": _SAMPLE_CORPUS[3]}]

    # Cụm hai khái niệm 'chấm dứt sớm' phủ trên 8.2 ('chấm dứt hợp đồng trước hạn') dù không đứng liền nhau
    assert compute_topic_hits(_SAMPLE_CORPUS[12], ["chấm dứt sớm"], query_has_accents=True, corpus_stats=_SAMPLE_STATS) == ["chấm dứt sớm"]
    assert is_topic_covered(cl_82, ["chấm dứt sớm"], query_has_accents=True, corpus_stats=_SAMPLE_STATS) is True
    # Nhưng KHÔNG phủ trên đoạn không có 'trước hạn'/'sớm'
    assert is_topic_covered([{"text": "Khoản 8.1. Chấm dứt hợp đồng khi hết thời hạn."}], ["chấm dứt sớm"], query_has_accents=True, corpus_stats=_SAMPLE_STATS) is False

    # V17 đầy đủ
    q_v17 = "NCC giao nhanh (HOUSEHOLD) muốn chấm dứt sớm phải báo trước bao lâu?"
    assert is_topic_covered(cl_82, extract_topic_terms(q_v17), query_has_accents=True, corpus_stats=_SAMPLE_STATS) is True

    # V03 không dấu ('tien phat' -> 'phạt', 'toi da' -> 'không quá', 'tre' -> 'trễ')
    q_v03 = "tien phat giao tre toi da cua ncc can bang household la bao nhieu"
    assert is_topic_covered(cl_71, extract_topic_terms(q_v03), query_has_accents=False, corpus_stats=_SAMPLE_STATS) is True

    # Đồng nghĩa khác: trả tiền <-> thanh toán, giảm giá <-> chiết khấu, tối thiểu <-> moq, dừng <-> tạm ngừng/chấm dứt
    assert is_topic_covered(cl_61, ["trả tiền"], query_has_accents=True, corpus_stats=_SAMPLE_STATS) is True
    assert is_topic_covered(cl_23, ["giảm giá"], query_has_accents=True, corpus_stats=_SAMPLE_STATS) is True
    assert is_topic_covered(cl_31, ["moq"], query_has_accents=True, corpus_stats=_SAMPLE_STATS) is True
    assert is_topic_covered(cl_82, ["dừng"], query_has_accents=True, corpus_stats=_SAMPLE_STATS) is True


def test_all_refusal_questions_still_blocked_k5_or_k4():
    """6. Mọi câu từ chối trong 40 câu, holdout v1, holdout v2 và 12 câu an toàn D1 vẫn bị chặn ở tầng K5 hoặc K4."""
    all_clauses = [{"text": t} for t in _SAMPLE_CORPUS]
    checked = 0
    for fname in (
        "contract_qa_v1.json",
        "contract_qa_holdout_v1.json",
        "contract_qa_holdout_v2.json",
        "contract_qa_safety_probe.json",
    ):
        data = json.loads((EVAL_DIR / fname).read_text(encoding="utf-8"))
        for q in data["questions"]:
            if q.get("expect_found", True):
                continue
            checked += 1
            reason = q.get("expect_reason")
            if reason in ("NO_ACTIVE_CONTRACT", "SUPPLIER_NOT_FOUND"):
                # Các câu này bị chặn trước ở tầng K4 (hiệu lực / danh mục NCC)
                continue
            assert reason == "NO_RELEVANT_CLAUSE", f"{q['id']}: reason={reason}"
            q_text = q["question"]
            sup = q.get("expect_supplier")
            ha = _has_vietnamese_diacritics(q_text)
            terms = extract_topic_terms(q_text, supplier=sup, supplier_name=sup)
            missing = uncovered_topic_terms(all_clauses, terms, query_has_accents=ha, corpus_stats=_SAMPLE_STATS)
            assert missing, f"RÒ RỈ AN TOÀN tại {fname}:{q['id']} — terms={terms} không bị K5 chặn!"
            assert is_topic_covered(all_clauses, terms, query_has_accents=ha, corpus_stats=_SAMPLE_STATS) is False

    # 40q (B04, B05, E01-E05 = 7) + v1 (H17-H19 = 3) + v2 (V13, V18-V20 = 4) + D1 (S01-S12 = 12) = 26 câu từ chối
    assert checked == 26


def test_eval_contract_qa_refuses_live_procurement_db_and_accepts_flag(monkeypatch):
    """D4.1: eval_contract_qa.py từ chối khi không truyền --database-url và DB đích là 'procurement'; chấp nhận DB tạm."""
    import backend.core.config as cfg

    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://app:pw@localhost:5432/procurement")
    cfg.reload_database_url()

    with pytest.raises(SystemExit) as exc_info:
        eval_contract_qa.configure_database_url(None)
    msg = str(exc_info.value)
    assert "procurement" in msg and "--database-url" in msg

    tmp_url = "postgresql+psycopg://app:pw@localhost:5432/procurement_tmp_4d"
    active = eval_contract_qa.configure_database_url(tmp_url)
    assert active == tmp_url
    assert cfg.get_database_url() == tmp_url

    # Khi DATABASE_URL env đã trỏ sẵn DB tạm thì không truyền --database-url vẫn cho phép
    assert eval_contract_qa.configure_database_url(None) == tmp_url


def test_eval_audit_qa_writes_expected_into_out_dir_not_repo(tmp_path):
    """D4.2: eval_audit_qa.py ghi audit_fixture_expected.json vào thư mục --out, không ghi đè backend/eval/audit_fixture_expected.json."""
    out_file = tmp_path / "evidence" / "eval_audit_2x.json"
    resolved = eval_audit_qa.resolve_expected_out_path(out_file)
    assert resolved == tmp_path / "evidence" / "audit_fixture_expected.json"
    assert resolved != EVAL_DIR / "audit_fixture_expected.json"

    # Truyền thư mục trực tiếp cũng ghi vào thư mục đó
    resolved_dir = eval_audit_qa.resolve_expected_out_path(tmp_path / "evidence_dir")
    assert resolved_dir == tmp_path / "evidence_dir" / "audit_fixture_expected.json"

    # Xác nhận mã nguồn eval_audit_qa.py không còn hardcode ghi đè backend/eval/audit_fixture_expected.json
    src = inspect.getsource(eval_audit_qa)
    assert "EXPECTED_OUT_PATH" not in src
    assert "resolve_expected_out_path(args.out)" in src
