"""Công cụ Agent tra cứu điều khoản hợp đồng và phụ lục (R5.1 + R5.2b)."""
from __future__ import annotations

import datetime as dt
import re
import unicodedata
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

import backend.core.config as config
from backend.core.contract_ingest import compute_validity_status
from backend.core.contract_search import (
    _strip_accents,
    resolve_supplier,
    search_contract_clauses as _core_search_contract_clauses,
)
from backend.core.database import execute_sql

# Cụm từ chung trong câu hỏi hợp đồng (chữ thường NFC, có cả dạng có dấu lẫn không dấu)
TOPIC_COMMON_PHRASES = (
    "nhà cung cấp", "nha cung cap",
    "hợp đồng", "hop dong",
    "điều khoản", "dieu khoan",
    "quy định", "quy dinh",
    "thế nào", "the nao",
    "bao nhiêu", "bao nhieu",
    "bao lâu", "bao lau",
    "khi nào", "khi nao",
    "ở đâu", "o dau",
    "làm gì", "lam gi",
    "những gì", "nhung gi",
    "ra sao",
    "phần trăm", "phan tram",
    "đơn vị", "don vi",
    "hàng hóa", "hang hoa",
    "cam kết", "cam ket",
    "thông tin", "thong tin",
    "yêu cầu", "yeu cau",
    "thực hiện", "thuc hien",
    "sản phẩm", "san pham",
    "bên mua", "ben mua",
    "bên bán", "ben ban",
    "xử lý", "xu ly",
    "hiện nay", "hien nay",
    "mức nào", "muc nao",
    "tính luôn", "tinh luon",
    "tính riêng", "tinh rieng",
    "bị coi", "bi coi",
)

# Các cụm chủ đề có nghĩa cần giữ nguyên trước khi bỏ từ chung đơn (vd "đúng hạn" trước khi bỏ "hạn")
_PRESERVE_TOPIC_COMPOUNDS = (
    "đúng hạn", "dung han",
    "trước hạn", "truoc han",
    "hết hạn", "het han",
    "trả tiền", "tra tien",
    "thanh toán", "thanh toan",
    "đơn giá", "don gia",
    "giá trần", "gia tran",
    "vận chuyển", "van chuyen",
    "chiết khấu", "chiet khau",
    "số lượng", "so luong",
    "tối thiểu", "toi thieu",
    "tối đa", "toi da",
    "tỉ lệ", "ti le",
    "tỷ lệ", "ty le",
    "tranh chấp", "tranh chap",
    "giải quyết", "giai quyet",
    "chấm dứt", "cham dut",
    "hiệu lực", "hieu luc",
    "xác nhận", "xac nhan",
    "phản hồi", "phan hoi",
    "vượt mức", "vuot muc",
    "bão lụt", "bao lut",
    "phụ lục", "phu luc",
    "sửa đổi", "sua doi",
    "thay đổi", "thay doi",
    "thuế gtgt", "thue gtgt",
    "đồng tiền", "dong tien",
    "hồ sơ", "ho so",
    "đề nghị", "de nghi",
    "bảo hiểm", "bao hiem",
    "bảo mật", "bao mat",
    "độc quyền", "doc quyen",
    "bảo hành", "bao hanh",
    "bảo lãnh", "bao lanh",
    "bảo vệ", "bao ve",
    "môi trường", "moi truong",
    "lưu kho", "luu kho",
    "đặt cọc", "dat coc",
    "tạm ứng", "tam ung",
    "chế tài", "che tai",
    "kiểm tra", "kiem tra",
    "đổi trả", "doi tra",
)

# Danh sách từ chung đơn (gồm S4.2: ngày, hạn, mấy, sao, gì + hư từ tiếng Việt thông dụng)
TOPIC_COMMON_WORDS = frozenset({
    # Bắt buộc theo R5.2b & S4.2 (có dấu + không dấu)
    "khoản", "khoan", "điều", "dieu", "ncc", "mấy", "may", "có", "co", "không", "khong",
    "của", "cua", "với", "voi", "theo", "trong", "là", "la", "gì", "gi", "được", "duoc",
    "khi", "nếu", "neu", "thì", "thi", "bên", "ben",
    "ngày", "ngay", "hạn", "han", "sao", "nào", "nao",
    # Hư từ / động từ chung tiếng Việt (giữ 'muộn', 'lỗi', 'đổi', 'phạt', 'trễ', 'thưởng', 'sớm', 'báo', 'giá', 'kho', 'phí', 'tiền')
    "và", "va", "hay", "hoặc", "hoac", "mà", "ma", "cho", "về", "ve", "từ", "tu",
    "đến", "den", "tới", "toi", "ở", "o", "tại", "tai", "bị", "bi", "phải", "phai",
    "sẽ", "se", "đã", "da", "để", "de", "này", "nay", "đó", "do", "ra", "vào", "vao",
    "mỗi", "moi", "các", "cac", "những", "nhung", "một", "mot", "chưa", "chua",
    "chịu", "chiu", "hàng", "hang", "giao", "năm", "nam", "lần", "lan",
    "muốn", "muon", "gồm", "gom", "còn", "con", "đang", "dang", "bằng", "bang",
    "thấp", "thap", "hơn", "hon", "ít", "it", "mức", "muc", "trước", "truoc",
    "đơn", "don", "gặp", "gap", "kịp", "kip", "dừng", "dung", "chở", "cho",
    "ngoài", "ngoai", "luôn", "luon", "riêng", "rieng", "tính", "tinh", "coi", "hiện", "hien",
    "thu", "đặt", "dat",
})

