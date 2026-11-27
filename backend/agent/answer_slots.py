"""
Xây dựng danh mục ô số liệu tự mang nhãn, kiểm tra câu trả lời thô và điền ô cho Agent (A4).
"""
import re
from typing import Any, Dict, List, Optional, Tuple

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
    re.compile(r"\b[A-Z]{2}_\d+\b"),
    re.compile(r"\bPR-\d{8}-\d{4}\b"),
)
_PERIOD_28_RE = re.compile(r"28\s*ngày|4\s*tuần|bốn\s*tuần|tháng", re.IGNORECASE)
_PERIOD_7_RE = re.compile(r"(?<!\d\s)(?<!bốn\s)(?:tuần\s*sau|tuần\s*tới)|7\s*ngày|bảy\s*ngày|một\s*tuần|1\s*tuần", re.IGNORECASE)
_OPT_PREFIX_RE = re.compile(r"\{(pa_(?:khuyen_nghi|nhanh_nhat|can_bang|re_nhat))\.[a-z_]+\}")


def _fmt_int(val: Any) -> str:
    return format_vn_number(val, 0) or "0"


def _fmt_1d(val: Any) -> str:
    return format_vn_number(val, 1) or "0,0"


def _fmt_2d(val: Any) -> str:
    return format_vn_number(val, 2) or "0,00"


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
            "value": f"{sname}, giao {lt} ngày",
            "desc": f"tên NCC và số ngày giao của {label}",
        }
    if opt.get("unit_price") is not None:
        slots[f"{prefix}.don_gia"] = {
            "value": fmt_money(opt["unit_price"], cur),
            "desc": f"đơn giá của {label}",
        }
    slots[f"{prefix}.thoi_gian_giao"] = {
        "value": f"{lt} ngày",
        "desc": f"thời gian giao của {label}",
    }
    if qty > 0:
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
                slots[f"du_bao_{h}.khoang"] = {
                    "value": f"{lo_num}–{hi_num} đv (khoảng 80%, {h} ngày)",
                    "desc": f"khoảng dự báo thấp–cao (80%) cho kỳ {h} ngày",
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
                "value": f"{_fmt_1d(latest_rk['days_of_cover'])} ngày (theo tồn tại kho)",
                "desc": "số ngày đủ hàng tính theo tồn tại kho",
            }
        if latest_rk.get("risk_level"):
            r_vi = _RISK_VI.get(str(latest_rk["risk_level"]).upper(), str(latest_rk["risk_level"]))
            slots["rui_ro.muc"] = {
                "value": r_vi,
                "desc": "mức rủi ro tồn kho",
            }
        rr = latest_rk.get("risk_reason")
        if isinstance(rr, dict) and rr.get("text"):
            slots["rui_ro.ly_do"] = {
                "value": str(rr["text"]),
                "desc": "lý do xếp mức rủi ro",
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
    if latest_ev and isinstance(latest_ev.get("options"), dict):
        opts = latest_ev["options"]
        rec_key = str(latest_ev.get("recommended_option") or "").upper()
        if rec_key in opts and isinstance(opts[rec_key], dict):
            _add_option_slots(slots, opt_sids, "pa_khuyen_nghi", "phương án khuyến nghị", opts[rec_key])
        for prefix, key, label in _OPT_SLOTS:
            if key in opts and isinstance(opts[key], dict):
                _add_option_slots(slots, opt_sids, prefix, label, opts[key])
    elif latest_rk and isinstance(latest_rk.get("recommended_option"), dict):
        # A5: Lấy ngay pa_khuyen_nghi.* từ get_stock_risk kể cả khi chưa gọi evaluate_supplier_options
        rk_rec = dict(latest_rk["recommended_option"])
        if rk_rec.get("option_type") != "DEFAULT_FALLBACK":
            rk_qty = latest_rk.get("recommended_qty")
            if rk_qty is not None and int(rk_qty) == 0:
                rk_rec["qty"] = 0
                rk_rec["total_value"] = None
            elif rk_qty is not None:
                rk_rec["qty"] = int(rk_qty)
            _add_option_slots(slots, opt_sids, "pa_khuyen_nghi", "phương án khuyến nghị", rk_rec)

    # 4. Phiếu đề xuất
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
    else:
        skip = pr_skipped_reason or (
            latest_pr.get("purchase_request_skipped_reason") if isinstance(latest_pr, dict) else None
        )
        # Chỉ đưa ô lý do không lập phiếu khi thực sự có yêu cầu lập phiếu hoặc bị chặn lập phiếu
        if skip and (
            has_pr_intent
            or (isinstance(latest_pr, dict) and latest_pr.get("error"))
            or (latest_rk and latest_rk.get("qty_note"))
        ):
            slots["phieu.ly_do_khong_lap"] = {
                "value": str(skip),
                "desc": "lý do hệ thống không lập phiếu",
            }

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
        extra_rules.append("- Bắt buộc nêu {phieu.ma} và {phieu.trang_thai} (chờ người quản lý phê duyệt).")
    elif "phieu.ly_do_khong_lap" in slots:
        extra_rules.append("- Bắt buộc nêu {phieu.ly_do_khong_lap} để giải thích lý do không lập phiếu.")
    if is_viewer and has_pr_intent:
        extra_rules.append("- Bắt buộc nói rõ tài khoản Quan sát chỉ được xem, không có quyền lập phiếu.")
    if any(k.startswith("pa_") for k in slots):
        extra_rules.append(
            "- Dùng đúng tiền tố ô phương án (pa_nhanh_nhat.* cho nhanh nhất, pa_re_nhat.* cho rẻ nhất, "
            "pa_can_bang.* cho cân bằng, pa_khuyen_nghi.* cho khuyến nghị); không tráo nhãn."
        )
        if not has_pr_intent:
            extra_rules.append(
                "- Khi người dùng hỏi đánh giá/xếp hạng các phương án, hãy liệt kê đủ phương án nhanh nhất, "
                "cân bằng, rẻ nhất (tên, đơn giá, tổng tiền, ngày giao, điểm) và nêu rõ phương án khuyến nghị."
            )
    if any(k.startswith("du_bao_") for k in slots):
        extra_rules.append(
            "- Nếu câu hỏi có nhắc mức thấp, mức cao, khoảng hoặc P90 thì BẮT BUỘC dùng cả ô du_bao_*.tb và du_bao_*.khoang."
        )

    sys_msg = (
        "Bạn viết câu trả lời cuối bằng tiếng Việt ngắn gọn, tự nhiên, CHỈ sử dụng các ô số liệu {ten_o} được cung cấp.\n"
        "QUY TẮC TUYỆT ĐỐI:\n"
        "1. Mọi con số (dự báo, khoảng, tồn kho, ROP, số lượng, đơn giá, tổng tiền, điểm, số ngày, ngày tháng) PHẢI viết bằng ô {ten_o}.\n"
        "2. KHÔNG tự viết bất kỳ chữ số nào ngoài ô {ten_o} (trừ mã SKU như FOODS_3_795, mã cửa hàng như CA_1, mã phiếu).\n"
        "3. KHÔNG đánh số thứ tự bằng chữ số (không viết 1., 2., 3. — chỉ dùng gạch đầu dòng '-').\n"
        "4. TUYỆT ĐỐI KHÔNG chép lại cụm số kỳ từ câu hỏi (KHÔNG viết '7 ngày tới', '28 ngày tới', '4 tuần tới', '80%', 'P90') và KHÔNG lặp lại đơn vị sau ô vì mỗi ô đã tự mang sẵn kỳ, khoảng ngày và đơn vị.\n"
        "5. KHÔNG bọc ô trong dấu ngoặc kép hay backtick.\n\n"
        "VÍ DỤ HỢP LỆ:\n"
        "- Dự báo tuần: Dự báo nhu cầu cho FOODS_3_795 tại CA_1 là {du_bao_7.tb}, với khoảng thấp–cao {du_bao_7.khoang}.\n"
        "- Dự báo kỳ dài: Dự báo nhu cầu cho HOBBIES_1_030 tại CA_1 là {du_bao_28.tb}, với khoảng thấp–cao {du_bao_28.khoang}.\n"
        "- Lập phiếu: Dự báo cho FOODS_3_795 tại CA_1 là {du_bao_7.tb}. Tồn hiện tại {ton.tong}, rủi ro mức {rui_ro.muc}. "
        "Đã lập phiếu {phieu.ma} ở trạng thái {phieu.trang_thai} (chờ người quản lý phê duyệt) theo phương án khuyến nghị {pa_khuyen_nghi.ten}, "
        "đơn giá {pa_khuyen_nghi.don_gia}, tổng {pa_khuyen_nghi.tong_tien}, giao dự kiến {pa_khuyen_nghi.ngay_giao}."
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


def _extract_digits_outside_slots(raw_answer: str) -> List[str]:
    without_slots = _SLOT_RE.sub(" ", raw_answer)
    cleaned = without_slots
    for pat in _ALLOWED_ID_RES:
        cleaned = pat.sub(" ", cleaned)
    return re.findall(r"\d+(?:[.,]\d+)?", cleaned)


def validate_slot_answer(
    raw_answer: str,
    slots: Dict[str, Dict[str, str]],
    option_supplier_ids: Optional[Dict[str, int]] = None,
) -> List[str]:
    """
    Kiểm tra câu trả lời thô theo 4 quy tắc A4.3.
    Trả về danh sách lỗi cụ thể bằng tiếng Việt (rỗng = hợp lệ).
    """
    errors: List[str] = []
    txt = (raw_answer or "").strip()
    if not txt:
        return ["Câu trả lời rỗng."]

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

    # 2. Chữ số nằm ngoài ô (ngoại trừ mã SKU, mã cửa hàng, mã phiếu)
    bad_digits = _extract_digits_outside_slots(txt)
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
            # Nếu một câu chứa cả hai nhãn (câu so sánh), tách theo dấu phẩy để kiểm tra từng vế
            clauses = [c.strip() for c in sent.split(",") if c.strip()] if (has_cheap_lbl and has_fast_lbl) else [sent]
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
