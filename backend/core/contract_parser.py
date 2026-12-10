"""Đọc nội dung hợp đồng từ file PDF/DOCX theo trang và chuẩn hóa Unicode NFC."""
from __future__ import annotations

import io
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

from docx import Document
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
from pypdf import PdfReader

MAX_FILE_BYTES = 20 * 1024 * 1024  # 20 MB (R3.4)
MAX_PAGES = 100  # 100 trang (R3.4)
MIN_TEXT_CHARS = 200  # Ngưỡng phát hiện PDF scan (R3.2)
SCAN_ERROR_MSG = "File không có lớp chữ (có thể là bản scan) — chưa hỗ trợ OCR"

_PAGE_NUM_RE = re.compile(
    r"^(?:(?:trang|page)\s*\d+(?:\s*/\s*\d+)?|[-–—]?\s*\d+\s*[-–—]?)$",
    re.IGNORECASE,
)
_TABLE_HEADER_RE = re.compile(r"^STT\b", re.IGNORECASE)


class ContractParseError(ValueError):
    """Lỗi chung khi đọc file hợp đồng."""


class UnsupportedFileTypeError(ContractParseError):
    """Định dạng file không được hỗ trợ (chỉ nhận PDF/DOCX)."""


class FileTooLargeError(ContractParseError):
    """File vượt giới hạn kích thước 20 MB hoặc 100 trang (HTTP 413)."""


class ScannedDocumentError(ContractParseError):
    """File không có lớp chữ (< 200 ký tự), nghi là bản scan."""


@dataclass
class ParsedLine:
    text: str
    page: Optional[int] = None
    is_table: bool = False
    table_cells: Optional[List[str]] = None


@dataclass
class ParsedDocument:
    file_type: str  # 'PDF' | 'DOCX'
    page_count: Optional[int]
    lines: List[ParsedLine] = field(default_factory=list)
    full_text: str = ""


def _nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s or "")


def _detect_file_type(filename: str) -> str:
    ext = Path(filename or "").suffix.lower()
    if ext == ".pdf":
        return "PDF"
    if ext == ".docx":
        return "DOCX"
    raise UnsupportedFileTypeError(
        f"Định dạng file '{ext or filename}' không được hỗ trợ. Chỉ chấp nhận file .pdf hoặc .docx."
    )


def _strip_pdf_headers_footers(raw_pages: List[List[str]]) -> List[List[str]]:
    """Loại bỏ số trang và dòng đầu/chân trang lặp lại giống hệt nhau trên nhiều trang."""
    n = len(raw_pages)
    first_counts: Counter[str] = Counter()
    last_counts: Counter[str] = Counter()
    if n >= 3:
        for lines in raw_pages:
            if lines:
                first_counts[lines[0]] += 1
                last_counts[lines[-1]] += 1

    min_repeat = max(3, int(n * 0.6)) if n >= 3 else n + 1
    repeated_headers = {
        line for line, cnt in first_counts.items()
        if cnt >= min_repeat and not _TABLE_HEADER_RE.match(line)
    }
    repeated_footers = {
        line for line, cnt in last_counts.items()
        if cnt >= min_repeat and not _TABLE_HEADER_RE.match(line)
    }

    cleaned_pages: List[List[str]] = []
    for lines in raw_pages:
        page_lines = list(lines)
        while page_lines and (
            _PAGE_NUM_RE.match(page_lines[0]) or page_lines[0] in repeated_headers
        ):
            page_lines.pop(0)
        while page_lines and (
            _PAGE_NUM_RE.match(page_lines[-1]) or page_lines[-1] in repeated_footers
        ):
            page_lines.pop()
        # Bỏ cả các dòng số trang lạc vào giữa do layout PDF
        page_lines = [ln for ln in page_lines if not _PAGE_NUM_RE.match(ln)]
        cleaned_pages.append(page_lines)
    return cleaned_pages


