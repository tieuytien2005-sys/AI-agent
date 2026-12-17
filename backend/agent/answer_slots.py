"""
Xây dựng danh mục ô số liệu tự mang nhãn, kiểm tra câu trả lời thô và điền ô cho Agent (A4).
"""
import datetime as dt
import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

from backend.core import config
from backend.core.settings import get_setting
from backend.core.vn_format import fmt_date, fmt_date_range, fmt_money, format_vn_number

_RISK_VI = {"HIGH": "Cao", "MEDIUM": "Trung bình", "LOW": "Thấp", "NONE": "An toàn"}
_OPT_SLOTS = (
    ("pa_nhanh_nhat", "FASTEST", "phương án giao nhanh nhất"),
    ("pa_can_bang", "BALANCED", "phương án cân bằng"),
    ("pa_re_nhat", "CHEAPEST", "phương án đơn giá rẻ nhất"),
)

_SLOT_RE = re.compile(r"\{([^{}]+)\}")
_ALLOWED_ID_RES = (
    re.compile(r"\b[A-Za-z]+_\d+_\d+\b"),
    re.compile(r"\b[A-Z]{2,6}_\d+\b"),
    re.compile(r"\bPR-\d{8}-\d{4}\b"),
)
_PROMPT_ID_RES = (
    re.compile(r"\b(?:FOODS|HOBBIES|HOUSEHOLD)[\s_-]+\d+[\s_-]+\d+\b", re.IGNORECASE),
    re.compile(r"\b(?:CA|TX|WI|HCM)[\s_-]?\d+\b", re.IGNORECASE),
    re.compile(r"\b[A-Z]{2,6}_\d+\b"),
    re.compile(r"\bPR-\d{8}-\d{4}\b", re.IGNORECASE),
)
_PERIOD_28_RE = re.compile(r"28\s*ngày|4\s*tuần|bốn\s*tuần|tháng", re.IGNORECASE)
_PERIOD_7_RE = re.compile(r"(?<!\d\s)(?<!bốn\s)(?:tuần\s*sau|tuần\s*tới)|7\s*ngày|bảy\s*ngày|một\s*tuần|1\s*tuần", re.IGNORECASE)
_OPT_PREFIX_RE = re.compile(r"\{(pa_(?:khuyen_nghi|nhanh_nhat|can_bang|re_nhat))\.[a-z_]+\}")

# A1–A3 regexes
_PR_CLAIM_DIRECT_RE = re.compile(r"(?<!chua\s)(?<!khong\s)(?<!khong\sphai\s)\bda\s+(?:lap|tao)\s+(?:phieu|de\s+xuat)\b")
_PR_CLAIM_PASSIVE_RE = re.compile(r"\bphieu(?:\s+[^\s.,;:!?]+){0,8}\s+da\s+duoc\s+(?:tao|lap)\b")
_PR_COND_FUTURE_RE = re.compile(
    r"\b(?:se\s+(?:lap|tao)\s+(?:phieu|de\s+xuat)"
    r"|co\s+the\s+(?:lap|tao)\s+(?:phieu|de\s+xuat)"
    r"|neu\s+(?:thieu\s+hang|can)[^.!?\n]{0,60}(?:lap|tao)\s+(?:phieu|de\s+xuat))\b"
)
_RISK_LEVEL_PREFIX_RE = re.compile(
    r"^\s*(?:Cao|Trung\s+bình|Thấp|An\s+toàn|Dư)\s*(?:vì|do|:)\s*",
    re.IGNORECASE,
)
_PR_CODE_RE = re.compile(r"\bPR-\d{8}-\d{4}\b", re.IGNORECASE)
_STEP_HEADING_RE = re.compile(r"(?m)^\s*(?:[-*•]\s*)?(?:\*{1,2})?\s*Bước\s+\d+\s*[:.]", re.IGNORECASE)
_FORBIDDEN_UNIT_GLOBAL_RE = re.compile(r"(?<![A-Za-zÀ-ỹà-ỹ0-9_])(?:VND|kg)(?![A-Za-zÀ-ỹà-ỹ0-9_])", re.IGNORECASE)
_UNIT_AFTER_SLOT_RE = re.compile(
    r"^\s*(?:/\s*(?:kg|đv|đơn\s+vị)(?![A-Za-zÀ-ỹà-ỹ0-9_])"
    r"|(?:USD|VND|đồng|đv|đơn\s+vị|kg|ngày(?!\s+(?:giao|dự\s+kiến))|đ)(?![A-Za-zÀ-ỹà-ỹ0-9_])|%)",
    re.IGNORECASE,
)


def _strip_accents_lower(text: str) -> str:
    s = (text or "").replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", s)
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn").lower()


def _infer_slot_unit(value: str) -> str:
    """Suy ra đơn vị của ô từ phần đuôi giá trị đã định dạng: USD, đv, ngày, %, hoặc rỗng (A3)."""
    base = re.sub(r"\s*\([^()]*\)\s*$", "", (value or "").strip()).strip()
    if base.endswith("USD"):
        return "USD"
    if base.endswith("đv"):
        return "đv"
    if base.endswith("ngày"):
        return "ngày"
    if base.endswith("%"):
        return "%"
    return ""


def _parse_date_value(val: Any) -> Optional[dt.date]:
    if isinstance(val, dt.datetime):
        return val.date()
    if isinstance(val, dt.date):
        return val
    s = str(val or "").strip()
    if not s:
        return None
    m_iso = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m_iso:
        try:
            return dt.date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        except ValueError:
            return None
    m_vn = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", s)
    if m_vn:
        try:
            return dt.date(int(m_vn.group(3)), int(m_vn.group(2)), int(m_vn.group(1)))
        except ValueError:
            return None
    return None


def format_recommendation_basis(
    basis: Optional[str],
    projected_stockout_date: Optional[str] = None,
    expected_delivery_date: Optional[str] = None,
) -> Optional[str]:
    """Định dạng cơ sở chọn phương án khuyến nghị đúng theo so sánh ngày giao và ngày hết hàng (C1)."""
    if not basis:
        return None
    raw = str(basis).strip()
    if not raw:
        return None
    upper = raw.upper()
    if upper == "SCORE":
        return "có điểm tổng hợp cao nhất"
    if upper == "URGENCY":
        so_d = _parse_date_value(projected_stockout_date)
        deliv_d = _parse_date_value(expected_delivery_date)
        if so_d is None or deliv_d is None:
            return "khẩn cấp: chọn phương án về sớm nhất"
        so_txt = fmt_date(so_d)
        deliv_txt = fmt_date(deliv_d)
        if deliv_d <= so_d:
            return f"khẩn cấp: về kịp trước ngày dự kiến hết hàng {so_txt}"
        return f"khẩn cấp: dự kiến hết hàng {so_txt}, không phương án nào về kịp; chọn phương án về sớm nhất ({deliv_txt})"
    return raw


def _registered_tool_names() -> List[str]:
    names = {
        "get_stock_risk",
        "get_forecasts_summary",
        "get_supplier_quotes",
        "evaluate_supplier_options",
        "create_purchase_request",
        "search_contract_clauses",
        "query_purchase_requests",
        "get_purchase_request_audit",
        "get_supplier_compliance",
    }
    try:
        from backend.agent.tool_registry import TOOL_FUNCTIONS, TOOLS

        names.update(TOOL_FUNCTIONS.keys())
        for t in TOOLS:
            fn = (t.get("function") or {}).get("name")
            if fn:
                names.add(str(fn))
    except Exception:
        pass
    return sorted(names)


def validate_answer_safety_rules(
    answer: str,
    has_created_pr: bool = False,
    allow_pr_codes: bool = False,
) -> List[str]:
    """
    Kiểm tra quy tắc A1 (PR_CLAIM_WITHOUT_CREATE) và A2 (INTERNAL_LEAK) cho cả MODEL_SLOTS lẫn MODEL.
    """
    errors: List[str] = []
    txt = (answer or "").strip()
    if not txt:
        return errors

    # A1: Chặn câu khẳng định đã lập phiếu khi phiên chưa tạo phiếu thành công
    if not has_created_pr:
        norm = _strip_accents_lower(txt)
        if (
            _PR_CLAIM_DIRECT_RE.search(norm)
            or _PR_CLAIM_PASSIVE_RE.search(norm)
            or (not allow_pr_codes and _PR_CODE_RE.search(txt))
        ):
            errors.append(
                "PR_CLAIM_WITHOUT_CREATE: Phiên này CHƯA lập phiếu. Không được nói đã lập/tạo phiếu."
            )

    # A2: Chặn lộ tên công cụ nội bộ hoặc đánh số "Bước N:" ở đầu dòng
    tool_names = _registered_tool_names()
    tool_pat = re.compile(r"\b(?:" + "|".join(re.escape(n) for n in tool_names) + r")\b")
    leaked_tool = tool_pat.search(txt)
    leaked_step = _STEP_HEADING_RE.search(txt)
    if leaked_tool or leaked_step:
        errors.append(
            "INTERNAL_LEAK: Không nhắc tên công cụ nội bộ hay đánh số 'Bước N' trong câu trả lời cho người dùng."
        )

    return errors


def _fmt_int(val: Any) -> str:
    return format_vn_number(val, 0) or "0"


def _fmt_1d(val: Any) -> str:
    return format_vn_number(val, 1) or "0,0"


def _fmt_2d(val: Any) -> str:
    return format_vn_number(val, 2) or "0,00"


def format_sufficient_stock_reason(rk: Optional[Dict[str, Any]]) -> Optional[str]:
    """Định dạng gọn mệnh đề lý do không cần đặt thêm hàng khi recommended_qty = 0 (P0 / C2 / RAG2 0.1 / Fix 2B S3)."""
    if (
        not isinstance(rk, dict)
        or str(rk.get("risk_type") or "").upper() == "EXCESS"
        or rk.get("recommended_qty") is None
        or int(rk["recommended_qty"]) != 0
        or rk.get("net_inventory") is None
    ):
        return None
    net_val = float(rk["net_inventory"])
    net_txt = _fmt_int(net_val)
    on_ord = int(rk.get("on_order") or 0)
    on_ord_part = f" (gồm {_fmt_int(on_ord)} đv đang về)" if on_ord > 0 else ""

    out_raw = rk.get("order_up_to")
    if out_raw is not None and net_val >= float(out_raw):
        out_txt = _fmt_1d(out_raw)
        ly_do_val = f"tổng tồn {net_txt} đv{on_ord_part} đã đủ so với mức cần có {out_txt} đv"
        if rk.get("days_of_cover") is not None and (
            rk.get("qty_note") or (on_ord > 0 and str(rk.get("risk_level") or "").upper() in ("HIGH", "MEDIUM"))
        ):
            cov_txt = _fmt_1d(rk["days_of_cover"])
            ly_do_val += f"; tồn tại kho chỉ đủ {cov_txt} ngày nên cần theo dõi ngày hàng về"
        return ly_do_val

    rop_raw = rk.get("reorder_point")
    if rop_raw is not None:
        warn_mult = float(get_setting("alerts.warning_rop_multiplier"))
        safe_thresh = round(warn_mult * float(rop_raw), 1)
        if net_val > warn_mult * float(rop_raw):
            y_txt = _fmt_1d(safe_thresh)
            mult_txt = _fmt_1d(warn_mult)
            return f"tổng tồn {net_txt} đv{on_ord_part} vẫn trên ngưỡng cảnh báo ({mult_txt} × ROP = {y_txt} đv)"
    if out_raw is None:
        return None
    return f"tổng tồn {net_txt} đv{on_ord_part} hiện ở mức an toàn"


def build_viewer_pr_fallback(rk: Optional[Dict[str, Any]] = None) -> str:
    """Mẫu server cho tài khoản VIEWER xin lập phiếu: từ chối đúng 1 lần + thông tin tham khảo (Fix 2B S1)."""
    if isinstance(rk, dict) and rk.get("sku_code") and rk.get("store_code"):
        sku = str(rk["sku_code"])
        store = str(rk["store_code"])
        oh_txt = _fmt_int(rk.get("on_hand", 0))
        days_val = rk.get("days_of_cover") if rk.get("days_of_cover") is not None else rk.get("days_of_supply")
        days_part = f", đủ bán {_fmt_1d(days_val)} ngày" if days_val is not None else ""
        risk_vi = _RISK_VI.get(str(rk.get("risk_level") or "").upper(), str(rk.get("risk_level") or ""))
        risk_part = f", rủi ro {risk_vi}" if risk_vi else ""
        return (
            f"Tài khoản Quan sát chỉ được xem, không lập phiếu. "
            f"Thông tin tham khảo: {sku} tại {store} còn {oh_txt} đv{days_part}{risk_part}. "
            f"Tài khoản Mua hàng hoặc Quản lý có thể lập phiếu đề xuất."
        )
    return "Tài khoản Quan sát chỉ được xem, không lập phiếu. Tài khoản Mua hàng hoặc Quản lý có thể lập phiếu đề xuất."


def build_store_stock_risk_answer(
    risk_result: Dict[str, Any],
    bulk_pr_requested: bool = False,
) -> str:
    """4G (G2.3–G2.4): Mẫu trả lời phía máy chủ (SERVER_TEMPLATE) cho danh sách rủi ro tồn kho theo cửa hàng."""
    date_vn = fmt_date(risk_result.get("business_date")) if risk_result.get("business_date") else ""
    date_prefix = f"Tại ngày nghiệp vụ {date_vn}, " if date_vn else ""

    loc = risk_result.get("location")
    loc_txt = f"tại {loc}" if loc else "trên tất cả cửa hàng"

    atype = str(risk_result.get("alert_type") or "").upper()
    type_txt = "thiếu hàng" if atype == "SHORTAGE" else ("dư hàng" if atype == "EXCESS" else "tồn kho")

    rlevel = str(risk_result.get("risk_level") or "").upper()
    level_vi = _RISK_VI.get(rlevel)
    level_part = f" mức {level_vi}" if level_vi else ""

    items = risk_result.get("items") or []
    total = int(risk_result.get("total") if risk_result.get("total") is not None else len(items))

    if total == 0:
        msg = f"{date_prefix}không có mặt hàng nào đang có cảnh báo {type_txt}{level_part} {loc_txt}."
        if bulk_pr_requested:
            msg += " Chưa cần lập phiếu đề xuất mua hàng."
        return msg

    lines: List[str] = [
        f"{date_prefix}có {total} mặt hàng đang có cảnh báo {type_txt}{level_part} {loc_txt}:"
    ]
    for it in items[:10]:
        sku = str(it.get("sku_code") or "")
        store = str(it.get("store_code") or "")
        it_type = str(it.get("alert_type") or "").upper()
        it_lvl = _RISK_VI.get(str(it.get("risk_level") or "").upper(), str(it.get("risk_level") or ""))
        net_val = it.get("net_inventory")
        net_txt = _fmt_int(net_val) if net_val is not None else "—"
        rop_val = it.get("reorder_point")
        rop_txt = _fmt_1d(rop_val) if rop_val is not None else "—"
        days_disp = it.get("days_display")
        if not days_disp:
            if it_type == "EXCESS":
                days_disp = it.get("days_of_supply_display") or (
                    _fmt_1d(it["days_of_supply"]) if it.get("days_of_supply") is not None else "∞"
                )
            else:
                days_disp = _fmt_1d(it["days_of_cover"]) if it.get("days_of_cover") is not None else "—"
        days_part = f"đủ bán {days_disp}" if str(days_disp) == "∞" else f"đủ bán {days_disp} ngày"
        kind_tag = "" if atype else ("thiếu hàng " if it_type == "SHORTAGE" else "dư hàng ")
        lines.append(
            f"- {sku} ({store}) — {kind_tag}mức {it_lvl}: tổng tồn {net_txt} đv, ROP {rop_txt} đv, {days_part}."
        )

    remaining = max(0, total - 10)
    if remaining > 0:
        lines.append(f"và {remaining} mặt hàng khác, xem Sổ cái tồn kho.")

    if bulk_pr_requested:
        lines.append(
            "Hệ thống không hỗ trợ lập phiếu hàng loạt cho nhiều mặt hàng cùng lúc. "
            "Vui lòng chọn một mã SKU cụ thể (kèm cửa hàng) để lập phiếu đề xuất."
        )
    return "\n".join(lines)


def format_excess_reason(rk: Optional[Dict[str, Any]]) -> Optional[str]:
    """Ghép lý do dư hàng gọn, viết thường đầu câu, không dấu chấm cuối (Fix 14B P2)."""
    if not isinstance(rk, dict) or str(rk.get("risk_type") or "").upper() != "EXCESS":
        return None
    if rk.get("net_inventory") is None:
        return None
    net_txt = _fmt_int(rk["net_inventory"])
    on_ord = int(rk.get("on_order") or 0)
    on_ord_part = f" (gồm {_fmt_int(on_ord)} đv đang về)" if on_ord > 0 else ""
    if rk.get("days_of_supply") is None:
        return f"tổng tồn {net_txt} đv{on_ord_part}, không có nhu cầu dự báo trong 28 ngày"
    dos_v = float(rk["days_of_supply"])
    dos_s = _fmt_int(dos_v) if dos_v.is_integer() else _fmt_1d(dos_v)
    is_high = str(rk.get("risk_level") or "").upper() == "HIGH"
    thresh = int(
        get_setting("alerts.excess_high_days") if is_high else get_setting("alerts.excess_medium_days")
    )
    out_txt = _fmt_1d(rk.get("order_up_to") if rk.get("order_up_to") is not None else 0.0)
    return (
        f"tổng tồn {net_txt} đv{on_ord_part} đủ bán {dos_s} ngày, "
        f"vượt ngưỡng {thresh} ngày và vượt mức cần có {out_txt} đv"
    )


def compute_supplier_compare(
    latest_ev: Optional[Dict[str, Any]],
    latest_rk: Optional[Dict[str, Any]] = None,
    forecasts_by_h: Optional[Dict[int, Dict[str, Any]]] = None,
    stockout_date: Optional[str] = None,
) -> Tuple[Dict[str, Dict[str, str]], Dict[str, Any]]:
    """Dựng các ô so_sanh.* từ kết quả evaluate_supplier_options + daily_forecasts (Fix 14C E2)."""
    c_slots: Dict[str, Dict[str, str]] = {}
    meta: Dict[str, Any] = {}
    if not isinstance(latest_ev, dict) or not isinstance(latest_ev.get("options"), dict):
        return c_slots, meta

    opts = {
        k: v
        for k, v in latest_ev["options"].items()
        if isinstance(v, dict) and str(v.get("compliance_status") or "").upper() != "BLOCKED"
    }
    fastest = opts.get("FASTEST")
    cheapest = opts.get("CHEAPEST")
    if not isinstance(fastest, dict) or not isinstance(cheapest, dict):
        return c_slots, meta

    so_date = (
        stockout_date
        or (latest_rk.get("projected_stockout_date") if isinstance(latest_rk, dict) else None)
        or latest_ev.get("projected_stockout_date")
        or latest_ev.get("stockout_date_estimate")
    )
    so_d = _parse_date_value(so_date)
    if so_d is not None:
        so_txt = fmt_date(so_d)
        c_slots["so_sanh.het_hang"] = {
            "value": f"dự kiến hết hàng {so_txt}",
            "desc": "ngày dự kiến hết hàng theo tồn tại kho",
        }
        meta["stockout_date_vn"] = so_txt
        meta["stockout_date"] = so_d

    f_name = str(fastest.get("supplier_name") or fastest.get("supplier_code") or "").strip()
    c_name = str(cheapest.get("supplier_name") or cheapest.get("supplier_code") or "").strip()
    f_d = _parse_date_value(fastest.get("expected_delivery_date") or fastest.get("delivery_date"))
    c_d = _parse_date_value(cheapest.get("expected_delivery_date") or cheapest.get("delivery_date"))
    f_date_vn = fmt_date(f_d) if f_d else ""
    c_date_vn = fmt_date(c_d) if c_d else ""

    same_sup = (
        (fastest.get("supplier_id") is not None and fastest.get("supplier_id") == cheapest.get("supplier_id"))
        or (bool(f_name) and f_name == c_name)
    )
    meta.update({
        "same_supplier": same_sup,
        "fastest_name": f_name,
        "cheapest_name": c_name,
        "fastest_date_vn": f_date_vn,
        "cheapest_date_vn": c_date_vn,
        "fastest_date": f_d,
        "cheapest_date": c_d,
    })

    if same_sup:
        deliv_tail = f", về {f_date_vn}" if f_date_vn else ""
        c_slots["so_sanh.ngay_ve"] = {
            "value": f"{f_name} vừa nhanh nhất vừa có đơn giá thấp nhất (cùng một nhà cung cấp){deliv_tail}",
            "desc": "so sánh ngày về giữa phương án nhanh nhất và phương án đơn giá thấp nhất",
        }
        c_slots["so_sanh.chenh_ngay"] = {
            "value": "cùng một nhà cung cấp (không chênh ngày về)",
            "desc": "chênh lệch số ngày về giữa nhanh nhất và rẻ nhất",
        }
        c_slots["so_sanh.thieu_tranh_duoc"] = {
            "value": "cùng một nhà cung cấp (không có chênh lệch ngày giao)",
            "desc": "nhu cầu dự báo trong khoảng chênh lệch ngày giao",
        }
        c_slots["so_sanh.chenh_tien"] = {
            "value": "cùng một nhà cung cấp (không chênh tổng tiền)",
            "desc": "chênh lệch tổng tiền giữa nhanh nhất và rẻ nhất",
        }
        return c_slots, meta

    if f_name and c_name and f_date_vn and c_date_vn:
        c_slots["so_sanh.ngay_ve"] = {
            "value": f"{f_name} về {f_date_vn}; {c_name}, đơn giá thấp nhất, về {c_date_vn}",
            "desc": "so sánh ngày về giữa phương án nhanh nhất và phương án đơn giá thấp nhất",
        }

    diff_days: Optional[int] = None
    if f_d is not None and c_d is not None:
        diff_days = (c_d - f_d).days
    elif fastest.get("lead_time_days") is not None and cheapest.get("lead_time_days") is not None:
        diff_days = int(cheapest["lead_time_days"]) - int(fastest["lead_time_days"])

    if diff_days is not None:
        meta["diff_days"] = diff_days
        if diff_days > 0:
            c_slots["so_sanh.chenh_ngay"] = {
                "value": f"về sớm hơn {diff_days} ngày",
                "desc": "cụm so sánh tốc độ giao (dạng 'về sớm hơn X ngày', đã có chữ 'ngày', KHÔNG viết thêm 'ngày' sau ô)",
            }
        elif diff_days == 0:
            c_slots["so_sanh.chenh_ngay"] = {
                "value": "giao cùng ngày",
                "desc": "cụm so sánh tốc độ giao (đã có chữ 'ngày', KHÔNG viết thêm 'ngày' sau ô)",
            }
        else:
            c_slots["so_sanh.chenh_ngay"] = {
                "value": f"về trễ hơn {abs(diff_days)} ngày",
                "desc": "cụm so sánh tốc độ giao (dạng 'về trễ hơn X ngày', đã có chữ 'ngày', KHÔNG viết thêm 'ngày' sau ô)",
            }

    # Tổng mean dự báo trong khoảng [f_d, c_d) từ daily_forecasts (lần chạy #16)
    if diff_days is not None and diff_days > 0:
        avoided_sum: Optional[float] = None
        if f_d is not None and c_d is not None and isinstance(forecasts_by_h, dict) and forecasts_by_h:
            for h_key in sorted(forecasts_by_h.keys(), reverse=True):
                daily = forecasts_by_h[h_key].get("daily_forecasts")
                if not isinstance(daily, list) or not daily:
                    continue
                vals = []
                for item in daily:
                    d_item = _parse_date_value(item.get("forecast_date"))
                    if d_item is not None and f_d <= d_item < c_d:
                        mv = item.get("mean") if item.get("mean") is not None else item.get("p50")
                        if mv is not None:
                            vals.append(float(mv))
                if len(vals) == diff_days:
                    avoided_sum = sum(vals)
                    break
        if avoided_sum is None and isinstance(latest_rk, dict) and latest_rk.get("avg_daily_demand_28d") is not None:
            avoided_sum = float(latest_rk["avg_daily_demand_28d"]) * diff_days
        if avoided_sum is not None:
            avoided_int = int(round(avoided_sum))
            meta["avoided_units"] = avoided_int
            c_slots["so_sanh.thieu_tranh_duoc"] = {
                "value": f"khoảng {_fmt_int(avoided_int)} đv nhu cầu trong {diff_days} ngày chênh lệch",
                "desc": "lượng nhu cầu dự báo trung bình trong khoảng chênh lệch ngày về",
            }

    if fastest.get("total_value") is not None and cheapest.get("total_value") is not None:
        f_tv = float(fastest["total_value"])
        c_tv = float(cheapest["total_value"])
        cur = str(fastest.get("currency") or cheapest.get("currency") or "USD").strip()
        diff_tv = round(f_tv - c_tv, 2)
        meta["cost_diff"] = diff_tv
        f_tv_s = _fmt_2d(f_tv)
        c_tv_s = _fmt_2d(c_tv)
        if diff_tv > 0:
            val_ct = f"tổng tiền cao hơn {fmt_money(diff_tv, cur)} ({f_tv_s} so với {c_tv_s} {cur})"
        elif diff_tv < 0:
            val_ct = f"tổng tiền thấp hơn {fmt_money(abs(diff_tv), cur)} ({f_tv_s} so với {c_tv_s} {cur})"
        else:
            val_ct = f"tổng tiền bằng nhau ({f_tv_s} {cur})"
        c_slots["so_sanh.chenh_tien"] = {
            "value": val_ct,
            "desc": "chênh lệch tổng tiền giữa phương án nhanh nhất và phương án đơn giá thấp nhất",
        }

    return c_slots, meta


def _fmt_pct_clean(val: Any) -> str:
    f = float(val or 0)
    if f.is_integer():
        return str(int(f))
    return format_vn_number(f, 1) or str(f).replace(".", ",")


def _format_blocked_option_reason(sup: Dict[str, Any]) -> str:
    sname = str(sup.get("supplier_name") or sup.get("supplier_code") or "").strip()
    checks = sup.get("compliance_checks") or []
    hard_parts: List[str] = []
    for chk in checks:
        if not isinstance(chk, dict) or chk.get("severity") != "HARD":
            continue
        code = str(chk.get("code") or "")
        msg = str(chk.get("message_vi") or "").strip().rstrip(".")
        cno = str(chk.get("contract_no") or "").strip()
        clno = str(chk.get("clause_no") or "").strip()
        if code == "PRICE_ABOVE_CEILING":
            src = ", ".join(p for p in (clno, cno) if p)
            hard_parts.append(f"{msg} ({src})" if src else msg)
        elif msg:
            hard_parts.append(msg)
    detail = "; ".join(hard_parts) if hard_parts else "vi phạm điều khoản hợp đồng"
    return f"{sname} bị loại vì {detail}" if sname else f"bị loại vì {detail}"


def _format_soft_warning_reason(rec_opt: Dict[str, Any]) -> Optional[str]:
    checks = rec_opt.get("compliance_checks") or []
    parts: List[str] = []
    for chk in checks:
        if not isinstance(chk, dict) or chk.get("severity") != "SOFT":
            continue
        code = str(chk.get("code") or "")
        cno = str(chk.get("contract_no") or "").strip()
        clno = str(chk.get("clause_no") or "").strip()
        src = ", ".join(p for p in (f"khoản {clno}" if clno and not clno.lower().startswith(("khoản", "phụ lục")) else clno, cno) if p)
        if code == "LEAD_TIME_MISMATCH":
            c_v = int(round(float(chk.get("contract_value") or 0)))
            a_v = int(round(float(chk.get("actual_value") or 0)))
            used_v = int(rec_opt.get("lead_time_used") or rec_opt.get("lead_time_days") or max(c_v, a_v))
            src_part = f" ({src})" if src else ""
            parts.append(
                f"thời gian giao theo hợp đồng là {c_v} ngày{src_part} nhưng dữ liệu NCC ghi {a_v} ngày; "
                f"ngày về tính theo {used_v} ngày"
            )
        elif code == "MOQ_MISMATCH":
            c_v = int(round(float(chk.get("contract_value") or 0)))
            a_v = int(round(float(chk.get("actual_value") or 0)))
            used_v = int(rec_opt.get("moq_used") or max(c_v, a_v))
            src_part = f" ({src})" if src else ""
            parts.append(
                f"MOQ theo hợp đồng là {c_v} đv{src_part} nhưng dữ liệu NCC ghi {a_v} đv; "
                f"số lượng tính theo tối thiểu {used_v} đv"
            )
        else:
            msg = str(chk.get("message_vi") or "").strip().rstrip(".")
            if msg:
                parts.append(f"{msg} ({src})" if src and cno not in msg else msg)
    return "; ".join(parts) if parts else None


def _format_unchecked_reason(rec_opt: Dict[str, Any]) -> Optional[str]:
    checks = rec_opt.get("compliance_checks") or []
    price_unconfirmed = next(
        (
            c
            for c in checks
            if isinstance(c, dict)
            and c.get("code") == "TERMS_UNCONFIRMED"
            and "giá trần" in str(c.get("message_vi") or "").lower()
        ),
        None,
    )
    if price_unconfirmed is not None:
        cno = str(price_unconfirmed.get("contract_no") or rec_opt.get("contract_no") or "").strip()
        if cno:
            return f"giá trần chưa kiểm tra được vì điều khoản của {cno} chưa được xác nhận"
        return "giá trần chưa kiểm tra được vì điều khoản hợp đồng chưa được xác nhận"
    return None


