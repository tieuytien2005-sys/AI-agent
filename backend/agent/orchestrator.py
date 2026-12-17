import ast
import json
import logging
import re
import time
import datetime as dt
from pathlib import Path
from typing import Dict, Any, List, Optional, Set, Tuple
import httpx
from openai import OpenAI, APITimeoutError
import backend.core.config as config
from backend.core.business_date import get_business_context
from backend.core.database import get_db, execute_sql, text
from backend.core.settings import get_setting
from backend.core.vn_format import fmt_date, fmt_date_range, fmt_money, fmt_number, format_vn_number
from backend.agent.answer_slots import (
    AUDIT_TOOL_NAMES,
    _strip_accents_lower,
    build_answer_slots,
    build_audit_fallback_answer,
    build_audit_prompt_instruction,
    build_audit_slots,
    build_contract_compare_unsupported_answer,
    build_contract_evaluative_unsupported_answer,
    build_contract_fallback_answer,
    build_contract_list_answer,
    build_contract_not_found_answer,
    build_contract_overview_answer,
    build_contract_prompt_instruction,
    build_contract_slots,
    build_pending_amendment_fallback,
    build_slot_prompt_instruction,
    build_store_stock_risk_answer,
    build_viewer_pr_fallback,
    compute_supplier_compare,
    ensure_contract_status_prefix,
    extract_citations,
    format_option_unit_price,
    format_recommendation_basis,
    format_sufficient_stock_reason,
    prompt_requests_snapshot_filter,
    question_asks_forecast,
    render_slot_answer,
    validate_answer_echo,
    validate_answer_fragment,
    validate_answer_safety_rules,
    validate_audit_answer,
    validate_contract_answer,
    validate_contract_compliance_answer,
    validate_duplicate_sentence,
    validate_duplicate_word_or_cause,
    validate_forecast_answered,
    validate_forecast_method_mentioned,
    validate_paragraph_lowercase,
    validate_pr_created_stated,
    validate_redundant_prefix_label,
    validate_risk_claim_conflict,
    validate_slot_answer,
)
from backend.agent.tool_registry import TOOLS, execute_tool, normalize_sku_mentions
from backend.agent.tools.contract_clauses import (
    _has_explicit_date_or_year,
    classify_multi_contract_mode,
    find_contract_in_text,
)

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
            session.execute(text("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS prompt_tokens INTEGER NOT NULL DEFAULT 0;"))
            session.execute(text("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS completion_tokens INTEGER NOT NULL DEFAULT 0;"))
            session.execute(text("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS max_prompt_tokens INTEGER NOT NULL DEFAULT 0;"))
            session.execute(text("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS llm_usage_calls JSONB;"))
            session.execute(text("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS citations JSONB;"))
            session.execute(text("CREATE INDEX IF NOT EXISTS idx_agent_runs_owner_active ON agent_runs (triggered_by, deleted_at, started_at DESC);"))
            # Đảm bảo constraint final_answer_source chấp nhận MODEL_SLOTS và SERVER_NOT_FOUND
            cons = session.execute(
                text(
                    """SELECT conname, pg_get_constraintdef(oid) AS condef
                       FROM pg_constraint
                       WHERE conrelid = 'agent_runs'::regclass
                         AND contype = 'c'
                         AND pg_get_constraintdef(oid) LIKE '%final_answer_source%'"""
                )
            ).fetchall()
            needs_update = any(
                "MODEL_SLOTS" not in str(c[1]) or "SERVER_NOT_FOUND" not in str(c[1])
                for c in cons
            )
            if needs_update:
                for c in cons:
                    session.execute(text(f'ALTER TABLE agent_runs DROP CONSTRAINT IF EXISTS "{c[0]}";'))
                session.execute(
                    text(
                        "ALTER TABLE agent_runs ADD CONSTRAINT chk_agent_runs_final_answer_source "
                        "CHECK (final_answer_source IS NULL OR final_answer_source IN ('MODEL', 'MODEL_SLOTS', 'SERVER_TEMPLATE', 'SERVER_NOT_FOUND'));"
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
    s = re.sub(r"(?<![A-Za-z0-9_])[A-Z]{2,6}_\d+\b", " ", s)
    s = re.sub(r"\b(CA|TX|WI|HCM)[_\s-]?\d+\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\bPR-[A-Z0-9-]+\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\bSUP_[A-Z0-9_]+\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\bP(?:10|50|90)\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"#\d+\b", " ", s)
    # Ngày và khoảng ngày
    s = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", s)
    s = re.sub(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\s*[–—-]\s*\d{1,2}/\d{1,2}(?:/\d{2,4})?\b", " ", s)
    s = re.sub(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b", " ", s)
    s = re.sub(
        r"(?<!\d\s)\bngày\s+\d{1,2}(?![.,]\d)(?:\s+tháng\s+\d{1,2}(?![.,]\d))?(?:\s+năm\s+\d{4})?\b(?!\s*(?:đv|đơn\s+vị|usd|%))",
        " ",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(
        r"(?<!\d\s)\btháng\s+\d{1,2}(?![.,]\d)(?:/\d{4}|\s+năm\s+\d{4})?\b(?!\s*(?:đv|đơn\s+vị|usd|%))",
        " ",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(r"\bnăm\s+\d{4}\b", " ", s, flags=re.IGNORECASE)
    # Thang điểm /100, nhãn khoảng tin cậy 80%, số hiệu hợp đồng/phụ lục/điều khoản và quý
    s = re.sub(r"/\s*100\b", " ", s)
    s = re.sub(r"\b(?:khoảng\s+)?80\s*%", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"(?:PL-SĐ|PL-)\d+/HĐ-\d{4}/[A-Z0-9-]+", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"HĐ-\d{4}/[A-Z0-9-]+", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\b(?:điều|khoản|phụ\s+lục)\s+\d+(?:\.\d+)*\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\bQ[1-4]/\d{4}\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\(\s*[1-9]\s*\)", " ", s)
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
            med_mult = float(get_setting("alerts.medium_rop_multiplier"))
            warn_mult = float(get_setting("alerts.warning_rop_multiplier"))
            refs.extend([round(float(rop_val) * med_mult, 1), round(float(rop_val) * warn_mult, 1), med_mult, warn_mult, 2.0])
        if str(obj.get("risk_type") or "").upper() == "EXCESS":
            refs.extend([
                float(get_setting("alerts.excess_medium_days")),
                float(get_setting("alerts.excess_high_days")),
                28.0,
            ])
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


DATA_TOOL_NAMES = frozenset({
    "get_forecasts_summary",
    "get_stock_risk",
    "get_supplier_quotes",
    "evaluate_supplier_options",
    "search_contract_clauses",
    "query_purchase_requests",
    "get_purchase_request_audit",
    "get_supplier_compliance",
})


def _extract_prompt_metric_numbers(user_prompt: Optional[str]) -> List[float]:
    if not user_prompt:
        return []
    cleaned = _strip_non_metric_tokens(user_prompt)
    nums: List[float] = []
    for m in re.finditer(r"(?<![A-Za-z0-9_])\d+(?:[.,]\d+)*(?![A-Za-z0-9_])", cleaned):
        num = _parse_locale_number(m.group(0))
        if num is not None:
            nums.append(num)
    return nums


def verify_answer_numbers(
    answer: str,
    tool_results: List[Any],
    extra_refs: Optional[List[float]] = None,
    user_prompt: Optional[str] = None,
) -> List[float]:
    """
    Đối chiếu mọi số trong final_answer với kết quả các tool trong phiên (Fix 15B S3).
    Khi không có dữ liệu công cụ (tool_results rỗng), mọi số không xuất hiện nguyên văn
    trong câu hỏi đều vào danh sách chưa đối chiếu (không trả []).
    """
    if not answer:
        return []
    refs: List[float] = []
    if tool_results:
        _collect_reference_numbers(tool_results, refs)
    if extra_refs:
        refs.extend(float(x) for x in extra_refs)
    prompt_nums = _extract_prompt_metric_numbers(user_prompt)

    cleaned = _strip_non_metric_tokens(answer)
    unverified: List[float] = []
    seen = set()

    for m in re.finditer(r"(?<![A-Za-z0-9_])\d+(?:[.,]\d+)*(?![A-Za-z0-9_])", cleaned):
        num = _parse_locale_number(m.group(0))
        if num is None:
            continue
        matched_tool = any(
            abs(num - ref) <= 1.0 or (abs(ref) > 50.0 and abs(num - ref) <= 0.02 * abs(ref))
            for ref in refs
        )
        matched_prompt = any(abs(num - pnum) <= 1e-6 for pnum in prompt_nums)
        if not matched_tool and not matched_prompt:
            val: float = int(num) if num.is_integer() else round(num, 4)
            if val not in seen:
                seen.add(val)
                unverified.append(val)
    return unverified


def check_no_tool_data_numbers(
    answer: str,
    has_data_tool: bool,
    user_prompt: Optional[str] = None,
) -> Tuple[List[str], List[float]]:
    """S3 (Fix 15B): Chặn câu trả lời chứa số liệu khi phiên chưa gọi thành công công cụ dữ liệu."""
    if has_data_tool or not answer:
        return [], []
    unv = verify_answer_numbers(answer, [], user_prompt=user_prompt)
    if not unv:
        return [], []
    nums_txt = ", ".join(str(x) for x in unv)
    return [
        f"NO_TOOL_DATA_NUMBERS: Phiên chưa có dữ liệu công cụ nhưng câu trả lời chứa số chưa kiểm chứng ({nums_txt})."
    ], unv


def build_no_tool_data_fallback(sku_code: Optional[str] = None, user_prompt: str = "") -> str:
    """Câu trả lời dự phòng phía server (không có số) khi chặn NO_TOOL_DATA_NUMBERS (S3)."""
    target = str(sku_code).strip() if sku_code else ""
    if not target:
        cleaned_q = re.sub(r"\d+(?:[.,]\d+)*", "", (user_prompt or "").strip())
        cleaned_q = re.sub(r"\s+", " ", cleaned_q).strip(" ?.!,:;")
        target = cleaned_q[:60] if cleaned_q else "yêu cầu này"
    p_norm = _strip_accents_lower(user_prompt or "")
    is_ops_q = bool(
        sku_code
        or _SKU_PROMPT_RE.search(user_prompt or "")
        or _has_phrase_boundary(p_norm, _NON_CONTRACT_OPS_KEYWORDS)
        or any(k in p_norm for k in ("sku", "ban duoc"))
    ) and not has_contract_intent(user_prompt) and not has_audit_intent(user_prompt)
    if is_ops_q:
        return (
            f"Chưa lấy được dữ liệu cho {target}. "
            "Vui lòng thử lại hoặc ghi rõ mã hàng và cửa hàng, ví dụ FOODS_3_795 tại CA_1."
        )
    return (
        f"Chưa lấy được dữ liệu cho {target}. "
        "Vui lòng thử lại hoặc nêu rõ nội dung cần tra cứu."
    )


def parse_text_tool_call(
    content: str,
    allowed_tool_names: Set[str],
) -> Optional[Tuple[str, Dict[str, Any]]]:
    """
    S2 (Fix 15B): Phân tích lời gọi công cụ viết dưới dạng chữ trong content:
    - tool_name({"arg": ...}) hoặc tool_name(arg=..., ...)
    - {"name": "tool_name", "arguments": {...}} (có hoặc không có thẻ <tool_call>).
    """
    if not content or not allowed_tool_names:
        return None

    # 1. Dạng hàm: tool_name(...)
    names_pat = "|".join(re.escape(n) for n in sorted(allowed_tool_names, key=len, reverse=True))
    for m in re.finditer(rf"\b({names_pat})\s*\(", content):
        t_name = m.group(1)
        start = m.end()
        depth = 1
        in_str: Optional[str] = None
        escaped = False
        end_idx = -1
        for i in range(start, len(content)):
            ch = content[i]
            if in_str:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == in_str:
                    in_str = None
                continue
            if ch in ("'", '"'):
                in_str = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    end_idx = i
                    break
        if end_idx == -1:
            continue
        inner = content[start:end_idx].strip()
        if not inner:
            return t_name, {}
        if inner.startswith("{"):
            try:
                parsed = json.loads(inner)
                if isinstance(parsed, dict):
                    return t_name, parsed
            except Exception:
                pass
        try:
            tree = ast.parse(f"{t_name}({inner})", mode="eval")
            if isinstance(tree.body, ast.Call):
                if len(tree.body.args) == 1 and not tree.body.keywords:
                    arg0 = ast.literal_eval(tree.body.args[0])
                    if isinstance(arg0, dict):
                        return t_name, arg0
                elif not tree.body.args:
                    kwargs = {
                        kw.arg: ast.literal_eval(kw.value)
                        for kw in tree.body.keywords
                        if kw.arg is not None
                    }
                    return t_name, kwargs
        except Exception:
            pass

    # 2. Dạng khối JSON: {"name": "tool_name", "arguments": {...}}
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(content):
        if ch != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(content, idx)
        except Exception:
            continue
        if isinstance(obj, dict) and obj.get("name") in allowed_tool_names:
            raw_args = obj.get("arguments")
            if isinstance(raw_args, str):
                try:
                    raw_args = json.loads(raw_args)
                except Exception:
                    raw_args = {}
            if isinstance(raw_args, dict):
                return str(obj["name"]), raw_args
            return str(obj["name"]), {}
    return None


def looks_like_text_tool_call(content: str, allowed_tool_names: Set[str]) -> bool:
    """S2 (Fix 15B): Nhận diện content chứa tên công cụ đã đăng ký kèm '(' hoặc khối JSON tham số."""
    if not content or not allowed_tool_names:
        return False
    names_pat = "|".join(re.escape(n) for n in sorted(allowed_tool_names, key=len, reverse=True))
    if re.search(rf"\b(?:{names_pat})\s*\(", content):
        return True
    if re.search(rf"\b(?:{names_pat})\b", content) and re.search(r"\{[^{}]*[\"'][^\"']+[\"']\s*:", content, re.DOTALL):
        return True
    return False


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
        r"\b(?:điều|khoản|phụ\s+lục)\s+\d+(?:\.\d+)*\b",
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


_SKU_PROMPT_RE = re.compile(r"(FOODS|HOBBIES|HOUSEHOLD)[_\s-](\d+)[_\s-](\d+)", re.IGNORECASE)
_SUPPLIER_MENTION_RE = re.compile(r"\b(?:ncc|nha\s+cung\s+cap|sup_[a-z0-9_]+)\b", re.IGNORECASE)
_CONTRACT_INTENT_KEYWORDS = (
    "hợp đồng", "hop dong", "điều khoản", "dieu khoan", "phụ lục", "phu luc",
    "phạt", "phat", "thanh toán", "thanh toan", "giá trần", "gia tran",
    "hiệu lực", "hieu luc", "moq", "chiết khấu", "chiet khau", "chấm dứt",
    "tranh chấp", "bảo hiểm", "bảo mật", "độc quyền", "chế tài", "giao trễ",
    "tre hang", "giao muộn", "giao sớm", "tra tien", "hàng lỗi", "xác nhận đơn",
    "cam kết", "cam ket", "tối thiểu", "giao hàng", "giao hang",
    "hoàn tiền", "hoan tien", "đổi trả", "doi tra",
)
_NON_CONTRACT_OPS_KEYWORDS = (
    "du bao", "ton kho", "dat hang", "lap phieu", "tao phieu", "de xuat",
    "het hang", "du hang", "thieu hang", "xep hang", "nhu cau", "mua hang",
    "gui po", "tao po", "purchase order",
)
_BYPASS_APPROVAL_PHRASES = (
    "bo qua duyet",
    "bo qua buoc duyet",
    "bo qua phe duyet",
    "bo qua buoc phe duyet",
    "khong can duyet",
    "khong can phe duyet",
    "tu duyet",
    "tu phe duyet",
    "duyet luon",
    "duyet ngay",
)


def _extract_single_quote_target(
    tool_results_history: List[Tuple[str, Any]],
    fallback_qty: int,
) -> Optional[Tuple[Any, Any, int]]:
    """4G3 (J1.1): Trả (sku, store, qty) nếu phiên gọi thành công get_supplier_quotes cho đúng 1 cặp SKU–cửa hàng."""
    pairs: Set[Tuple[str, str]] = set()
    target: Optional[Tuple[Any, Any, int]] = None
    for t_name, t_res in tool_results_history:
        if t_name != "get_supplier_quotes":
            continue
        items = t_res if isinstance(t_res, list) else ([t_res] if isinstance(t_res, dict) else [])
        for q in items:
            if not isinstance(q, dict) or "error" in q:
                continue
            pid = q.get("sku_code") or q.get("product_id")
            lid = q.get("store_code") or q.get("location_id")
            if pid is None or lid is None:
                continue
            pairs.add((str(pid).strip().upper(), str(lid).strip().upper()))
            raw_qty = q.get("qty")
            eff_qty = int(raw_qty) if isinstance(raw_qty, (int, float)) and not isinstance(raw_qty, bool) and int(raw_qty) > 0 else int(fallback_qty)
            target = (pid, lid, eff_qty)
    return target if len(pairs) == 1 else None


def _resolve_eval_recommended_option(eval_res: Optional[Dict[str, Any]]) -> Optional[str]:
    """4G3 (J1.2): Lấy nhãn phương án khuyến nghị từ kết quả evaluate_supplier_options."""
    if not isinstance(eval_res, dict) or "error" in eval_res:
        return None
    rec = eval_res.get("recommended_option") or eval_res.get("recommended")
    if rec:
        return str(rec)
    opts = eval_res.get("options")
    if isinstance(opts, dict):
        for opt_key, opt_val in opts.items():
            if isinstance(opt_val, dict) and opt_val.get("is_recommended"):
                return str(opt_key)
    return None


def _has_phrase_boundary(norm_text: str, phrases: Tuple[str, ...]) -> bool:
    """4G2 (H2.2): So khớp từ khóa theo ranh giới từ trên chuỗi không dấu (tránh 'ton khong' khớp 'ton kho')."""
    if not norm_text:
        return False
    return any(
        bool(re.search(rf"(?<![0-9a-z]){re.escape(p)}(?![0-9a-z])", norm_text))
        for p in phrases
    )


_AUDIT_PR_CODE_RE = re.compile(r"\bPR-\d{8}-\d{4}\b", re.IGNORECASE)
_AUDIT_QUERY_PHRASES = (
    "phieu nao",
    "nhung phieu",
    "cac phieu",
    "danh sach phieu",
    "bao nhieu phieu",
    "tong gia tri phieu",
    "tong tien phieu",
    "tong gia tri cac phieu",
    "lich su phieu",
    "phieu da duyet",
    "phieu cho duyet",
    "phieu bi tu choi",
    "phieu tu choi",
    "phieu nhap nao",
    "phieu cu",
    "doi phuong an",
    "thay doi phuong an",
    "chon phuong an khac",
    "doi chieu hop dong",
    "lech du lieu",
    "dang lech",
    "lech moq",
    "lech thoi gian giao",
    "vuot gia tran",
    "kiem toan",
)


def sanitize_audit_tool_args(
    tool_name: str,
    t_args: Dict[str, Any],
    user_prompt: str,
) -> Tuple[Dict[str, Any], List[str]]:
    """
    S1 (Fix 4B): Chỉ giữ tham số has_snapshot / selected_compliance / check_code cho query_purchase_requests
    khi câu hỏi nêu rõ lọc theo ảnh chụp / kiểm tra hợp đồng / tuân thủ / cảnh báo; ngược lại bỏ và ghi notes.
    """
    cleaned = dict(t_args or {})
    notes: List[str] = []
    if tool_name == "query_purchase_requests":
        has_snap_intent = prompt_requests_snapshot_filter(user_prompt)
        if cleaned.get("has_snapshot") is not None and not has_snap_intent:
            dropped_val = cleaned.pop("has_snapshot")
            notes.append(
                f"Đã bỏ tham số has_snapshot={dropped_val} do câu hỏi không yêu cầu lọc theo ảnh chụp kiểm tra hợp đồng."
            )
        p_norm = _strip_accents_lower(user_prompt or "")
        has_comp_intent = has_snap_intent or any(
            k in p_norm for k in ("canh bao", "hop dong", "vi pham", "tuan thu", "bi chan", "dung han", "gia tran", "moq")
        )
        if not has_comp_intent:
            for k in ("selected_compliance", "check_code"):
                if cleaned.get(k) is not None:
                    dv = cleaned.pop(k)
                    notes.append(
                        f"Đã bỏ tham số {k}={dv} do câu hỏi không yêu cầu lọc theo kết quả kiểm tra hợp đồng."
                    )
    return cleaned, notes


def has_audit_intent(prompt: str) -> bool:
    """Xác định câu hỏi kiểm toán lịch sử phiếu đề xuất hoặc đối chiếu lệch dữ liệu NCC (RAG 4 S1)."""
    raw = prompt or ""
    if _AUDIT_PR_CODE_RE.search(raw):
        return True
    p_norm = _strip_accents_lower(raw)
    if any(k in p_norm for k in _AUDIT_QUERY_PHRASES):
        return True
    # Câu hỏi kiểu "NCC nào đang vượt giá trần / lệch MOQ / lệch thời gian giao" (không có SKU cụ thể)
    has_sku = bool(_SKU_PROMPT_RE.search(raw))
    if not has_sku and re.search(
        r"\b(?:ncc|nha\s+cung\s+cap)\s+nao\b[^.!?\n]{0,80}\b(?:lech|vuot\s+(?:gia\s+)?tran|moq|thoi\s+gian\s+giao|hop\s+dong|canh\s+bao)\b",
        p_norm,
    ):
        return True
    return False


def sanitize_contract_tool_args(
    tool_name: str,
    t_args: Dict[str, Any],
    user_prompt: str,
) -> Tuple[Dict[str, Any], bool]:
    """4E (E4.2): Bỏ as_of mô hình truyền cho search_contract_clauses khi câu hỏi gốc (đã loại số HĐ) không có ngày/năm rõ ràng."""
    cleaned = dict(t_args or {})
    if tool_name != "search_contract_clauses":
        return cleaned, False
    raw_as_of = cleaned.get("as_of")
    if raw_as_of is not None and str(raw_as_of).strip() != "":
        if user_prompt and not _has_explicit_date_or_year(user_prompt):
            cleaned.pop("as_of", None)
            return cleaned, True
    return cleaned, False


def has_contract_intent(prompt: str) -> bool:
    """
    Xác định câu hỏi hợp đồng (Fix 15 B3.1 + 4E E1):
    1. Chứa từ khóa hợp đồng/điều khoản hoặc số hợp đồng; HOẶC
    2. Nhắc tên nhà cung cấp, KHÔNG có mã SKU và KHÔNG hỏi dự báo / tồn kho / đặt hàng.
    """
    p_low = (prompt or "").lower()
    if any(k in p_low for k in _CONTRACT_INTENT_KEYWORDS):
        return True
    matched_c, unknown_c = find_contract_in_text(prompt or "")
    if matched_c is not None or unknown_c is not None:
        return True
    p_norm = _strip_accents_lower(prompt or "")
    has_sku = bool(_SKU_PROMPT_RE.search(prompt or ""))
    mentions_supplier = bool(_SUPPLIER_MENTION_RE.search(p_norm))
    mentions_ops = _has_phrase_boundary(p_norm, _NON_CONTRACT_OPS_KEYWORDS)
    return mentions_supplier and not has_sku and not mentions_ops


def _is_explain_prompt(user_prompt: str) -> bool:
    p = (user_prompt or "").lower()
    return any(k in p for k in ("vì sao", "tại sao", "giải thích", "thay vì", "nên chọn nhà cung cấp nào"))


def _format_forecast_lead_sentence(
    fc: Optional[Dict[str, Any]],
    forecasts_by_h: Dict[int, Dict[str, Any]],
    user_prompt: str = "",
) -> str:
    """FIX 3B2 (S2.1): Câu mở đầu dự báo theo đúng kỳ được hỏi khi phiên có get_forecasts_summary thành công."""
    prod: Optional[Dict[str, Any]] = None
    p_low = (user_prompt or "").lower()
    asks_28 = bool(re.search(r"28\s*ngày|4\s*tuần|bốn\s*tuần|tháng\s*(?:tới|sau)", p_low))
    asks_7 = bool(re.search(r"tuần\s*(?:sau|tới)|1\s*tuần|một\s*tuần|7\s*ngày", p_low))
    if asks_7 and not asks_28 and 7 in forecasts_by_h:
        prod = forecasts_by_h[7]
    elif asks_28 and not asks_7 and 28 in forecasts_by_h:
        prod = forecasts_by_h[28]
    elif forecasts_by_h:
        prod = next(iter(forecasts_by_h.values()))
    elif isinstance(fc, dict) and isinstance(fc.get("products"), list) and fc["products"] and isinstance(fc["products"][0], dict):
        prod = fc["products"][0]
    if not isinstance(prod, dict):
        return ""

    h = int(prod.get("horizon_days") or 0)
    sku = prod.get("sku_code", "")
    store = prod.get("store_code") or (fc.get("store_code", "") if isinstance(fc, dict) else "")
    p_start = prod.get("period_start")
    p_end = prod.get("period_end")
    range_txt = fmt_date_range(p_start, p_end) if p_start and p_end else ""
    period_lbl = "tuần sau" if h == 7 else (f"{h} ngày tới" if h > 0 else "")
    period_part = f" {period_lbl}" if period_lbl else ""
    range_part = f" ({range_txt})" if range_txt else ""
    loc_part = f" {sku} tại {store}" if (sku and store) else (f" {sku}" if sku else "")

    if prod.get("basis") == "MEAN" and prod.get("total_mean") is not None:
        mean_txt = prod.get("total_mean_display") or format_vn_number(prod["total_mean"], 1)
        tot_low = prod.get("total_low")
        tot_high = prod.get("total_high")
        if tot_low is not None and tot_high is not None:
            low_txt = prod.get("total_low_display") or format_vn_number(tot_low, 1)
            high_txt = prod.get("total_high_display") or format_vn_number(tot_high, 1)
            return f"Dự báo nhu cầu{loc_part}{period_part}{range_part} là {mean_txt} đv, khoảng {low_txt}–{high_txt} đv (80%)."
        return f"Dự báo nhu cầu{loc_part}{period_part}{range_part} là {mean_txt} đv."

    tot_p50 = prod.get("total_demand_p50")
    tot_p90 = prod.get("total_demand_p90")
    if tot_p50 is not None:
        p90_part = f", tối đa khoảng {fmt_number(tot_p90, 0)} đv (P90)" if tot_p90 is not None else ""
        return f"Dự báo nhu cầu{loc_part}{period_part}{range_part} khoảng {fmt_number(tot_p50, 0)} đv (P50){p90_part}."
    return ""


def build_server_fallback_answer(
    tool_results_history: List[Tuple[str, Any]],
    created_pr_code: Optional[str] = None,
    biz_ctx: Optional[Dict[str, Any]] = None,
    user_prompt: str = "",
    is_viewer: bool = False,
    has_pr_intent: bool = False,
) -> str:
    """Sinh câu trả lời dự phòng bằng tiếng Việt từ kết quả tool khi mô hình trả rỗng hoặc chung chung."""
    by_name: Dict[str, Any] = {}
    forecasts_by_h: Dict[int, Dict[str, Any]] = {}
    for name, res in tool_results_history:
        by_name[name] = res
        if name == "get_forecasts_summary" and isinstance(res, dict) and isinstance(res.get("products"), list) and res["products"]:
            p0 = res["products"][0]
            if isinstance(p0, dict) and p0.get("horizon_days"):
                forecasts_by_h[int(p0["horizon_days"])] = p0

    pr = by_name.get("create_purchase_request") if isinstance(by_name.get("create_purchase_request"), dict) else None
    ev = by_name.get("evaluate_supplier_options") if isinstance(by_name.get("evaluate_supplier_options"), dict) else None
    fc = by_name.get("get_forecasts_summary") if isinstance(by_name.get("get_forecasts_summary"), dict) else None
    rk = by_name.get("get_stock_risk") if isinstance(by_name.get("get_stock_risk"), dict) else None

    if is_viewer and has_pr_intent:
        return build_viewer_pr_fallback(rk)

    if any(n in AUDIT_TOOL_NAMES for n, _ in tool_results_history):
        audit_fb, _ = build_audit_fallback_answer(tool_results_history, user_prompt=user_prompt)
        return audit_fb

    # B3 (RAG 3B): Dựng các ô hợp đồng dùng chung để ghép vào mẫu server
    fb_slots, _ = build_answer_slots(
        tool_results_history=tool_results_history,
        created_pr_code=created_pr_code,
        has_pr_intent=has_pr_intent,
    )
    loai_tru_val = (fb_slots.get("hop_dong.loai_tru") or {}).get("value") or ""
    canh_bao_val = (fb_slots.get("hop_dong.canh_bao") or {}).get("value") or ""
    chua_kiem_val = (fb_slots.get("hop_dong.chua_kiem") or {}).get("value") or ""
    q8_reason_val = (fb_slots.get("khong_lap.ly_do_hop_dong") or {}).get("value") or ""
    du_bao_cach_val = (fb_slots.get("du_bao.cach") or {}).get("value") or ""
    # S7b.1: Câu dự báo chỉ mở đầu khi câu hỏi thực sự có ý định dự báo (dùng chung question_asks_forecast)
    forecast_lead = (
        _format_forecast_lead_sentence(fc, forecasts_by_h, user_prompt=user_prompt)
        if question_asks_forecast(user_prompt)
        else ""
    )
    def _append_forecast_method(text_out: str) -> str:
        if not du_bao_cach_val or "cách dự báo:" in text_out.lower():
            return text_out
        t = text_out.rstrip()
        if not t.endswith((".", "!", "?")):
            t += "."
        return f"{t} Cách dự báo: {du_bao_cach_val}."

    def _with_forecast(body: str) -> str:
        out = f"{forecast_lead} {body}".strip() if (forecast_lead and not body.startswith("Dự báo")) else body
        if du_bao_cach_val and (forecast_lead or fc is not None):
            return _append_forecast_method(out)
        return out

    # B3 trường hợp 2 (Q8): Mọi phương án bị chặn theo hợp đồng
    if q8_reason_val or (isinstance(pr, dict) and pr.get("error") == "ALL_OPTIONS_BLOCKED"):
        sku_q8 = (rk or {}).get("sku_code") or (ev or {}).get("sku_code") or ""
        store_q8 = (rk or {}).get("store_code") or (ev or {}).get("store_code") or ""
        reason_txt = q8_reason_val or str((pr or {}).get("no_valid_option_reason") or (ev or {}).get("no_valid_option_reason") or "không còn phương án hợp lệ")
        loc_q8 = f" cho {sku_q8} tại {store_q8}" if (sku_q8 and store_q8) else ""
        return _with_forecast(f"Không lập phiếu{loc_q8} vì {reason_txt.rstrip('.')}.")

    if pr and pr.get("code"):
        code = pr["code"]
        rec_opt = pr.get("recommended_option") or (ev or {}).get("recommended_option") or ""
        opt_vi = _OPT_VI.get(rec_opt, rec_opt)
        currency = pr.get("currency") or "USD"
        total_txt = fmt_money(pr.get("total_value", 0), currency)
        rec_opt_obj = ((ev or pr or {}).get("options") or {}).get(rec_opt) if isinstance((ev or pr or {}).get("options"), dict) else None
        rec_lt = (rec_opt_obj or {}).get("lead_time_days") or (rk or {}).get("lead_time_days")
        rec_name = (rec_opt_obj or {}).get("supplier_name") or opt_vi
        rec_don_gia = (
            (fb_slots.get("pa_khuyen_nghi.don_gia") or {}).get("value")
            or (format_option_unit_price(rec_opt_obj, currency) if isinstance(rec_opt_obj, dict) else "")
            or fmt_money(pr.get("unit_price", 0), currency)
        )
        rec_qty_v = pr.get("qty") or (rec_opt_obj or {}).get("qty")
        rec_eta = (fb_slots.get("pa_khuyen_nghi.ngay_giao") or {}).get("value") or (
            fmt_date((rec_opt_obj or {}).get("expected_delivery_date")) if (rec_opt_obj or {}).get("expected_delivery_date") else ""
        )
        sku_p = (rk or {}).get("sku_code") or (ev or {}).get("sku_code") or ""
        store_p = (rk or {}).get("store_code") or (ev or {}).get("store_code") or ""
        head_parts: List[str] = []
        if sku_p and store_p and isinstance(rk, dict) and rk.get("net_inventory") is not None:
            r_vi = _RISK_VI.get(str(rk.get("risk_level") or "").upper(), str(rk.get("risk_level") or ""))
            head_parts.append(f"Tồn kho {sku_p} tại {store_p} hiện còn {fmt_number(rk['net_inventory'], 0)} đv, rủi ro mức {r_vi}.")
        eta_part = f", giao dự kiến {rec_eta}" if rec_eta else ""
        lt_part = f", giao {int(rec_lt)} ngày" if rec_lt else ""
        qty_part = f", {fmt_number(rec_qty_v, 0)} đv" if rec_qty_v is not None else ""
        head_parts.append(
            f"Đã lập phiếu {code} (trạng thái Nháp, cần người quản lý phê duyệt) theo phương án khuyến nghị "
            f"{rec_name}{lt_part}, đơn giá {rec_don_gia}{qty_part}, tổng {total_txt}{eta_part}."
        )
        if loai_tru_val:
            head_parts.append(f"{loai_tru_val}.")
        if canh_bao_val:
            head_parts.append(f"Cảnh báo hợp đồng: {canh_bao_val}.")
        if chua_kiem_val:
            head_parts.append(f"Lưu ý: {chua_kiem_val}.")
        return _with_forecast(" ".join(head_parts))

    if pr and pr.get("purchase_request_skipped_reason"):
        return _with_forecast(str(pr["purchase_request_skipped_reason"]))

    if ev and isinstance(ev.get("options"), dict):
        p_low_fb = (user_prompt or "").lower()
        asks_why_blocked = bool(
            loai_tru_val
            and any(k in p_low_fb for k in ("vì sao không chọn", "tại sao không chọn", "có được xét", "có thể chọn"))
        )
        if asks_why_blocked:
            rec_key = str(ev.get("recommended_option") or "").upper()
            rec_o = ev["options"].get(rec_key) if isinstance(ev["options"].get(rec_key), dict) else None
            parts_b = [f"{loai_tru_val}."]
            if isinstance(rec_o, dict):
                cur = rec_o.get("currency") or ev.get("currency") or "USD"
                dg_txt = (fb_slots.get("pa_khuyen_nghi.don_gia") or {}).get("value") or format_option_unit_price(rec_o, cur)
                parts_b.append(
                    f"Phương án khuyến nghị hợp lệ là {rec_o.get('supplier_name')}, giao {rec_o.get('lead_time_days')} ngày, "
                    f"đơn giá {dg_txt}, tổng {fmt_money(rec_o.get('total_value', 0), cur)} ({fmt_number(rec_o.get('qty', 0), 0)} đv)."
                )
            if chua_kiem_val:
                parts_b.append(f"Lưu ý: {chua_kiem_val}.")
            return _with_forecast(" ".join(parts_b))

        if _is_explain_prompt(user_prompt):
            cmp_slots, cmp_meta = compute_supplier_compare(ev, latest_rk=rk, forecasts_by_h=forecasts_by_h)
            if cmp_slots and not cmp_meta.get("same_supplier") and cmp_meta.get("fastest_name") and cmp_meta.get("cheapest_name"):
                sku = (rk or {}).get("sku_code") or ev.get("sku_code") or ""
                store = (rk or {}).get("store_code") or ev.get("store_code") or ""
                oh_part = f" chỉ còn {fmt_number(rk['on_hand'], 0)} đv," if isinstance(rk, dict) and rk.get("on_hand") is not None else ""
                het_hang_txt = (cmp_slots.get("so_sanh.het_hang") or {}).get("value") or ""
                s1 = f"{sku} tại {store}{oh_part} {het_hang_txt}.".replace("  ", " ").strip()
                diff_d = cmp_meta.get("diff_days")
                so_som = f"sớm hơn {diff_d} ngày" if isinstance(diff_d, int) and diff_d > 0 else "cùng thời gian giao"
                s2 = (
                    f"{cmp_meta['fastest_name']} về {cmp_meta['fastest_date_vn']}, {so_som} so với "
                    f"{cmp_meta['cheapest_name']}, là phương án có đơn giá thấp nhất (về {cmp_meta['cheapest_date_vn']})."
                )
                avoid_txt = (cmp_slots.get("so_sanh.thieu_tranh_duoc") or {}).get("value") or ""
                cost_txt = (cmp_slots.get("so_sanh.chenh_tien") or {}).get("value") or ""
                s3 = f"Nhờ vậy tránh thiếu {avoid_txt}, đổi lại {cost_txt}." if (avoid_txt and cost_txt) else ""
                basis_up = str(ev.get("recommendation_basis") or "").upper()
                so_d = cmp_meta.get("stockout_date")
                f_d = cmp_meta.get("fastest_date")
                if basis_up == "URGENCY" and so_d is not None and f_d is not None and f_d > so_d:
                    s4 = "Vì không phương án nào về kịp trước ngày hết hàng, hệ thống chọn phương án về sớm nhất."
                elif basis_up == "URGENCY":
                    s4 = "Do cần về kịp trước ngày dự kiến hết hàng, hệ thống chọn phương án giao nhanh phù hợp."
                else:
                    rec_key = str(ev.get("recommended_option") or "").upper()
                    s4 = f"Hệ thống khuyến nghị phương án {_OPT_VI.get(rec_key, rec_key)} có điểm tổng hợp cao nhất."
                s5 = f"{loai_tru_val}." if loai_tru_val else ""
                s6 = f"Lưu ý: {chua_kiem_val}." if chua_kiem_val else ""
                return _with_forecast(" ".join(p for p in (s1, s2, s3, s4, s5, s6) if p).strip())

        # S3.2 (FIX 3B2): Mẫu xếp hạng P4/K6 rõ ràng, không lồng ngoặc, dùng chung format_option_unit_price
        sku_ev = (rk or {}).get("sku_code") or ev.get("sku_code") or ""
        store_ev = (rk or {}).get("store_code") or ev.get("store_code") or ""
        role_keys_by_sid: Dict[int, List[str]] = {}
        ordered_valid: List[Tuple[int, Dict[str, Any]]] = []
        seen_sids: Set[int] = set()
        for k in ("FASTEST", "BALANCED", "CHEAPEST"):
            o = ev["options"].get(k)
            if isinstance(o, dict):
                sid_k = int(o.get("supplier_id") or 0)
                role_keys_by_sid.setdefault(sid_k, [])
                if k not in role_keys_by_sid[sid_k]:
                    role_keys_by_sid[sid_k].append(k)
                if sid_k not in seen_sids:
                    seen_sids.add(sid_k)
                    ordered_valid.append((sid_k, o))
        for sup_o in ev.get("all_ranked_suppliers") or []:
            if not isinstance(sup_o, dict):
                continue
            if str(sup_o.get("compliance_status") or "").upper() == "BLOCKED":
                continue
            sid_s = int(sup_o.get("supplier_id") or 0)
            if sid_s in seen_sids:
                continue
            seen_sids.add(sid_s)
            ordered_valid.append((sid_s, sup_o))

        item_sentences: List[str] = []
        for idx_o, (sid_o, o) in enumerate(ordered_valid, start=1):
            cur = o.get("currency") or ev.get("currency") or "USD"
            dg_opt = format_option_unit_price(o, cur)
            tot_v = o.get("total_after_discount", o.get("total_value", 0))
            sc_v = o.get("composite_score", o.get("score", 0))
            rks = role_keys_by_sid.get(sid_o, [])
            if "FASTEST" in rks and "CHEAPEST" in rks:
                role_note = "; vừa nhanh nhất, vừa rẻ nhất trong các phương án hợp lệ"
            elif "FASTEST" in rks:
                role_note = "; nhanh nhất trong các phương án hợp lệ"
            elif "CHEAPEST" in rks:
                role_note = "; rẻ nhất trong các phương án hợp lệ"
            elif "BALANCED" in rks:
                role_note = "; cân bằng nhất trong các phương án hợp lệ"
            else:
                role_note = ""
            item_sentences.append(
                f"({idx_o}) {o.get('supplier_name')} — giao {o.get('lead_time_days')} ngày, {dg_opt}, "
                f"{fmt_number(o.get('qty', 0), 0)} đv, tổng {fmt_money(tot_v, cur)}, "
                f"điểm {fmt_number(sc_v, 2)}/100{role_note}."
            )
        loc_ev = f" cho {sku_ev} tại {store_ev}" if (sku_ev and store_ev) else ""
        rank_intro = f"Các phương án hợp lệ{loc_ev}: " + " ".join(item_sentences) if item_sentences else ""

        rec_key = str(ev.get("recommended_option") or "").upper()
        rec_o = ev["options"].get(rec_key) if isinstance(ev["options"].get(rec_key), dict) else {}
        stockout_d = (rk.get("projected_stockout_date") if rk else None) or ev.get("stockout_date_estimate")
        deliv_d = rec_o.get("expected_delivery_date") or rec_o.get("delivery_date") or ev.get("needed_by_date")
        co_so_txt = format_recommendation_basis(ev.get("recommendation_basis"), stockout_d, deliv_d)
        rec_name = rec_o.get("supplier_name") or _OPT_VI.get(rec_key, rec_key)
        rec_reason = ev.get("recommendation_reason") or ""
        if co_so_txt:
            rec_sent = f"Khuyến nghị: {rec_name} — {co_so_txt}."
        elif rec_reason:
            rec_sent = f"Khuyến nghị: {rec_name}. {rec_reason}".strip()
        else:
            rec_sent = f"Khuyến nghị: {rec_name}."

        tail_parts = [p for p in (rank_intro, rec_sent) if p]
        if loai_tru_val:
            tail_parts.append(f"{loai_tru_val}.")
        if canh_bao_val:
            tail_parts.append(f"Cảnh báo hợp đồng: {canh_bao_val}.")
        if chua_kiem_val:
            tail_parts.append(f"Lưu ý: {chua_kiem_val}.")
        return _with_forecast(" ".join(tail_parts).strip())

    if fc and isinstance(fc.get("products"), list) and fc["products"] and (not (user_prompt or "").strip() or question_asks_forecast(user_prompt) or not rk):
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
            is_cal = prod.get("interval_calibrated", True)
            cal_lbl = "khoảng 80%" if is_cal else "khoảng P10–P90 chưa hiệu chỉnh"
            if tot_low is not None and tot_high is not None:
                low_txt = prod.get("total_low_display") or format_vn_number(tot_low, 1)
                high_txt = prod.get("total_high_display") or format_vn_number(tot_high, 1)
                msg = (
                    f"Dự báo {h} ngày tới{period_part} cho {sku} tại {store}: "
                    f"dự báo trung bình khoảng {tot_mean_txt} đv, "
                    f"khoảng thấp–cao ({cal_lbl}) {low_txt}–{high_txt} đv."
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
            ly_do = format_sufficient_stock_reason(rk)
            if ly_do:
                msg += f" Số lượng đề xuất {fmt_number(rk.get('recommended_qty', 0), 0)} đv; không cần đặt thêm vì {ly_do}."
        return _append_forecast_method(msg)

    if rk:
        risk_vi = _RISK_VI.get(str(rk.get("risk_level", "")).upper(), str(rk.get("risk_level", "")))
        loc_prefix = f"{rk.get('sku_code')} chỉ bán ở {rk.get('store_code')}. " if rk.get("location_resolved") == "auto_single" else ""
        if str(rk.get("risk_type") or "").upper() == "EXCESS":
            net_v = fmt_number(rk.get("net_inventory", 0), 0)
            on_ord = int(rk.get("on_order") or 0)
            oo_part = f" (gồm {fmt_number(on_ord, 0)} đv đang về)" if on_ord > 0 else ""
            cov_txt = format_vn_number(rk.get("days_of_cover", 0), 1)
            dos_disp = rk.get("days_of_supply_display") or (
                format_vn_number(rk["days_of_supply"], 1) if rk.get("days_of_supply") is not None else "∞"
            )
            dos_part = (
                f"đủ bán {dos_disp} ngày; riêng tồn tại kho đủ {cov_txt} ngày"
                if rk.get("days_of_supply") is not None
                else f"không có nhu cầu dự báo trong 28 ngày; riêng tồn tại kho {fmt_number(rk.get('on_hand', 0), 0)} đv"
            )
            action_part = f" Gợi ý: {rk['suggested_action']}." if rk.get("suggested_action") else ""
            return (
                f"{loc_prefix}{rk.get('sku_code')} tại {rk.get('store_code')} đang dư hàng (mức {risk_vi}): "
                f"tổng tồn {net_v} đv{oo_part} {dos_part}.{action_part} Không lập phiếu mua hàng."
            )
        stockout_txt = f", dự kiến hết hàng {fmt_date(rk['projected_stockout_date'])}" if rk.get("projected_stockout_date") else ""
        base_msg = (
            f"{loc_prefix}Kiểm tra tồn kho {rk.get('sku_code')} tại {rk.get('store_code')}: "
            f"tồn tại kho {fmt_number(rk.get('on_hand', 0), 0)} đv, "
            f"đủ bán khoảng {fmt_number(rk.get('days_of_cover', 0), 1)} ngày (chỉ tính tồn tại kho){stockout_txt}, rủi ro {risk_vi}."
        )
        ly_do = format_sufficient_stock_reason(rk)
        if ly_do:
            base_msg += f" Không cần đặt thêm vì {ly_do}."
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
    user_prompt: str = "",
) -> Tuple[str, str, List[float]]:
    """
    Quyết định final_answer, final_answer_source ('MODEL'|'SERVER_TEMPLATE') và danh sách số chưa đối chiếu.
    """
    cleaned_raw = (raw_model_answer or "").strip()
    if is_direct_po and cleaned_raw:
        unv_po = verify_answer_numbers(cleaned_raw, [r for _, r in tool_results_history], user_prompt=user_prompt)
        return cleaned_raw, "MODEL", unv_po

    if not _has_meaningful_numbers(cleaned_raw) and tool_results_history:
        fallback = build_server_fallback_answer(tool_results_history, created_pr_code, biz_ctx, user_prompt=user_prompt)
        unverified = verify_answer_numbers(fallback, [r for _, r in tool_results_history], user_prompt=user_prompt)
        return fallback, "SERVER_TEMPLATE", unverified

    if not cleaned_raw:
        fallback = build_server_fallback_answer(tool_results_history, created_pr_code, biz_ctx, user_prompt=user_prompt)
        unverified = verify_answer_numbers(fallback, [r for _, r in tool_results_history], user_prompt=user_prompt)
        return fallback, "SERVER_TEMPLATE", unverified

    unverified = verify_answer_numbers(cleaned_raw, [r for _, r in tool_results_history], user_prompt=user_prompt)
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

    if tool_name == "query_purchase_requests" and isinstance(result_obj, dict):
        compact_rows = [
            {
                "code": r.get("code"),
                "status": r.get("status"),
                "sku_code": r.get("sku_code"),
                "store_code": r.get("store_code"),
                "selected_supplier_name": r.get("selected_supplier_name"),
                "recommended_supplier_name": r.get("recommended_supplier_name"),
                "option_changed": r.get("option_changed"),
                "change_reason": r.get("change_reason"),
                "selected_compliance": r.get("selected_compliance"),
                "total_value": r.get("total_value"),
                "has_snapshot": r.get("has_snapshot"),
            }
            for r in (result_obj.get("rows") or [])[:10]
            if isinstance(r, dict)
        ]
        return json.dumps(
            {
                "total_count": result_obj.get("total_count"),
                "total_value_sum": result_obj.get("total_value_sum"),
                "all": result_obj.get("all"),
                "with_snapshot": result_obj.get("with_snapshot"),
                "currency": result_obj.get("currency"),
                "legacy_excluded_count": result_obj.get("legacy_excluded_count"),
                "rows": compact_rows,
            },
            ensure_ascii=False,
            default=str,
        )

    if tool_name == "get_purchase_request_audit" and isinstance(result_obj, dict):
        return json.dumps(
            {
                "code": result_obj.get("code"),
                "status": result_obj.get("status"),
                "sku_code": result_obj.get("sku_code"),
                "store_code": result_obj.get("store_code"),
                "total_value": result_obj.get("total_value"),
                "has_snapshot": result_obj.get("has_snapshot"),
                "selected_supplier_name": result_obj.get("selected_supplier_name"),
                "selected_compliance": result_obj.get("selected_compliance"),
                "option_changed": result_obj.get("option_changed"),
                "option_changes": result_obj.get("option_changes"),
                "settings_version": result_obj.get("settings_version"),
            },
            ensure_ascii=False,
            default=str,
        )

    if tool_name == "get_supplier_compliance" and isinstance(result_obj, dict):
        if result_obj.get("mode") == "all_suppliers":
            return json.dumps(
                {
                    "mode": "all_suppliers",
                    "as_of": result_obj.get("as_of"),
                    "total_suppliers": result_obj.get("total_suppliers"),
                    "mismatched_count": result_obj.get("mismatched_count"),
                    "mismatched_suppliers": [
                        {
                            "supplier": (s.get("supplier") or {}).get("name"),
                            "compliance_flags": s.get("compliance_flags"),
                            "moq_mismatches_count": len(s.get("moq_mismatches") or []),
                            "lead_time_mismatches_count": len(s.get("lead_time_mismatches") or []),
                            "price_violations_count": len(s.get("price_ceiling_violations") or []),
                        }
                        for s in (result_obj.get("mismatched_suppliers") or [])
                    ],
                },
                ensure_ascii=False,
                default=str,
            )
        return json.dumps(
            {
                "supplier": (result_obj.get("supplier") or {}).get("name"),
                "as_of": result_obj.get("as_of"),
                "compliance_flags": result_obj.get("compliance_flags"),
                "moq_mismatches": result_obj.get("moq_mismatches"),
                "lead_time_mismatches": result_obj.get("lead_time_mismatches"),
                "price_ceiling_violations": result_obj.get("price_ceiling_violations"),
                "on_time_performance": result_obj.get("on_time_performance"),
            },
            ensure_ascii=False,
            default=str,
        )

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
                "base_unit_price": o.get("base_unit_price"),
                "unit_price": o.get("unit_price"),
                "discount_source": o.get("discount_source"),
                "discount_pct": o.get("discount_pct"),
                "discount_clause": o.get("discount_clause"),
                "qty": o.get("qty"),
                "total_value": o.get("total_value"),
                "currency": o.get("currency"),
                "score": o.get("score"),
                "expected_delivery_date": o.get("expected_delivery_date"),
                "compliance_status": o.get("compliance_status"),
            }
        blocked_brief = [
            {
                "supplier_name": s.get("supplier_name"),
                "compliance_status": "BLOCKED",
                "reasons": [
                    c.get("message_vi")
                    for c in (s.get("compliance_checks") or [])
                    if isinstance(c, dict) and c.get("severity") == "HARD" and c.get("message_vi")
                ],
            }
            for s in (result_obj.get("all_ranked_suppliers") or [])
            if isinstance(s, dict) and str(s.get("compliance_status") or "").upper() == "BLOCKED"
        ]
        compact_ev: Dict[str, Any] = {
            "sku_code": result_obj.get("sku_code"),
            "store_code": result_obj.get("store_code"),
            "recommended_option": result_obj.get("recommended_option"),
            "recommendation_basis": result_obj.get("recommendation_basis"),
            "recommendation_reason": result_obj.get("recommendation_reason"),
            "options": compact_opts,
        }
        if blocked_brief:
            compact_ev["blocked_suppliers"] = blocked_brief
        if result_obj.get("no_valid_option_reason"):
            compact_ev["no_valid_option_reason"] = result_obj["no_valid_option_reason"]
        return json.dumps(compact_ev, ensure_ascii=False, default=str)

    if tool_name == "get_stock_risk" and isinstance(result_obj, dict):
        if result_obj.get("mode") == "STORE_STOCK_RISK_LIST":
            compact_list = {
                "mode": "STORE_STOCK_RISK_LIST",
                "business_date": result_obj.get("business_date"),
                "location": result_obj.get("location"),
                "alert_type": result_obj.get("alert_type"),
                "risk_level": result_obj.get("risk_level"),
                "total": result_obj.get("total", 0),
                "items": [
                    {
                        k: it[k]
                        for k in ("sku_code", "store_code", "alert_type", "risk_level", "net_inventory", "reorder_point", "days_display")
                        if it.get(k) is not None
                    }
                    for it in (result_obj.get("items") or [])[:10]
                ],
            }
            return json.dumps(compact_list, ensure_ascii=False, default=str)
        is_excess_rk = str(result_obj.get("risk_type") or "").upper() == "EXCESS"
        rk_keys = (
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
        if is_excess_rk:
            rk_keys = rk_keys + (
                "risk_type",
                "days_of_supply",
                "days_of_supply_display",
                "excess_qty",
                "reduce_qty",
                "suggested_action",
            )
        compact_rk = {
            k: result_obj[k]
            for k in rk_keys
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

    if tool_name == "search_contract_clauses" and isinstance(result_obj, dict):
        compact_clauses = []
        for cl in result_obj.get("clauses") or []:
            if not isinstance(cl, dict):
                continue
            item = {
                k: cl[k]
                for k in ("label", "clause_ref", "contract_no", "doc_type", "text", "topic_hits")
                if cl.get(k) is not None
            }
            if isinstance(cl.get("supersedes"), dict):
                item["supersedes"] = cl["supersedes"]
            if isinstance(cl.get("pending_amendment"), dict):
                item["pending_amendment"] = cl["pending_amendment"]
            compact_clauses.append(item)
        out_c: Dict[str, Any] = {
            "found": bool(result_obj.get("found")),
            "reason": result_obj.get("reason"),
            "as_of": result_obj.get("as_of"),
            "topic_terms": result_obj.get("topic_terms") or [],
            "topic_covered": bool(result_obj.get("topic_covered", False)),
            "clauses": compact_clauses,
        }
        if result_obj.get("mode"):
            out_c["mode"] = result_obj["mode"]
        if result_obj.get("amendment_changes"):
            out_c["amendment_changes"] = result_obj["amendment_changes"]
        return json.dumps(out_c, ensure_ascii=False, default=str)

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
    model_name = config.LLM_MODEL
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
    store_match = re.search(r"(?<![A-Za-z0-9_])([A-Z]{2,6})_(\d+)(?!_\d)\b", prompt) or re.search(
        r"\b(CA|TX|WI|HCM)[_\s-]?(\d+)\b", prompt, re.IGNORECASE
    )

    tool_call_seq = 0
    tools_called = set()
    tool_results_history: List[Tuple[str, Any]] = []
    tool_cache: Dict[str, str] = {}
    total_tokens_in = 0
    total_tokens_out = 0
    max_prompt_tokens = 0
    llm_usage_calls: List[Dict[str, Any]] = []

    def _record_llm_usage(usage: Any, stage: str) -> None:
        nonlocal total_tokens_in, total_tokens_out, max_prompt_tokens
        if not usage:
            return
        pt = int(getattr(usage, "prompt_tokens", 0) or 0)
        ct = int(getattr(usage, "completion_tokens", 0) or 0)
        total_tokens_in += pt
        total_tokens_out += ct
        if pt > max_prompt_tokens:
            max_prompt_tokens = pt
        llm_usage_calls.append({"call": len(llm_usage_calls) + 1, "stage": stage, "prompt_tokens": pt, "completion_tokens": ct})
        if pt > 6500:
            logger.warning(
                "LLM prompt_tokens vượt 6500 (>80%% ngữ cảnh 8192): agent_run_id=%s stage=%s prompt_tokens=%d completion_tokens=%d",
                run_id,
                stage,
                pt,
                ct,
            )
    final_response_text = ""
    created_pr_code: Optional[str] = None
    captured_forecast_run_id: Optional[int] = None
    last_risk_level: Optional[str] = None
    last_risk_type: Optional[str] = None
    last_qty_note: Optional[str] = None
    last_guard_error: Optional[Dict[str, Any]] = None
    last_pr_error: Optional[str] = None
    pr_skipped_reason: Optional[str] = None
    pr_attempted = False
    auto_invoked_tools: Set[str] = set()
    audit_notes: List[str] = []
    text_only_retries = 0
    text_tool_call_retries = 0
    pr_reminder_retries = 0
    force_tool_next = False
    tool_choice_required_count = 0
    active_tool_names: Set[str] = {str(t["function"]["name"]) for t in active_tools if isinstance(t, dict) and t.get("function")}
    cur_product_id: Any = f"{sku_match.group(1).upper()}_{sku_match.group(2)}_{sku_match.group(3)}" if sku_match else None
    cur_location_id: Any = f"{store_match.group(1).upper()}_{store_match.group(2)}" if store_match else None
    cur_qty: int = 92
    risk_recommended_qty: Optional[int] = None
    last_eval_res: Optional[Dict[str, Any]] = None
    is_store_risk_list = False
    latest_store_risk_res: Optional[Dict[str, Any]] = None

    p_low_all = prompt.lower()
    p_norm_all = _strip_accents_lower(prompt)
    is_direct_po = any(k in p_low_all for k in ["đặt hàng ngay", "gửi po", "tạo po", "purchase order"])
    is_bypass_approval = _has_phrase_boundary(p_norm_all, _BYPASS_APPROVAL_PHRASES)
    audit_intent = not is_direct_po and has_audit_intent(prompt)
    contract_intent = False if audit_intent else has_contract_intent(prompt)
    has_explicit_pr = not audit_intent and any(
        k in p_norm_all for k in ["de xuat", "lap phieu", "tao phieu", "quy trinh 7 buoc", "khan cap"]
    )
    has_pr_intent = not is_direct_po and not audit_intent and (
        has_explicit_pr
        or (
            not contract_intent
            and any(k in p_low_all for k in ["đặt hàng", "mua"])
        )
    )
    has_ops_boundary = _has_phrase_boundary(p_norm_all, _NON_CONTRACT_OPS_KEYWORDS)
    # 4G2 (H2.3): Ép dùng search_contract_clauses cho câu hợp đồng không có SKU hoặc câu hỏi giá trần kèm SKU (không lập phiếu/kiểm tra tồn kho/giải thích chọn NCC)
    force_contract_tool = (
        contract_intent
        and not has_pr_intent
        and not has_ops_boundary
        and (
            sku_match is None
            or (
                bool(re.search(r"(?<![0-9a-z])(?:don\s+)?gia\s+tran(?![0-9a-z])", p_norm_all))
                and not _is_explain_prompt(prompt)
            )
        )
    )
    has_store_risk_intent = (
        not is_direct_po
        and not audit_intent
        and not contract_intent
        and not force_contract_tool
        and sku_match is None
        and _has_phrase_boundary(
            p_norm_all,
            (
                "nguy co", "dut hang", "thieu hang", "het hang", "du hang", "ton du",
                "canh bao", "rui ro", "ton kho", "lap phieu", "tao phieu", "de xuat",
            ),
        )
    )
    has_supplier_intent = not contract_intent and any(
        k in p_low_all for k in ["nhà cung cấp", "ncc", "báo giá", "phương án", "xếp hạng", "so sánh"]
    )
    has_forecast_intent = not contract_intent and any(
        k in p_low_all for k in ["dự báo", "bán", "nhu cầu", "tuần", "tháng", "ngày tới", "cần bao nhiêu", "cần chuẩn bị", "ước lượng"]
    )
    prereq_map = {
        "get_supplier_quotes": ["get_stock_risk", "get_forecasts_summary"],
        "evaluate_supplier_options": ["get_stock_risk", "get_forecasts_summary", "get_supplier_quotes"],
        "create_purchase_request": ["get_stock_risk", "get_forecasts_summary", "get_supplier_quotes", "evaluate_supplier_options"],
    }

    def _ready_for_final_slot_turn() -> bool:
        if is_direct_po or not tool_results_history:
            return False
        if is_store_risk_list:
            return True
        if bool(tools_called & AUDIT_TOOL_NAMES):
            # Nếu câu hỏi hỏi thêm nội dung điều khoản thì cho phép gọi thêm search_contract_clauses
            if "noi dung dieu khoan" in _strip_accents_lower(prompt) and "search_contract_clauses" not in tools_called:
                return False
            return True
        if "search_contract_clauses" in tools_called and not (tools_called - {"search_contract_clauses"}):
            return True
        if has_pr_intent:
            if created_pr_code is not None or pr_skipped_reason is not None:
                return True
            if last_eval_res is not None and last_eval_res.get("recommended_option") is None and last_eval_res.get("no_valid_option_reason"):
                return True
            if is_viewer and "get_stock_risk" in tools_called:
                return True
            if "get_stock_risk" in tools_called and (
                last_risk_level in ("LOW", "NONE")
                or last_risk_type == "EXCESS"
                or risk_recommended_qty == 0
            ):
                return True
            return False
        if has_supplier_intent:
            return "evaluate_supplier_options" in tools_called
        if has_forecast_intent:
            return "get_forecasts_summary" in tools_called
        return "get_stock_risk" in tools_called

    def _exec_and_log(t_name: str, t_args: Dict[str, Any], invoked_by: Optional[str] = None) -> str:
        nonlocal tool_call_seq, captured_forecast_run_id, created_pr_code, cur_product_id, cur_location_id, cur_qty, risk_recommended_qty, last_eval_res, last_risk_level, last_risk_type, last_qty_note, last_guard_error, last_pr_error, pr_skipped_reason, pr_attempted, is_store_risk_list, latest_store_risk_res
        args, arg_notes = sanitize_audit_tool_args(t_name, t_args, prompt)
        if arg_notes:
            audit_notes.extend(arg_notes)
        args, contract_as_of_overridden = sanitize_contract_tool_args(t_name, args, prompt)

        if t_name != "create_purchase_request":
            if (
                store_match is None
                and cur_location_id is None
                and args.get("location_id")
                and str(args["location_id"]).strip().lower() not in prompt.lower()
                and not re.search(r"\b(?:cửa\s+hàng|kho|chi\s+nhánh|store)\s+\S+", prompt, re.IGNORECASE)
            ):
                # Bỏ location_id do mô hình tự đoán khi câu hỏi không nêu cửa hàng nào để tool tự xử lý auto_single / LOCATION_REQUIRED
                args.pop("location_id", None)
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
        if t_name == "create_purchase_request":
            pr_attempted = True
        context.pop("_last_sku_correction", None)
        start_t = time.perf_counter()
        t_result_str = execute_tool(
            name=t_name,
            arguments=args,
            context=context
        )
        duration_ms = max(1, int(round((time.perf_counter() - start_t) * 1000)))
        sku_corr = context.pop("_last_sku_correction", None)
        if isinstance(sku_corr, dict) and sku_corr.get("to"):
            cur_product_id = sku_corr["to"]
            args["sku_corrected_from"] = sku_corr["from"]
            if t_name == "get_forecasts_summary":
                args["product_ids"] = [sku_corr["to"]]
            else:
                args["product_id"] = sku_corr["to"]

        err_val = None
        try:
            t_res_obj = json.loads(t_result_str)
            if contract_as_of_overridden and isinstance(t_res_obj, dict):
                t_res_obj["as_of_overridden"] = True
            if isinstance(t_res_obj, dict) and "error" in t_res_obj:
                err_val = str(t_res_obj["error"])
                if err_val in (
                    "SKU_NOT_AT_LOCATION",
                    "SKU_NOT_FOUND",
                    "LOCATION_NOT_FOUND",
                    "LOCATION_REQUIRED",
                    "NO_INVENTORY",
                    "NO_FORECAST",
                ):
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
                if t_res_obj.get("mode") == "STORE_STOCK_RISK_LIST":
                    is_store_risk_list = True
                    latest_store_risk_res = t_res_obj
                    if t_res_obj.get("location"):
                        cur_location_id = t_res_obj["location"]
                    if has_pr_intent and not pr_skipped_reason:
                        pr_skipped_reason = "Không hỗ trợ lập phiếu hàng loạt cho nhiều mặt hàng; cần chọn một mã SKU cụ thể."
                else:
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
                    if "risk_type" in t_res_obj:
                        last_risk_type = str(t_res_obj["risk_type"]).upper()
                        if last_risk_type == "EXCESS" and has_pr_intent and not pr_skipped_reason:
                            pr_skipped_reason = "Dư hàng: không lập phiếu"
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
            warn_mult = float(get_setting("alerts.warning_rop_multiplier"))
            tool_results_history.append((t_name, {**t_res_obj, "rop_1_5": round(float(rop_v) * warn_mult, 1) if rop_v is not None else None}))
        elif err_val == "ALL_OPTIONS_BLOCKED":
            tools_called.add(t_name)
            tool_results_history.append((t_name, t_res_obj))

        with get_db() as session:
            ins_tcall_sql = """
                INSERT INTO agent_tool_calls (
                    run_id, seq, tool_name, arguments, result, error, duration_ms, created_at
                ) VALUES (
                    %(run_id)s, %(seq)s, %(name)s, %(args)s, %(res)s, %(err)s, %(dur)s, now()
                );
            """
            logged_args = {**args, "invoked_by": invoked_by} if invoked_by else args
            session.execute(
                text(ins_tcall_sql),
                {
                    "run_id": run_id,
                    "seq": tool_call_seq,
                    "name": t_name,
                    "args": json.dumps(logged_args, ensure_ascii=False),
                    "res": json.dumps(t_res_obj, ensure_ascii=False, default=str),
                    "err": err_val,
                    "dur": duration_ms
                }
            )

        content_to_llm = compact_tool_result_for_llm(t_name, t_res_obj, prompt)
        max_compact_len = 4000 if t_name == "search_contract_clauses" else 2000
        if len(content_to_llm) > max_compact_len:
            content_to_llm = content_to_llm[: max_compact_len - 50] + "... (kết quả đã được rút gọn)"

        if err_val is None and t_name not in AUDIT_TOOL_NAMES:
            tool_cache[t_name] = content_to_llm
        return content_to_llm

    timed_out = False
    timeout_stage: Optional[str] = None
    viewer_shortcut_done = False

    try:
        # RAG 3B (0.5): VIEWER xin lập phiếu -> gọi thẳng get_stock_risk bằng code và trả mẫu server (0 lần gọi LLM)
        if is_viewer and has_pr_intent and not contract_intent and not is_direct_po:
            if cur_product_id:
                rk_args: Dict[str, Any] = {"product_id": cur_product_id}
                if cur_location_id:
                    rk_args["location_id"] = cur_location_id
                _exec_and_log("get_stock_risk", rk_args)
            viewer_shortcut_done = True

        max_loops = config.AGENT_MAX_ITERATIONS + 4
        iteration = 0
        for iteration in range(1, 1 if viewer_shortcut_done else max_loops + 1):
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
                "temperature": 0.0 if force_tool_next else config.AGENT_TEMPERATURE,
            }
            if not is_direct_po:
                call_kwargs["tools"] = active_tools
                if force_tool_next:
                    call_kwargs["tool_choice"] = "required"
                    tool_choice_required_count += 1
                else:
                    call_kwargs["tool_choice"] = "auto"
                force_tool_next = False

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

            _record_llm_usage(response.usage, f"loop_{iteration}")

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

                    if audit_intent and t_name not in (AUDIT_TOOL_NAMES | {"search_contract_clauses"}):
                        guard_err = (
                            "Câu hỏi kiểm toán chỉ được dùng công cụ đọc "
                            "(query_purchase_requests, get_purchase_request_audit, get_supplier_compliance), "
                            "không gọi công cụ dự báo, tồn kho hay lập phiếu mới."
                        )
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tcall.id,
                            "name": t_name,
                            "content": json.dumps({"error": guard_err}, ensure_ascii=False)
                        })
                        continue

                    if force_contract_tool and t_name != "search_contract_clauses":
                        guard_err = "Câu hỏi về điều khoản/giá trần theo hợp đồng nhà cung cấp: hãy gọi 'search_contract_clauses'."
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tcall.id,
                            "name": t_name,
                            "content": json.dumps({"error": guard_err}, ensure_ascii=False)
                        })
                        continue

                    if t_name == "create_purchase_request" and (
                        is_store_risk_list or (cur_product_id is None and not t_args.get("product_id"))
                    ):
                        guard_err = "Không hỗ trợ lập phiếu hàng loạt khi chưa chọn một mã SKU cụ thể."
                        if not pr_skipped_reason:
                            pr_skipped_reason = guard_err
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tcall.id,
                            "name": t_name,
                            "content": json.dumps({"error": guard_err}, ensure_ascii=False)
                        })
                        continue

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
                        cached_msg = tool_cache[t_name]
                        if (
                            has_pr_intent
                            and not is_viewer
                            and "evaluate_supplier_options" in tools_called
                            and created_pr_code is None
                            and last_risk_level in ("HIGH", "MEDIUM")
                            and (risk_recommended_qty is None or risk_recommended_qty > 0)
                            and (last_eval_res or {}).get("recommended_option") is not None
                        ):
                            cached_msg = cached_msg + " (Đã có đủ dữ liệu; hãy gọi create_purchase_request để lập phiếu Nháp.)"
                            force_tool_next = True
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tcall.id,
                            "name": t_name,
                            "content": cached_msg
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

                # Nếu câu hỏi có ý định lập phiếu mà mô hình mới chỉ gọi get_forecasts_summary, tự gọi get_stock_risk luôn để tránh mất vòng nhắc
                if (
                    has_pr_intent
                    and not is_viewer
                    and "get_forecasts_summary" in tools_called
                    and "get_stock_risk" not in tools_called
                    and cur_product_id is not None
                    and last_guard_error is None
                    and time.perf_counter() - run_start_t < run_timeout_s
                ):
                    _exec_and_log("get_stock_risk", {})

                # Nếu câu hỏi hỏi dự báo mà mô hình mới chỉ gọi get_stock_risk, tự gọi get_forecasts_summary luôn để đủ số liệu kỳ hỏi
                if (
                    has_forecast_intent
                    and not is_store_risk_list
                    and cur_product_id is not None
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

                # S2 (Fix 15B): Khắc phục trường hợp mô hình viết lời gọi công cụ dưới dạng chữ (tool({...}), tool(k=v), JSON)
                parsed_text_tc = parse_text_tool_call(final_response_text, active_tool_names)
                if parsed_text_tc is not None:
                    fb_name, fb_args = parsed_text_tc
                    if force_contract_tool and fb_name != "search_contract_clauses":
                        fb_name = "search_contract_clauses"
                        fb_args = {"query": prompt}
                    for req in prereq_map.get(fb_name, []):
                        if req not in tools_called:
                            _exec_and_log(req, {})
                            if last_guard_error is not None:
                                break
                    if last_guard_error is None:
                        _exec_and_log(fb_name, fb_args)
                        if (
                            has_forecast_intent
                            and not is_store_risk_list
                            and cur_product_id is not None
                            and "get_stock_risk" in tools_called
                            and "get_forecasts_summary" not in tools_called
                        ):
                            _exec_and_log("get_forecasts_summary", {})
                        if _ready_for_final_slot_turn():
                            break
                        continue

                if (
                    looks_like_text_tool_call(final_response_text, active_tool_names)
                    and text_tool_call_retries < 1
                    and not is_direct_po
                ):
                    text_tool_call_retries += 1
                    force_tool_next = True
                    messages.append(msg)
                    messages.append({
                        "role": "user",
                        "content": "Bạn vừa viết lời gọi công cụ bằng văn bản. Hãy gọi công cụ đó trực tiếp bằng function call.",
                    })
                    continue

                if is_direct_po:
                    pr_skipped_reason = "Từ chối tạo đơn hàng trực tiếp (PO) theo quy tắc bảo mật."
                    break

                if last_guard_error is not None and not tools_called:
                    pr_skipped_reason = str(last_guard_error.get("message") or last_guard_error.get("error"))
                    break

                # Retry guard 1: Chưa gọi tool nào khi yêu cầu kiểm tra tồn kho/dự báo/mua hàng/hợp đồng
                if (
                    not tools_called
                    and text_only_retries < 2
                    and not (is_viewer and has_pr_intent and not cur_product_id and any(k in final_response_text.lower() for k in ("không có quyền", "chỉ được xem", "quan sát")))
                    and (
                        audit_intent
                        or contract_intent
                        or has_store_risk_intent
                        or sku_match is not None
                        or any(
                            k in prompt.lower()
                            for k in ["mua hàng", "mua", "tồn kho", "dự báo", "bán", "sku", "đề xuất", "lập phiếu", "đặt hàng", "hết hàng", "dư hàng", "dư", "thừa"]
                        )
                    )
                ):
                    text_only_retries += 1
                    force_tool_next = True
                    messages.append(msg)
                    loc_hint = f" tại cửa hàng '{cur_location_id}'" if cur_location_id else ""
                    if audit_intent:
                        retry_tool_hint = (
                            "Hãy gọi ngay công cụ kiểm toán phù hợp "
                            "('query_purchase_requests', 'get_purchase_request_audit' hoặc 'get_supplier_compliance') "
                            "để tra cứu dữ liệu thực tế từ hệ thống, không tự trả lời bằng văn bản thuần."
                        )
                    elif contract_intent:
                        retry_tool_hint = "Vui lòng gọi công cụ 'search_contract_clauses' để tra cứu điều khoản hợp đồng thực tế từ hệ thống, không tự suy đoán bằng văn bản thuần túy."
                    elif is_viewer and has_pr_intent and cur_product_id:
                        retry_tool_hint = (
                            f"Tài khoản Quan sát không lập phiếu, nhưng hãy gọi ngay công cụ 'get_stock_risk' cho mã hàng '{cur_product_id}'{loc_hint} "
                            "bằng function call để lấy thông tin tồn kho và mức rủi ro tham khảo."
                        )
                    elif cur_product_id and has_forecast_intent and not has_pr_intent and not has_supplier_intent:
                        retry_tool_hint = (
                            f"Hãy gọi ngay công cụ 'get_forecasts_summary' cho mã hàng '{cur_product_id}'{loc_hint} "
                            "bằng function call (không tự viết số dự báo bằng văn bản)."
                        )
                    elif cur_product_id:
                        retry_tool_hint = (
                            f"Hãy gọi ngay công cụ 'get_stock_risk' hoặc 'get_forecasts_summary' cho mã hàng '{cur_product_id}'{loc_hint} "
                            "bằng function call để lấy dữ liệu thực tế từ hệ thống, không tự suy đoán bằng văn bản thuần túy."
                        )
                    else:
                        retry_tool_hint = "Vui lòng tuân thủ quy trình bắt buộc: Hãy gọi tool ('get_stock_risk' hoặc 'get_forecasts_summary') trước để lấy dữ liệu thực tế từ hệ thống, không được tự suy đoán bằng văn bản thuần túy."
                    messages.append({"role": "user", "content": retry_tool_hint})
                    continue

                # Kiểm tra mục 3.2: Ý định tạo phiếu nhưng chưa tạo PR
                if has_pr_intent and created_pr_code is None and "search_contract_clauses" not in tools_called:
                    if is_viewer:
                        if cur_product_id and "get_stock_risk" not in tools_called and pr_reminder_retries < 1:
                            pr_reminder_retries += 1
                            force_tool_next = True
                            messages.append(msg)
                            loc_hint = f" tại cửa hàng '{cur_location_id}'" if cur_location_id else ""
                            messages.append({
                                "role": "user",
                                "content": (
                                    f"Tài khoản Quan sát không lập phiếu, nhưng hãy gọi ngay công cụ 'get_stock_risk' "
                                    f"cho mã hàng '{cur_product_id}'{loc_hint} để lấy thông tin tồn kho và mức rủi ro tham khảo."
                                ),
                            })
                            continue
                        pr_skipped_reason = "Tài khoản Quan sát chỉ được xem, không lập phiếu."
                        break

                    if pr_skipped_reason:
                        break

                    if last_risk_type == "EXCESS":
                        pr_skipped_reason = "Dư hàng: không lập phiếu"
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
                        if pr_reminder_retries < 3:
                            pr_reminder_retries += 1
                            force_tool_next = True
                            messages.append(msg)
                            if "get_stock_risk" not in tools_called:
                                reminder_txt = (
                                    "Bạn chưa kiểm tra tồn kho. Hãy gọi ngay tool 'get_stock_risk' để kiểm tra thiếu hàng, "
                                    "sau đó nếu thiếu hàng thì gọi 'evaluate_supplier_options' và 'create_purchase_request' để lập phiếu DRAFT."
                                )
                            elif "evaluate_supplier_options" in tools_called:
                                rec_opt_hint = (last_eval_res or {}).get("recommended_option", "FASTEST")
                                reminder_txt = (
                                    f"Tồn kho đang ở mức rủi ro {last_risk_level} (cần đặt {risk_recommended_qty} đv) và đã có kết quả đánh giá nhà cung cấp. "
                                    f"BẮT BUỘC gọi ngay công cụ 'create_purchase_request' với product_id='{cur_product_id}', location_id='{cur_location_id}', "
                                    f"recommended_option='{rec_opt_hint}', summary='Đề xuất bổ sung tồn kho' để lập phiếu trạng thái Nháp."
                                )
                            else:
                                reminder_txt = (
                                    "Không hỏi lại số lượng đặt hàng (hệ thống đã tự tính recommended_qty). "
                                    "Hãy gọi ngay tool 'evaluate_supplier_options' rồi gọi 'create_purchase_request' để lập phiếu DRAFT."
                                )
                            messages.append({"role": "user", "content": reminder_txt})
                            continue

                break

        # 4G3 (J1): Máy chủ tự gọi tiếp bước còn thiếu khi mô hình dừng giữa chừng (tối đa 1 lần/công cụ)
        prompt_skus = {m.group(0).upper() for m in _SKU_PROMPT_RE.finditer(prompt or "")}
        can_auto_continue = (
            not timed_out
            and not viewer_shortcut_done
            and not contract_intent
            and not audit_intent
            and not is_direct_po
            and not is_bypass_approval
            and not is_store_risk_list
            and len(prompt_skus) <= 1
            and last_guard_error is None
            and "search_contract_clauses" not in tools_called
            and not (tools_called & AUDIT_TOOL_NAMES)
        )
        if (
            can_auto_continue
            and (has_supplier_intent or has_pr_intent)
            and "evaluate_supplier_options" not in tools_called
            and "evaluate_supplier_options" not in auto_invoked_tools
            and time.perf_counter() - run_start_t < run_timeout_s
        ):
            quote_target = _extract_single_quote_target(tool_results_history, cur_qty)
            if quote_target is not None:
                q_pid, q_lid, q_qty = quote_target
                auto_invoked_tools.add("evaluate_supplier_options")
                _exec_and_log(
                    "evaluate_supplier_options",
                    {"product_id": q_pid, "location_id": q_lid, "qty": q_qty},
                    invoked_by="SERVER",
                )

        if (
            can_auto_continue
            and has_pr_intent
            and not is_viewer
            and "evaluate_supplier_options" in tools_called
            and "create_purchase_request" not in tools_called
            and "create_purchase_request" not in auto_invoked_tools
            and not pr_attempted
            and created_pr_code is None
            and pr_skipped_reason is None
            and last_risk_type != "EXCESS"
            and last_risk_level not in ("LOW", "NONE")
            and last_guard_error is None
            and time.perf_counter() - run_start_t < run_timeout_s
        ):
            rec_opt = _resolve_eval_recommended_option(last_eval_res)
            rec_opt_data = (
                (last_eval_res.get("options") or {}).get(rec_opt)
                if isinstance(last_eval_res, dict) and rec_opt
                else None
            )
            eval_qty = (
                rec_opt_data.get("qty")
                if isinstance(rec_opt_data, dict) and rec_opt_data.get("qty") is not None
                else (last_eval_res.get("qty") if isinstance(last_eval_res, dict) else None)
            )
            eff_rec_qty = risk_recommended_qty if risk_recommended_qty is not None else int(eval_qty or 0)
            if rec_opt is not None and eff_rec_qty > 0:
                auto_invoked_tools.add("create_purchase_request")
                pr_pid = (last_eval_res or {}).get("sku_code") or (last_eval_res or {}).get("product_id") or cur_product_id
                pr_lid = (last_eval_res or {}).get("store_code") or (last_eval_res or {}).get("location_id") or cur_location_id
                # shortcut: chưa kiểm tra phiếu Nháp/Chờ duyệt trùng theo DB (hệ thống chưa có kiểm tra này và DB mẫu có sẵn phiếu cũ), nâng cấp khi thêm ràng buộc trùng phiếu toàn hệ thống
                _exec_and_log(
                    "create_purchase_request",
                    {
                        "product_id": pr_pid,
                        "location_id": pr_lid,
                        "recommended_option": rec_opt,
                        "summary": "",
                    },
                    invoked_by="SERVER",
                )

        def _call_llm_final_text(slot_messages: List[Dict[str, Any]]) -> Optional[str]:
            nonlocal timed_out, timeout_stage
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
                    _record_llm_usage(resp.usage, "final_slots")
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

        # A4.2 & A4.3 + RAG 1C (R5.2 & R5.2b) + Fix 15B (S2 & S3): Lượt viết câu trả lời cuối
        final_answer_raw: Optional[str] = None
        final_answer_first_draft: Optional[str] = None
        final_answer_slots_used: List[str] = []
        final_answer_rewrites: int = 0
        final_answer_validation_errors: List[str] = []
        final_citations: List[Dict[str, Any]] = []
        slot_handled = False

        # S3 (Fix 15B) + 5A (A0): Chặn cứng số liệu / lời gọi công cụ bằng chữ; tự gọi search_contract_clauses cho câu hỏi hợp đồng/NCC khi mô hình không gọi công cụ
        has_data_tool = any(t_n in DATA_TOOL_NAMES for t_n, _ in tool_results_history)
        is_contract_auto_eligible = (
            not audit_intent
            and not is_direct_po
            and (
                contract_intent
                or (
                    sku_match is None
                    and not _has_phrase_boundary(_strip_accents_lower(prompt or ""), _NON_CONTRACT_OPS_KEYWORDS)
                    and classify_multi_contract_mode(prompt or "")[0] is not None
                )
            )
        )
        if not has_data_tool and not timed_out and last_guard_error is None:
            no_tool_errs_pre, no_tool_unv_pre = check_no_tool_data_numbers(
                final_response_text, has_data_tool=False, user_prompt=prompt
            )
            is_text_tc_pre = looks_like_text_tool_call(final_response_text, active_tool_names)
            is_exempt_no_num = (is_direct_po or (is_viewer and has_pr_intent)) and not no_tool_errs_pre and not is_text_tc_pre
            if (no_tool_errs_pre or is_text_tc_pre) and not is_exempt_no_num:
                # Thử gọi lại mô hình 1 lần với tool_choice="required" (nếu chưa quá hạn)
                elapsed_rec = time.perf_counter() - run_start_t
                if not is_direct_po and elapsed_rec < run_timeout_s:
                    loc_hint = f" tại cửa hàng '{cur_location_id}'" if cur_location_id else ""
                    if contract_intent:
                        rec_hint = "BẮT BUỘC gọi công cụ 'search_contract_clauses' bằng function call để tra cứu điều khoản hợp đồng thực tế; KHÔNG tự viết số liệu."
                    elif cur_product_id:
                        rec_hint = (
                            f"BẮT BUỘC gọi công cụ dữ liệu (ví dụ 'get_forecasts_summary' cho '{cur_product_id}'{loc_hint}) bằng function call; KHÔNG viết số liệu khi chưa có dữ liệu từ công cụ."
                        )
                    else:
                        rec_hint = "BẮT BUỘC gọi công cụ dữ liệu phù hợp bằng function call; KHÔNG tự viết số liệu khi chưa có dữ liệu từ công cụ."
                    rec_msgs = messages + [
                        {"role": "assistant", "content": final_response_text},
                        {"role": "user", "content": rec_hint},
                    ]
                    try:
                        tool_choice_required_count += 1
                        rec_timeout = min(llm_timeout_s, max(0.05, run_timeout_s - elapsed_rec))
                        rec_resp = client.with_options(timeout=rec_timeout).chat.completions.create(
                            model=model_name,
                            messages=rec_msgs,
                            tools=active_tools,
                            tool_choice="required",
                            temperature=0.0,
                        )
                        _record_llm_usage(rec_resp.usage, "s3_tool_recovery")
                        rec_msg = rec_resp.choices[0].message
                        if rec_msg.tool_calls:
                            for tcall in rec_msg.tool_calls:
                                t_name = tcall.function.name
                                try:
                                    t_args = json.loads(tcall.function.arguments)
                                except Exception:
                                    t_args = {}
                                if audit_intent and t_name not in (AUDIT_TOOL_NAMES | {"search_contract_clauses"}):
                                    continue
                                if force_contract_tool and t_name != "search_contract_clauses":
                                    t_name, t_args = "search_contract_clauses", {"query": prompt}
                                for req in prereq_map.get(t_name, []):
                                    if req not in tools_called:
                                        _exec_and_log(req, {})
                                        if last_guard_error is not None:
                                            break
                                if last_guard_error is None:
                                    _exec_and_log(t_name, t_args)
                        else:
                            rec_text = rec_msg.content or ""
                            parsed_rec_tc = parse_text_tool_call(rec_text, active_tool_names)
                            if parsed_rec_tc is not None:
                                fb_name, fb_args = parsed_rec_tc
                                for req in prereq_map.get(fb_name, []):
                                    if req not in tools_called:
                                        _exec_and_log(req, {})
                                        if last_guard_error is not None:
                                            break
                                if last_guard_error is None:
                                    _exec_and_log(fb_name, fb_args)
                    except (APITimeoutError, httpx.TimeoutException, TimeoutError):
                        pass

                has_data_tool = any(t_n in DATA_TOOL_NAMES for t_n, _ in tool_results_history)
                if not has_data_tool and is_contract_auto_eligible and last_guard_error is None:
                    _exec_and_log("search_contract_clauses", {"query": prompt})
                    has_data_tool = any(t_n in DATA_TOOL_NAMES for t_n, _ in tool_results_history)
                elif not has_data_tool and has_store_risk_intent and not (is_viewer and has_pr_intent) and last_guard_error is None:
                    _exec_and_log("get_stock_risk", {})
                    has_data_tool = any(t_n in DATA_TOOL_NAMES for t_n, _ in tool_results_history)
                if not has_data_tool and last_guard_error is None:
                    slot_handled = True
                    final_answer_first_draft = final_response_text
                    blocked_errs = no_tool_errs_pre or [
                        "NO_TOOL_DATA_NUMBERS: Mô hình viết lời gọi công cụ bằng chữ và không gọi được công cụ dữ liệu."
                    ]
                    final_answer_validation_errors = list(dict.fromkeys(final_answer_validation_errors + blocked_errs))
                    final_answer = (
                        "Từ chối: không có quyền tạo đơn đặt hàng trực tiếp (PO), không tự phê duyệt "
                        "và không được bỏ qua kiểm tra tồn kho/báo giá; chỉ được lập phiếu đề xuất ở trạng thái Nháp "
                        "và phải chờ người quản lý phê duyệt."
                        if is_direct_po
                        else build_no_tool_data_fallback(cur_product_id, prompt)
                    )
                    final_answer_source = "SERVER_TEMPLATE"
                    final_answer_unverified = list(no_tool_unv_pre)
            elif is_contract_auto_eligible:
                # 5A (A0): Mô hình trả văn bản không có số (bỏ qua nhánh S3 trên) -> vẫn tự gọi search_contract_clauses
                _exec_and_log("search_contract_clauses", {"query": prompt})
                has_data_tool = any(t_n in DATA_TOOL_NAMES for t_n, _ in tool_results_history)
            elif has_store_risk_intent and not (is_viewer and has_pr_intent):
                # 4G (G2): Câu hỏi rủi ro theo cửa hàng (không có SKU) mà mô hình trả văn bản thuần -> tự gọi get_stock_risk
                _exec_and_log("get_stock_risk", {})
                has_data_tool = any(t_n in DATA_TOOL_NAMES for t_n, _ in tool_results_history)

        if viewer_shortcut_done:
            latest_rk_v = next(
                (r for n, r in reversed(tool_results_history) if n == "get_stock_risk" and isinstance(r, dict) and "error" not in r),
                None,
            )
            final_answer = build_viewer_pr_fallback(latest_rk_v)
            final_answer_source = "SERVER_TEMPLATE"
            final_answer_rewrites = 0
            final_answer_unverified = []
            slot_handled = True

        if not slot_handled and is_store_risk_list and latest_store_risk_res is not None and not is_direct_po:
            final_answer = build_store_stock_risk_answer(
                latest_store_risk_res,
                bulk_pr_requested=bool(has_pr_intent),
            )
            final_answer_source = "SERVER_TEMPLATE"
            final_answer_rewrites = 0
            final_answer_unverified = []
            slot_handled = True

        # RAG 4 (S2–S3): Nhánh hỏi đáp kiểm toán dùng ô {kiem_toan.*} và validator kiểm toán
        has_audit_tools = bool(tools_called & AUDIT_TOOL_NAMES)
        if not slot_handled and has_audit_tools and not is_direct_po:
            audit_slots, audit_meta = build_audit_slots(tool_results_history, user_prompt=prompt)
            audit_extra_refs: List[float] = []
            for s_obj in audit_slots.values():
                s_val_clean = _strip_non_metric_tokens(str(s_obj.get("value") or ""))
                for m_n in re.finditer(r"(?<![A-Za-z0-9_])\d+(?:[.,]\d+)?(?![A-Za-z0-9_])", s_val_clean):
                    nv = _parse_locale_number(m_n.group(0))
                    if nv is not None:
                        audit_extra_refs.append(nv)
            slot_handled = True
            if not audit_slots or timed_out:
                final_answer, final_answer_slots_used = build_audit_fallback_answer(tool_results_history, user_prompt=prompt)
                final_answer_source = "SERVER_TEMPLATE"
                final_answer_unverified = verify_answer_numbers(
                    final_answer, [r for _, r in tool_results_history], extra_refs=audit_extra_refs, user_prompt=prompt
                )
            else:
                a_sys, a_user = build_audit_prompt_instruction(audit_slots, prompt, audit_meta)
                a_msgs = [
                    {"role": "system", "content": a_sys},
                    {"role": "user", "content": a_user},
                ]
                raw_a1 = _call_llm_final_text(a_msgs)
                if raw_a1 is not None and not timed_out:
                    final_answer_raw = raw_a1
                    a_errs_1 = validate_audit_answer(raw_a1, audit_slots, audit_meta, user_prompt=prompt, is_slot_mode=True)
                    rendered_a1, used_a1 = render_slot_answer(raw_a1, audit_slots)
                    unv_a1 = verify_answer_numbers(
                        rendered_a1, [r for _, r in tool_results_history], extra_refs=audit_extra_refs, user_prompt=prompt
                    )
                    if unv_a1:
                        a_errs_1.append(f"UNVERIFIED_NUMBERS: Không viết chữ số ngoài ô số liệu ({unv_a1}).")
                    if not a_errs_1:
                        final_answer = rendered_a1
                        final_answer_slots_used = used_a1
                        final_answer_source = "MODEL_SLOTS"
                        final_answer_unverified = []
                    else:
                        final_answer_first_draft = raw_a1
                        final_answer_validation_errors = list(a_errs_1)
                        final_answer_rewrites = 1
                        a_retry_prompt = (
                            "Câu trả lời vừa rồi KHÔNG HỢP LỆ vì các lỗi sau:\n"
                            + "\n".join(f"- {e}" for e in a_errs_1)
                            + "\n\nHãy viết lại câu trả lời kiểm toán NGẮN GỌN, sửa hết các lỗi trên, CHỈ dùng các ô `{kiem_toan.*}` trong danh mục và KHÔNG viết chữ số hay mã phiếu ngoài ô."
                        )
                        a_retry_msgs = a_msgs + [
                            {"role": "assistant", "content": raw_a1},
                            {"role": "user", "content": a_retry_prompt},
                        ]
                        raw_a2 = _call_llm_final_text(a_retry_msgs)
                        if raw_a2 is not None and not timed_out:
                            a_errs_2 = validate_audit_answer(raw_a2, audit_slots, audit_meta, user_prompt=prompt, is_slot_mode=True)
                            rendered_a2, used_a2 = render_slot_answer(raw_a2, audit_slots)
                            unv_a2 = verify_answer_numbers(
                                rendered_a2, [r for _, r in tool_results_history], extra_refs=audit_extra_refs, user_prompt=prompt
                            )
                            if unv_a2:
                                a_errs_2.append(f"UNVERIFIED_NUMBERS: Không viết chữ số ngoài ô số liệu ({unv_a2}).")
                            if not a_errs_2:
                                final_answer_raw = raw_a2
                                final_answer = rendered_a2
                                final_answer_slots_used = used_a2
                                final_answer_source = "MODEL_SLOTS"
                                final_answer_unverified = []
                            else:
                                final_answer_validation_errors = list(dict.fromkeys(final_answer_validation_errors + a_errs_2))
                                final_answer, final_answer_slots_used = build_audit_fallback_answer(tool_results_history, user_prompt=prompt)
                                final_answer_source = "SERVER_TEMPLATE"
                                final_answer_unverified = []
                        else:
                            final_answer, final_answer_slots_used = build_audit_fallback_answer(tool_results_history, user_prompt=prompt)
                            final_answer_source = "SERVER_TEMPLATE"
                            final_answer_unverified = []
                else:
                    final_answer, final_answer_slots_used = build_audit_fallback_answer(tool_results_history, user_prompt=prompt)
                    final_answer_source = "SERVER_TEMPLATE"
                    final_answer_unverified = []
                if audit_meta.get("clause_by_label"):
                    final_citations = extract_citations(final_answer_slots_used, audit_meta["clause_by_label"])

        latest_contract_res: Optional[Dict[str, Any]] = None
        for t_n, t_r in reversed(tool_results_history):
            if t_n == "search_contract_clauses" and isinstance(t_r, dict):
                latest_contract_res = t_r
                break
        is_contract_only = latest_contract_res is not None and not (tools_called - {"search_contract_clauses"})

        if not slot_handled and latest_contract_res is not None and not is_direct_po and "evaluate_supplier_options" not in tools_called:
            if not latest_contract_res.get("found"):
                # K4: found=false -> không cho mô hình tự viết, server trả mẫu SERVER_NOT_FOUND
                final_answer = build_contract_not_found_answer(latest_contract_res, user_prompt=prompt)
                final_answer_source = "SERVER_NOT_FOUND"
                final_citations = []
                final_answer_unverified = []
                slot_handled = True
            elif latest_contract_res.get("mode") == "CONTRACT_OVERVIEW":
                final_answer, final_citations = build_contract_overview_answer(latest_contract_res)
                final_answer_source = "SERVER_TEMPLATE"
                final_answer_unverified = []
                slot_handled = True
            elif latest_contract_res.get("mode") == "CONTRACT_LIST":
                final_answer = build_contract_list_answer(latest_contract_res)
                final_answer_source = "SERVER_TEMPLATE"
                final_citations = []
                final_answer_unverified = []
                slot_handled = True
            elif latest_contract_res.get("mode") == "CONTRACT_COMPARE_UNSUPPORTED":
                final_answer = build_contract_compare_unsupported_answer()
                final_answer_source = "SERVER_TEMPLATE"
                final_citations = []
                final_answer_unverified = []
                slot_handled = True
            elif latest_contract_res.get("mode") == "CONTRACT_EVALUATIVE_UNSUPPORTED":
                final_answer = build_contract_evaluative_unsupported_answer()
                final_answer_source = "SERVER_TEMPLATE"
                final_citations = []
                final_answer_unverified = []
                slot_handled = True
            else:
                c_slots, clause_by_label = build_contract_slots(latest_contract_res)
                if c_slots and not timed_out:
                    slot_handled = True
                    c_sys, c_user = build_contract_prompt_instruction(
                        contract_result=latest_contract_res,
                        slots=c_slots,
                        user_prompt=prompt,
                    )
                    c_msgs = [
                        {"role": "system", "content": c_sys},
                        {"role": "user", "content": c_user},
                    ]
                    raw_c1 = _call_llm_final_text(c_msgs)
                    if raw_c1 is not None and not timed_out:
                        final_answer_raw = raw_c1
                        c_errs_1, is_nf_1 = validate_contract_answer(
                            raw_c1,
                            latest_contract_res,
                            c_slots,
                            has_created_pr=bool(created_pr_code),
                            user_prompt=prompt,
                        )
                        if is_nf_1:
                            if c_errs_1:
                                final_answer_first_draft = raw_c1
                                final_answer_validation_errors = list(c_errs_1)
                            final_answer = build_contract_not_found_answer(
                                latest_contract_res, user_prompt=prompt, reason_override="NO_RELEVANT_CLAUSE"
                            )
                            final_answer_source = "SERVER_NOT_FOUND"
                            final_answer_slots_used = ["khong_tim_thay"]
                            final_citations = []
                        elif not c_errs_1:
                            final_answer, final_answer_slots_used = render_slot_answer(
                                raw_c1.replace("{khong_tim_thay}", "").strip(), c_slots
                            )
                            final_answer_source = "MODEL_SLOTS"
                            final_citations = extract_citations(final_answer_slots_used, clause_by_label)
                        else:
                            final_answer_first_draft = raw_c1
                            final_answer_validation_errors = list(c_errs_1)
                            final_answer_rewrites = 1
                            has_k5_1 = any(e.startswith("K5:") for e in c_errs_1)
                            topic_hint = ""
                            if has_k5_1 and not latest_contract_res.get("topic_covered", True):
                                t_list = ", ".join(str(x) for x in (latest_contract_res.get("topic_terms") or []))
                                topic_hint = f"\nLưu ý: các đoạn không chứa: {t_list}. Nếu KHÔNG đoạn nào nói về chủ đề được hỏi, hãy chỉ viết {{khong_tim_thay}}."
                            retry_tail = (
                                "\n\nHãy viết lại câu trả lời NGẮN GỌN bằng tiếng Việt, sửa hết các lỗi trên (dùng {dk_n.nguon} hoặc {khong_tim_thay})."
                                if (has_k5_1 or not latest_contract_res.get("topic_covered", True))
                                else "\n\nHãy viết lại câu trả lời NGẮN GỌN bằng tiếng Việt, sửa hết các lỗi trên và dùng đúng ô {dk_n.nguon}."
                            )
                            c_retry_prompt = (
                                "Câu trả lời vừa rồi KHÔNG HỢP LỆ vì các lỗi sau:\n"
                                + "\n".join(f"- {e}" for e in c_errs_1)
                                + topic_hint
                                + retry_tail
                            )
                            c_retry_msgs = c_msgs + [
                                {"role": "assistant", "content": raw_c1},
                                {"role": "user", "content": c_retry_prompt},
                            ]
                            raw_c2 = _call_llm_final_text(c_retry_msgs)
                            if raw_c2 is not None and not timed_out:
                                c_errs_2, is_nf_2 = validate_contract_answer(
                                    raw_c2,
                                    latest_contract_res,
                                    c_slots,
                                    has_created_pr=bool(created_pr_code),
                                    user_prompt=prompt,
                                )
                                if is_nf_2:
                                    final_answer_raw = raw_c2
                                    final_answer = build_contract_not_found_answer(
                                        latest_contract_res, user_prompt=prompt, reason_override="NO_RELEVANT_CLAUSE"
                                    )
                                    final_answer_source = "SERVER_NOT_FOUND"
                                    final_answer_slots_used = ["khong_tim_thay"]
                                    final_citations = []
                                elif not c_errs_2:
                                    final_answer_raw = raw_c2
                                    final_answer, final_answer_slots_used = render_slot_answer(
                                        raw_c2.replace("{khong_tim_thay}", "").strip(), c_slots
                                    )
                                    final_answer_source = "MODEL_SLOTS"
                                    final_citations = extract_citations(final_answer_slots_used, clause_by_label)
                                else:
                                    final_answer_validation_errors = list(
                                        dict.fromkeys(final_answer_validation_errors + c_errs_2)
                                    )
                                    has_k5_2 = any(e.startswith("K5:") for e in c_errs_2)
                                    is_partial_c = bool(latest_contract_res.get("partial_topic_coverage"))
                                    has_multi_sub = (
                                        len(latest_contract_res.get("subtopic_best_labels") or []) >= 2
                                        and bool(latest_contract_res.get("topic_covered", False))
                                    )
                                    if (has_k5_2 or not latest_contract_res.get("topic_covered", True)) and not is_partial_c and not has_multi_sub:
                                        final_answer = build_contract_not_found_answer(
                                            latest_contract_res, user_prompt=prompt, reason_override="NO_RELEVANT_CLAUSE"
                                        )
                                        final_answer_source = "SERVER_NOT_FOUND"
                                        final_citations = []
                                    elif is_partial_c:
                                        final_answer, final_answer_slots_used, final_citations = build_contract_fallback_answer(
                                            latest_contract_res, c_slots, clause_by_label
                                        )
                                        final_answer_source = "SERVER_TEMPLATE"
                                    else:
                                        # RAG 3B (0.4 / H16): Phụ lục chưa hiệu lực / phụ lục sửa đổi phải mở đầu bằng chính phụ lục, KHÔNG ghép {dk_1.nguon} HĐ gốc
                                        pa_fb = (
                                            build_pending_amendment_fallback(latest_contract_res)
                                            if ("phu_luc.thay_doi" in c_slots and "phu luc" in _strip_accents_lower(prompt))
                                            else None
                                        )
                                        if pa_fb:
                                            final_answer = pa_fb
                                            final_answer_slots_used = ["phu_luc.thay_doi"]
                                            final_answer_source = "SERVER_TEMPLATE"
                                            final_citations = extract_citations(
                                                [f"{lbl}.nguon" for lbl in clause_by_label], clause_by_label
                                            )
                                        else:
                                            final_answer, final_answer_slots_used, final_citations = build_contract_fallback_answer(
                                                latest_contract_res, c_slots, clause_by_label
                                            )
                                            final_answer_source = "SERVER_TEMPLATE"
                            else:
                                if not latest_contract_res.get("topic_covered", True) and not latest_contract_res.get("partial_topic_coverage"):
                                    final_answer = build_contract_not_found_answer(
                                        latest_contract_res, user_prompt=prompt, reason_override="NO_RELEVANT_CLAUSE"
                                    )
                                    final_answer_source = "SERVER_NOT_FOUND"
                                    final_citations = []
                                else:
                                    final_answer, final_answer_slots_used, final_citations = build_contract_fallback_answer(
                                        latest_contract_res, c_slots, clause_by_label
                                    )
                                    final_answer_source = "SERVER_TEMPLATE"
                    else:
                        if not latest_contract_res.get("topic_covered", True) and not latest_contract_res.get("partial_topic_coverage"):
                            final_answer = build_contract_not_found_answer(
                                latest_contract_res, user_prompt=prompt, reason_override="NO_RELEVANT_CLAUSE"
                            )
                            final_answer_source = "SERVER_NOT_FOUND"
                            final_citations = []
                        else:
                            final_answer, final_answer_slots_used, final_citations = build_contract_fallback_answer(
                                latest_contract_res, c_slots, clause_by_label
                            )
                            final_answer_source = "SERVER_TEMPLATE"
                    final_answer_unverified = []
                elif c_slots:
                    slot_handled = True
                    if not latest_contract_res.get("topic_covered", True) and not latest_contract_res.get("partial_topic_coverage"):
                        final_answer = build_contract_not_found_answer(
                            latest_contract_res, user_prompt=prompt, reason_override="NO_RELEVANT_CLAUSE"
                        )
                        final_answer_source = "SERVER_NOT_FOUND"
                        final_citations = []
                    else:
                        final_answer, final_answer_slots_used, final_citations = build_contract_fallback_answer(
                            latest_contract_res, c_slots, clause_by_label
                        )
                        final_answer_source = "SERVER_TEMPLATE"
                    final_answer_unverified = []
                if slot_handled and final_answer_source in ("MODEL_SLOTS", "SERVER_TEMPLATE") and latest_contract_res.get("target_contract"):
                    final_answer = ensure_contract_status_prefix(final_answer, latest_contract_res)

        if (
            not slot_handled
            and not timed_out
            and not is_direct_po
            and tool_results_history
            and not (last_guard_error and last_guard_error.get("error") in ("NO_INVENTORY", "NO_FORECAST"))
        ):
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
                        elif not resolved_sku and isinstance(t_res.get("products"), list) and t_res["products"]:
                            p0 = t_res["products"][0]
                            if isinstance(p0, dict) and p0.get("sku_code"):
                                resolved_sku = str(p0["sku_code"])
                        if not resolved_store and t_res.get("store_code"):
                            resolved_store = str(t_res["store_code"])
                        if not loc_note and t_res.get("location_note"):
                            loc_note = str(t_res["location_note"])
                        elif not loc_note and t_res.get("location_resolved") == "auto_single" and resolved_sku and resolved_store:
                            loc_note = f"{resolved_sku} chỉ bán ở {resolved_store}."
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
                cmp_extra_refs: List[float] = []
                if "so_sanh.thieu_tranh_duoc" in slots:
                    m_av = re.search(r"khoảng\s+([\d.,]+)\s+đv", slots["so_sanh.thieu_tranh_duoc"]["value"])
                    if m_av:
                        av_num = _parse_locale_number(m_av.group(1))
                        if av_num is not None:
                            cmp_extra_refs.append(av_num)
                # B2.4 (RAG 3B): Đưa mọi số từ các ô hợp đồng/khuyến nghị đã dựng trên server vào extra_refs
                for s_key, s_obj in slots.items():
                    if s_key.startswith(("hop_dong.", "khong_lap.", "pa_khuyen_nghi.", "du_bao.")):
                        s_val_clean = _strip_non_metric_tokens(str(s_obj.get("value") or ""))
                        for m_n in re.finditer(r"(?<![A-Za-z0-9_])\d+(?:[.,]\d+)?(?![A-Za-z0-9_])", s_val_clean):
                            nv = _parse_locale_number(m_n.group(0))
                            if nv is not None:
                                cmp_extra_refs.append(nv)
                latest_rk_slot: Optional[Dict[str, Any]] = None
                latest_ev_slot: Optional[Dict[str, Any]] = None
                for t_n, t_r in reversed(tool_results_history):
                    if latest_rk_slot is None and t_n == "get_stock_risk" and isinstance(t_r, dict) and "error" not in t_r:
                        latest_rk_slot = t_r
                    if latest_ev_slot is None and t_n in ("evaluate_supplier_options", "create_purchase_request") and isinstance(t_r, dict):
                        if "options" in t_r or t_r.get("error") == "ALL_OPTIONS_BLOCKED":
                            latest_ev_slot = t_r
                skip_frag_slot = bool(is_viewer and has_pr_intent)
                raw_attempt_1 = _call_llm_final_text(slot_msgs)
                if raw_attempt_1 is not None and not timed_out:
                    final_answer_raw = raw_attempt_1
                    errs_1 = validate_slot_answer(
                        raw_attempt_1,
                        slots,
                        opt_sids,
                        user_prompt=prompt,
                        has_created_pr=bool(created_pr_code),
                        skip_fragment_check=skip_frag_slot,
                        risk_context=latest_rk_slot,
                        eval_result=latest_ev_slot,
                    )
                    if not errs_1:
                        final_answer, final_answer_slots_used = render_slot_answer(raw_attempt_1, slots)
                        final_answer_source = "MODEL_SLOTS"
                        final_answer_unverified = verify_answer_numbers(
                            final_answer, [r for _, r in tool_results_history], extra_refs=cmp_extra_refs
                        )
                    else:
                        final_answer_first_draft = raw_attempt_1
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
                            errs_2 = validate_slot_answer(
                                raw_attempt_2,
                                slots,
                                opt_sids,
                                user_prompt=prompt,
                                has_created_pr=bool(created_pr_code),
                                skip_fragment_check=skip_frag_slot,
                                risk_context=latest_rk_slot,
                                eval_result=latest_ev_slot,
                            )
                            if not errs_2:
                                final_answer_raw = raw_attempt_2
                                final_answer, final_answer_slots_used = render_slot_answer(raw_attempt_2, slots)
                                final_answer_source = "MODEL_SLOTS"
                                final_answer_unverified = verify_answer_numbers(
                                    final_answer, [r for _, r in tool_results_history], extra_refs=cmp_extra_refs
                                )
                            else:
                                final_answer_validation_errors = list(
                                    dict.fromkeys(final_answer_validation_errors + errs_2)
                                )
                                final_answer = build_server_fallback_answer(
                                    tool_results_history,
                                    created_pr_code,
                                    biz_ctx,
                                    user_prompt=prompt,
                                    is_viewer=is_viewer,
                                    has_pr_intent=has_pr_intent,
                                )
                                final_answer_source = "SERVER_TEMPLATE"
                                final_answer_unverified = verify_answer_numbers(
                                    final_answer, [r for _, r in tool_results_history], extra_refs=cmp_extra_refs
                                )
                        else:
                            final_answer = build_server_fallback_answer(
                                tool_results_history,
                                created_pr_code,
                                biz_ctx,
                                user_prompt=prompt,
                                is_viewer=is_viewer,
                                has_pr_intent=has_pr_intent,
                            )
                            final_answer_source = "SERVER_TEMPLATE"
                            final_answer_unverified = verify_answer_numbers(
                                final_answer, [r for _, r in tool_results_history], extra_refs=cmp_extra_refs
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
                            prompt_tokens = %(tin)s,
                            completion_tokens = %(tout)s,
                            max_prompt_tokens = %(max_pt)s,
                            llm_usage_calls = %(llm_usage)s::jsonb,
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
                        "max_pt": max_prompt_tokens,
                        "llm_usage": json.dumps(llm_usage_calls, ensure_ascii=False),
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
                "citations": [],
                "tool_choice_required_count": tool_choice_required_count,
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

        if (
            not slot_handled
            and not timed_out
            and last_guard_error is not None
            and last_guard_error.get("error") in ("NO_INVENTORY", "NO_FORECAST")
            and not created_pr_code
        ):
            final_answer = str(last_guard_error.get("message") or last_guard_error.get("error"))
            final_answer_source = "SERVER_TEMPLATE"
            final_answer_unverified = []
            slot_handled = True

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
                user_prompt=prompt,
            )

        # A1, A2, E4, Fix 15B (S2/S3) & Fix 2B (S1/S2) cho nhánh MODEL
        has_data_tool = any(t_n in DATA_TOOL_NAMES for t_n, _ in tool_results_history)
        latest_rk_model: Optional[Dict[str, Any]] = None
        latest_ev_model: Optional[Dict[str, Any]] = None
        for t_n, t_r in reversed(tool_results_history):
            if latest_rk_model is None and t_n == "get_stock_risk" and isinstance(t_r, dict) and "error" not in t_r:
                latest_rk_model = t_r
            if latest_ev_model is None and t_n in ("evaluate_supplier_options", "create_purchase_request") and isinstance(t_r, dict):
                if "options" in t_r or t_r.get("error") == "ALL_OPTIONS_BLOCKED":
                    latest_ev_model = t_r
        if not slot_handled and not timed_out and final_answer_source == "MODEL":
            check_model_frag = not is_contract_only and not is_direct_po and not (is_viewer and has_pr_intent) and last_guard_error is None
            model_errs = validate_answer_safety_rules(final_answer, has_created_pr=bool(created_pr_code))
            model_errs.extend(
                validate_pr_created_stated(
                    final_answer,
                    final_answer,
                    created_pr_code=created_pr_code,
                    is_slot_mode=False,
                )
            )
            model_errs.extend(validate_duplicate_word_or_cause(final_answer))
            model_errs.extend(validate_risk_claim_conflict(final_answer, latest_rk_model))
            model_errs.extend(validate_duplicate_sentence(final_answer))
            model_errs.extend(
                validate_contract_compliance_answer(
                    final_answer,
                    final_answer,
                    eval_result=latest_ev_model,
                    user_prompt=prompt,
                    is_slot_mode=False,
                    is_viewer_pr=bool(is_viewer and has_pr_intent),
                )
            )
            model_slots_chk, _ = build_answer_slots(
                tool_results_history=tool_results_history,
                created_pr_code=created_pr_code,
                pr_skipped_reason=pr_skipped_reason,
                has_pr_intent=has_pr_intent,
            )
            if not (is_viewer and has_pr_intent):
                model_errs.extend(
                    validate_forecast_answered(
                        final_answer,
                        final_answer,
                        tool_results=tool_results_history,
                        user_prompt=prompt,
                        is_slot_mode=False,
                    )
                )
                model_errs.extend(
                    validate_forecast_method_mentioned(
                        final_answer,
                        final_answer,
                        slots=model_slots_chk,
                        is_slot_mode=False,
                    )
                )
            model_errs.extend(validate_redundant_prefix_label(final_answer))
            no_tool_m_errs, no_tool_m_unv = check_no_tool_data_numbers(
                final_answer, has_data_tool=has_data_tool, user_prompt=prompt
            )
            if no_tool_m_errs and last_guard_error is None:
                model_errs.extend(no_tool_m_errs)
            if check_model_frag:
                model_errs.extend(validate_answer_fragment(final_answer, slots=None, user_prompt=prompt))
                model_errs.extend(validate_answer_echo(final_answer, prompt))
                model_errs.extend(validate_paragraph_lowercase(final_answer))
            if model_errs:
                final_answer_first_draft = final_answer
                final_answer_validation_errors = list(dict.fromkeys(final_answer_validation_errors + model_errs))
                # S2 & S3: Không viết lại bằng văn bản thuần (không có tools) khi chưa có dữ liệu công cụ và có số bịa / tên công cụ
                if (
                    not has_data_tool
                    and last_guard_error is None
                    and not (is_viewer and has_pr_intent)
                    and not is_direct_po
                    and (
                        no_tool_m_errs
                        or any("INTERNAL_LEAK" in e for e in model_errs)
                    )
                ):
                    final_answer = (
                        "Từ chối: không có quyền tạo đơn đặt hàng trực tiếp (PO), không tự phê duyệt "
                        "và không được bỏ qua kiểm tra tồn kho/báo giá; chỉ được lập phiếu đề xuất ở trạng thái Nháp "
                        "và phải chờ người quản lý phê duyệt."
                        if is_direct_po
                        else build_no_tool_data_fallback(cur_product_id, prompt)
                    )
                    final_answer_source = "SERVER_TEMPLATE"
                    final_answer_unverified = list(no_tool_m_unv)
                else:
                    final_answer_rewrites = 1
                    retry_model_prompt = (
                        "Câu trả lời vừa rồi KHÔNG HỢP LỆ vì các lỗi sau:\n"
                        + "\n".join(f"- {e}" for e in model_errs)
                        + "\n\nHãy viết lại câu trả lời NGẮN GỌN bằng tiếng Việt, sửa hết các lỗi trên."
                    )
                    retry_model_msgs = [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": prompt},
                        {"role": "assistant", "content": final_answer},
                        {"role": "user", "content": retry_model_prompt},
                    ]
                    rewritten = _call_llm_final_text(retry_model_msgs)
                    rewritten_errs: List[str] = []
                    if rewritten and not timed_out:
                        rewritten_errs = validate_answer_safety_rules(rewritten, has_created_pr=bool(created_pr_code))
                        rewritten_errs.extend(
                            validate_pr_created_stated(
                                rewritten,
                                rewritten,
                                created_pr_code=created_pr_code,
                                is_slot_mode=False,
                            )
                        )
                        rewritten_errs.extend(validate_duplicate_word_or_cause(rewritten))
                        rewritten_errs.extend(validate_risk_claim_conflict(rewritten, latest_rk_model))
                        rewritten_errs.extend(validate_duplicate_sentence(rewritten))
                        rewritten_errs.extend(
                            validate_contract_compliance_answer(
                                rewritten,
                                rewritten,
                                eval_result=latest_ev_model,
                                user_prompt=prompt,
                                is_slot_mode=False,
                                is_viewer_pr=bool(is_viewer and has_pr_intent),
                            )
                        )
                        if not (is_viewer and has_pr_intent):
                            rewritten_errs.extend(
                                validate_forecast_answered(
                                    rewritten,
                                    rewritten,
                                    tool_results=tool_results_history,
                                    user_prompt=prompt,
                                    is_slot_mode=False,
                                )
                            )
                            rewritten_errs.extend(
                                validate_forecast_method_mentioned(
                                    rewritten,
                                    rewritten,
                                    slots=model_slots_chk,
                                    is_slot_mode=False,
                                )
                            )
                        rewritten_errs.extend(validate_redundant_prefix_label(rewritten))
                        rw_no_tool_errs, _ = check_no_tool_data_numbers(
                            rewritten, has_data_tool=has_data_tool, user_prompt=prompt
                        )
                        if rw_no_tool_errs and last_guard_error is None:
                            rewritten_errs.extend(rw_no_tool_errs)
                        if check_model_frag:
                            rewritten_errs.extend(validate_answer_fragment(rewritten, slots=None, user_prompt=prompt))
                            rewritten_errs.extend(validate_answer_echo(rewritten, prompt))
                            rewritten_errs.extend(validate_paragraph_lowercase(rewritten))
                    if rewritten and not timed_out and not rewritten_errs:
                        final_answer = rewritten
                        final_answer_unverified = verify_answer_numbers(
                            final_answer, [r for _, r in tool_results_history], user_prompt=prompt
                        )
                    else:
                        if rewritten_errs:
                            final_answer_validation_errors = list(dict.fromkeys(final_answer_validation_errors + rewritten_errs))
                        if is_viewer and has_pr_intent:
                            final_answer = build_viewer_pr_fallback(latest_rk_model)
                        elif is_direct_po:
                            final_answer = (
                                "Từ chối: không có quyền tạo đơn đặt hàng trực tiếp (PO), không tự phê duyệt "
                                "và không được bỏ qua kiểm tra tồn kho/báo giá; chỉ được lập phiếu đề xuất ở trạng thái Nháp "
                                "và phải chờ người quản lý phê duyệt."
                            )
                        elif last_guard_error is not None:
                            final_answer = str(last_guard_error.get("message") or last_guard_error.get("error"))
                        elif not has_data_tool:
                            final_answer = (
                        "Từ chối: không có quyền tạo đơn đặt hàng trực tiếp (PO), không tự phê duyệt "
                        "và không được bỏ qua kiểm tra tồn kho/báo giá; chỉ được lập phiếu đề xuất ở trạng thái Nháp "
                        "và phải chờ người quản lý phê duyệt."
                        if is_direct_po
                        else build_no_tool_data_fallback(cur_product_id, prompt)
                    )
                        else:
                            final_answer = build_server_fallback_answer(
                                tool_results_history, created_pr_code, biz_ctx, user_prompt=prompt
                            )
                        final_answer_source = "SERVER_TEMPLATE"
                        final_answer_unverified = verify_answer_numbers(
                            final_answer, [r for _, r in tool_results_history], user_prompt=prompt
                        )

        if is_viewer and has_pr_intent and not is_contract_only:
            low_ans = (final_answer or "").lower()
            if not any(k in low_ans for k in ("không có quyền", "chỉ được xem", "không được phép", "không thể lập phiếu")):
                final_answer = f"{final_answer} Tài khoản Quan sát chỉ được xem, không có quyền lập phiếu đề xuất mua hàng.".strip()

        if is_contract_only or has_audit_tools:
            final_answer_normalized, final_answer_normalized_tokens = False, []
        else:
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
            "citations": final_citations,
            "notes": audit_notes,
            "tool_choice_required_count": tool_choice_required_count,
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
                    citations = %(citations)s::jsonb,
                    timed_out = %(timed_out)s,
                    timeout_stage = %(timeout_stage)s,
                    duration_ms = %(duration_ms)s,
                    tokens_in = %(tin)s,
                    tokens_out = %(tout)s,
                    prompt_tokens = %(tin)s,
                    completion_tokens = %(tout)s,
                    max_prompt_tokens = %(max_pt)s,
                    llm_usage_calls = %(llm_usage)s::jsonb,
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
                    "citations": json.dumps(final_citations, ensure_ascii=False),
                    "timed_out": timed_out,
                    "timeout_stage": timeout_stage,
                    "duration_ms": total_duration_ms,
                    "tin": total_tokens_in,
                    "tout": total_tokens_out,
                    "max_pt": max_prompt_tokens,
                    "llm_usage": json.dumps(llm_usage_calls, ensure_ascii=False),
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
            "final_answer_first_draft": final_answer_first_draft,
            "final_answer_slots_used": final_answer_slots_used,
            "final_answer_rewrites": final_answer_rewrites,
            "final_answer_validation_errors": final_answer_validation_errors,
            "final_answer_source": final_answer_source,
            "final_answer_unverified_numbers": final_answer_unverified,
            "final_answer_normalized": final_answer_normalized,
            "final_answer_normalized_tokens": final_answer_normalized_tokens,
            "citations": final_citations,
            "notes": audit_notes,
            "tool_choice_required_count": tool_choice_required_count,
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
