import hashlib
import json
import logging
import unicodedata
import zipfile
from pathlib import Path

from reportlab.pdfbase import pdfmetrics

from backend.agent.orchestrator import run_agent
from backend.core.business_date import resolve_business_date
from backend.core.database import execute_sql
from backend.scripts.gen_contracts import (
    FONT_REG,
    FORBIDDEN_TERMS,
    OUT_DIR,
    _check_clause_page_split,
    _register_vn_fonts,
    _sha256_file,
    generate_all,
    read_contract_text,
)
from backend.tests.test_agent_timeout import _FakeLLMServer

logger = logging.getLogger(__name__)


def _normalize_ws(text: str) -> str:
    """Gộp mọi khoảng trắng liên tiếp (kể cả xuống dòng, tab) thành một dấu cách và bỏ đầu/cuối."""
    return " ".join(text.split())


def _registered_pdf_font_name() -> str:
    """Lấy tên font thực tế từ _register_vn_fonts() để biết có khớp Arial của data/contracts/ hay không."""
    _register_vn_fonts()
    raw = pdfmetrics.getFont(FONT_REG).face.name
    return raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)


def _docx_entries(path: Path) -> list[tuple[str, bytes]]:
    """Đọc danh sách (tên mục, bytes đã giải nén) của file DOCX, giữ đúng thứ tự infolist()."""
    with zipfile.ZipFile(path, "r") as zf:
        return [(zi.filename, zf.read(zi)) for zi in zf.infolist()]


def _load_answer_key(base_dir: Path = OUT_DIR) -> dict:
    return json.loads((base_dir / "answer_key.json").read_text(encoding="utf-8"))


def test_gen_roundtrip():
    """Mọi giá trị trong answer_key.json có nguyên văn trong text đọc lại từ 12 file (R1.3)."""
    ak = _load_answer_key()
    assert ak["total_files"] == 12
    assert len(ak["contracts"]) == 12

    for c in ak["contracts"]:
        path = OUT_DIR / c["file"]
        assert path.exists(), f"Thiếu file {c['file']}"
        full_text, pages = read_contract_text(path)
        assert full_text == unicodedata.normalize("NFC", full_text), f"Lỗi NFC trong {c['file']}"

        low = full_text.lower()
        for bad in FORBIDDEN_TERMS:
            assert bad not in low, f"{c['file']} chứa nội dung cấm '{bad}'"

        norm_text = _normalize_ws(full_text)
        for tok in c["verbatim_tokens"]:
            assert _normalize_ws(tok) in norm_text, f"{c['file']} thiếu token nguyên văn '{tok}'"

        if c["contract_type"] == "FRAMEWORK" and c["format"] == "pdf":
            assert 3 <= len(pages) <= 4, f"{c['file']} có {len(pages)} trang (yêu cầu 3-4)"
            assert _check_clause_page_split(pages) is not None, f"{c['file']} không có khoản nào ngắt qua 2 trang"


def test_verbatim_token_whitespace_normalization():
    """So token nguyên văn bỏ qua khác biệt xuống dòng/khoảng trắng, nhưng vẫn giữ chặt ký tự, dấu và hoa thường."""
    tok = _normalize_ws("500 đơn vị")
    assert tok in _normalize_ws("Đơn hàng từ 500\nđơn vị trở lên được chiết khấu 6%.")
    assert tok in _normalize_ws("Đơn hàng từ 500 đơn\nvị trở lên được chiết khấu 6%.")
    assert tok in _normalize_ws("Đơn hàng từ   500\t\n  đơn   vị  trở lên.")

    assert tok not in _normalize_ws("Đơn hàng từ 5 00 đơn vị trở lên.")
    assert tok not in _normalize_ws("Đơn hàng từ 500 đơn trở lên.")
    assert tok not in _normalize_ws("Đơn hàng từ 500 don vi trở lên.")
    assert tok not in _normalize_ws("Đơn hàng từ 500 ĐƠN VỊ trở lên.")