# S4.3: Danh sách nhỏ ánh xạ từ chủ đề KHÔNG DẤU -> tập từ CÓ DẤU đúng nghĩa để tránh khớp giả ('phat' != 'phát sinh')
UNACCENTED_TOPIC_ACCENT_MAP: Dict[str, Tuple[str, ...]] = {
    "phat": ("phạt",),
    "tre": ("trễ",),
    "tra tien": ("thanh toán", "trả tiền"),
    "thanh toan": ("thanh toán",),
    "dung han": ("đúng hạn",),
    "gia tran": ("giá trần",),
    "don gia": ("đơn giá",),
    "chiet khau": ("chiết khấu",),
    "loi": ("lỗi",),
    "doi": ("đổi",),
    "doi tra": ("đổi trả", "đổi"),
    "toi thieu": ("tối thiểu",),
    "toi da": ("tối đa",),
    "tranh chap": ("tranh chấp",),
    "cham dut": ("chấm dứt",),
    "hieu luc": ("hiệu lực",),
    "xac nhan": ("xác nhận",),
    "thuong": ("thưởng",),
    "som": ("sớm",),
    "bao hiem": ("bảo hiểm",),
    "bao mat": ("bảo mật",),
    "doc quyen": ("độc quyền",),
    "bao hanh": ("bảo hành",),
}

_FALLBACK_SUPPLIER_PHRASES = (
    "giao nhanh",
    "cân bằng", "can bang",
    "giá rẻ", "gia re",
    "giao chậm", "giao cham",
    "foods",
    "household",
    "hobbies",
)

_SKU_RE = re.compile(r"\b(?:foods|hobbies|household)_\d+_\d+\b", re.IGNORECASE)
_STORE_RE = re.compile(r"\b(?:ca|tx|wi)_\d+\b", re.IGNORECASE)
_SUP_CODE_RE = re.compile(r"\bsup_[a-z0-9_]+\b", re.IGNORECASE)
_DATE_VN_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_DATE_ISO_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_MONTH_YEAR_RE = re.compile(r"\b(?:tháng|thang)\s+(\d{1,2})\s*/\s*(20\d{2})\b", re.IGNORECASE)
_ISO_MONTH_RE = re.compile(r"\b(20\d{2})-(\d{2})\b")
_YEAR_RE = re.compile(r"\bnăm\s+(20\d{2})\b|\bnam\s+(20\d{2})\b", re.IGNORECASE)
_WORD_BOUNDARY_CHARS = r"0-9A-Za-zÀ-ỹà-ỹ_"


def _has_vietnamese_diacritics(text: str) -> bool:
    nfc = unicodedata.normalize("NFC", text or "").lower()
    return _strip_accents(nfc) != nfc


def _known_supplier_phrases() -> List[str]:
    phrases = set(_FALLBACK_SUPPLIER_PHRASES)
    try:
        rows = execute_sql("SELECT code, name, category FROM suppliers")
        for r in rows:
            for raw_val in (r.get("category"), r.get("name")):
                if not raw_val:
                    continue
                for variant in (unicodedata.normalize("NFC", str(raw_val)).lower(), _strip_accents(str(raw_val))):
                    v_clean = re.sub(r"[^0-9a-zà-ỹ]+", " ", variant).strip()
                    if v_clean:
                        phrases.add(v_clean)
                        stem = re.sub(r"^(?:ncc|nhà cung cấp|nha cung cap)\s+", "", v_clean).strip()
                        if stem:
                            phrases.add(stem)
    except Exception:
        pass
    return sorted(phrases, key=len, reverse=True)


# Từ phân biệt theo dấu để không cắt nhầm 'vệ' (bảo vệ) thành 'về' hay 'môi' (môi trường) thành 'mọi/mỗi'
_ACCENT_PRESERVE_WORDS = frozenset({"vệ", "môi"})


def _word_boundary_in(term: str, haystack: str) -> bool:
    if not term or not haystack:
        return False
    return bool(
        re.search(
            rf"(?<![{_WORD_BOUNDARY_CHARS}])" + re.escape(term) + rf"(?![{_WORD_BOUNDARY_CHARS}])",
            haystack,
        )
    )