def format_option_unit_price(
    opt: Dict[str, Any],
    currency: Optional[str] = None,
) -> str:
    """
    FIX 3B2 (S3.1): Một hàm định dạng đơn giá thống nhất cho mọi nơi (ô pa_*.don_gia, mẫu P4/K6, mẫu PR):
    - Không chiết khấu: "2,22 USD"
    - Nguồn CONTRACT: "2,22 USD (chiết khấu 3% theo khoản 2.3: 2,15 USD)"
    - Nguồn QUOTE_BREAK: "1,95 USD (giá theo bậc số lượng trong báo giá: 1,89 USD)"
    Luôn hiển thị giá gốc trước, không thay bằng giá sau chiết khấu.
    """
    cur = str(currency or opt.get("currency") or "USD").strip()
    net_raw = opt.get("net_unit_price")
    if net_raw is None:
        net_raw = opt.get("applicable_unit_price")
    if net_raw is None:
        net_raw = opt.get("unit_price")
    base_raw = opt.get("base_unit_price")
    if base_raw is None:
        base_raw = net_raw
    if base_raw is None:
        return ""

    base_f = float(base_raw)
    net_f = float(net_raw) if net_raw is not None else base_f
    disc_src = str(opt.get("discount_source") or "NONE").upper()
    disc_pct = float(opt.get("discount_pct") or 0)
    disc_clause = str(opt.get("discount_clause") or "").strip()

    if disc_src == "CONTRACT" and disc_pct > 0 and round(base_f, 2) != round(net_f, 2):
        m_cl = re.match(r"^(khoản\s+\d+(?:\.\d+)*)", disc_clause, re.IGNORECASE)
        clause_short = m_cl.group(1) if m_cl else disc_clause
        theo_part = f" theo {clause_short}" if clause_short else ""
        return f"{fmt_money(base_f, cur)} (chiết khấu {_fmt_pct_clean(disc_pct)}%{theo_part}: {fmt_money(net_f, cur)})"

    if disc_src == "QUOTE_BREAK" and round(base_f, 2) != round(net_f, 2):
        return f"{fmt_money(base_f, cur)} (giá theo bậc số lượng trong báo giá: {fmt_money(net_f, cur)})"

    return fmt_money(base_f, cur)


def _add_option_slots(
    slots: Dict[str, Dict[str, str]],
    opt_sids: Dict[str, int],
    prefix: str,
    label: str,
    opt: Dict[str, Any],
) -> None:
    cur = str(opt.get("currency") or "USD").strip()
    lt = int(opt.get("lead_time_days") or 0)
    qty = int(opt.get("qty") or 0)
    sname = str(opt.get("supplier_name") or opt.get("supplier_code") or "").strip()
    if opt.get("supplier_id") is not None:
        opt_sids[prefix] = int(opt["supplier_id"])

    if sname:
        slots[f"{prefix}.ten"] = {
            "value": sname,
            "desc": f"tên NCC của {label}",
        }
    if opt.get("unit_price") is not None or opt.get("base_unit_price") is not None:
        don_gia_val = format_option_unit_price(opt, cur)
        slots[f"{prefix}.don_gia"] = {
            "value": don_gia_val,
            "desc": f"đơn giá của {label}",
        }
    if prefix == "pa_khuyen_nghi":
        disc_src = str(opt.get("discount_source") or "").upper()
        disc_pct = float(opt.get("discount_pct") or 0)
        disc_clause = str(opt.get("discount_clause") or "").strip()
        if disc_src == "CONTRACT" and disc_pct > 0:
            chiet_khau_val = (
                f"chiết khấu {_fmt_pct_clean(disc_pct)}% theo {disc_clause}"
                if disc_clause
                else f"chiết khấu {_fmt_pct_clean(disc_pct)}% theo hợp đồng"
            )
            slots["pa_khuyen_nghi.chiet_khau"] = {
                "value": chiet_khau_val,
                "desc": "nguồn chiết khấu đang áp cho phương án khuyến nghị",
            }
        elif disc_src == "QUOTE_BREAK" and disc_pct > 0:
            slots["pa_khuyen_nghi.chiet_khau"] = {
                "value": "giảm theo bậc giá trong báo giá",
                "desc": "nguồn chiết khấu đang áp cho phương án khuyến nghị",
            }
    slots[f"{prefix}.thoi_gian_giao"] = {
        "value": f"{lt} ngày",
        "desc": f"thời gian giao của {label}",
    }
    if opt.get("qty") is not None:
        slots[f"{prefix}.so_luong"] = {
            "value": f"{_fmt_int(qty)} đv",
            "desc": f"số lượng đặt của {label}",
        }
    if opt.get("total_value") is not None:
        slots[f"{prefix}.tong_tien"] = {
            "value": f"{fmt_money(opt['total_value'], cur)} ({_fmt_int(qty)} đv)",
            "desc": f"tổng tiền kèm số lượng của {label}",
        }
    if opt.get("expected_delivery_date"):
        slots[f"{prefix}.ngay_giao"] = {
            "value": fmt_date(opt["expected_delivery_date"]),
            "desc": f"ngày giao dự kiến của {label}",
        }
    if opt.get("score") is not None:
        slots[f"{prefix}.diem"] = {
            "value": f"{_fmt_2d(opt['score'])}/100",
            "desc": f"điểm tổng hợp của {label}",
        }


def build_answer_slots(
    tool_results_history: List[Tuple[str, Any]],
    created_pr_code: Optional[str] = None,
    pr_skipped_reason: Optional[str] = None,
    has_pr_intent: bool = False,
) -> Tuple[Dict[str, Dict[str, str]], Dict[str, int]]:
    """
    Dựng danh mục ô từ kết quả công cụ thật của phiên (A4.1).
    Trả về (slots, option_supplier_ids). Ô không có dữ liệu không đưa vào danh mục.
    """
    slots: Dict[str, Dict[str, str]] = {}
    opt_sids: Dict[str, int] = {}

    latest_rk: Optional[Dict[str, Any]] = None
    latest_ev: Optional[Dict[str, Any]] = None
    latest_pr: Optional[Dict[str, Any]] = None
    forecasts_by_h: Dict[int, Dict[str, Any]] = {}

    for t_name, res in tool_results_history:
        if not isinstance(res, dict):
            continue
        if t_name == "get_stock_risk" and "error" not in res:
            latest_rk = res
        elif t_name == "get_forecasts_summary" and "error" not in res:
            prods = res.get("products")
            if isinstance(prods, list) and prods and isinstance(prods[0], dict):
                p0 = prods[0]
                h = int(p0.get("horizon_days") or 0)
                if h > 0:
                    forecasts_by_h[h] = p0
        elif t_name == "evaluate_supplier_options" and "error" not in res:
            latest_ev = res
        elif t_name == "create_purchase_request":
            latest_pr = res

    # 1. Dự báo theo kỳ h
    for h, prod in sorted(forecasts_by_h.items()):
        p_start = prod.get("period_start")
        p_end = prod.get("period_end")
        ky_txt = fmt_date_range(p_start, p_end) if p_start and p_end else ""
        if ky_txt:
            slots[f"du_bao_{h}.ky"] = {
                "value": ky_txt,
                "desc": f"khoảng ngày dự báo {h} ngày",
            }
        basis = prod.get("basis")
        if basis == "MEAN" and prod.get("total_mean") is not None:
            tb_num = _fmt_1d(prod["total_mean"])
            ky_part = f", {ky_txt}" if ky_txt else ""
            slots[f"du_bao_{h}.tb"] = {
                "value": f"{tb_num} đv ({h} ngày{ky_part})",
                "desc": f"dự báo trung bình cho kỳ {h} ngày (tự kèm số ngày và khoảng ngày)",
            }
            if prod.get("total_low") is not None and prod.get("total_high") is not None:
                lo_num = _fmt_1d(prod["total_low"])
                hi_num = _fmt_1d(prod["total_high"])
                is_cal = prod.get("interval_calibrated", True)
                interval_lbl = f"khoảng 80%, {h} ngày" if is_cal else f"khoảng P10–P90 chưa hiệu chỉnh, {h} ngày"
                slots[f"du_bao_{h}.khoang"] = {
                    "value": f"{lo_num}–{hi_num} đv ({interval_lbl})",
                    "desc": f"khoảng dự báo thấp–cao cho kỳ {h} ngày",
                }
        elif prod.get("total_demand_p50") is not None:
            tb_num = _fmt_1d(prod["total_demand_p50"])
            ky_part = f", {ky_txt}" if ky_txt else ""
            slots[f"du_bao_{h}.tb"] = {
                "value": f"{tb_num} đv ({h} ngày{ky_part})",
                "desc": f"dự báo P50 cho kỳ {h} ngày",
            }
            if prod.get("total_demand_p10") is not None and prod.get("total_demand_p90") is not None:
                lo_num = _fmt_1d(prod["total_demand_p10"])
                hi_num = _fmt_1d(prod["total_demand_p90"])
                slots[f"du_bao_{h}.khoang"] = {
                    "value": f"{lo_num}–{hi_num} đv (khoảng P10–P90, {h} ngày)",
                    "desc": f"khoảng dự báo thấp–cao cho kỳ {h} ngày",
                }

    # S6.3 + 5A (A5): Ô du_bao.cach khi chuỗi không dùng LGBM chuẩn hoặc đang chậm dữ liệu (LAGGING)
    fc_method_note: Optional[str] = None
    for prod in forecasts_by_h.values():
        fm = str(prod.get("forecast_method") or "LGBM").upper()
        ds = str(prod.get("data_status") or "").upper()
        if (fm != "LGBM" or ds == "LAGGING") and prod.get("forecast_method_note"):
            fc_method_note = str(prod["forecast_method_note"]).strip()
            break
    if not fc_method_note and latest_rk:
        fm_rk = str(latest_rk.get("forecast_method") or "LGBM").upper()
        ds_rk = str(latest_rk.get("data_status") or "").upper()
        if (fm_rk != "LGBM" or ds_rk == "LAGGING") and latest_rk.get("forecast_method_note"):
            fc_method_note = str(latest_rk["forecast_method_note"]).strip()
    if fc_method_note:
        slots["du_bao.cach"] = {
            "value": fc_method_note,
            "desc": "cách dự báo của chuỗi mới/ít lịch sử hoặc ghi chú ngày dữ liệu khi trễ (đặt thành câu riêng ở cuối: 'Cách dự báo: {du_bao.cach}.', KHÔNG đặt trong ngoặc)",
        }

    # 2. Tồn kho & Rủi ro & Kế hoạch
    if latest_rk:
        if latest_rk.get("on_hand") is not None:
            slots["ton.tai_kho"] = {
                "value": f"{_fmt_int(latest_rk['on_hand'])} đv",
                "desc": "tồn kho hiện tại tại cửa hàng",
            }
        if latest_rk.get("on_order") is not None:
            slots["ton.dang_ve"] = {
                "value": f"{_fmt_int(latest_rk['on_order'])} đv",
                "desc": "số lượng hàng đang về",
            }
        if latest_rk.get("net_inventory") is not None:
            slots["ton.tong"] = {
                "value": f"{_fmt_int(latest_rk['net_inventory'])} đv (tại kho + đang về)",
                "desc": "tổng tồn kho gồm tại kho và đang về",
            }
        if latest_rk.get("days_of_cover") is not None:
            slots["ton.du_hang_ngay"] = {
                "value": f"{_fmt_1d(latest_rk['days_of_cover'])} ngày (chỉ tính tồn tại kho)",
                "desc": "số ngày đủ hàng (chỉ tính tồn tại kho, không tính hàng đang về)",
            }
        if latest_rk.get("days_of_supply") is not None:
            dos_v = float(latest_rk["days_of_supply"])
            dos_s = _fmt_int(dos_v) if dos_v.is_integer() else _fmt_1d(dos_v)
            on_ord_rk = int(latest_rk.get("on_order") or 0)
            dos_val = f"{dos_s} ngày (tính cả hàng đang về)" if on_ord_rk > 0 else f"{dos_s} ngày"
            slots["ton.du_ban_ngay"] = {
                "value": dos_val,
                "desc": (
                    "số ngày đủ bán tính cả hàng đang về (đã có sẵn chữ 'ngày', không viết thêm 'ngày')"
                    if on_ord_rk > 0
                    else "số ngày đủ bán (đã có sẵn chữ 'ngày', không viết thêm 'ngày')"
                ),
            }
        elif latest_rk.get("days_of_supply_display") == "∞":
            slots["ton.du_ban_ngay"] = {
                "value": "∞ (không có nhu cầu dự báo trong 28 ngày)",
                "desc": "số ngày đủ bán khi không có nhu cầu dự báo trong 28 ngày",
            }
        if latest_rk.get("risk_level"):
            r_vi = _RISK_VI.get(str(latest_rk["risk_level"]).upper(), str(latest_rk["risk_level"]))
            slots["rui_ro.muc"] = {
                "value": r_vi,
                "desc": "mức rủi ro tồn kho",
            }
        rt_up = str(latest_rk.get("risk_type") or "").upper()
        if rt_up in ("SHORTAGE", "EXCESS"):
            slots["rui_ro.loai"] = {
                "value": "thiếu hàng" if rt_up == "SHORTAGE" else "dư hàng",
                "desc": "loại rủi ro tồn kho (thiếu hàng hoặc dư hàng)",
            }
        if rt_up == "EXCESS":
            ly_do_du = format_excess_reason(latest_rk)
            if ly_do_du:
                slots["rui_ro.ly_do_du"] = {
                    "value": ly_do_du,
                    "desc": "lý do dư hàng gọn, viết thường đầu câu, không có dấu chấm cuối",
                }
        else:
            rr = latest_rk.get("risk_reason")
            if isinstance(rr, dict) and rr.get("text"):
                clean_reason = _RISK_LEVEL_PREFIX_RE.sub("", str(rr["text"])).strip()
                slots["rui_ro.ly_do"] = {
                    "value": clean_reason or str(rr["text"]),
                    "desc": "lý do xếp mức rủi ro (không lặp tên mức rủi ro ở đầu)",
                }
        if latest_rk.get("suggested_action"):
            slots["de_xuat.hanh_dong"] = {
                "value": str(latest_rk["suggested_action"]),
                "desc": "hành động gợi ý cho hàng dư",
            }
        if latest_rk.get("reorder_point") is not None:
            slots["rop"] = {
                "value": f"{_fmt_1d(latest_rk['reorder_point'])} đv",
                "desc": "điểm đặt hàng lại (ROP)",
            }
        pr_qty = latest_pr.get("qty") if (latest_pr and latest_pr.get("code")) else None
        rec_qty = pr_qty if pr_qty is not None else latest_rk.get("recommended_qty")
        if rec_qty is not None:
            slots["so_luong_de_xuat"] = {
                "value": f"{_fmt_int(rec_qty)} đv",
                "desc": "số lượng đề xuất đặt mua",
            }
        if latest_rk.get("order_up_to") is not None:
            slots["muc_dat_len_toi"] = {
                "value": f"{_fmt_1d(latest_rk['order_up_to'])} đv",
                "desc": "mức đặt lên tới (order-up-to)",
            }

    # 3. Phương án nhà cung cấp
    stockout_date = (
        (latest_rk.get("projected_stockout_date") if latest_rk else None)
        or (latest_ev.get("projected_stockout_date") if latest_ev else None)
        or (latest_ev.get("stockout_date_estimate") if latest_ev else None)
    )
    effective_ev = latest_ev
    if effective_ev is None and isinstance(latest_pr, dict) and (
        isinstance(latest_pr.get("options"), dict) or latest_pr.get("error") == "ALL_OPTIONS_BLOCKED"
    ):
        effective_ev = latest_pr
    if effective_ev and (isinstance(effective_ev.get("options"), dict) or effective_ev.get("error") == "ALL_OPTIONS_BLOCKED"):
        opts = effective_ev.get("options") if isinstance(effective_ev.get("options"), dict) else {}
        rec_key = str(effective_ev.get("recommended_option") or "").upper()
        if rec_key in opts and isinstance(opts[rec_key], dict):
            rec_opt_d = opts[rec_key]
            _add_option_slots(slots, opt_sids, "pa_khuyen_nghi", "phương án khuyến nghị", rec_opt_d)
            deliv_date = (
                rec_opt_d.get("expected_delivery_date")
                or rec_opt_d.get("delivery_date")
                or effective_ev.get("needed_by_date")
            )
            co_so_val = format_recommendation_basis(
                effective_ev.get("recommendation_basis"),
                stockout_date,
                deliv_date,
            )
            if co_so_val:
                slots["pa_khuyen_nghi.co_so"] = {
                    "value": co_so_val,
                    "desc": "lý do chọn phương án khuyến nghị",
                }
        for prefix, key, label in _OPT_SLOTS:
            if key in opts and isinstance(opts[key], dict):
                _add_option_slots(slots, opt_sids, prefix, label, opts[key])
        if opts:
            cmp_slots, _ = compute_supplier_compare(
                effective_ev,
                latest_rk=latest_rk,
                forecasts_by_h=forecasts_by_h,
                stockout_date=stockout_date,
            )
            slots.update(cmp_slots)

        # B1 (RAG 3B): Các ô kiểm tra hợp đồng (chỉ khi đã gọi evaluate_supplier_options hoặc create_purchase_request)
        all_sups = effective_ev.get("all_ranked_suppliers") or []
        blocked_sups = [
            s for s in all_sups
            if isinstance(s, dict) and str(s.get("compliance_status") or "").upper() == "BLOCKED"
        ]
        if blocked_sups:
            slots["hop_dong.loai_tru"] = {
                "value": "; ".join(_format_blocked_option_reason(b) for b in blocked_sups),
                "desc": "lý do loại các nhà cung cấp vi phạm hợp đồng (BLOCKED)",
            }
        if rec_key in opts and isinstance(opts[rec_key], dict):
            rec_opt_d = opts[rec_key]
            warn_val = _format_soft_warning_reason(rec_opt_d)
            if warn_val:
                slots["hop_dong.canh_bao"] = {
                    "value": warn_val,
                    "desc": "cảnh báo mềm hợp đồng của phương án khuyến nghị",
                }
            uncheck_val = _format_unchecked_reason(rec_opt_d)
            if uncheck_val:
                slots["hop_dong.chua_kiem"] = {
                    "value": uncheck_val,
                    "desc": "lưu ý điều khoản giá trần chưa được xác nhận",
                }
        elif effective_ev.get("no_valid_option_reason") or (
            isinstance(latest_pr, dict) and latest_pr.get("error") == "ALL_OPTIONS_BLOCKED"
        ):
            if blocked_sups:
                q8_parts = []
                for b in blocked_sups:
                    sname = str(b.get("supplier_name") or b.get("supplier_code") or "").strip()
                    hard_m = [
                        str(c.get("message_vi") or "").strip().rstrip(".")
                        for c in (b.get("compliance_checks") or [])
                        if isinstance(c, dict) and c.get("severity") == "HARD" and c.get("message_vi")
                    ]
                    q8_parts.append(f"{sname} {'; '.join(hard_m) if hard_m else 'vi phạm hợp đồng'}")
                q8_val = "không còn phương án hợp lệ: " + "; ".join(q8_parts)
            else:
                raw_nv = str(effective_ev.get("no_valid_option_reason") or (latest_pr or {}).get("no_valid_option_reason") or "").strip()
                q8_val = raw_nv[0].lower() + raw_nv[1:] if raw_nv else "không còn phương án hợp lệ theo hợp đồng"
            slots["khong_lap.ly_do_hop_dong"] = {
                "value": q8_val,
                "desc": "lý do không lập phiếu vì mọi phương án đều vi phạm hợp đồng (Q8)",
            }
    elif latest_rk and isinstance(latest_rk.get("recommended_option"), dict):
        # A5 / F2.2: Đăng ký đủ ô pa_khuyen_nghi.* từ get_stock_risk (không có .ma, .trang_thai khi chưa lập phiếu)
        rk_rec = dict(latest_rk["recommended_option"])
        if rk_rec.get("option_type") != "DEFAULT_FALLBACK":
            rk_qty = latest_rk.get("recommended_qty")
            if rk_qty is not None:
                rk_qty_int = int(rk_qty)
                rk_rec["qty"] = rk_qty_int
                if rk_qty_int == 0:
                    rk_rec["total_value"] = 0.0
                elif rk_rec.get("total_value") is None and rk_rec.get("unit_price") is not None:
                    rk_rec["total_value"] = round(rk_qty_int * float(rk_rec["unit_price"]), 2)
            _add_option_slots(slots, opt_sids, "pa_khuyen_nghi", "phương án khuyến nghị", rk_rec)
            deliv_date = rk_rec.get("expected_delivery_date") or rk_rec.get("delivery_date")
            co_so_val = format_recommendation_basis(
                rk_rec.get("recommendation_basis"),
                stockout_date,
                deliv_date,
            )
            if co_so_val:
                slots["pa_khuyen_nghi.co_so"] = {
                    "value": co_so_val,
                    "desc": "lý do chọn phương án khuyến nghị",
                }

    # 4. Phiếu đề xuất & lý do không cần đặt hàng (C2)
    pr_code = created_pr_code or (latest_pr.get("code") if latest_pr and latest_pr.get("code") else None)
    if pr_code:
        slots["phieu.ma"] = {
            "value": str(pr_code),
            "desc": "mã phiếu đề xuất đã lập",
        }
        slots["phieu.trang_thai"] = {
            "value": "Nháp",
            "desc": "trạng thái phiếu đề xuất",
        }
        slots["pa_khuyen_nghi.ma"] = {
            "value": str(pr_code),
            "desc": "mã phiếu đề xuất đã lập theo phương án khuyến nghị",
        }
        slots["pa_khuyen_nghi.trang_thai"] = {
            "value": "Nháp",
            "desc": "trạng thái phiếu đề xuất đã lập",
        }
    else:
        has_sufficient_stock_reason = False
        ly_do_val = format_sufficient_stock_reason(latest_rk)
        if ly_do_val:
            slots["de_xuat.ly_do"] = {
                "value": ly_do_val,
                "desc": "lý do không cần đặt thêm hàng (viết thường đầu câu, không có dấu chấm cuối)",
            }
            has_sufficient_stock_reason = bool(latest_rk and latest_rk.get("qty_note"))

        skip = pr_skipped_reason or (
            latest_pr.get("purchase_request_skipped_reason") if isinstance(latest_pr, dict) else None
        )
        # Chỉ đưa ô phieu.ly_do_khong_lap khi thực sự có yêu cầu lập phiếu/bị chặn và không bị trùng nguyên văn qty_note đã thay bằng de_xuat.ly_do
        if skip and not (has_sufficient_stock_reason and latest_rk and skip == latest_rk.get("qty_note")) and (
            has_pr_intent
            or (isinstance(latest_pr, dict) and latest_pr.get("error"))
            or (latest_rk and latest_rk.get("qty_note"))
        ):
            slots["phieu.ly_do_khong_lap"] = {
                "value": str(skip),
                "desc": "lý do hệ thống không lập phiếu",
            }

    # C2.2 & A3: Bỏ dấu '.' ';' ở cuối mọi ô, sau đó gắn trường unit
    for s_obj in slots.values():
        s_obj["value"] = str(s_obj.get("value", "")).strip().rstrip(".;").strip()
        s_obj["unit"] = _infer_slot_unit(s_obj["value"])

    return slots, opt_sids


