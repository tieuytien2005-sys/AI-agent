"""Chia hợp đồng theo cấu trúc pháp lý Điều/Khoản, các mức dự phòng (R3.3) và phụ lục sửa đổi."""
from __future__ import annotations

import datetime as dt
import re
import unicodedata
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from backend.core.contract_parser import ParsedDocument, ParsedLine

PARAGRAPH_WARN = "Không nhận ra cấu trúc Điều/Khoản; trích dẫn sẽ chỉ ghi số đoạn và trang"
AMENDMENT_NO_TARGET_WARN = (
    "Chưa xác định được khoản bị sửa. Phụ lục vẫn tìm được nhưng chưa thay khoản gốc"
)

MAX_CLAUSE_WORDS = 350
PARA_TARGET_MIN = 250
PARA_TARGET_MAX = 350
TABLE_CHUNK_ROWS = 10

_ARTICLE_RE = re.compile(r"^(?:Điều|ĐIỀU)\s+(\d+)\s*[\.\:\-–—]?\s*(.*)$")
_CLAUSE_NM_RE = re.compile(r"^(?:Khoản\s+)?(\d+\.\d+)\s*[\.\:\-–—]?\s*(.*)$")
_CLAUSE_SIMPLE_RE = re.compile(r"^(?:Khoản\s+(\d+)\s*[\.\:\-–—]?|(\d+)\s*[\.\)])\s+(.*)$")
_APPENDIX_RE = re.compile(r"^(?:PHỤ\s+LỤC|Phụ\s+lục)\s+0?(\d+)\b(.*)$")
_SIGNATURE_RE = re.compile(
    r"^(?:ĐẠI\s+DIỆN\s+BÊN\s+[AB]\b|\(Ký,\s*ghi\s*rõ\s*họ\s*tên)",
    re.IGNORECASE,
)
_TABLE_HEADER_RE = re.compile(r"^STT\b.*(?:Mã\s+hàng|Đơn\s+giá)", re.IGNORECASE)
_PDF_TABLE_ROW_RE = re.compile(
    r"^(\d+)\s+([A-Z0-9_]+)\s+([A-Z0-9_]+)\s+([\d.,]+(?:\s*USD)?)$"
)
_AMENDMENT_TARGET_RE = re.compile(
    r"Khoản\s+(\d+(?:\.\d+)?)\s+Điều\s+(\d+)[^\n:]*?(?:được\s+)?sửa\s+đổi\s+như\s+sau\s*:",
    re.IGNORECASE,
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?;])\s+")


@dataclass
class ContractChunkData:
    clause_ref: str
    article_no: Optional[int]
    clause_no: Optional[str]
    heading: str
    page_start: Optional[int]
    page_end: Optional[int]
    text: str
    embed_text: str
    ord: int
    target_clause_no: Optional[str] = None
    table_row_count: int = 0


@dataclass
class ChunkingResult:
    structure_mode: str  # 'CLAUSE' | 'ARTICLE' | 'PARAGRAPH'
    chunks: List[ContractChunkData] = field(default_factory=list)
    amendment_targets: List[Tuple[int, str]] = field(default_factory=list)  # (chunk_ord, target_clause_no)
    warnings: List[str] = field(default_factory=list)


def _nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s or "")


def _word_count(text: str) -> int:
    return len(text.split())


def _split_long_text(text: str, max_words: int = MAX_CLAUSE_WORDS) -> List[str]:
    """Tách đoạn > 350 từ theo câu, chồng lấp 1 câu, không cắt giữa câu."""
    if _word_count(text) <= max_words:
        return [text]

    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(text.strip()) if s.strip()]
    if len(sentences) <= 1:
        return [text]

    parts: List[str] = []
    idx = 0
    n = len(sentences)
    while idx < n:
        cur: List[str] = []
        cur_words = 0
        start_idx = idx
        while idx < n:
            w = _word_count(sentences[idx])
            if cur and cur_words + w > max_words:
                break
            cur.append(sentences[idx])
            cur_words += w
            idx += 1
        parts.append(" ".join(cur))
        if idx < n and len(cur) > 1 and idx - 1 > start_idx:
            # Chồng lấp 1 câu với đoạn trước
            idx -= 1
    return parts