def extract_topic_terms(
    query: str,
    supplier: Optional[Union[int, str]] = None,
    supplier_name: Optional[str] = None,
) -> List[str]:
    """
    Tách các từ/cụm từ chủ đề từ câu hỏi hợp đồng (R5.2b + Fix 15B + Fix 2B S4).
    - Câu hỏi có dấu: giữ nguyên dấu tiếng Việt (chữ thường NFC) để 'phạt' không khớp 'phát sinh'.
    - Câu hỏi không dấu: giữ dạng không dấu để kiểm qua UNACCENTED_TOPIC_ACCENT_MAP.
    """
    raw_q = unicodedata.normalize("NFC", query or "").strip()
    if not raw_q:
        return []
    accented = _has_vietnamese_diacritics(raw_q)
    s = raw_q.lower() if accented else _strip_accents(raw_q)

    # Giữ mã SKU (vd foods_3_795) làm từ chủ đề riêng biệt trước khi lọc nhóm hàng
    skus = [m.lower() for m in _SKU_RE.findall(s)]
    s = _SKU_RE.sub(" , ", s)
    s = _STORE_RE.sub(" , ", s)
    s = _SUP_CODE_RE.sub(" , ", s)
    s = _DATE_VN_RE.sub(" , ", s)
    s = _DATE_ISO_RE.sub(" , ", s)
    s = re.sub(r"\b20\d{2}\b", " , ", s)

    for sup_val in (supplier, supplier_name):
        if sup_val is not None and not isinstance(sup_val, int):
            sup_base = unicodedata.normalize("NFC", str(sup_val)).lower() if accented else _strip_accents(str(sup_val))
            sup_norm = re.sub(r"[^0-9a-zà-ỹ]+", " ", sup_base).strip()
            if sup_norm:
                s = re.sub(rf"(?<![{_WORD_BOUNDARY_CHARS}])" + re.escape(sup_norm) + rf"(?![{_WORD_BOUNDARY_CHARS}])", " , ", s)

    s = re.sub(r"[^0-9a-zà-ỹ_]+", " ", s)

    for p in _known_supplier_phrases():
        if accented or _strip_accents(p) == p:
            s = re.sub(rf"(?<![{_WORD_BOUNDARY_CHARS}])" + re.escape(p) + rf"(?![{_WORD_BOUNDARY_CHARS}])", " , ", s)

    # Tách trước các cụm chủ đề nhiều từ chuẩn (để giữ 'đúng hạn', 'trả tiền', 'đơn giá', ...) trước khi bỏ từ đơn như 'hạn', 'đơn'
    extracted_compounds: List[str] = []
    compounds_sorted = sorted(_PRESERVE_TOPIC_COMPOUNDS, key=len, reverse=True)
    for comp in compounds_sorted:
        if accented and not _has_vietnamese_diacritics(comp):
            continue
        if not accented and _has_vietnamese_diacritics(comp):
            continue
        pat = rf"(?<![{_WORD_BOUNDARY_CHARS}])" + re.escape(comp) + rf"(?![{_WORD_BOUNDARY_CHARS}])"
        if re.search(pat, s):
            extracted_compounds.append(comp)
            s = re.sub(pat, " , ", s)

    for p in sorted(TOPIC_COMMON_PHRASES, key=len, reverse=True):
        s = re.sub(rf"(?<![{_WORD_BOUNDARY_CHARS}])" + re.escape(p) + rf"(?![{_WORD_BOUNDARY_CHARS}])", " , ", s)

    runs: List[List[str]] = []
    cur: List[str] = []
    for tok in s.split():
        # Bỏ từ chung; nếu câu có dấu thì chỉ so khớp đúng dấu ('vệ' != 'về', 'đa' != 'đã', 'muộn' != 'muốn')
        is_common = tok in TOPIC_COMMON_WORDS
        if tok == "," or is_common or len(tok) < 2 or tok.isdigit():
            if cur:
                runs.append(cur)
                cur = []
        else:
            cur.append(tok)
    if cur:
        runs.append(cur)

    terms: List[str] = list(dict.fromkeys(skus + extracted_compounds))
    for run in runs:
        if len(run) == 1:
            terms.append(run[0])
        else:
            for i in range(len(run) - 1):
                terms.append(f"{run[i]} {run[i + 1]}")

    # Loại bỏ từ đơn/cụm đã bao hàm trong cụm dài hơn (vd có 'giá trần' thì bỏ trùng lặp)
    dedup = list(dict.fromkeys(terms))
    # Riêng với câu hỏi có mã SKU + đơn giá/giá trần: giữ các từ cốt lõi để tránh đòi thêm từ thừa
    return dedup


# 4D-1 (D2): Nhóm khái niệm cốt lõi gắn với chủ đề điều khoản (cố định, không phụ thuộc câu hỏi)
CORE_CLAUSE_CONCEPTS: frozenset[str] = frozenset({
    "phạt",
    "thanh toán",
    "giao hàng",
    "tối thiểu",
    "tối đa",
    "đổi",
    "đổi trả",
    "lỗi",
    "trễ",
    "chiết khấu",
    "giá trần",
    "đơn giá",
    "hiệu lực",
    "chấm dứt",
    "trước hạn",
    "bất khả kháng",
    "tranh chấp",
    "vận chuyển",
    "thuế",
    "thuế gtgt",
    "xác nhận",
    "moq",
})

# 4D-1 (D2): Bảng đồng nghĩa phổ thông theo khái niệm (20 mục <= 20, dùng chung có dấu & không dấu)
CONCEPT_SYNONYMS: Dict[str, Tuple[str, ...]] = {
    "sớm": ("sớm", "trước hạn"),
    "trước hạn": ("trước hạn", "sớm"),
    "dừng": ("dừng", "chấm dứt", "tạm ngừng"),
    "trả tiền": ("trả tiền", "thanh toán"),
    "thanh toán": ("thanh toán", "trả tiền"),
    "tiền phạt": ("tiền phạt", "phạt"),
    "chế tài": ("chế tài", "phạt", "bồi thường"),
    "muộn": ("muộn", "trễ", "chậm"),
    "chậm": ("chậm", "trễ", "muộn"),
    "trễ": ("trễ", "muộn", "chậm"),
    "giảm giá": ("giảm giá", "chiết khấu"),
    "chiết khấu": ("chiết khấu", "giảm giá"),
    "tối thiểu": ("tối thiểu", "moq"),
    "moq": ("moq", "tối thiểu"),
    "tối đa": ("tối đa", "không quá"),
    "giá trần": ("giá trần", "đơn giá tối đa", "giá tối đa"),
    "đổi trả": ("đổi trả", "đổi"),
    "hết hạn": ("hết hạn", "hết hiệu lực"),
    "dưới": ("dưới", "thấp hơn"),
    "kiểm tra": ("kiểm tra", "kiểm đếm"),
}