def build_slot_prompt_instruction(
    slots: Dict[str, Dict[str, str]],
    is_viewer: bool = False,
    has_pr_intent: bool = False,
    created_pr_code: Optional[str] = None,
    user_prompt: str = "",
    sku_code: Optional[str] = None,
    store_code: Optional[str] = None,
    location_note: Optional[str] = None,
) -> Tuple[str, str]:
    """
    Tạo cặp (system_msg, user_msg) sạch cho lượt viết câu trả lời cuối (A4.2):
    CHỈ gửi danh mục ô (tên + mô tả ngắn, KHÔNG kèm giá trị) để mô hình không bị
    lẫn số thô từ kết quả công cụ.
    """
    catalog_lines = [f"- {{{k}}}: {v['desc']}" for k, v in slots.items()]
    extra_rules: List[str] = []
    if created_pr_code and "phieu.ma" in slots:
        extra_rules.append(
            "- Phiếu ĐÃ ĐƯỢC TẠO: BẮT BUỘC mở đầu phần đề xuất bằng 'Đã lập phiếu {phieu.ma} ở trạng thái {phieu.trang_thai} (chờ người quản lý phê duyệt)', "
            "kèm {pa_khuyen_nghi.thoi_gian_giao}. KHÔNG viết câu điều kiện hay tương lai như 'nếu thiếu hàng, sẽ lập phiếu' hay 'có thể lập phiếu'."
        )
    elif "de_xuat.ly_do" in slots and "phieu.ly_do_khong_lap" not in slots:
        qty_hint = " và {so_luong_de_xuat}" if "so_luong_de_xuat" in slots else ""
        extra_rules.append(
            f"- Khi không lập phiếu vì đủ hàng, dùng ô {{de_xuat.ly_do}}{qty_hint} (nêu rõ không cần đặt thêm); "
            "khi nhắc {ton.du_hang_ngay} chỉ gắn với tồn tại kho ({ton.tai_kho}), không gắn với tổng tồn ({ton.tong})."
        )
    elif "phieu.ly_do_khong_lap" in slots:
        extra_rules.append("- Bắt buộc nêu {phieu.ly_do_khong_lap} để giải thích lý do không lập phiếu.")
    if "de_xuat.hanh_dong" in slots:
        extra_rules.append(
            "- SKU đang ở trạng thái {rui_ro.loai}: BẮT BUỘC nêu rõ mã SKU, mức {rui_ro.muc}, lý do {rui_ro.ly_do_du} "
            "(đã gồm tổng tồn, hàng đang về và số ngày đủ bán — chỉ dùng {rui_ro.ly_do_du}, KHÔNG chèn thêm ô số ngày lặp lại) "
            "và hành động gợi ý {de_xuat.hanh_dong}. Không lập phiếu mua hàng."
        )
    if is_viewer and has_pr_intent:
        extra_rules.append(
            "- Lý do không lập phiếu CHỈ là quyền tài khoản — dùng ĐÚNG 1 LẦN ô {phieu.ly_do_khong_lap}, "
            "KHÔNG viết lặp lại câu từ chối bằng chữ và KHÔNG bịa lý do khác (như tồn kho đủ đáp ứng hay không đủ điều kiện). "
            "Chỉ nêu ngắn gọn thông tin tham khảo (tồn tại kho {ton.tai_kho}, đủ bán {ton.du_hang_ngay}, mức rủi ro {rui_ro.muc})."
        )
    has_three_opts = any(
        k.startswith(("pa_nhanh_nhat.", "pa_can_bang.", "pa_re_nhat.")) for k in slots
    )
    if has_three_opts:
        extra_rules.append(
            "- Dùng đúng tiền tố ô phương án (pa_nhanh_nhat.* cho nhanh nhất, pa_re_nhat.* cho rẻ nhất, "
            "pa_can_bang.* cho cân bằng, pa_khuyen_nghi.* cho khuyến nghị); không tráo nhãn."
        )
        if not has_pr_intent:
            basis_hint = " kèm lý do chọn {pa_khuyen_nghi.co_so}" if "pa_khuyen_nghi.co_so" in slots else ""
            extra_rules.append(
                "- Khi người dùng hỏi đánh giá/xếp hạng các phương án, hãy liệt kê đủ phương án nhanh nhất, "
                f"cân bằng, rẻ nhất (tên, thời gian giao, đơn giá, tổng tiền, ngày giao, điểm) và nêu rõ phương án khuyến nghị{basis_hint}."
            )
    p_low = (user_prompt or "").lower()
    is_why_prompt = any(k in p_low for k in ("vì sao", "tại sao", "giải thích", "thay vì", "nên chọn nhà cung cấp nào"))
    if is_why_prompt:
        if "so_sanh.ngay_ve" in slots:
            extra_rules.append(
                "- Câu hỏi bắt đầu bằng 'vì sao'/'tại sao'/'giải thích' thì phải đi thẳng vào câu trả lời (KHÔNG lặp lại câu hỏi ở dòng đầu), "
                "viết thành đoạn liền mạch có mỗi dòng/đoạn bắt đầu bằng chữ hoa, nêu mã SKU và ít nhất 2 lý do bằng số liệu "
                "(dùng đúng tên ô {so_sanh.het_hang}, {so_sanh.ngay_ve}, {so_sanh.chenh_ngay}, {so_sanh.thieu_tranh_duoc}, {so_sanh.chenh_tien}; "
                "không tự ghép đuôi .chenh_ngay vào pa_*), rồi kết luận bằng {pa_khuyen_nghi.ten} ({pa_khuyen_nghi.co_so})."
            )
        else:
            extra_rules.append(
                "- Câu hỏi bắt đầu bằng 'vì sao'/'tại sao'/'giải thích' thì đi thẳng vào câu trả lời (không lặp lại câu hỏi ở dòng đầu), nêu ít nhất 2 lý do bằng số liệu rồi mới kết luận."
            )
    if any(k.startswith("du_bao_") for k in slots):
        extra_rules.append(
            "- Nếu câu hỏi có nhắc mức thấp, mức cao, khoảng hoặc P90 thì BẮT BUỘC dùng cả ô du_bao_*.tb và du_bao_*.khoang."
        )
        if question_asks_forecast(user_prompt):
            extra_rules.append(
                "- Câu hỏi có yêu cầu dự báo nhu cầu: BẮT BUỘC mở đầu trực tiếp bằng ô {du_bao_7.tb} (hoặc {du_bao_28.tb}) để trả lời phần dự báo; KHÔNG thêm nhãn tiêu đề kiểu 'Dự báo tuần:' ở đầu câu."
            )
    if "du_bao.cach" in slots:
        extra_rules.append(
            "- Chuỗi này không dùng mô hình LightGBM chuẩn: khi nêu số dự báo BẮT BUỘC đặt ô {du_bao.cach} thành một câu riêng ở cuối câu trả lời theo mẫu 'Cách dự báo: {du_bao.cach}.' (KHÔNG đặt {du_bao.cach} trong dấu ngoặc đơn và không lặp từ liền nhau)."
        )
    if "khong_lap.ly_do_hop_dong" in slots:
        extra_rules.append(
            "- Mọi phương án đều bị chặn theo hợp đồng (Q8): BẮT BUỘC trả lời không lập phiếu kèm ô {khong_lap.ly_do_hop_dong}; "
            "KHÔNG khuyến nghị hay lập phiếu cho bất kỳ NCC nào."
        )
    if "hop_dong.loai_tru" in slots and "khong_lap.ly_do_hop_dong" not in slots:
        extra_rules.append(
            "- Có phương án bị loại theo hợp đồng (BLOCKED): BẮT BUỘC dùng ô {hop_dong.loai_tru} để nêu lý do loại; "
            "TUYỆT ĐỐI KHÔNG khuyến nghị hay gọi NCC bị loại là phương án giao nhanh nhất/được chọn."
        )
    if "hop_dong.canh_bao" in slots:
        cb_val_l = (slots["hop_dong.canh_bao"].get("value") or "").lower()
        if "moq theo hợp đồng" in cb_val_l:
            extra_rules.append(
                "- Phương án khuyến nghị phải áp dụng MOQ theo hợp đồng: BẮT BUỘC dùng ô {hop_dong.canh_bao} để giải thích số lượng tối thiểu."
            )
        else:
            extra_rules.append(
                "- Phương án khuyến nghị có cảnh báo hợp đồng mềm: dùng ô {hop_dong.canh_bao} khi nêu thời gian giao hoặc MOQ."
            )
    if "hop_dong.chua_kiem" in slots and not (is_viewer and has_pr_intent):
        extra_rules.append(
            "- Điều khoản giá trần chưa được xác nhận: BẮT BUỘC thêm câu 'Lưu ý: {hop_dong.chua_kiem}.' ở cuối câu trả lời."
        )

    examples_lines = [
        "- Dự báo nhu cầu cho FOODS_3_795 tại CA_1 là {du_bao_7.tb}, với khoảng thấp–cao {du_bao_7.khoang}.",
        "- Dự báo nhu cầu cho HOBBIES_1_030 tại CA_1 là {du_bao_28.tb}, với khoảng thấp–cao {du_bao_28.khoang}.",
    ]
    if "du_bao.cach" in slots:
        examples_lines.append(
            "- Dự báo nhu cầu cho HOBBIES_2_901 tại HCM_1 là {du_bao_7.tb}, với khoảng thấp–cao {du_bao_7.khoang}. Cách dự báo: {du_bao.cach}."
        )
    if created_pr_code and "phieu.ma" in slots:
        examples_lines.append(
            "- Dự báo cho FOODS_3_795 tại CA_1 là {du_bao_7.tb}. Tồn hiện tại {ton.tong}, rủi ro mức {rui_ro.muc}. "
            "Đã lập phiếu {phieu.ma} ở trạng thái {phieu.trang_thai} (chờ người quản lý phê duyệt) theo phương án khuyến nghị {pa_khuyen_nghi.ten}, "
            "giao trong {pa_khuyen_nghi.thoi_gian_giao}, đơn giá {pa_khuyen_nghi.don_gia}, tổng {pa_khuyen_nghi.tong_tien}, giao dự kiến {pa_khuyen_nghi.ngay_giao}."
        )
    elif is_why_prompt and "so_sanh.ngay_ve" in slots and not has_pr_intent:
        oh_part = " hiện còn {ton.tai_kho}," if "ton.tai_kho" in slots else ""
        examples_lines.append(
            f"- {{SKU}} tại {{cửa hàng}}{oh_part} {{so_sanh.het_hang}}. "
            f"{{so_sanh.ngay_ve}} ({{so_sanh.chenh_ngay}}), giúp tránh thiếu {{so_sanh.thieu_tranh_duoc}}, "
            f"đổi lại {{so_sanh.chenh_tien}}. Vì vậy hệ thống chọn {{pa_khuyen_nghi.ten}} ({{pa_khuyen_nghi.co_so}})."
        )
    elif is_viewer and has_pr_intent and "phieu.ly_do_khong_lap" in slots:
        examples_lines.append(
            "- {phieu.ly_do_khong_lap}. "
            "Thông tin tham khảo: FOODS_3_795 tại CA_1 còn {ton.tai_kho}, đủ bán {ton.du_hang_ngay}, rủi ro {rui_ro.muc}. "
            "Tài khoản Mua hàng hoặc Quản lý có thể lập phiếu đề xuất."
        )
    elif "de_xuat.ly_do" in slots:
        examples_lines.append(
            "- Dự báo nhu cầu là {du_bao_28.tb}, khoảng {du_bao_28.khoang}. "
            "Tồn tại kho {ton.tai_kho} (đủ {ton.du_hang_ngay}), rủi ro mức {rui_ro.muc}. "
            "Số lượng đề xuất là {so_luong_de_xuat}; không cần lập phiếu vì {de_xuat.ly_do}."
        )
    elif "de_xuat.hanh_dong" in slots:
        examples_lines.append(
            "- HOBBIES_1_329 tại CA_1 đang ở trạng thái {rui_ro.loai} mức {rui_ro.muc} do {rui_ro.ly_do_du}. "
            "Gợi ý: {de_xuat.hanh_dong}; không lập phiếu đề xuất mua hàng."
        )

    nhap_rule = " Khi nhắc trạng thái phiếu đề xuất, dùng 'trạng thái Nháp'." if "phieu.ma" in slots else ""
    sys_msg = (
        "Bạn viết câu trả lời cuối bằng tiếng Việt ngắn gọn, tự nhiên, đầy đủ câu (viết hoa chữ cái đầu, nêu mã SKU), CHỈ sử dụng các ô số liệu {ten_o} được cung cấp.\n"
        "QUY TẮC TUYỆT ĐỐI:\n"
        "1. Chỉ trả lời đúng điều người dùng hỏi; không kể thêm tồn kho, rủi ro hay phương án nếu người dùng không hỏi.\n"
        "2. Mọi con số (dự báo, khoảng, tồn kho, ROP, số lượng, đơn giá, tổng tiền, điểm, số ngày, ngày tháng) PHẢI viết bằng ô {ten_o}.\n"
        "3. KHÔNG tự viết chữ số số liệu ngoài ô {ten_o} (trừ mã SKU, mã cửa hàng, mã phiếu và con số có sẵn trong câu hỏi).\n"
        "4. KHÔNG đánh số thứ tự bằng chữ số (không viết 1., 2., 3. — chỉ dùng gạch đầu dòng '-'). Giá trị trong ô đã có đơn vị, không viết thêm đơn vị sau ô (không viết VND hay kg).\n"
        f"5. KHÔNG bọc ô trong dấu ngoặc kép hay backtick. KHÔNG nhắc tên công cụ nội bộ hay 'Bước N'. KHÔNG được nói 'đã lập phiếu' nếu danh mục ô không có {{phieu.ma}}.{nhap_rule} Khi không lập phiếu vì đủ hàng, dùng ô {{de_xuat.ly_do}}.\n\n"
        "VÍ DỤ HỢP LỆ:\n"
        + "\n".join(examples_lines)
    )

    ctx_parts = []
    if sku_code:
        ctx_parts.append(f"SKU: {sku_code}")
    if store_code:
        ctx_parts.append(f"Cửa hàng: {store_code}")
    if location_note:
        ctx_parts.append(location_note)
    ctx_line = ("Ngữ cảnh: " + " | ".join(ctx_parts) + "\n") if ctx_parts else ""
    extra_block = ("\nYêu cầu thêm:\n" + "\n".join(extra_rules)) if extra_rules else ""

    user_msg = (
        f"Câu hỏi của người dùng: {user_prompt}\n"
        f"{ctx_line}"
        "Danh mục ô có sẵn trong phiên này (chỉ dùng các ô dưới đây):\n"
        + "\n".join(catalog_lines)
        + extra_block
        + "\n\nHãy viết câu trả lời cuối (tuyệt đối không có chữ số nào ngoài ô và mã SKU/cửa hàng):"
    )
    return sys_msg, user_msg


def _norm_num_token(tok: str) -> str:
    """Chuẩn hóa chuỗi số (vi-VN / en-US) về dạng so sánh chuẩn giống K2."""
    s = tok.strip()
    if not s:
        return ""
    try:
        if re.match(r"^\d{1,3}(?:\.\d{3})+(?:,\d+)?$", s):
            v = float(s.replace(".", "").replace(",", "."))
        elif re.match(r"^\d+,\d+$", s):
            v = float(s.replace(",", "."))
        elif re.match(r"^\d{1,3}(?:,\d{3})+(?:\.\d+)?$", s):
            v = float(s.replace(",", ""))
        else:
            v = float(s)
        return str(int(v)) if v.is_integer() else f"{v:g}"
    except ValueError:
        return s


def _extract_digits_outside_slots(raw_answer: str) -> List[str]:
    without_slots = _SLOT_RE.sub(" ", raw_answer)
    cleaned = without_slots
    for pat in _ALLOWED_ID_RES:
        cleaned = pat.sub(" ", cleaned)
    return re.findall(r"\d+(?:[.,]\d+)*", cleaned)


def _extract_prompt_number_keys(user_prompt: Optional[str]) -> set[str]:
    if not user_prompt:
        return set()
    cleaned = user_prompt
    for pat in _PROMPT_ID_RES:
        cleaned = pat.sub(" ", cleaned)
    return {_norm_num_token(tok) for tok in re.findall(r"\d+(?:[.,]\d+)*", cleaned) if _norm_num_token(tok)}


def _parse_slot_score(val: Optional[str]) -> Optional[float]:
    if not val:
        return None
    m = re.match(r"^\s*(\d+(?:[.,]\d+)?)", str(val))
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", "."))
    except ValueError:
        return None


_PROMPT_SKU_NORM_RE = re.compile(r"\b(FOODS|HOBBIES|HOUSEHOLD)[\s_-]+(\d+)[\s_-]+(\d+)\b", re.IGNORECASE)


def _extract_prompt_skus(user_prompt: Optional[str]) -> List[str]:
    if not user_prompt:
        return []
    out: List[str] = []
    for m in _PROMPT_SKU_NORM_RE.finditer(user_prompt):
        sku = f"{m.group(1).upper()}_{m.group(2)}_{m.group(3)}"
        if sku not in out:
            out.append(sku)
    return out


def validate_answer_fragment(
    rendered_answer: str,
    slots: Optional[Dict[str, Dict[str, str]]] = None,
    user_prompt: Optional[str] = None,
) -> List[str]:
    """
    Kiểm tra quy tắc tối thiểu ANSWER_FRAGMENT (Fix 14C E4) sau khi đã điền ô:
    - ít hơn 12 từ; hoặc
    - câu hỏi có SKU nhưng câu trả lời không nhắc SKU đó và cũng không nhắc tên NCC nào; hoặc
    - bắt đầu bằng chữ thường, hoặc bằng nguyên giá trị một ô.
    """
    txt = (rendered_answer or "").strip()
    if not txt:
        return ["ANSWER_FRAGMENT: Câu trả lời rỗng."]

    reasons: List[str] = []
    words = re.findall(r"\S+", txt)
    if len(words) < 12:
        reasons.append(f"quá ngắn ({len(words)} từ < 12 từ)")

    # Kiểm tra chữ cái đầu (bỏ gạch đầu dòng markdown nếu có)
    lead = re.sub(r"^[\s\-*•\"'«`]+", "", txt)
    if lead and lead[0].isalpha() and lead[0].islower():
        reasons.append("bắt đầu bằng chữ thường")

    # Kiểm tra trùng nguyên văn giá trị của một ô đơn lẻ
    if slots:
        norm_txt = txt.rstrip(".;! ").strip()
        for s_obj in slots.values():
            s_val = str(s_obj.get("value") or "").strip().rstrip(".;! ").strip()
            if s_val and norm_txt == s_val:
                reasons.append("chỉ lặp nguyên giá trị một ô")
                break

    # Câu hỏi có SKU nhưng câu trả lời không nhắc SKU và cũng không nhắc tên NCC nào
    prompt_skus = _extract_prompt_skus(user_prompt)
    if prompt_skus:
        ans_skus = set(_extract_prompt_skus(txt))
        ans_up = txt.upper()
        has_sku = any(sku in ans_up or sku in ans_skus for sku in prompt_skus)
        supplier_names: List[str] = []
        if slots:
            for k, s_obj in slots.items():
                if k.endswith(".ten") and s_obj.get("value"):
                    supplier_names.append(str(s_obj["value"]).strip())
        has_sup = any(sn.lower() in txt.lower() for sn in supplier_names if sn) or bool(
            re.search(r"\bNCC\s+\S+", txt)
        )
        if not has_sku and not has_sup:
            reasons.append(f"không nhắc mã SKU ({', '.join(prompt_skus)}) và cũng không nhắc tên nhà cung cấp nào")

    if reasons:
        return [
            "ANSWER_FRAGMENT: Câu trả lời chưa đầy đủ câu hoàn chỉnh ("
            + "; ".join(reasons)
            + "). Hãy viết câu tiếng Việt hoàn chỉnh từ 12 từ trở lên, bắt đầu bằng chữ hoa và nêu rõ mã SKU/nhà cung cấp."
        ]
    return []


def validate_answer_echo(answer: str, user_prompt: Optional[str]) -> List[str]:
    """Fix 15 (B2): Dòng đầu câu trả lời trùng >= 8 từ liên tiếp với câu hỏi -> ANSWER_ECHO."""
    if not answer or not user_prompt:
        return []
    first_line = next((ln.strip() for ln in answer.splitlines() if ln.strip()), "")
    if not first_line:
        return []
    first_words = re.findall(r"[0-9a-z_]+", _strip_accents_lower(first_line))
    prompt_words = re.findall(r"[0-9a-z_]+", _strip_accents_lower(user_prompt))
    if len(first_words) < 8 or len(prompt_words) < 8:
        return []
    prompt_windows = {tuple(prompt_words[i : i + 8]) for i in range(len(prompt_words) - 7)}
    for i in range(len(first_words) - 7):
        if tuple(first_words[i : i + 8]) in prompt_windows:
            return [
                "ANSWER_ECHO: Không lặp lại nguyên văn câu hỏi ở dòng đầu; hãy đi thẳng vào câu trả lời."
            ]
    return []


def validate_paragraph_lowercase(answer: str) -> List[str]:
    """Fix 15 (B2): Dòng hoặc đoạn sau '\\n' mở đầu bằng chữ thường -> PARAGRAPH_LOWERCASE."""
    if not answer or "\n" not in answer:
        return []
    lines = answer.split("\n")
    for ln in lines[1:]:
        lead = re.sub(r'^[\s"\'«`]+', "", ln)
        if lead and lead[0].isalpha() and lead[0].islower():
            return [
                "PARAGRAPH_LOWERCASE: Mỗi dòng/đoạn sau ký tự xuống dòng phải bắt đầu bằng chữ hoa; viết thành đoạn liền mạch."
            ]
    return []


_RISK_SHORTAGE_FORBIDDEN = (
    ("du dap ung", "đủ đáp ứng"),
    ("ton kho du", "tồn kho đủ"),
    ("da du", "đã đủ"),
    ("du hang", "đủ hàng"),
    ("khong thieu", "không thiếu"),
    ("khong can dat", "không cần đặt"),
    ("khong du dieu kien de lap phieu", "không đủ điều kiện để lập phiếu"),
)
_RISK_SAFE_FORBIDDEN = (
    ("thieu hang", "thiếu hàng"),
    ("can dat gap", "cần đặt gấp"),
    ("sap het hang", "sắp hết hàng"),
)
_BULLET_LABEL_LINE_RE = re.compile(r"^\s*[-*•]\s+[^:\n]{1,45}:\s*")


def validate_risk_claim_conflict(
    model_text: str,
    risk_context: Optional[Dict[str, Any]],
) -> List[str]:
    """
    Fix 2B (S1): Kiểm tra phần chữ mô hình tự viết (đã bỏ giá trị ô do server điền)
    có mâu thuẫn với mức rủi ro từ get_stock_risk hay không.
    """
    if not model_text or not isinstance(risk_context, dict):
        return []
    risk_level = str(risk_context.get("risk_level") or "").upper()
    risk_type = str(risk_context.get("risk_type") or "").upper()
    if not risk_level and not risk_type:
        return []

    # Bỏ toàn bộ ô {ten_o} nếu gọi trên raw_answer để chỉ kiểm tra phần mô hình tự viết
    authored = _SLOT_RE.sub(" ", model_text)
    norm = re.sub(r"\s+", " ", _strip_accents_lower(authored)).strip()
    if not norm:
        return []

    hits: List[str] = []
    # Nhánh thiếu hàng mức Cao / Trung bình (bỏ qua nếu recommended_qty == 0 và tổng tồn >= order_up_to như phiên #93)
    rec_qty = risk_context.get("recommended_qty")
    net_inv = risk_context.get("net_inventory")
    out_val = risk_context.get("order_up_to")
    is_on_order_sufficient = (
        rec_qty is not None
        and int(rec_qty) == 0
        and net_inv is not None
        and out_val is not None
        and float(net_inv) >= float(out_val)
    )
    if risk_type != "EXCESS" and risk_level in ("HIGH", "MEDIUM") and not is_on_order_sufficient:
        for pat_norm, display in _RISK_SHORTAGE_FORBIDDEN:
            if pat_norm == "du hang":
                # Bỏ qua cụm tên chỉ số 'số ngày đủ hàng'
                if re.search(r"(?<!so ngay )(?<![a-z0-9_])du hang(?![a-z0-9_])", norm):
                    hits.append(display)
            elif re.search(rf"(?<![a-z0-9_]){re.escape(pat_norm)}(?![a-z0-9_])", norm):
                hits.append(display)
        if hits:
            return [
                f"RISK_CLAIM_CONFLICT: Tồn kho đang ở mức rủi ro {risk_level} (thiếu hàng), "
                f"không được viết cụm mâu thuẫn ({', '.join(dict.fromkeys(hits))})."
            ]

    if risk_level == "NONE" or risk_type == "EXCESS":
        for pat_norm, display in _RISK_SAFE_FORBIDDEN:
            if re.search(rf"(?<!khong )(?<![a-z0-9_]){re.escape(pat_norm)}(?![a-z0-9_])", norm):
                hits.append(display)
        if hits:
            return [
                f"RISK_CLAIM_CONFLICT: Tồn kho đang ở mức An toàn/Dư hàng, "
                f"không được viết cụm mâu thuẫn ({', '.join(dict.fromkeys(hits))})."
            ]
    return []


def validate_duplicate_sentence(rendered_answer: str) -> List[str]:
    """
    Fix 2B (S2): Phát hiện câu lặp hoặc đoạn >= 6 từ liên tiếp xuất hiện >= 2 lần
    trong câu trả lời cuối (không phân biệt hoa thường). Bỏ qua dòng gạch đầu dòng dạng nhãn cố định như P4.
    """
    txt = (rendered_answer or "").strip()
    if not txt:
        return []

    prose_lines: List[str] = []
    for raw_ln in txt.splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        # Bỏ dòng danh sách dạng "- Nhãn: giá trị" (vd P4 "- Thời gian giao: 3 ngày")
        if _BULLET_LABEL_LINE_RE.match(ln):
            continue
        prose_lines.append(ln)

    if not prose_lines:
        return []

    # 1. Kiểm câu lặp nguyên vẹn (>= 4 từ)
    seen_sents: set[str] = set()
    for ln in prose_lines:
        for sent in re.split(r"[.!?;]+", ln):
            words = re.findall(r"[0-9A-Za-zÀ-ỹà-ỹ_]+", unicodedata.normalize("NFC", sent).lower())
            if len(words) < 4:
                continue
            key = " ".join(words)
            if key in seen_sents:
                return [f"DUPLICATE_SENTENCE: Câu bị lặp 2 lần trong câu trả lời ('{sent.strip()[:80]}')."]
            seen_sents.add(key)

    # 2. Kiểm đoạn >= 6 từ liên tiếp xuất hiện >= 2 lần (không tính chồng lấn trên cùng vị trí; bỏ ngoặc ghi chú chiết khấu có cấu trúc)
    seen_ngrams: Dict[Tuple[str, ...], Tuple[int, int]] = {}
    for line_idx, ln in enumerate(prose_lines):
        ln_for_ngram = re.sub(r"\((?:chiết\s+khấu|giá\s+theo\s+bậc)[^()]*\)", " ", ln, flags=re.IGNORECASE)
        words = re.findall(r"[0-9A-Za-zÀ-ỹà-ỹ_]+", unicodedata.normalize("NFC", ln_for_ngram).lower())
        if len(words) < 6:
            continue
        for i in range(len(words) - 5):
            ng = tuple(words[i : i + 6])
            prev = seen_ngrams.get(ng)
            if prev is None:
                seen_ngrams[ng] = (line_idx, i)
            else:
                prev_line, prev_i = prev
                if prev_line != line_idx or i >= prev_i + 6:
                    return [
                        f"DUPLICATE_SENTENCE: Đoạn lặp từ 6 từ trở lên ('{' '.join(ng)}'). Hãy bỏ phần lặp lại."
                    ]
    return []


_RECOMMEND_POS_RE = re.compile(
    r"(?<!không\s)(?<!khong\s)(?<!chưa\s)(?<!chua\s)\b(?:"
    r"khuyến\s+nghị|khuyen\s+nghi|"
    r"đề\s+xuất\s+chọn|de\s+xuat\s+chon|"
    r"lập\s+phiếu(?:\s+[^\n.,;!?]{0,30})?\s+theo|lap\s+phieu(?:\s+[^\n.,;!?]{0,30})?\s+theo|"
    r"nên\s+chọn|nen\s+chon|"
    r"phương\s+án\s+được\s+chọn|phuong\s+an\s+duoc\s+chon"
    r")\b",
    re.IGNORECASE,
)


def validate_contract_compliance_answer(
    raw_answer: str,
    rendered_answer: str,
    *,
    slots: Optional[Dict[str, Dict[str, str]]] = None,
    eval_result: Optional[Dict[str, Any]] = None,
    user_prompt: str = "",
    is_slot_mode: bool = True,
    is_viewer_pr: bool = False,
) -> List[str]:
    """
    Bộ kiểm tra B2 (RAG 3B) áp dụng cho cả MODEL và MODEL_SLOTS:
    1. RECOMMEND_BLOCKED: gọi NCC bị chặn là phương án khuyến nghị / lập phiếu theo NCC đó.
    2. BLOCKED_NOT_MENTIONED: phiên có NCC BLOCKED của SKU được hỏi mà không dùng {hop_dong.loai_tru}.
    3. UNCHECKED_NOT_MENTIONED: phương án khuyến nghị có giá trần TERMS_UNCONFIRMED mà không dùng {hop_dong.chua_kiem}.
    """
    errors: List[str] = []
    if is_viewer_pr:
        return errors

    found_slots = set(_SLOT_RE.findall(raw_answer or "")) if is_slot_mode else set()
    slot_map = slots or {}

    blocked_sups: List[Dict[str, Any]] = []
    if isinstance(eval_result, dict):
        blocked_sups = [
            s for s in (eval_result.get("all_ranked_suppliers") or [])
            if isinstance(s, dict) and str(s.get("compliance_status") or "").upper() == "BLOCKED"
        ]

    # 1. RECOMMEND_BLOCKED
    if blocked_sups and rendered_answer:
        sentences = [s.strip() for s in re.split(r"(?<=[.!?\n;])\s+|\n+", rendered_answer) if s.strip()]
        for sent in sentences:
            s_low = sent.lower()
            if "bị loại" in s_low or "không được chọn" in s_low or "không chọn" in s_low:
                # Tách theo dấu chấm phẩy/phẩy nếu 1 câu ghép 2 vế
                sub_clauses = [c.strip() for c in re.split(r"[;.]", sent) if c.strip()]
            else:
                sub_clauses = [sent]
            for clause in sub_clauses:
                c_low = clause.lower()
                if "bị loại" in c_low or "không được chọn" in c_low or "không chọn" in c_low:
                    continue
                if not _RECOMMEND_POS_RE.search(clause):
                    continue
                for b in blocked_sups:
                    b_name = str(b.get("supplier_name") or "").strip()
                    b_code = str(b.get("supplier_code") or "").strip()
                    b_base = re.sub(r"\s*\([^)]*\)\s*$", "", b_name).strip()
                    cands = [c for c in (b_name, b_code, b_base) if len(c) >= 4]
                    if any(c.lower() in c_low for c in cands):
                        errors.append(
                            f"RECOMMEND_BLOCKED: Không được khuyến nghị hay lập phiếu theo '{b_name or b_code}' vì nhà cung cấp này đã bị loại (BLOCKED) theo hợp đồng."
                        )
                        break

    # 2. BLOCKED_NOT_MENTIONED
    has_blocked = bool(blocked_sups) or ("hop_dong.loai_tru" in slot_map)
    if has_blocked:
        p_low = (user_prompt or "").lower()
        is_supplier_or_pr_q = (
            isinstance(eval_result, dict)
            or any(
                k in p_low
                for k in ("nhà cung cấp", "ncc", "phương án", "so sánh", "lập phiếu", "tạo phiếu", "đề xuất", "vì sao", "xét")
            )
        )
        if is_supplier_or_pr_q:
            if is_slot_mode and "hop_dong.loai_tru" in slot_map:
                if "hop_dong.loai_tru" not in found_slots and "khong_lap.ly_do_hop_dong" not in found_slots:
                    errors.append(
                        "BLOCKED_NOT_MENTIONED: Phiên có phương án bị loại theo hợp đồng; bắt buộc dùng ô {hop_dong.loai_tru}."
                    )
            elif not is_slot_mode and blocked_sups:
                r_low = (rendered_answer or "").lower()
                mentioned = any(
                    (str(b.get("supplier_name") or "").lower() in r_low or re.sub(r"\s*\([^)]*\)\s*$", "", str(b.get("supplier_name") or "")).strip().lower() in r_low)
                    and any(w in r_low for w in ("bị loại", "vượt giá trần", "không có hợp đồng", "hết hạn"))
                    for b in blocked_sups
                )
                if not mentioned:
                    errors.append(
                        "BLOCKED_NOT_MENTIONED: Phiên có phương án bị loại theo hợp đồng; phải nêu rõ nhà cung cấp bị loại và lý do."
                    )

    # 3. UNCHECKED_NOT_MENTIONED
    has_unchecked_slot = "hop_dong.chua_kiem" in slot_map
    if not has_unchecked_slot and isinstance(eval_result, dict):
        rec_k = str(eval_result.get("recommended_option") or "").upper()
        rec_o = (eval_result.get("options") or {}).get(rec_k) if isinstance(eval_result.get("options"), dict) else None
        if isinstance(rec_o, dict) and _format_unchecked_reason(rec_o):
            has_unchecked_slot = True

    if has_unchecked_slot:
        if is_slot_mode and "hop_dong.chua_kiem" in slot_map:
            if "hop_dong.chua_kiem" not in found_slots:
                errors.append(
                    "UNCHECKED_NOT_MENTIONED: Phương án khuyến nghị có giá trần chưa xác nhận; bắt buộc dùng ô {hop_dong.chua_kiem}."
                )
        elif not is_slot_mode:
            r_low = (rendered_answer or "").lower()
            if "chưa được xác nhận" not in r_low and "chưa kiểm tra được" not in r_low:
                errors.append(
                    "UNCHECKED_NOT_MENTIONED: Phương án khuyến nghị có giá trần chưa xác nhận; phải nêu lưu ý chưa kiểm tra được giá trần."
                )

    # 4. MOQ hợp đồng được nâng lên cao hơn dữ liệu: bắt buộc nêu {hop_dong.canh_bao}
    if is_slot_mode and "hop_dong.canh_bao" in slot_map:
        cb_v = str(slot_map["hop_dong.canh_bao"].get("value") or "").lower()
        if "moq theo hợp đồng" in cb_v and "hop_dong.canh_bao" not in found_slots:
            errors.append(
                "MOQ_WARNING_NOT_MENTIONED: Phương án khuyến nghị đang áp dụng MOQ theo hợp đồng; bắt buộc dùng ô {hop_dong.canh_bao}."
            )

    return list(dict.fromkeys(errors))


_FORECAST_ASK_KEYWORDS = (
    "bán bao nhiêu",
    "bán được",
    "dự báo",
    "nhu cầu",
    "tuần sau",
    "tháng sau",
)


