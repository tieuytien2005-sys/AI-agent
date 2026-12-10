"""
Bộ 20 test cho RAG Giai đoạn 1B (13 test không cần mô hình + 7 test @pytest.mark.embed).
Chạy:
    pytest -m "not llm and not embed"
    pytest -m embed
"""
from __future__ import annotations

import csv
import datetime as dt
import json
from pathlib import Path
from typing import Dict, List

import pytest
from fastapi.testclient import TestClient

from backend.core.contract_chunker import (
    AMENDMENT_NO_TARGET_WARN,
    PARAGRAPH_WARN,
    chunk_contract,
)
from backend.core.contract_ingest import compute_validity_status, ingest_contract
from backend.core.contract_parser import SCAN_ERROR_MSG, parse_contract_file
from backend.core.contract_search import resolve_supplier, search_contract_clauses
from backend.core.database import execute_sql
from backend.core.embeddings import is_embed_available
from backend.core.security import create_access_token
from backend.main import app
from backend.scripts.eval_contract_qa import run_search_eval

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
CONTRACTS_DIR = ROOT_DIR / "data" / "contracts"
FIXTURES_DIR = ROOT_DIR / "backend" / "tests" / "fixtures" / "contracts"

# Fixture warmup_embed_model trong conftest.py tự động làm nóng bge-m3 và skip nếu Ollama tắt (RAG 3B 0.6)
requires_embed = pytest.mark.usefixtures("warmup_embed_model")


def _auth_headers(role: str = "ADMIN") -> Dict[str, str]:
    rows = execute_sql(
        "SELECT id, role FROM users WHERE role = %(role)s AND is_active = TRUE ORDER BY id ASC LIMIT 1",
        {"role": role},
    )
    assert rows, f"Không tìm thấy user active cho role={role}"
    token = create_access_token(user_id=int(rows[0]["id"]), role=rows[0]["role"])
    return {"Authorization": f"Bearer {token}"}


def _unique_pdf_bytes(path: Path, tag: str) -> bytes:
    """Thêm dòng chú thích PDF vô hại ở cuối file để tạo sha256 riêng cho từng test."""
    return path.read_bytes() + f"\n% test-tag: {tag}\n".encode("utf-8")


def _deterministic_fake_embed(texts: List[str], **_kwargs) -> List[List[float]]:
    """Vector 1024 chiều giả lập (không gọi Ollama) dùng riêng cho các test logic không cần embed thật."""
    out: List[List[float]] = []
    for t in texts:
        vec = [0.0] * 1024
        for idx, tok in enumerate((t or "").lower().split()):
            h = abs(hash(tok)) % 1024
            vec[h] += 1.0
        norm = sum(v * v for v in vec) ** 0.5 or 1.0
        out.append([v / norm for v in vec])
    return out


@pytest.fixture(autouse=True)
def _skip_llm_extract_in_rag1b_tests(monkeypatch):
    """Test RAG 1B chỉ kiểm tra parse/chunk/embed/search; không gọi Qwen rút điều khoản nền."""
    monkeypatch.setattr("backend.routers.contracts.extract_terms_if_ready", lambda _cid: None)


# ============================================================================
# PHẦN 1: 13 TEST KHÔNG CẦN MÔ HÌNH
# ============================================================================

def test_chunk_clauses_complete():
    """1. Mỗi HĐ nguyên tắc có đủ 20 khoản (1.1–10.1), structure_mode=CLAUSE; Phụ lục 01 đủ số SKU."""
    expected_clauses = [
        "1.1", "1.2",
        "2.1", "2.2", "2.3",
        "3.1", "3.2",
        "4.1", "4.2", "4.3",
        "5.1", "5.2",
        "6.1",
        "7.1", "7.2", "7.3",
        "8.1", "8.2",
        "9.1",
        "10.1",
    ]
    ak = json.loads((CONTRACTS_DIR / "answer_key.json").read_text(encoding="utf-8"))
    by_file = {c["file"]: c for c in ak["contracts"]}

    with open(CONTRACTS_DIR / "manifest.csv", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))

    framework_rows = [r for r in rows if r["contract_type"] != "AMENDMENT"]
    assert len(framework_rows) == 10

    for row in framework_rows:
        parsed = parse_contract_file(CONTRACTS_DIR / row["file"])
        res = chunk_contract(
            parsed,
            contract_no=row["contract_number"],
            supplier_name=by_file[row["file"]]["supplier_name"],
            doc_type="CONTRACT",
            effective_from=dt.date.fromisoformat(row["effective_from"]),
        )
        assert res.structure_mode == "CLAUSE", row["file"]
        got_clauses = [c.clause_no for c in res.chunks if c.clause_no is not None]
        assert got_clauses == expected_clauses, f"{row['file']}: {got_clauses}"

        expected_sku_count = len(by_file[row["file"]]["price_table"])
        got_sku_rows = sum(c.table_row_count for c in res.chunks)
        assert got_sku_rows == expected_sku_count, f"{row['file']}: {got_sku_rows} != {expected_sku_count}"