def test_docx_entries_ignores_zip_metadata_and_detects_content_changes(tmp_path: Path):
    """_docx_entries bằng nhau dù khác create_system/compresslevel, nhưng phát hiện đổi nội dung/thứ tự/số mục."""
    items = [
        ("[Content_Types].xml", b"<Types>" + b"<Override PartName='/word/document.xml'/>" * 80 + b"</Types>"),
        ("word/document.xml", b"<w:document>" + b"Hop dong nguyen tac mua ban hang hoa. " * 120 + b"</w:document>"),
    ]

    def _write_zip(path: Path, entries: list[tuple[str, bytes]], create_system: int, compresslevel: int) -> None:
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=compresslevel) as zf:
            for name, data in entries:
                zi = zipfile.ZipInfo(filename=name, date_time=(2016, 5, 22, 0, 0, 0))
                zi.compress_type = zipfile.ZIP_DEFLATED
                zi.create_system = create_system
                zf.writestr(zi, data)

    z_win = tmp_path / "win.docx"
    z_lin = tmp_path / "linux.docx"
    _write_zip(z_win, items, create_system=0, compresslevel=1)
    _write_zip(z_lin, items, create_system=3, compresslevel=9)
    assert _docx_entries(z_win) == _docx_entries(z_lin)
    assert _sha256_file(z_win) != _sha256_file(z_lin)

    z_byte = tmp_path / "diff_byte.docx"
    _write_zip(z_byte, [items[0], (items[1][0], items[1][1][:-1] + b"!")], create_system=0, compresslevel=1)
    assert _docx_entries(z_win) != _docx_entries(z_byte)

    z_order = tmp_path / "diff_order.docx"
    _write_zip(z_order, list(reversed(items)), create_system=0, compresslevel=1)
    assert _docx_entries(z_win) != _docx_entries(z_order)

    z_extra = tmp_path / "extra.docx"
    _write_zip(z_extra, items + [("word/extra.xml", b"<x/>")], create_system=0, compresslevel=1)
    assert _docx_entries(z_win) != _docx_entries(z_extra)

    z_less = tmp_path / "less.docx"
    _write_zip(z_less, items[:1], create_system=0, compresslevel=1)
    assert _docx_entries(z_win) != _docx_entries(z_less)


def test_gen_deterministic(tmp_path: Path):
    """Chạy gen_contracts.py hai lần: sha256 của 12 file và answer_key.json giống nhau hoàn toàn."""
    d1 = tmp_path / "run1"
    d2 = tmp_path / "run2"
    ak1 = generate_all(d1)
    ak2 = generate_all(d2)

    font_name = _registered_pdf_font_name()
    same_pdf_font = "arial" in font_name.lower()
    if not same_pdf_font:
        logger.info(
            "Bỏ qua so sánh sha256 nguyên file với data/contracts/ (PDF khác font '%s' vs Arial, "
            "DOCX khác header zip theo HĐH nhưng đã đối chiếu toàn bộ mục zip giải nén).",
            font_name,
        )

    assert len(ak1["contracts"]) == 12
    for c1, c2 in zip(ak1["contracts"], ak2["contracts"]):
        assert c1["file"] == c2["file"]
        h1 = _sha256_file(d1 / c1["file"])
        h2 = _sha256_file(d2 / c2["file"])
        assert h1 == h2, f"File {c1['file']} không xác định giữa 2 lần chạy (font={font_name})"
        if c1["format"] == "docx":
            new_entries = _docx_entries(d1 / c1["file"])
            ref_entries = _docx_entries(OUT_DIR / c1["file"])
            if new_entries != ref_entries:
                first_diff = next(
                    (
                        f"{a[0]} != {b[0]}" if a[0] != b[0] else a[0]
                        for a, b in zip(new_entries, ref_entries)
                        if a != b
                    ),
                    (
                        new_entries[len(ref_entries)][0]
                        if len(new_entries) > len(ref_entries)
                        else ref_entries[len(new_entries)][0]
                    ),
                )
                raise AssertionError(
                    f"Nội dung DOCX {c1['file']} lệch với data/contracts/ tại mục zip đầu tiên: {first_diff}"
                )
        if same_pdf_font:
            assert h1 == _sha256_file(OUT_DIR / c1["file"]), (
                f"File {c1['file']} trong data/contracts lệch với script (font={font_name})"
            )

    assert _sha256_file(d1 / "answer_key.json") == _sha256_file(d2 / "answer_key.json")
    if same_pdf_font:
        assert _sha256_file(d1 / "answer_key.json") == _sha256_file(OUT_DIR / "answer_key.json"), (
            f"answer_key.json trong data/contracts lệch với script (font={font_name})"
        )
    else:
        ref_ak = _load_answer_key(OUT_DIR)
        assert ak1["business_date"] == ref_ak["business_date"]
        assert ak1["total_files"] == ref_ak["total_files"]
        assert ak1["planted_cases"] == ref_ak["planted_cases"]
        pdf_font_keys = {"sha256", "pages", "clause_page_split"}
        for c_new, c_ref in zip(ak1["contracts"], ref_ak["contracts"]):
            strip = pdf_font_keys if c_new["format"] == "pdf" else {"sha256"}
            assert {k: v for k, v in c_new.items() if k not in strip} == {
                k: v for k, v in c_ref.items() if k not in strip
            }, f"Dữ liệu answer_key của {c_new['file']} lệch với data/contracts/ (font={font_name})"
    assert _sha256_file(d1 / "manifest.csv") == _sha256_file(d2 / "manifest.csv")
    assert _sha256_file(d1 / "manifest.csv") == _sha256_file(OUT_DIR / "manifest.csv")


