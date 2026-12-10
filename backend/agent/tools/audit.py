"""Công cụ đọc kiểm toán phiếu đề xuất và đối chiếu hợp đồng cho Agent (RAG 4 S1). Chỉ đọc, không ghi DB."""
from __future__ import annotations

import datetime as dt
import json
import re
import unicodedata
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from backend.core.business_date import resolve_business_date
from backend.core.contract_compliance import get_supplier_compliance_summary
from backend.core.database import execute_sql, get_db

_STATUS_VI: Dict[str, str] = {
    "DRAFT": "Nháp",
    "PENDING_APPROVAL": "Chờ duyệt",
    "APPROVED": "Đã duyệt",
    "REJECTED": "Bị từ chối",
    "REVISION_REQUESTED": "Yêu cầu sửa",
    "CANCELLED": "Đã hủy",
}

_ACTION_VI: Dict[str, str] = {
    "SUBMIT": "Nộp duyệt",
    "APPROVE": "Phê duyệt",
    "REJECT": "Từ chối",
    "REQUEST_CHANGES": "Yêu cầu sửa",
    "EDIT_LINE": "Sửa dòng",
    "CANCEL": "Hủy phiếu",
}

_STATUS_ALIASES: Dict[str, str] = {
    "draft": "DRAFT",
    "nhap": "DRAFT",
    "pending": "PENDING_APPROVAL",
    "pending_approval": "PENDING_APPROVAL",
    "cho duyet": "PENDING_APPROVAL",
    "approved": "APPROVED",
    "da duyet": "APPROVED",
    "phe duyet": "APPROVED",
    "duyet": "APPROVED",
    "rejected": "REJECTED",
    "tu choi": "REJECTED",
    "bi tu choi": "REJECTED",
    "revision_requested": "REVISION_REQUESTED",
    "yeu cau sua": "REVISION_REQUESTED",
    "cancelled": "CANCELLED",
    "canceled": "CANCELLED",
    "da huy": "CANCELLED",
    "huy": "CANCELLED",
}

_VALID_STATUSES = frozenset(_STATUS_VI.keys())
_VALID_COMPLIANCE = frozenset({"OK", "WARN", "BLOCKED"})
_VALID_CHECK_CODES = frozenset({
    "ON_TIME_BELOW_COMMITMENT",
    "MOQ_MISMATCH",
    "LEAD_TIME_MISMATCH",
    "PRICE_ABOVE_CEILING",
    "NO_ACTIVE_CONTRACT",
    "SKU_NOT_IN_PRICE_TABLE",
    "TERMS_UNCONFIRMED",
    "DISCOUNT_TIER_APPLIED",
})


def _norm_vi(text: str) -> str:
    s = (text or "").replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", s)
    return re.sub(r"\s+", " ", "".join(c for c in nfd if unicodedata.category(c) != "Mn")).strip().lower()


def _parse_json(val: Any, default: Any) -> Any:
    if isinstance(val, (list, dict)):
        return val
    if isinstance(val, str) and val.strip():
        try:
            return json.loads(val)
        except Exception:
            return default
    return default


def _iso_str(val: Any) -> Optional[str]:
    if val is None:
        return None
    if hasattr(val, "isoformat"):
        return val.isoformat()
    return str(val)


def _normalize_statuses(raw: Optional[Union[Sequence[str], str]]) -> Optional[List[str]]:
    if raw is None:
        return None
    items = [raw] if isinstance(raw, str) else list(raw)
    out: List[str] = []
    for item in items:
        s = str(item or "").strip()
        if not s:
            continue
        up = s.upper()
        if up in _VALID_STATUSES:
            val = up
        else:
            val = _STATUS_ALIASES.get(_norm_vi(s))
        if val and val not in out:
            out.append(val)
    return out or None


def _normalize_date(raw: Optional[str]) -> Optional[str]:
    if not raw or not str(raw).strip():
        return None
    s = str(raw).strip()
    m_iso = re.match(r"^(\d{4}-\d{2}-\d{2})", s)
    if m_iso:
        try:
            return dt.date.fromisoformat(m_iso.group(1)).isoformat()
        except ValueError:
            return None
    m_vn = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", s)
    if m_vn:
        try:
            return dt.date(int(m_vn.group(3)), int(m_vn.group(2)), int(m_vn.group(1))).isoformat()
        except ValueError:
            return None
    return None