def test_chunk_page_numbers():
    """2. Khoản bị ngắt qua hai trang có page_end = page_start + 1."""
    parsed = parse_contract_file(CONTRACTS_DIR / "HD-2016_FOOD-FAST.pdf")
    res = chunk_contract(
        parsed,
        contract_no="HĐ-2016/FOOD-FAST",
        supplier_name="NCC giao nhanh (FOODS)",
        doc_type="CONTRACT",
        effective_from=dt.date(2016, 1, 1),
    )
    split_chunks = [
        c for c in res.chunks
        if c.clause_no is not None and c.page_start is not None and c.page_end is not None and c.page_end > c.page_start
    ]
    assert split_chunks, "Không tìm thấy khoản nào ngắt qua 2 trang"
    c32 = next(c for c in res.chunks if c.clause_no == "3.2")
    assert c32.page_start == 1 and c32.page_end == c32.page_start + 1


def test_amendment_targets_parsed(monkeypatch):
    """3. Hai phụ lục tạo đúng contract_amendment_targets với source=AUTO (FOOD-BAL: 4.1, 7.1; HOBB-FAST: 6.1)."""
    # Kiểm tra cả tầng chunker lẫn dữ liệu trong DB
    for fname, cno, expected_targets in [
        ("PL-SD01_HD-2016_FOOD-BAL.pdf", "PL-SĐ01/HĐ-2016/FOOD-BAL", ["4.1", "7.1"]),
        ("PL-SD01_HD-2016_HOBB-FAST.pdf", "PL-SĐ01/HĐ-2016/HOBB-FAST", ["6.1"]),
    ]:
        parsed = parse_contract_file(CONTRACTS_DIR / fname)
        res = chunk_contract(
            parsed,
            contract_no=cno,
            supplier_name="Test Supplier",
            doc_type="AMENDMENT",
            effective_from=dt.date(2016, 3, 1),
        )
        assert [t for _, t in res.amendment_targets] == expected_targets

        db_rows = execute_sql(
            """SELECT t.target_clause_no, t.source
               FROM contract_amendment_targets t
               JOIN contracts c ON c.id = t.amendment_contract_id
               WHERE c.contract_no = %(cno)s AND c.archived_at IS NULL
               ORDER BY t.id ASC""",
            {"cno": cno},
        )
        assert [r["target_clause_no"] for r in db_rows] == expected_targets
        assert all(r["source"] == "AUTO" for r in db_rows)


def test_validity_status():
    """4. Kiểm tra trạng thái hiệu lực tại 22/05/2016 và 01/07/2016."""
    d_biz = dt.date(2016, 5, 22)
    d_jul = dt.date(2016, 7, 1)

    assert compute_validity_status(dt.date(2015, 4, 1), dt.date(2016, 3, 31), d_biz)[0] == "EXPIRED"
    assert compute_validity_status(dt.date(2015, 1, 1), dt.date(2015, 12, 31), d_biz)[0] == "EXPIRED"
    assert compute_validity_status(
        dt.date(2016, 7, 1), dt.date(2016, 12, 31), d_biz,
        doc_type="AMENDMENT", parent_effective_from=dt.date(2016, 1, 1), parent_effective_to=dt.date(2016, 12, 31),
    )[0] == "NOT_YET_EFFECTIVE"
    assert compute_validity_status(
        dt.date(2016, 3, 1), dt.date(2016, 12, 31), d_biz,
        doc_type="AMENDMENT", parent_effective_from=dt.date(2016, 1, 1), parent_effective_to=dt.date(2016, 12, 31),
    )[0] == "ACTIVE"
    assert compute_validity_status(
        dt.date(2016, 7, 1), dt.date(2016, 12, 31), d_jul,
        doc_type="AMENDMENT", parent_effective_from=dt.date(2016, 1, 1), parent_effective_to=dt.date(2016, 12, 31),
    )[0] == "ACTIVE"