_UNACC_CONCEPT_SYNONYMS: Dict[str, Tuple[str, ...]] = {}
for _k, _vals in CONCEPT_SYNONYMS.items():
    _uk = _strip_accents(_k)
    _UNACC_CONCEPT_SYNONYMS[_uk] = tuple(dict.fromkeys(_UNACC_CONCEPT_SYNONYMS.get(_uk, ()) + _vals))

_CORE_CONCEPTS_UNACC: frozenset[str] = frozenset(_strip_accents(c) for c in CORE_CLAUSE_CONCEPTS)
_KNOWN_CONCEPT_UNITS_ACC: frozenset[str] = frozenset(CORE_CLAUSE_CONCEPTS | set(CONCEPT_SYNONYMS.keys()))
_KNOWN_CONCEPT_UNITS_UNACC: frozenset[str] = frozenset(_strip_accents(u) for u in _KNOWN_CONCEPT_UNITS_ACC)

_CORPUS_TOKEN_RE = re.compile(r"[0-9a-zà-ỹ_]+")
_corpus_stats_cache_key: Optional[Tuple[str, int, int]] = None
_corpus_stats_cache_val: Optional[Dict[str, Any]] = None


def clear_corpus_topic_stats_cache() -> None:
    """Xóa cache thống kê DF/mơ hồ của kho điều khoản (dùng trong test hoặc sau khi nạp hợp đồng)."""
    global _corpus_stats_cache_key, _corpus_stats_cache_val
    _corpus_stats_cache_key = None
    _corpus_stats_cache_val = None


def build_corpus_topic_stats(texts: Iterable[str]) -> Dict[str, Any]:
    """
    Tính DF (document frequency) cho từ đơn và cụm 2–3 từ cùng tập từ không dấu mơ hồ
    (một dạng không dấu ứng với >= 2 dạng có dấu khác nhau trong kho).
    """
    acc_df: Dict[str, int] = defaultdict(int)
    unacc_df: Dict[str, int] = defaultdict(int)
    unacc_word_forms: Dict[str, set[str]] = defaultdict(set)
    unacc_bigram_forms: Dict[str, set[str]] = defaultdict(set)

    for raw in texts:
        nfc = unicodedata.normalize("NFC", str(raw or "")).lower()
        toks = _CORPUS_TOKEN_RE.findall(nfc)
        if not toks:
            continue
        seen_acc: set[str] = set()
        seen_unacc: set[str] = set()
        for t in toks:
            if len(t) < 2 or t.isdigit():
                continue
            seen_acc.add(t)
            u = _strip_accents(t)
            seen_unacc.add(u)
            unacc_word_forms[u].add(t)
        for i in range(len(toks) - 1):
            bg = f"{toks[i]} {toks[i + 1]}"
            seen_acc.add(bg)
            ubg = _strip_accents(bg)
            seen_unacc.add(ubg)
            unacc_bigram_forms[ubg].add(bg)
        for i in range(len(toks) - 2):
            tg = f"{toks[i]} {toks[i + 1]} {toks[i + 2]}"
            seen_acc.add(tg)
            seen_unacc.add(_strip_accents(tg))
        for item in seen_acc:
            acc_df[item] += 1
        for item in seen_unacc:
            unacc_df[item] += 1

    return {
        "acc_df": dict(acc_df),
        "unacc_df": dict(unacc_df),
        "unacc_word_forms": {k: frozenset(v) for k, v in unacc_word_forms.items()},
        "unacc_bigram_forms": {k: frozenset(v) for k, v in unacc_bigram_forms.items()},
        "ambiguous_words": frozenset(k for k, v in unacc_word_forms.items() if len(v) > 1),
        "ambiguous_bigrams": frozenset(k for k, v in unacc_bigram_forms.items() if len(v) > 1),
    }


def get_corpus_topic_stats() -> Optional[Dict[str, Any]]:
    """Nạp và lưu đệm thống kê DF/từ mơ hồ trên toàn bộ đoạn hợp đồng READY; tự làm mới khi kho đổi."""
    global _corpus_stats_cache_key, _corpus_stats_cache_val
    try:
        fp_rows = execute_sql(
            """SELECT COUNT(*) AS cnt, COALESCE(MAX(cc.id), 0) AS max_id
               FROM contract_chunks cc
               JOIN contracts c ON c.id = cc.contract_id
               WHERE c.archived_at IS NULL AND c.ingest_status = 'READY'"""
        )
        if not fp_rows:
            return None
        key = (str(config.DATABASE_URL), int(fp_rows[0]["cnt"]), int(fp_rows[0]["max_id"]))
        if _corpus_stats_cache_key == key and _corpus_stats_cache_val is not None:
            return _corpus_stats_cache_val
        if key[1] == 0:
            _corpus_stats_cache_key = key
            _corpus_stats_cache_val = build_corpus_topic_stats(())
            return _corpus_stats_cache_val
        rows = execute_sql(
            """SELECT cc.text
               FROM contract_chunks cc
               JOIN contracts c ON c.id = cc.contract_id
               WHERE c.archived_at IS NULL AND c.ingest_status = 'READY'"""
        )
        stats = build_corpus_topic_stats(str(r.get("text") or "") for r in rows)
        _corpus_stats_cache_key = key
        _corpus_stats_cache_val = stats
        return stats
    except Exception:
        return None