def question_asks_forecast(user_prompt: Optional[str]) -> bool:
    """S7b.1: Hàm nhận diện ý định dự báo dùng chung cho FORECAST_NOT_ANSWERED và mẫu server."""
    p_low = (user_prompt or "").lower()
    return any(kw in p_low for kw in _FORECAST_ASK_KEYWORDS)


def validate_forecast_answered(
    raw_answer: str,
    rendered_answer: str,
    *,
    slots: Optional[Dict[str, Dict[str, str]]] = None,
    tool_results: Optional[List[Tuple[str, Any]]] = None,
    user_prompt: str = "",
    is_slot_mode: bool = True,
) -> List[str]:
    """
    FIX 3B2 (S2.2): FORECAST_NOT_ANSWERED — câu hỏi có ý định dự báo và phiên đã có dữ liệu dự báo,
    nhưng câu trả lời không dùng ô {du_bao_7.*} / {du_bao_28.*} (hoặc thiếu số dự báo ở nhánh MODEL).
    """
    if not question_asks_forecast(user_prompt):
        return []

    slot_map = slots or {}
    fc_slot_keys = [k for k in slot_map if k.startswith(("du_bao_7.", "du_bao_28."))]

    if is_slot_mode:
        if not fc_slot_keys:
            return []
        found_slots = set(_SLOT_RE.findall(raw_answer or ""))
        if not any(k in found_slots for k in fc_slot_keys):
            return [
                "FORECAST_NOT_ANSWERED: Câu hỏi có yêu cầu dự báo nhu cầu và phiên đã có dữ liệu dự báo; "
                "bắt buộc dùng ô {du_bao_7.tb} hoặc {du_bao_28.tb} để trả lời phần dự báo."
            ]
        return []

    # Nhánh MODEL / văn bản đã điền: kiểm tra số dự báo trung bình của kỳ có trong tool_results hoặc slots
    expected_nums: List[str] = []
    for k in ("du_bao_7.tb", "du_bao_28.tb"):
        if k in slot_map:
            m_n = re.search(r"\d+(?:\.\d{3})*(?:,\d+)?", slot_map[k].get("value") or "")
            if m_n:
                expected_nums.append(m_n.group(0))
    if not expected_nums and tool_results:
        for t_n, t_r in tool_results:
            if t_n == "get_forecasts_summary" and isinstance(t_r, dict) and isinstance(t_r.get("products"), list):
                for p0 in t_r["products"]:
                    if isinstance(p0, dict):
                        disp = p0.get("total_mean_display") or (
                            format_vn_number(p0["total_mean"], 1) if p0.get("total_mean") is not None else None
                        )
                        if disp:
                            expected_nums.append(str(disp))
    if not expected_nums:
        return []
    ans_txt = rendered_answer or raw_answer or ""
    if not any(re.search(r"(?<!\d)" + re.escape(n) + r"(?![\d,])", ans_txt) for n in expected_nums):
        return [
            "FORECAST_NOT_ANSWERED: Câu hỏi có yêu cầu dự báo nhu cầu và phiên đã có dữ liệu dự báo "
            f"({', '.join(dict.fromkeys(expected_nums))}), nhưng câu trả lời không nêu số dự báo."
        ]
    return []


def validate_forecast_method_mentioned(
    raw_answer: str,
    rendered_answer: str,
    *,
    slots: Optional[Dict[str, Dict[str, str]]] = None,
    is_slot_mode: bool = True,
) -> List[str]:
    """
    SPM1 (S6.4): FORECAST_METHOD_NOT_MENTIONED — chuỗi không dùng LGBM chuẩn (có ô {du_bao.cach}),
    câu trả lời nêu số dự báo nhưng không dùng ô {du_bao.cach} (hoặc không nêu cách dự báo).
    """
    slot_map = slots or {}
    if "du_bao.cach" not in slot_map:
        return []

    cach_val = str(slot_map["du_bao.cach"].get("value") or "").strip()
    if not cach_val:
        return []

    if is_slot_mode:
        found_slots = set(_SLOT_RE.findall(raw_answer or ""))
        has_fc_slot = any(k.startswith(("du_bao_7.", "du_bao_28.")) for k in found_slots)
        if has_fc_slot and "du_bao.cach" not in found_slots:
            return [
                "FORECAST_METHOD_NOT_MENTIONED: Chuỗi này không dùng mô hình LightGBM chuẩn; "
                "khi nêu số dự báo bắt buộc dùng ô {du_bao.cach} để ghi rõ phương pháp dự báo."
            ]
        return []

    ans_txt = rendered_answer or raw_answer or ""
    expected_nums: List[str] = []
    for k in ("du_bao_7.tb", "du_bao_28.tb"):
        if k in slot_map:
            m_n = re.search(r"\d+(?:\.\d{3})*(?:,\d+)?", slot_map[k].get("value") or "")
            if m_n:
                expected_nums.append(m_n.group(0))
    mentions_fc = any(
        re.search(r"(?<!\d)" + re.escape(n) + r"(?![\d,])", ans_txt) for n in expected_nums
    ) or ("dự báo" in ans_txt.lower() and bool(re.search(r"\d", ans_txt)))
    if not mentions_fc:
        return []

    ans_norm = _strip_accents_lower(ans_txt)
    cach_norm = _strip_accents_lower(cach_val)
    if cach_norm in ans_norm:
        return []
    if "trung binh 7 ngay" in cach_norm and "trung binh 7 ngay" in ans_norm:
        return []
    if "mo hinh chung" in cach_norm and "mo hinh chung" in ans_norm:
        return []
    return [
        "FORECAST_METHOD_NOT_MENTIONED: Chuỗi này không dùng mô hình LightGBM chuẩn; "
        f"khi nêu số dự báo bắt buộc nêu rõ cách dự báo ({cach_val})."
    ]


_CONSECUTIVE_DUP_WORD_RE = re.compile(
    r"(?<![A-Za-zÀ-ỹà-ỹ0-9_])([A-Za-zÀ-ỹà-ỹ]{2,}(?:\s+[A-Za-zÀ-ỹà-ỹ]{2,}){0,2})\s+\1(?![A-Za-zÀ-ỹà-ỹ0-9_])",
    re.IGNORECASE,
)
_DUP_CAUSE_PHRASE_RE = re.compile(
    r"(?<![A-Za-zÀ-ỹà-ỹ0-9_])([A-Za-zÀ-ỹà-ỹ]{2,}(?:\s+[A-Za-zÀ-ỹà-ỹ]{2,}){0,2})\s+(?:do|vì)\s+\1(?![A-Za-zÀ-ỹà-ỹ0-9_])",
    re.IGNORECASE,
)


def validate_pr_created_stated(
    raw_answer: str,
    rendered_answer: str,
    *,
    created_pr_code: Optional[str] = None,
    is_slot_mode: bool = True,
) -> List[str]:
    """
    Phần 0.1 (RAG 4): PR_CREATED_NOT_STATED — khi phiên đã gọi thành công create_purchase_request,
    câu trả lời phải nêu mã phiếu và không dùng cách nói điều kiện/tương lai về việc lập phiếu.
    """
    if not created_pr_code:
        return []
    rendered = rendered_answer or ""
    missing_code = created_pr_code not in rendered
    cond_match = _PR_COND_FUTURE_RE.search(_strip_accents_lower(rendered))
    if missing_code or cond_match:
        ref_tok = "{phieu.ma}" if is_slot_mode else created_pr_code
        return [
            f"PR_CREATED_NOT_STATED: Phiên này ĐÃ lập thành công phiếu {ref_tok} (trạng thái Nháp). "
            f"Bắt buộc nêu rõ 'Đã lập phiếu {ref_tok}' và KHÔNG dùng cách nói điều kiện/tương lai "
            "('sẽ lập phiếu', 'nếu thiếu hàng … lập phiếu', 'có thể lập phiếu')."
        ]
    return []


def validate_duplicate_word_or_cause(rendered_answer: str) -> List[str]:
    """Phần 0.2 (RAG 4) + S2.1 (Fix 4B): Bắt từ lặp liền nhau (vd 'phiếu phiếu') và mẫu 'X do X' / 'X vì X' trên mọi câu trả lời."""
    txt = rendered_answer or ""
    errors: List[str] = []
    m_cause = _DUP_CAUSE_PHRASE_RE.search(txt)
    if m_cause:
        errors.append(
            f"METHOD_SLOT_PLACEMENT: Cụm lặp từ '{m_cause.group(0)}' (mẫu 'X do X' / 'X vì X'); "
            "hãy viết tự nhiên không lặp lại tên mức rủi ro."
        )
    m_dup = _CONSECUTIVE_DUP_WORD_RE.search(txt)
    if m_dup:
        errors.append(
            f"CONSECUTIVE_DUP_WORD (METHOD_SLOT_PLACEMENT): Có từ lặp liền nhau ('{m_dup.group(0)}'); "
            "hãy viết lại tự nhiên, không lặp từ."
        )
    return errors


def validate_method_slot_placement(
    raw_answer: str,
    rendered_answer: str,
    *,
    slots: Optional[Dict[str, Dict[str, str]]] = None,
) -> List[str]:
    """
    Phần 0.2: METHOD_SLOT_PLACEMENT — ô {du_bao.cach} không được nằm trong dấu ngoặc đơn,
    không có từ lặp liền nhau (vd 'dự báo dự báo') hoặc mẫu 'X do X' / 'X vì X'.
    """
    errors: List[str] = validate_duplicate_word_or_cause(rendered_answer)
    slot_map = slots or {}
    if "du_bao.cach" not in slot_map:
        return errors
    raw = raw_answer or ""
    marker = "{du_bao.cach}"
    idx = raw.find(marker)
    if idx != -1:
        depth = 0
        for ch in raw[:idx]:
            if ch == "(":
                depth += 1
            elif ch == ")" and depth > 0:
                depth -= 1
        if depth > 0:
            errors.append(
                "METHOD_SLOT_PLACEMENT: Không đặt ô {du_bao.cach} trong dấu ngoặc đơn; "
                "hãy đặt thành câu riêng ở cuối theo mẫu 'Cách dự báo: {du_bao.cach}.'."
            )
    return errors


_SHORT_COLON_PREFIX_RE = re.compile(r"^\s*([A-Za-zÀ-ỹà-ỹ][A-Za-zÀ-ỹà-ỹ\s]{1,32}):\s+(.+)")
_ALLOWED_COLON_PREFIXES = frozenset(
    {
        "tu choi",
        "luu y",
        "canh bao",
        "canh bao hop dong",
        "khuyen nghi",
        "goi y",
        "thong tin tham khao",
        "cac phuong an hop le",
        "cach du bao",
    }
)
_LABEL_STOPWORDS = frozenset({"cua", "cho", "ve", "cac", "va", "la", "tai", "o", "khi", "theo", "mot"})


def validate_redundant_prefix_label(rendered_answer: str) -> List[str]:
    """
    SPM1 (S7b.2): Không mở đầu câu trả lời bằng nhãn ngắn có dấu hai chấm lặp lại ý của câu ngay sau
    (ví dụ 'Dự báo tuần: Dự báo nhu cầu cho…', 'Lập phiếu: Đã lập phiếu…').
    """
    first_line = next((ln.strip() for ln in (rendered_answer or "").splitlines() if ln.strip()), "")
    if not first_line:
        return []
    m = _SHORT_COLON_PREFIX_RE.match(first_line)
    if not m:
        return []
    label_raw = m.group(1).strip()
    rest_raw = m.group(2).strip()
    label_norm = re.sub(r"\s+", " ", _strip_accents_lower(label_raw))
    if label_norm in _ALLOWED_COLON_PREFIXES:
        return []
    label_words = [w for w in re.findall(r"[a-z]+", label_norm) if len(w) >= 2 and w not in _LABEL_STOPWORDS]
    if not label_words or len(label_words) > 5:
        return []
    rest_head = re.findall(r"[a-z]+", _strip_accents_lower(rest_raw))[:10]
    rest_head_set = set(rest_head)
    overlap = [w for w in label_words if w in rest_head_set]
    meta_labels = {"du bao tuan", "du bao ky dai", "lap phieu", "tra loi", "cau tra loi", "ket qua", "tom tat"}
    if overlap or label_norm in meta_labels:
        return [
            f"REDUNDANT_PREFIX_LABEL: Không mở đầu bằng nhãn tiêu đề '{label_raw}:'; hãy viết thẳng câu trả lời tự nhiên."
        ]
    return []


def validate_slot_answer(
    raw_answer: str,
    slots: Dict[str, Dict[str, str]],
    option_supplier_ids: Optional[Dict[str, int]] = None,
    user_prompt: Optional[str] = None,
    has_created_pr: Optional[bool] = None,
    skip_fragment_check: bool = False,
    risk_context: Optional[Dict[str, Any]] = None,
    eval_result: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """
    Kiểm tra câu trả lời thô theo A4.3 + F2.3 + Fix 13B (A1–A4) + Fix 14B (P1) + Fix 14C (E4, E6).
    Trả về danh sách lỗi cụ thể bằng tiếng Việt (rỗng = hợp lệ).
    """
    errors: List[str] = []
    txt = (raw_answer or "").strip()
    if not txt:
        return ["Câu trả lời rỗng."]

    # A1 & A2: Khẳng định lập phiếu khi chưa lập & lộ tên công cụ / "Bước N"
    pr_created = ("phieu.ma" in slots) if has_created_pr is None else bool(has_created_pr)
    errors.extend(validate_answer_safety_rules(txt, has_created_pr=pr_created))

    # 1. Ô không nằm trong danh mục của phiên (hoặc ngoặc nhọn lỗi)
    found_slots = _SLOT_RE.findall(txt)
    unknown = [s for s in found_slots if s not in slots]
    if unknown:
        errors.append(
            "Dùng ô không có trong danh mục phiên: " + ", ".join(f"{{{u}}}" for u in dict.fromkeys(unknown))
        )
    leftover = _SLOT_RE.sub("", txt)
    if "{" in leftover or "}" in leftover:
        errors.append("Có dấu ngoặc nhọn '{' hoặc '}' không đóng mở hợp lệ.")

    if slots and not found_slots:
        errors.append("Câu trả lời không dùng ô số liệu nào từ danh mục phiên.")

    # S5 (Fix 15B): Một ô xuất hiện >= 2 lần -> DUPLICATE_SLOT
    dup_slots = [s for s in dict.fromkeys(found_slots) if found_slots.count(s) >= 2]
    if dup_slots:
        errors.append(
            "DUPLICATE_SLOT: Mỗi ô chỉ được dùng tối đa 1 lần (bị lặp: "
            + ", ".join(f"{{{s}}}" for s in dup_slots)
            + ")."
        )

    # P1 (Fix 14B) + E6 (Fix 14C): SKU dư hàng đạt khi dùng {ton.du_ban_ngay} hoặc {rui_ro.ly_do_du}
    is_excess_slots = (
        "rui_ro.ly_do_du" in slots
        or (slots.get("rui_ro.loai") or {}).get("value") == "dư hàng"
    )
    if (
        is_excess_slots
        and ("ton.du_ban_ngay" in slots or "rui_ro.ly_do_du" in slots)
        and "ton.du_ban_ngay" not in found_slots
        and "rui_ro.ly_do_du" not in found_slots
    ):
        errors.append(
            "EXCESS_WRONG_DAYS: SKU đang dư hàng, bắt buộc dùng ô {rui_ro.ly_do_du} hoặc {ton.du_ban_ngay} (tính cả hàng đang về); không thay bằng {ton.du_hang_ngay}."
        )
    if is_excess_slots and "de_xuat.hanh_dong" in slots and "de_xuat.hanh_dong" not in found_slots:
        errors.append(
            "EXCESS_MISSING_ACTION: SKU đang dư hàng, bắt buộc dùng ô {de_xuat.hanh_dong} để nêu hành động gợi ý."
        )

    # E4 (Fix 14C) + B2 (Fix 15) + S1/S2 (Fix 2B) + B2 (RAG 3B) + 0.1/0.2 (RAG 4)
    rendered_preview, _ = render_slot_answer(txt, slots)
    created_pr_val = (slots.get("phieu.ma") or {}).get("value") if pr_created else None
    errors.extend(
        validate_pr_created_stated(
            txt,
            rendered_preview,
            created_pr_code=created_pr_val,
            is_slot_mode=True,
        )
    )
    errors.extend(validate_risk_claim_conflict(txt, risk_context))
    errors.extend(validate_duplicate_sentence(rendered_preview))
    viewer_skip_val = (slots.get("phieu.ly_do_khong_lap") or {}).get("value", "")
    is_viewer_pr_flag = "chỉ được xem" in viewer_skip_val.lower()
    errors.extend(
        validate_contract_compliance_answer(
            txt,
            rendered_preview,
            slots=slots,
            eval_result=eval_result,
            user_prompt=user_prompt or "",
            is_slot_mode=True,
            is_viewer_pr=is_viewer_pr_flag,
        )
    )
    if not is_viewer_pr_flag:
        errors.extend(
            validate_forecast_answered(
                txt,
                rendered_preview,
                slots=slots,
                user_prompt=user_prompt or "",
                is_slot_mode=True,
            )
        )
        errors.extend(
            validate_forecast_method_mentioned(
                txt,
                rendered_preview,
                slots=slots,
                is_slot_mode=True,
            )
        )
        errors.extend(
            validate_method_slot_placement(
                txt,
                rendered_preview,
                slots=slots,
            )
        )
    errors.extend(validate_redundant_prefix_label(rendered_preview))
    if "chỉ được xem" in viewer_skip_val.lower():
        view_cnt = _strip_accents_lower(rendered_preview).count("chi duoc xem")
        if view_cnt != 1:
            errors.append(
                f"VIEWER_REFUSAL_COUNT: Cụm 'chỉ được xem' phải xuất hiện đúng 1 lần qua ô {{phieu.ly_do_khong_lap}} (hiện {view_cnt} lần)."
            )
        if "rui_ro.muc" in slots and "rui_ro.muc" not in found_slots:
            errors.append(
                "VIEWER_MISSING_RISK: Cần nêu mức rủi ro tham khảo bằng ô {rui_ro.muc}."
            )
    if not skip_fragment_check:
        if user_prompt:
            errors.extend(validate_answer_fragment(rendered_preview, slots=slots, user_prompt=user_prompt))
            errors.extend(validate_answer_echo(rendered_preview, user_prompt))
        errors.extend(validate_paragraph_lowercase(rendered_preview))

    # A3: Đơn vị đứng ngay sau ô có unit khác rỗng, hoặc dùng VND / kg ở bất kỳ đâu
    unit_err_detail: Optional[str] = None
    if _FORBIDDEN_UNIT_GLOBAL_RE.search(txt):
        unit_err_detail = "không dùng đơn vị VND hay kg"
    else:
        for m in _SLOT_RE.finditer(txt):
            sname = m.group(1)
            s_obj = slots.get(sname)
            if not s_obj:
                continue
            s_unit = s_obj.get("unit") if "unit" in s_obj else _infer_slot_unit(s_obj.get("value", ""))
            if s_unit and _UNIT_AFTER_SLOT_RE.match(txt[m.end():]):
                unit_err_detail = f"ô {{{sname}}} đã có sẵn đơn vị ({s_unit}), bỏ đơn vị đứng ngay sau ô này"
                break
    if unit_err_detail:
        errors.append(
            f"UNIT_AFTER_SLOT: Giá trị trong ô đã có đơn vị ({unit_err_detail}); không viết thêm đơn vị sau ô và không dùng VND hay kg."
        )

    # A4: Thiếu lý do chọn phương án khuyến nghị khi nêu ≥ 2 phương án mà điểm khuyến nghị thấp hơn điểm cao nhất
    mentioned_prefixes = set(_OPT_PREFIX_RE.findall(txt))
    if (
        len(mentioned_prefixes) >= 2
        and "pa_khuyen_nghi.diem" in slots
        and "pa_khuyen_nghi.co_so" in slots
        and "pa_khuyen_nghi.co_so" not in found_slots
    ):
        rec_score = _parse_slot_score(slots["pa_khuyen_nghi.diem"].get("value"))
        other_scores = [
            sc
            for p in mentioned_prefixes
            if f"{p}.diem" in slots
            for sc in [_parse_slot_score(slots[f"{p}.diem"].get("value"))]
            if sc is not None
        ]
        if rec_score is not None and other_scores and rec_score < max(other_scores):
            errors.append(
                "MISSING_BASIS: Phương án khuyến nghị có điểm thấp hơn phương án khác đã nêu, bắt buộc dùng ô {pa_khuyen_nghi.co_so} để giải thích lý do chọn."
            )

    # 2. Chữ số nằm ngoài ô (ngoại trừ mã SKU, mã cửa hàng, mã phiếu và số xuất hiện trong câu hỏi)
    prompt_num_keys = _extract_prompt_number_keys(user_prompt)
    bad_digits = [
        d for d in _extract_digits_outside_slots(txt)
        if _norm_num_token(d) not in prompt_num_keys
    ]
    if bad_digits:
        errors.append(
            "Có chữ số nằm ngoài ô: " + ", ".join(dict.fromkeys(bad_digits))
            + " (mọi số liệu phải viết bằng ô {ten_o} hoặc bằng chữ, không đánh số thứ tự bằng chữ số)."
        )

    # 3 & 4. Kiểm tra theo từng câu: sai kỳ và gọi nhầm tên phương án
    opt_sids = option_supplier_ids or {}
    sentences = [s.strip() for s in re.split(r"\.(?=\s|$)|[!?\n;]+", txt) if s.strip()]
    for sent in sentences:
        sl = sent.lower()
        used_in_sent = set(_SLOT_RE.findall(sent))
        has_7_slot = any(s.startswith("du_bao_7.") for s in used_in_sent)
        has_28_slot = any(s.startswith("du_bao_28.") for s in used_in_sent)

        # Quy tắc 3: Sai kỳ
        if _PERIOD_28_RE.search(sl) and has_7_slot:
            errors.append("Sai kỳ: câu nhắc tới 28 ngày / 4 tuần / tháng nhưng lại dùng ô du_bao_7.*.")
        if _PERIOD_7_RE.search(sl) and has_28_slot:
            errors.append("Sai kỳ: câu nhắc tới tuần sau / tuần tới / 7 ngày nhưng lại dùng ô du_bao_28.*.")

        # Quy tắc 4: Gọi nhầm tên phương án ("rẻ nhất" / "nhanh nhất" cùng câu/vế với ô phương án khác NCC)
        has_cheap_lbl = "rẻ nhất" in sl
        has_fast_lbl = "nhanh nhất" in sl
        if has_cheap_lbl or has_fast_lbl:
            # Nếu một câu chứa cả hai nhãn (câu so sánh), tách theo dấu phẩy hoặc từ nối so sánh để kiểm tra từng vế
            clauses = (
                [c.strip() for c in re.split(r",|\b(?:so\s+với|thay\s+vì|trong\s+khi|còn)\b", sent, flags=re.IGNORECASE) if c.strip()]
                if (has_cheap_lbl and has_fast_lbl)
                else [sent]
            )
            for clause in clauses:
                cl = clause.lower()
                prefixes = set(_OPT_PREFIX_RE.findall(clause))
                if not prefixes:
                    continue
                for phrase, exp_prefix in (("rẻ nhất", "pa_re_nhat"), ("nhanh nhất", "pa_nhanh_nhat")):
                    if phrase not in cl:
                        continue
                    exp_sid = opt_sids.get(exp_prefix)
                    for used_pref in prefixes:
                        if used_pref == exp_prefix:
                            continue
                        used_sid = opt_sids.get(used_pref)
                        if exp_sid is None or used_sid is None or used_sid != exp_sid:
                            errors.append(
                                f"Gọi nhầm tên phương án: cụm '{phrase}' đi cùng ô {used_pref}.* "
                                f"trong khi nhà cung cấp khác phương án {exp_prefix}."
                            )

    return list(dict.fromkeys(errors))


def render_slot_answer(
    raw_answer: str,
    slots: Dict[str, Dict[str, str]],
) -> Tuple[str, List[str]]:
    """Điền toàn bộ ô hợp lệ trong câu trả lời thô và trả về (câu đã điền, danh sách tên ô đã dùng)."""
    used: List[str] = []

    def _repl(m: re.Match) -> str:
        name = m.group(1)
        if name in slots:
            if name not in used:
                used.append(name)
            return slots[name]["value"]
        return m.group(0)

    rendered = _SLOT_RE.sub(_repl, raw_answer).strip()
    return rendered, used


# ==============================================================================
# RAG 1C (R5.2 & R5.2b): Ô trích dẫn {dk_n.nguon}, {dk_n.trich}, {khong_tim_thay}
# và quy tắc kiểm tra K1–K5, K4 (SERVER_NOT_FOUND), citations
# ==============================================================================

_CONTRACT_NO_RE = re.compile(
    r"\b(?:PL-S[ĐD]\d+/)?H[ĐD]-\d{4}/[A-Z0-9-]+(?:/[A-Z0-9-]+)?\b",
    re.IGNORECASE,
)
_DATE_VN_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_DATE_ISO_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_PCT_RE = re.compile(r"(?<![A-Za-z0-9_])(\d+(?:[.,]\d+)?)\s*(?:%|phần\s+trăm)(?![A-Za-z0-9_])", re.IGNORECASE)
_DK_SLOT_RE = re.compile(r"\{(dk_\d+)\.(nguon|trich)\}")
_EXPLICIT_SUP_PROMPT_RE = re.compile(
    r"\b(?:ncc|nhà\s+cung\s+cấp|nha\s+cung\s+cap)\s+([^\?\.,;\n]{2,50})",
    re.IGNORECASE,
)


def format_contract_nguon(clause: Dict[str, Any]) -> str:
    """Định dạng ô {dk_n.nguon} cho hợp đồng (PDF/DOCX) hoặc phụ lục sửa đổi (R5.2)."""
    doc_type = str(clause.get("doc_type") or "CONTRACT").upper()
    contract_no = str(clause.get("contract_no") or "").strip()
    if doc_type == "AMENDMENT":
        eff = clause.get("effective_from")
        eff_txt = fmt_date(eff) if eff else ""
        if eff_txt:
            return f"Phụ lục sửa đổi {contract_no} (hiệu lực {eff_txt})"
        return f"Phụ lục sửa đổi {contract_no}"

    ref_raw = str(clause.get("clause_ref") or "").strip()
    ref_clean = re.sub(r"\s*·\s*Khoản\s+", ", khoản ", ref_raw)
    ref_clean = re.sub(r"\s*·\s*", ", ", ref_clean).strip()
    parts: List[str] = []
    if ref_clean:
        parts.append(ref_clean)
    page_start = clause.get("page_start")
    if page_start is not None and str(page_start).strip() != "":
        parts.append(f"trang {page_start}")
    if contract_no:
        parts.append(contract_no)
    return ", ".join(parts)


def format_contract_trich(text: str, max_len: int = 300) -> str:
    """Định dạng ô {dk_n.trich}: trích nguyên văn tối đa 300 ký tự, đặt trong ngoặc «» (R5.2)."""
    clean = re.sub(r"[ \t]+", " ", (text or "").strip())
    clean = re.sub(r"\s*\n\s*", "; ", clean).strip()
    if len(clean) > max_len:
        cut = clean[: max_len - 1]
        sp = cut.rfind(" ")
        if sp > max_len // 2:
            cut = cut[:sp]
        clean = cut.rstrip(" ,;:") + "…"
    return f"«{clean}»"


def format_amendment_changes_slot(
    amendment_changes: List[Dict[str, Any]],
    as_of: Optional[str] = None,
) -> str:
    """Định dạng ô {phu_luc.thay_doi} tóm tắt đủ các khoản phụ lục sửa đổi (P3)."""
    if not amendment_changes:
        return ""
    by_amend: Dict[Tuple[str, Optional[str], bool], List[str]] = {}
    for ch in amendment_changes:
        if not isinstance(ch, dict):
            continue
        cno = str(ch.get("contract_no") or "").strip()
        eff = ch.get("effective_from")
        is_eff = bool(ch.get("is_effective", True))
        t_clause = str(ch.get("target_clause_no") or "").strip()
        ntext = str(ch.get("new_text") or "").strip().rstrip(".")
        part = f"sửa Khoản {t_clause} ({ntext})" if t_clause else ntext
        by_amend.setdefault((cno, eff, is_eff), []).append(part)

    groups: List[str] = []
    as_of_vn = fmt_date(as_of) if as_of else ""
    for (cno, eff, is_eff), parts in by_amend.items():
        eff_vn = fmt_date(eff) if eff else ""
        if is_eff:
            status_txt = f"hiệu lực từ {eff_vn}" if eff_vn else "đang có hiệu lực"
        else:
            at_part = f" tại {as_of_vn}" if as_of_vn else ""
            status_txt = f"chưa có hiệu lực{at_part} (hiệu lực từ {eff_vn})" if eff_vn else "chưa có hiệu lực"
        prefix = f"{cno}: " if cno else ""
        groups.append(f"{prefix}{'; '.join(parts)}; {status_txt}")
    return " | ".join(groups)


def build_pending_amendment_fallback(
    contract_result: Dict[str, Any],
) -> Optional[str]:
    """
    RAG 3B (0.4 / H16): Mẫu server cho phụ lục sửa đổi (đặc biệt phụ lục chưa hiệu lực pending_amendment).
    Mở đầu trực tiếp bằng chính phụ lục, KHÔNG ghép nguồn {dk_1.nguon} của hợp đồng gốc phía trước.
    """
    amend_changes = contract_result.get("amendment_changes") or []
    as_of = contract_result.get("as_of")
    as_of_vn = fmt_date(as_of) if as_of else ""

    by_amend: Dict[Tuple[str, Optional[str], bool], List[str]] = {}
    for ch in amend_changes:
        if not isinstance(ch, dict):
            continue
        cno = str(ch.get("contract_no") or "").strip()
        if not cno:
            continue
        eff = ch.get("effective_from")
        is_eff = bool(ch.get("is_effective", True))
        t_clause = str(ch.get("target_clause_no") or "").strip()
        ntext = str(ch.get("new_text") or "").strip().rstrip(".")
        part = f"sửa Khoản {t_clause} ({ntext})" if t_clause else ntext
        by_amend.setdefault((cno, eff, is_eff), []).append(part)

    # Nếu chưa có trong amendment_changes, thử lấy từ pending_amendment gắn trên từng clause
    if not by_amend:
        for cl in contract_result.get("clauses") or []:
            if not isinstance(cl, dict):
                continue
            pa = cl.get("pending_amendment")
            if isinstance(pa, dict) and pa.get("contract_no"):
                cno = str(pa["contract_no"]).strip()
                eff = pa.get("effective_from")
                t_clause = str(pa.get("target_clause_no") or cl.get("clause_no") or "").strip()
                ntext = str(pa.get("new_text") or pa.get("text") or "").strip().rstrip(".")
                part = f"sửa Khoản {t_clause} ({ntext})" if t_clause else ntext
                by_amend.setdefault((cno, eff, False), []).append(part)

    if not by_amend:
        return None

    sentences: List[str] = []
    for (cno, eff, is_eff), parts in by_amend.items():
        eff_vn = fmt_date(eff) if eff else ""
        if not is_eff:
            eff_part = f"hiệu lực từ {eff_vn}, " if eff_vn else ""
            at_part = f" tại {as_of_vn}" if as_of_vn else ""
            sentences.append(
                f"Theo Phụ lục sửa đổi {cno} ({eff_part}chưa có hiệu lực{at_part}): {'; '.join(parts)}."
            )
        else:
            eff_part = f" (hiệu lực từ {eff_vn})" if eff_vn else ""
            sentences.append(f"Theo Phụ lục sửa đổi {cno}{eff_part}: {'; '.join(parts)}.")
    return " ".join(sentences)


def build_contract_slots(
    contract_result: Dict[str, Any],
) -> Tuple[Dict[str, Dict[str, str]], Dict[str, Dict[str, Any]]]:
    """Dựng danh mục ô {dk_n.nguon}, {dk_n.trich} và {phu_luc.thay_doi} từ kết quả search_contract_clauses."""
    slots: Dict[str, Dict[str, str]] = {}
    clause_by_label: Dict[str, Dict[str, Any]] = {}
    for idx, cl in enumerate(contract_result.get("clauses") or [], start=1):
        if not isinstance(cl, dict):
            continue
        lbl = str(cl.get("label") or f"dk_{idx}")
        clause_by_label[lbl] = cl
        slots[f"{lbl}.nguon"] = {
            "value": format_contract_nguon(cl),
            "desc": f"nguồn trích dẫn của {lbl}",
            "unit": "",
        }
        slots[f"{lbl}.trich"] = {
            "value": format_contract_trich(str(cl.get("text") or "")),
            "desc": f"trích nguyên văn {lbl} (tối đa 300 ký tự)",
            "unit": "",
        }
    amend_changes = contract_result.get("amendment_changes") or []
    if amend_changes:
        pl_val = format_amendment_changes_slot(amend_changes, as_of=contract_result.get("as_of"))
        if pl_val:
            slots["phu_luc.thay_doi"] = {
                "value": pl_val,
                "desc": "tóm tắt đầy đủ các khoản được phụ lục sửa đổi và ngày hiệu lực",
                "unit": "",
            }
    return slots, clause_by_label


def _extract_supplier_from_prompt(user_prompt: str) -> str:
    m = _EXPLICIT_SUP_PROMPT_RE.search(user_prompt or "")
    if not m:
        return "được nêu"
    tail = m.group(1)
    tail = re.split(
        r"\b(?:quy\s+định|quy\s+dinh|cam\s+kết|cam\s+ket|có\s+điều|co\s+dieu|cho\s+thanh|giao\s+hàng|giao\s+hang|thế\s+nào|the\s+nao|là\s+bao|la\s+bao|bị\s+phạt|bi\s+phat|thưởng|thuong)\b",
        tail,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0].strip(" ()\"'«»")
    return tail or "được nêu"


_TOPIC_EDGE_PREPS = frozenset({"về", "của", "cho", "với"})


def _strip_edge_prepositions(text: str) -> str:
    """Bỏ giới từ đầu/cuối ('về', 'của', 'cho', 'với') khỏi cụm chủ đề hiển thị (RAG2 0.3)."""
    words = [w for w in (text or "").strip().split() if w]
    while words and words[0].lower() in _TOPIC_EDGE_PREPS:
        words.pop(0)
    while words and words[-1].lower() in _TOPIC_EDGE_PREPS:
        words.pop()
    return " ".join(words)


def _extract_accented_topic(user_prompt: str, topic_terms: List[str], max_fallback: int = 60) -> str:
    """
    Lấy đoạn chữ gốc có dấu trong câu hỏi ứng với topic_terms (P4 + RAG2 0.3).
    Nếu không ghép lại được thì dùng câu hỏi gốc rút gọn tối đa 60 ký tự.
    """
    src_text = (user_prompt or "").strip()
    orig_words = re.findall(r"[0-9A-Za-zÀ-ỹà-ỹ_]+", src_text)
    norm_words = [_strip_accents_lower(w) for w in orig_words]

    spans: List[Tuple[int, int]] = []
    for term in topic_terms or []:
        parts = [p for p in _strip_accents_lower(str(term)).split() if p]
        if not parts:
            continue
        plen = len(parts)
        for i in range(len(norm_words) - plen + 1):
            if norm_words[i : i + plen] == parts:
                spans.append((i, i + plen))
                break

    if spans:
        spans.sort()
        merged: List[Tuple[int, int]] = []
        for st, en in spans:
            if merged and st <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], en))
            else:
                merged.append((st, en))
        phrases: List[str] = []
        for st, en in merged[:3]:
            seg_words = orig_words[st:en]
            # Chuyển chữ hoa đầu câu về chữ thường trừ mã viết hoa (MOQ, SKU, USD)
            formatted = [
                w.lower() if (idx == 0 and st == 0 and not w.isupper() and "_" not in w) else w
                for idx, w in enumerate(seg_words)
            ]
            seg_clean = _strip_edge_prepositions(" ".join(formatted))
            if seg_clean:
                phrases.append(seg_clean)
        joined = ", ".join(phrases)
        # Không để lọt số/%/USD vào nhãn chủ đề
        cleaned = _strip_edge_prepositions(re.sub(r"[\d%]+|\bUSD\b", "", joined, flags=re.IGNORECASE).strip(" ,;:"))
        if cleaned:
            return cleaned

    # Fallback: dùng câu hỏi gốc có dấu rút gọn tối đa 60 ký tự
    raw_q = re.sub(r"[\d%]+|\bUSD\b", "", src_text.strip(" ?!."))
    raw_q = _strip_edge_prepositions(re.sub(r"\s+", " ", raw_q).strip(" ,;:"))
    if not raw_q:
        return "nội dung được hỏi"
    if len(raw_q) <= max_fallback:
        return raw_q
    cut = raw_q[: max_fallback - 1]
    sp = cut.rfind(" ")
    if sp > max_fallback // 2:
        cut = cut[:sp]
    return cut.rstrip(" ,;:") + "…"