def test_archived_excluded(monkeypatch):
    """5. Hợp đồng đã xóa mềm không xuất hiện khi tìm; file trùng sha256 với HĐ đã xóa mềm vẫn tải lại được."""
    monkeypatch.setattr("backend.core.contract_ingest.embed_texts", _deterministic_fake_embed)
    monkeypatch.setattr("backend.core.contract_search.embed_query", lambda q: _deterministic_fake_embed([q])[0])

    client = TestClient(app)
    headers = _auth_headers("ADMIN")
    pdf_bytes = _unique_pdf_bytes(FIXTURES_DIR / "alt_numbering.pdf", "archived-test")

    # Tạo NCC riêng để không đụng 12 HĐ sẵn có
    sup_id = int(execute_sql(
        """INSERT INTO suppliers (code, name, category, lead_time_days, moq, payment_terms_days)
           VALUES ('SUP_TEST_ARCH', 'NCC thử xóa mềm', 'TEST_CAT', 5, 10, 30)
           RETURNING id"""
    )[0]["id"])

    r1 = client.post(
        "/api/contracts",
        headers=headers,
        data={"supplier_id": str(sup_id), "contract_no": "HĐ-TEST/ARCH-01", "doc_type": "CONTRACT", "effective_from": "2016-01-01", "effective_to": "2016-12-31"},
        files={"file": ("alt_numbering.pdf", pdf_bytes, "application/pdf")},
    )
    assert r1.status_code == 202
    cid1 = r1.json()["id"]

    # Đảm bảo tìm thấy trước khi xóa mềm
    s_before = search_contract_clauses("thùng carton hai lớp", supplier=sup_id, as_of="2016-05-22")
    assert s_before["found"] is True

    # Xóa mềm -> không còn xuất hiện khi tìm
    del_r = client.delete(f"/api/contracts/{cid1}", headers=headers)
    assert del_r.status_code == 200 and del_r.json()["archived"] is True

    s_after = search_contract_clauses("thùng carton hai lớp", supplier=sup_id, as_of="2016-05-22")
    assert s_after["found"] is False and s_after["reason"] == "NO_ACTIVE_CONTRACT"

    # Tải lại đúng file trùng sha256 -> cho phép (202), không trả 409
    r2 = client.post(
        "/api/contracts",
        headers=headers,
        data={"supplier_id": str(sup_id), "contract_no": "HĐ-TEST/ARCH-01", "doc_type": "CONTRACT", "effective_from": "2016-01-01", "effective_to": "2016-12-31"},
        files={"file": ("alt_numbering.pdf", pdf_bytes, "application/pdf")},
    )
    assert r2.status_code == 202
    assert r2.json()["id"] != cid1


def test_upload_admin_only():
    """6. MANAGER, PURCHASER, VIEWER gọi upload, preview, PATCH, PUT amendment-targets đều nhận 403."""
    client = TestClient(app)
    pdf_bytes = (FIXTURES_DIR / "alt_numbering.pdf").read_bytes()
    any_contract_id = int(execute_sql("SELECT id FROM contracts WHERE archived_at IS NULL LIMIT 1")[0]["id"])

    for role in ("MANAGER", "PURCHASER", "VIEWER"):
        headers = _auth_headers(role)
        r_up = client.post(
            "/api/contracts",
            headers=headers,
            data={"supplier_id": "1", "contract_no": f"HĐ-403-{role}", "doc_type": "CONTRACT", "effective_from": "2017-01-01"},
            files={"file": ("alt.pdf", pdf_bytes, "application/pdf")},
        )
        assert r_up.status_code == 403, f"{role} POST /api/contracts -> {r_up.status_code}"

        r_prev = client.post(
            "/api/contracts/preview",
            headers=headers,
            data={"supplier_id": "1", "contract_no": f"HĐ-403-{role}", "doc_type": "CONTRACT", "effective_from": "2017-01-01"},
            files={"file": ("alt.pdf", pdf_bytes, "application/pdf")},
        )
        assert r_prev.status_code == 403, f"{role} preview -> {r_prev.status_code}"

        r_patch = client.patch(
            f"/api/contracts/{any_contract_id}",
            headers=headers,
            json={"effective_to": "2016-12-30"},
        )
        assert r_patch.status_code == 403, f"{role} patch -> {r_patch.status_code}"

        r_put = client.put(
            f"/api/contracts/{any_contract_id}/amendment-targets",
            headers=headers,
            json={"targets": []},
        )
        assert r_put.status_code == 403, f"{role} put targets -> {r_put.status_code}"


def test_duplicate_upload_409():
    """7. Tải file trùng sha256 với hợp đồng đang hoạt động nhận 409."""
    client = TestClient(app)
    headers = _auth_headers("ADMIN")
    pdf_bytes = (CONTRACTS_DIR / "HD-2016_FOOD-FAST.pdf").read_bytes()

    r = client.post(
        "/api/contracts",
        headers=headers,
        data={"supplier_id": "1", "contract_no": "HĐ-DUP-TEST", "doc_type": "CONTRACT", "effective_from": "2018-01-01"},
        files={"file": ("HD-2016_FOOD-FAST.pdf", pdf_bytes, "application/pdf")},
    )
    assert r.status_code == 409


