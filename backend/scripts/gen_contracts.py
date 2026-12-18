"""
Sinh bộ 12 hợp đồng giả lập (10 PDF + 2 DOCX), manifest.csv và answer_key.json
vào thư mục data/contracts/ theo spec PROMPT_RAG_1A.

Chạy:
    python backend/scripts/gen_contracts.py
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import sys
import unicodedata
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.shared import Cm, Pt
from pypdf import PdfReader
import reportlab.rl_config as rl_config
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.core.business_date import resolve_business_date
from backend.core.database import execute_sql
from backend.core.vn_format import fmt_date, format_vn_number

OUT_DIR = ROOT_DIR / "data" / "contracts"
FIXED_DT = dt.datetime(2016, 5, 22, 0, 0, 0)
FIXED_ZIP_DT = (2016, 5, 22, 0, 0, 0)

TIER_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "FAST": {
        "lead_time_days": 3,
        "on_time_rate_pct": 95,
        "max_defect_rate_pct": 1,
        "moq": 10,
        "return_days": 7,
        "late_penalty_pct_per_day": 0.5,
        "late_penalty_cap_pct": 8,
    },
    "BAL": {
        "lead_time_days": 7,
        "on_time_rate_pct": 85,
        "max_defect_rate_pct": 2,
        "moq": 50,
        "return_days": 10,
        "late_penalty_pct_per_day": 0.3,
        "late_penalty_cap_pct": 6,
    },
    "CHEAP": {
        "lead_time_days": 14,
        "on_time_rate_pct": 70,
        "max_defect_rate_pct": 4,
        "moq": 100,
        "return_days": 14,
        "late_penalty_pct_per_day": 0.2,
        "late_penalty_cap_pct": 5,
    },
}

CATEGORY_SHORT = {"FOODS": "FOOD", "HOUSEHOLD": "HOUS", "HOBBIES": "HOBB"}
CATEGORY_VI = {"FOODS": "Thực phẩm (FOODS)", "HOUSEHOLD": "Đồ gia dụng (HOUSEHOLD)", "HOBBIES": "Giải trí và sở thích (HOBBIES)"}
DOCX_CONTRACTS = {"HĐ-2016/HOUS-FAST", "HĐ-2016/HOBB-BAL"}
C2_SKUS = {("FOODS_3_795", "CA_1"), ("FOODS_3_625", "CA_1")}
FORBIDDEN_TERMS = ("bảo hiểm", "bảo mật", "độc quyền", "thưởng giao sớm", "giao sớm", "sở hữu trí tuệ")

_FONTS_REGISTERED = False
FONT_REG = "VNFont"
FONT_BOLD = "VNFont-Bold"


def _register_vn_fonts() -> None:
    global _FONTS_REGISTERED
    if _FONTS_REGISTERED:
        return
    candidates = [
        (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"), Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")),
        (Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"), Path("/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf")),
        (Path("C:/Windows/Fonts/arial.ttf"), Path("C:/Windows/Fonts/arialbd.ttf")),
        (Path("C:/Windows/Fonts/segoeui.ttf"), Path("C:/Windows/Fonts/segoeuib.ttf")),
        (Path("C:/Windows/Fonts/times.ttf"), Path("C:/Windows/Fonts/timesbd.ttf")),
    ]
    for reg, bold in candidates:
        if reg.exists() and bold.exists():
            pdfmetrics.registerFont(TTFont(FONT_REG, str(reg)))
            pdfmetrics.registerFont(TTFont(FONT_BOLD, str(bold)))
            _FONTS_REGISTERED = True
            return
    raise FileNotFoundError("Không tìm thấy font TTF hỗ trợ tiếng Việt (DejaVu/Noto/Arial/SegoeUI/Times).")


def _fmt_pct(val: float | int) -> str:
    f = float(val)
    if f.is_integer():
        return f"{int(f)}%"
    return f"{format_vn_number(f, 1)}%"


def _fmt_price(val: float) -> str:
    return format_vn_number(round(float(val), 2), 2) or "0,00"


def _contract_filename(contract_number: str, ext: str) -> str:
    safe = contract_number.replace("Đ", "D").replace("đ", "d").replace("/", "_")
    return f"{safe}.{ext}"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def read_contract_text(path: Path) -> Tuple[str, List[str]]:
    """Đọc lại toàn văn từ PDF hoặc DOCX, chuẩn hóa NFC. Trả (full_text, per_page_texts)."""
    if path.suffix.lower() == ".pdf":
        reader = PdfReader(str(path))
        pages = [unicodedata.normalize("NFC", (p.extract_text() or "")) for p in reader.pages]
        return "\n".join(pages), pages
    if path.suffix.lower() == ".docx":
        doc = Document(str(path))
        parts: List[str] = [p.text for p in doc.paragraphs if p.text.strip()]
        for tbl in doc.tables:
            for row in tbl.rows:
                parts.append(" | ".join(c.text.strip() for c in row.cells))
        full = unicodedata.normalize("NFC", "\n".join(parts))
        return full, [full]
    raise ValueError(f"Định dạng không hỗ trợ: {path.suffix}")


def _fetch_db_data(biz_date: dt.date) -> Tuple[List[Dict[str, Any]], Dict[int, List[Dict[str, Any]]]]:
    suppliers = execute_sql(
        """SELECT id, code, name, category, lead_time_days, moq, payment_terms_days
           FROM suppliers
           ORDER BY id ASC"""
    )
    # Đơn giá cao nhất 6 tháng gần nhất tính đến ngày nghiệp vụ + đơn giá hiện hành tại ngày nghiệp vụ
    six_months_ago = biz_date - dt.timedelta(days=183)
    quote_rows = execute_sql(
        """WITH recent AS (
               SELECT supplier_id, product_id, location_id,
                      MAX(base_unit_price) AS max_6m_price
               FROM supplier_quotes
               WHERE valid_from <= %(bd)s
                 AND COALESCE(valid_to, valid_from) >= %(m6)s
               GROUP BY supplier_id, product_id, location_id
           ),
           curr AS (
               SELECT DISTINCT ON (supplier_id, product_id, location_id)
                      supplier_id, product_id, location_id,
                      base_unit_price AS current_price
               FROM supplier_quotes
               WHERE valid_from <= %(bd)s
                 AND (valid_to IS NULL OR valid_to >= %(bd)s)
               ORDER BY supplier_id, product_id, location_id, valid_from DESC
           )
           SELECT r.supplier_id, p.id AS product_id, p.sku_code, l.code AS store_code,
                  r.max_6m_price, c.current_price
           FROM recent r
           JOIN products p ON p.id = r.product_id
           JOIN locations l ON l.id = r.location_id
           LEFT JOIN curr c
             ON c.supplier_id = r.supplier_id
            AND c.product_id = r.product_id
            AND c.location_id = r.location_id
           ORDER BY r.supplier_id ASC, p.sku_code ASC, l.code ASC""",
        {"bd": biz_date, "m6": six_months_ago},
    )
    by_sup: Dict[int, List[Dict[str, Any]]] = {}
    for r in quote_rows:
        by_sup.setdefault(int(r["supplier_id"]), []).append(
            {
                "product_id": int(r["product_id"]),
                "sku_code": str(r["sku_code"]),
                "store_code": str(r["store_code"]),
                "max_6m_price": float(r["max_6m_price"]),
                "current_price": float(r["current_price"]) if r["current_price"] is not None else float(r["max_6m_price"]),
            }
        )
    return suppliers, by_sup


def _build_framework_spec(
    sup: Dict[str, Any],
    skus: List[Dict[str, Any]],
    year: int,
    eff_from: dt.date,
    eff_to: dt.date,
    overrides: Optional[Dict[str, Any]] = None,
    c2_below_current: bool = False,
) -> Dict[str, Any]:
    tier = str(sup["code"]).split("_")[-1]
    cat = str(sup["category"])
    cat_short = CATEGORY_SHORT[cat]
    contract_number = f"HĐ-{year}/{cat_short}-{tier}"
    ext = "docx" if contract_number in DOCX_CONTRACTS else "pdf"

    terms = dict(TIER_DEFAULTS[tier])
    terms["payment_terms_days"] = int(sup["payment_terms_days"])
    terms["discount_tier1_qty"] = 100
    terms["discount_tier1_pct"] = 3
    terms["discount_tier2_qty"] = 500
    terms["discount_tier2_pct"] = 6
    terms["early_termination_notice_days"] = 30
    terms["force_majeure_notice_days"] = 3
    terms["defect_excess_penalty_pct"] = 5
    terms["order_confirm_hours"] = 24
    if overrides:
        terms.update(overrides)

    price_table: List[Dict[str, Any]] = []
    for idx, item in enumerate(skus, start=1):
        sku, store = item["sku_code"], item["store_code"]
        if c2_below_current and (sku, store) in C2_SKUS:
            ceiling = round(0.95 * item["current_price"], 2)
            formula = "0.95 * current_price (C2)"
        else:
            ceiling = round(1.05 * item["max_6m_price"], 2)
            formula = "1.05 * max_6m_price"
        price_table.append(
            {
                "stt": idx,
                "sku_code": sku,
                "store_code": store,
                "ceiling_price_usd": ceiling,
                "ceiling_price_display": _fmt_price(ceiling),
                "current_quote_usd": round(item["current_price"], 2),
                "max_6m_quote_usd": round(item["max_6m_price"], 2),
                "formula": formula,
            }
        )

    return {
        "file": _contract_filename(contract_number, ext),
        "format": ext,
        "contract_type": "FRAMEWORK",
        "contract_number": contract_number,
        "parent_contract_number": "",
        "supplier_id": int(sup["id"]),
        "supplier_code": str(sup["code"]),
        "supplier_name": str(sup["name"]),
        "category": cat,
        "effective_from": eff_from.isoformat(),
        "effective_to": eff_to.isoformat(),
        "effective_from_display": fmt_date(eff_from),
        "effective_to_display": fmt_date(eff_to),
        "terms": terms,
        "price_table": price_table,
    }


def _framework_sections(spec: Dict[str, Any]) -> List[Tuple[str, List[Tuple[str, str]]]]:
    t = spec["terms"]
    cat_label = CATEGORY_VI.get(spec["category"], spec["category"])
    return [
        (
            "Điều 1. Đối tượng hợp đồng",
            [
                (
                    "1.1",
                    f"Bên B cung cấp hàng nhóm {cat_label} cho cửa hàng CA_1 và TX_1 của Bên A theo từng đơn đặt hàng. "
                    "Mọi lô hàng cung ứng phải đúng chủng loại, quy cách đóng gói, mã hàng hóa và tiêu chuẩn thương mại "
                    "đã được hai bên thống nhất trong phạm vi hợp đồng này.",
                ),
                (
                    "1.2",
                    "Danh mục mặt hàng và đơn giá trần quy định tại Phụ lục 01, là bộ phận không tách rời của hợp đồng. "
                    "Hai bên có thể bổ sung mặt hàng mới bằng phụ lục văn bản có chữ ký đại diện có thẩm quyền của cả hai bên.",
                ),
            ],
        ),
        (
            "Điều 2. Giá cả",
            [
                (
                    "2.1",
                    "Đơn giá mỗi đơn hàng theo báo giá hằng tháng của Bên B nhưng không vượt quá đơn giá trần tại Phụ lục 01. "
                    "Đồng tiền tính giá và đối chiếu công nợ là đô la Mỹ (USD) theo bảng đơn giá trần đính kèm.",
                ),
                (
                    "2.2",
                    "Đơn giá đã bao gồm chi phí vận chuyển đến kho cửa hàng, chưa bao gồm thuế GTGT. "
                    "Bên B chịu trách nhiệm bốc xếp hàng lên phương tiện vận tải và bàn giao đầy đủ chứng từ giao nhận tại cửa kho của Bên A.",
                ),
                (
                    "2.3",
                    f"Chiết khấu theo số lượng mỗi dòng đơn: từ {t['discount_tier1_qty']} đơn vị giảm {t['discount_tier1_pct']}%; "
                    f"từ {t['discount_tier2_qty']} đơn vị giảm {t['discount_tier2_pct']}%. "
                    "Mức chiết khấu được áp dụng trực tiếp trên hóa đơn của từng dòng đơn hàng khi số lượng đặt đạt ngưỡng tương ứng.",
                ),
            ],
        ),
        (
            "Điều 3. Số lượng đặt hàng",
            [
                (
                    "3.1",
                    f"Số lượng tối thiểu mỗi dòng đơn hàng (MOQ) là {t['moq']} đơn vị. "
                    "Đơn đặt hàng có số lượng thấp hơn mức tối thiểu này cần được Bên B xác nhận chấp thuận trước khi thực hiện giao hàng.",
                ),
                (
                    "3.2",
                    f"Bên A gửi đơn đặt hàng qua hệ thống hoặc email; Bên B xác nhận trong vòng {t['order_confirm_hours']} giờ. "
                    "Trong thông báo xác nhận, Bên B phải nêu rõ mã đơn hàng, số lượng đáp ứng, kho nhận hàng và ngày dự kiến bàn giao "
                    "tại kho cửa hàng. Trường hợp Bên B không phản hồi trong thời hạn quy định hoặc không đủ khả năng đáp ứng số lượng yêu cầu, "
                    "Bên A có quyền điều chuyển một phần hoặc toàn bộ đơn hàng sang nhà cung cấp khác mà không phải bồi thường cho Bên B.",
                ),
            ],
        ),
        (
            "Điều 4. Giao hàng",
            [
                (
                    "4.1",
                    f"Thời gian giao hàng không quá {t['lead_time_days']} ngày kể từ ngày Bên B xác nhận đơn. "
                    "Trường hợp phát sinh trở ngại vận tải nội địa làm ảnh hưởng tiến độ đã xác nhận, Bên B có nghĩa vụ thông báo ngay "
                    "cho bộ phận thu mua của Bên A để phối hợp điều chỉnh lịch tiếp nhận kho.",
                ),
                (
                    "4.2",
                    f"Bên B cam kết tỉ lệ giao hàng đúng hạn tối thiểu {_fmt_pct(t['on_time_rate_pct'])} số đơn hàng trong mỗi quý. "
                    "Tỉ lệ giao đúng hạn được tính trên tổng số đơn đặt hàng hoàn tất bàn giao trong quý dương lịch, đối chiếu theo biên bản nhập kho của Bên A.",
                ),
                (
                    "4.3",
                    "Địa điểm giao hàng là kho của cửa hàng ghi trên đơn. "
                    "Bên A tổ chức kiểm đếm số lượng và tình trạng ngoại quan ngay tại thời điểm nhận hàng với sự chứng kiến của đại diện giao nhận Bên B.",
                ),
            ],
        ),
        (
            "Điều 5. Chất lượng và đổi trả",
            [
                (
                    "5.1",
                    f"Tỉ lệ hàng lỗi tối đa cho phép là {_fmt_pct(t['max_defect_rate_pct'])} số lượng mỗi lô. "
                    "Hàng lỗi bao gồm sản phẩm hư hỏng bao bì, sai mã hàng, thiếu định lượng hoặc không đáp ứng tiêu chuẩn chất lượng lưu hành theo quy định.",
                ),
                (
                    "5.2",
                    f"Hàng lỗi được Bên B đổi trong vòng {t['return_days']} ngày kể từ khi nhận thông báo. "
                    "Bên B có trách nhiệm thu hồi hàng lỗi tại kho cửa hàng của Bên A và giao bổ sung hàng đạt chuẩn thay thế đúng số lượng đã ghi nhận trong biên bản.",
                ),
            ],
        ),
        (
            "Điều 6. Thanh toán",
            [
                (
                    "6.1",
                    f"Bên A thanh toán bằng chuyển khoản trong vòng {t['payment_terms_days']} ngày kể từ ngày nhận đủ hàng và hóa đơn hợp lệ. "
                    "Bộ hồ sơ đề nghị thanh toán gồm hóa đơn tài chính hợp lệ, biên bản giao nhận có xác nhận của thủ kho cửa hàng và bảng kê đối chiếu số lượng thực nhận. "
                    "Mọi khoản bù trừ chiết khấu hoặc phạt vi phạm (nếu có) sẽ được hai bên đối chiếu trước khi thanh toán.",
                ),
            ],
        ),
        (
            "Điều 7. Phạt vi phạm",
            [
                (
                    "7.1",
                    f"Giao hàng trễ: Bên B chịu phạt {_fmt_pct(t['late_penalty_pct_per_day'])} giá trị phần hàng giao trễ cho mỗi ngày trễ, "
                    f"tổng mức phạt không quá {_fmt_pct(t['late_penalty_cap_pct'])} giá trị đơn hàng. "
                    "Số ngày trễ được tính từ ngày kế tiếp sau hạn chót giao hàng quy định tại Khoản 4.1 đến ngày thực tế hoàn tất bàn giao tại kho cửa hàng.",
                ),
                (
                    "7.2",
                    "Nếu tỉ lệ giao đúng hạn trong quý thấp hơn mức cam kết tại Khoản 4.2, Bên A có quyền tạm ngừng đặt hàng và đánh giá lại nhà cung cấp. "
                    "Bên B phải gửi kế hoạch khắc phục bằng văn bản trong thời hạn hợp lý trước khi hai bên xem xét tiếp tục phân bổ đơn hàng.",
                ),
                (
                    "7.3",
                    f"Hàng lỗi vượt mức tại Khoản 5.1: Bên B chịu toàn bộ chi phí đổi trả và chịu phạt {t['defect_excess_penalty_pct']}% giá trị lô hàng. "
                    "Trường hợp Bên B không hoàn tất đổi trả đúng hạn tại Khoản 5.2, Bên A có quyền khấu trừ giá trị phần hàng lỗi vào đợt thanh toán gần nhất.",
                ),
            ],
        ),
        (
            "Điều 8. Hiệu lực hợp đồng",
            [
                (
                    "8.1",
                    f"Hợp đồng có hiệu lực từ ngày {spec['effective_from_display']} đến hết ngày {spec['effective_to_display']}. "
                    "Các đơn đặt hàng đã được hai bên xác nhận trước ngày hết hiệu lực vẫn tiếp tục được thực hiện đầy đủ theo các điều khoản của hợp đồng này.",
                ),
                (
                    "8.2",
                    f"Bên muốn chấm dứt hợp đồng trước hạn phải thông báo bằng văn bản trước {t['early_termination_notice_days']} ngày. "
                    "Việc chấm dứt trước hạn không làm miễn trừ nghĩa vụ thanh toán và nghĩa vụ xử lý hàng lỗi phát sinh từ các lô hàng đã giao trước đó.",
                ),
            ],
        ),
        (
            "Điều 9. Bất khả kháng",
            [
                (
                    "9.1",
                    "Trong trường hợp xảy ra sự kiện bất khả kháng như thiên tai, bão lụt, động đất, dịch bệnh hoặc quyết định bắt buộc "
                    "của cơ quan nhà nước có thẩm quyền nằm ngoài khả năng kiểm soát hợp lý của các bên, bên bị ảnh hưởng được tạm hoãn "
                    f"thực hiện nghĩa vụ bị tác động và phải thông báo bằng văn bản cho bên kia trong vòng {t['force_majeure_notice_days']} ngày "
                    "kể từ khi sự kiện xảy ra, kèm theo bằng chứng xác nhận phù hợp.",
                ),
            ],
        ),
        (
            "Điều 10. Giải quyết tranh chấp",
            [
                (
                    "10.1",
                    "Tranh chấp được giải quyết bằng thương lượng; nếu không thành sẽ đưa ra Tòa án nhân dân TP. Hồ Chí Minh. "
                    "Trong thời gian chờ giải quyết tranh chấp, hai bên vẫn tiếp tục thực hiện đầy đủ các nghĩa vụ không có tranh chấp của hợp đồng này.",
                ),
            ],
        ),
    ]


def _make_pdf_styles() -> Dict[str, ParagraphStyle]:
    _register_vn_fonts()
    return {
        "title": ParagraphStyle("title", fontName=FONT_BOLD, fontSize=12.5, leading=18, alignment=TA_CENTER, spaceAfter=6),
        "subtitle": ParagraphStyle("subtitle", fontName=FONT_BOLD, fontSize=11, leading=15, alignment=TA_CENTER, spaceAfter=4),
        "motto": ParagraphStyle("motto", fontName=FONT_REG, fontSize=10.5, leading=15, alignment=TA_CENTER, spaceAfter=10),
        "heading": ParagraphStyle("heading", fontName=FONT_BOLD, fontSize=11, leading=17, spaceBefore=12, spaceAfter=5, keepWithNext=True),
        "body": ParagraphStyle("body", fontName=FONT_REG, fontSize=10.5, leading=18.2, alignment=TA_JUSTIFY, spaceAfter=7.5),
        "meta": ParagraphStyle("meta", fontName=FONT_REG, fontSize=10.5, leading=16.5, alignment=TA_LEFT, spaceAfter=5),
        "cell": ParagraphStyle("cell", fontName=FONT_REG, fontSize=9.5, leading=13, alignment=TA_LEFT),
        "cell_c": ParagraphStyle("cell_c", fontName=FONT_REG, fontSize=9.5, leading=13, alignment=TA_CENTER),
        "cell_b": ParagraphStyle("cell_b", fontName=FONT_BOLD, fontSize=9.5, leading=13, alignment=TA_CENTER),
    }


def _build_pdf_with_page_numbers(path: Path, story_builder) -> int:
    """Sinh PDF xác định (invariant=1) với số trang 'Trang X / Y' ở chân trang."""
    rl_config.invariant = 1
    _register_vn_fonts()

    # Bước 1: đo tổng số trang
    buf = io.BytesIO()
    page_counter = [0]

    def _count_page(canvas, _doc):
        page_counter[0] = max(page_counter[0], canvas.getPageNumber())

    doc1 = SimpleDocTemplate(
        buf, pagesize=A4, leftMargin=2.2 * cm, rightMargin=2.2 * cm, topMargin=2.2 * cm, bottomMargin=2.4 * cm
    )
    doc1.build(story_builder(), onFirstPage=_count_page, onLaterPages=_count_page)
    total_pages = page_counter[0]

    # Bước 2: ghi file thật với footer "Trang X / Y"
    def _draw_footer(canvas, _doc):
        canvas.saveState()
        canvas.setFont(FONT_REG, 9)
        canvas.drawCentredString(A4[0] / 2.0, 1.2 * cm, f"Trang {canvas.getPageNumber()} / {total_pages}")
        canvas.restoreState()

    doc2 = SimpleDocTemplate(
        str(path),
        pagesize=A4,
        leftMargin=2.2 * cm,
        rightMargin=2.2 * cm,
        topMargin=2.2 * cm,
        bottomMargin=2.4 * cm,
        title=path.stem,
        author="Cong ty POC Ban le",
    )
    doc2.build(story_builder(), onFirstPage=_draw_footer, onLaterPages=_draw_footer)
    return total_pages


def _write_framework_pdf(spec: Dict[str, Any], out_path: Path) -> int:
    styles = _make_pdf_styles()
    sections = _framework_sections(spec)

    def _story():
        s: List[Any] = [
            Paragraph("CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM", styles["subtitle"]),
            Paragraph("Độc lập - Tự do - Hạnh phúc", styles["motto"]),
            Spacer(1, 6),
            Paragraph(f"HỢP ĐỒNG NGUYÊN TẮC MUA BÁN HÀNG HÓA — Số: {spec['contract_number']}", styles["title"]),
            Spacer(1, 8),
            Paragraph(
                f"Hôm nay, ngày {spec['effective_from_display']}, tại TP. Hồ Chí Minh, hai bên gồm có:",
                styles["meta"],
            ),
            Paragraph(
                "<b>Bên A (Bên mua):</b> Công ty POC Bán lẻ — đơn vị vận hành chuỗi cửa hàng bán lẻ CA_1 và TX_1.",
                styles["meta"],
            ),
            Paragraph(
                f"<b>Bên B (Bên bán):</b> {spec['supplier_name']} (Mã nhà cung cấp: {spec['supplier_code']}).",
                styles["meta"],
            ),
            Paragraph(
                "Sau khi bàn bạc và thống nhất, hai bên đồng ý ký kết Hợp đồng nguyên tắc mua bán hàng hóa với các điều khoản dưới đây:",
                styles["body"],
            ),
        ]
        for heading, clauses in sections:
            s.append(Paragraph(heading, styles["heading"]))
            for num, body in clauses:
                s.append(Paragraph(f"<b>Khoản {num}.</b> {body}", styles["body"]))

        s.append(Spacer(1, 12))
        sig_tbl = Table(
            [
                [Paragraph("<b>ĐẠI DIỆN BÊN A</b><br/>Công ty POC Bán lẻ", styles["cell_c"]),
                 Paragraph(f"<b>ĐẠI DIỆN BÊN B</b><br/>{spec['supplier_name']}", styles["cell_c"])],
                [Spacer(1, 32), Spacer(1, 32)],
                [Paragraph("(Ký, ghi rõ họ tên và đóng dấu)", styles["cell_c"]),
                 Paragraph("(Ký, ghi rõ họ tên và đóng dấu)", styles["cell_c"])],
            ],
            colWidths=[8.0 * cm, 8.0 * cm],
        )
        s.append(sig_tbl)
        s.append(Spacer(1, 14))

        s.append(Paragraph(f"PHỤ LỤC 01 — BẢNG ĐƠN GIÁ TRẦN ({spec['contract_number']})", styles["heading"]))
        s.append(
            Paragraph(
                f"Kèm theo Hợp đồng số {spec['contract_number']} giữa Công ty POC Bán lẻ và {spec['supplier_name']}. "
                "Đơn giá áp dụng theo từng đơn đặt hàng không được vượt quá đơn giá trần nêu trong bảng sau:",
                styles["body"],
            )
        )
        rows: List[List[Any]] = [
            [
                Paragraph("STT", styles["cell_b"]),
                Paragraph("Mã hàng", styles["cell_b"]),
                Paragraph("Cửa hàng", styles["cell_b"]),
                Paragraph("Đơn giá trần (USD)", styles["cell_b"]),
            ]
        ]
        for row in spec["price_table"]:
            rows.append(
                [
                    Paragraph(str(row["stt"]), styles["cell_c"]),
                    Paragraph(row["sku_code"], styles["cell"]),
                    Paragraph(row["store_code"], styles["cell_c"]),
                    Paragraph(row["ceiling_price_display"], styles["cell_c"]),
                ]
            )
        tbl = Table(rows, colWidths=[1.8 * cm, 6.4 * cm, 3.4 * cm, 4.6 * cm], repeatRows=1)
        tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EAECEF")),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#999999")),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )
        s.append(tbl)
        return s

    return _build_pdf_with_page_numbers(out_path, _story)


def _save_deterministic_docx(doc: Document, out_path: Path) -> None:
    """Lưu DOCX và chuẩn hóa timestamp + thứ tự file trong ZIP để sha256 xác định 100%."""
    doc.core_properties.author = "Công ty POC Bán lẻ"
    doc.core_properties.last_modified_by = "Công ty POC Bán lẻ"
    doc.core_properties.created = FIXED_DT
    doc.core_properties.modified = FIXED_DT
    doc.core_properties.revision = 1

    raw = io.BytesIO()
    doc.save(raw)
    raw.seek(0)
    with zipfile.ZipFile(raw, "r") as zin, zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for name in sorted(zin.namelist()):
            data = zin.read(name)
            zi = zipfile.ZipInfo(filename=name, date_time=FIXED_ZIP_DT)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o600 << 16
            zout.writestr(zi, data)


def _write_framework_docx(spec: Dict[str, Any], out_path: Path) -> None:
    doc = Document()
    for sec in doc.sections:
        sec.top_margin = Cm(2.2)
        sec.bottom_margin = Cm(2.2)
        sec.left_margin = Cm(2.2)
        sec.right_margin = Cm(2.2)

    normal = doc.styles["Normal"]
    normal.font.name = "Arial"
    normal.font.size = Pt(11)

    p_title = doc.add_paragraph()
    r = p_title.add_run(f"HỢP ĐỒNG NGUYÊN TẮC MUA BÁN HÀNG HÓA — Số: {spec['contract_number']}")
    r.bold = True
    r.font.size = Pt(13)

    doc.add_paragraph(f"Hôm nay, ngày {spec['effective_from_display']}, tại TP. Hồ Chí Minh, hai bên gồm có:")
    doc.add_paragraph("Bên A (Bên mua): Công ty POC Bán lẻ — vận hành cửa hàng CA_1 và TX_1.")
    doc.add_paragraph(f"Bên B (Bên bán): {spec['supplier_name']} (Mã nhà cung cấp: {spec['supplier_code']}).")

    for heading, clauses in _framework_sections(spec):
        h = doc.add_paragraph()
        hr = h.add_run(heading)
        hr.bold = True
        for num, body in clauses:
            cp = doc.add_paragraph()
            nr = cp.add_run(f"Khoản {num}. ")
            nr.bold = True
            cp.add_run(body)

    p_app = doc.add_paragraph()
    ar = p_app.add_run(f"PHỤ LỤC 01 — BẢNG ĐƠN GIÁ TRẦN ({spec['contract_number']})")
    ar.bold = True
    doc.add_paragraph(
        f"Kèm theo Hợp đồng số {spec['contract_number']} giữa Công ty POC Bán lẻ và {spec['supplier_name']}."
    )

    tbl = doc.add_table(rows=1, cols=4)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.style = "Table Grid"
    headers = ["STT", "Mã hàng", "Cửa hàng", "Đơn giá trần (USD)"]
    for i, text in enumerate(headers):
        cell = tbl.rows[0].cells[i]
        cell.text = text
        if cell.paragraphs and cell.paragraphs[0].runs:
            cell.paragraphs[0].runs[0].bold = True
    for row in spec["price_table"]:
        cells = tbl.add_row().cells
        cells[0].text = str(row["stt"])
        cells[1].text = row["sku_code"]
        cells[2].text = row["store_code"]
        cells[3].text = row["ceiling_price_display"]

    _save_deterministic_docx(doc, out_path)


def _write_amendment_pdf(spec: Dict[str, Any], out_path: Path) -> int:
    styles = _make_pdf_styles()

    def _story():
        s: List[Any] = [
            Paragraph("CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM", styles["subtitle"]),
            Paragraph("Độc lập - Tự do - Hạnh phúc", styles["motto"]),
            Spacer(1, 6),
            Paragraph(f"PHỤ LỤC SỬA ĐỔI HỢP ĐỒNG — Số: {spec['contract_number']}", styles["title"]),
            Paragraph(f"(Kèm theo Hợp đồng số {spec['parent_contract_number']})", styles["subtitle"]),
            Spacer(1, 8),
            Paragraph(
                f"Căn cứ Hợp đồng nguyên tắc mua bán hàng hóa số {spec['parent_contract_number']} "
                f"ký giữa Công ty POC Bán lẻ (Bên A) và {spec['supplier_name']} (Bên B);",
                styles["body"],
            ),
            Paragraph(
                "Hai bên thống nhất lập Phụ lục sửa đổi một số điều khoản của hợp đồng gốc như sau:",
                styles["body"],
            ),
            Paragraph("Điều 1. Nội dung sửa đổi", styles["heading"]),
        ]
        for idx, ch in enumerate(spec["amendments"], start=1):
            s.append(
                Paragraph(
                    f"<b>1.{idx}.</b> Khoản {ch['clause']} Điều {ch['article']} của Hợp đồng số "
                    f"{spec['parent_contract_number']} được sửa đổi như sau: {ch['new_text']}",
                    styles["body"],
                )
            )
        s.append(Paragraph("Điều 2. Hiệu lực của phụ lục", styles["heading"]))
        s.append(
            Paragraph(
                f"<b>2.1.</b> Phụ lục này có hiệu lực từ ngày {spec['effective_from_display']} đến hết ngày {spec['effective_to_display']}.",
                styles["body"],
            )
        )
        s.append(
            Paragraph(
                f"<b>2.2.</b> Các điều khoản khác của Hợp đồng số {spec['parent_contract_number']} không được sửa đổi tại Phụ lục này vẫn giữ nguyên hiệu lực thi hành.",
                styles["body"],
            )
        )
        s.append(Spacer(1, 18))
        sig_tbl = Table(
            [
                [Paragraph("<b>ĐẠI DIỆN BÊN A</b><br/>Công ty POC Bán lẻ", styles["cell_c"]),
                 Paragraph(f"<b>ĐẠI DIỆN BÊN B</b><br/>{spec['supplier_name']}", styles["cell_c"])],
                [Spacer(1, 32), Spacer(1, 32)],
                [Paragraph("(Ký, ghi rõ họ tên và đóng dấu)", styles["cell_c"]),
                 Paragraph("(Ký, ghi rõ họ tên và đóng dấu)", styles["cell_c"])],
            ],
            colWidths=[8.0 * cm, 8.0 * cm],
        )
        s.append(sig_tbl)
        return s

    return _build_pdf_with_page_numbers(out_path, _story)


def _check_clause_page_split(pages: List[str]) -> Optional[str]:
    """Kiểm tra có ít nhất 1 khoản bị ngắt qua hai trang liên tiếp (trang sau bắt đầu giữa chừng trước Khoản/Điều/PHỤ LỤC)."""
    for idx in range(len(pages) - 1):
        next_lines = [ln.strip() for ln in pages[idx + 1].splitlines() if ln.strip() and not ln.strip().startswith("Trang ")]
        if not next_lines:
            continue
        first_line = next_lines[0]
        if not first_line.startswith(("Điều ", "Khoản ", "PHỤ LỤC", "ĐẠI DIỆN", "STT", "CỘNG HÒA")):
            return f"Trang {idx + 1}->{idx + 2}: '{first_line[:60]}'"
    return None


def _expected_verbatim_values(spec: Dict[str, Any]) -> List[str]:
    vals: List[str] = [spec["contract_number"], spec["supplier_name"], spec["effective_from_display"], spec["effective_to_display"]]
    if spec["contract_type"] == "FRAMEWORK":
        t = spec["terms"]
        vals.extend(
            [
                f"{t['discount_tier1_qty']} đơn vị",
                f"{t['discount_tier1_pct']}%",
                f"{t['discount_tier2_qty']} đơn vị",
                f"{t['discount_tier2_pct']}%",
                f"{t['moq']} đơn vị",
                f"{t['lead_time_days']} ngày",
                _fmt_pct(t["on_time_rate_pct"]),
                _fmt_pct(t["max_defect_rate_pct"]),
                f"{t['return_days']} ngày",
                f"{t['payment_terms_days']} ngày",
                _fmt_pct(t["late_penalty_pct_per_day"]),
                _fmt_pct(t["late_penalty_cap_pct"]),
                f"{t['defect_excess_penalty_pct']}%",
                f"{t['early_termination_notice_days']} ngày",
                f"{t['force_majeure_notice_days']} ngày",
            ]
        )
        for row in spec["price_table"]:
            vals.append(row["sku_code"])
            vals.append(row["ceiling_price_display"])
    else:
        vals.append(spec["parent_contract_number"])
        for ch in spec["amendments"]:
            vals.extend(ch["verbatim_tokens"])
    return vals


def generate_all(out_dir: Path = OUT_DIR) -> Dict[str, Any]:
    biz_date = resolve_business_date()
    suppliers, quotes_by_sup = _fetch_db_data(biz_date)
    sup_by_code = {str(s["code"]): s for s in suppliers}

    out_dir.mkdir(parents=True, exist_ok=True)
    specs: List[Dict[str, Any]] = []

    # 1-9: Hợp đồng nguyên tắc cho 9 nhà cung cấp
    for sup in suppliers:
        code = str(sup["code"])
        skus = quotes_by_sup[int(sup["id"])]
        if code == "SUP_HOUS_CHEAP":
            # C1: chỉ có HĐ-2015 đã hết hạn
            specs.append(
                _build_framework_spec(
                    sup, skus, year=2015, eff_from=dt.date(2015, 4, 1), eff_to=dt.date(2016, 3, 31)
                )
            )
        elif code == "SUP_FOOD_FAST":
            # C2: 2 SKU có đơn giá trần = 0,95 * báo giá hiện hành
            specs.append(
                _build_framework_spec(
                    sup, skus, year=2016, eff_from=dt.date(2016, 1, 1), eff_to=dt.date(2016, 12, 31),
                    c2_below_current=True,
                )
            )
        elif code == "SUP_FOOD_CHEAP":
            # C3: cam kết đúng hạn 90%
            specs.append(
                _build_framework_spec(
                    sup, skus, year=2016, eff_from=dt.date(2016, 1, 1), eff_to=dt.date(2016, 12, 31),
                    overrides={"on_time_rate_pct": 90},
                )
            )
        elif code == "SUP_HOBB_CHEAP":
            # C6: MOQ 150 thay vì 100
            specs.append(
                _build_framework_spec(
                    sup, skus, year=2016, eff_from=dt.date(2016, 1, 1), eff_to=dt.date(2016, 12, 31),
                    overrides={"moq": 150},
                )
            )
        else:
            specs.append(
                _build_framework_spec(
                    sup, skus, year=2016, eff_from=dt.date(2016, 1, 1), eff_to=dt.date(2016, 12, 31)
                )
            )

    # 10: C7 - Hợp đồng cũ HĐ-2015/FOOD-FAST
    sup_ff = sup_by_code["SUP_FOOD_FAST"]
    specs.append(
        _build_framework_spec(
            sup_ff,
            quotes_by_sup[int(sup_ff["id"])],
            year=2015,
            eff_from=dt.date(2015, 1, 1),
            eff_to=dt.date(2015, 12, 31),
            overrides={"late_penalty_pct_per_day": 0.3, "late_penalty_cap_pct": 5},
        )
    )

    # 11: C4 - Phụ lục sửa đổi còn hiệu lực PL-SĐ01/HĐ-2016/FOOD-BAL
    sup_fb = sup_by_code["SUP_FOOD_BAL"]
    c4_num = "PL-SĐ01/HĐ-2016/FOOD-BAL"
    specs.append(
        {
            "file": _contract_filename(c4_num, "pdf"),
            "format": "pdf",
            "contract_type": "AMENDMENT",
            "contract_number": c4_num,
            "parent_contract_number": "HĐ-2016/FOOD-BAL",
            "supplier_id": int(sup_fb["id"]),
            "supplier_code": str(sup_fb["code"]),
            "supplier_name": str(sup_fb["name"]),
            "category": str(sup_fb["category"]),
            "effective_from": "2016-03-01",
            "effective_to": "2016-12-31",
            "effective_from_display": "01/03/2016",
            "effective_to_display": "31/12/2016",
            "amendments": [
                {
                    "article": 4,
                    "clause": "4.1",
                    "field": "lead_time_days",
                    "old_value": 7,
                    "new_value": 5,
                    "new_text": "Thời gian giao hàng không quá 5 ngày kể từ ngày Bên B xác nhận đơn.",
                    "verbatim_tokens": ["Khoản 4.1 Điều 4 của Hợp đồng số HĐ-2016/FOOD-BAL được sửa đổi như sau:", "5 ngày"],
                },
                {
                    "article": 7,
                    "clause": "7.1",
                    "field": "late_penalty",
                    "old_value": {"pct_per_day": 0.3, "cap_pct": 6},
                    "new_value": {"pct_per_day": 1, "cap_pct": 10},
                    "new_text": "Giao hàng trễ: Bên B chịu phạt 1% giá trị phần hàng giao trễ cho mỗi ngày trễ, tổng mức phạt không quá 10% giá trị đơn hàng.",
                    "verbatim_tokens": ["Khoản 7.1 Điều 7 của Hợp đồng số HĐ-2016/FOOD-BAL được sửa đổi như sau:", "1%", "10%"],
                },
            ],
        }
    )

    # 12: C5 - Phụ lục sửa đổi chưa hiệu lực PL-SĐ01/HĐ-2016/HOBB-FAST
    sup_hf = sup_by_code["SUP_HOBB_FAST"]
    c5_num = "PL-SĐ01/HĐ-2016/HOBB-FAST"
    specs.append(
        {
            "file": _contract_filename(c5_num, "pdf"),
            "format": "pdf",
            "contract_type": "AMENDMENT",
            "contract_number": c5_num,
            "parent_contract_number": "HĐ-2016/HOBB-FAST",
            "supplier_id": int(sup_hf["id"]),
            "supplier_code": str(sup_hf["code"]),
            "supplier_name": str(sup_hf["name"]),
            "category": str(sup_hf["category"]),
            "effective_from": "2016-07-01",
            "effective_to": "2016-12-31",
            "effective_from_display": "01/07/2016",
            "effective_to_display": "31/12/2016",
            "amendments": [
                {
                    "article": 6,
                    "clause": "6.1",
                    "field": "payment_terms_days",
                    "old_value": 30,
                    "new_value": 45,
                    "new_text": "Bên A thanh toán bằng chuyển khoản trong vòng 45 ngày kể từ ngày nhận đủ hàng và hóa đơn hợp lệ.",
                    "verbatim_tokens": ["Khoản 6.1 Điều 6 của Hợp đồng số HĐ-2016/HOBB-FAST được sửa đổi như sau:", "45 ngày"],
                },
            ],
        }
    )

    # Ghi 12 file và kiểm tra vòng tròn bắt buộc (R1.3)
    for spec in specs:
        out_path = out_dir / spec["file"]
        if spec["contract_type"] == "FRAMEWORK" and spec["format"] == "pdf":
            pages_count = _write_framework_pdf(spec, out_path)
            assert 3 <= pages_count <= 4, f"{spec['file']} có {pages_count} trang (yêu cầu 3-4 trang)"
        elif spec["contract_type"] == "FRAMEWORK" and spec["format"] == "docx":
            _write_framework_docx(spec, out_path)
            pages_count = None
        else:
            pages_count = _write_amendment_pdf(spec, out_path)

        full_text, per_page = read_contract_text(out_path)
        assert full_text == unicodedata.normalize("NFC", full_text)
        # Không chứa các nội dung cấm
        low = full_text.lower()
        for bad in FORBIDDEN_TERMS:
            assert bad not in low, f"{spec['file']} chứa nội dung cấm: '{bad}'"

        # Kiểm tra từng giá trị nguyên văn trong text đọc lại (chuẩn hóa khoảng trắng để tránh tách dòng theo font)
        norm_full_text = " ".join(full_text.split())
        verbatim = _expected_verbatim_values(spec)
        for token in verbatim:
            assert " ".join(token.split()) in norm_full_text, f"{spec['file']} thiếu token nguyên văn: '{token}'"

        split_note = _check_clause_page_split(per_page) if spec["contract_type"] == "FRAMEWORK" and spec["format"] == "pdf" else None
        if spec["contract_type"] == "FRAMEWORK" and spec["format"] == "pdf":
            assert split_note is not None, f"{spec['file']} chưa có khoản nào ngắt qua 2 trang"

        spec["pages"] = pages_count
        spec["sha256"] = _sha256_file(out_path)
        spec["verbatim_tokens"] = verbatim
        if split_note:
            spec["clause_page_split"] = split_note

    # Ghi manifest.csv
    manifest_path = out_dir / "manifest.csv"
    with open(manifest_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "file",
                "supplier_id",
                "supplier_code",
                "contract_number",
                "contract_type",
                "parent_contract_number",
                "effective_from",
                "effective_to",
            ],
            lineterminator="\n",
        )
        writer.writeheader()
        for spec in specs:
            writer.writerow(
                {
                    "file": spec["file"],
                    "supplier_id": spec["supplier_id"],
                    "supplier_code": spec["supplier_code"],
                    "contract_number": spec["contract_number"],
                    "contract_type": spec["contract_type"],
                    "parent_contract_number": spec["parent_contract_number"],
                    "effective_from": spec["effective_from"],
                    "effective_to": spec["effective_to"],
                }
            )

    # Dựng planted_cases C1-C7 cho answer_key.json
    ff_2016 = next(s for s in specs if s["contract_number"] == "HĐ-2016/FOOD-FAST")
    c2_rows = {
        f"{r['sku_code']}@{r['store_code']}": {
            "ceiling_price_usd": r["ceiling_price_usd"],
            "ceiling_price_display": r["ceiling_price_display"],
            "current_quote_usd": r["current_quote_usd"],
        }
        for r in ff_2016["price_table"]
        if (r["sku_code"], r["store_code"]) in C2_SKUS
    }
    planted_cases = {
        "C1": {
            "supplier_code": "SUP_HOUS_CHEAP",
            "contract_number": "HĐ-2015/HOUS-CHEAP",
            "effective_from": "2015-04-01",
            "effective_to": "2016-03-31",
            "status_at_business_date": "EXPIRED",
        },
        "C2": {
            "supplier_code": "SUP_FOOD_FAST",
            "contract_number": "HĐ-2016/FOOD-FAST",
            "skus": c2_rows,
        },
        "C3": {
            "supplier_code": "SUP_FOOD_CHEAP",
            "contract_number": "HĐ-2016/FOOD-CHEAP",
            "clause": "4.2",
            "on_time_rate_pct": 90,
        },
        "C4": {
            "supplier_code": "SUP_FOOD_BAL",
            "contract_number": "PL-SĐ01/HĐ-2016/FOOD-BAL",
            "parent_contract_number": "HĐ-2016/FOOD-BAL",
            "effective_from": "2016-03-01",
            "status_at_business_date": "ACTIVE",
            "changes": {
                "4.1": {"lead_time_days": 5, "from": 7},
                "7.1": {"late_penalty_pct_per_day": 1, "late_penalty_cap_pct": 10, "from_pct_per_day": 0.3, "from_cap_pct": 6},
            },
        },
        "C5": {
            "supplier_code": "SUP_HOBB_FAST",
            "contract_number": "PL-SĐ01/HĐ-2016/HOBB-FAST",
            "parent_contract_number": "HĐ-2016/HOBB-FAST",
            "effective_from": "2016-07-01",
            "status_at_business_date": "NOT_YET_EFFECTIVE",
            "changes": {
                "6.1": {"payment_terms_days": 45, "from": 30},
            },
        },
        "C6": {
            "supplier_code": "SUP_HOBB_CHEAP",
            "contract_number": "HĐ-2016/HOBB-CHEAP",
            "clause": "3.1",
            "moq": 150,
            "quote_moq": 100,
        },
        "C7": {
            "supplier_code": "SUP_FOOD_FAST",
            "old_contract_number": "HĐ-2015/FOOD-FAST",
            "old_effective_from": "2015-01-01",
            "old_effective_to": "2015-12-31",
            "old_clause_7_1": {"late_penalty_pct_per_day": 0.3, "late_penalty_cap_pct": 5},
            "current_contract_number": "HĐ-2016/FOOD-FAST",
            "current_clause_7_1": {"late_penalty_pct_per_day": 0.5, "late_penalty_cap_pct": 8},
        },
    }

    answer_key = {
        "business_date": biz_date.isoformat(),
        "total_files": len(specs),
        "planted_cases": planted_cases,
        "contracts": specs,
    }
    ak_path = out_dir / "answer_key.json"
    ak_path.write_text(json.dumps(answer_key, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return answer_key


if __name__ == "__main__":
    ak = generate_all()
    print(f"Đã sinh {ak['total_files']} hợp đồng vào {OUT_DIR} (business_date={ak['business_date']})")
    for c in ak["contracts"]:
        print(f"  - {c['file']:32s} | {c['format']:4s} | pages={str(c['pages']):4s} | sha256={c['sha256'][:16]}...")