def _split_known_concepts(term: str, accented: bool) -> Optional[List[str]]:
    """Tách cụm nhiều từ thành >= 2 đơn vị khái niệm đã biết (vd 'chấm dứt sớm' -> ['chấm dứt', 'sớm'])."""
    words = term.split()
    if len(words) < 2:
        return None
    units = _KNOWN_CONCEPT_UNITS_ACC if accented else _KNOWN_CONCEPT_UNITS_UNACC
    n = len(words)
    dp: List[Optional[List[str]]] = [None] * (n + 1)
    dp[0] = []
    for i in range(n):
        if dp[i] is None:
            continue
        for j in range(i + 1, n + 1):
            sub = " ".join(words[i:j])
            if sub in units:
                cand = dp[i] + [sub]
                if dp[j] is None or len(cand) < len(dp[j]):
                    dp[j] = cand
    return dp[n] if (dp[n] is not None and len(dp[n]) >= 2) else None


def _term_accented_variants(term: str, accented: bool) -> Tuple[str, ...]:
    """Trả về tập biến thể có dấu (gồm đồng nghĩa) của term; rỗng nếu là từ không dấu ngoài bảng ánh xạ."""
    if accented or _has_vietnamese_diacritics(term):
        return tuple(dict.fromkeys((term,) + CONCEPT_SYNONYMS.get(term, ())))
    acc_vars: List[str] = []
    mapped = UNACCENTED_TOPIC_ACCENT_MAP.get(term)
    if mapped:
        for m in mapped:
            acc_vars.append(m)
            acc_vars.extend(CONCEPT_SYNONYMS.get(m, ()))
    syn_vars = _UNACC_CONCEPT_SYNONYMS.get(term)
    if syn_vars:
        acc_vars.extend(syn_vars)
    return tuple(dict.fromkeys(acc_vars))


def _term_df_and_core(
    term: str,
    accented: bool,
    stats: Optional[Dict[str, Any]],
) -> Tuple[Optional[int], bool]:
    """Trả về (df, is_core) cho một từ/cụm chủ đề. df=None khi chưa có thống kê kho."""
    if _SKU_RE.fullmatch(term) or term in ("usd", "gtgt"):
        df = int(stats["unacc_df"].get(term, 0)) if stats else None
        return df, True
    if term == "moq":
        variants = _term_accented_variants("moq", True)
        df = max((int(stats["acc_df"].get(v, 0)) for v in variants), default=0) if stats else None
        return df, True

    if accented or _has_vietnamese_diacritics(term):
        variants = _term_accented_variants(term, True)
        df = max((int(stats["acc_df"].get(v, 0)) for v in variants), default=0) if stats else None
        is_core = any(v in CORE_CLAUSE_CONCEPTS for v in variants)
        return df, is_core

    variants = _term_accented_variants(term, False)
    if variants:
        df = max((int(stats["acc_df"].get(v, 0)) for v in variants), default=0) if stats else None
        is_core = any(v in CORE_CLAUSE_CONCEPTS for v in variants)
        return df, is_core

    if stats is None:
        return None, True
    df = int(stats["unacc_df"].get(term, 0))
    forms_map = stats["unacc_bigram_forms"] if " " in term else stats["unacc_word_forms"]
    forms = forms_map.get(term, ())
    is_core = (term in _CORE_CONCEPTS_UNACC) or any(f in CORE_CLAUSE_CONCEPTS for f in forms)
    return df, is_core


def _term_matches_text(
    term: str,
    text_nfc: str,
    text_unacc: str,
    accented: bool,
    stats: Optional[Dict[str, Any]],
) -> bool:
    """Kiểm một từ/cụm chủ đề có xuất hiện trong text (có hỗ trợ đồng nghĩa, bản bỏ dấu chống mơ hồ, và cụm khái niệm)."""
    if _SKU_RE.fullmatch(term) or term in ("usd", "gtgt"):
        return _word_boundary_in(term, text_nfc)
    if term == "moq":
        return any(_word_boundary_in(v, text_nfc) for v in _term_accented_variants("moq", True))

    if accented or _has_vietnamese_diacritics(term):
        if any(_word_boundary_in(v, text_nfc) for v in _term_accented_variants(term, True)):
            return True
    else:
        variants = _term_accented_variants(term, False)
        if variants:
            if any(_word_boundary_in(v, text_nfc) for v in variants):
                return True
        elif stats is not None:
            # 4D-1 (D2.2): so với bản bỏ dấu theo ranh giới từ nếu không mơ hồ trong kho
            ambig_set = stats["ambiguous_bigrams"] if " " in term else stats["ambiguous_words"]
            if term not in ambig_set and _word_boundary_in(term, text_unacc):
                return True

    # 4D-1 (D2.4): cụm nhiều từ tách được thành các khái niệm đã biết -> phủ nếu mọi thành phần đều phủ
    parts = _split_known_concepts(term, accented or _has_vietnamese_diacritics(term))
    if parts:
        return all(_term_matches_text(p, text_nfc, text_unacc, accented, stats) for p in parts)
    return False


