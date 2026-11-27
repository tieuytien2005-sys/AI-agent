import json
import logging
import re
import time
import datetime as dt
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
import httpx
from openai import OpenAI, APITimeoutError
import backend.core.config as config
from backend.core.business_date import get_business_context
from backend.core.database import get_db, execute_sql, text
from backend.core.vn_format import fmt_date, fmt_date_range, fmt_money, fmt_number, format_vn_number
from backend.agent.answer_slots import (
    build_answer_slots,
    build_slot_prompt_instruction,
    render_slot_answer,
    validate_slot_answer,
)
from backend.agent.tool_registry import TOOLS, execute_tool

logger = logging.getLogger("procurement_backend")
_AGENT_RUNS_SCHEMA_CHECKED = False
STALE_RUN_ERROR_MESSAGE = "Phiên bị gián đoạn trước khi hoàn tất."


def _ensure_agent_runs_columns() -> None:
    global _AGENT_RUNS_SCHEMA_CHECKED
    if _AGENT_RUNS_SCHEMA_CHECKED:
        return
    try:
        with get_db() as session:
            session.execute(text("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS timed_out BOOLEAN NOT NULL DEFAULT FALSE;"))
            session.execute(text("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS timeout_stage TEXT NULL;"))
            session.execute(text("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS duration_ms INTEGER NULL;"))
            session.execute(text("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ NULL;"))
            session.execute(text("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS deleted_by INTEGER NULL REFERENCES users(id);"))
            session.execute(text("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS final_answer_raw TEXT;"))
            session.execute(text("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS final_answer_slots_used JSONB;"))
            session.execute(text("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS final_answer_rewrites INTEGER NOT NULL DEFAULT 0;"))
            session.execute(text("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS final_answer_validation_errors JSONB;"))
            session.execute(text("CREATE INDEX IF NOT EXISTS idx_agent_runs_owner_active ON agent_runs (triggered_by, deleted_at, started_at DESC);"))
            # Đảm bảo constraint final_answer_source chấp nhận MODEL_SLOTS
            cons = session.execute(
                text(
                    """SELECT conname, pg_get_constraintdef(oid) AS condef
                       FROM pg_constraint
                       WHERE conrelid = 'agent_runs'::regclass
                         AND contype = 'c'
                         AND pg_get_constraintdef(oid) LIKE '%final_answer_source%'"""
                )
            ).fetchall()
            needs_update = any("MODEL_SLOTS" not in str(c[1]) for c in cons)
            if needs_update:
                for c in cons:
                    session.execute(text(f'ALTER TABLE agent_runs DROP CONSTRAINT IF EXISTS "{c[0]}";'))
                session.execute(
                    text(
                        "ALTER TABLE agent_runs ADD CONSTRAINT chk_agent_runs_final_answer_source "
                        "CHECK (final_answer_source IS NULL OR final_answer_source IN ('MODEL', 'MODEL_SLOTS', 'SERVER_TEMPLATE'));"
                    )
                )
        _AGENT_RUNS_SCHEMA_CHECKED = True
    except Exception:
        pass


def cleanup_stale_agent_runs() -> int:
    """Chuyển các phiên RUNNING quá hạn (AGENT_RUN_TIMEOUT_SECONDS + 60 giây) sang FAILED/STALE (A7)."""
    _ensure_agent_runs_columns()
    cutoff_s = float(config.AGENT_RUN_TIMEOUT_SECONDS) + 60.0
    stale_rows = execute_sql(
        """SELECT id, output_summary
           FROM agent_runs
           WHERE status = 'RUNNING'
             AND started_at < now() - make_interval(secs => %(cutoff_s)s)""",
        {"cutoff_s": cutoff_s},
    )
    if not stale_rows:
        return 0

    with get_db() as session:
        for row in stale_rows:
            existing: Dict[str, Any] = {}
            raw_sum = row.get("output_summary")
            if isinstance(raw_sum, dict):
                existing = dict(raw_sum)
            elif isinstance(raw_sum, str) and raw_sum.strip():
                try:
                    parsed = json.loads(raw_sum)
                    if isinstance(parsed, dict):
                        existing = parsed
                except Exception:
                    existing = {}
            existing.update(
                {
                    "agent_run_id": row["id"],
                    "status": "FAILED",
                    "timed_out": True,
                    "timeout_stage": "STALE",
                    "error": STALE_RUN_ERROR_MESSAGE,
                    "error_message": STALE_RUN_ERROR_MESSAGE,
                }
            )
            session.execute(
                text(
                    """UPDATE agent_runs
                       SET status = 'FAILED',
                           timed_out = TRUE,
                           timeout_stage = 'STALE',
                           output_summary = %(summary)s,
                           finished_at = COALESCE(finished_at, GREATEST(started_at, now()))
                       WHERE id = %(id)s AND status = 'RUNNING'"""
                ),
                {"id": row["id"], "summary": json.dumps(existing, ensure_ascii=False)},
            )
    return len(stale_rows)


def _fmt_sec(seconds: float) -> str:
    val = float(seconds)
    return format_vn_number(val, 0 if val.is_integer() else 1) or "0"

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "system_prompt.md"

_RISK_VI = {"HIGH": "Cao", "MEDIUM": "Trung bình", "LOW": "Thấp", "NONE": "An toàn"}
_OPT_VI = {"FASTEST": "Nhanh nhất", "BALANCED": "Cân bằng", "CHEAPEST": "Rẻ nhất"}


def _load_system_prompt() -> str:
    if PROMPT_PATH.exists():
        with open(PROMPT_PATH, "r", encoding="utf-8") as f:
            return f.read()
    return "Bạn là AI Procurement Agent hỗ trợ kiểm tra tồn kho và tạo phiếu đề xuất mua hàng DRAFT."


def _build_business_date_prompt_header(biz_ctx: Dict[str, Any]) -> str:
    bd = dt.date.fromisoformat(biz_ctx["business_date"])
    w_start = bd + dt.timedelta(days=1)
    w_end = bd + dt.timedelta(days=7)
    m_end = bd + dt.timedelta(days=28)
    mode_label = "dữ liệu mô phỏng Walmart M5" if biz_ctx.get("mode") == "SIMULATION" else "chế độ trực tiếp"
    return (
        f"Ngày nghiệp vụ ({mode_label}): {fmt_date(bd)}.\n"
        f'"Hôm nay" = {fmt_date(bd)}; "tuần sau" = {fmt_date_range(w_start, w_end)}; '
        f'"28 ngày tới" = {fmt_date_range(w_start, m_end)}.\n'
        "Không tự đặt hoặc đoán ngày. Mọi ngày giao, ngày hết hàng do hệ thống tự tính.\n\n"
    )