def build_contract_not_found_answer(
    contract_result: Dict[str, Any],
    user_prompt: str = "",
    reason_override: Optional[str] = None,
) -> str:
    """Mẫu trả lời phía server cho K4 / {khong_tim_thay} / K5 fallback (SERVER_NOT_FOUND)."""
    reason = str(reason_override or contract_result.get("reason") or "NO_RELEVANT_CLAUSE").upper()
    as_of_raw = contract_result.get("as_of")
    as_of_vn = fmt_date(as_of_raw) if as_of_raw else "hiện tại"
    sup_obj = contract_result.get("supplier")
    sup_name = (
        str(sup_obj.get("name") or "").strip()
        if isinstance(sup_obj, dict) and sup_obj.get("name")
        else ""
    )

    if reason == "CONTRACT_NOT_FOUND":
        cno_q = str(contract_result.get("contract_no_query") or "").strip() or "được nêu"
        return f"Không có hợp đồng số «{cno_q}» trong hệ thống."

    if reason == "NO_ACTIVE_CONTRACT":
        ncc = sup_name or "Nhà cung cấp này"
        latest = contract_result.get("latest_contract")
        if isinstance(latest, dict) and latest.get("contract_no"):
            c_no = str(latest["contract_no"])
            if str(latest.get("status") or "").upper() == "NOT_YET_EFFECTIVE" and latest.get("effective_from"):
                return (
                    f"{ncc} không có hợp đồng còn hiệu lực tại ngày {as_of_vn}. "
                    f"Hợp đồng gần nhất {c_no} bắt đầu có hiệu lực từ ngày {fmt_date(latest['effective_from'])}."
                )
            if latest.get("effective_to"):
                return (
                    f"{ncc} không có hợp đồng còn hiệu lực tại ngày {as_of_vn}. "
                    f"Hợp đồng gần nhất {c_no} đã hết hạn ngày {fmt_date(latest['effective_to'])}."
                )
        return f"{ncc} không có hợp đồng còn hiệu lực tại ngày {as_of_vn}."

    if reason == "SUPPLIER_NOT_FOUND":
        sup_q = str(contract_result.get("supplier_query") or "").strip() or _extract_supplier_from_prompt(user_prompt)
        msg = f"Không có nhà cung cấp «{sup_q}» trong hệ thống."
        suggestions = contract_result.get("suggestions") or []
        if suggestions:
            msg += " Các nhà cung cấp cùng nhóm hiện có: " + ", ".join(str(x) for x in suggestions) + "."
        return msg

    if reason == "SUPPLIER_AMBIGUOUS":
        sup_q = str(contract_result.get("supplier_query") or "").strip() or "được nêu"
        cands = contract_result.get("candidates") or []
        names = ", ".join(
            str(c.get("name") or c.get("code") or c) if isinstance(c, dict) else str(c)
            for c in cands
        )
        return f"Có nhiều nhà cung cấp khớp với «{sup_q}». Vui lòng chọn rõ một nhà cung cấp: {names}."

    # Mặc định: NO_RELEVANT_CLAUSE — dùng chữ gốc có dấu của người dùng (P4)
    terms = [str(t) for t in (contract_result.get("topic_terms") or []) if str(t).strip()]
    topic = _extract_accented_topic(user_prompt or str(contract_result.get("query") or ""), terms)
    ncc = sup_name or "các nhà cung cấp"
    return f"Không tìm thấy điều khoản về «{topic}» trong hợp đồng còn hiệu lực của {ncc} tại ngày {as_of_vn}."


def build_contract_overview_answer(
    contract_result: Dict[str, Any],
) -> Tuple[str, List[Dict[str, Any]]]:
    """4E (E2): Mẫu server tổng quan một hợp đồng hoặc phụ lục, kèm trích dẫn mức hợp đồng."""
    ov = contract_result.get("contract_overview") or {}
    cno = str(ov.get("contract_no") or "").strip()
    doc_type = str(ov.get("doc_type") or "CONTRACT").upper()
    parent_no = str(ov.get("parent_contract_no") or "").strip()
    sup_name = str(ov.get("supplier_name") or "").strip()
    eff_from = fmt_date(ov.get("effective_from")) if ov.get("effective_from") else ""
    eff_to = fmt_date(ov.get("effective_to")) if ov.get("effective_to") else ""
    as_of_vn = fmt_date(contract_result.get("as_of")) if contract_result.get("as_of") else ""
    st = str(ov.get("status") or "").upper()

    if st == "EXPIRED":
        status_phrase = f"đã hết hiệu lực ngày {eff_to}" if eff_to else "đã hết hiệu lực"
    elif st == "NOT_YET_EFFECTIVE":
        status_phrase = (
            f"chưa có hiệu lực tại ngày {as_of_vn}, hiệu lực từ {eff_from}"
            if (as_of_vn and eff_from)
            else "chưa có hiệu lực"
        )
    else:
        status_phrase = f"còn hiệu lực tại ngày {as_of_vn}" if as_of_vn else "còn hiệu lực"

    period_txt = f"{eff_from}–{eff_to}" if (eff_from and eff_to) else (f"từ {eff_from}" if eff_from else "")
    parent_note = f" (phụ lục sửa đổi của {parent_no})" if (doc_type == "AMENDMENT" and parent_no) else ""
    lines: List[str] = [
        f"{cno}{parent_note} — {sup_name}, hiệu lực {period_txt} ({status_phrase})."
    ]

    articles = ov.get("articles") or []
    headings = [str(a.get("heading") or f"Điều {a.get('article_no')}").strip() for a in articles if isinstance(a, dict)]
    sku_cnt = int(ov.get("appendix_sku_count") or 0)
    if headings:
        if sku_cnt > 0:
            headings.append(f"Phụ lục 01 (giá trần {sku_cnt} mã hàng)")
        lines.append(f"Gồm {len(articles)} điều: " + "; ".join(headings) + ".")
    elif sku_cnt > 0:
        lines.append(f"Phụ lục 01 (giá trần {sku_cnt} mã hàng).")

    amendments = ov.get("amendments") or []
    if amendments:
        am_parts: List[str] = []
        for am in amendments:
            if not isinstance(am, dict):
                continue
            a_no = str(am.get("contract_no") or "").strip()
            a_from = fmt_date(am.get("effective_from")) if am.get("effective_from") else ""
            a_st = str(am.get("status") or "").upper()
            if a_st == "ACTIVE":
                a_lbl = "còn hiệu lực"
            elif a_st == "NOT_YET_EFFECTIVE":
                a_lbl = "chưa có hiệu lực"
            else:
                a_lbl = "đã hết hiệu lực"
            eff_part = f" hiệu lực từ {a_from}" if a_from else ""
            am_parts.append(f"{a_no}{eff_part} ({a_lbl})")
        if am_parts:
            lines.append("Phụ lục sửa đổi: " + "; ".join(am_parts) + ".")

    example_target = sup_name or cno
    lines.append(
        f'Xem toàn văn tại trang Hồ sơ hợp đồng. Bạn có thể hỏi cụ thể, ví dụ: "phạt giao trễ của {example_target} là bao nhiêu?"'
    )

    citations = [{
        "label": "hd_1",
        "chunk_id": None,
        "contract_id": ov.get("contract_id"),
        "contract_no": cno,
        "doc_type": doc_type,
        "effective_from": ov.get("effective_from"),
        "clause_ref": "Tổng quan phụ lục" if doc_type == "AMENDMENT" else "Tổng quan hợp đồng",
        "page_start": None,
    }]
    return "\n".join(lines), citations


def build_contract_list_answer(contract_result: Dict[str, Any]) -> str:
    """4E (E3.1–E3.2): Bảng chữ dựng từ máy chủ liệt kê hợp đồng gốc, phụ lục và tình trạng tại ngày xét."""
    cl_data = contract_result.get("contract_list") or {}
    as_of_vn = fmt_date(contract_result.get("as_of")) if contract_result.get("as_of") else "hiện tại"
    flt = str(cl_data.get("filter") or "ALL").upper()
    exp_days = int(cl_data.get("expiring_soon_days") or 90)
    items = cl_data.get("contracts") or []

    if not items:
        if flt == "EXPIRING_SOON":
            active_cnt = int(cl_data.get("active_count") or 0)
            soonest = fmt_date(cl_data.get("soonest_active_expiry")) if cl_data.get("soonest_active_expiry") else ""
            soonest_days = cl_data.get("soonest_active_days_remaining")
            tail = (
                f" (hiện có {active_cnt} hợp đồng còn hiệu lực, hạn gần nhất là ngày {soonest}, còn {soonest_days} ngày)"
                if (active_cnt > 0 and soonest and soonest_days is not None)
                else ""
            )
            return f"Không có hợp đồng nào sắp hết hạn trong vòng {exp_days} ngày tính từ ngày {as_of_vn}{tail}."
        if flt == "EXPIRED":
            return f"Không có hợp đồng nào đã hết hiệu lực tại ngày {as_of_vn}."
        if flt == "ACTIVE":
            return f"Không có hợp đồng nào còn hiệu lực tại ngày {as_of_vn}."
        return f"Hiện chưa có hợp đồng nào trong hệ thống tại ngày {as_of_vn}."

    total_amends = sum(len(it.get("amendments") or []) for it in items if isinstance(it, dict))
    if flt == "EXPIRED":
        header = f"Các hợp đồng đã hết hiệu lực tại ngày {as_of_vn} ({len(items)} hợp đồng):"
    elif flt == "ACTIVE":
        amend_note = f", {total_amends} phụ lục" if total_amends else ""
        header = f"Các hợp đồng còn hiệu lực tại ngày {as_of_vn} ({len(items)} hợp đồng gốc{amend_note}):"
    elif flt == "EXPIRING_SOON":
        header = f"Các hợp đồng sắp hết hạn trong vòng {exp_days} ngày tính từ ngày {as_of_vn} ({len(items)} hợp đồng):"
    else:
        amend_note = f", {total_amends} phụ lục" if total_amends else ""
        header = f"Danh sách hợp đồng tại ngày {as_of_vn} ({len(items)} hợp đồng gốc{amend_note}):"

    lines: List[str] = [header]
    for it in items:
        if not isinstance(it, dict):
            continue
        cno = str(it.get("contract_no") or "")
        sup = str(it.get("supplier_name") or "")
        ef = fmt_date(it.get("effective_from")) if it.get("effective_from") else ""
        et = fmt_date(it.get("effective_to")) if it.get("effective_to") else ""
        period = f"{ef}–{et}" if (ef and et) else (f"từ {ef}" if ef else "")
        st = str(it.get("status") or "").upper()
        if st == "ACTIVE":
            dr = it.get("days_remaining")
            st_txt = f"Còn hiệu lực (còn {dr} ngày)" if dr is not None else "Còn hiệu lực"
        elif st == "EXPIRED":
            st_txt = f"Đã hết hiệu lực ({et})" if et else "Đã hết hiệu lực"
        else:
            st_txt = f"Chưa có hiệu lực (từ {ef})" if ef else "Chưa có hiệu lực"
        lines.append(f"- {cno} | {sup} | {period} | {st_txt}")
        for am in it.get("amendments") or []:
            if not isinstance(am, dict):
                continue
            a_no = str(am.get("contract_no") or "")
            a_ef = fmt_date(am.get("effective_from")) if am.get("effective_from") else ""
            a_et = fmt_date(am.get("effective_to")) if am.get("effective_to") else ""
            a_period = f"{a_ef}–{a_et}" if (a_ef and a_et) else (f"từ {a_ef}" if a_ef else "")
            a_st = str(am.get("status") or "").upper()
            if a_st == "ACTIVE":
                a_txt = "Còn hiệu lực"
            elif a_st == "EXPIRED":
                a_txt = f"Đã hết hiệu lực ({a_et})" if a_et else "Đã hết hiệu lực"
            else:
                a_txt = f"Chưa có hiệu lực (từ {a_ef})" if a_ef else "Chưa có hiệu lực"
            lines.append(f"  + Phụ lục {a_no} | {a_period} | {a_txt}")
    return "\n".join(lines)


def build_contract_compare_unsupported_answer() -> str:
    """4E (E3.3): Mẫu hướng dẫn phạm vi cho câu hỏi so sánh giá trị điều khoản giữa nhiều hợp đồng."""
    return (
        'Agent trả lời điều khoản theo từng NCC hoặc từng hợp đồng; hãy nêu rõ NCC hoặc số hợp đồng cần xem, '
        'ví dụ: "Phạt giao trễ của NCC giao nhanh (FOODS) là bao nhiêu?" hoặc "HĐ-2016/HOUS-BAL phạt giao trễ tối đa bao nhiêu?".'
    )


def build_contract_evaluative_unsupported_answer() -> str:
    """4F (F2.2): Mẫu hướng dẫn phạm vi cho câu hỏi đánh giá rủi ro hoặc xếp hạng hợp đồng."""
    return (
        'Agent chưa chấm mức rủi ro hay xếp hạng hợp đồng. Bạn có thể hỏi: '
        '«hợp đồng nào sắp hết hạn», «hợp đồng nào đã hết hiệu lực», hoặc '
        '«Đối chiếu hợp đồng NCC giao nhanh (FOODS): có giao đúng hạn như cam kết không?» (mục kiểm toán).'
    )


def ensure_contract_status_prefix(
    answer: str,
    contract_result: Dict[str, Any],
) -> str:
    """4E (E1.3): Khi người dùng nêu đích danh hợp đồng đã hết/chưa có hiệu lực, bảo đảm câu trả lời nêu rõ tình trạng trước nội dung."""
    tc = contract_result.get("target_contract")
    if not isinstance(tc, dict) or not answer:
        return answer
    st = str(tc.get("status") or "").upper()
    if st not in ("EXPIRED", "NOT_YET_EFFECTIVE"):
        return answer
    cno = str(tc.get("contract_no") or "").strip()
    if not cno:
        return answer
    norm_ans = _strip_accents_lower(answer)
    if st == "EXPIRED":
        eff_to_vn = fmt_date(tc.get("effective_to")) if tc.get("effective_to") else ""
        has_status = ("het hieu luc" in norm_ans or "het han" in norm_ans) and (not eff_to_vn or eff_to_vn in answer)
        if has_status:
            return answer
        prefix = f"{cno} đã hết hiệu lực ngày {eff_to_vn}. " if eff_to_vn else f"{cno} đã hết hiệu lực. "
        return prefix + answer
    eff_from_vn = fmt_date(tc.get("effective_from")) if tc.get("effective_from") else ""
    as_of_vn = fmt_date(contract_result.get("as_of")) if contract_result.get("as_of") else ""
    has_status = "chua co hieu luc" in norm_ans and (not eff_from_vn or eff_from_vn in answer)
    if has_status:
        return answer
    if eff_from_vn and as_of_vn:
        prefix = f"{cno} chưa có hiệu lực tại ngày {as_of_vn} (hiệu lực từ ngày {eff_from_vn}). "
    elif eff_from_vn:
        prefix = f"{cno} chưa có hiệu lực (hiệu lực từ ngày {eff_from_vn}). "
    else:
        prefix = f"{cno} chưa có hiệu lực. "
    return prefix + answer


def _extract_contract_number_tokens(text: str) -> set[str]:
    """
    Trích số nguyên, số thập phân, phần trăm và ngày tháng sau chuẩn hóa (K2):
    '0,5%' <-> '0.5 %', '5 ngày' <-> '5', '2016-07-01' <-> '01/07/2016'.
    Bỏ qua ô {dk_n.*}, mã SKU, mã kho, mã NCC và số hợp đồng/phụ lục.
    """
    s = _SLOT_RE.sub(" ", text or "")
    for pat in _ALLOWED_ID_RES:
        s = pat.sub(" ", s)
    s = _CONTRACT_NO_RE.sub(" ", s)
    s = re.sub(r"\bSUP_[A-Z0-9_]+\b", " ", s, flags=re.IGNORECASE)

    tokens: set[str] = set()

    def _sub_vn_date(m: re.Match) -> str:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        tokens.add(f"date:{d:02d}/{mo:02d}/{y:04d}")
        return " "

    def _sub_iso_date(m: re.Match) -> str:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        tokens.add(f"date:{d:02d}/{mo:02d}/{y:04d}")
        return " "

    s = _DATE_VN_RE.sub(_sub_vn_date, s)
    s = _DATE_ISO_RE.sub(_sub_iso_date, s)

    def _sub_pct(m: re.Match) -> str:
        norm = _norm_num_token(m.group(1))
        if norm:
            tokens.add(f"pct:{norm}")
        return " "

    s = _PCT_RE.sub(_sub_pct, s)

    for m in re.finditer(r"(?<![A-Za-z0-9_])\d+(?:[.,]\d+)*(?![A-Za-z0-9_])", s):
        norm = _norm_num_token(m.group(0))
        if norm:
            tokens.add(f"num:{norm}")

    return tokens


def _date_meta_tokens(val: Any) -> set[str]:
    d = _parse_date_value(val)
    if d is None:
        return set()
    return {f"date:{d.day:02d}/{d.month:02d}/{d.year:04d}", f"num:{d.year:04d}"}


_POLARITY_MARKERS: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (("khong", "duoc"), "NEG"),
    (("khong", "co"), "NEG"),
    (("chua",), "NEG"),
    (("khong",), "NEG"),
    (("da",), "POS"),
    (("co",), "POS"),
    (("duoc",), "POS"),
)
_SKU_STRICT_RE = re.compile(r"\b[A-Z]+_\d+_\d{3}\b")


def _extract_polarity_clauses(text: str) -> List[Tuple[str, str, List[str]]]:
    """Tách từng vế câu (theo dấu câu) thành các cụm (polarity, marker_str, tail_words)."""
    cleaned = _SLOT_RE.sub(" ", text or "")
    segments = [s.strip() for s in re.split(r"[,.;:!?\n()«»]+", cleaned) if s.strip()]
    out: List[Tuple[str, str, List[str]]] = []
    marker_heads = {m[0] for m, _ in _POLARITY_MARKERS}
    for seg in segments:
        words = re.findall(r"[a-z0-9]+", _strip_accents_lower(seg))
        i = 0
        while i < len(words):
            matched_len = 0
            matched_pol = ""
            matched_lbl = ""
            for m_toks, pol in _POLARITY_MARKERS:
                ml = len(m_toks)
                if words[i : i + ml] == list(m_toks):
                    # 'tối đa' (toi da) và 'không quá' (khong qua) là cụm mức trần đồng nghĩa, không phải cực tính đã/không
                    if m_toks == ("da",) and i > 0 and words[i - 1] == "toi":
                        continue
                    if m_toks == ("khong",) and i + 1 < len(words) and words[i + 1] == "qua":
                        continue
                    matched_len = ml
                    matched_pol = pol
                    matched_lbl = " ".join(m_toks)
                    break
            if matched_len:
                # Thu thập các từ ngay sau dấu, dừng khi gặp dấu cực tính khác
                tail: List[str] = []
                j = i + matched_len
                while j < len(words) and len(tail) < 10:
                    if words[j] in marker_heads and any(
                        words[j : j + len(mt)] == list(mt) for mt, _ in _POLARITY_MARKERS
                    ):
                        break
                    tail.append(words[j])
                    j += 1
                if len(tail) >= 2:
                    out.append((matched_pol, matched_lbl, tail))
                i += matched_len
            else:
                i += 1
    return out


def _phrase_matches_tail(phrase: List[str], target_tail: List[str], max_gap: int = 2) -> bool:
    """Khớp chuỗi 2–4 từ vào phần sau dấu của đoạn trích, cho phép xen tối đa max_gap từ (P1)."""
    if not phrase or not target_tail:
        return False
    # Từ đầu tiên của cụm phải xuất hiện trong 2 vị trí đầu của target_tail
    for start_pos in range(min(2, len(target_tail))):
        if target_tail[start_pos] != phrase[0]:
            continue
        pos = start_pos
        gap_used = 0
        ok = True
        for tok in phrase[1:]:
            found_at = -1
            limit = min(len(target_tail), pos + 1 + (max_gap - gap_used) + 1)
            for nxt in range(pos + 1, limit):
                if target_tail[nxt] == tok:
                    found_at = nxt
                    break
            if found_at == -1:
                ok = False
                break
            gap_used += found_at - pos - 1
            pos = found_at
        if ok:
            return True
    return False


def polarity_conflicts(answer: str, cited_texts: List[str]) -> List[str]:
    """
    K6 (P1): Phát hiện câu trả lời ngược nghĩa với đoạn được trích theo từng cụm <dấu> + 2–4 từ.
    Không chặn khi đoạn trích có cả 2 dấu cho 2 cụm khác nhau (vd đã bao gồm vận chuyển, chưa bao gồm thuế GTGT).
    """
    ans_items = _extract_polarity_clauses(answer)
    if not ans_items or not cited_texts:
        return []
    cited_items: List[Tuple[str, str, List[str]]] = []
    for ct in cited_texts:
        cited_items.extend(_extract_polarity_clauses(ct))
    if not cited_items:
        return []

    conflicts: List[str] = []
    for ans_pol, ans_marker, ans_tail in ans_items:
        opp_pol = "POS" if ans_pol == "NEG" else "NEG"
        max_k = min(4, len(ans_tail))
        # Chọn cụm dài nhất khớp cùng cực hoặc ngược cực (ưu tiên cụm 3–4 từ, tránh khớp giả ở 2 từ chung như 'bao gom')
        matched_same_len = 0
        matched_opp_phrase: Optional[Tuple[int, str, str]] = None
        for k in range(max_k, 1, -1):
            phrase = ans_tail[:k]
            if any(c_pol == ans_pol and _phrase_matches_tail(phrase, c_tail) for c_pol, _, c_tail in cited_items):
                matched_same_len = max(matched_same_len, k)
            if matched_opp_phrase is None:
                for c_pol, c_marker, c_tail in cited_items:
                    if c_pol == opp_pol and _phrase_matches_tail(phrase, c_tail):
                        matched_opp_phrase = (k, c_marker, " ".join(phrase))
                        break
        # Chỉ báo K6 khi cụm ngược cực dài hơn mọi khớp cùng cực (đảm bảo không chặn nhầm 'chưa bao gồm thuế GTGT')
        if matched_opp_phrase is not None and matched_opp_phrase[0] > matched_same_len:
            _, c_marker, p_txt = matched_opp_phrase
            conflicts.append(f"'{ans_marker} {p_txt}' ngược với '{c_marker} {p_txt}' trong đoạn trích")
    return list(dict.fromkeys(conflicts))