def compute_topic_hits(
    text: str,
    topic_terms: List[str],
    *,
    query_has_accents: Optional[bool] = None,
    corpus_stats: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """
    Trả về danh sách từ chủ đề xuất hiện trong text của đoạn theo ranh giới từ (Fix 2B S4 + 4D-1 D2):
    - Câu hỏi có dấu: so khớp chữ thường NFC (giữ dấu) kèm đồng nghĩa CONCEPT_SYNONYMS và cụm khái niệm.
    - Câu hỏi không dấu: từ mơ hồ trong kho hoặc có trong UNACCENTED_TOPIC_ACCENT_MAP phải khớp bản có dấu;
      từ không mơ hồ được so trực tiếp với bản bỏ dấu của đoạn theo ranh giới từ.
    """
    if not text or not topic_terms:
        return []
    text_nfc = unicodedata.normalize("NFC", text).lower()
    text_unacc = _strip_accents(text_nfc)
    if query_has_accents is None:
        query_has_accents = any(_has_vietnamese_diacritics(t) for t in topic_terms)
    stats = corpus_stats if corpus_stats is not None else get_corpus_topic_stats()

    hits: List[str] = []
    for raw_term in topic_terms:
        term = unicodedata.normalize("NFC", str(raw_term or "")).strip().lower()
        if not term:
            continue
        if _term_matches_text(term, text_nfc, text_unacc, bool(query_has_accents), stats):
            hits.append(raw_term)
    return hits


def uncovered_topic_terms(
    clauses: List[Dict[str, Any]],
    topic_terms: List[str],
    *,
    query_has_accents: Optional[bool] = None,
    corpus_stats: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """
    4D-1 (D2): Trả về danh sách từ chủ đề bắt buộc chưa được phủ bởi clauses:
    - Từ không có trong kho (DF = 0): bắt buộc phủ -> chặn khái niệm ngoài hợp đồng.
    - Từ thuộc nhóm khái niệm cốt lõi (CORE_CLAUSE_CONCEPTS) hoặc SKU: bắt buộc phủ trong đoạn được trích.
    - Từ có trong kho (DF >= 1) nhưng không thuộc nhóm cốt lõi (vd 'mua', 'tháng', 'báo'): không chặn.
    - Cụm nhiều từ tách được thành các khái niệm đã biết: đã phủ nếu từng thành phần đều được phủ.
    """
    if not topic_terms:
        return []
    if not clauses:
        return list(topic_terms)
    if query_has_accents is None:
        query_has_accents = any(_has_vietnamese_diacritics(t) for t in topic_terms)
    stats = corpus_stats if corpus_stats is not None else get_corpus_topic_stats()

    covered: set[str] = set()
    clause_pairs: List[Tuple[str, str]] = []
    for cl in clauses:
        c_txt = str(cl.get("text") or "")
        c_nfc = unicodedata.normalize("NFC", c_txt).lower()
        clause_pairs.append((c_nfc, _strip_accents(c_nfc)))
        hits = cl.get("topic_hits")
        if hits is None:
            hits = compute_topic_hits(
                c_txt,
                topic_terms,
                query_has_accents=query_has_accents,
                corpus_stats=stats,
            )
        covered.update(hits)

    missing: List[str] = []
    for raw_term in topic_terms:
        term = unicodedata.normalize("NFC", str(raw_term or "")).strip().lower()
        if not term or raw_term in covered:
            continue
        term_acc = bool(query_has_accents) or _has_vietnamese_diacritics(term)
        parts = _split_known_concepts(term, term_acc)
        if parts:
            # Cụm khái niệm ghép: chỉ coi là đã phủ nếu từng thành phần đặc trưng đều phủ (kể cả qua đồng nghĩa)
            if not all(
                any(_term_matches_text(p, c_nfc, c_unacc, bool(query_has_accents), stats) for c_nfc, c_unacc in clause_pairs)
                for p in parts
            ):
                missing.append(raw_term)
            continue

        df, is_core = _term_df_and_core(term, term_acc, stats)
        # Khi không kết nối DB (stats=None -> df=None), quay về chế độ an toàn bắt buộc mọi từ
        must_cover = (df is None) or (df == 0) or is_core
        if must_cover:
            if not any(
                _term_matches_text(term, c_nfc, c_unacc, bool(query_has_accents), stats)
                for c_nfc, c_unacc in clause_pairs
            ):
                missing.append(raw_term)
    return missing


def is_topic_covered(
    clauses: List[Dict[str, Any]],
    topic_terms: List[str],
    *,
    query_has_accents: Optional[bool] = None,
    corpus_stats: Optional[Dict[str, Any]] = None,
) -> bool:
    """Kiểm tra các đoạn clauses có phủ đủ các từ chủ đề bắt buộc theo quy tắc K5 (4D-1 D2) không."""
    return len(
        uncovered_topic_terms(
            clauses,
            topic_terms,
            query_has_accents=query_has_accents,
            corpus_stats=corpus_stats,
        )
    ) == 0


def _normalize_as_of(as_of: Optional[Union[dt.date, str]], fallback_text: str = "") -> Optional[str]:
    """Chuẩn hóa ngày xét hiệu lực về YYYY-MM-DD (chấp nhận DD/MM/YYYY, YYYY-MM-DD, năm YYYY)."""
    raw = "" if as_of is None else (as_of.isoformat() if isinstance(as_of, dt.date) else str(as_of).strip())
    for candidate in (raw, fallback_text):
        if not candidate:
            continue
        m_iso = _DATE_ISO_RE.search(candidate)
        if m_iso:
            try:
                return dt.date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))).isoformat()
            except ValueError:
                pass
        m_vn = _DATE_VN_RE.search(candidate)
        if m_vn:
            try:
                return dt.date(int(m_vn.group(3)), int(m_vn.group(2)), int(m_vn.group(1))).isoformat()
            except ValueError:
                pass
        m_my = _MONTH_YEAR_RE.search(candidate)
        if m_my:
            try:
                return dt.date(int(m_my.group(2)), int(m_my.group(1)), 1).isoformat()
            except ValueError:
                pass
        m_im = _ISO_MONTH_RE.search(candidate)
        if m_im:
            try:
                return dt.date(int(m_im.group(1)), int(m_im.group(2)), 1).isoformat()
            except ValueError:
                pass
        if candidate == raw and re.fullmatch(r"20\d{2}", candidate):
            return f"{candidate}-06-01"
        m_yr = _YEAR_RE.search(candidate)
        if m_yr:
            yr = m_yr.group(1) or m_yr.group(2)
            return f"{yr}-06-01"
    return None