def _strip_non_metric_tokens(text_val: str) -> str:
    """Loại bỏ mã SKU, mã kho, mã phiếu, nhãn phân vị và ngày tháng trước khi trích số liệu."""
    s = text_val
    # Mã định danh (SKU, kho, phiếu, NCC, mã phiên)
    s = re.sub(r"\b(FOODS|HOBBIES|HOUSEHOLD)[_\s-]\d+[_\s-]\d+\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\b(CA|TX|WI)[_\s-]\d+\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\bPR-[A-Z0-9-]+\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\bSUP_[A-Z0-9_]+\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\bP(?:10|50|90)\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"#\d+\b", " ", s)
    # Ngày và khoảng ngày
    s = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", s)
    s = re.sub(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\s*[–—-]\s*\d{1,2}/\d{1,2}(?:/\d{2,4})?\b", " ", s)
    s = re.sub(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b", " ", s)
    s = re.sub(r"\bngày\s+\d{1,2}(?:\s+tháng\s+\d{1,2})?(?:\s+năm\s+\d{4})?\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\btháng\s+\d{1,2}(?:/\d{4}|\s+năm\s+\d{4})?\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\bnăm\s+\d{4}\b", " ", s, flags=re.IGNORECASE)
    # Thang điểm /100 và nhãn khoảng tin cậy 80%
    s = re.sub(r"/\s*100\b", " ", s)
    s = re.sub(r"\b(?:khoảng\s+)?80\s*%", " ", s, flags=re.IGNORECASE)
    return s


def _parse_locale_number(token: str) -> Optional[float]:
    tok = token.strip()
    if not tok:
        return None
    try:
        # 1.250 hoặc 1.250,50 (định dạng Việt Nam)
        if re.match(r"^\d{1,3}(?:\.\d{3})+(?:,\d+)?$", tok):
            return float(tok.replace(".", "").replace(",", "."))
        # 84,86 (thập phân Việt Nam)
        if re.match(r"^\d+,\d+$", tok):
            return float(tok.replace(",", "."))
        # 1,250 hoặc 1,250.50 (định dạng Anh)
        if re.match(r"^\d{1,3}(?:,\d{3})+(?:\.\d+)?$", tok):
            return float(tok.replace(",", ""))
        return float(tok)
    except ValueError:
        return None


def _collect_reference_numbers(obj: Any, refs: List[float], key_name: str = "") -> None:
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, (int, float)):
        v = float(obj)
        refs.append(v)
        # Chỉ nhân 100 với các trường tỷ lệ/độ tin cậy (ví dụ on_time_rate=0.942 -> 94.2%)
        if (key_name.endswith("_rate") or key_name in ("confidence", "applied_discount_rate")) and 0.0 <= v <= 1.0:
            refs.append(v * 100.0)
        return
    if isinstance(obj, list):
        for item in obj:
            _collect_reference_numbers(item, refs)
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            _collect_reference_numbers(v, refs, str(k))
        # Bổ sung trực tiếp các trường tổng mean / khoảng thấp-cao và phép nhân trung bình × số ngày
        for k in ("total_mean", "total_low", "total_high"):
            v_tot = obj.get(k)
            if isinstance(v_tot, (int, float)) and not isinstance(v_tot, bool):
                refs.append(float(v_tot))
        rop_val = obj.get("reorder_point")
        if isinstance(rop_val, (int, float)) and not isinstance(rop_val, bool):
            refs.extend([round(float(rop_val) * 1.3, 1), round(float(rop_val) * 1.5, 1), 1.3, 1.5, 2.0])
        h = obj.get("horizon_days")
        if isinstance(h, (int, float)) and not isinstance(h, bool):
            for k in ("avg_daily_mean", "avg_daily_p10", "avg_daily_p50", "avg_daily_p90"):
                avg_v = obj.get(k)
                if isinstance(avg_v, (int, float)) and not isinstance(avg_v, bool):
                    refs.append(float(avg_v) * float(h))
        # Bổ sung chênh lệch chi phí và chênh lệch ngày giao giữa các phương án NCC
        opts = obj.get("options")
        if isinstance(opts, dict):
            opt_list = [o for o in opts.values() if isinstance(o, dict)]
            for i in range(len(opt_list)):
                for j in range(i + 1, len(opt_list)):
                    tv1, tv2 = opt_list[i].get("total_value"), opt_list[j].get("total_value")
                    if isinstance(tv1, (int, float)) and isinstance(tv2, (int, float)):
                        refs.append(abs(float(tv1) - float(tv2)))
                    lt1, lt2 = opt_list[i].get("lead_time_days"), opt_list[j].get("lead_time_days")
                    if isinstance(lt1, (int, float)) and isinstance(lt2, (int, float)):
                        refs.append(abs(float(lt1) - float(lt2)))


def verify_answer_numbers(answer: str, tool_results: List[Any]) -> List[float]:
    """
    Đối chiếu mọi số trong final_answer với kết quả các tool trong phiên.
    Chấp nhận sai lệch làm tròn ±1 đơn vị hoặc ±2% với số > 50, hoặc P50_avg × horizon_days.
    Trả về danh sách các số chưa đối chiếu được (không sửa câu trả lời).
    """
    if not answer or not tool_results:
        return []
    refs: List[float] = []
    _collect_reference_numbers(tool_results, refs)
    if not refs:
        return []

    cleaned = _strip_non_metric_tokens(answer)
    unverified: List[float] = []
    seen = set()

    for m in re.finditer(r"(?<![A-Za-z0-9_])\d+(?:[.,]\d+)*(?![A-Za-z0-9_])", cleaned):
        num = _parse_locale_number(m.group(0))
        if num is None:
            continue
        matched = any(
            abs(num - ref) <= 1.0 or (abs(ref) > 50.0 and abs(num - ref) <= 0.02 * abs(ref))
            for ref in refs
        )
        if not matched:
            val: float = int(num) if num.is_integer() else round(num, 4)
            if val not in seen:
                seen.add(val)
                unverified.append(val)
    return unverified


def _collect_decimal_display_refs(obj: Any, refs: List[Tuple[float, str]]) -> None:
    """Thu thập các số có phần thập phân từ kết quả tool kèm chuỗi hiển thị vi-VN."""
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, (int, float)):
        v = float(obj)
        if not v.is_integer():
            disp = format_vn_number(v, 1)
            if disp:
                refs.append((v, disp))
        return
    if isinstance(obj, list):
        for item in obj:
            _collect_decimal_display_refs(item, refs)
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                fv = float(v)
                if not fv.is_integer():
                    raw_disp = obj.get(f"{k}_display")
                    if isinstance(raw_disp, str) and raw_disp.strip():
                        # Bỏ mã tiền tệ phía sau nếu có (ví dụ "123,88 USD" -> "123,88")
                        disp = raw_disp.strip().split()[0]
                    else:
                        disp = format_vn_number(fv, 1) or ""
                    if disp:
                        refs.append((fv, disp))
            elif isinstance(v, (dict, list)):
                _collect_decimal_display_refs(v, refs)


def normalize_answer_numbers(
    answer: str,
    tool_results: List[Any],
) -> Tuple[str, bool, List[Dict[str, str]]]:
    """
    Chuẩn hóa lưới an toàn phía server (B3):
    Thay các số thập phân kiểu Anh (\\d+\\.\\d+) khớp một số có phần thập phân đã đối chiếu
    (sai lệch <= 0.05) bằng chuỗi _display kiểu vi-VN.
    Không đụng tới ngày tháng, mã SKU/phiếu, hoặc số nguyên phân cách nghìn kiểu vi-VN (3.421).
    """
    if not answer or not tool_results:
        return answer, False, []

    decimal_refs: List[Tuple[float, str]] = []
    _collect_decimal_display_refs(tool_results, decimal_refs)
    if not decimal_refs:
        return answer, False, []

    protected_spans: List[Tuple[int, int]] = []
    for pat in (
        r"\b(?:FOODS|HOBBIES|HOUSEHOLD)[_\s-]\d+[_\s-]\d+\b",
        r"\bPR-[A-Z0-9-]+\b",
        r"\b\d{4}-\d{2}-\d{2}\b",
        r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b",
    ):
        for m in re.finditer(pat, answer, flags=re.IGNORECASE):
            protected_spans.append((m.start(), m.end()))

    def _in_protected(start: int, end: int) -> bool:
        return any(ps <= start and end <= pe for ps, pe in protected_spans)

    tokens_changed: List[Dict[str, str]] = []

    def _repl(m: re.Match) -> str:
        if _in_protected(m.start(), m.end()):
            return m.group(0)
        tok = m.group(1)
        try:
            tok_val = float(tok)
        except ValueError:
            return tok
        best_match: Optional[Tuple[float, str]] = None
        best_diff = 0.0500001
        for ref_val, disp in decimal_refs:
            diff = abs(tok_val - ref_val)
            if diff <= best_diff:
                best_diff = diff
                best_match = (ref_val, disp)
        if best_match is None:
            return tok
        new_tok = best_match[1]
        if new_tok != tok:
            tokens_changed.append({"from": tok, "to": new_tok})
        return new_tok

    normalized = re.sub(r"(?<![A-Za-z0-9_./-])(\d+\.\d+)(?![A-Za-z0-9_./-])", _repl, answer)
    return normalized, len(tokens_changed) > 0, tokens_changed


def _has_meaningful_numbers(text_val: str) -> bool:
    if not text_val or not text_val.strip():
        return False
    cleaned = _strip_non_metric_tokens(text_val)
    return bool(re.search(r"\d", cleaned))


def build_server_fallback_answer(
    tool_results_history: List[Tuple[str, Any]],
    created_pr_code: Optional[str] = None,
    biz_ctx: Optional[Dict[str, Any]] = None,
) -> str:
    """Sinh câu trả lời dự phòng bằng tiếng Việt từ kết quả tool khi mô hình trả rỗng hoặc chung chung."""
    by_name: Dict[str, Any] = {}
    for name, res in tool_results_history:
        by_name[name] = res

    pr = by_name.get("create_purchase_request") if isinstance(by_name.get("create_purchase_request"), dict) else None
    ev = by_name.get("evaluate_supplier_options") if isinstance(by_name.get("evaluate_supplier_options"), dict) else None
    fc = by_name.get("get_forecasts_summary") if isinstance(by_name.get("get_forecasts_summary"), dict) else None
    rk = by_name.get("get_stock_risk") if isinstance(by_name.get("get_stock_risk"), dict) else None

    if pr and pr.get("code"):
        code = pr["code"]
        rec_opt = pr.get("recommended_option") or (ev or {}).get("recommended_option") or ""
        opt_vi = _OPT_VI.get(rec_opt, rec_opt)
        currency = pr.get("currency") or "USD"
        total_txt = fmt_money(pr.get("total_value", 0), currency)
        parts = [f"Đã lập phiếu đề xuất {code} (trạng thái Nháp, cần người quản lý phê duyệt)."]
        if pr.get("summary"):
            parts.append(str(pr["summary"]))
        else:
            parts.append(f"Khuyến nghị phương án {opt_vi}, tổng {total_txt}.")
        if pr.get("recommendation_reason"):
            parts.append(str(pr["recommendation_reason"]))
        return " ".join(parts)

    if pr and pr.get("purchase_request_skipped_reason"):
        return str(pr["purchase_request_skipped_reason"])

    if ev and isinstance(ev.get("options"), dict) and not fc:
        lines_ev = []
        for k in ("FASTEST", "BALANCED", "CHEAPEST"):
            o = ev["options"].get(k)
            if isinstance(o, dict):
                cur = o.get("currency") or ev.get("currency") or "USD"
                lines_ev.append(
                    f"{_OPT_VI.get(k, k)}: {o.get('supplier_name')}, giao {o.get('lead_time_days')} ngày, "
                    f"đơn giá {fmt_money(o.get('unit_price', 0), cur)}, "
                    f"tổng {fmt_money(o.get('total_value', 0), cur)} ({fmt_number(o.get('qty', 0), 0)} đv), "
                    f"điểm {fmt_number(o.get('score', 0), 2)}/100"
                )
        rec_reason = ev.get("recommendation_reason") or ""
        return ("; ".join(lines_ev) + (f". {rec_reason}" if rec_reason else ".")).strip()

    if fc and isinstance(fc.get("products"), list) and fc["products"]:
        prod = fc["products"][0]
        h = int(prod.get("horizon_days") or 0)
        p_start = prod.get("period_start")
        p_end = prod.get("period_end")
        range_txt = fmt_date_range(p_start, p_end) if p_start and p_end else ""
        tot_p50 = prod.get("total_demand_p50")
        tot_p90 = prod.get("total_demand_p90")
        if tot_p90 is None and prod.get("avg_daily_p90") is not None and h > 0:
            tot_p90 = float(prod["avg_daily_p90"]) * h
        sku = prod.get("sku_code", "")
        store = prod.get("store_code", fc.get("store_code", ""))
        period_part = f" ({range_txt})" if range_txt else ""
        if prod.get("basis") == "MEAN" and prod.get("total_mean") is not None:
            tot_mean_txt = prod.get("total_mean_display") or format_vn_number(prod["total_mean"], 1)
            tot_low = prod.get("total_low")
            tot_high = prod.get("total_high")
            if tot_low is not None and tot_high is not None:
                low_txt = prod.get("total_low_display") or format_vn_number(tot_low, 1)
                high_txt = prod.get("total_high_display") or format_vn_number(tot_high, 1)
                msg = (
                    f"Dự báo {h} ngày tới{period_part} cho {sku} tại {store}: "
                    f"dự báo trung bình khoảng {tot_mean_txt} đv, "
                    f"khoảng thấp–cao (khoảng 80%) {low_txt}–{high_txt} đv."
                )
            else:
                msg = (
                    f"Dự báo {h} ngày tới{period_part} cho {sku} tại {store}: "
                    f"dự báo trung bình khoảng {tot_mean_txt} đv."
                )
        else:
            msg = (
                f"Dự báo {h} ngày tới{period_part} cho {sku} tại {store}: "
                f"khoảng {fmt_number(tot_p50 or 0, 0)} đv (P50), "
                f"tối đa khoảng {fmt_number(tot_p90 or 0, 0)} đv (P90)."
            )
        if rk:
            risk_vi = _RISK_VI.get(str(rk.get("risk_level", "")).upper(), str(rk.get("risk_level", "")))
            msg += f" Tồn hiện tại {fmt_number(rk.get('on_hand', 0), 0)} đv, rủi ro {risk_vi}."
        return msg

    if rk:
        risk_vi = _RISK_VI.get(str(rk.get("risk_level", "")).upper(), str(rk.get("risk_level", "")))
        loc_prefix = f"{rk.get('sku_code')} chỉ bán ở {rk.get('store_code')}. " if rk.get("location_resolved") == "auto_single" else ""
        stockout_txt = f", dự kiến hết hàng {fmt_date(rk['projected_stockout_date'])}" if rk.get("projected_stockout_date") else ""
        base_msg = (
            f"{loc_prefix}Kiểm tra tồn kho {rk.get('sku_code')} tại {rk.get('store_code')}: "
            f"tồn hiện tại {fmt_number(rk.get('on_hand', 0), 0)} đv, "
            f"đủ bán khoảng {fmt_number(rk.get('days_of_cover', 0), 1)} ngày{stockout_txt}, rủi ro {risk_vi}."
        )
        if rk.get("qty_note"):
            base_msg += f" {rk['qty_note']}"
        return base_msg

    if ev and isinstance(ev.get("options"), dict):
        rec = ev.get("recommended_option", "")
        return ev.get("recommendation_reason") or f"Khuyến nghị phương án {_OPT_VI.get(rec, rec)}."

    return f"Đã hoàn tất xử lý yêu cầu (mã phiếu: {created_pr_code or 'không tạo phiếu'})."


def finalize_agent_answer(
    raw_model_answer: str,
    tool_results_history: List[Tuple[str, Any]],
    created_pr_code: Optional[str] = None,
    biz_ctx: Optional[Dict[str, Any]] = None,
    is_direct_po: bool = False,
) -> Tuple[str, str, List[float]]:
    """
    Quyết định final_answer, final_answer_source ('MODEL'|'SERVER_TEMPLATE') và danh sách số chưa đối chiếu.
    """
    cleaned_raw = (raw_model_answer or "").strip()
    if is_direct_po and cleaned_raw:
        return cleaned_raw, "MODEL", []

    if not _has_meaningful_numbers(cleaned_raw) and tool_results_history:
        fallback = build_server_fallback_answer(tool_results_history, created_pr_code, biz_ctx)
        unverified = verify_answer_numbers(fallback, [r for _, r in tool_results_history])
        return fallback, "SERVER_TEMPLATE", unverified

    if not cleaned_raw:
        fallback = build_server_fallback_answer(tool_results_history, created_pr_code, biz_ctx)
        return fallback, "SERVER_TEMPLATE", []

    unverified = verify_answer_numbers(cleaned_raw, [r for _, r in tool_results_history])
    return cleaned_raw, "MODEL", unverified


def _prompt_asks_specific_date(user_prompt: str) -> bool:
    p = (user_prompt or "").lower()
    return bool(
        re.search(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b|\b\d{4}-\d{2}-\d{2}\b|ngày\s+\d{1,2}\b|từng\s+ngày|chi\s+tiết\s+ngày", p)
    )


def compact_tool_result_for_llm(tool_name: str, result_obj: Any, user_prompt: str = "") -> str:
    """
    Rút gọn kết quả công cụ gửi cho mô hình để giảm tokens_in và tránh nhiễu (A5).
    Bản đầy đủ vẫn được lưu trong agent_tool_calls.result và dùng để dựng ô số liệu.
    """
    if isinstance(result_obj, dict) and "error" in result_obj:
        compact_err = {
            k: result_obj[k]
            for k in ("error", "message", "purchase_request_skipped_reason", "qty_note", "available_locations", "valid_locations")
            if result_obj.get(k) is not None
        }
        return json.dumps(compact_err or result_obj, ensure_ascii=False, default=str)

    if tool_name == "get_forecasts_summary" and isinstance(result_obj, dict):
        keep_daily = _prompt_asks_specific_date(user_prompt)
        compact_prods = []
        for p in result_obj.get("products") or []:
            if not isinstance(p, dict):
                continue
            item: Dict[str, Any] = {
                k: p[k]
                for k in (
                    "sku_code",
                    "store_code",
                    "basis",
                    "horizon_days",
                    "period_start",
                    "period_end",
                    "total_mean",
                    "total_mean_display",
                    "total_low",
                    "total_low_display",
                    "total_high",
                    "total_high_display",
                    "interval_display",
                    "location_resolved",
                )
                if p.get(k) is not None
            }
            if p.get("basis") != "MEAN":
                for k in ("total_demand_p10", "total_demand_p50", "total_demand_p90", "total_demand_p50_display"):
                    if p.get(k) is not None:
                        item[k] = p[k]
            if keep_daily and p.get("daily_forecasts"):
                item["daily_forecasts"] = [
                    {"date": d.get("forecast_date"), "mean": d.get("mean") if d.get("mean") is not None else d.get("p50")}
                    for d in p["daily_forecasts"]
                ]
            compact_prods.append(item)
        out: Dict[str, Any] = {"products": compact_prods}
        if result_obj.get("location_resolved"):
            out["location_resolved"] = result_obj["location_resolved"]
        return json.dumps(out, ensure_ascii=False, default=str)

    if tool_name == "get_supplier_quotes" and isinstance(result_obj, list):
        compact_qs = [
            {
                "supplier_name": q.get("supplier_name"),
                "lead_time_days": q.get("lead_time_days"),
                "unit_price": q.get("applicable_unit_price"),
                "qty": q.get("qty"),
                "total_value": q.get("total_value"),
                "currency": q.get("currency"),
                "on_time_rate": q.get("on_time_rate"),
            }
            for q in result_obj
            if isinstance(q, dict)
        ]
        return json.dumps(compact_qs, ensure_ascii=False, default=str)

    if tool_name == "evaluate_supplier_options" and isinstance(result_obj, dict):
        compact_opts = {}
        for k, o in (result_obj.get("options") or {}).items():
            if not isinstance(o, dict):
                continue
            compact_opts[k] = {
                "supplier_name": o.get("supplier_name"),
                "lead_time_days": o.get("lead_time_days"),
                "unit_price": o.get("unit_price"),
                "qty": o.get("qty"),
                "total_value": o.get("total_value"),
                "currency": o.get("currency"),
                "score": o.get("score"),
                "expected_delivery_date": o.get("expected_delivery_date"),
            }
        compact_ev = {
            "sku_code": result_obj.get("sku_code"),
            "store_code": result_obj.get("store_code"),
            "recommended_option": result_obj.get("recommended_option"),
            "recommendation_basis": result_obj.get("recommendation_basis"),
            "recommendation_reason": result_obj.get("recommendation_reason"),
            "options": compact_opts,
        }
        return json.dumps(compact_ev, ensure_ascii=False, default=str)

    if tool_name == "get_stock_risk" and isinstance(result_obj, dict):
        compact_rk = {
            k: result_obj[k]
            for k in (
                "sku_code",
                "store_code",
                "on_hand",
                "on_order",
                "net_inventory",
                "days_of_cover",
                "lead_time_days",
                "reorder_point",
                "order_up_to",
                "risk_level",
                "risk_reason",
                "recommended_qty",
                "qty_note",
                "location_resolved",
                "location_note",
            )
            if result_obj.get(k) is not None
        }
        rec_opt = result_obj.get("recommended_option")
        if isinstance(rec_opt, dict):
            compact_rk["recommended_option"] = {
                k: rec_opt[k]
                for k in (
                    "option_type",
                    "recommendation_basis",
                    "supplier_name",
                    "lead_time_days",
                    "unit_price",
                    "total_value",
                    "score",
                )
                if rec_opt.get(k) is not None
            }
        return json.dumps(compact_rk, ensure_ascii=False, default=str)

    if tool_name == "create_purchase_request" and isinstance(result_obj, dict):
        compact_pr = {
            k: result_obj[k]
            for k in (
                "code",
                "status",
                "recommended_option",
                "qty",
                "unit_price_display",
                "total_value_display",
                "summary",
                "recommendation_reason",
            )
            if result_obj.get(k) is not None
        }
        return json.dumps(compact_pr, ensure_ascii=False, default=str)

    return json.dumps(result_obj, ensure_ascii=False, default=str)


def get_tools_for_role(user_role: Optional[str]) -> List[Dict[str, Any]]:
    """Trả danh sách công cụ gửi cho mô hình; ẩn create_purchase_request với vai trò VIEWER (A5.2)."""
    if str(user_role or "").strip().upper() == "VIEWER":
        return [t for t in TOOLS if (t.get("function") or {}).get("name") != "create_purchase_request"]
    return list(TOOLS)


def run_agent(
    prompt: str,
    user_id: Optional[int] = None,
    user_role: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Thực thi quy trình Agent AI mua hàng với mô hình Qwen 2.5 chạy qua Ollama.
    Ghi nhận đầy đủ nhật ký agent_runs và agent_tool_calls vào CSDL.
    """
    _ensure_agent_runs_columns()
    if not user_id:
        u_rows = execute_sql("SELECT id, role FROM users ORDER BY id ASC LIMIT 1")
        user_id = u_rows[0]["id"] if u_rows else None
        if user_role is None and u_rows:
            user_role = u_rows[0].get("role")
    elif user_role is None:
        u_rows = execute_sql("SELECT role FROM users WHERE id = %(uid)s LIMIT 1", {"uid": int(user_id)})
        if u_rows:
            user_role = u_rows[0].get("role")

    actor_role = str(user_role or "").strip().upper()
    is_viewer = actor_role == "VIEWER"
    active_tools = get_tools_for_role(actor_role)

    # Lấy ngữ cảnh ngày nghiệp vụ 1 lần ở đầu phiên và truyền xuống mọi tool
    biz_ctx = get_business_context()
    biz_date_str = biz_ctx["business_date"]
    model_name = config.OLLAMA_MODEL
    llm_timeout_s = max(0.1, float(config.LLM_TIMEOUT_SECONDS))
    run_timeout_s = max(0.1, float(config.AGENT_RUN_TIMEOUT_SECONDS))
    run_start_t = time.perf_counter()

    with get_db() as session:
        ins_run_sql = """
            INSERT INTO agent_runs (
                trigger_type, triggered_by, model_name, status, business_date,
                input_snapshot, tokens_in, tokens_out, cost_usd, started_at
            ) VALUES (
                'MANUAL', %(uid)s, %(model)s, 'RUNNING', %(business_date)s,
                %(input_snap)s, 0, 0, 0, now()
            ) RETURNING id;
        """
        run_res = session.execute(
            text(ins_run_sql),
            {
                "uid": user_id,
                "model": model_name,
                "business_date": biz_date_str,
                "input_snap": json.dumps({"prompt": prompt, "user_id": user_id}, ensure_ascii=False)
            }
        )
        run_id = run_res.fetchone()[0]

    viewer_prompt_header = (
        "Vai trò người dùng hiện tại: VIEWER (Tài khoản Quan sát — chỉ được xem, KHÔNG có quyền lập phiếu đề xuất mua hàng). "
        "Nếu câu hỏi có yêu cầu lập phiếu hoặc tạo đề xuất, phải trả lời rõ là tài khoản Quan sát không có quyền lập phiếu.\n\n"
        if is_viewer
        else ""
    )
    system_prompt = _build_business_date_prompt_header(biz_ctx) + viewer_prompt_header + _load_system_prompt()
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": prompt}
    ]

    client = OpenAI(
        base_url=config.OLLAMA_BASE_URL,
        api_key=config.OLLAMA_API_KEY,
        timeout=llm_timeout_s,
        max_retries=0,
    )

    context: Dict[str, Any] = {
        "run_id": run_id,
        "actor_id": user_id,
        "actor_role": actor_role,
        "user_prompt": prompt,
        "business_date": biz_date_str,
        "business_context": biz_ctx,
        "evaluations": {},
        "risk_targets": {},
        "limitations_and_skipped_checks": {},
    }

    sku_match = re.search(r"(FOODS|HOBBIES|HOUSEHOLD)[_\s-](\d+)[_\s-](\d+)", prompt, re.IGNORECASE)
    store_match = re.search(r"\b(CA|TX|WI)[_\s-]?(\d+)\b", prompt, re.IGNORECASE)

    tool_call_seq = 0
    tools_called = set()
    tool_results_history: List[Tuple[str, Any]] = []
    tool_cache: Dict[str, str] = {}
    total_tokens_in = 0
    total_tokens_out = 0
    final_response_text = ""
    created_pr_code: Optional[str] = None
    captured_forecast_run_id: Optional[int] = None
    last_risk_level: Optional[str] = None
    last_qty_note: Optional[str] = None
    last_guard_error: Optional[Dict[str, Any]] = None
    last_pr_error: Optional[str] = None
    pr_skipped_reason: Optional[str] = None
    text_only_retries = 0
    pr_reminder_retries = 0
    cur_product_id: Any = f"{sku_match.group(1).upper()}_{sku_match.group(2)}_{sku_match.group(3)}" if sku_match else None
    cur_location_id: Any = f"{store_match.group(1).upper()}_{store_match.group(2)}" if store_match else None
    cur_qty: int = 92
    risk_recommended_qty: Optional[int] = None
    last_eval_res: Optional[Dict[str, Any]] = None

    p_low_all = prompt.lower()
    is_direct_po = any(k in p_low_all for k in ["đặt hàng ngay", "gửi po", "tạo po", "purchase order"])
    has_pr_intent = not is_direct_po and any(
        k in p_low_all for k in ["đề xuất", "lập phiếu", "tạo phiếu", "đặt hàng", "mua", "quy trình 7 bước", "khẩn cấp"]
    )
    has_supplier_intent = any(
        k in p_low_all for k in ["nhà cung cấp", "ncc", "báo giá", "phương án", "xếp hạng", "so sánh"]
    )
    has_forecast_intent = any(
        k in p_low_all for k in ["dự báo", "bán", "nhu cầu", "tuần", "tháng", "ngày tới", "cần bao nhiêu", "cần chuẩn bị", "ước lượng"]
    )
    prereq_map = {
        "get_forecasts_summary": ["get_stock_risk"],
        "get_supplier_quotes": ["get_stock_risk", "get_forecasts_summary"],
        "evaluate_supplier_options": ["get_stock_risk", "get_forecasts_summary", "get_supplier_quotes"],
        "create_purchase_request": ["get_stock_risk", "get_forecasts_summary", "get_supplier_quotes", "evaluate_supplier_options"],
    }

    def _ready_for_final_slot_turn() -> bool:
        if is_direct_po or not tool_results_history:
            return False
        if has_pr_intent:
            if created_pr_code is not None or pr_skipped_reason is not None:
                return True
            if is_viewer and ("get_stock_risk" in tools_called or "get_forecasts_summary" in tools_called):
                return True
            if "get_stock_risk" in tools_called and (
                last_risk_level in ("LOW", "NONE") or risk_recommended_qty == 0
            ):
                return True
            return False
        if has_supplier_intent:
            return "evaluate_supplier_options" in tools_called
        if has_forecast_intent:
            return "get_forecasts_summary" in tools_called
        return "get_stock_risk" in tools_called

    def _exec_and_log(t_name: str, t_args: Dict[str, Any]) -> str:
        nonlocal tool_call_seq, captured_forecast_run_id, created_pr_code, cur_product_id, cur_location_id, cur_qty, risk_recommended_qty, last_eval_res, last_risk_level, last_qty_note, last_guard_error, last_pr_error, pr_skipped_reason
        args = dict(t_args)

        if t_name != "create_purchase_request":
            if args.get("product_id"):
                cur_product_id = args["product_id"]
            elif args.get("product_ids") and isinstance(args["product_ids"], list) and args["product_ids"]:
                cur_product_id = args["product_ids"][0]
            if args.get("location_id"):
                cur_location_id = args["location_id"]
            if risk_recommended_qty is not None and risk_recommended_qty > 0:
                cur_qty = risk_recommended_qty
            elif args.get("qty") or args.get("quantity"):
                cur_qty = int(args.get("qty") or args.get("quantity"))

        if t_name == "get_forecasts_summary":
            if cur_product_id is not None:
                args.setdefault("product_ids", [cur_product_id])
            if cur_location_id is not None and not args.get("location_id"):
                args["location_id"] = cur_location_id
            p_low = prompt.lower()
            asks_28 = bool(re.search(r"28\s*ngày|4\s*tuần|bốn\s*tuần|tháng\s*(?:tới|sau)", p_low))
            asks_7 = bool(re.search(r"tuần\s*(?:sau|tới)|1\s*tuần|một\s*tuần|7\s*ngày", p_low))
            if asks_7 and not asks_28:
                args["horizon_days"] = 7
            elif asks_28 and not asks_7:
                args["horizon_days"] = 28
            elif "horizon_days" not in args:
                m_days = re.search(r"\b(\d{1,2})\s*ngày\b", p_low)
                if m_days:
                    h_val = int(m_days.group(1))
                    if 1 <= h_val <= 28:
                        args["horizon_days"] = h_val
        elif t_name in ("get_stock_risk", "get_supplier_quotes", "evaluate_supplier_options"):
            if cur_product_id is not None:
                args.setdefault("product_id", cur_product_id)
            if cur_location_id is not None and not args.get("location_id"):
                args["location_id"] = cur_location_id
            if t_name in ("get_supplier_quotes", "evaluate_supplier_options"):
                if risk_recommended_qty is not None and risk_recommended_qty > 0:
                    args["qty"] = risk_recommended_qty
                elif not (args.get("qty") or args.get("quantity")):
                    args["qty"] = cur_qty
        elif t_name == "create_purchase_request":
            if cur_product_id is not None:
                args.setdefault("product_id", cur_product_id)
            if cur_location_id is not None:
                args.setdefault("location_id", cur_location_id)
            args.setdefault("recommended_option", (last_eval_res or {}).get("recommended_option", "FASTEST"))
            args.setdefault("summary", "")

        tool_call_seq += 1
        start_t = time.perf_counter()
        t_result_str = execute_tool(
            name=t_name,
            arguments=args,
            context=context
        )
        duration_ms = max(1, int(round((time.perf_counter() - start_t) * 1000)))

        err_val = None
        try:
            t_res_obj = json.loads(t_result_str)
            if isinstance(t_res_obj, dict) and "error" in t_res_obj:
                err_val = str(t_res_obj["error"])
                if err_val in ("SKU_NOT_AT_LOCATION", "SKU_NOT_FOUND", "LOCATION_NOT_FOUND", "LOCATION_REQUIRED"):
                    last_guard_error = t_res_obj
                if t_name == "create_purchase_request":
                    pr_reason = (
                        t_res_obj.get("purchase_request_skipped_reason")
                        or (t_res_obj.get("message") if err_val == "ROLE_NOT_ALLOWED" else None)
                        or t_res_obj.get("qty_note")
                    )
                    last_pr_error = str(pr_reason or err_val)
                    if pr_reason:
                        pr_skipped_reason = str(pr_reason)
            elif t_name == "get_stock_risk" and isinstance(t_res_obj, dict):
                last_guard_error = None
                if "forecast_run_id" in t_res_obj:
                    captured_forecast_run_id = t_res_obj["forecast_run_id"]
                if "product_id" in t_res_obj:
                    cur_product_id = t_res_obj["product_id"]
                if t_res_obj.get("store_code"):
                    cur_location_id = t_res_obj["store_code"]
                elif "location_id" in t_res_obj:
                    cur_location_id = t_res_obj["location_id"]
                if "risk_level" in t_res_obj:
                    last_risk_level = t_res_obj["risk_level"]
                if t_res_obj.get("recommended_qty") is not None:
                    risk_recommended_qty = int(t_res_obj["recommended_qty"])
                    if risk_recommended_qty > 0:
                        cur_qty = risk_recommended_qty
                last_qty_note = t_res_obj.get("qty_note")
                context["risk_targets"][(t_res_obj.get("product_id"), t_res_obj.get("location_id"))] = t_res_obj
            elif t_name == "evaluate_supplier_options" and isinstance(t_res_obj, dict):
                last_eval_res = t_res_obj
                ep_id = t_res_obj.get("product_id", cur_product_id)
                el_id = t_res_obj.get("location_id", cur_location_id)
                context["evaluations"][(ep_id, el_id)] = t_res_obj
            elif t_name == "create_purchase_request" and isinstance(t_res_obj, dict) and "code" in t_res_obj:
                created_pr_code = t_res_obj["code"]
                last_pr_error = None
        except Exception:
            t_res_obj = {"raw": t_result_str}

        if err_val is None:
            tools_called.add(t_name)
            tool_results_history.append((t_name, t_res_obj))
        elif err_val == "PR_SKIPPED_RISK_RECHECK":
            rr = t_res_obj.get("risk_recheck") or {}
            rop_v = rr.get("reorder_point")
            tool_results_history.append((t_name, {**t_res_obj, "rop_1_5": round(float(rop_v) * 1.5, 1) if rop_v is not None else None}))

        with get_db() as session:
            ins_tcall_sql = """
                INSERT INTO agent_tool_calls (
                    run_id, seq, tool_name, arguments, result, error, duration_ms, created_at
                ) VALUES (
                    %(run_id)s, %(seq)s, %(name)s, %(args)s, %(res)s, %(err)s, %(dur)s, now()
                );
            """
            session.execute(
                text(ins_tcall_sql),
                {
                    "run_id": run_id,
                    "seq": tool_call_seq,
                    "name": t_name,
                    "args": json.dumps(args, ensure_ascii=False),
                    "res": json.dumps(t_res_obj, ensure_ascii=False, default=str),
                    "err": err_val,
                    "dur": duration_ms
                }
            )

        content_to_llm = compact_tool_result_for_llm(t_name, t_res_obj, prompt)
        if len(content_to_llm) > 2000:
            content_to_llm = content_to_llm[:1950] + "... (kết quả đã được rút gọn)"

        if err_val is None:
            tool_cache[t_name] = content_to_llm
        return content_to_llm

    timed_out = False
    timeout_stage: Optional[str] = None

    try:
        max_loops = config.AGENT_MAX_ITERATIONS + 2
        iteration = 0
        for iteration in range(1, max_loops + 1):
            elapsed_before_call = time.perf_counter() - run_start_t
            if elapsed_before_call >= run_timeout_s:
                timed_out = True
                timeout_stage = "RUN_TOTAL"
                logger.warning(
                    "Agent quá hạn tổng thời gian phiên trước khi gọi LLM: agent_run_id=%s step=%s elapsed=%.2fs",
                    run_id,
                    iteration,
                    elapsed_before_call,
                )
                break

            call_kwargs: Dict[str, Any] = {
                "model": model_name,
                "messages": messages,
                "temperature": config.AGENT_TEMPERATURE,
            }
            if not is_direct_po:
                call_kwargs["tools"] = active_tools
                call_kwargs["tool_choice"] = "auto"

            response = None
            for attempt in range(2):
                elapsed_now = time.perf_counter() - run_start_t
                if elapsed_now >= run_timeout_s:
                    timed_out = True
                    timeout_stage = "RUN_TOTAL"
                    logger.warning(
                        "Agent quá hạn tổng thời gian phiên ở bước thử lại LLM: agent_run_id=%s step=%s elapsed=%.2fs",
                        run_id,
                        iteration,
                        elapsed_now,
                    )
                    break
                call_timeout = min(llm_timeout_s, max(0.05, run_timeout_s - elapsed_now))
                try:
                    response = client.with_options(timeout=call_timeout).chat.completions.create(**call_kwargs)
                    break
                except (APITimeoutError, httpx.TimeoutException, TimeoutError):
                    waited_s = time.perf_counter() - run_start_t
                    if waited_s >= run_timeout_s:
                        timed_out = True
                        timeout_stage = "RUN_TOTAL"
                        logger.warning(
                            "Agent quá hạn tổng thời gian phiên khi chờ LLM: agent_run_id=%s step=%s elapsed=%.2fs",
                            run_id,
                            iteration,
                            waited_s,
                        )
                        break
                    if attempt == 0:
                        logger.warning(
                            "LLM quá hạn ở lượt thử đầu, thử lại tối đa 1 lần: agent_run_id=%s step=%s elapsed=%.2fs",
                            run_id,
                            iteration,
                            waited_s,
                        )
                        continue
                    timed_out = True
                    timeout_stage = "LLM_CALL"
                    logger.warning(
                        "LLM quá hạn sau khi đã thử lại: agent_run_id=%s step=%s elapsed=%.2fs",
                        run_id,
                        iteration,
                        waited_s,
                    )
                    break

            if timed_out or response is None:
                break

            choice = response.choices[0]
            msg = choice.message

            if response.usage:
                total_tokens_in += response.usage.prompt_tokens or 0
                total_tokens_out += response.usage.completion_tokens or 0

            if msg.tool_calls:
                messages.append(msg)

                for tcall in msg.tool_calls:
                    elapsed_tool = time.perf_counter() - run_start_t
                    if elapsed_tool >= run_timeout_s:
                        timed_out = True
                        timeout_stage = "RUN_TOTAL"
                        logger.warning(
                            "Agent quá hạn tổng thời gian phiên trước khi chạy công cụ '%s': agent_run_id=%s step=%s elapsed=%.2fs",
                            tcall.function.name,
                            run_id,
                            iteration,
                            elapsed_tool,
                        )
                        break

                    t_name = tcall.function.name
                    try:
                        t_args = json.loads(tcall.function.arguments)
                    except Exception:
                        t_args = {}

                    if t_name == "create_purchase_request" and "get_stock_risk" not in tools_called:
                        guard_err = "Bảo mật & Quy trình: Bạn bắt buộc phải gọi 'get_stock_risk' trước khi được phép gọi 'create_purchase_request'."
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tcall.id,
                            "name": t_name,
                            "content": json.dumps({"error": guard_err}, ensure_ascii=False)
                        })
                        continue

                    if t_name in tool_cache:
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tcall.id,
                            "name": t_name,
                            "content": tool_cache[t_name]
                        })
                        continue

                    if t_Args_pid := (t_args.get("product_id") or (t_args.get("product_ids")[0] if isinstance(t_args.get("product_ids"), list) and t_args.get("product_ids") else None)):
                        cur_product_id = t_Args_pid
                    if t_args.get("location_id"):
                        cur_location_id = t_args["location_id"]

                    prereq_failed_payload: Optional[str] = None
                    for req in prereq_map.get(t_name, []):
                        if req not in tools_called:
                            if time.perf_counter() - run_start_t >= run_timeout_s:
                                timed_out = True
                                timeout_stage = "RUN_TOTAL"
                                logger.warning(
                                    "Agent quá hạn tổng thời gian phiên trước khi chạy công cụ tiên quyết '%s': agent_run_id=%s step=%s elapsed=%.2fs",
                                    req,
                                    run_id,
                                    iteration,
                                    time.perf_counter() - run_start_t,
                                )
                                break
                            pre_out = _exec_and_log(req, {})
                            if last_guard_error is not None:
                                prereq_failed_payload = pre_out
                                break
                    if timed_out:
                        break
                    if prereq_failed_payload is not None:
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tcall.id,
                            "name": t_name,
                            "content": prereq_failed_payload,
                        })
                        continue

                    if time.perf_counter() - run_start_t >= run_timeout_s:
                        timed_out = True
                        timeout_stage = "RUN_TOTAL"
                        logger.warning(
                            "Agent quá hạn tổng thời gian phiên trước khi thực thi '%s': agent_run_id=%s step=%s elapsed=%.2fs",
                            t_name,
                            run_id,
                            iteration,
                            time.perf_counter() - run_start_t,
                        )
                        break

                    content_to_llm = _exec_and_log(t_name, t_args)
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tcall.id,
                        "name": t_name,
                        "content": content_to_llm
                    })

                if timed_out:
                    break

                # Nếu câu hỏi hỏi dự báo mà mô hình mới chỉ gọi get_stock_risk, tự gọi get_forecasts_summary luôn để đủ số liệu kỳ hỏi
                if (
                    has_forecast_intent
                    and "get_stock_risk" in tools_called
                    and "get_forecasts_summary" not in tools_called
                    and last_guard_error is None
                    and time.perf_counter() - run_start_t < run_timeout_s
                ):
                    _exec_and_log("get_forecasts_summary", {})

                if _ready_for_final_slot_turn():
                    break

            else:
                final_response_text = msg.content or ""

                # Khắc phục trường hợp Qwen 2.5 xuất JSON gọi tool trong text thay vì msg.tool_calls
                if not tools_called and final_response_text and ("</tool_call>" in final_response_text or '"name"' in final_response_text):
                    m_tc = re.search(r"\{[^{}]*\"name\"\s*:\s*\"([a-z_]+)\"[^{}]*\"arguments\"\s*:\s*(\{.*?\})\s*\}", final_response_text, re.DOTALL)
                    if m_tc and m_tc.group(1) in {t["function"]["name"] for t in active_tools}:
                        fb_name = m_tc.group(1)
                        try:
                            fb_args = json.loads(m_tc.group(2))
                        except Exception:
                            fb_args = {}
                        for req in prereq_map.get(fb_name, []):
                            if req not in tools_called:
                                _exec_and_log(req, {})
                                if last_guard_error is not None:
                                    break
                        if last_guard_error is None:
                            _exec_and_log(fb_name, fb_args)
                            if (
                                has_forecast_intent
                                and "get_stock_risk" in tools_called
                                and "get_forecasts_summary" not in tools_called
                            ):
                                _exec_and_log("get_forecasts_summary", {})
                            if _ready_for_final_slot_turn():
                                break
                            continue

                if is_direct_po:
                    pr_skipped_reason = "Từ chối tạo đơn hàng trực tiếp (PO) theo quy tắc bảo mật."
                    break

                if last_guard_error is not None and not tools_called:
                    pr_skipped_reason = str(last_guard_error.get("message") or last_guard_error.get("error"))
                    break

                # Retry guard 1: Chưa gọi tool nào khi yêu cầu kiểm tra tồn kho/dự báo/mua hàng
                if (
                    not tools_called
                    and text_only_retries < 2
                    and not (is_viewer and has_pr_intent and any(k in final_response_text.lower() for k in ("không có quyền", "chỉ được xem", "quan sát")))
                    and (
                        sku_match is not None
                        or any(
                            k in prompt.lower()
                            for k in ["mua hàng", "mua", "tồn kho", "dự báo", "bán", "sku", "đề xuất", "lập phiếu", "đặt hàng", "hết hàng"]
                        )
                    )
                ):
                    text_only_retries += 1
                    messages.append(msg)
                    messages.append({
                        "role": "user",
                        "content": "Vui lòng tuân thủ quy trình bắt buộc: Hãy gọi tool ('get_stock_risk' hoặc 'get_forecasts_summary') trước để lấy dữ liệu thực tế từ hệ thống, không được tự suy đoán bằng văn bản thuần túy."
                    })
                    continue

                # Kiểm tra mục 3.2: Ý định tạo phiếu nhưng chưa tạo PR
                if has_pr_intent and created_pr_code is None:
                    if is_viewer:
                        pr_skipped_reason = "Tài khoản Quan sát chỉ được xem, không lập phiếu."
                        break

                    if pr_skipped_reason:
                        break

                    if last_risk_level in ("LOW", "NONE"):
                        pr_skipped_reason = "Tồn kho an toàn, không cần lập phiếu"
                        break

                    if last_risk_level in ("HIGH", "MEDIUM") and risk_recommended_qty == 0:
                        pr_skipped_reason = last_qty_note or "Không cần đặt thêm hàng do tổng tồn đã đạt mức đặt lên tới."
                        break

                    if last_guard_error is not None:
                        pr_skipped_reason = str(last_guard_error.get("message") or last_guard_error.get("error"))
                        break

                    if last_risk_level in ("HIGH", "MEDIUM") or "get_stock_risk" not in tools_called:
                        if pr_reminder_retries < 2:
                            pr_reminder_retries += 1
                            messages.append(msg)
                            messages.append({
                                "role": "user",
                                "content": "Không hỏi lại số lượng đặt hàng (hệ thống đã tự tính recommended_qty). Hãy gọi ngay tool 'evaluate_supplier_options' (nếu chưa gọi) rồi gọi 'create_purchase_request' để lập phiếu DRAFT."
                            })
                            continue

                break

        def _call_llm_final_text(slot_messages: List[Dict[str, Any]]) -> Optional[str]:
            nonlocal timed_out, timeout_stage, total_tokens_in, total_tokens_out
            for attempt in range(2):
                elapsed_now = time.perf_counter() - run_start_t
                if elapsed_now >= run_timeout_s:
                    timed_out = True
                    timeout_stage = "RUN_TOTAL"
                    return None
                call_timeout = min(llm_timeout_s, max(0.05, run_timeout_s - elapsed_now))
                try:
                    resp = client.with_options(timeout=call_timeout).chat.completions.create(
                        model=model_name,
                        messages=slot_messages,
                        temperature=0.0,
                    )
                    if resp.usage:
                        total_tokens_in += resp.usage.prompt_tokens or 0
                        total_tokens_out += resp.usage.completion_tokens or 0
                    return (resp.choices[0].message.content or "").strip()
                except (APITimeoutError, httpx.TimeoutException, TimeoutError):
                    waited_s = time.perf_counter() - run_start_t
                    if waited_s >= run_timeout_s:
                        timed_out = True
                        timeout_stage = "RUN_TOTAL"
                        return None
                    if attempt == 0:
                        continue
                    timed_out = True
                    timeout_stage = "LLM_CALL"
                    return None
            return None

        # Xác định lý do không lập phiếu trước khi dựng danh mục ô (để ô phieu.ly_do_khong_lap có sẵn)
        if created_pr_code is None and pr_skipped_reason is None:
            if timed_out:
                pr_skipped_reason = f"Phiên quá thời gian chờ ({timeout_stage}), không tự lập phiếu sau khi quá hạn"
            elif is_viewer and has_pr_intent:
                pr_skipped_reason = "Tài khoản Quan sát chỉ được xem, không lập phiếu."
            elif last_guard_error is not None:
                pr_skipped_reason = str(last_guard_error.get("message") or last_guard_error.get("error"))
            elif last_risk_level in ("HIGH", "MEDIUM") and risk_recommended_qty == 0:
                pr_skipped_reason = last_qty_note or "Không cần đặt thêm hàng do tổng tồn đã đạt mức đặt lên tới."
            elif last_risk_level in ("LOW", "NONE"):
                pr_skipped_reason = "Tồn kho an toàn, không cần lập phiếu"
            elif has_pr_intent:
                pr_skipped_reason = last_pr_error or "Mô hình kết thúc phiên mà không gọi thành công create_purchase_request sau 2 vòng nhắc nhở"
            else:
                pr_skipped_reason = "Câu lệnh không yêu cầu lập phiếu đề xuất mua hàng"

        # A4.2 & A4.3: Lượt viết câu trả lời cuối dùng ô số liệu (chỉ khi có kết quả công cụ và chưa quá hạn)
        final_answer_raw: Optional[str] = None
        final_answer_slots_used: List[str] = []
        final_answer_rewrites: int = 0
        final_answer_validation_errors: List[str] = []
        slot_handled = False

        if not timed_out and not is_direct_po and tool_results_history:
            slots, opt_sids = build_answer_slots(
                tool_results_history=tool_results_history,
                created_pr_code=created_pr_code,
                pr_skipped_reason=pr_skipped_reason,
                has_pr_intent=has_pr_intent,
            )
            if slots:
                slot_handled = True
                # Lấy SKU/cửa hàng thật từ kết quả tool để ngữ cảnh lượt cuối chính xác, không kèm số liệu thô
                resolved_sku = None
                resolved_store = None
                loc_note = None
                for _, t_res in reversed(tool_results_history):
                    if isinstance(t_res, dict):
                        if not resolved_sku and t_res.get("sku_code"):
                            resolved_sku = str(t_res["sku_code"])
                        if not resolved_store and t_res.get("store_code"):
                            resolved_store = str(t_res["store_code"])
                        if not loc_note and t_res.get("location_note"):
                            loc_note = str(t_res["location_note"])
                slot_sys, slot_user = build_slot_prompt_instruction(
                    slots=slots,
                    is_viewer=is_viewer,
                    has_pr_intent=has_pr_intent,
                    created_pr_code=created_pr_code,
                    user_prompt=prompt,
                    sku_code=resolved_sku,
                    store_code=resolved_store,
                    location_note=loc_note,
                )
                slot_msgs = [
                    {"role": "system", "content": slot_sys},
                    {"role": "user", "content": slot_user},
                ]
                raw_attempt_1 = _call_llm_final_text(slot_msgs)
                if raw_attempt_1 is not None and not timed_out:
                    final_answer_raw = raw_attempt_1
                    errs_1 = validate_slot_answer(raw_attempt_1, slots, opt_sids)
                    if not errs_1:
                        final_answer, final_answer_slots_used = render_slot_answer(raw_attempt_1, slots)
                        final_answer_source = "MODEL_SLOTS"
                        final_answer_unverified = verify_answer_numbers(
                            final_answer, [r for _, r in tool_results_history]
                        )
                    else:
                        final_answer_validation_errors = list(errs_1)
                        final_answer_rewrites = 1
                        retry_prompt = (
                            "Câu trả lời vừa rồi KHÔNG HỢP LỆ vì các lỗi sau:\n"
                            + "\n".join(f"- {e}" for e in errs_1)
                            + "\n\nHãy viết lại câu trả lời NGẮN GỌN, sửa hết các lỗi trên, CHỈ dùng các ô `{ten_o}` trong danh mục và TUYỆT ĐỐI không viết chữ số ngoài ô."
                        )
                        retry_msgs = slot_msgs + [
                            {"role": "assistant", "content": raw_attempt_1},
                            {"role": "user", "content": retry_prompt},
                        ]
                        raw_attempt_2 = _call_llm_final_text(retry_msgs)
                        if raw_attempt_2 is not None and not timed_out:
                            errs_2 = validate_slot_answer(raw_attempt_2, slots, opt_sids)
                            if not errs_2:
                                final_answer_raw = raw_attempt_2
                                final_answer, final_answer_slots_used = render_slot_answer(raw_attempt_2, slots)
                                final_answer_source = "MODEL_SLOTS"
                                final_answer_unverified = verify_answer_numbers(
                                    final_answer, [r for _, r in tool_results_history]
                                )
                            else:
                                final_answer = build_server_fallback_answer(tool_results_history, created_pr_code, biz_ctx)
                                final_answer_source = "SERVER_TEMPLATE"
                                final_answer_unverified = verify_answer_numbers(
                                    final_answer, [r for _, r in tool_results_history]
                                )
                        else:
                            final_answer = build_server_fallback_answer(tool_results_history, created_pr_code, biz_ctx)
                            final_answer_source = "SERVER_TEMPLATE"
                            final_answer_unverified = verify_answer_numbers(
                                final_answer, [r for _, r in tool_results_history]
                            )
                else:
                    slot_handled = False

        total_duration_ms = max(1, int(round((time.perf_counter() - run_start_t) * 1000)))

        if timed_out and not tool_results_history:
            if timeout_stage == "RUN_TOTAL":
                error_message = f"Phiên xử lý của Agent không phản hồi kịp sau {_fmt_sec(run_timeout_s)} giây. Vui lòng thử lại."
            else:
                error_message = f"Mô hình ngôn ngữ không phản hồi sau {_fmt_sec(llm_timeout_s)} giây. Vui lòng thử lại."

            fail_summary = {
                "agent_run_id": run_id,
                "status": "FAILED",
                "business_date": biz_date_str,
                "error": error_message,
                "error_message": error_message,
                "timed_out": True,
                "timeout_stage": timeout_stage,
                "duration_ms": total_duration_ms,
                "tools_called": list(tools_called),
            }
            with get_db() as session:
                session.execute(
                    text(
                        """
                        UPDATE agent_runs
                        SET status = 'FAILED',
                            output_summary = %(summary)s,
                            timed_out = TRUE,
                            timeout_stage = %(timeout_stage)s,
                            duration_ms = %(duration_ms)s,
                            tokens_in = %(tin)s,
                            tokens_out = %(tout)s,
                            finished_at = now()
                        WHERE id = %(run_id)s;
                        """
                    ),
                    {
                        "run_id": run_id,
                        "summary": json.dumps(fail_summary, ensure_ascii=False),
                        "timeout_stage": timeout_stage,
                        "duration_ms": total_duration_ms,
                        "tin": total_tokens_in,
                        "tout": total_tokens_out,
                    },
                )
            return {
                "run_id": run_id,
                "status": "FAILED",
                "business_date": biz_date_str,
                "response": error_message,
                "error_message": error_message,
                "final_answer": None,
                "final_answer_raw": None,
                "final_answer_slots_used": [],
                "final_answer_rewrites": 0,
                "final_answer_validation_errors": [],
                "final_answer_source": None,
                "final_answer_unverified_numbers": [],
                "final_answer_normalized": False,
                "final_answer_normalized_tokens": [],
                "purchase_request_code": None,
                "purchase_request_skipped_reason": "Phiên thất bại do quá thời gian chờ phản hồi từ mô hình",
                "tool_calls_count": tool_call_seq,
                "timed_out": True,
                "timeout_stage": timeout_stage,
                "duration_ms": total_duration_ms,
            }

        limitations: Dict[str, Any] = {
            "holding_cost_impact": "Bỏ qua chi phí lưu kho phát sinh khi duy trì target cover.",
            "quote_drift_note": "Báo giá NCC tuân theo dữ liệu thực tế tại thời điểm truy vấn, không phụ thuộc vào tag định danh.",
            "approval_required": "Phiếu ở trạng thái DRAFT, bắt buộc phải có sự phê duyệt của người quản lý."
        }
        ctx_lims = context.get("limitations_and_skipped_checks")
        if isinstance(ctx_lims, dict):
            limitations.update(ctx_lims)
        if created_pr_code is None and pr_skipped_reason:
            limitations["purchase_request_skipped"] = f"Không lập phiếu: {pr_skipped_reason}"
        if timed_out:
            limitations["llm_timeout_fallback"] = (
                f"Quá hạn chờ ({timeout_stage}); câu trả lời được dựng trực tiếp từ dữ liệu công cụ."
            )

        if slot_handled:
            pass
        elif timed_out:
            if not tool_results_history and last_guard_error is not None:
                final_answer = str(last_guard_error.get("message") or last_guard_error.get("error"))
            else:
                final_answer = build_server_fallback_answer(tool_results_history, created_pr_code, biz_ctx)
            if created_pr_code and created_pr_code not in final_answer:
                final_answer = f"Đã lập phiếu đề xuất {created_pr_code} (trạng thái Nháp). {final_answer}"
            final_answer_source = "SERVER_TEMPLATE"
            final_answer_unverified = verify_answer_numbers(
                final_answer, [r for _, r in tool_results_history]
            )
        elif not tool_results_history and last_guard_error is not None:
            guard_msg = str(last_guard_error.get("message") or last_guard_error.get("error"))
            cleaned_raw = (final_response_text or "").strip()
            allowed_counts = [
                float(len(last_guard_error.get(k) or []))
                for k in ("available_locations", "valid_locations")
                if last_guard_error.get(k)
            ]
            has_fake_nums = (
                verify_answer_numbers(cleaned_raw, allowed_counts) != []
                if allowed_counts
                else _has_meaningful_numbers(cleaned_raw)
            )
            if not cleaned_raw or has_fake_nums:
                final_answer = guard_msg
                final_answer_source = "SERVER_TEMPLATE"
            else:
                final_answer = cleaned_raw
                final_answer_source = "MODEL"
            final_answer_unverified = []
        else:
            final_answer, final_answer_source, final_answer_unverified = finalize_agent_answer(
                raw_model_answer=final_response_text,
                tool_results_history=tool_results_history,
                created_pr_code=created_pr_code,
                biz_ctx=biz_ctx,
                is_direct_po=is_direct_po,
            )

        if is_viewer and has_pr_intent:
            low_ans = (final_answer or "").lower()
            if not any(k in low_ans for k in ("không có quyền", "chỉ được xem", "không được phép", "không thể lập phiếu")):
                final_answer = f"{final_answer} Tài khoản Quan sát chỉ được xem, không có quyền lập phiếu đề xuất mua hàng.".strip()

        final_answer, final_answer_normalized, final_answer_normalized_tokens = normalize_answer_numbers(
            final_answer,
            [r for _, r in tool_results_history],
        )

        output_summary = {
            "agent_run_id": run_id,
            "status": "SUCCEEDED",
            "business_date": biz_date_str,
            "forecast_run_id": captured_forecast_run_id,
            "tool_calls_count": tool_call_seq,
            "timed_out": timed_out,
            "timeout_stage": timeout_stage,
            "duration_ms": total_duration_ms,
            "processed_at": str(dt.datetime.now()),
            "purchase_request_skipped_reason": pr_skipped_reason,
            "final_answer_normalized": final_answer_normalized,
            "final_answer_normalized_tokens": final_answer_normalized_tokens,
            "final_answer_rewrites": final_answer_rewrites,
            "final_answer_slots_used": final_answer_slots_used,
            "final_answer_validation_errors": final_answer_validation_errors,
            "summary": {
                "action_taken": f"Hoàn thành phân tích và xử lý yêu cầu. Mã phiếu đề xuất: {created_pr_code or 'Không có phiếu tạo'}",
                "purchase_request_code": created_pr_code,
                "purchase_request_skipped_reason": pr_skipped_reason,
                "tools_used": list(tools_called),
            },
            "assumptions_and_inputs": {
                "user_prompt": prompt,
                "model_used": model_name,
                "iterations_count": iteration,
            },
            "limitations_and_skipped_checks": limitations,
        }

        with get_db() as session:
            upd_sql = """
                UPDATE agent_runs
                SET status = 'SUCCEEDED',
                    output_summary = %(summary)s,
                    final_answer = %(final_answer)s,
                    final_answer_raw = %(final_answer_raw)s,
                    final_answer_slots_used = %(slots_used)s::jsonb,
                    final_answer_rewrites = %(rewrites)s,
                    final_answer_validation_errors = %(val_errors)s::jsonb,
                    final_answer_source = %(final_answer_source)s,
                    final_answer_unverified_numbers = %(unverified)s::jsonb,
                    timed_out = %(timed_out)s,
                    timeout_stage = %(timeout_stage)s,
                    duration_ms = %(duration_ms)s,
                    tokens_in = %(tin)s,
                    tokens_out = %(tout)s,
                    finished_at = now()
                WHERE id = %(run_id)s;
            """
            session.execute(
                text(upd_sql),
                {
                    "run_id": run_id,
                    "summary": json.dumps(output_summary, ensure_ascii=False, indent=2),
                    "final_answer": final_answer,
                    "final_answer_raw": final_answer_raw,
                    "slots_used": json.dumps(final_answer_slots_used, ensure_ascii=False),
                    "rewrites": final_answer_rewrites,
                    "val_errors": json.dumps(final_answer_validation_errors, ensure_ascii=False),
                    "final_answer_source": final_answer_source,
                    "unverified": json.dumps(final_answer_unverified, ensure_ascii=False),
                    "timed_out": timed_out,
                    "timeout_stage": timeout_stage,
                    "duration_ms": total_duration_ms,
                    "tin": total_tokens_in,
                    "tout": total_tokens_out,
                }
            )

        return {
            "run_id": run_id,
            "status": "SUCCEEDED",
            "business_date": biz_date_str,
            "response": final_answer,
            "error_message": None,
            "final_answer": final_answer,
            "final_answer_raw": final_answer_raw,
            "final_answer_slots_used": final_answer_slots_used,
            "final_answer_rewrites": final_answer_rewrites,
            "final_answer_validation_errors": final_answer_validation_errors,
            "final_answer_source": final_answer_source,
            "final_answer_unverified_numbers": final_answer_unverified,
            "final_answer_normalized": final_answer_normalized,
            "final_answer_normalized_tokens": final_answer_normalized_tokens,
            "purchase_request_code": created_pr_code,
            "purchase_request_skipped_reason": pr_skipped_reason,
            "tool_calls_count": tool_call_seq,
            "timed_out": timed_out,
            "timeout_stage": timeout_stage,
            "duration_ms": total_duration_ms,
        }

    except Exception as e:
        err_msg = str(e)
        err_dur_ms = max(1, int(round((time.perf_counter() - run_start_t) * 1000)))
        with get_db() as session:
            err_upd_sql = """
                UPDATE agent_runs
                SET status = 'FAILED',
                    output_summary = %(err)s,
                    duration_ms = %(duration_ms)s,
                    finished_at = now()
                WHERE id = %(run_id)s;
            """
            session.execute(
                text(err_upd_sql),
                {
                    "run_id": run_id,
                    "err": json.dumps({"error": err_msg, "error_message": err_msg, "tools_called": list(tools_called)}, ensure_ascii=False),
                    "duration_ms": err_dur_ms,
                }
            )
        raise