def _join_lines(lines: List[ParsedLine]) -> Tuple[str, Optional[int], Optional[int]]:
    text = _nfc(" ".join(ln.text.strip() for ln in lines if ln.text.strip())).strip()
    pages = [ln.page for ln in lines if ln.page is not None]
    if pages:
        return text, min(pages), max(pages)
    return text, None, None


def _build_embed_text(
    *,
    contract_no: str,
    supplier_name: str,
    doc_type: str,
    effective_from: Optional[dt.date],
    clause_ref: str,
    clause_no: Optional[str],
    heading: str,
    text: str,
) -> str:
    if doc_type == "AMENDMENT":
        eff_str = effective_from.strftime("%d/%m/%Y") if effective_from else ""
        suffix = f" (Phụ lục sửa đổi, hiệu lực từ {eff_str})" if eff_str else " (Phụ lục sửa đổi)"
        head_part = f" · {heading}" if heading else ""
        return _nfc(f"Phụ lục {contract_no}{suffix} · {supplier_name}{head_part} · {clause_ref}: {text}")

    if clause_no:
        head_part = heading or clause_ref
        return _nfc(f"Hợp đồng {contract_no} · {supplier_name} · {head_part} · Khoản {clause_no}: {text}")
    if heading and heading != clause_ref:
        return _nfc(f"Hợp đồng {contract_no} · {supplier_name} · {heading} · {clause_ref}: {text}")
    return _nfc(f"Hợp đồng {contract_no} · {supplier_name} · {clause_ref}: {text}")


def _split_body_and_appendix(
    lines: List[ParsedLine], doc_type: str
) -> Tuple[List[ParsedLine], List[ParsedLine]]:
    """Tách phần thân hợp đồng và Phụ lục 01 (bảng đơn giá trần)."""
    if doc_type == "AMENDMENT":
        return lines, []
    for idx, ln in enumerate(lines):
        if _APPENDIX_RE.match(ln.text):
            return lines[:idx], lines[idx:]
    return lines, []


def _parse_appendix_chunks(
    appendix_lines: List[ParsedLine],
    contract_no: str,
    supplier_name: str,
    doc_type: str,
    effective_from: Optional[dt.date],
    start_ord: int,
) -> List[ContractChunkData]:
    if not appendix_lines:
        return []

    heading_line = appendix_lines[0].text.strip()
    m_app = _APPENDIX_RE.match(heading_line)
    app_no = m_app.group(1).zfill(2) if m_app else "01"
    heading = f"Phụ lục {app_no} — Bảng đơn giá trần"

    header_str: Optional[str] = None
    data_rows: List[Tuple[str, Optional[int]]] = []

    for ln in appendix_lines[1:]:
        txt = ln.text.strip()
        if not txt:
            continue
        if ln.is_table and ln.table_cells:
            first_cell = ln.table_cells[0].strip().upper()
            if first_cell == "STT":
                if header_str is None:
                    header_str = " | ".join(ln.table_cells)
                continue
            data_rows.append((" | ".join(ln.table_cells), ln.page))
            continue

        if _TABLE_HEADER_RE.match(txt):
            if header_str is None:
                header_str = "STT | Mã hàng | Cửa hàng | Đơn giá trần (USD)"
            continue

        m_row = _PDF_TABLE_ROW_RE.match(txt)
        if m_row:
            formatted = " | ".join(m_row.groups())
            data_rows.append((formatted, ln.page))

    if not data_rows:
        return []

    if header_str is None:
        header_str = "STT | Mã hàng | Cửa hàng | Đơn giá trần (USD)"

    chunks: List[ContractChunkData] = []
    ord_idx = start_ord
    for i in range(0, len(data_rows), TABLE_CHUNK_ROWS):
        batch = data_rows[i : i + TABLE_CHUNK_ROWS]
        row_start = i + 1
        row_end = i + len(batch)
        clause_ref = f"Phụ lục {app_no} · dòng {row_start}–{row_end}"
        text = _nfc("\n".join([header_str] + [r[0] for r in batch]))
        pages = [r[1] for r in batch if r[1] is not None]
        p_start = min(pages) if pages else None
        p_end = max(pages) if pages else None
        embed_text = _build_embed_text(
            contract_no=contract_no,
            supplier_name=supplier_name,
            doc_type=doc_type,
            effective_from=effective_from,
            clause_ref=clause_ref,
            clause_no=None,
            heading=heading,
            text=text,
        )
        chunks.append(
            ContractChunkData(
                clause_ref=clause_ref,
                article_no=None,
                clause_no=None,
                heading=heading,
                page_start=p_start,
                page_end=p_end,
                text=text,
                embed_text=embed_text,
                ord=ord_idx,
                table_row_count=len(batch),
            )
        )
        ord_idx += 1
    return chunks