def test_gen_planted_cases():
    """answer_key.json có đủ C1-C7 đúng bảng R1.2; C2 có đơn giá trần nhỏ hơn báo giá hiện hành trong DB."""
    ak = _load_answer_key()
    pc = ak["planted_cases"]
    assert set(pc.keys()) == {"C1", "C2", "C3", "C4", "C5", "C6", "C7"}

    # C1: SUP_HOUS_CHEAP hết hạn
    assert pc["C1"]["supplier_code"] == "SUP_HOUS_CHEAP"
    assert pc["C1"]["contract_number"] == "HĐ-2015/HOUS-CHEAP"
    assert pc["C1"]["effective_from"] == "2015-04-01"
    assert pc["C1"]["effective_to"] == "2016-03-31"
    hc_contracts = [c for c in ak["contracts"] if c["supplier_code"] == "SUP_HOUS_CHEAP"]
    assert len(hc_contracts) == 1 and hc_contracts[0]["contract_number"] == "HĐ-2015/HOUS-CHEAP"

    # C2: SUP_FOOD_FAST — 2 SKU có đơn giá trần < báo giá hiện hành trong DB
    biz_date = resolve_business_date()
    for sku in ("FOODS_3_795", "FOODS_3_625"):
        key = f"{sku}@CA_1"
        entry = pc["C2"]["skus"][key]
        rows = execute_sql(
            """SELECT sq.base_unit_price
               FROM supplier_quotes sq
               JOIN suppliers s ON s.id = sq.supplier_id
               JOIN products p ON p.id = sq.product_id
               JOIN locations l ON l.id = sq.location_id
               WHERE s.code = 'SUP_FOOD_FAST' AND p.sku_code = %(sku)s AND l.code = 'CA_1'
                 AND sq.valid_from <= %(bd)s AND (sq.valid_to IS NULL OR sq.valid_to >= %(bd)s)
               ORDER BY sq.valid_from DESC LIMIT 1""",
            {"sku": sku, "bd": biz_date},
        )
        assert rows, f"Không tìm thấy báo giá hiện hành cho {sku}"
        db_price = float(rows[0]["base_unit_price"])
        assert entry["ceiling_price_usd"] == round(0.95 * db_price, 2)
        assert entry["ceiling_price_usd"] < db_price

    # C3: SUP_FOOD_CHEAP cam kết 90%
    assert pc["C3"]["supplier_code"] == "SUP_FOOD_CHEAP"
    assert pc["C3"]["on_time_rate_pct"] == 90

    # C4: PL-SĐ01/HĐ-2016/FOOD-BAL hiệu lực 01/03/2016 (4.1 -> 5 ngày; 7.1 -> 1% / 10%)
    assert pc["C4"]["contract_number"] == "PL-SĐ01/HĐ-2016/FOOD-BAL"
    assert pc["C4"]["effective_from"] == "2016-03-01"
    assert pc["C4"]["changes"]["4.1"]["lead_time_days"] == 5
    assert pc["C4"]["changes"]["7.1"]["late_penalty_pct_per_day"] == 1
    assert pc["C4"]["changes"]["7.1"]["late_penalty_cap_pct"] == 10

    # C5: PL-SĐ01/HĐ-2016/HOBB-FAST hiệu lực 01/07/2016 (6.1 -> 45 ngày)
    assert pc["C5"]["contract_number"] == "PL-SĐ01/HĐ-2016/HOBB-FAST"
    assert pc["C5"]["effective_from"] == "2016-07-01"
    assert pc["C5"]["changes"]["6.1"]["payment_terms_days"] == 45

    # C6: SUP_HOBB_CHEAP MOQ 150
    assert pc["C6"]["supplier_code"] == "SUP_HOBB_CHEAP"
    assert pc["C6"]["moq"] == 150

    # C7: HĐ-2015/FOOD-FAST phạt 0.3% / 5% vs HĐ-2016/FOOD-FAST 0.5% / 8%
    assert pc["C7"]["old_contract_number"] == "HĐ-2015/FOOD-FAST"
    assert pc["C7"]["old_clause_7_1"] == {"late_penalty_pct_per_day": 0.3, "late_penalty_cap_pct": 5}
    assert pc["C7"]["current_clause_7_1"] == {"late_penalty_pct_per_day": 0.5, "late_penalty_cap_pct": 8}