def _parse_pdf(data: bytes) -> ParsedDocument:
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:
        raise ContractParseError(f"Không thể đọc file PDF: {exc}") from exc

    page_count = len(reader.pages)
    if page_count > MAX_PAGES:
        raise FileTooLargeError(
            f"File PDF có {page_count} trang, vượt quá giới hạn tối đa {MAX_PAGES} trang."
        )

    raw_pages: List[List[str]] = []
    for page in reader.pages:
        raw_text = _nfc(page.extract_text() or "")
        page_lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
        raw_pages.append(page_lines)

    cleaned_pages = _strip_pdf_headers_footers(raw_pages)
    parsed_lines: List[ParsedLine] = []
    for page_idx, lines in enumerate(cleaned_pages, start=1):
        for ln in lines:
            parsed_lines.append(ParsedLine(text=ln, page=page_idx))

    full_text = _nfc("\n".join(ln.text for ln in parsed_lines)).strip()
    if len(re.sub(r"\s+", "", full_text)) < MIN_TEXT_CHARS and len(full_text) < MIN_TEXT_CHARS:
        raise ScannedDocumentError(SCAN_ERROR_MSG)

    return ParsedDocument(
        file_type="PDF",
        page_count=page_count,
        lines=parsed_lines,
        full_text=full_text,
    )


def _parse_docx(data: bytes) -> ParsedDocument:
    try:
        doc = Document(io.BytesIO(data))
    except Exception as exc:
        raise ContractParseError(f"Không thể đọc file DOCX: {exc}") from exc

    parsed_lines: List[ParsedLine] = []
    # Duyệt đúng thứ tự đoạn văn và bảng trong body XML
    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            para = Paragraph(child, doc)
            txt = _nfc(para.text).strip()
            if txt:
                for sub in txt.splitlines():
                    sub_s = sub.strip()
                    if sub_s:
                        parsed_lines.append(ParsedLine(text=sub_s, page=None, is_table=False))
        elif isinstance(child, CT_Tbl):
            tbl = Table(child, doc)
            for row in tbl.rows:
                cells = [_nfc(" ".join(c.text.split())) for c in row.cells]
                if any(cells):
                    parsed_lines.append(
                        ParsedLine(
                            text=" | ".join(cells),
                            page=None,
                            is_table=True,
                            table_cells=cells,
                        )
                    )

    full_text = _nfc("\n".join(ln.text for ln in parsed_lines)).strip()
    if len(full_text) < MIN_TEXT_CHARS:
        raise ScannedDocumentError(SCAN_ERROR_MSG)

    return ParsedDocument(
        file_type="DOCX",
        page_count=None,
        lines=parsed_lines,
        full_text=full_text,
    )


def parse_contract_bytes(data: bytes, filename: str) -> ParsedDocument:
    """Kiểm tra giới hạn kích thước và đọc nội dung PDF/DOCX sang ParsedDocument chuẩn NFC."""
    if not data:
        raise ContractParseError("File hợp đồng không được rỗng.")
    if len(data) > MAX_FILE_BYTES:
        mb = len(data) / (1024 * 1024)
        raise FileTooLargeError(
            f"Kích thước file ({mb:.1f} MB) vượt quá giới hạn tối đa 20 MB."
        )
    file_type = _detect_file_type(filename)
    if file_type == "PDF":
        return _parse_pdf(data)
    return _parse_docx(data)


def parse_contract_file(path: Path | str) -> ParsedDocument:
    """Đọc file hợp đồng từ đường dẫn trên đĩa."""
    p = Path(path)
    return parse_contract_bytes(p.read_bytes(), p.name)


def check_upload_limits(data: bytes, filename: str) -> Tuple[str, Optional[int]]:
    """Kiểm tra nhanh giới hạn 20 MB / 100 trang ngay lúc upload (HTTP 413)."""
    if not data:
        raise ContractParseError("File hợp đồng không được rỗng.")
    if len(data) > MAX_FILE_BYTES:
        mb = len(data) / (1024 * 1024)
        raise FileTooLargeError(
            f"Kích thước file ({mb:.1f} MB) vượt quá giới hạn tối đa 20 MB."
        )
    file_type = _detect_file_type(filename)
    if file_type == "PDF":
        try:
            reader = PdfReader(io.BytesIO(data))
        except Exception as exc:
            raise ContractParseError(f"Không thể đọc file PDF: {exc}") from exc
        page_count = len(reader.pages)
        if page_count > MAX_PAGES:
            raise FileTooLargeError(
                f"File PDF có {page_count} trang, vượt quá giới hạn tối đa {MAX_PAGES} trang."
            )
        return file_type, page_count
    return file_type, None