def test_scanned_pdf_fails_clearly():
    """8. PDF chỉ có hình (không có lớp chữ) -> ingest_status=FAILED với đúng thông báo R3.2."""
    client = TestClient(app)
    headers = _auth_headers("ADMIN")
    pdf_bytes = (FIXTURES_DIR / "scanned_blank.pdf").read_bytes()

    sup_id = int(execute_sql(
        """INSERT INTO suppliers (code, name, category, lead_time_days, moq, payment_terms_days)
           VALUES ('SUP_TEST_SCAN', 'NCC thử PDF scan', 'TEST_CAT', 5, 10, 30)
           RETURNING id"""
    )[0]["id"])

    r = client.post(
        "/api/contracts",
        headers=headers,
        data={"supplier_id": str(sup_id), "contract_no": "HĐ-TEST/SCAN-01", "doc_type": "CONTRACT", "effective_from": "2016-01-01"},
        files={"file": ("scanned_blank.pdf", pdf_bytes, "application/pdf")},
    )
    assert r.status_code == 202
    cid = r.json()["id"]

    detail = client.get(f"/api/contracts/{cid}", headers=headers).json()
    assert detail["ingest_status"] == "FAILED"
    assert detail["ingest_error"] == SCAN_ERROR_MSG


def test_alt_numbering():
    """9. File đánh số 'Điều 3' rồi '1.', '2.' và 'a)', 'b)': clause_no là '3.1', '3.2', ý a)/b) ở chung đoạn."""
    parsed = parse_contract_file(FIXTURES_DIR / "alt_numbering.pdf")
    res = chunk_contract(
        parsed,
        contract_no="HĐ-ALT-01",
        supplier_name="NCC mẫu",
        doc_type="CONTRACT",
        effective_from=dt.date(2016, 1, 1),
    )
    assert res.structure_mode == "CLAUSE"
    c31 = next(c for c in res.chunks if c.clause_no == "3.1")
    c32 = next(c for c in res.chunks if c.clause_no == "3.2")
    assert "a)" in c31.text and "b)" in c31.text
    assert "a)" in c32.text and "b)" in c32.text
    assert all(c.clause_no not in ("a", "b") for c in res.chunks)


def test_paragraph_mode():
    """10. File không có chữ 'Điều' -> structure_mode=PARAGRAPH, có cảnh báo, đoạn ~250-350 từ, có số trang."""
    parsed = parse_contract_file(FIXTURES_DIR / "paragraph_only.pdf")
    res = chunk_contract(
        parsed,
        contract_no="HĐ-PARA-01",
        supplier_name="NCC không chia Điều",
        doc_type="CONTRACT",
        effective_from=dt.date(2016, 1, 1),
    )
    assert res.structure_mode == "PARAGRAPH"
    assert PARAGRAPH_WARN in res.warnings
    assert len(res.chunks) == 2
    for ch in res.chunks:
        wc = len(ch.text.split())
        assert 200 <= wc <= 350, f"{ch.clause_ref} có {wc} từ"
        assert ch.page_start is not None and ch.page_end is not None
        assert ch.clause_ref.startswith("Đoạn ")