def _resolve_suppliers(supplier: Union[int, str]) -> List[Dict[str, Any]]:
    """Tra cứu nhà cung cấp theo id, mã code hoặc tên (không phân biệt hoa thường/dấu)."""
    if isinstance(supplier, int) and not isinstance(supplier, bool):
        return execute_sql("SELECT id, code, name, category FROM suppliers WHERE id = %(id)s", {"id": supplier})
    raw = str(supplier or "").strip()
    if not raw:
        return []
    if raw.isdigit():
        return execute_sql("SELECT id, code, name, category FROM suppliers WHERE id = %(id)s", {"id": int(raw)})

    rows = execute_sql("SELECT id, code, name, category FROM suppliers ORDER BY id ASC", {})
    raw_up = raw.upper()
    raw_norm = _norm_vi(raw)

    # 1. Khớp chính xác code hoặc tên chuẩn hóa
    exact = [r for r in rows if str(r["code"]).upper() == raw_up or _norm_vi(str(r["name"])) == raw_norm]
    if exact:
        return exact

    # 2. Khớp chuỗi con (vd "NCC giao chậm (FOODS)", "giao chậm FOODS", "SUP_FOOD_CHEAP")
    substr = [
        r for r in rows
        if raw_norm in _norm_vi(str(r["name"])) or raw_up in str(r["code"]).upper()
    ]
    if substr:
        return substr

    # 3. Khớp mọi từ khóa chính (vd "giao cham foods" khớp "NCC giao chậm (FOODS)")
    tokens = [t for t in re.findall(r"[a-z0-9]+", raw_norm) if t not in ("ncc", "nha", "cung", "cap")]
    if tokens:
        tok_matches = [
            r for r in rows
            if all(t in _norm_vi(f"{r['name']} {r['code']} {r['category']}") for t in tokens)
        ]
        if tok_matches:
            return tok_matches
    return []


_PR_BASE_CTE = """
WITH pr_base AS (
    SELECT
        pr.id,
        pr.code,
        pr.status,
        pr.total_value,
        pr.currency,
        pr.business_date,
        pr.settings_version,
        pr.created_at,
        pr.submitted_at,
        pr.decided_at,
        du.full_name AS decided_by_name,
        p.sku_code,
        l.code AS store_code,
        (sel_opt.id IS NOT NULL OR EXISTS (
            SELECT 1 FROM purchase_request_options o0 WHERE o0.purchase_request_id = pr.id
        )) AS has_snapshot,
        CASE
            WHEN LEFT(pr.code, 7) = 'PR-SIM-' AND EXISTS (
                SELECT 1 FROM request_decisions d
                WHERE d.request_id = pr.id AND d.snapshot->>'source' = 'SIMULATED_POLICY'
            ) THEN 'SIMULATED_HISTORY'
            WHEN sel_opt.id IS NOT NULL
              OR EXISTS (SELECT 1 FROM purchase_request_options o0 WHERE o0.purchase_request_id = pr.id)
              OR pr.created_by_run_id IS NOT NULL
              OR pr.recommendation_basis IS NOT NULL
              OR pr.order_plan IS NOT NULL
            THEN 'AGENT'
            ELSE 'OTHER'
        END AS origin,
        COALESCE(sel_opt.supplier_id, sel_line.supplier_id) AS selected_supplier_id,
        sel_sup.code AS selected_supplier_code,
        sel_sup.name AS selected_supplier_name,
        COALESCE(rec_opt.supplier_id, rec_line.supplier_id) AS recommended_supplier_id,
        rec_sup.code AS recommended_supplier_code,
        rec_sup.name AS recommended_supplier_name,
        (
            last_chg.id IS NOT NULL
            OR (sel_opt.id IS NOT NULL AND rec_opt.id IS NOT NULL AND sel_opt.id <> rec_opt.id)
        ) AS option_changed,
        last_chg.reason AS change_reason,
        last_chg.changed_by_name,
        last_chg.changed_at,
        sel_opt.compliance_status AS selected_compliance,
        COALESCE(sel_opt.compliance_checks, '[]'::jsonb) AS compliance_checks
    FROM purchase_requests pr
    LEFT JOIN users du ON du.id = pr.decided_by
    LEFT JOIN LATERAL (
        SELECT o.id, o.supplier_id, o.compliance_status, o.compliance_checks
        FROM purchase_request_options o
        WHERE o.purchase_request_id = pr.id AND o.is_selected = TRUE
        ORDER BY o.id ASC
        LIMIT 1
    ) sel_opt ON TRUE
    LEFT JOIN LATERAL (
        SELECT o.id, o.supplier_id
        FROM purchase_request_options o
        WHERE o.purchase_request_id = pr.id AND o.is_recommended = TRUE
        ORDER BY o.id ASC
        LIMIT 1
    ) rec_opt ON TRUE
    LEFT JOIN LATERAL (
        SELECT prl.product_id, prl.location_id, prl.supplier_id
        FROM purchase_request_lines prl
        WHERE prl.request_id = pr.id
        ORDER BY prl.is_selected DESC, prl.is_recommended DESC, prl.id ASC
        LIMIT 1
    ) sel_line ON TRUE
    LEFT JOIN LATERAL (
        SELECT prl.supplier_id
        FROM purchase_request_lines prl
        WHERE prl.request_id = pr.id
        ORDER BY prl.is_recommended DESC, prl.id ASC
        LIMIT 1
    ) rec_line ON TRUE
    LEFT JOIN LATERAL (
        SELECT c.id, c.reason, c.changed_at, u.full_name AS changed_by_name
        FROM purchase_request_option_changes c
        LEFT JOIN users u ON u.id = c.changed_by
        WHERE c.purchase_request_id = pr.id
        ORDER BY c.changed_at DESC, c.id DESC
        LIMIT 1
    ) last_chg ON TRUE
    LEFT JOIN products p ON p.id = sel_line.product_id
    LEFT JOIN locations l ON l.id = sel_line.location_id
    LEFT JOIN suppliers sel_sup ON sel_sup.id = COALESCE(sel_opt.supplier_id, sel_line.supplier_id)
    LEFT JOIN suppliers rec_sup ON rec_sup.id = COALESCE(rec_opt.supplier_id, rec_line.supplier_id)
)
"""