def _chunk_paragraph_mode(
    lines: List[ParsedLine],
    contract_no: str,
    supplier_name: str,
    doc_type: str,
    effective_from: Optional[dt.date],
) -> List[ContractChunkData]:
    """Mức dự phòng PARAGRAPH: gộp đoạn văn đến khoảng 250–350 từ, giữ nguyên số trang."""
    # Gom dòng thành các đoạn sơ cấp (ngắt khi thấy kết câu hoặc đổi trang dài), sau đó gộp theo số từ
    units: List[Tuple[str, Optional[int]]] = []
    for ln in lines:
        if _SIGNATURE_RE.match(ln.text):
            break
        txt = _nfc(ln.text).strip()
        if not txt:
            continue
        if _word_count(txt) > PARA_TARGET_MAX:
            for part in _split_long_text(txt, PARA_TARGET_MAX):
                units.append((part, ln.page))
        else:
            units.append((txt, ln.page))

    groups: List[Tuple[List[str], List[int]]] = []
    cur_texts: List[str] = []
    cur_pages: List[int] = []
    cur_words = 0

    for txt, page in units:
        w = _word_count(txt)
        if cur_texts and (
            cur_words + w > PARA_TARGET_MAX
            or (cur_words >= PARA_TARGET_MIN and cur_words + w > 320)
        ):
            groups.append((cur_texts, cur_pages))
            cur_texts = []
            cur_pages = []
            cur_words = 0
        cur_texts.append(txt)
        if page is not None:
            cur_pages.append(page)
        cur_words += w

    if cur_texts:
        groups.append((cur_texts, cur_pages))

    chunks: List[ContractChunkData] = []
    for idx, (texts, pages) in enumerate(groups, start=1):
        clause_ref = f"Đoạn {idx}"
        body = _nfc(" ".join(texts)).strip()
        p_start = min(pages) if pages else None
        p_end = max(pages) if pages else None
        embed_text = _build_embed_text(
            contract_no=contract_no,
            supplier_name=supplier_name,
            doc_type=doc_type,
            effective_from=effective_from,
            clause_ref=clause_ref,
            clause_no=None,
            heading="",
            text=body,
        )
        chunks.append(
            ContractChunkData(
                clause_ref=clause_ref,
                article_no=None,
                clause_no=None,
                heading="",
                page_start=p_start,
                page_end=p_end,
                text=body,
                embed_text=embed_text,
                ord=idx,
            )
        )
    return chunks


def _extract_amendment_target(text: str) -> Optional[str]:
    m = _AMENDMENT_TARGET_RE.search(text)
    if not m:
        return None
    raw_clause = m.group(1).strip()
    art_no = m.group(2).strip()
    if "." in raw_clause:
        return raw_clause
    return f"{art_no}.{raw_clause}"