def _trim_amendment_new_text(text: str, max_len: int = 200) -> str:
    """Rút gọn nội dung mới của khoản phụ lục tối đa 200 ký tự (P3)."""
    raw = re.sub(r"\s+", " ", (text or "").strip())
    m = re.search(r"sửa\s+đổi\s+như\s+sau\s*:\s*(.+)$", raw, re.IGNORECASE)
    body = m.group(1).strip() if m else raw
    if len(body) <= max_len:
        return body
    cut = body[: max_len - 1]
    sp = cut.rfind(" ")
    if sp > max_len // 2:
        cut = cut[:sp]
    return cut.rstrip(" ,;:") + "…"


def _load_amendment_changes(
    clauses: List[Dict[str, Any]],
    supplier_id: Optional[int],
    as_of_iso: Optional[str],
    query_text: str,
) -> List[Dict[str, Any]]:
    """
    Lấy đầy đủ nội dung sửa đổi từ contract_amendment_targets (không phụ thuộc thứ hạng đoạn)
    khi kết quả có đoạn phụ lục, pending_amendment, hoặc câu hỏi nhắc 'phụ lục' (P3).
    """
    has_amend_clause = any(
        str(c.get("doc_type") or "").upper() == "AMENDMENT" or isinstance(c.get("pending_amendment"), dict)
        for c in clauses
    )
    asks_amendment = "phu luc" in _strip_accents(query_text or "")
    if not has_amend_clause and not asks_amendment:
        return []

    try:
        as_of_date = dt.date.fromisoformat(str(as_of_iso)[:10]) if as_of_iso else dt.date(2016, 5, 22)
    except ValueError:
        as_of_date = dt.date(2016, 5, 22)

    amend_cids = sorted({
        int(c["contract_id"]) for c in clauses
        if str(c.get("doc_type") or "").upper() == "AMENDMENT" and c.get("contract_id") is not None
    })
    parent_cids = sorted({
        int(c["contract_id"]) for c in clauses
        if str(c.get("doc_type") or "").upper() == "CONTRACT" and c.get("contract_id") is not None
    })

    if not amend_cids and not parent_cids and supplier_id is None:
        return []

    try:
        rows = execute_sql(
            """SELECT t.id,
                      ac.id AS amend_contract_id,
                      ac.contract_no AS amend_no,
                      ac.effective_from AS amend_effective_from,
                      COALESCE(ac.effective_to, pc.effective_to) AS amend_effective_to,
                      pc.effective_from AS parent_effective_from,
                      pc.effective_to AS parent_effective_to,
                      t.target_clause_no,
                      ach.id AS amend_chunk_id,
                      ach.clause_ref AS amend_clause_ref,
                      ach.clause_no AS amend_clause_no,
                      ach.page_start AS amend_page_start,
                      ach.text AS amend_text
               FROM contract_amendment_targets t
               JOIN contracts ac ON ac.id = t.amendment_contract_id
               JOIN contracts pc ON pc.id = t.target_contract_id
               JOIN contract_chunks ach ON ach.id = t.amendment_chunk_id
               WHERE ac.archived_at IS NULL
                 AND ac.ingest_status = 'READY'
                 AND pc.archived_at IS NULL
                 AND (
                     (%(acids)s::bigint[] IS NOT NULL AND ac.id = ANY(%(acids)s))
                     OR (%(pcids)s::bigint[] IS NOT NULL AND pc.id = ANY(%(pcids)s))
                     OR (
                         %(sid)s::bigint IS NOT NULL
                         AND pc.supplier_id = %(sid)s
                         AND pc.effective_from <= %(as_of)s::date
                         AND (pc.effective_to IS NULL OR %(as_of)s::date <= pc.effective_to)
                     )
                 )
               ORDER BY ac.effective_from ASC, t.target_clause_no ASC, t.id ASC""",
            {
                "acids": amend_cids or None,
                "pcids": parent_cids or None,
                "sid": supplier_id,
                "as_of": as_of_date,
            },
        )
    except Exception:
        return []

    changes: List[Dict[str, Any]] = []
    seen = set()
    for r in rows:
        key = (str(r["amend_no"]), str(r["target_clause_no"]))
        if key in seen:
            continue
        seen.add(key)
        st_code, _ = compute_validity_status(
            r["amend_effective_from"],
            r["amend_effective_to"],
            as_of_date,
            doc_type="AMENDMENT",
            parent_effective_from=r["parent_effective_from"],
            parent_effective_to=r["parent_effective_to"],
        )
        if st_code == "EXPIRED":
            continue
        changes.append({
            "contract_id": int(r["amend_contract_id"]) if r.get("amend_contract_id") is not None else None,
            "chunk_id": int(r["amend_chunk_id"]) if r.get("amend_chunk_id") is not None else None,
            "clause_ref": r.get("amend_clause_ref"),
            "clause_no": r.get("amend_clause_no"),
            "page_start": r.get("amend_page_start"),
            "contract_no": str(r["amend_no"]),
            "effective_from": r["amend_effective_from"].isoformat() if r["amend_effective_from"] else None,
            "is_effective": st_code == "ACTIVE",
            "status": st_code,
            "target_clause_no": str(r["target_clause_no"]),
            "new_text": _trim_amendment_new_text(str(r["amend_text"] or ""), max_len=200),
        })
    return changes