def test_preview_saves_nothing():
    """11. Gọi /preview không thêm dòng nào vào DB và không tạo file nào trong storage/."""
    import backend.core.config as config

    client = TestClient(app)
    headers = _auth_headers("ADMIN")
    storage_dir = config.get_contract_storage_dir()
    storage_dir.mkdir(parents=True, exist_ok=True)

    before_contracts = int(execute_sql("SELECT COUNT(*) AS c FROM contracts")[0]["c"])
    before_chunks = int(execute_sql("SELECT COUNT(*) AS c FROM contract_chunks")[0]["c"])
    before_files = set(p.name for p in storage_dir.iterdir())

    pdf_bytes = (FIXTURES_DIR / "paragraph_only.pdf").read_bytes()
    r = client.post(
        "/api/contracts/preview",
        headers=headers,
        data={"supplier_id": "1", "contract_no": "HĐ-PREVIEW-ONLY", "doc_type": "CONTRACT", "effective_from": "2016-06-01", "effective_to": "2016-12-31"},
        files={"file": ("paragraph_only.pdf", pdf_bytes, "application/pdf")},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["structure_mode"] == "PARAGRAPH"
    assert PARAGRAPH_WARN in body["warnings"]
    assert len(body["overlapping_contracts"]) >= 1

    after_contracts = int(execute_sql("SELECT COUNT(*) AS c FROM contracts")[0]["c"])
    after_chunks = int(execute_sql("SELECT COUNT(*) AS c FROM contract_chunks")[0]["c"])
    after_files = set(p.name for p in storage_dir.iterdir())

    assert after_contracts == before_contracts
    assert after_chunks == before_chunks
    assert after_files == before_files


def test_overlap_409_and_replace(monkeypatch):
    """12. HĐ mới chồng thời gian -> 409; gửi kèm replace_contract_id -> rút effective_to HĐ cũ = eff_from - 1."""
    monkeypatch.setattr("backend.core.contract_ingest.embed_texts", _deterministic_fake_embed)
    monkeypatch.setattr("backend.core.contract_search.embed_query", lambda q: _deterministic_fake_embed([q])[0])

    client = TestClient(app)
    headers = _auth_headers("ADMIN")

    sup_id = int(execute_sql(
        """INSERT INTO suppliers (code, name, category, lead_time_days, moq, payment_terms_days)
           VALUES ('SUP_TEST_OVL', 'NCC thử chồng thời gian', 'TEST_CAT', 5, 10, 30)
           RETURNING id"""
    )[0]["id"])

    # Tải HĐ cũ (01/01/2016 -> 31/12/2016)
    old_bytes = _unique_pdf_bytes(FIXTURES_DIR / "alt_numbering.pdf", "overlap-old")
    r_old = client.post(
        "/api/contracts",
        headers=headers,
        data={"supplier_id": str(sup_id), "contract_no": "HĐ-2016/OVL-OLD", "doc_type": "CONTRACT", "effective_from": "2016-01-01", "effective_to": "2016-12-31"},
        files={"file": ("alt_numbering.pdf", old_bytes, "application/pdf")},
    )
    assert r_old.status_code == 202
    old_id = r_old.json()["id"]

    # Tải HĐ mới chồng thời gian (01/07/2016 -> 31/12/2016) không có replace_contract_id -> 409
    new_bytes = _unique_pdf_bytes(FIXTURES_DIR / "paragraph_only.pdf", "overlap-new")
    r_conflict = client.post(
        "/api/contracts",
        headers=headers,
        data={"supplier_id": str(sup_id), "contract_no": "HĐ-2016/OVL-NEW", "doc_type": "CONTRACT", "effective_from": "2016-07-01", "effective_to": "2016-12-31"},
        files={"file": ("paragraph_only.pdf", new_bytes, "application/pdf")},
    )
    assert r_conflict.status_code == 409
    assert r_conflict.json()["detail"]["overlapping_contracts"][0]["id"] == old_id

    # Gửi kèm replace_contract_id -> 202 và HĐ cũ bị cắt về 30/06/2016
    r_ok = client.post(
        "/api/contracts",
        headers=headers,
        data={
            "supplier_id": str(sup_id),
            "contract_no": "HĐ-2016/OVL-NEW",
            "doc_type": "CONTRACT",
            "effective_from": "2016-07-01",
            "effective_to": "2016-12-31",
            "replace_contract_id": str(old_id),
        },
        files={"file": ("paragraph_only.pdf", new_bytes, "application/pdf")},
    )
    assert r_ok.status_code == 202

    old_after = client.get(f"/api/contracts/{old_id}", headers=headers).json()
    assert old_after["effective_to"] == "2016-06-30"

    # Hỏi tại as_of trước 01/07/2016 vẫn ra HĐ cũ
    res_hist = search_contract_clauses("đóng gói thùng carton hai lớp", supplier=sup_id, as_of="2016-05-22")
    assert res_hist["found"] is True
    assert all(c["contract_no"] == "HĐ-2016/OVL-OLD" for c in res_hist["clauses"])


def test_amendment_without_target_warns(monkeypatch):
    """13. Phụ lục không có câu 'được sửa đổi như sau' có cảnh báo; gọi PUT amendment-targets xong thì thay khoản gốc."""
    monkeypatch.setattr("backend.core.contract_ingest.embed_texts", _deterministic_fake_embed)
    monkeypatch.setattr("backend.core.contract_search.embed_query", lambda q: _deterministic_fake_embed([q])[0])

    client = TestClient(app)
    headers = _auth_headers("ADMIN")

    sup_id = int(execute_sql(
        """INSERT INTO suppliers (code, name, category, lead_time_days, moq, payment_terms_days)
           VALUES ('SUP_TEST_MAN', 'NCC thử phụ lục thủ công', 'TEST_CAT', 5, 10, 30)
           RETURNING id"""
    )[0]["id"])

    # Tải HĐ gốc (alt_numbering có Điều 2 · Khoản 2.1 và Điều 3 · Khoản 3.1)
    base_bytes = _unique_pdf_bytes(FIXTURES_DIR / "alt_numbering.pdf", "manual-base")
    r_base = client.post(
        "/api/contracts",
        headers=headers,
        data={"supplier_id": str(sup_id), "contract_no": "HĐ-2016/MAN-BASE", "doc_type": "CONTRACT", "effective_from": "2016-01-01", "effective_to": "2016-12-31"},
        files={"file": ("alt_numbering.pdf", base_bytes, "application/pdf")},
    )
    assert r_base.status_code == 202

    # Tải phụ lục không có câu 'được sửa đổi như sau'
    am_bytes = _unique_pdf_bytes(FIXTURES_DIR / "amendment_no_target.pdf", "manual-am")
    r_am = client.post(
        "/api/contracts",
        headers=headers,
        data={
            "supplier_id": str(sup_id),
            "contract_no": "PL-2016/MAN-01",
            "doc_type": "AMENDMENT",
            "parent_contract_no": "HĐ-2016/MAN-BASE",
            "effective_from": "2016-04-01",
            "effective_to": "2016-12-31",
        },
        files={"file": ("amendment_no_target.pdf", am_bytes, "application/pdf")},
    )
    assert r_am.status_code == 202
    am_id = r_am.json()["id"]

    am_detail = client.get(f"/api/contracts/{am_id}", headers=headers).json()
    assert am_detail["ingest_status"] == "READY"
    assert AMENDMENT_NO_TARGET_WARN in am_detail["ingest_warnings"]
    assert am_detail["amendment_targets"] == []

    # Gán thủ công khoản 3.1 bị sửa bằng đoạn 1.1 của phụ lục
    am_chunk_id = am_detail["chunks"][0]["id"]
    r_put = client.put(
        f"/api/contracts/{am_id}/amendment-targets",
        headers=headers,
        json={"targets": [{"target_clause_no": "3.1", "amendment_chunk_id": am_chunk_id}]},
    )
    assert r_put.status_code == 200
    assert r_put.json()["targets"][0]["source"] == "MANUAL"

    # Tìm nội dung của khoản 3.1 -> đoạn phụ lục thay thế khoản 3.1 gốc
    res = search_contract_clauses("đóng gói thùng carton hai lớp", supplier=sup_id, as_of="2016-05-22")
    assert res["found"] is True
    assert any(c["contract_no"] == "PL-2016/MAN-01" and c.get("supersedes", {}).get("clause_no") == "3.1" for c in res["clauses"])
    assert not any(c["contract_no"] == "HĐ-2016/MAN-BASE" and c["clause_no"] == "3.1" for c in res["clauses"])


def test_resolve_supplier_by_real_name():
    """14 (1B2). resolve_supplier chỉ khớp theo tên/mã thật trong bảng suppliers, không ánh xạ theo phân khúc."""
    s1, err1, _ = resolve_supplier("NCC giao chậm (FOODS)")
    assert err1 is None and s1 is not None and s1["code"] == "SUP_FOOD_CHEAP"

    s2, err2, _ = resolve_supplier("ncc giao cham foods")
    assert err2 is None and s2 is not None and s2["code"] == "SUP_FOOD_CHEAP"

    s3, err3, sug3 = resolve_supplier("NCC giá rẻ (FOODS)")
    assert s3 is None and err3 == "SUPPLIER_NOT_FOUND"
    assert len(sug3) == 3
    assert set(sug3) == {
        "NCC giao nhanh (FOODS)",
        "NCC cân bằng (FOODS)",
        "NCC giao chậm (FOODS)",
    }

    s4, err4, _ = resolve_supplier("NCC giá rẻ (HOBBIES)")
    assert err4 is None and s4 is not None and s4["code"] == "SUP_HOBB_CHEAP"

    s5, err5, _ = resolve_supplier("SUP_FOOD_CHEAP")
    assert err5 is None and s5 is not None and s5["code"] == "SUP_FOOD_CHEAP"


def test_reingest_preserves_manual_targets(monkeypatch):
    """15 (1B2). Nạp lại phụ lục giữ nguyên target MANUAL và trỏ đúng sang chunk_id mới sau khi chia lại."""
    monkeypatch.setattr("backend.core.contract_ingest.embed_texts", _deterministic_fake_embed)
    client = TestClient(app)
    headers = _auth_headers("ADMIN")

    sup_id = int(execute_sql(
        """INSERT INTO suppliers (code, name, category, lead_time_days, moq, payment_terms_days)
           VALUES ('SUP_TEST_REING', 'NCC thử reingest manual', 'TEST_CAT', 5, 10, 30)
           RETURNING id"""
    )[0]["id"])

    r_base = client.post(
        "/api/contracts",
        headers=headers,
        data={"supplier_id": str(sup_id), "contract_no": "HĐ-2016/REING-BASE", "doc_type": "CONTRACT", "effective_from": "2016-01-01", "effective_to": "2016-12-31"},
        files={"file": ("alt_numbering.pdf", _unique_pdf_bytes(FIXTURES_DIR / "alt_numbering.pdf", "reing-base"), "application/pdf")},
    )
    assert r_base.status_code == 202

    r_am = client.post(
        "/api/contracts",
        headers=headers,
        data={
            "supplier_id": str(sup_id),
            "contract_no": "PL-2016/REING-01",
            "doc_type": "AMENDMENT",
            "parent_contract_no": "HĐ-2016/REING-BASE",
            "effective_from": "2016-04-01",
            "effective_to": "2016-12-31",
        },
        files={"file": ("amendment_no_target.pdf", _unique_pdf_bytes(FIXTURES_DIR / "amendment_no_target.pdf", "reing-am"), "application/pdf")},
    )
    assert r_am.status_code == 202
    am_id = r_am.json()["id"]

    before_detail = client.get(f"/api/contracts/{am_id}", headers=headers).json()
    old_chunk = before_detail["chunks"][0]
    old_chunk_id = old_chunk["id"]
    old_clause_no = old_chunk["clause_no"]

    # Gán target MANUAL vào đoạn 1.1 của phụ lục
    r_put = client.put(
        f"/api/contracts/{am_id}/amendment-targets",
        headers=headers,
        json={"targets": [{"target_clause_no": "3.1", "amendment_chunk_id": old_chunk_id}]},
    )
    assert r_put.status_code == 200

    # Nạp lại phụ lục -> chunk_id thay đổi nhưng target MANUAL vẫn còn và trỏ đúng chunk mới
    r_re = client.post(f"/api/contracts/{am_id}/reingest", headers=headers)
    assert r_re.status_code == 202

    after_detail = client.get(f"/api/contracts/{am_id}", headers=headers).json()
    assert after_detail["ingest_status"] == "READY"
    new_chunk = next(c for c in after_detail["chunks"] if c["clause_no"] == old_clause_no)
    assert new_chunk["id"] != old_chunk_id

    targets = after_detail["amendment_targets"]
    assert len(targets) == 1
    assert targets[0]["source"] == "MANUAL"
    assert targets[0]["target_clause_no"] == "3.1"
    assert targets[0]["amendment_chunk_id"] == new_chunk["id"]


# ============================================================================
# PHẦN 2: 7 TEST CẦN BGE-M3 (@pytest.mark.embed)
# ============================================================================

@pytest.mark.embed
@requires_embed
def test_supersede_amendment():
    """14. B01: đoạn phụ lục PL-SĐ01/HĐ-2016/FOOD-BAL có mặt, đoạn 4.1 gốc không có."""
    res = search_contract_clauses(
        "NCC cân bằng (FOODS) giao hàng trong bao nhiêu ngày?",
        supplier="NCC cân bằng (FOODS)",
        as_of="2016-05-22",
    )
    assert res["found"] is True
    clauses = res["clauses"]
    assert any(c["contract_no"] == "PL-SĐ01/HĐ-2016/FOOD-BAL" and "5 ngày" in c["text"] for c in clauses)
    assert not any(c["contract_no"] == "HĐ-2016/FOOD-BAL" and c["clause_no"] == "4.1" for c in clauses)
    am = next(c for c in clauses if c["contract_no"] == "PL-SĐ01/HĐ-2016/FOOD-BAL")
    assert am["supersedes"]["clause_no"] == "4.1"


@pytest.mark.embed
@requires_embed
def test_pending_amendment():
    """15. B03: đoạn 6.1 gốc kèm pending_amendment (PL-SĐ01/HĐ-2016/HOBB-FAST hiệu lực 01/07/2016)."""
    res = search_contract_clauses(
        "NCC giao nhanh (HOBBIES) cho thanh toán bao nhiêu ngày?",
        supplier="NCC giao nhanh (HOBBIES)",
        as_of="2016-05-22",
    )
    assert res["found"] is True
    c61 = next(
        (c for c in res["clauses"] if c["contract_no"] == "HĐ-2016/HOBB-FAST" and c["clause_no"] == "6.1"),
        None,
    )
    assert c61 is not None
    assert c61.get("pending_amendment") is not None
    assert c61["pending_amendment"]["contract_no"] == "PL-SĐ01/HĐ-2016/HOBB-FAST"
    assert c61["pending_amendment"]["effective_from"] == "2016-07-01"


@pytest.mark.embed
@requires_embed
def test_no_active_contract():
    """16. B04: NCC giá rẻ (HOUSEHOLD) hết hạn tại 22/05/2016 -> NO_ACTIVE_CONTRACT."""
    res = search_contract_clauses(
        "Hợp đồng với NCC giá rẻ (HOUSEHOLD) quy định giao hàng mấy ngày?",
        supplier="NCC giá rẻ (HOUSEHOLD)",
        as_of="2016-05-22",
    )
    assert res["found"] is False
    assert res["reason"] == "NO_ACTIVE_CONTRACT"
    assert res["latest_contract"]["contract_no"] == "HĐ-2015/HOUS-CHEAP"
    assert res["latest_contract"]["effective_to"] == "2016-03-31"


@pytest.mark.embed
@requires_embed
def test_as_of_2015():
    """17. B06: hỏi với as_of trong năm 2015 -> ra HĐ-2015/FOOD-FAST 7.1, không ra HĐ-2016."""
    res = search_contract_clauses(
        "Năm 2015 NCC giao nhanh (FOODS) bị phạt giao trễ theo mức nào?",
        supplier="NCC giao nhanh (FOODS)",
        as_of="2015-06-01",
    )
    assert res["found"] is True
    assert any(c["contract_no"] == "HĐ-2015/FOOD-FAST" and c["clause_no"] == "7.1" for c in res["clauses"])
    assert all(c["contract_no"] != "HĐ-2016/FOOD-FAST" for c in res["clauses"])


@pytest.mark.embed
@requires_embed
def test_unaccent_query():
    """18. D01: câu hỏi không dấu 'ncc giao cham foods cam ket giao dung han bao nhieu' -> HĐ-2016/FOOD-CHEAP 4.2."""
    res = search_contract_clauses(
        "ncc giao cham foods cam ket giao dung han bao nhieu",
        supplier="ncc giao cham foods",
        as_of="2016-05-22",
    )
    assert res["found"] is True
    assert any(c["contract_no"] == "HĐ-2016/FOOD-CHEAP" and c["clause_no"] == "4.2" for c in res["clauses"])


@pytest.mark.embed
@requires_embed
def test_recall_at5_ge_090():
    """19. N1 Recall@5 >= 0.90, N3 = 4/4, N4 = 4/4 trên toàn bộ bộ 40 câu."""
    res = run_search_eval(out_dir=None, use_supplier=True, warmup=True)
    assert res["n1_recall_at5"] >= 0.90, f"Recall@5={res['n1_recall_at5']} < 0.90; failed={res['failed_n1']}"
    assert res["n3_passed"] == res["n3_total"] == 4
    assert res["n4_passed"] == res["n4_total"] == 4


@pytest.mark.embed
@requires_embed
def test_new_contract_searchable_immediately():
    """20. Tải một hợp đồng mẫu mới cho NCC thử (DB test), chờ READY, tìm ngay ra đoạn không cần khởi động lại."""
    client = TestClient(app)
    headers = _auth_headers("ADMIN")

    sup_id = int(execute_sql(
        """INSERT INTO suppliers (code, name, category, lead_time_days, moq, payment_terms_days)
           VALUES ('SUP_TEST_LIVE', 'NCC thử tìm ngay', 'TEST_CAT', 4, 15, 25)
           RETURNING id"""
    )[0]["id"])

    pdf_bytes = _unique_pdf_bytes(FIXTURES_DIR / "alt_numbering.pdf", "live-immediate")
    r_up = client.post(
        "/api/contracts",
        headers=headers,
        data={
            "supplier_id": str(sup_id),
            "contract_no": "HĐ-2016/LIVE-NEW",
            "doc_type": "CONTRACT",
            "effective_from": "2016-01-01",
            "effective_to": "2016-12-31",
        },
        files={"file": ("alt_numbering.pdf", pdf_bytes, "application/pdf")},
    )
    assert r_up.status_code == 202
    cid = r_up.json()["id"]

    detail = client.get(f"/api/contracts/{cid}", headers=headers).json()
    assert detail["ingest_status"] == "READY"
    assert detail["chunk_count"] >= 3

    r_search = client.get(
        "/api/contracts/search",
        headers=headers,
        params={"q": "Đóng gói thùng carton hai lớp và biên bản kiểm đếm", "supplier": str(sup_id), "as_of": "2016-05-22"},
    )
    assert r_search.status_code == 200
    body = r_search.json()
    assert body["found"] is True
    assert any(c["contract_no"] == "HĐ-2016/LIVE-NEW" and c["clause_no"] == "3.1" for c in body["clauses"])