def find_foreign_skus(answer: str, user_prompt: str, cited_texts: List[str]) -> List[str]:
    """K7 (P2): Trả về các mã SKU dạng [A-Z]+_\\d_\\d{3} trong answer không có trong câu hỏi và đoạn trích."""
    skus = list(dict.fromkeys(_SKU_STRICT_RE.findall(_SLOT_RE.sub(" ", answer or ""))))
    if not skus:
        return []
    prompt_norm = re.sub(r"[\s-]+", "_", (user_prompt or "").upper())
    cited_blob = " ".join(cited_texts).upper()
    return [sku for sku in skus if sku not in prompt_norm and sku not in cited_blob]


_CAP_PCT_RE = re.compile(
    r"\b(?:toi\s+da|khong\s+qua)\s+(?:la\s+|den\s+)?(\d+(?:[.,]\d+)?)\s*(?:%|phan\s+tram)",
    re.IGNORECASE,
)


def cap_rate_conflicts(answer: str, cited_texts: List[str]) -> List[str]:
    """K9 (Fix 15 B3.4): Câu trả lời ghi 'tối đa X%' trong khi đoạn trích ghi 'không quá / tối đa Y%' với Y != X."""
    if not answer or not cited_texts:
        return []
    cited_caps: set[str] = set()
    for ct in cited_texts:
        for m in _CAP_PCT_RE.finditer(_strip_accents_lower(ct)):
            norm = _norm_num_token(m.group(1))
            if norm:
                cited_caps.add(norm)
    if not cited_caps:
        return []
    ans_clean = _strip_accents_lower(_SLOT_RE.sub(" ", answer))
    conflicts: List[str] = []
    for m in _CAP_PCT_RE.finditer(ans_clean):
        x_norm = _norm_num_token(m.group(1))
        if x_norm and x_norm not in cited_caps:
            conflicts.append(
                f"câu trả lời ghi tối đa {m.group(1)}% nhưng đoạn trích ghi mức tối đa/không quá {', '.join(sorted(cited_caps))}%"
            )
    return list(dict.fromkeys(conflicts))


_K10_NEG_PHRASES = (
    "khong de cap",
    "khong duoc de cap",
    "khong quy dinh",
    "khong duoc quy dinh",
    "khong yeu cau",
    "khong co dieu khoan",
    "khong noi den",
    "khong co thong tin",
)


def question_asks_amendment(prompt: str) -> bool:
    """Fix 2B (S5): Hàm dùng chung cho K11 (validator) và amend_block (prompt) kiểm câu hỏi có hỏi về phụ lục/sửa đổi."""
    p_norm = _strip_accents_lower(prompt or "")
    return any(k in p_norm for k in ("phu luc", "sua doi", "thay doi", "dieu chinh"))


def _is_k10_unrelated_negative(
    raw_answer: str,
    cited_labels: List[str],
    clause_by_label: Dict[str, Dict[str, Any]],
    contract_result: Dict[str, Any],
    user_prompt: str = "",
) -> bool:
    """K10 (Fix 15B S4 + Fix 2B S4): Câu phủ định chủ đề kèm trích dẫn chưa phủ đủ topic_terms."""
    if not cited_labels or contract_result.get("partial_topic_coverage"):
        return False
    norm_ans = _strip_accents_lower(_SLOT_RE.sub(" ", raw_answer or ""))
    if not any(p in norm_ans for p in _K10_NEG_PHRASES):
        return False

    from backend.agent.tools.contract_clauses import (
        _has_vietnamese_diacritics,
        extract_topic_terms,
        is_topic_covered,
    )

    topic_terms = [str(t) for t in (contract_result.get("topic_terms") or []) if str(t).strip()]
    if not topic_terms and user_prompt:
        try:
            sup_obj = contract_result.get("supplier")
            sup_name = sup_obj.get("name") if isinstance(sup_obj, dict) else None
            topic_terms = extract_topic_terms(user_prompt, supplier_name=sup_name)
        except Exception:
            topic_terms = []
    if not topic_terms:
        return False

    cited_objs = [clause_by_label[lbl] for lbl in cited_labels if lbl in clause_by_label]
    if not cited_objs:
        return False
    q_acc = contract_result.get("query_has_accents")
    if q_acc is None and user_prompt:
        q_acc = _has_vietnamese_diacritics(user_prompt)
    return not is_topic_covered(cited_objs, topic_terms, query_has_accents=q_acc)


def validate_contract_answer(
    raw_answer: str,
    contract_result: Dict[str, Any],
    slots: Dict[str, Dict[str, str]],
    has_created_pr: bool = False,
    user_prompt: str = "",
) -> Tuple[List[str], bool]:
    """
    Kiểm tra câu trả lời hợp đồng theo 13B (A1–A3) + K1, K2, K3, K5, K6, K7, K8 và {khong_tim_thay}.
    Trả về (errors, is_not_found_slot).
    """
    txt = (raw_answer or "").strip()
    if not txt:
        return ["Câu trả lời rỗng."], False

    if "{khong_tim_thay}" in txt and not _DK_SLOT_RE.search(txt):
        if (contract_result.get("amendment_changes") or []) and "phu luc" in _strip_accents_lower(user_prompt or ""):
            return [
                "K8: Hệ thống đã tìm thấy phụ lục sửa đổi; KHÔNG viết {khong_tim_thay}. Hãy dùng ô {phu_luc.thay_doi} kèm {dk_1.nguon} để trả lời."
            ], False
        return [], True
    # Nếu mô hình vừa trả lời đầy đủ có {dk_n.nguon} vừa chèn thừa {khong_tim_thay}, bỏ token thừa để kiểm tiếp
    if "{khong_tim_thay}" in txt:
        txt = txt.replace("{khong_tim_thay}", "").strip()

    errors: List[str] = []
    errors.extend(validate_answer_safety_rules(txt, has_created_pr=has_created_pr))
    rendered_c_preview, _ = render_slot_answer(txt, slots)
    errors.extend(validate_duplicate_word_or_cause(rendered_c_preview))

    # Chặn câu trả lời chỉ ghi mỗi tên ô trích dẫn mà không viết câu trả lời tiếng Việt (cho phép kèm {phu_luc.thay_doi})
    prose_only = re.sub(r"[\s,.;:()\-–—]+", " ", _SLOT_RE.sub(" ", txt)).strip()
    if len(prose_only) < 8 and "{phu_luc.thay_doi}" not in txt:
        errors.append("Câu trả lời quá ngắn hoặc chỉ ghi tên ô trích dẫn; hãy viết câu tiếng Việt nêu rõ nội dung trả lời kèm {dk_n.nguon}.")

    found_slots = _SLOT_RE.findall(txt)
    unknown = [s for s in found_slots if s not in slots]
    if unknown:
        errors.append(
            "Dùng ô không có trong danh mục phiên: " + ", ".join(f"{{{u}}}" for u in dict.fromkeys(unknown))
        )
    leftover = _SLOT_RE.sub("", txt)
    if "{" in leftover or "}" in leftover:
        errors.append("Có dấu ngoặc nhọn '{' hoặc '}' không đóng mở hợp lệ.")

    # A3: không dùng VND / kg nếu không có trong đoạn hợp đồng
    clauses = contract_result.get("clauses") or []
    clause_by_label = {
        str(cl.get("label") or f"dk_{i}"): cl
        for i, cl in enumerate(clauses, start=1)
        if isinstance(cl, dict)
    }
    if _FORBIDDEN_UNIT_GLOBAL_RE.search(txt):
        all_clause_text = " ".join(str(c.get("text") or "") for c in clauses)
        if not _FORBIDDEN_UNIT_GLOBAL_RE.search(all_clause_text):
            errors.append("UNIT_AFTER_SLOT: Không dùng đơn vị VND hay kg khi hợp đồng không có.")

    nguon_labels = [
        m.group(1) for m in _DK_SLOT_RE.finditer(txt)
        if m.group(2) == "nguon" and f"{m.group(1)}.nguon" in slots
    ]
    cited_labels = list(dict.fromkeys(
        m.group(1) for m in _DK_SLOT_RE.finditer(txt)
        if f"{m.group(1)}.nguon" in slots
    ))

    # K10 (Fix 15B S4): Phủ định chủ đề kèm trích dẫn không chứa từ chủ đề -> chuyển thẳng SERVER_NOT_FOUND
    if _is_k10_unrelated_negative(txt, cited_labels, clause_by_label, contract_result, user_prompt):
        return [
            "K10: Câu trả lời phủ định chủ đề nhưng không đoạn được trích nào chứa từ chủ đề của câu hỏi; chuyển thẳng sang mẫu không tìm thấy."
        ], True

    # S5 (Fix 15B): Một ô dùng >= 2 lần -> DUPLICATE_SLOT; tối đa 3 trích dẫn {dk_n.nguon}
    dup_slots = [s for s in dict.fromkeys(found_slots) if found_slots.count(s) >= 2]
    if dup_slots:
        errors.append(
            "DUPLICATE_SLOT: Mỗi ô chỉ được dùng tối đa 1 lần (bị lặp: "
            + ", ".join(f"{{{s}}}" for s in dup_slots)
            + ")."
        )
    if len(dict.fromkeys(nguon_labels)) > 3:
        errors.append(
            f"TOO_MANY_CITATIONS: Chỉ được trích tối đa 3 đoạn {{dk_n.nguon}} liên quan nhất (đã trích {len(dict.fromkeys(nguon_labels))})."
        )

    answer_nums = _extract_contract_number_tokens(txt)
    amend_changes = contract_result.get("amendment_changes") or []

    # K1: found=True phải có ít nhất một {dk_n.nguon} hợp lệ
    if contract_result.get("found") and not nguon_labels:
        errors.append("K1: Câu trả lời phải có ít nhất một trích dẫn {dk_n.nguon} từ các đoạn đã tìm được.")

    # K2: Mọi con số mô hình viết ra phải có trong text của đoạn được trích dẫn (hoặc amendment_changes theo P3)
    k2_bad_nums: List[str] = []
    if cited_labels and answer_nums:
        allowed_nums: set[str] = set()
        allowed_nums.update(_date_meta_tokens(contract_result.get("as_of")))
        tc_meta = contract_result.get("target_contract")
        if isinstance(tc_meta, dict):
            allowed_nums.update(_date_meta_tokens(tc_meta.get("effective_from")))
            allowed_nums.update(_date_meta_tokens(tc_meta.get("effective_to")))
        for lbl in cited_labels:
            cl = clause_by_label.get(lbl)
            if not cl:
                continue
            allowed_nums.update(_extract_contract_number_tokens(str(cl.get("text") or "")))
            allowed_nums.update(_date_meta_tokens(cl.get("effective_from")))
            allowed_nums.update(_date_meta_tokens(cl.get("effective_to")))
            pa = cl.get("pending_amendment")
            if isinstance(pa, dict):
                allowed_nums.update(_extract_contract_number_tokens(str(pa.get("text_moi") or "")))
                allowed_nums.update(_date_meta_tokens(pa.get("effective_from")))
        for ch in amend_changes:
            if isinstance(ch, dict):
                allowed_nums.update(_extract_contract_number_tokens(str(ch.get("new_text") or "")))
                allowed_nums.update(_extract_contract_number_tokens(str(ch.get("target_clause_no") or "")))
                allowed_nums.update(_date_meta_tokens(ch.get("effective_from")))

        k2_bad_nums = sorted(answer_nums - allowed_nums)
        if k2_bad_nums:
            errors.append("K2: Có con số không xuất hiện trong đoạn được trích dẫn: " + ", ".join(k2_bad_nums))

    # K5 (R5.2b + Fix 2B S4 + 4D-1 D2): topic_covered=False (hoặc đoạn được trích chưa phủ đủ từ chủ đề bắt buộc) mà vẫn trả lời có con số
    is_partial_cov = bool(contract_result.get("partial_topic_coverage"))
    topic_terms_k5 = [
        str(t)
        for t in (
            (contract_result.get("covered_subtopic_terms") if is_partial_cov else contract_result.get("topic_terms"))
            or []
        )
        if str(t).strip()
    ]
    uncovered_k5 = [str(t) for t in (contract_result.get("uncovered_topic_terms") or []) if str(t).strip()]
    topic_covered_k5 = True if is_partial_cov else bool(contract_result.get("topic_covered", True))
    if topic_covered_k5 and cited_labels and topic_terms_k5 and not amend_changes and not k2_bad_nums:
        from backend.agent.tools.contract_clauses import _has_vietnamese_diacritics, uncovered_topic_terms

        cited_objs_k5 = [clause_by_label[lbl] for lbl in cited_labels if lbl in clause_by_label]
        q_acc_k5 = contract_result.get("query_has_accents")
        if q_acc_k5 is None and user_prompt:
            q_acc_k5 = _has_vietnamese_diacritics(user_prompt)
        if cited_objs_k5:
            missing_k5 = uncovered_topic_terms(cited_objs_k5, topic_terms_k5, query_has_accents=q_acc_k5)
            if missing_k5:
                topic_covered_k5 = False
                uncovered_k5 = missing_k5

    if not topic_covered_k5 and answer_nums:
        terms_txt = ", ".join(uncovered_k5 or topic_terms_k5)
        errors.append(
            f"K5: Các đoạn được trích chưa phủ đủ các từ chủ đề ({terms_txt}). Không được nêu con số suy diễn; nếu không có điều khoản nói trực tiếp, chỉ viết {{khong_tim_thay}}."
        )
    if is_partial_cov:
        norm_partial = _strip_accents_lower(txt)
        if not any(p in norm_partial for p in (_K10_NEG_PHRASES + ("khong tim thay", "khong thay"))):
            miss_sub = ", ".join(str(t) for t in (contract_result.get("uncovered_subtopic_terms") or []))
            errors.append(
                f"PARTIAL_MISSING_NOTE: Câu hỏi có ý không có trong hợp đồng ({miss_sub}). Hãy trả lời phần đã tìm thấy kèm {{dk_n.nguon}} và nói rõ không tìm thấy điều khoản về ({miss_sub})."
            )

    # 4G2 (H3.1): Câu hỏi nhiều ý có >= 2 đoạn phủ riêng từng ý -> bắt buộc trích đủ các đoạn tương ứng
    sub_best_lbls = [
        str(lbl) for lbl in (contract_result.get("subtopic_best_labels") or [])
        if f"{lbl}.nguon" in slots
    ]
    if (
        len(sub_best_lbls) >= 2
        and bool(contract_result.get("topic_covered", False))
        and not is_partial_cov
        and not amend_changes
    ):
        missing_sub_lbls = [lbl for lbl in sub_best_lbls if lbl not in nguon_labels]
        if missing_sub_lbls:
            miss_slots = ", ".join(f"{{{lbl}.nguon}}" for lbl in missing_sub_lbls)
            all_slots = ", ".join(f"{{{lbl}.nguon}}" for lbl in sub_best_lbls)
            errors.append(
                f"MULTI_TOPIC_INCOMPLETE: Câu hỏi gồm nhiều ý và đã tìm đủ đoạn tương ứng nhưng thiếu trích dẫn {miss_slots}. "
                f"Hãy trả lời đầy đủ tất cả các ý, kèm đủ {all_slots}."
            )

    # K3: Đoạn đứng đầu có supersedes phải trích đoạn đó và không chỉ nêu số cũ; pending_amendment phải kèm ngày hiệu lực
    if clauses and isinstance(clauses[0], dict) and isinstance(clauses[0].get("supersedes"), dict):
        dk1 = clauses[0]
        dk1_lbl = str(dk1.get("label") or "dk_1")
        if dk1_lbl not in nguon_labels:
            errors.append(
                f"K3: Đoạn đứng đầu {{{dk1_lbl}.nguon}} là phụ lục đang có hiệu lực thay thế điều khoản cũ, bắt buộc phải trích {{{dk1_lbl}.nguon}}."
            )
        new_nums = _extract_contract_number_tokens(str(dk1.get("text") or ""))
        old_nums = _extract_contract_number_tokens(str(dk1["supersedes"].get("text_cu") or ""))
        old_only = old_nums - new_nums
        new_only = new_nums - old_nums
        if old_only and (answer_nums & old_only) and not (answer_nums & new_only):
            errors.append(
                "K3: Câu trả lời chỉ nêu số cũ đã bị phụ lục thay thế; bắt buộc nêu mức mới đang có hiệu lực từ phụ lục."
            )

    for lbl in cited_labels:
        cl = clause_by_label.get(lbl)
        if not cl or not isinstance(cl.get("pending_amendment"), dict):
            continue
        pa = cl["pending_amendment"]
        pa_text = str(pa.get("text_moi") or "")
        if not pa_text:
            continue
        base_nums = _extract_contract_number_tokens(str(cl.get("text") or ""))
        pa_nums = _extract_contract_number_tokens(pa_text)
        pa_only = pa_nums - base_nums
        if pa_only and (answer_nums & pa_only):
            eff_iso = str(pa.get("effective_from") or "")
            eff_vn = fmt_date(eff_iso) if eff_iso else ""
            eff_tok = f"date:{eff_vn}" if eff_vn else ""
            if eff_vn and eff_tok not in answer_nums and eff_vn not in txt and eff_iso not in txt:
                errors.append(
                    f"K3: Khi nhắc mức mới từ phụ lục chưa có hiệu lực, bắt buộc phải kèm ngày hiệu lực {eff_vn}."
                )

    cited_texts = [
        str(clause_by_label[lbl].get("text") or "")
        for lbl in cited_labels
        if lbl in clause_by_label
    ]
    for ch in amend_changes:
        if isinstance(ch, dict) and ch.get("new_text"):
            cited_texts.append(str(ch["new_text"]))

    # K6 (P1): Ngược nghĩa khẳng định / phủ định với đoạn trích
    if cited_texts:
        pol_errs = polarity_conflicts(txt, cited_texts)
        if pol_errs:
            errors.append("K6: Câu trả lời ngược nghĩa với đoạn trích: " + "; ".join(pol_errs))

    # K7 (P2): Gắn mã SKU lạ không có trong câu hỏi và đoạn được trích
    foreign_skus = find_foreign_skus(txt, user_prompt, cited_texts)
    if foreign_skus:
        errors.append(
            "K7: Không được gắn mã SKU không có trong câu hỏi hay đoạn trích: " + ", ".join(foreign_skus)
        )

    # K8 (P3 + Fix 15 B3.3 + Fix 15B): Có amendment_changes nhưng phủ nhận phụ lục hoặc bỏ qua {phu_luc.thay_doi} khi hỏi về phụ lục
    if amend_changes:
        norm_ans = _strip_accents_lower(txt)
        if ("khong sua doi" in norm_ans and ("bat ky" in norm_ans or "nao" in norm_ans)) or (
            "khong co phu luc" in norm_ans
        ):
            errors.append(
                "K8: Phụ lục CÓ nội dung sửa đổi trong hệ thống; hãy dùng ô {phu_luc.thay_doi} để nêu đầy đủ các khoản sửa đổi."
            )
        elif (
            "phu_luc.thay_doi" in slots
            and "phu luc" in _strip_accents_lower(user_prompt or "")
            and "phu_luc.thay_doi" not in found_slots
        ):
            errors.append(
                "K8: Câu hỏi hỏi về phụ lục và hệ thống đã tổng hợp đủ nội dung trong ô {phu_luc.thay_doi}; bắt buộc dùng ô {phu_luc.thay_doi} (1 lần) kèm {dk_1.nguon}."
            )

    # K9 (Fix 15 B3.4): Nhầm mức trần (không quá / tối đa Y%) với mức mỗi ngày (X%)
    if cited_texts:
        cap_errs = cap_rate_conflicts(txt, cited_texts)
        if cap_errs:
            errors.append("K9: Nhầm mức trần với mức mỗi ngày: " + "; ".join(cap_errs))

    # K11 (RAG 2 Phần 0.2 + Fix 2B S5): Câu hỏi không nhắc phụ lục/sửa đổi/thay đổi/điều chỉnh, đoạn hạng 1 có topic_hits,
    # nhưng câu trả lời chỉ trích phụ lục sửa một khoản khác khoản của đoạn hạng 1.
    asks_amend_k11 = question_asks_amendment(user_prompt)
    if (
        not asks_amend_k11
        and clauses
        and isinstance(clauses[0], dict)
        and str(clauses[0].get("doc_type") or "").upper() != "AMENDMENT"
        and clauses[0].get("topic_hits")
        and cited_labels
    ):
        dk1 = clauses[0]
        dk1_lbl = str(dk1.get("label") or "dk_1")
        dk1_cno = str(dk1.get("clause_no") or "").strip()
        if dk1_lbl not in cited_labels and dk1_cno:
            cited_objs = [clause_by_label[lbl] for lbl in cited_labels if lbl in clause_by_label]
            if cited_objs and all(str(co.get("doc_type") or "").upper() == "AMENDMENT" for co in cited_objs):
                targets: List[str] = []
                for co in cited_objs:
                    sup_o = co.get("supersedes")
                    t_no = str(sup_o.get("clause_no") or "").strip() if isinstance(sup_o, dict) else ""
                    if not t_no:
                        t_no = str(co.get("target_clause_no") or "").strip()
                    if not t_no:
                        m_t = re.search(
                            r"(?:sửa(?:\s+đổi)?|sua(?:\s+doi)?)\s+(?:khoản|khoan)\s+(\d+(?:\.\d+)?)",
                            f"{co.get('clause_ref') or ''} {co.get('text') or ''}",
                            re.IGNORECASE,
                        )
                        if m_t:
                            t_no = m_t.group(1)
                    targets.append(t_no)
                if all(t and t != dk1_cno for t in targets):
                    errors.append(
                        f"K11: Câu hỏi không hỏi về phụ lục/sửa đổi và đoạn hạng 1 {{{dk1_lbl}.nguon}} (Khoản {dk1_cno}) đã khớp chủ đề, "
                        f"nhưng câu trả lời chỉ trích phụ lục sửa khoản khác (Khoản {', '.join(dict.fromkeys(targets))}). "
                        f"Hãy trả lời dựa trên đoạn {dk1_lbl} và trích {{{dk1_lbl}.nguon}}."
                    )

    return list(dict.fromkeys(errors)), False