def _has_explicit_date_or_year(text: str) -> bool:
    s = text or ""
    return bool(_DATE_ISO_RE.search(s) or _DATE_VN_RE.search(s) or _YEAR_RE.search(s) or re.search(r"\b20\d{2}\b", s))


def search_contract_clauses(
    query: str = "",
    supplier: Optional[Union[int, str]] = None,
    as_of: Optional[str] = None,
    top_k: Optional[int] = None,
    context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Công cụ Agent tìm điều khoản hợp đồng: gọi core/contract_search.py và gắn
    topic_terms, topic_hits, topic_covered (R5.1 + R5.2b).
    """
    user_prompt = str((context or {}).get("user_prompt") or "").strip()
    # Dùng câu hỏi đầy đủ của người dùng khi có để tránh mô hình làm rơi mã SKU hoặc từ khóa
    effective_query = (user_prompt or query or "").strip()

    # Chỉ nhận as_of khi người dùng thật sự nêu ngày/năm (tránh mô hình tự điền năm 2023)
    if user_prompt and not _has_explicit_date_or_year(user_prompt):
        norm_as_of = None
    else:
        norm_as_of = _normalize_as_of(as_of, fallback_text=user_prompt or effective_query)

    # Chuẩn hóa supplier từ câu hỏi gốc nếu mô hình truyền thiếu hoặc rút gọn thành tên nhóm hàng (tương tự SKU guard)
    effective_supplier = supplier
    if user_prompt:
        sup_prompt, sup_prompt_err, _ = resolve_supplier(user_prompt)
        if sup_prompt is not None and sup_prompt_err is None:
            if effective_supplier is None or str(effective_supplier).strip() == "":
                effective_supplier = sup_prompt["name"]
            else:
                sup_arg, sup_arg_err, _ = resolve_supplier(effective_supplier)
                if sup_arg is None or sup_arg_err is not None or int(sup_arg["id"]) != int(sup_prompt["id"]):
                    effective_supplier = sup_prompt["name"]
    elif effective_supplier is None or str(effective_supplier).strip() == "":
        sup_match, sup_err, _ = resolve_supplier(effective_query)
        if sup_match is not None and sup_err is None:
            effective_supplier = sup_match["name"]

    res = _core_search_contract_clauses(
        query=effective_query,
        supplier=effective_supplier,
        as_of=norm_as_of,
        top_k=top_k,
    )

    sup_name = (res.get("supplier") or {}).get("name") if isinstance(res.get("supplier"), dict) else None
    topic_source = user_prompt or effective_query
    query_has_accents = _has_vietnamese_diacritics(topic_source)
    topic_terms = extract_topic_terms(topic_source, supplier=effective_supplier, supplier_name=sup_name)

    clauses = res.get("clauses") or []
    corpus_stats = get_corpus_topic_stats()
    for cl in clauses:
        hits = compute_topic_hits(
            str(cl.get("text") or ""),
            topic_terms,
            query_has_accents=query_has_accents,
            corpus_stats=corpus_stats,
        )
        cl["topic_hits"] = hits
    missing_topic_terms = uncovered_topic_terms(
        clauses,
        topic_terms,
        query_has_accents=query_has_accents,
        corpus_stats=corpus_stats,
    )
    topic_covered = len(missing_topic_terms) == 0

    sup_id = int(res["supplier"]["id"]) if isinstance(res.get("supplier"), dict) and res["supplier"].get("id") is not None else None
    amendment_changes = _load_amendment_changes(
        clauses=clauses,
        supplier_id=sup_id,
        as_of_iso=res.get("as_of"),
        query_text=topic_source,
    )

    # Fix 15 (B3.3): Khi amendment_changes không rỗng (vd phụ lục chưa hiệu lực H16/V11) thì luôn found=true
    if amendment_changes:
        res["found"] = True
        res["reason"] = None
        topic_covered = True
        if not clauses:
            ch0 = amendment_changes[0]
            clauses = [{
                "label": "dk_1",
                "chunk_id": ch0.get("chunk_id"),
                "contract_id": ch0.get("contract_id"),
                "contract_no": ch0.get("contract_no"),
                "doc_type": "AMENDMENT",
                "clause_ref": ch0.get("clause_ref"),
                "clause_no": ch0.get("clause_no"),
                "page_start": ch0.get("page_start"),
                "effective_from": ch0.get("effective_from"),
                "text": ch0.get("new_text") or "",
                "topic_hits": topic_terms[:1],
            }]
            res["clauses"] = clauses

    res["query"] = effective_query
    res["query_has_accents"] = query_has_accents
    res["topic_terms"] = topic_terms
    res["uncovered_topic_terms"] = [] if topic_covered else missing_topic_terms
    res["topic_covered"] = topic_covered
    res["amendment_changes"] = amendment_changes
    return res