def chunk_contract(
    parsed: ParsedDocument,
    *,
    contract_no: str,
    supplier_name: str,
    doc_type: str = "CONTRACT",
    effective_from: Optional[dt.date] = None,
) -> ChunkingResult:
    """Chia văn bản hợp đồng thành các đoạn có ngữ cảnh theo quy tắc R3.3."""
    body_lines, appendix_lines = _split_body_and_appendix(parsed.lines, doc_type)
    warnings: List[str] = []

    # 1. Gom các dòng theo Điều (Article)
    articles: List[Tuple[int, str, List[ParsedLine]]] = []
    cur_art_no: Optional[int] = None
    cur_art_heading: str = ""
    cur_art_lines: List[ParsedLine] = []

    for ln in body_lines:
        txt = _nfc(ln.text).strip()
        if not txt:
            continue
        if _SIGNATURE_RE.match(txt):
            break
        m_art = _ARTICLE_RE.match(txt)
        if m_art:
            if cur_art_no is not None:
                articles.append((cur_art_no, cur_art_heading, cur_art_lines))
            cur_art_no = int(m_art.group(1))
            rest = m_art.group(2).strip()
            cur_art_heading = f"Điều {cur_art_no}. {rest}" if rest else f"Điều {cur_art_no}"
            cur_art_lines = []
        elif cur_art_no is not None:
            cur_art_lines.append(ParsedLine(text=txt, page=ln.page, is_table=ln.is_table, table_cells=ln.table_cells))

    if cur_art_no is not None:
        articles.append((cur_art_no, cur_art_heading, cur_art_lines))

    # 2. Nếu không nhận ra Điều nào -> chế độ dự phòng PARAGRAPH
    if not articles:
        warnings.append(PARAGRAPH_WARN)
        chunks = _chunk_paragraph_mode(
            body_lines, contract_no, supplier_name, doc_type, effective_from
        )
        appendix_chunks = _parse_appendix_chunks(
            appendix_lines, contract_no, supplier_name, doc_type, effective_from, len(chunks) + 1
        )
        chunks.extend(appendix_chunks)

        amendment_targets: List[Tuple[int, str]] = []
        if doc_type == "AMENDMENT":
            for ch in chunks:
                tgt = _extract_amendment_target(ch.text)
                if tgt:
                    ch.target_clause_no = tgt
                    amendment_targets.append((ch.ord, tgt))
            if not amendment_targets:
                warnings.append(AMENDMENT_NO_TARGET_WARN)

        return ChunkingResult(
            structure_mode="PARAGRAPH",
            chunks=chunks,
            amendment_targets=amendment_targets,
            warnings=warnings,
        )

    # 3. Chia từng Điều thành các Khoản (nếu có); không có khoản thì cả Điều là 1 đoạn
    chunks: List[ContractChunkData] = []
    amendment_targets: List[Tuple[int, str]] = []
    any_clause_found = False
    ord_idx = 1

    for art_no, art_heading, art_lines in articles:
        clauses: List[Tuple[str, List[ParsedLine]]] = []
        cur_clause_no: Optional[str] = None
        cur_clause_lines: List[ParsedLine] = []

        for ln in art_lines:
            txt = ln.text
            matched_clause_no: Optional[str] = None

            m_nm = _CLAUSE_NM_RE.match(txt)
            if m_nm:
                cand = m_nm.group(1)
                # Chỉ nhận dạng N.M thuộc Điều hiện tại (hoặc trong Phụ lục sửa đổi)
                if cand.split(".")[0] == str(art_no) or doc_type == "AMENDMENT":
                    matched_clause_no = cand
            else:
                m_simple = _CLAUSE_SIMPLE_RE.match(txt)
                if m_simple:
                    sub_no = m_simple.group(1) or m_simple.group(2)
                    matched_clause_no = f"{art_no}.{sub_no}"

            if matched_clause_no is not None:
                if cur_clause_no is not None:
                    clauses.append((cur_clause_no, cur_clause_lines))
                cur_clause_no = matched_clause_no
                cur_clause_lines = [ln]
            else:
                if cur_clause_no is not None:
                    cur_clause_lines.append(ln)
                else:
                    # Nội dung thuộc Điều trước khi có Khoản đầu tiên
                    cur_clause_lines.append(ln)

        if cur_clause_no is not None:
            clauses.append((cur_clause_no, cur_clause_lines))

        if clauses:
            any_clause_found = True
            for cl_no, cl_lines in clauses:
                full_clause_text, p_start, p_end = _join_lines(cl_lines)
                if not full_clause_text:
                    continue
                target_cl = _extract_amendment_target(full_clause_text) if doc_type == "AMENDMENT" else None
                parts = _split_long_text(full_clause_text, MAX_CLAUSE_WORDS)
                for part_idx, part_text in enumerate(parts):
                    clause_ref = f"Điều {art_no} · Khoản {cl_no}"
                    if target_cl:
                        clause_ref = f"{clause_ref} (sửa Khoản {target_cl})"
                    if len(parts) > 1:
                        clause_ref = f"{clause_ref} (phần {part_idx + 1})"
                    embed_text = _build_embed_text(
                        contract_no=contract_no,
                        supplier_name=supplier_name,
                        doc_type=doc_type,
                        effective_from=effective_from,
                        clause_ref=clause_ref,
                        clause_no=cl_no,
                        heading=art_heading,
                        text=part_text,
                    )
                    chunks.append(
                        ContractChunkData(
                            clause_ref=clause_ref,
                            article_no=art_no,
                            clause_no=cl_no,
                            heading=art_heading,
                            page_start=p_start,
                            page_end=p_end,
                            text=part_text,
                            embed_text=embed_text,
                            ord=ord_idx,
                            target_clause_no=target_cl,
                        )
                    )
                    if target_cl and part_idx == 0:
                        amendment_targets.append((ord_idx, target_cl))
                    ord_idx += 1
        else:
            # Điều không có Khoản con -> cả Điều là 1 đoạn
            art_text, p_start, p_end = _join_lines(art_lines)
            if not art_text:
                continue
            target_cl = _extract_amendment_target(art_text) if doc_type == "AMENDMENT" else None
            parts = _split_long_text(art_text, MAX_CLAUSE_WORDS)
            for part_idx, part_text in enumerate(parts):
                clause_ref = f"Điều {art_no}"
                if len(parts) > 1:
                    clause_ref = f"{clause_ref} (phần {part_idx + 1})"
                embed_text = _build_embed_text(
                    contract_no=contract_no,
                    supplier_name=supplier_name,
                    doc_type=doc_type,
                    effective_from=effective_from,
                    clause_ref=clause_ref,
                    clause_no=None,
                    heading=art_heading,
                    text=part_text,
                )
                chunks.append(
                    ContractChunkData(
                        clause_ref=clause_ref,
                        article_no=art_no,
                        clause_no=None,
                        heading=art_heading,
                        page_start=p_start,
                        page_end=p_end,
                        text=part_text,
                        embed_text=embed_text,
                        ord=ord_idx,
                        target_clause_no=target_cl,
                    )
                )
                if target_cl and part_idx == 0:
                    amendment_targets.append((ord_idx, target_cl))
                ord_idx += 1

    # 4. Bảng Phụ lục 01 (nếu có)
    appendix_chunks = _parse_appendix_chunks(
        appendix_lines, contract_no, supplier_name, doc_type, effective_from, ord_idx
    )
    chunks.extend(appendix_chunks)

    structure_mode = "CLAUSE" if any_clause_found else "ARTICLE"
    if doc_type == "AMENDMENT" and not amendment_targets:
        warnings.append(AMENDMENT_NO_TARGET_WARN)

    return ChunkingResult(
        structure_mode=structure_mode,
        chunks=chunks,
        amendment_targets=amendment_targets,
        warnings=warnings,
    )