def extract_citations(
    used_slots: List[str],
    clause_by_label: Dict[str, Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Trích danh sách citations chỉ gồm các đoạn thực sự được trích trong câu trả lời cuối (R5.2 + Fix 15 B1)."""
    citations: List[Dict[str, Any]] = []
    seen = set()
    for sname in used_slots:
        m = re.match(r"^(dk_\d+)\.(?:nguon|trich)$", sname)
        if not m:
            continue
        lbl = m.group(1)
        if lbl in seen or lbl not in clause_by_label:
            continue
        seen.add(lbl)
        cl = clause_by_label[lbl]
        citations.append({
            "label": lbl,
            "chunk_id": cl.get("chunk_id"),
            "contract_id": cl.get("contract_id"),
            "contract_no": cl.get("contract_no"),
            "doc_type": cl.get("doc_type"),
            "effective_from": cl.get("effective_from"),
            "clause_ref": cl.get("clause_ref"),
            "page_start": cl.get("page_start"),
        })
    return citations


def build_contract_fallback_answer(
    contract_result: Dict[str, Any],
    slots: Dict[str, Dict[str, str]],
    clause_by_label: Dict[str, Dict[str, Any]],
) -> Tuple[str, List[str], List[Dict[str, Any]]]:
    """4G2 (H3.1): Dựng câu trả lời dự phòng phía máy chủ, đủ cả 2 vế khi có >= 2 đoạn chủ đề và giữ nguyên phủ một phần G1.4."""
    sub_lbls = [
        str(lbl) for lbl in dict.fromkeys(contract_result.get("subtopic_best_labels") or [])
        if f"{lbl}.nguon" in slots and f"{lbl}.trich" in slots
    ]
    if contract_result.get("partial_topic_coverage"):
        lbl = sub_lbls[0] if sub_lbls else "dk_1"
        tpl = f"Theo {{{lbl}.nguon}}: {{{lbl}.trich}}" if f"{lbl}.nguon" in slots else ""
        ans, used = render_slot_answer(tpl, slots) if tpl else ("", [])
        uncov_txt = ", ".join(str(t) for t in (contract_result.get("uncovered_subtopic_terms") or []))
        if uncov_txt:
            ans = f"{ans} Không tìm thấy điều khoản về «{uncov_txt}» trong hợp đồng.".strip()
        return ans, used, extract_citations(used, clause_by_label)

    if len(sub_lbls) >= 2:
        tpl = "\n".join(f"Theo {{{lbl}.nguon}}: {{{lbl}.trich}}" for lbl in sub_lbls)
        ans, used = render_slot_answer(tpl, slots)
        return ans, used, extract_citations(used, clause_by_label)

    tpl = "Theo {dk_1.nguon}: {dk_1.trich}" if ("dk_1.nguon" in slots and "dk_1.trich" in slots) else ""
    ans, used = render_slot_answer(tpl, slots) if tpl else ("", [])
    return ans, used, extract_citations(used, clause_by_label)


def build_contract_prompt_instruction(
    contract_result: Dict[str, Any],
    slots: Dict[str, Dict[str, str]],
    user_prompt: str,
) -> Tuple[str, str]:
    """Tạo (system_msg, user_msg) gọn cho lượt viết câu trả lời hợp đồng có trích dẫn (R5.1–R5.2b + Fix 15 B3)."""
    sys_msg = (
        "Bạn trả lời câu hỏi về hợp đồng bằng tiếng Việt ngắn gọn, trực tiếp (1–3 câu), CHỈ dựa trên các đoạn hợp đồng được cung cấp.\n"
        "QUY TẮC BẮT BUỘC:\n"
        "1. Đọc kỹ TẤT CẢ các đoạn (dk_1..dk_5). Khi có đoạn trả lời được câu hỏi, hãy viết câu tiếng Việt nêu rõ nội dung/con số trả lời (không chỉ viết mỗi tên ô) và BẮT BUỘC trích nguồn bằng ô {dk_n.nguon} (ghi đủ đuôi .nguon, không bọc ô trong ngoặc kép hay backtick). Mỗi ô chỉ dùng tối đa 1 lần, chỉ trích tối đa 3 đoạn {dk_n.nguon} liên quan nhất.\n"
        "2. Mọi con số viết ra (số nguyên, thập phân, phần trăm, ngày tháng) PHẢI có đúng trong đoạn mà bạn trích dẫn {dk_n.nguon}. Dùng định dạng số Việt Nam (vd 0,5%, 1,85). Không bịa số. Phân biệt rõ mức phạt mỗi ngày với mức trần tối đa/không quá.\n"
        "3. Nếu đoạn dk_1 có supersedes (phụ lục đang hiệu lực thay thế điều khoản cũ), BẮT BUỘC trích {dk_1.nguon} và nêu mức mới của phụ lục, KHÔNG nêu mức cũ.\n"
        "4. Nếu đoạn có pending_amendment (phụ lục chưa có hiệu lực tại ngày xét), chỉ trả lời mức đang có hiệu lực hiện tại; không nêu mức chưa hiệu lực trừ khi câu hỏi hỏi về thời điểm đó hoặc hỏi về phụ lục sắp áp dụng, và nếu nêu thì BẮT BUỘC kèm ngày hiệu lực.\n"
        "5. Trả lời khi có đoạn nói về chủ đề được hỏi, kể cả khi chỉ trả lời được một phần; chỉ viết đúng {khong_tim_thay} khi KHÔNG đoạn nào nói về chủ đề đó (không suy diễn từ điều khoản về chủ đề khác hẳn, vd không lấy phạt giao trễ để trả lời câu hỏi về thưởng giao sớm).\n"
        "6. Giữ đúng nghĩa khẳng định/phủ định ('đã bao gồm' vs 'chưa bao gồm') của đoạn trích; không tự gắn mã hàng/SKU nếu câu hỏi không nhắc; khi hỏi phụ lục sửa đổi những gì hoặc sắp áp dụng thì BẮT BUỘC dùng ô {phu_luc.thay_doi} nếu có. Không nhắc tên công cụ nội bộ hay đánh số 'Bước N'. Không nói đã lập phiếu.\n\n"
        "VÍ DỤ TRẢ LỜI HỢP LỆ:\n"
        "- Theo {dk_1.nguon}, thời gian giao hàng của nhà cung cấp không quá 3 ngày kể từ ngày Bên B xác nhận đơn.\n"
        "- Theo {dk_2.nguon}, đơn giá trần của mã hàng được hỏi là 1,85 USD."
    )

    clause_blocks: List[str] = []
    for cl in contract_result.get("clauses") or []:
        lbl = cl.get("label")
        header = f"[{lbl}] {cl.get('contract_no')} | {cl.get('clause_ref')} | doc_type={cl.get('doc_type')}"
        lines = [header, f"Nội dung: {cl.get('text')}"]
        if cl.get("topic_hits"):
            lines.append(f"Từ chủ đề khớp: {', '.join(cl['topic_hits'])}")
        if isinstance(cl.get("supersedes"), dict):
            sup = cl["supersedes"]
            lines.append(
                f"supersedes: Phụ lục này ĐANG THAY THẾ khoản {sup.get('clause_no')} của {sup.get('contract_no')} (KHÔNG dùng số cũ)."
            )
        if isinstance(cl.get("pending_amendment"), dict):
            pa = cl["pending_amendment"]
            eff_vn = fmt_date(pa.get("effective_from")) if pa.get("effective_from") else ""
            lines.append(
                f"pending_amendment: Phụ lục {pa.get('contract_no')} CHƯA có hiệu lực (chỉ có hiệu lực từ {eff_vn})."
            )
        clause_blocks.append("\n".join(lines))

    slot_names = ", ".join(f"{{{k}}}" for k in slots)
    topic_terms = contract_result.get("topic_terms") or []
    uncovered_terms = contract_result.get("uncovered_topic_terms") or topic_terms
    topic_covered = bool(contract_result.get("topic_covered", False))
    subtopic_groups = contract_result.get("subtopic_groups") or []
    if contract_result.get("partial_topic_coverage"):
        cov_s = ", ".join(str(x) for x in (contract_result.get("covered_subtopic_terms") or []))
        uncov_s = ", ".join(str(x) for x in (contract_result.get("uncovered_subtopic_terms") or []))
        topic_note = (
            f"Câu hỏi gồm nhiều ý: đã tìm thấy điều khoản cho ({cov_s}), nhưng KHÔNG tìm thấy điều khoản cho ({uncov_s}). "
            f"Hãy trả lời ý đã tìm thấy kèm {{dk_n.nguon}}, đồng thời nói rõ không tìm thấy điều khoản về ({uncov_s}); KHÔNG chỉ viết {{khong_tim_thay}}."
        )
    elif not topic_covered and uncovered_terms:
        topic_note = (
            f"Cảnh báo: các đoạn dưới đây không chứa từ chủ đề ({', '.join(uncovered_terms)}). "
            "Nếu KHÔNG đoạn nào nói về chủ đề được hỏi, chỉ viết đúng {khong_tim_thay}."
        )
    elif len(subtopic_groups) >= 2:
        sub_best_prompt = [
            str(lbl) for lbl in (contract_result.get("subtopic_best_labels") or [])
            if f"{lbl}.nguon" in slots
        ]
        lbl_hint = (
            " (kèm đủ " + " và ".join(f"{{{lbl}.nguon}}" for lbl in sub_best_prompt) + ")"
            if len(sub_best_prompt) >= 2
            else ""
        )
        topic_note = (
            f"Câu hỏi hỏi nhiều ý ({', '.join(topic_terms)}). Hãy trả lời ĐỦ TẤT CẢ các ý từ các đoạn tương ứng, mỗi ý kèm trích dẫn {{dk_n.nguon}}{lbl_hint}."
        )
    else:
        topic_note = (
            f"Đã tìm thấy đoạn chứa từ chủ đề ({', '.join(topic_terms)}). Hãy trả lời trực tiếp câu hỏi từ đoạn phù hợp kèm {{dk_n.nguon}}."
            if topic_terms
            else ""
        )

    amend_block = ""
    clauses_list = contract_result.get("clauses") or []
    dk1_is_amend_or_pending = bool(
        clauses_list
        and isinstance(clauses_list[0], dict)
        and (
            str(clauses_list[0].get("doc_type") or "").upper() == "AMENDMENT"
            or isinstance(clauses_list[0].get("pending_amendment"), dict)
        )
    )
    asks_amend_prompt = question_asks_amendment(user_prompt)
    if "phu_luc.thay_doi" in slots and (asks_amend_prompt or dk1_is_amend_or_pending):
        amend_block = (
            f"Tóm tắt phụ lục sửa đổi (ô {{phu_luc.thay_doi}}): {slots['phu_luc.thay_doi']['value']}\n"
            "Lưu ý: Khi câu hỏi hỏi về phụ lục (kể cả phụ lục chưa/sắp có hiệu lực), BẮT BUỘC nêu đầy đủ nội dung này bằng ô {phu_luc.thay_doi} kèm {dk_1.nguon}; KHÔNG viết {khong_tim_thay} và KHÔNG nói không có phụ lục.\n"
        )

    target_status_block = ""
    tc_meta = contract_result.get("target_contract")
    if isinstance(tc_meta, dict) and str(tc_meta.get("status") or "").upper() in ("EXPIRED", "NOT_YET_EFFECTIVE"):
        tc_no = tc_meta.get("contract_no")
        if str(tc_meta["status"]).upper() == "EXPIRED" and tc_meta.get("effective_to"):
            target_status_block = (
                f"Lưu ý tình trạng hợp đồng được hỏi: {tc_no} đã hết hiệu lực ngày {fmt_date(tc_meta['effective_to'])}. "
                "Hãy nêu rõ tình trạng này trước khi trả lời nội dung điều khoản.\n"
            )
        elif str(tc_meta["status"]).upper() == "NOT_YET_EFFECTIVE" and tc_meta.get("effective_from"):
            target_status_block = (
                f"Lưu ý tình trạng hợp đồng được hỏi: {tc_no} chưa có hiệu lực (hiệu lực từ ngày {fmt_date(tc_meta['effective_from'])}). "
                "Hãy nêu rõ tình trạng này trước khi trả lời nội dung điều khoản.\n"
            )

    user_msg = (
        f"Câu hỏi của người dùng: {user_prompt}\n"
        f"Ngày xét hiệu lực: {fmt_date(contract_result.get('as_of')) if contract_result.get('as_of') else ''}\n"
        + target_status_block
        + (f"{topic_note}\n" if topic_note else "")
        + amend_block
        + f"Ô trích dẫn hợp lệ: {slot_names}\n\n"
        "Các đoạn hợp đồng tìm được:\n"
        + "\n\n".join(clause_blocks)
        + "\n\nHãy viết câu trả lời ngắn gọn, đúng quy tắc (dùng đúng ô {dk_n.nguon}):"
    )
    return sys_msg, user_msg


# ============================================================================
# RAG 4 (S2–S3): Ô số liệu, mẫu server và validator cho hỏi đáp kiểm toán
# ============================================================================

AUDIT_TOOL_NAMES = frozenset({
    "query_purchase_requests",
    "get_purchase_request_audit",
    "get_supplier_compliance",
})

_AUDIT_COMPLIANCE_QUERY_RE = re.compile(
    r"\b(?:tuan\s+thu|hop\s+dong|canh\s+bao|vi\s+pham|lech\s+du\s+lieu|gia\s+tran|moq|thoi\s+gian\s+giao|kiem\s+tra\s+hop\s+dong)\b"
)
_AUDIT_SNAPSHOT_INTENT_RE = re.compile(
    r"\b(?:co\s+kiem\s+tra\s+hop\s+dong|co\s+anh\s+chup|khong\s+co\s+anh\s+chup|chua\s+co\s+anh\s+chup|"
    r"anh\s+chup|tuan\s+thu|canh\s+bao\s+hop\s+dong|vi\s+pham\s+hop\s+dong|bi\s+chan|phieu\s+cu)\b"
)
_AUDIT_TOTAL_QUERY_RE = re.compile(
    r"\b(?:tong\s+gia\s+tri|tong\s+tien|tong\s+cong|bao\s+nhieu\s+phieu|bao\s+nhieu\s+tien|so\s+luong\s+phieu|co\s+may\s+phieu)\b"
)
_AUDIT_MONEY_QUERY_RE = re.compile(r"\b(?:tong\s+gia\s+tri|tong\s+tien|tong\s+cong|bao\s+nhieu\s+tien)\b")
_NCC_TOKEN_RE = re.compile(r"(?<![A-Za-zÀ-ỹà-ỹ0-9_])NCC(?![A-Za-zÀ-ỹà-ỹ0-9_])", re.IGNORECASE)
_NCC_GENERIC_NEXT_WORDS = frozenset({
    "nao", "dang", "duoc", "chon", "khuyen", "ban", "mac", "khac", "nay", "do",
    "hien", "co", "bi", "khong", "lech", "moi", "cu", "vuot", "sau", "truoc",
    "da", "can", "phu", "gom", "nhu", "va", "hoac", "hay", "voi", "cho", "cua",
    "tai", "o", "la", "thi", "ma", "nen", "phai", "chi", "van", "deu", "se",
    "bang", "theo", "neu", "khi", "vi", "do", "tu", "trong", "tren", "de",
})
_DEFAULT_SUPPLIER_NAMES: Tuple[str, ...] = (
    "NCC giao nhanh (FOODS)",
    "NCC cân bằng (FOODS)",
    "NCC giao chậm (FOODS)",
    "NCC giao nhanh (HOUSEHOLD)",
    "NCC cân bằng (HOUSEHOLD)",
    "NCC giá rẻ (HOUSEHOLD)",
    "NCC giao nhanh (HOBBIES)",
    "NCC cân bằng (HOBBIES)",
    "NCC giá rẻ (HOBBIES)",
)


def prompt_requests_snapshot_filter(prompt: str) -> bool:
    """S1 (Fix 4B): Chỉ giữ has_snapshot khi câu hỏi người dùng nêu rõ lọc ảnh chụp / kiểm tra hợp đồng / tuân thủ."""
    p_norm = re.sub(r"\s+", " ", _strip_accents_lower(prompt or "")).strip()
    return bool(_AUDIT_SNAPSHOT_INTENT_RE.search(p_norm))


def _load_valid_supplier_names() -> List[str]:
    try:
        from backend.core.database import execute_sql

        rows = execute_sql("SELECT name FROM suppliers WHERE name IS NOT NULL ORDER BY id ASC", {})
        names = [str(r["name"]).strip() for r in rows if r.get("name")]
        if names:
            return names
    except Exception:
        pass
    return list(_DEFAULT_SUPPLIER_NAMES)


def validate_supplier_names_in_audit(
    rendered_answer: str,
    valid_supplier_names: Optional[List[str]] = None,
) -> List[str]:
    """
    S2.3 (Fix 4B): Mọi cụm 'NCC …' đề cập tên NCC trong câu trả lời kiểm toán phải khớp đúng một tên trong suppliers.name.
    Rút gọn thành 'NCC FOODS', 'NCC giao chậm', 'NCC cân bằng'... sẽ vi phạm SUPPLIER_NAME_INVALID.
    """
    txt = rendered_answer or ""
    if not txt or not _NCC_TOKEN_RE.search(txt):
        return []
    names = list(valid_supplier_names) if valid_supplier_names is not None else _load_valid_supplier_names()
    names_sorted = sorted(names, key=len, reverse=True)
    names_low = [n.lower() for n in names_sorted]

    invalid_spans: List[str] = []
    for m in _NCC_TOKEN_RE.finditer(txt):
        tail = txt[m.start():]
        tail_low = tail.lower()
        if any(tail_low.startswith(nl) for nl in names_low):
            continue
        after = txt[m.end():]
        # Kết thúc câu, dấu câu, đóng ngoặc hoặc xuống dòng ngay sau "NCC" (vd "hồ sơ NCC)", "theo NCC:") -> hợp lệ
        if not after or re.match(r"^\s*(?:$|[,.;:!?)\]\-–—\n])", after):
            continue
        m_next = re.match(r"^\s+([A-Za-zÀ-ỹà-ỹ0-9_]+(?:\s+[A-Za-zÀ-ỹà-ỹ0-9_]+){0,2})", after)
        if not m_next:
            continue
        first_word_norm = _strip_accents_lower(m_next.group(1).split()[0])
        if first_word_norm in _NCC_GENERIC_NEXT_WORDS:
            continue
        bad_phrase = f"NCC {m_next.group(1)}".strip()
        if bad_phrase not in invalid_spans:
            invalid_spans.append(bad_phrase)

    if invalid_spans:
        return [
            "SUPPLIER_NAME_INVALID: Tên nhà cung cấp phải viết đầy đủ khớp đúng danh mục suppliers.name "
            f"(vd 'NCC giao chậm (FOODS)'); không được rút gọn ({', '.join(invalid_spans)})."
        ]
    return []


def _vn_num_present(text: str, vn_num: str) -> bool:
    if not vn_num:
        return False
    return bool(re.search(r"(?<!\d)" + re.escape(vn_num) + r"(?![\d,])", text))
_POSITIVE_COMPLIANCE_RE = re.compile(
    r"(?<!khong )(?<!chua )(?<!khong con )(?<!kiem tra )(?<!kiem toan )(?<!canh bao )"
    r"\b(?:tuan thu(?: hop dong)?|dat tuan thu|hop le hop dong)\b"
    r"|\bkhong (?:co )?vi pham(?: hop dong)?\b"
)


def _fmt_check_brief(chk: Dict[str, Any], include_quote: bool = False) -> str:
    msg = str(chk.get("message_vi") or chk.get("code") or "").strip().rstrip(".")
    c_no = chk.get("clause_no")
    ctr = chk.get("contract_no")
    ref_parts: List[str] = []
    if c_no:
        ref_parts.append(f"khoản {c_no}")
    if ctr:
        ref_parts.append(str(ctr))
    ref = f" ({', '.join(ref_parts)})" if ref_parts else ""
    quote = ""
    if include_quote and chk.get("source_quote"):
        q_txt = str(chk["source_quote"]).strip()
        if len(q_txt) > 160:
            q_txt = q_txt[:157].rstrip() + "..."
        quote = f' [trích: "{q_txt}"]'
    return f"{msg}{ref}{quote}"


_ORIGIN_PRIORITY: Dict[str, int] = {
    "AGENT": 0,
    "OTHER": 1,
    "SIMULATED_HISTORY": 2,
}


def _format_audit_row_line(row: Dict[str, Any]) -> str:
    code = str(row.get("code") or "")
    st_vi = str(row.get("status_vi") or row.get("status") or "")
    sku = str(row.get("sku_code") or "—")
    store = str(row.get("store_code") or "—")
    sel_sup = str(row.get("selected_supplier_name") or row.get("selected_supplier_code") or "—")
    parts = [f"{code} ({st_vi})", f"{sku} @ {store}", sel_sup]

    has_snap = bool(row.get("has_snapshot", False))
    origin = str(row.get("origin") or "").upper()
    comp = str(row.get("selected_compliance") or "").upper() if has_snap else None
    checks = [c for c in (row.get("compliance_checks") or []) if isinstance(c, dict)]
    if not has_snap:
        if origin == "SIMULATED_HISTORY":
            order_date_str = fmt_date(row.get("created_at")) if row.get("created_at") else ""
            if order_date_str:
                parts.append(f"phiếu lịch sử mô phỏng (ngày đặt {order_date_str}), không qua kiểm tra hợp đồng")
            else:
                parts.append("phiếu lịch sử mô phỏng, không qua kiểm tra hợp đồng")
        elif origin == "OTHER" or origin == "AGENT":
            parts.append("phiếu lập trước khi có kiểm tra hợp đồng")
        else:
            parts.append("không có dữ liệu kiểm tra hợp đồng")
    elif comp == "WARN":
        warn_msgs = [_fmt_check_brief(c) for c in checks if str(c.get("severity") or "").upper() in ("SOFT", "HARD", "UNCHECKED")]
        parts.append("cảnh báo: " + "; ".join(warn_msgs) if warn_msgs else "có cảnh báo hợp đồng")
    elif comp == "BLOCKED":
        blk_msgs = [_fmt_check_brief(c) for c in checks if str(c.get("severity") or "").upper() == "HARD"]
        parts.append("bị chặn: " + "; ".join(blk_msgs) if blk_msgs else "bị chặn theo hợp đồng")
    elif comp == "OK":
        parts.append("trạng thái hợp đồng OK")

    if row.get("option_changed"):
        rec_sup = str(row.get("recommended_supplier_name") or row.get("recommended_supplier_code") or "khuyến nghị ban đầu")
        reason = str(row.get("change_reason") or "").strip()
        chg_by = str(row.get("changed_by_name") or "").strip()
        chg_txt = f"đổi phương án từ {rec_sup} sang {sel_sup}"
        if chg_by:
            chg_txt += f" (bởi {chg_by})"
        if reason:
            chg_txt += f", lý do: {reason}"
        parts.append(chg_txt)

    if row.get("total_value") is not None:
        parts.append(fmt_money(row["total_value"], str(row.get("currency") or "USD")))

    return " — ".join(parts)


def _format_supplier_compliance_line(item: Dict[str, Any]) -> str:
    sup = item.get("supplier") or {}
    name = str(sup.get("name") or sup.get("code") or "NCC")
    issues: List[str] = []

    moq_list = [m for m in (item.get("moq_mismatches") or []) if isinstance(m, dict)]
    if moq_list:
        m0 = moq_list[0]
        c_ref = f", khoản {m0['clause_no']}, {m0['contract_no']}" if m0.get("clause_no") and m0.get("contract_no") else ""
        if len(moq_list) > 2:
            issues.append(
                f"lệch MOQ trên {_fmt_int(len(moq_list))} mục (dữ liệu {m0.get('data_moq')} đv vs hợp đồng {m0.get('contract_moq')} đv, áp dụng {m0.get('moq_used')} đv{c_ref})"
            )
        else:
            for m in moq_list:
                loc_tag = f" ({m['sku_code']}@{m['store_code']})" if m.get("sku_code") else " (hồ sơ NCC)"
                issues.append(
                    f"lệch MOQ{loc_tag}: dữ liệu {m.get('data_moq')} đv vs hợp đồng {m.get('contract_moq')} đv (áp dụng {m.get('moq_used')} đv{c_ref})"
                )

    lt_list = [m for m in (item.get("lead_time_mismatches") or []) if isinstance(m, dict)]
    if lt_list:
        m0 = lt_list[0]
        c_ref = f", khoản {m0['clause_no']}, {m0['contract_no']}" if m0.get("clause_no") and m0.get("contract_no") else ""
        if len(lt_list) > 2:
            issues.append(
                f"lệch thời gian giao trên {_fmt_int(len(lt_list))} mục (dữ liệu {m0.get('data_lead_time_days')} ngày vs hợp đồng {m0.get('contract_lead_time_days')} ngày, áp dụng {m0.get('lead_time_used')} ngày{c_ref})"
            )
        else:
            for m in lt_list:
                loc_tag = f" ({m['sku_code']}@{m['store_code']})" if m.get("sku_code") else " (hồ sơ NCC)"
                issues.append(
                    f"lệch thời gian giao{loc_tag}: dữ liệu {m.get('data_lead_time_days')} ngày vs hợp đồng {m.get('contract_lead_time_days')} ngày (áp dụng {m.get('lead_time_used')} ngày{c_ref})"
                )

    for v in item.get("price_ceiling_violations") or []:
        if not isinstance(v, dict):
            continue
        loc_tag = f"{v.get('sku_code')}@{v.get('store_code')}" if v.get("sku_code") else ""
        c_ref = f" (khoản {v['clause_no']}, {v['contract_no']})" if v.get("clause_no") and v.get("contract_no") else ""
        issues.append(f"vượt giá trần {loc_tag}: {v.get('message_vi')}{c_ref}")
    ot = item.get("on_time_performance") or {}
    if str(ot.get("status") or "").upper() == "WARN" and ot.get("message_vi"):
        issues.append(f"giao đúng hạn dưới cam kết: {ot['message_vi']}")
    if "NO_ACTIVE_CONTRACT" in (item.get("compliance_flags") or []):
        issues.append("không có hợp đồng còn hiệu lực")

    if not issues:
        ac = item.get("active_contract") or {}
        c_no = ac.get("contract_no")
        c_part = f" ({c_no})" if c_no else ""
        return f"{name}{c_part}: không phát hiện lệch dữ liệu (MOQ, thời gian giao, giá trần) với điều khoản đã xác nhận."
    return f"{name}: " + "; ".join(issues)


def _format_single_pr_audit_detail(pr: Dict[str, Any]) -> str:
    code = str(pr.get("code") or "")
    st_vi = str(pr.get("status_vi") or pr.get("status") or "")
    sku = str(pr.get("sku_code") or "—")
    store = str(pr.get("store_code") or "—")
    sel_sup = str(pr.get("selected_supplier_name") or "—")
    tot = fmt_money(pr.get("total_value", 0), str(pr.get("currency") or "USD"))
    sv = int(pr.get("settings_version") or 1)
    has_snap = bool(pr.get("has_snapshot", False))
    origin = str(pr.get("origin") or "").upper()

    segs: List[str] = [f"{code} ({st_vi}, {sku} @ {store}, NCC chọn: {sel_sup}, tổng {tot}, cấu hình phiên bản {sv})"]
    if not has_snap:
        if origin == "SIMULATED_HISTORY":
            order_date_str = fmt_date(pr.get("created_at")) if pr.get("created_at") else ""
            date_part = f" (ngày đặt {order_date_str})" if order_date_str else ""
            segs.append(
                f"phiếu lịch sử mô phỏng{date_part}, không qua kiểm tra hợp đồng; "
                "không có dữ liệu kiểm tra hợp đồng"
            )
        else:
            segs.append("không có dữ liệu kiểm tra hợp đồng (phiếu lập trước khi áp dụng ảnh chụp kiểm tra hợp đồng)")
    else:
        sel_opt = pr.get("selected_option") or {}
        comp = str(pr.get("selected_compliance") or sel_opt.get("compliance_status") or "").upper()
        checks = [c for c in (sel_opt.get("compliance_checks") or []) if isinstance(c, dict)]
        if comp == "OK":
            check_notes = [_fmt_check_brief(c, include_quote=True) for c in checks if c.get("contract_no") or c.get("clause_no")]
            if check_notes:
                segs.append("tuân thủ hợp đồng (OK); căn cứ: " + "; ".join(check_notes))
            else:
                segs.append("tuân thủ hợp đồng (OK) theo ảnh chụp lúc lập phiếu")
        elif comp == "WARN":
            warn_notes = [_fmt_check_brief(c, include_quote=True) for c in checks]
            segs.append(
                "có cảnh báo hợp đồng (WARN): " + "; ".join(warn_notes)
                if warn_notes
                else "có cảnh báo hợp đồng (WARN)"
            )
        elif comp == "BLOCKED":
            blk_notes = [_fmt_check_brief(c, include_quote=True) for c in checks]
            segs.append(
                "bị chặn theo hợp đồng (BLOCKED): " + "; ".join(blk_notes)
                if blk_notes
                else "bị chặn theo hợp đồng (BLOCKED)"
            )

    chgs = [c for c in (pr.get("option_changes") or []) if isinstance(c, dict)]
    if chgs:
        last_c = chgs[-1]
        segs.append(
            f"đã đổi phương án từ {last_c.get('from_supplier_name')} sang {last_c.get('to_supplier_name')} "
            f"(bởi {last_c.get('changed_by_name')}, lý do: {last_c.get('reason')})"
        )

    decs = [d for d in (pr.get("decisions") or []) if isinstance(d, dict)]
    if decs:
        tl = ", ".join(
            f"{d.get('action_vi')} ({d.get('actor_name')})"
            + (f": {d.get('reason')}" if d.get("reason") else "")
            for d in decs
        )
        segs.append(f"dòng thời gian duyệt: {tl}")

    return "; ".join(segs)


def build_audit_slots(
    tool_results_history: List[Tuple[str, Any]],
    user_prompt: str = "",
) -> Tuple[Dict[str, Dict[str, str]], Dict[str, Any]]:
    """
    RAG 4 (S2): Xây dựng ô kiểm toán từ kết quả query_purchase_requests, get_purchase_request_audit,
    get_supplier_compliance (và tùy chọn search_contract_clauses nếu được gọi kèm).
    """
    slots: Dict[str, Dict[str, str]] = {}
    latest_query: Optional[Dict[str, Any]] = None
    latest_detail: Optional[Dict[str, Any]] = None
    latest_sup: Optional[Dict[str, Any]] = None
    latest_contract: Optional[Dict[str, Any]] = None

    allowed_pr_codes: set[str] = set()
    pr_meta_by_code: Dict[str, Dict[str, Any]] = {}

    for t_name, t_res in tool_results_history:
        if not isinstance(t_res, dict):
            continue
        if t_name == "query_purchase_requests" and "error" not in t_res:
            latest_query = t_res
            for r in t_res.get("rows") or []:
                if isinstance(r, dict) and r.get("code"):
                    c_up = str(r["code"]).upper()
                    allowed_pr_codes.add(c_up)
                    pr_meta_by_code[c_up] = {
                        "has_snapshot": bool(r.get("has_snapshot", False)),
                        "selected_compliance": r.get("selected_compliance"),
                    }
        elif t_name == "get_purchase_request_audit":
            latest_detail = t_res
            if "error" not in t_res and t_res.get("code"):
                c_up = str(t_res["code"]).upper()
                allowed_pr_codes.add(c_up)
                pr_meta_by_code[c_up] = {
                    "has_snapshot": bool(t_res.get("has_snapshot", False)),
                    "selected_compliance": t_res.get("selected_compliance"),
                }
        elif t_name == "get_supplier_compliance" and "error" not in t_res:
            latest_sup = t_res
        elif t_name == "search_contract_clauses" and t_res.get("found"):
            latest_contract = t_res

    p_norm = _strip_accents_lower(user_prompt or "")
    list_count = 0
    list_rows_count = 0
    list_pr_codes: set[str] = set()
    requires_scope = False

    if latest_query is not None:
        total_cnt = int(latest_query.get("total_count") or 0)
        tot_sum = float(latest_query.get("total_value_sum") or 0.0)
        currency = str(latest_query.get("currency") or "USD")
        legacy_excl = int(latest_query.get("legacy_excluded_count") or 0)
        rows = [r for r in (latest_query.get("rows") or []) if isinstance(r, dict)]
        list_count = total_cnt
        list_rows_count = len(rows)
        list_pr_codes = {str(r["code"]).upper() for r in rows if r.get("code")}

        all_scope = latest_query.get("all") if isinstance(latest_query.get("all"), dict) else None
        snap_scope = latest_query.get("with_snapshot") if isinstance(latest_query.get("with_snapshot"), dict) else None
        all_cnt = int(all_scope["count"]) if all_scope and all_scope.get("count") is not None else total_cnt
        all_sum = float(all_scope["total_value_sum"]) if all_scope and all_scope.get("total_value_sum") is not None else tot_sum
        snap_cnt = int(snap_scope["count"]) if snap_scope and snap_scope.get("count") is not None else (
            sum(1 for r in rows if r.get("has_snapshot")) if total_cnt <= len(rows) else 0
        )
        snap_sum = float(snap_scope["total_value_sum"]) if snap_scope and snap_scope.get("total_value_sum") is not None else (
            round(sum(float(r.get("total_value") or 0) for r in rows if r.get("has_snapshot")), 2) if total_cnt <= len(rows) else 0.0
        )

        slots["kiem_toan.so_phieu"] = {
            "value": f"{_fmt_int(total_cnt)} phiếu",
            "desc": "tổng số phiếu đề xuất khớp điều kiện lọc (đã có chữ 'phiếu')",
        }
        slots["kiem_toan.tong_tien"] = {
            "value": fmt_money(tot_sum, currency),
            "desc": "tổng giá trị các phiếu đề xuất khớp điều kiện lọc",
        }
        by_origin = latest_query.get("by_origin") if isinstance(latest_query.get("by_origin"), dict) else None
        if by_origin is not None:
            sim_g = by_origin.get("SIMULATED_HISTORY") or {}
            ag_g = by_origin.get("AGENT") or {}
            oth_g = by_origin.get("OTHER") or {}
            sim_cnt = int(sim_g.get("count") or 0)
            sim_sum = float(sim_g.get("total_value_sum") or 0.0)
            ag_cnt = int(ag_g.get("count") or 0)
            ag_sum = float(ag_g.get("total_value_sum") or 0.0)
            ag_snap_cnt = int(ag_g.get("with_snapshot_count") or 0)
            oth_cnt = int(oth_g.get("count") or 0)
            oth_sum = float(oth_g.get("total_value_sum") or 0.0)
            non_zero_groups = sum(1 for c in (sim_cnt, ag_cnt, oth_cnt) if c > 0)
            if sim_cnt > 0 and ag_cnt == 0 and oth_cnt == 0:
                y_min, y_max = sim_g.get("year_min"), sim_g.get("year_max")
                if y_min and y_max and y_min != y_max:
                    yr_tail = f" ({y_min}–{y_max})"
                elif y_min or y_max:
                    yr_tail = f" ({y_min or y_max})"
                else:
                    yr_tail = ""
                tong_hop_val = (
                    f"{_fmt_int(all_cnt)} phiếu, tổng {fmt_money(all_sum, currency)}, "
                    f"tất cả là phiếu lịch sử mô phỏng{yr_tail}, không qua kiểm tra hợp đồng"
                )
            elif sim_cnt > 0 or non_zero_groups > 1:
                origin_parts: List[str] = []
                if sim_cnt > 0:
                    y_min, y_max = sim_g.get("year_min"), sim_g.get("year_max")
                    yr_part = (
                        f"{y_min}–{y_max}, " if (y_min and y_max and y_min != y_max)
                        else (f"{y_min}, " if y_min else "")
                    )
                    origin_parts.append(
                        f"{_fmt_int(sim_cnt)} phiếu lịch sử mô phỏng ({yr_part}{fmt_money(sim_sum, currency)})"
                    )
                if ag_cnt > 0:
                    if ag_snap_cnt == ag_cnt:
                        origin_parts.append(
                            f"{_fmt_int(ag_cnt)} phiếu lập qua hệ thống có kiểm tra hợp đồng ({fmt_money(ag_sum, currency)})"
                        )
                    elif ag_snap_cnt > 0:
                        origin_parts.append(
                            f"{_fmt_int(ag_cnt)} phiếu lập qua hệ thống ({fmt_money(ag_sum, currency)}, "
                            f"trong đó {_fmt_int(ag_snap_cnt)} phiếu có kiểm tra hợp đồng)"
                        )
                    else:
                        origin_parts.append(
                            f"{_fmt_int(ag_cnt)} phiếu lập qua hệ thống lập trước khi có kiểm tra hợp đồng ({fmt_money(ag_sum, currency)})"
                        )
                if oth_cnt > 0:
                    origin_parts.append(
                        f"{_fmt_int(oth_cnt)} phiếu khác lập trước khi có kiểm tra hợp đồng ({fmt_money(oth_sum, currency)})"
                    )
                if len(origin_parts) == 1:
                    breakdown = origin_parts[0]
                elif len(origin_parts) == 2:
                    breakdown = f"{origin_parts[0]} và {origin_parts[1]}"
                else:
                    breakdown = ", ".join(origin_parts[:-1]) + f" và {origin_parts[-1]}"
                tong_hop_val = f"{_fmt_int(all_cnt)} phiếu, tổng {fmt_money(all_sum, currency)}, gồm {breakdown}"
            elif all_cnt != snap_cnt:
                tong_hop_val = (
                    f"{_fmt_int(all_cnt)} phiếu, tổng {fmt_money(all_sum, currency)}; "
                    f"trong đó {_fmt_int(snap_cnt)} phiếu ({fmt_money(snap_sum, currency)}) có kiểm tra hợp đồng lúc lập phiếu"
                )
            else:
                tong_hop_val = f"{_fmt_int(all_cnt)} phiếu, tổng {fmt_money(all_sum, currency)}"
        elif all_cnt != snap_cnt:
            tong_hop_val = (
                f"{_fmt_int(all_cnt)} phiếu, tổng {fmt_money(all_sum, currency)}; "
                f"trong đó {_fmt_int(snap_cnt)} phiếu ({fmt_money(snap_sum, currency)}) có kiểm tra hợp đồng lúc lập phiếu"
            )
        else:
            tong_hop_val = f"{_fmt_int(all_cnt)} phiếu, tổng {fmt_money(all_sum, currency)}"
        slots["kiem_toan.tong_hop"] = {
            "value": tong_hop_val,
            "desc": "tổng hợp số phiếu và tổng tiền đã tách theo nguồn phiếu (lịch sử mô phỏng và phiếu lập qua hệ thống)",
        }
        fa = latest_query.get("filters_applied") or {}
        if fa.get("supplier"):
            slots["kiem_toan.ten_ncc"] = {
                "value": str(fa["supplier"]),
                "desc": "tên đầy đủ chính xác của nhà cung cấp đang lọc (dùng ô này thay vì tự viết rút gọn tên NCC)",
            }
        if total_cnt == 0:
            list_val = "Không có phiếu đề xuất nào khớp điều kiện."
        else:
            ordered_rows = (
                sorted(rows, key=lambda r: _ORIGIN_PRIORITY.get(str(r.get("origin") or "").upper(), 1))
                if any(r.get("origin") for r in rows)
                else rows
            )
            shown = ordered_rows[:10]
            lines = "\n".join(f"- {_format_audit_row_line(r)}" for r in shown)
            if total_cnt > 10:
                has_system_pr = bool(
                    by_origin is not None
                    and (
                        int((by_origin.get("AGENT") or {}).get("count") or 0) > 0
                        or int((by_origin.get("OTHER") or {}).get("count") or 0) > 0
                    )
                )
                if has_system_pr:
                    list_val = f"Có {_fmt_int(total_cnt)} phiếu; hiển thị 10 phiếu, ưu tiên phiếu lập qua hệ thống:\n{lines}"
                else:
                    list_val = f"Có {_fmt_int(total_cnt)} phiếu; hiển thị 10 phiếu gần nhất:\n{lines}"
            else:
                list_val = lines
        slots["kiem_toan.danh_sach"] = {
            "value": list_val,
            "desc": "danh sách các phiếu khớp điều kiện (tối đa 10 phiếu, đã có mã phiếu, trạng thái, SKU, NCC, nguồn phiếu / cảnh báo hợp đồng)",
        }
        if legacy_excl > 0:
            scope_val = f"theo kết quả kiểm tra lúc lập phiếu; {_fmt_int(legacy_excl)} phiếu lập trước khi có kiểm tra hợp đồng không được tính"
        else:
            scope_val = "theo kết quả kiểm tra lúc lập phiếu"
        slots["kiem_toan.pham_vi"] = {
            "value": scope_val,
            "desc": "phạm vi kiểm tra tuân thủ hợp đồng (ảnh chụp lúc lập phiếu và số phiếu cũ không tính)",
        }
        if fa.get("selected_compliance") or fa.get("check_code") or fa.get("has_snapshot") is not None or _AUDIT_COMPLIANCE_QUERY_RE.search(p_norm):
            requires_scope = True

    if latest_detail is not None and "error" not in latest_detail:
        code = str(latest_detail["code"])
        sv = int(latest_detail.get("settings_version") or 1)
        has_snap = bool(latest_detail.get("has_snapshot", False))
        slots["kiem_toan.ma_phieu"] = {
            "value": code,
            "desc": "mã phiếu đề xuất đang kiểm toán",
        }
        slots["kiem_toan.trang_thai"] = {
            "value": str(latest_detail.get("status_vi") or latest_detail.get("status") or ""),
            "desc": "trạng thái hiện tại của phiếu",
        }
        slots["kiem_toan.tong_tien"] = {
            "value": fmt_money(latest_detail.get("total_value", 0), str(latest_detail.get("currency") or "USD")),
            "desc": "tổng giá trị của phiếu",
        }
        slots["kiem_toan.chi_tiet"] = {
            "value": _format_single_pr_audit_detail(latest_detail),
            "desc": "tóm tắt kiểm toán đầy đủ của phiếu (tuân thủ/cảnh báo, căn cứ điều khoản, đổi phương án, duyệt, phiên bản cấu hình)",
        }
        slots["kiem_toan.pham_vi"] = {
            "value": (
                f"theo kết quả kiểm tra lúc lập phiếu (cấu hình phiên bản {sv})"
                if has_snap
                else "theo kết quả kiểm tra lúc lập phiếu (phiếu cũ không có ảnh chụp)"
            ),
            "desc": "phạm vi kiểm tra hợp đồng lúc lập phiếu",
        }
        requires_scope = True

    if latest_sup is not None:
        as_of_txt = fmt_date(latest_sup.get("as_of")) if latest_sup.get("as_of") else ""
        if latest_sup.get("mode") == "all_suppliers":
            mismatched = [s for s in (latest_sup.get("mismatched_suppliers") or []) if isinstance(s, dict)]
            slots["kiem_toan.so_ncc_lech"] = {
                "value": f"{_fmt_int(len(mismatched))} nhà cung cấp",
                "desc": "số nhà cung cấp đang lệch dữ liệu hoặc dưới cam kết so với hợp đồng",
            }
            if mismatched:
                sup_list_val = "\n".join(f"- {_format_supplier_compliance_line(s)}" for s in mismatched)
            else:
                sup_list_val = "Không có nhà cung cấp nào đang lệch dữ liệu (MOQ, thời gian giao, giá trần) so với điều khoản hợp đồng đã xác nhận."
            slots["kiem_toan.danh_sach_ncc"] = {
                "value": sup_list_val,
                "desc": "danh sách các nhà cung cấp đang lệch dữ liệu với hợp đồng kèm chi tiết MOQ, thời gian giao, giá trần, giao đúng hạn",
            }
        else:
            slots["kiem_toan.danh_sach_ncc"] = {
                "value": _format_supplier_compliance_line(latest_sup),
                "desc": "kết quả đối chiếu dữ liệu của nhà cung cấp với điều khoản hợp đồng đã xác nhận",
            }
        if "kiem_toan.pham_vi" not in slots:
            slots["kiem_toan.pham_vi"] = {
                "value": f"theo dữ liệu báo giá và hồ sơ hiện hành đối chiếu điều khoản hợp đồng đã xác nhận tại ngày {as_of_txt}".strip(),
                "desc": "phạm vi đối chiếu dữ liệu nhà cung cấp với hợp đồng",
            }
        requires_scope = True

    clause_by_label: Dict[str, Dict[str, Any]] = {}
    if latest_contract is not None:
        c_slots, clause_by_label = build_contract_slots(latest_contract)
        for ck, cv in c_slots.items():
            if ck != "khong_tim_thay" and ck not in slots:
                slots[ck] = cv

    audit_meta: Dict[str, Any] = {
        "allowed_pr_codes": allowed_pr_codes,
        "pr_meta_by_code": pr_meta_by_code,
        "list_count": list_count,
        "list_rows_count": list_rows_count,
        "list_pr_codes": list_pr_codes,
        "latest_query": latest_query,
        "latest_detail": latest_detail,
        "latest_sup": latest_sup,
        "requires_scope": requires_scope,
        "clause_by_label": clause_by_label,
    }
    return slots, audit_meta


def build_audit_prompt_instruction(
    slots: Dict[str, Dict[str, str]],
    user_prompt: str,
    audit_meta: Dict[str, Any],
) -> Tuple[str, str]:
    """Tạo (system_msg, user_msg) gọn cho lượt viết câu trả lời kiểm toán dùng ô {kiem_toan.*}."""
    catalog_lines = [f"- {{{k}}}: {v['desc']}" for k, v in slots.items()]
    rules: List[str] = [
        "1. CHỈ dùng các ô `{ten_o}` có trong danh mục bên dưới. KHÔNG viết thêm chữ số, số tiền hay mã phiếu PR-... mới ngoài các ô đã cấp.",
        "2. KHÔNG bọc ô trong dấu ngoặc kép hay backtick. Mỗi ô dùng tối đa 1 lần. KHÔNG nhắc tên công cụ nội bộ hay đánh số 'Bước N'. KHÔNG nói 'đã lập phiếu mới'.",
    ]
    if "kiem_toan.danh_sach" in slots:
        rules.append(
            "3. Khi liệt kê phiếu, BẮT BUỘC dùng ô {kiem_toan.danh_sach}. Khi hỏi tổng tiền hoặc số lượng phiếu, BẮT BUỘC dùng ô {kiem_toan.tong_hop} (đã gồm tổng toàn bộ và tách rõ theo nguồn phiếu; KHÔNG thay bằng {kiem_toan.tong_tien} hay {kiem_toan.so_phieu}). Ô {kiem_toan.so_phieu} và {kiem_toan.tong_hop} ĐÃ có chữ 'phiếu', KHÔNG viết lặp thêm chữ 'phiếu' ngay sau ô."
        )
    if "kiem_toan.ten_ncc" in slots:
        rules.append(
            "3b. Khi nhắc tên nhà cung cấp đang lọc, BẮT BUỘC dùng ô {kiem_toan.ten_ncc} (KHÔNG tự rút gọn thành 'NCC FOODS' hay 'NCC HOUSEHOLD')."
        )
    if "kiem_toan.chi_tiet" in slots:
        rules.append("3. Khi kiểm toán một phiếu cụ thể, BẮT BUỘC dùng ô {kiem_toan.chi_tiet}.")
    if "kiem_toan.danh_sach_ncc" in slots:
        rules.append("3. Khi báo cáo đối chiếu dữ liệu nhà cung cấp với hợp đồng, BẮT BUỘC dùng ô {kiem_toan.danh_sach_ncc}.")
    if audit_meta.get("requires_scope") and "kiem_toan.pham_vi" in slots:
        rules.append("4. BẮT BUỘC nêu phạm vi kiểm tra bằng ô {kiem_toan.pham_vi}.")
    rules.append(
        "5. Tuyệt đối KHÔNG khẳng định 'tuân thủ' hay 'không vi phạm' cho phiếu không có ảnh chụp hoặc phiếu có cảnh báo (WARN) / bị chặn (BLOCKED). Chỉ dùng chữ 'cảnh báo' cho cảnh báo hợp đồng; đổi phương án không phải cảnh báo (KHÔNG viết 'cảnh báo đổi phương án')."
    )

    sys_msg = (
        "Bạn là trợ lý kiểm toán mua hàng. Hãy viết câu trả lời tiếng Việt ngắn gọn, rõ ràng, CHỈ dùng các ô `{ten_o}` trong danh mục.\n"
        "QUY TẮC BẮT BUỘC:\n"
        + "\n".join(rules)
        + "\n\nVÍ DỤ HỢP LỆ:\n"
        "- Tổng hợp phiếu đã duyệt với {kiem_toan.ten_ncc}: {kiem_toan.tong_hop}.\n{kiem_toan.danh_sach}\n"
        "- Tìm thấy {kiem_toan.so_phieu} quản lý đổi phương án so với Agent:\n{kiem_toan.danh_sach}\n"
        "- Kết quả kiểm toán ({kiem_toan.pham_vi}): {kiem_toan.chi_tiet}.\n"
        "- Đối chiếu dữ liệu hiện hành ({kiem_toan.pham_vi}):\n{kiem_toan.danh_sach_ncc}"
    )
    user_msg = (
        f"Câu hỏi kiểm toán: {user_prompt}\n\n"
        "Danh mục ô hợp lệ:\n"
        + "\n".join(catalog_lines)
        + "\n\nHãy viết câu trả lời ngắn gọn đúng quy tắc:"
    )
    return sys_msg, user_msg


def validate_audit_answer(
    raw_answer: str,
    slots: Dict[str, Dict[str, str]],
    audit_meta: Dict[str, Any],
    user_prompt: str = "",
    is_slot_mode: bool = True,
) -> List[str]:
    """
    RAG 4 (S3): Validator cho câu trả lời kiểm toán:
    1. UNKNOWN_PR_CODE
    2. LIST_INCOMPLETE
    3. COMPLIANCE_OVERCLAIM
    4. SCOPE_NOT_STATED
    """
    errors: List[str] = []
    txt = (raw_answer or "").strip()
    if not txt:
        return ["Câu trả lời rỗng."]

    found_slots = _SLOT_RE.findall(txt) if is_slot_mode else []
    if is_slot_mode:
        unknown_slots = [s for s in found_slots if s not in slots]
        if unknown_slots:
            errors.append(
                "Dùng ô không có trong danh mục phiên: " + ", ".join(f"{{{u}}}" for u in dict.fromkeys(unknown_slots))
            )
        leftover = _SLOT_RE.sub("", txt)
        if "{" in leftover or "}" in leftover:
            errors.append("Có dấu ngoặc nhọn '{' hoặc '}' không đóng mở hợp lệ.")
        if slots and not found_slots:
            errors.append("Câu trả lời không dùng ô kiểm toán nào từ danh mục phiên.")
        dup_slots = [s for s in dict.fromkeys(found_slots) if found_slots.count(s) >= 2]
        if dup_slots:
            errors.append(
                "DUPLICATE_SLOT: Mỗi ô chỉ được dùng tối đa 1 lần (bị lặp: "
                + ", ".join(f"{{{s}}}" for s in dup_slots)
                + ")."
            )
        rendered, _ = render_slot_answer(txt, slots)
    else:
        rendered = txt

    errors.extend(validate_answer_safety_rules(rendered, has_created_pr=False, allow_pr_codes=True))
    errors.extend(validate_duplicate_word_or_cause(rendered))
    # Kiểm tra lặp câu trên phần lời dẫn của mô hình (không áp lên danh sách nhiều dòng server tự ghép)
    dup_target = txt if is_slot_mode else rendered
    errors.extend(validate_duplicate_sentence(dup_target))
    errors.extend(validate_redundant_prefix_label(rendered))

    # 1. UNKNOWN_PR_CODE: mọi mã PR-YYYYMMDD-NNNN trong câu trả lời phải tồn tại trong dữ liệu công cụ
    allowed_codes = {str(c).upper() for c in (audit_meta.get("allowed_pr_codes") or set())}
    mentioned_codes = [m.group(0).upper() for m in _PR_CODE_RE.finditer(rendered)]
    unknown_pr = [c for c in dict.fromkeys(mentioned_codes) if c not in allowed_codes]
    if unknown_pr:
        errors.append(
            "UNKNOWN_PR_CODE: Mã phiếu không tồn tại trong dữ liệu công cụ: " + ", ".join(unknown_pr)
        )

    # 2. LIST_INCOMPLETE: công cụ trả N <= 10 dòng mà câu trả lời nêu ít hơn N mã phiếu (và không dùng {kiem_toan.danh_sach})
    list_count = int(audit_meta.get("list_count") or 0)
    list_pr_codes = {str(c).upper() for c in (audit_meta.get("list_pr_codes") or set())}
    used_list_slot = is_slot_mode and ("kiem_toan.danh_sach" in found_slots)
    if 0 < list_count <= 10 and list_pr_codes and not used_list_slot:
        mentioned_from_list = {c for c in mentioned_codes if c in list_pr_codes}
        if len(mentioned_from_list) < len(list_pr_codes):
            errors.append(
                f"LIST_INCOMPLETE: Công cụ trả về {len(list_pr_codes)} phiếu nhưng câu trả lời chỉ nêu {len(mentioned_from_list)} phiếu. "
                "Hãy dùng ô {kiem_toan.danh_sach} hoặc liệt kê đầy đủ tất cả mã phiếu."
            )

    # 3. COMPLIANCE_OVERCLAIM: cấm nói "tuân thủ" / "không vi phạm" cho phiếu has_snapshot=false hoặc WARN/BLOCKED
    pr_meta = audit_meta.get("pr_meta_by_code") or {}
    detail_pr = audit_meta.get("latest_detail") if isinstance(audit_meta.get("latest_detail"), dict) and "error" not in audit_meta.get("latest_detail") else None
    overclaimed = False
    for seg in re.split(r"[\n.!?]+", rendered):
        seg_s = seg.strip()
        if not seg_s:
            continue
        seg_norm = re.sub(r"\s+", " ", _strip_accents_lower(seg_s)).strip()
        if not _POSITIVE_COMPLIANCE_RE.search(seg_norm):
            continue
        seg_codes = [m.group(0).upper() for m in _PR_CODE_RE.finditer(seg_s)]
        if seg_codes:
            for sc in seg_codes:
                info = pr_meta.get(sc)
                if info is not None and (
                    not info.get("has_snapshot")
                    or str(info.get("selected_compliance") or "").upper() in ("WARN", "BLOCKED")
                ):
                    overclaimed = True
                    break
        elif detail_pr is not None:
            if not detail_pr.get("has_snapshot") or str(detail_pr.get("selected_compliance") or "").upper() in ("WARN", "BLOCKED"):
                overclaimed = True
        elif pr_meta:
            all_non_ok = all(
                (not v.get("has_snapshot")) or str(v.get("selected_compliance") or "").upper() in ("WARN", "BLOCKED")
                for v in pr_meta.values()
            )
            if all_non_ok:
                overclaimed = True
        if overclaimed:
            break
    if overclaimed:
        errors.append(
            "COMPLIANCE_OVERCLAIM: Không được khẳng định 'tuân thủ' hoặc 'không vi phạm' cho phiếu không có ảnh chụp "
            "hoặc phiếu có trạng thái hợp đồng WARN/BLOCKED."
        )

    # 4. SCOPE_NOT_STATED: câu hỏi về tuân thủ bắt buộc dùng {kiem_toan.pham_vi}
    requires_scope = bool(audit_meta.get("requires_scope")) or bool(
        _AUDIT_COMPLIANCE_QUERY_RE.search(_strip_accents_lower(user_prompt or ""))
    )
    if requires_scope and "kiem_toan.pham_vi" in slots:
        if is_slot_mode and "kiem_toan.pham_vi" not in found_slots:
            errors.append(
                "SCOPE_NOT_STATED: Câu trả lời về tuân thủ hợp đồng bắt buộc dùng ô {kiem_toan.pham_vi} để nêu rõ phạm vi kiểm tra."
            )
        elif not is_slot_mode:
            r_norm = _strip_accents_lower(rendered)
            if "luc lap phieu" not in r_norm and "dieu khoan hop dong da xac nhan" not in r_norm:
                errors.append(
                    "SCOPE_NOT_STATED: Câu trả lời về tuân thủ hợp đồng phải nêu rõ phạm vi kiểm tra lúc lập phiếu."
                )

    # 5. S1 (Fix 4B + 4C): TOTAL_SCOPE_MISMATCH — câu hỏi tổng số / tổng tiền không lọc ảnh chụp phải dùng {kiem_toan.tong_hop} và có đủ số liệu `all` + tách nguồn
    latest_q = audit_meta.get("latest_query")
    p_norm_all = re.sub(r"\s+", " ", _strip_accents_lower(user_prompt or "")).strip()
    if (
        isinstance(latest_q, dict)
        and isinstance(latest_q.get("all"), dict)
        and isinstance(latest_q.get("with_snapshot"), dict)
        and _AUDIT_TOTAL_QUERY_RE.search(p_norm_all)
        and not prompt_requests_snapshot_filter(user_prompt or "")
    ):
        all_cnt = int(latest_q["all"].get("count") or 0)
        all_sum = float(latest_q["all"].get("total_value_sum") or 0.0)
        snap_cnt = int(latest_q["with_snapshot"].get("count") or 0)
        if is_slot_mode and "kiem_toan.tong_hop" in slots and "kiem_toan.tong_hop" not in found_slots:
            errors.append(
                "TOTAL_SCOPE_MISMATCH: Câu hỏi tổng số/tổng tiền bắt buộc dùng ô {kiem_toan.tong_hop} "
                "để nêu đầy đủ số liệu toàn bộ (all) và tách theo nguồn phiếu."
            )
        elif all_cnt != snap_cnt:
            all_cnt_vn = _fmt_int(all_cnt)
            all_sum_vn = format_vn_number(all_sum, 2) or f"{all_sum:.2f}"
            asks_money = bool(_AUDIT_MONEY_QUERY_RE.search(p_norm_all))
            missing_all_cnt = not _vn_num_present(rendered, all_cnt_vn)
            missing_all_sum = asks_money and (not _vn_num_present(rendered, all_sum_vn))
            if missing_all_cnt or missing_all_sum:
                errors.append(
                    "TOTAL_SCOPE_MISMATCH: Câu hỏi tổng số/tổng tiền phải nêu đầy đủ số liệu toàn bộ (all) "
                    "bằng ô {kiem_toan.tong_hop}, không được chỉ nêu riêng nhóm có ảnh chụp kiểm tra hợp đồng."
                )
        if not is_slot_mode and isinstance(latest_q.get("by_origin"), dict):
            sim_g = latest_q["by_origin"].get("SIMULATED_HISTORY") or {}
            ag_g = latest_q["by_origin"].get("AGENT") or {}
            sim_cnt = int(sim_g.get("count") or 0)
            ag_cnt = int(ag_g.get("count") or 0)
            if sim_cnt > 0:
                r_norm_scope = re.sub(r"\s+", " ", _strip_accents_lower(rendered)).strip()
                has_sim_split = "lich su mo phong" in r_norm_scope and _vn_num_present(rendered, _fmt_int(sim_cnt))
                has_ag_split = (ag_cnt == 0) or (
                    "lap qua he thong" in r_norm_scope and _vn_num_present(rendered, _fmt_int(ag_cnt))
                )
                if not (has_sim_split and has_ag_split):
                    errors.append(
                        "TOTAL_SCOPE_MISMATCH: Câu hỏi tổng số/tổng tiền phải tách rõ nguồn phiếu "
                        "(phiếu lịch sử mô phỏng và phiếu lập qua hệ thống) bằng ô {kiem_toan.tong_hop}."
                    )

    # 6. S2.2 & S2.3 (Fix 4B): Không dùng "cảnh báo đổi phương án" và bắt buộc tên NCC đầy đủ khớp suppliers.name
    if "canh bao doi phuong an" in re.sub(r"\s+", " ", _strip_accents_lower(rendered)):
        errors.append(
            "WORDING_ERROR: Đổi phương án không phải cảnh báo hợp đồng; không viết 'cảnh báo đổi phương án'."
        )
    errors.extend(validate_supplier_names_in_audit(rendered))

    return list(dict.fromkeys(errors))


def build_audit_fallback_answer(
    tool_results_history: List[Tuple[str, Any]],
    user_prompt: str = "",
) -> Tuple[str, List[str]]:
    """
    RAG 4 (S2): Mẫu server chuẩn cho 5 dạng câu hỏi kiểm toán:
    1. Phiếu đã duyệt có cảnh báo hợp đồng
    2. Phiếu quản lý đổi phương án so với Agent + lý do
    3. Kiểm toán tuân thủ một mã phiếu PR-... (có hoặc không có ảnh chụp)
    4. NCC đang lệch dữ liệu với hợp đồng (MOQ, thời gian giao, giá vượt trần)
    5. Tổng giá trị / số lượng phiếu theo NCC / trạng thái
    """
    slots, meta = build_audit_slots(tool_results_history, user_prompt=user_prompt)
    latest_detail = meta.get("latest_detail")
    latest_query = meta.get("latest_query")
    latest_sup = meta.get("latest_sup")

    # Lỗi không tìm thấy phiếu hoặc NCC
    if isinstance(latest_detail, dict) and latest_detail.get("error"):
        return str(latest_detail.get("message") or f"Không tìm thấy phiếu đề xuất mã {latest_detail.get('code', '')}."), []
    for t_n, t_r in reversed(tool_results_history):
        if t_n == "get_supplier_compliance" and isinstance(t_r, dict) and t_r.get("error"):
            return str(t_r.get("message") or "Không tìm thấy nhà cung cấp được yêu cầu."), []

    parts: List[str] = []
    used: List[str] = []

    if isinstance(latest_detail, dict) and "kiem_toan.chi_tiet" in slots:
        tpl = "Kết quả kiểm toán ({kiem_toan.pham_vi}): {kiem_toan.chi_tiet}."
        if "dk_1.nguon" in slots and "dk_1.trich" in slots:
            tpl += " Nội dung điều khoản liên quan ({dk_1.nguon}): {dk_1.trich}"
        txt, u = render_slot_answer(tpl, slots)
        parts.append(txt)
        used.extend(u)
    elif isinstance(latest_sup, dict) and "kiem_toan.danh_sach_ncc" in slots:
        if "kiem_toan.so_ncc_lech" in slots:
            tpl = "Phát hiện {kiem_toan.so_ncc_lech} lệch dữ liệu hoặc dưới cam kết hợp đồng ({kiem_toan.pham_vi}):\n{kiem_toan.danh_sach_ncc}"
        else:
            tpl = "Kết quả đối chiếu hợp đồng ({kiem_toan.pham_vi}): {kiem_toan.danh_sach_ncc}"
        txt, u = render_slot_answer(tpl, slots)
        parts.append(txt)
        used.extend(u)
    elif isinstance(latest_query, dict) and "kiem_toan.danh_sach" in slots:
        fa = latest_query.get("filters_applied") or {}
        total_cnt = int(latest_query.get("total_count") or 0)
        p_norm = _strip_accents_lower(user_prompt or "")
        is_sum_q = bool(_AUDIT_TOTAL_QUERY_RE.search(p_norm))
        if total_cnt == 0:
            tpl = "Không có phiếu đề xuất nào khớp điều kiện ({kiem_toan.so_phieu}, tổng {kiem_toan.tong_tien}; {kiem_toan.pham_vi})."
        elif is_sum_q and "kiem_toan.tong_hop" in slots:
            sup_lbl = " với {kiem_toan.ten_ncc}" if "kiem_toan.ten_ncc" in slots else ""
            scope_lbl = " ({kiem_toan.pham_vi})" if (meta.get("requires_scope") and "kiem_toan.pham_vi" in slots) else ""
            tpl = (
                f"Tổng hợp các phiếu phù hợp{sup_lbl}{scope_lbl}: {{kiem_toan.tong_hop}}.\n"
                "{kiem_toan.danh_sach}"
            )
        elif fa.get("option_changed") is True:
            tpl = (
                "Có {kiem_toan.so_phieu} quản lý đổi phương án so với khuyến nghị của Agent (tổng {kiem_toan.tong_tien}; {kiem_toan.pham_vi}):\n"
                "{kiem_toan.danh_sach}"
            )
        elif fa.get("selected_compliance") or fa.get("check_code"):
            tpl = (
                "Tìm thấy {kiem_toan.so_phieu} khớp điều kiện kiểm tra hợp đồng (tổng {kiem_toan.tong_tien}; {kiem_toan.pham_vi}):\n"
                "{kiem_toan.danh_sach}"
            )
        else:
            tpl = (
                "Tìm thấy {kiem_toan.so_phieu} khớp điều kiện (tổng {kiem_toan.tong_tien}; {kiem_toan.pham_vi}):\n"
                "{kiem_toan.danh_sach}"
            )
        txt, u = render_slot_answer(tpl, slots)
        parts.append(txt)
        used.extend(u)

    if not parts:
        return "Không có dữ liệu kiểm toán phù hợp để trả lời.", []
    return "\n\n".join(parts), list(dict.fromkeys(used))