def _compact_checks(raw_checks: Any, include_quote: bool = False) -> List[Dict[str, Any]]:
    checks = _parse_json(raw_checks, [])
    if not isinstance(checks, list):
        return []
    out: List[Dict[str, Any]] = []
    for c in checks:
        if not isinstance(c, dict):
            continue
        item: Dict[str, Any] = {
            "code": c.get("code"),
            "severity": c.get("severity"),
            "message_vi": c.get("message_vi"),
            "contract_no": c.get("contract_no"),
            "clause_no": c.get("clause_no"),
        }
        if include_quote:
            item["source_quote"] = c.get("source_quote")
            item["contract_value"] = c.get("contract_value")
            item["actual_value"] = c.get("actual_value")
            item["unit"] = c.get("unit")
        out.append(item)
    return out


def query_purchase_requests(
    status: Optional[Union[Sequence[str], str]] = None,
    supplier: Optional[Union[int, str]] = None,
    sku: Optional[str] = None,
    store: Optional[str] = None,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    option_changed: Optional[bool] = None,
    selected_compliance: Optional[str] = None,
    check_code: Optional[str] = None,
    has_snapshot: Optional[bool] = None,
    limit: int = 20,
    context: Optional[Dict[str, Any]] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Truy vấn chỉ đọc danh sách phiếu đề xuất mua hàng theo bộ lọc cố định (không nhận SQL từ mô hình)."""
    statuses = _normalize_statuses(status)
    eff_limit = max(1, min(50, int(limit or 20)))

    comp_filter: Optional[str] = None
    if selected_compliance is not None and str(selected_compliance).strip():
        up_c = str(selected_compliance).strip().upper()
        if up_c in _VALID_COMPLIANCE:
            comp_filter = up_c
        else:
            return {
                "error": "INVALID_COMPLIANCE_STATUS",
                "message": f"selected_compliance chỉ nhận OK, WARN hoặc BLOCKED (nhận '{selected_compliance}').",
            }

    check_code_filter = str(check_code).strip().upper() if check_code and str(check_code).strip() else None
    if check_code_filter and check_code_filter not in _VALID_CHECK_CODES:
        if check_code_filter in _VALID_COMPLIANCE:
            if comp_filter is None:
                comp_filter = check_code_filter
            check_code_filter = None
        elif "WARN" in check_code_filter or "ALERT" in check_code_filter:
            if comp_filter is None:
                comp_filter = "WARN"
            check_code_filter = None
        else:
            check_code_filter = None

    # Mô hình 7B hay tự điền option_changed=false cho tham số tùy chọn dù câu hỏi không lọc việc đổi phương án
    if option_changed is False and isinstance(context, dict):
        u_norm = _norm_vi(str(context.get("user_prompt") or context.get("prompt") or ""))
        if u_norm and not any(k in u_norm for k in ("khong doi", "chua doi", "giu khuyen nghi", "giu nguyen", "doi phuong an")):
            option_changed = None
    sku_filter = str(sku).strip().upper() if sku and str(sku).strip() else None
    store_filter = str(store).strip().upper() if store and str(store).strip() else None
    f_date = _normalize_date(from_date)
    t_date = _normalize_date(to_date)

    supplier_ids: Optional[List[int]] = None
    supplier_resolved_names: List[str] = []
    if supplier is not None and str(supplier).strip():
        matched_sups = _resolve_suppliers(supplier)
        # Nếu mô hình rút gọn tên NCC (vd truyền 'HOUSEHOLD' cho 'NCC cân bằng (HOUSEHOLD)'), đối chiếu lại câu hỏi người dùng
        if len(matched_sups) > 1 and isinstance(context, dict):
            u_prompt_norm = _norm_vi(str(context.get("user_prompt") or context.get("prompt") or ""))
            if u_prompt_norm:
                narrowed = [s for s in matched_sups if _norm_vi(str(s["name"])) in u_prompt_norm or str(s["code"]).lower() in u_prompt_norm]
                if len(narrowed) == 1:
                    matched_sups = narrowed
        if not matched_sups:
            return {
                "total_count": 0,
                "total_value_sum": 0.0,
                "all": {"count": 0, "total_value_sum": 0.0},
                "with_snapshot": {"count": 0, "total_value_sum": 0.0},
                "by_origin": {
                    "SIMULATED_HISTORY": {"count": 0, "total_value_sum": 0.0, "year_min": None, "year_max": None},
                    "AGENT": {"count": 0, "total_value_sum": 0.0, "with_snapshot_count": 0, "with_snapshot_value_sum": 0.0},
                    "OTHER": {"count": 0, "total_value_sum": 0.0},
                },
                "currency": "USD",
                "legacy_excluded_count": 0,
                "rows": [],
                "supplier_not_found": str(supplier),
                "filters_applied": {
                    "status": statuses,
                    "supplier": str(supplier),
                },
            }
        supplier_ids = [int(s["id"]) for s in matched_sups]
        supplier_resolved_names = [str(s["name"]) for s in matched_sups]

    # Điều kiện phạm vi chung (không gồm lọc ảnh chụp/tuân thủ) để đếm số phiếu cũ chưa có ảnh chụp
    base_where: List[str] = ["TRUE"]
    params: Dict[str, Any] = {"lim": eff_limit}
    if statuses:
        base_where.append("status = ANY(%(statuses)s)")
        params["statuses"] = statuses
    if supplier_ids is not None:
        base_where.append("selected_supplier_id = ANY(%(supplier_ids)s)")
        params["supplier_ids"] = supplier_ids
    if sku_filter:
        base_where.append("UPPER(COALESCE(sku_code, '')) = %(sku)s")
        params["sku"] = sku_filter
    if store_filter:
        base_where.append("UPPER(COALESCE(store_code, '')) = %(store)s")
        params["store"] = store_filter
    if f_date:
        base_where.append("created_at::date >= %(from_date)s::date")
        params["from_date"] = f_date
    if t_date:
        base_where.append("created_at::date <= %(to_date)s::date")
        params["to_date"] = t_date

    no_snap_where = list(base_where)
    if option_changed is not None:
        no_snap_where.append("option_changed = %(option_changed)s")
        params["option_changed"] = bool(option_changed)
    if comp_filter is not None:
        no_snap_where.append("has_snapshot = TRUE AND selected_compliance = %(selected_compliance)s")
        params["selected_compliance"] = comp_filter
    if check_code_filter is not None:
        no_snap_where.append(
            "has_snapshot = TRUE AND EXISTS ("
            "SELECT 1 FROM jsonb_array_elements(compliance_checks) elem "
            "WHERE UPPER(COALESCE(elem->>'code', '')) = %(check_code)s)"
        )
        params["check_code"] = check_code_filter

    full_where = list(no_snap_where)
    if has_snapshot is not None:
        full_where.append("has_snapshot = %(has_snapshot)s")
        params["has_snapshot"] = bool(has_snapshot)

    where_sql = " AND ".join(full_where)
    no_snap_where_sql = " AND ".join(no_snap_where)
    base_where_sql = " AND ".join(base_where)

    # S1 (Fix 4B + 4C): Tính đồng thời `all`, `with_snapshot` và tách theo `origin` (tổng các nhóm == `all`)
    scope_rows = execute_sql(
        f"""{_PR_BASE_CTE}
        SELECT
            COUNT(*)::int AS all_count,
            ROUND(COALESCE(SUM(total_value), 0)::numeric, 2)::float AS all_value_sum,
            COUNT(*) FILTER (WHERE has_snapshot = TRUE)::int AS snap_count,
            ROUND(COALESCE(SUM(total_value) FILTER (WHERE has_snapshot = TRUE), 0)::numeric, 2)::float AS snap_value_sum,
            COUNT(*) FILTER (WHERE origin = 'SIMULATED_HISTORY')::int AS sim_count,
            ROUND(COALESCE(SUM(total_value) FILTER (WHERE origin = 'SIMULATED_HISTORY'), 0)::numeric, 2)::float AS sim_value_sum,
            MIN(EXTRACT(YEAR FROM created_at)) FILTER (WHERE origin = 'SIMULATED_HISTORY')::int AS sim_min_year,
            MAX(EXTRACT(YEAR FROM created_at)) FILTER (WHERE origin = 'SIMULATED_HISTORY')::int AS sim_max_year,
            COUNT(*) FILTER (WHERE origin = 'AGENT')::int AS agent_count,
            ROUND(COALESCE(SUM(total_value) FILTER (WHERE origin = 'AGENT'), 0)::numeric, 2)::float AS agent_value_sum,
            COUNT(*) FILTER (WHERE origin = 'AGENT' AND has_snapshot = TRUE)::int AS agent_snap_count,
            ROUND(COALESCE(SUM(total_value) FILTER (WHERE origin = 'AGENT' AND has_snapshot = TRUE), 0)::numeric, 2)::float AS agent_snap_value_sum,
            COUNT(*) FILTER (WHERE origin = 'OTHER')::int AS other_count,
            ROUND(COALESCE(SUM(total_value) FILTER (WHERE origin = 'OTHER'), 0)::numeric, 2)::float AS other_value_sum
        FROM pr_base
        WHERE {no_snap_where_sql}""",
        params,
    )
    sr0 = scope_rows[0] if scope_rows else {}
    all_count = int(sr0.get("all_count") or 0)
    all_value_sum = round(float(sr0.get("all_value_sum") or 0.0), 2)
    snap_count = int(sr0.get("snap_count") or 0)
    snap_value_sum = round(float(sr0.get("snap_value_sum") or 0.0), 2)
    by_origin: Dict[str, Dict[str, Any]] = {
        "SIMULATED_HISTORY": {
            "count": int(sr0.get("sim_count") or 0),
            "total_value_sum": round(float(sr0.get("sim_value_sum") or 0.0), 2),
            "year_min": int(sr0["sim_min_year"]) if sr0.get("sim_min_year") is not None else None,
            "year_max": int(sr0["sim_max_year"]) if sr0.get("sim_max_year") is not None else None,
        },
        "AGENT": {
            "count": int(sr0.get("agent_count") or 0),
            "total_value_sum": round(float(sr0.get("agent_value_sum") or 0.0), 2),
            "with_snapshot_count": int(sr0.get("agent_snap_count") or 0),
            "with_snapshot_value_sum": round(float(sr0.get("agent_snap_value_sum") or 0.0), 2),
        },
        "OTHER": {
            "count": int(sr0.get("other_count") or 0),
            "total_value_sum": round(float(sr0.get("other_value_sum") or 0.0), 2),
        },
    }

    agg_rows = execute_sql(
        f"""{_PR_BASE_CTE}
        SELECT
            COUNT(*)::int AS total_count,
            COALESCE(SUM(total_value), 0)::float AS total_value_sum,
            COUNT(*) FILTER (WHERE has_snapshot = FALSE)::int AS matched_legacy_count
        FROM pr_base
        WHERE {where_sql}""",
        params,
    )
    total_count = int(agg_rows[0]["total_count"]) if agg_rows else 0
    total_value_sum = round(float(agg_rows[0]["total_value_sum"]), 2) if agg_rows else 0.0

    # Đếm số phiếu trong cùng phạm vi lọc cơ bản nhưng chưa có ảnh chụp (bị loại khỏi lọc tuân thủ/ảnh chụp)
    legacy_rows = execute_sql(
        f"""{_PR_BASE_CTE}
        SELECT COUNT(*) FILTER (WHERE has_snapshot = FALSE)::int AS legacy_cnt
        FROM pr_base
        WHERE {base_where_sql}""",
        params,
    )
    legacy_in_scope = int(legacy_rows[0]["legacy_cnt"]) if legacy_rows else 0
    legacy_excluded_count = (
        legacy_in_scope
        if (comp_filter is not None or check_code_filter is not None or has_snapshot is True)
        else 0
    )

    detail_rows = execute_sql(
        f"""{_PR_BASE_CTE}
        SELECT *
        FROM pr_base
        WHERE {where_sql}
        ORDER BY
            CASE origin
                WHEN 'AGENT' THEN 0
                WHEN 'OTHER' THEN 1
                ELSE 2
            END ASC,
            id DESC
        LIMIT %(lim)s""",
        params,
    )

    formatted_rows: List[Dict[str, Any]] = []
    currencies: set[str] = set()
    for r in detail_rows:
        st = str(r["status"])
        cur = str(r.get("currency") or "USD")
        currencies.add(cur)
        formatted_rows.append(
            {
                "id": int(r["id"]),
                "code": str(r["code"]),
                "status": st,
                "status_vi": _STATUS_VI.get(st, st),
                "sku_code": r.get("sku_code"),
                "store_code": r.get("store_code"),
                "selected_supplier_code": r.get("selected_supplier_code"),
                "selected_supplier_name": r.get("selected_supplier_name"),
                "recommended_supplier_code": r.get("recommended_supplier_code"),
                "recommended_supplier_name": r.get("recommended_supplier_name"),
                "option_changed": bool(r.get("option_changed", False)),
                "change_reason": r.get("change_reason"),
                "changed_by_name": r.get("changed_by_name"),
                "changed_at": _iso_str(r.get("changed_at")),
                "selected_compliance": r.get("selected_compliance") if r.get("has_snapshot") else None,
                "compliance_checks": _compact_checks(r.get("compliance_checks")) if r.get("has_snapshot") else [],
                "total_value": round(float(r["total_value"]), 2) if r.get("total_value") is not None else 0.0,
                "currency": cur,
                "settings_version": int(r.get("settings_version") or 1),
                "has_snapshot": bool(r.get("has_snapshot", False)),
                "origin": str(r.get("origin") or "OTHER"),
                "created_at": _iso_str(r.get("created_at")),
                "decided_at": _iso_str(r.get("decided_at")),
                "decided_by_name": r.get("decided_by_name"),
            }
        )

    return {
        "total_count": total_count,
        "total_value_sum": total_value_sum,
        "all": {"count": all_count, "total_value_sum": all_value_sum},
        "with_snapshot": {"count": snap_count, "total_value_sum": snap_value_sum},
        "by_origin": by_origin,
        "currency": next(iter(currencies)) if len(currencies) == 1 else "USD",
        "legacy_excluded_count": legacy_excluded_count,
        "rows": formatted_rows,
        "filters_applied": {
            "status": statuses,
            "supplier": supplier_resolved_names[0] if len(supplier_resolved_names) == 1 else (str(supplier) if supplier else None),
            "sku": sku_filter,
            "store": store_filter,
            "from_date": f_date,
            "to_date": t_date,
            "option_changed": option_changed,
            "selected_compliance": comp_filter,
            "check_code": check_code_filter,
            "has_snapshot": has_snapshot,
            "limit": eff_limit,
        },
    }


def get_purchase_request_audit(
    code: str,
    context: Optional[Dict[str, Any]] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Lấy toàn bộ hồ sơ kiểm toán của một phiếu đề xuất theo mã (chỉ đọc)."""
    clean_code = str(code or "").strip()
    if not clean_code:
        return {"error": "INVALID_CODE", "message": "Cần cung cấp mã phiếu đề xuất (ví dụ PR-20261206-0001)."}

    pr_rows = execute_sql(
        """SELECT pr.id, pr.code, pr.status, pr.total_value, pr.currency,
                  pr.business_date, pr.summary, pr.agent_note,
                  pr.recommendation_basis, pr.recommendation_reason,
                  pr.created_by_run_id, (pr.order_plan IS NOT NULL) AS has_order_plan,
                  pr.settings_version, pr.created_at, pr.submitted_at, pr.decided_at,
                  u_dec.full_name AS decided_by_name,
                  u_cre.full_name AS created_by_name
           FROM purchase_requests pr
           LEFT JOIN users u_dec ON u_dec.id = pr.decided_by
           LEFT JOIN users u_cre ON u_cre.id = pr.created_by_user
           WHERE UPPER(pr.code) = UPPER(%(code)s)
           LIMIT 1""",
        {"code": clean_code},
    )
    if not pr_rows:
        return {
            "error": "PR_NOT_FOUND",
            "code": clean_code,
            "message": f"Không tìm thấy phiếu đề xuất mã {clean_code}.",
        }
    pr = pr_rows[0]
    pr_id = int(pr["id"])
    st = str(pr["status"])

    line_rows = execute_sql(
        """SELECT prl.product_id, p.sku_code, prl.location_id, l.code AS store_code,
                  prl.supplier_id, s.code AS supplier_code, s.name AS supplier_name,
                  prl.option_type, prl.qty, prl.unit_price, prl.line_value,
                  prl.is_recommended, prl.is_selected, prl.score
           FROM purchase_request_lines prl
           JOIN products p ON p.id = prl.product_id
           JOIN locations l ON l.id = prl.location_id
           JOIN suppliers s ON s.id = prl.supplier_id
           WHERE prl.request_id = %(id)s
           ORDER BY prl.is_selected DESC, prl.is_recommended DESC, prl.id ASC""",
        {"id": pr_id},
    )
    sku_code = line_rows[0]["sku_code"] if line_rows else None
    store_code = line_rows[0]["store_code"] if line_rows else None

    opt_rows = execute_sql(
        """SELECT o.id, o.supplier_id, s.code AS supplier_code, s.name AS supplier_name,
                  o.role_labels, o.base_unit_price, o.unit_price, o.net_unit_price,
                  o.qty, o.moq_used, o.lead_time_used, o.eta_date,
                  o.discount_source, o.discount_pct, o.discount_clause,
                  o.total_before_discount, o.total_after_discount, o.score,
                  o.compliance_status, o.compliance_checks, o.no_history,
                  o.is_recommended, o.is_selected, o.created_at
           FROM purchase_request_options o
           JOIN suppliers s ON s.id = o.supplier_id
           WHERE o.purchase_request_id = %(id)s
           ORDER BY o.is_selected DESC, o.is_recommended DESC, o.id ASC""",
        {"id": pr_id},
    )
    has_snapshot = len(opt_rows) > 0

    options: List[Dict[str, Any]] = []
    selected_option: Optional[Dict[str, Any]] = None
    recommended_option: Optional[Dict[str, Any]] = None
    for o in opt_rows:
        item = {
            "id": int(o["id"]),
            "supplier_id": int(o["supplier_id"]),
            "supplier_code": o["supplier_code"],
            "supplier_name": o["supplier_name"],
            "role_labels": list(o.get("role_labels") or []),
            "unit_price": round(float(o["unit_price"]), 2),
            "net_unit_price": round(float(o["net_unit_price"]), 2) if o.get("net_unit_price") is not None else round(float(o["unit_price"]), 2),
            "qty": int(o["qty"]),
            "moq_used": int(o["moq_used"]) if o.get("moq_used") is not None else None,
            "lead_time_used": int(o["lead_time_used"]) if o.get("lead_time_used") is not None else None,
            "eta_date": _iso_str(o.get("eta_date")),
            "discount_pct": float(o.get("discount_pct") or 0),
            "discount_clause": o.get("discount_clause"),
            "total_after_discount": round(float(o["total_after_discount"]), 2),
            "score": round(float(o["score"]), 2) if o.get("score") is not None else None,
            "compliance_status": o["compliance_status"],
            "compliance_checks": _compact_checks(o.get("compliance_checks"), include_quote=True),
            "no_history": bool(o.get("no_history", False)),
            "is_recommended": bool(o.get("is_recommended", False)),
            "is_selected": bool(o.get("is_selected", False)),
        }
        options.append(item)
        if item["is_selected"]:
            selected_option = item
        if item["is_recommended"]:
            recommended_option = item

    chg_rows = execute_sql(
        """SELECT c.id, c.from_option_id, c.to_option_id, c.reason, c.changed_at,
                  u.full_name AS changed_by_name, u.email AS changed_by_email,
                  sf.code AS from_supplier_code, sf.name AS from_supplier_name,
                  st.code AS to_supplier_code, st.name AS to_supplier_name
           FROM purchase_request_option_changes c
           JOIN users u ON u.id = c.changed_by
           JOIN purchase_request_options ofr ON ofr.id = c.from_option_id
           JOIN suppliers sf ON sf.id = ofr.supplier_id
           JOIN purchase_request_options oto ON oto.id = c.to_option_id
           JOIN suppliers st ON st.id = oto.supplier_id
           WHERE c.purchase_request_id = %(id)s
           ORDER BY c.changed_at ASC, c.id ASC""",
        {"id": pr_id},
    )
    option_changes = [
        {
            "id": int(c["id"]),
            "from_supplier_code": c["from_supplier_code"],
            "from_supplier_name": c["from_supplier_name"],
            "to_supplier_code": c["to_supplier_code"],
            "to_supplier_name": c["to_supplier_name"],
            "reason": c["reason"],
            "changed_by_name": c["changed_by_name"],
            "changed_at": _iso_str(c["changed_at"]),
        }
        for c in chg_rows
    ]

    dec_rows = execute_sql(
        """SELECT d.id, d.action, d.reason, d.snapshot, d.created_at,
                  u.full_name AS actor_name, u.role AS actor_role
           FROM request_decisions d
           JOIN users u ON u.id = d.actor_id
           WHERE d.request_id = %(id)s
           ORDER BY d.created_at ASC, d.id ASC""",
        {"id": pr_id},
    )
    decisions = [
        {
            "id": int(d["id"]),
            "action": d["action"],
            "action_vi": _ACTION_VI.get(str(d["action"]), str(d["action"])),
            "actor_name": d["actor_name"],
            "actor_role": d["actor_role"],
            "reason": d.get("reason"),
            "created_at": _iso_str(d["created_at"]),
        }
        for d in dec_rows
    ]
    is_sim_policy = any(
        isinstance(snap_obj := _parse_json(d.get("snapshot"), None), dict)
        and str(snap_obj.get("source") or "").upper() == "SIMULATED_POLICY"
        for d in dec_rows
    )
    if str(pr["code"]).startswith("PR-SIM-") and is_sim_policy:
        origin = "SIMULATED_HISTORY"
    elif (
        has_snapshot
        or pr.get("created_by_run_id") is not None
        or pr.get("recommendation_basis") is not None
        or bool(pr.get("has_order_plan"))
    ):
        origin = "AGENT"
    else:
        origin = "OTHER"

    sv_num = int(pr.get("settings_version") or 1)
    sv_rows = execute_sql(
        """SELECT sv.version, sv.reason, sv.changes, sv.created_at, u.full_name AS changed_by_name
           FROM settings_versions sv
           LEFT JOIN users u ON u.id = sv.changed_by
           WHERE sv.version = %(ver)s
           LIMIT 1""",
        {"ver": sv_num},
    )
    settings_at_creation = (
        {
            "version": int(sv_rows[0]["version"]),
            "reason": sv_rows[0]["reason"],
            "changes": _parse_json(sv_rows[0].get("changes"), []),
            "changed_by_name": sv_rows[0].get("changed_by_name"),
            "created_at": _iso_str(sv_rows[0].get("created_at")),
        }
        if sv_rows
        else {"version": sv_num, "reason": "Khởi tạo mặc định", "changes": []}
    )

    fallback_sel_sup = line_rows[0]["supplier_name"] if line_rows else None
    return {
        "id": pr_id,
        "code": str(pr["code"]),
        "status": st,
        "status_vi": _STATUS_VI.get(st, st),
        "sku_code": sku_code,
        "store_code": store_code,
        "total_value": round(float(pr["total_value"]), 2) if pr.get("total_value") is not None else 0.0,
        "currency": str(pr.get("currency") or "USD"),
        "business_date": _iso_str(pr.get("business_date")),
        "summary": pr.get("summary"),
        "recommendation_basis": pr.get("recommendation_basis"),
        "recommendation_reason": pr.get("recommendation_reason"),
        "created_at": _iso_str(pr.get("created_at")),
        "submitted_at": _iso_str(pr.get("submitted_at")),
        "decided_at": _iso_str(pr.get("decided_at")),
        "decided_by_name": pr.get("decided_by_name"),
        "has_snapshot": has_snapshot,
        "origin": origin,
        "selected_supplier_name": selected_option["supplier_name"] if selected_option else fallback_sel_sup,
        "recommended_supplier_name": recommended_option["supplier_name"] if recommended_option else fallback_sel_sup,
        "selected_compliance": selected_option["compliance_status"] if selected_option else None,
        "selected_option": selected_option,
        "recommended_option": recommended_option,
        "options": options,
        "option_changed": bool(option_changes) or (
            selected_option is not None
            and recommended_option is not None
            and selected_option["id"] != recommended_option["id"]
        ),
        "option_changes": option_changes,
        "decisions": decisions,
        "settings_version": sv_num,
        "settings_at_creation": settings_at_creation,
    }


def _has_data_mismatch(summary: Dict[str, Any]) -> bool:
    return bool(
        summary.get("moq_mismatches")
        or summary.get("lead_time_mismatches")
        or summary.get("price_ceiling_violations")
        or "ON_TIME_BELOW_COMMITMENT" in (summary.get("compliance_flags") or [])
        or "NO_ACTIVE_CONTRACT" in (summary.get("compliance_flags") or [])
    )


def get_supplier_compliance(
    supplier: Optional[Union[int, str]] = None,
    as_of: Optional[str] = None,
    context: Optional[Dict[str, Any]] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """
    Tổng hợp đối chiếu tuân thủ hợp đồng của một nhà cung cấp (như GET /api/suppliers/{id}/compliance),
    hoặc rà soát toàn bộ nhà cung cấp khi supplier bỏ trống / 'ALL' / 'tất cả'.
    """
    ref_date = resolve_business_date(context)
    if as_of and str(as_of).strip():
        parsed = _normalize_date(as_of)
        if parsed:
            ref_date = dt.date.fromisoformat(parsed)

    raw_sup = str(supplier).strip() if supplier is not None else ""
    all_mode = not raw_sup or _norm_vi(raw_sup) in ("all", "*", "tat ca", "moi ncc", "tat ca ncc")

    if not all_mode:
        matched = _resolve_suppliers(supplier)  # type: ignore[arg-type]
        if not matched:
            return {
                "error": "SUPPLIER_NOT_FOUND",
                "supplier": raw_sup,
                "message": f"Không tìm thấy nhà cung cấp '{raw_sup}'.",
            }
        if len(matched) == 1:
            with get_db() as session:
                data = get_supplier_compliance_summary(session, int(matched[0]["id"]), as_of=ref_date)
            if data is None:
                return {"error": "SUPPLIER_NOT_FOUND", "supplier": raw_sup}
            return data
        target_sups = matched
    else:
        target_sups = execute_sql("SELECT id, code, name, category FROM suppliers WHERE is_active = TRUE ORDER BY id ASC", {})

    summaries: List[Dict[str, Any]] = []
    mismatched: List[Dict[str, Any]] = []
    with get_db() as session:
        for s in target_sups:
            item = get_supplier_compliance_summary(session, int(s["id"]), as_of=ref_date)
            if item is None:
                continue
            summaries.append(item)
            if _has_data_mismatch(item):
                mismatched.append(item)

    return {
        "mode": "all_suppliers",
        "as_of": ref_date.isoformat(),
        "total_suppliers": len(summaries),
        "mismatched_count": len(mismatched),
        "mismatched_suppliers": mismatched,
        "suppliers": summaries,
    }