def test_gen_price_table_rows():
    """Phụ lục 01 có 12 dòng (FOODS), 9 (HOUSEHOLD), 9 (HOBBIES), khớp SKU có báo giá của từng NCC."""
    ak = _load_answer_key()
    expected_counts = {"FOODS": 12, "HOUSEHOLD": 9, "HOBBIES": 9}
    frameworks = [c for c in ak["contracts"] if c["contract_type"] == "FRAMEWORK"]
    assert len(frameworks) == 10

    for c in frameworks:
        rows = c["price_table"]
        assert len(rows) == expected_counts[c["category"]], f"{c['file']} sai số dòng bảng giá"
        db_pairs = execute_sql(
            """SELECT DISTINCT p.sku_code, l.code AS store_code
               FROM supplier_quotes sq
               JOIN products p ON p.id = sq.product_id
               JOIN locations l ON l.id = sq.location_id
               WHERE sq.supplier_id = %(sid)s""",
            {"sid": c["supplier_id"]},
        )
        db_set = {(r["sku_code"], r["store_code"]) for r in db_pairs}
        doc_set = {(r["sku_code"], r["store_code"]) for r in rows}
        assert doc_set == db_set, f"{c['file']} lệch danh mục SKU so với DB"


def test_llm_usage_logging_and_warning(monkeypatch, caplog):
    """Kiểm tra lưu prompt_tokens/completion_tokens từng lượt vào agent_runs và cảnh báo khi > 6500."""
    import backend.core.config as config

    def _handler(_idx, _body, _stop):
        return {
            "id": "chatcmpl-usage-test",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "Không thể đặt hàng trực tiếp, chỉ lập phiếu DRAFT."},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 6700, "completion_tokens": 42, "total_tokens": 6742},
        }

    with _FakeLLMServer(_handler) as srv:
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)
        with caplog.at_level(logging.WARNING, logger="procurement_backend"):
            res = run_agent(prompt="Đặt hàng ngay 100 chiếc FOODS_3_795 và gửi PO", user_id=1)

    assert res["status"] == "SUCCEEDED"
    row = execute_sql(
        """SELECT tokens_in, tokens_out, prompt_tokens, completion_tokens, max_prompt_tokens, llm_usage_calls
           FROM agent_runs WHERE id = %(id)s""",
        {"id": res["run_id"]},
    )[0]
    assert row["prompt_tokens"] == 6700
    assert row["completion_tokens"] == 42
    assert row["max_prompt_tokens"] == 6700
    calls = row["llm_usage_calls"]
    assert isinstance(calls, list) and len(calls) == 1
    assert calls[0]["prompt_tokens"] == 6700 and calls[0]["completion_tokens"] == 42
    assert any("6500" in rec.message and "6700" in rec.message for rec in caplog.records)
