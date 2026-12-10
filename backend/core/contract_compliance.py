"""Kiểm tra tuân thủ điều khoản hợp đồng cho phương án nhà cung cấp (RAG 3A — S1, Q1–Q7b, Q10)."""
from __future__ import annotations

import datetime as dt
import statistics
from typing import Any, Dict, List, Optional, Tuple, Union

from backend.core.business_date import resolve_business_date
from backend.core.contract_terms import get_supplier_effective_terms, query_rows
from backend.core.settings import get_setting
from backend.core.vn_format import fmt_date, format_vn_number


def _parse_as_of(as_of: Optional[Union[dt.date, dt.datetime, str]]) -> dt.date:
    if as_of is None:
        return resolve_business_date()
    if isinstance(as_of, dt.datetime):
        return as_of.date()
    if isinstance(as_of, dt.date):
        return as_of
    return dt.date.fromisoformat(str(as_of).strip()[:10])


def _fmt_num(val: float, decimals: int = 2) -> str:
    return format_vn_number(val, decimals) or f"{val:.{decimals}f}".replace(".", ",")


def _fmt_clean_num(val: Union[int, float]) -> str:
    f = float(val)
    if f.is_integer():
        return format_vn_number(int(f), 0) or str(int(f))
    return format_vn_number(f, 1) or str(f).replace(".", ",")


def _clean_msg(msg: str) -> str:
    """Đảm bảo message_vi không có dấu chấm cuối câu."""
    return msg.strip().rstrip(".")


def previous_completed_quarter(as_of: dt.date) -> Tuple[dt.date, dt.date, str]:
    """Trả về (q_start, q_end, label) của quý dương lịch gần nhất đã kết thúc trước as_of."""
    curr_q = (as_of.month - 1) // 3 + 1
    if curr_q == 1:
        y, q = as_of.year - 1, 4
    else:
        y, q = as_of.year, curr_q - 1
    bounds = {
        1: (dt.date(y, 1, 1), dt.date(y, 3, 31)),
        2: (dt.date(y, 4, 1), dt.date(y, 6, 30)),
        3: (dt.date(y, 7, 1), dt.date(y, 9, 30)),
        4: (dt.date(y, 10, 1), dt.date(y, 12, 31)),
    }
    q_start, q_end = bounds[q]
    return q_start, q_end, f"Q{q}/{y}"


def get_quarterly_on_time_rate(
    conn: Any,
    supplier_id: int,
    as_of: Optional[Union[dt.date, str]] = None,
) -> Dict[str, Any]:
    """
    Tính tỉ lệ giao đúng hạn thực tế trên quý dương lịch gần nhất đã kết thúc trước as_of (Q3, RAG 3B 0.1).
    Không bao giờ dùng dữ liệu tương lai (received_date <= as_of và period_end <= as_of).
    Ưu tiên:
      1. Đơn RECEIVED có received_date trong quý trên purchase_orders (received_date <= expected_date).
      2. Bản ghi supplier_evaluations đúng cửa sổ quý đó (period_end <= as_of).
      3. Nếu quý có đơn RECEIVED cũ chưa có received_date, dùng bản ghi supplier_evaluations tổng hợp
         (period_end <= as_of) với nhãn trung thực period_start–period_end thật và source='supplier_evaluations_aggregate'.
      4. Không có dữ liệu hợp lệ -> available = False (UNCHECKED).
    """
    ref_date = _parse_as_of(as_of)
    q_start, q_end, q_label = previous_completed_quarter(ref_date)

    # 1. PO có received_date trong quý (q_end luôn < ref_date)
    po_rows = query_rows(
        conn,
        """SELECT COUNT(*)::int AS total_orders,
                  COUNT(*) FILTER (WHERE expected_date IS NOT NULL AND received_date <= expected_date)::int AS on_time_orders
           FROM purchase_orders
           WHERE supplier_id = %(sid)s
             AND status = 'RECEIVED'
             AND received_date IS NOT NULL
             AND received_date >= %(qs)s::date
             AND received_date <= %(qe)s::date
             AND received_date <= %(as_of)s::date""",
        {"sid": int(supplier_id), "qs": q_start, "qe": q_end, "as_of": ref_date},
    )
    total_with_recv = int(po_rows[0]["total_orders"]) if po_rows else 0
    if total_with_recv > 0:
        on_time_cnt = int(po_rows[0]["on_time_orders"])
        rate_pct = round((on_time_cnt / total_with_recv) * 100.0, 1)
        return {
            "available": True,
            "quarter": q_label,
            "period_start": q_start.isoformat(),
            "period_end": q_end.isoformat(),
            "rate_pct": rate_pct,
            "on_time_orders": on_time_cnt,
            "total_orders": total_with_recv,
            "source": "purchase_orders",
        }

    # 2. Bản ghi supplier_evaluations đúng quý (không dùng dữ liệu tương lai)
    exact_eval = query_rows(
        conn,
        """SELECT on_time_rate, period_start, period_end
           FROM supplier_evaluations
           WHERE supplier_id = %(sid)s
             AND on_time_rate IS NOT NULL
             AND period_start >= %(qs)s::date
             AND period_end <= %(qe)s::date
             AND period_end <= %(as_of)s::date
           ORDER BY period_end DESC, id DESC
           LIMIT 1""",
        {"sid": int(supplier_id), "qs": q_start, "qe": q_end, "as_of": ref_date},
    )
    if exact_eval:
        rate_pct = round(float(exact_eval[0]["on_time_rate"]) * 100.0, 1)
        return {
            "available": True,
            "quarter": q_label,
            "period_start": exact_eval[0]["period_start"].isoformat(),
            "period_end": exact_eval[0]["period_end"].isoformat(),
            "rate_pct": rate_pct,
            "on_time_orders": None,
            "total_orders": None,
            "source": "supplier_evaluations_quarter",
        }

    # 3. Đơn RECEIVED cũ trong quý chưa có received_date -> dùng bản đánh giá tổng hợp có period_end <= as_of với nhãn trung thực
    legacy_po = query_rows(
        conn,
        """SELECT COUNT(*)::int AS cnt
           FROM purchase_orders
           WHERE supplier_id = %(sid)s
             AND status = 'RECEIVED'
             AND received_date IS NULL
             AND COALESCE(expected_date, order_date) >= %(qs)s::date
             AND COALESCE(expected_date, order_date) <= %(qe)s::date""",
        {"sid": int(supplier_id), "qs": q_start, "qe": q_end},
    )
    legacy_cnt = int(legacy_po[0]["cnt"]) if legacy_po else 0
    if legacy_cnt > 0:
        span_eval = query_rows(
            conn,
            """SELECT on_time_rate, period_start, period_end
               FROM supplier_evaluations
               WHERE supplier_id = %(sid)s
                 AND on_time_rate IS NOT NULL
                 AND period_start <= %(qe)s::date
                 AND period_end >= %(qs)s::date
                 AND period_end <= %(as_of)s::date
               ORDER BY period_end DESC, id DESC
               LIMIT 1""",
            {"sid": int(supplier_id), "qs": q_start, "qe": q_end, "as_of": ref_date},
        )
        if span_eval:
            ev_row = span_eval[0]
            rate_pct = round(float(ev_row["on_time_rate"]) * 100.0, 1)
            return {
                "available": True,
                "quarter": q_label,
                "period_start": ev_row["period_start"].isoformat(),
                "period_end": ev_row["period_end"].isoformat(),
                "rate_pct": rate_pct,
                "on_time_orders": None,
                "total_orders": legacy_cnt,
                "source": "supplier_evaluations_aggregate",
            }

    return {
        "available": False,
        "quarter": q_label,
        "period_start": q_start.isoformat(),
        "period_end": q_end.isoformat(),
        "rate_pct": None,
        "on_time_orders": 0,
        "total_orders": 0,
        "source": "none",
    }


def _format_on_time_message(q_info: Dict[str, Any], committed_pct: Union[int, float], *, below: bool) -> str:
    """Định dạng thông điệp tỉ lệ đúng hạn trung thực với nguồn dữ liệu (0.1)."""
    q_label = q_info["quarter"]
    actual_pct = float(q_info["rate_pct"])
    cmp_verb = "thấp hơn" if below else "đạt"
    if q_info.get("source") == "supplier_evaluations_aggregate":
        p_s = fmt_date(q_info["period_start"])
        p_e = fmt_date(q_info["period_end"])
        return _clean_msg(
            f"tỉ lệ giao đúng hạn tổng hợp {p_s}–{p_e} đạt {_fmt_num(actual_pct, 1)}% "
            f"(chưa có số liệu riêng quý {q_label}), {cmp_verb} cam kết {_fmt_clean_num(committed_pct)}%"
        )
    detail_cnt = (
        f" ({q_info['on_time_orders']}/{q_info['total_orders']} đơn)"
        if q_info.get("on_time_orders") is not None and q_info.get("total_orders")
        else ""
    )
    return _clean_msg(
        f"tỉ lệ giao đúng hạn quý {q_label} đạt {_fmt_num(actual_pct, 1)}%{detail_cnt}, "
        f"{cmp_verb} cam kết {_fmt_clean_num(committed_pct)}%"
    )


def supplier_has_history(conn: Any, supplier_id: int) -> bool:
    """Kiểm tra NCC có lịch sử giao hàng (supplier_evaluations hoặc đơn RECEIVED) hay không (Q10)."""
    ev = query_rows(
        conn,
        "SELECT 1 FROM supplier_evaluations WHERE supplier_id = %(sid)s AND on_time_rate IS NOT NULL LIMIT 1",
        {"sid": int(supplier_id)},
    )
    if ev:
        return True
    po = query_rows(
        conn,
        "SELECT 1 FROM purchase_orders WHERE supplier_id = %(sid)s AND status = 'RECEIVED' LIMIT 1",
        {"sid": int(supplier_id)},
    )
    return bool(po)


def get_category_median_on_time_rate(conn: Any, category: Optional[str]) -> float:
    """
    Trung vị tỉ lệ đúng hạn của các NCC có lịch sử cùng nhóm hàng (Q10).
    Nếu nhóm hàng chưa có NCC nào có lịch sử -> trung vị toàn bộ NCC có lịch sử -> fallback 0.5.
    """
    if category:
        rows = query_rows(
            conn,
            """SELECT se.on_time_rate
               FROM suppliers s
               JOIN (
                   SELECT DISTINCT ON (supplier_id) supplier_id, on_time_rate
                   FROM supplier_evaluations
                   WHERE on_time_rate IS NOT NULL
                   ORDER BY supplier_id, period_end DESC, id DESC
               ) se ON se.supplier_id = s.id
               WHERE s.category = %(cat)s""",
            {"cat": str(category).strip()},
        )
        vals = [float(r["on_time_rate"]) for r in rows if r.get("on_time_rate") is not None]
        if vals:
            return round(float(statistics.median(vals)), 4)

    all_rows = query_rows(
        conn,
        """SELECT DISTINCT ON (supplier_id) on_time_rate
           FROM supplier_evaluations
           WHERE on_time_rate IS NOT NULL
           ORDER BY supplier_id, period_end DESC, id DESC""",
    )
    all_vals = [float(r["on_time_rate"]) for r in all_rows if r.get("on_time_rate") is not None]
    if all_vals:
        return round(float(statistics.median(all_vals)), 4)
    return 0.5


def _active_contract_and_amendment_ids(conn: Any, base_ids: List[int], ref_date: dt.date) -> List[int]:
    if not base_ids:
        return []
    amend_rows = query_rows(
        conn,
        """SELECT ac.id
           FROM contracts ac
           JOIN contracts pc ON pc.id = ac.parent_contract_id
           WHERE ac.doc_type = 'AMENDMENT'
             AND ac.parent_contract_id = ANY(%(cids)s)
             AND ac.archived_at IS NULL
             AND ac.ingest_status = 'READY'
             AND ac.effective_from <= %(as_of)s::date
             AND (COALESCE(ac.effective_to, pc.effective_to) IS NULL
                  OR %(as_of)s::date <= COALESCE(ac.effective_to, pc.effective_to))""",
        {"cids": base_ids, "as_of": ref_date},
    )
    return base_ids + [int(r["id"]) for r in amend_rows]


def _make_check(
    *,
    code: str,
    severity: str,
    message_vi: str,
    contract_value: Any = None,
    actual_value: Any = None,
    unit: Optional[str] = None,
    contract_no: Optional[str] = None,
    clause_no: Optional[str] = None,
    term_id: Optional[int] = None,
    source_chunk_id: Optional[int] = None,
    source_quote: Optional[str] = None,
) -> Dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "contract_value": contract_value,
        "actual_value": actual_value,
        "unit": unit,
        "contract_no": contract_no,
        "clause_no": clause_no,
        "term_id": term_id,
        "source_chunk_id": source_chunk_id,
        "source_quote": source_quote,
        "message_vi": _clean_msg(message_vi),
    }


def _compute_overall_status(checks: List[Dict[str, Any]]) -> str:
    if any(c.get("severity") == "HARD" for c in checks):
        return "BLOCKED"
    if any(c.get("severity") in ("SOFT", "UNCHECKED") for c in checks):
        return "WARN"
    return "OK"


def _no_active_contract_check(conn: Any, supplier_id: int, ref_date: dt.date) -> Dict[str, Any]:
    sev = str(get_setting("contract.severity.NO_ACTIVE_CONTRACT") or "HARD").upper()
    latest = query_rows(
        conn,
        """SELECT contract_no, effective_from, effective_to
           FROM contracts
           WHERE supplier_id = %(sid)s
             AND doc_type = 'CONTRACT'
             AND archived_at IS NULL
             AND ingest_status = 'READY'
           ORDER BY COALESCE(effective_to, DATE '9999-12-31') DESC, effective_from DESC, id DESC
           LIMIT 1""",
        {"sid": int(supplier_id)},
    )
    if latest:
        c = latest[0]
        cno = c["contract_no"]
        if c["effective_to"] is not None and c["effective_to"] < ref_date:
            msg = f"không có hợp đồng còn hiệu lực tại {fmt_date(ref_date)} ({cno} hết hạn {fmt_date(c['effective_to'])})"
        elif c["effective_from"] > ref_date:
            msg = f"không có hợp đồng còn hiệu lực tại {fmt_date(ref_date)} ({cno} có hiệu lực từ {fmt_date(c['effective_from'])})"
        else:
            msg = f"không có hợp đồng còn hiệu lực tại {fmt_date(ref_date)}"
        return _make_check(
            code="NO_ACTIVE_CONTRACT",
            severity=sev,
            actual_value=ref_date.isoformat(),
            contract_no=cno,
            message_vi=msg,
        )
    return _make_check(
        code="NO_ACTIVE_CONTRACT",
        severity=sev,
        actual_value=ref_date.isoformat(),
        message_vi=f"chưa có hợp đồng còn hiệu lực tại {fmt_date(ref_date)}",
    )


def check_option_compliance(
    conn: Any,
    *,
    supplier_id: int,
    sku_code: str,
    store_code: str,
    unit_price: float,
    qty: int,
    data_moq: Optional[int],
    data_lead_time_days: Optional[int],
    as_of: Optional[Union[dt.date, str]] = None,
) -> Dict[str, Any]:
    """
    Kiểm tra tuân thủ hợp đồng (Q1–Q7b) cho một phương án đặt hàng của NCC tại ngày as_of.
    Gọi chung get_supplier_effective_terms() với GET /api/suppliers/{id}/effective-terms.
    """
    ref_date = _parse_as_of(as_of)
    sku = str(sku_code or "").strip().upper()
    store = str(store_code or "").strip().upper()
    u_price = round(float(unit_price), 2)
    qty_int = max(0, int(qty))
    eff_data_moq = int(data_moq) if data_moq is not None else 1
    eff_data_lt = int(data_lead_time_days) if data_lead_time_days is not None else 0

    eff = get_supplier_effective_terms(int(supplier_id), as_of=ref_date, conn=conn)
    active_contracts = eff.get("active_contracts") or []
    confirmed_terms = eff.get("terms") or []

    # Q1: Không có hợp đồng còn hiệu lực tại as_of (chỉ xét bảng contracts)
    if not active_contracts:
        checks = [_no_active_contract_check(conn, int(supplier_id), ref_date)]
        total_before = round(qty_int * u_price, 2)
        return {
            "status": _compute_overall_status(checks),
            "contract_no": None,
            "checks": checks,
            "moq_used": eff_data_moq,
            "lead_time_used": eff_data_lt,
            "discount_source": "NONE",
            "discount_pct": 0,
            "discount_clause": None,
            "total_before_discount": total_before,
            "total_after_discount": total_before,
        }

    primary_contract_no = active_contracts[0]["contract_no"]
    checks: List[Dict[str, Any]] = []

    by_type: Dict[str, List[Dict[str, Any]]] = {}
    for t in confirmed_terms:
        by_type.setdefault(str(t["term_type"]), []).append(t)

    # Kiểm tra các loại điều khoản đang PENDING trên hợp đồng + phụ lục hiệu lực
    base_ids = [int(c["id"]) for c in active_contracts]
    all_active_ids = _active_contract_and_amendment_ids(conn, base_ids, ref_date)
    pending_types: set[str] = set()
    if all_active_ids:
        pend_rows = query_rows(
            conn,
            """SELECT DISTINCT term_type
               FROM contract_terms
               WHERE contract_id = ANY(%(cids)s) AND status = 'PENDING'""",
            {"cids": all_active_ids},
        )
        pending_types = {str(r["term_type"]) for r in pend_rows}

    # Q2 & Q7 & Q7b: PRICE_CEILING (so với đơn giá TRƯỚC chiết khấu)
    price_terms = by_type.get("PRICE_CEILING") or []
    if not price_terms:
        checks.append(
            _make_check(
                code="TERMS_UNCONFIRMED",
                severity="UNCHECKED",
                actual_value=u_price,
                unit="USD",
                contract_no=primary_contract_no,
                message_vi="chưa kiểm tra được giá trần do điều khoản chưa được xác nhận",
            )
        )
    else:
        matched_price = next(
            (
                t
                for t in price_terms
                if str(t.get("sku_code") or "").upper() == sku
                and str(t.get("store_code") or "").upper() == store
            ),
            None,
        )
        if matched_price is None:
            checks.append(
                _make_check(
                    code="SKU_NOT_IN_PRICE_TABLE",
                    severity=str(get_setting("contract.severity.SKU_NOT_IN_PRICE_TABLE") or "SOFT").upper(),
                    actual_value=u_price,
                    unit="USD",
                    contract_no=primary_contract_no,
                    message_vi=f"mã hàng {sku} tại {store} không có trong bảng giá trần hợp đồng {primary_contract_no}",
                )
            )
        else:
            ceiling = round(float(matched_price["value_num"]), 2)
            if u_price > ceiling + 1e-9:
                checks.append(
                    _make_check(
                        code="PRICE_ABOVE_CEILING",
                        severity=str(get_setting("contract.severity.PRICE_ABOVE_CEILING") or "HARD").upper(),
                        contract_value=ceiling,
                        actual_value=u_price,
                        unit="USD",
                        contract_no=matched_price["contract_no"],
                        clause_no=matched_price.get("clause_no"),
                        term_id=matched_price["id"],
                        source_chunk_id=matched_price.get("source_chunk_id"),
                        source_quote=matched_price.get("source_quote"),
                        message_vi=f"đơn giá {_fmt_num(u_price, 2)} USD vượt giá trần {_fmt_num(ceiling, 2)} USD",
                    )
                )

    # Q3: ON_TIME_RATE_PCT trên quý dương lịch gần nhất đã kết thúc trước as_of
    ot_terms = by_type.get("ON_TIME_RATE_PCT") or []
    if not ot_terms:
        checks.append(
            _make_check(
                code="TERMS_UNCONFIRMED",
                severity="UNCHECKED",
                unit="%",
                contract_no=primary_contract_no,
                message_vi="chưa kiểm tra được tỉ lệ giao đúng hạn do điều khoản chưa được xác nhận",
            )
        )
    else:
        ot_term = ot_terms[0]
        committed_pct = float(ot_term["value_num"])
        q_info = get_quarterly_on_time_rate(conn, int(supplier_id), ref_date)
        q_label = q_info["quarter"]
        if not q_info["available"] or q_info["rate_pct"] is None:
            checks.append(
                _make_check(
                    code="ON_TIME_NO_DATA",
                    severity="UNCHECKED",
                    contract_value=ot_term["value_num"],
                    actual_value=None,
                    unit="%",
                    contract_no=ot_term["contract_no"],
                    clause_no=ot_term.get("clause_no"),
                    term_id=ot_term["id"],
                    source_chunk_id=ot_term.get("source_chunk_id"),
                    source_quote=ot_term.get("source_quote"),
                    message_vi=f"chưa đủ dữ liệu giao hàng trong quý {q_label}",
                )
            )
        elif float(q_info["rate_pct"]) < committed_pct - 1e-9:
            actual_pct = float(q_info["rate_pct"])
            checks.append(
                _make_check(
                    code="ON_TIME_BELOW_COMMITMENT",
                    severity=str(get_setting("contract.severity.ON_TIME_BELOW_COMMITMENT") or "SOFT").upper(),
                    contract_value=ot_term["value_num"],
                    actual_value=actual_pct,
                    unit="%",
                    contract_no=ot_term["contract_no"],
                    clause_no=ot_term.get("clause_no"),
                    term_id=ot_term["id"],
                    source_chunk_id=ot_term.get("source_chunk_id"),
                    source_quote=ot_term.get("source_quote"),
                    message_vi=_format_on_time_message(q_info, committed_pct, below=True),
                )
            )

    # Q4: MOQ -> dùng số lớn hơn giữa dữ liệu và hợp đồng
    moq_terms = by_type.get("MOQ") or []
    if not moq_terms:
        moq_used = eff_data_moq
        checks.append(
            _make_check(
                code="TERMS_UNCONFIRMED",
                severity="UNCHECKED",
                actual_value=eff_data_moq,
                unit="đv",
                contract_no=primary_contract_no,
                message_vi="chưa kiểm tra được MOQ do điều khoản chưa được xác nhận",
            )
        )
    else:
        moq_term = moq_terms[0]
        contract_moq = int(round(float(moq_term["value_num"])))
        moq_used = max(eff_data_moq, contract_moq)
        if contract_moq != eff_data_moq:
            checks.append(
                _make_check(
                    code="MOQ_MISMATCH",
                    severity="SOFT",
                    contract_value=contract_moq,
                    actual_value=eff_data_moq,
                    unit="đv",
                    contract_no=moq_term["contract_no"],
                    clause_no=moq_term.get("clause_no"),
                    term_id=moq_term["id"],
                    source_chunk_id=moq_term.get("source_chunk_id"),
                    source_quote=moq_term.get("source_quote"),
                    message_vi=(
                        f"số lượng tối thiểu (MOQ) dữ liệu {eff_data_moq} đv lệch hợp đồng "
                        f"{contract_moq} đv, áp dụng {moq_used} đv"
                    ),
                )
            )

    # Q5: LEAD_TIME_DAYS -> dùng số lớn hơn (an toàn)
    lt_terms = by_type.get("LEAD_TIME_DAYS") or []
    if not lt_terms:
        lead_time_used = eff_data_lt
        checks.append(
            _make_check(
                code="TERMS_UNCONFIRMED",
                severity="UNCHECKED",
                actual_value=eff_data_lt,
                unit="ngày",
                contract_no=primary_contract_no,
                message_vi="chưa kiểm tra được thời gian giao hàng do điều khoản chưa được xác nhận",
            )
        )
    else:
        lt_term = lt_terms[0]
        contract_lt = int(round(float(lt_term["value_num"])))
        lead_time_used = max(eff_data_lt, contract_lt)
        if contract_lt != eff_data_lt:
            checks.append(
                _make_check(
                    code="LEAD_TIME_MISMATCH",
                    severity="SOFT",
                    contract_value=contract_lt,
                    actual_value=eff_data_lt,
                    unit="ngày",
                    contract_no=lt_term["contract_no"],
                    clause_no=lt_term.get("clause_no"),
                    term_id=lt_term["id"],
                    source_chunk_id=lt_term.get("source_chunk_id"),
                    source_quote=lt_term.get("source_quote"),
                    message_vi=(
                        f"thời gian giao dữ liệu {eff_data_lt} ngày lệch hợp đồng "
                        f"{contract_lt} ngày, áp dụng {lead_time_used} ngày"
                    ),
                )
            )

    # Q6: DISCOUNT_TIER (không tăng số lượng để đạt bậc; giá trần đã so với đơn giá trước chiết khấu)
    discount_terms = sorted(
        by_type.get("DISCOUNT_TIER") or [],
        key=lambda t: int(t.get("min_qty") or 0),
        reverse=True,
    )
    discount_pct: Union[int, float] = 0
    discount_source = "NONE"
    discount_clause: Optional[str] = None
    if discount_terms:
        matched_tier = next(
            (t for t in discount_terms if qty_int >= int(t.get("min_qty") or 0)),
            None,
        )
        if matched_tier is not None:
            discount_pct = matched_tier["value_num"]
            discount_source = "CONTRACT"
            c_no_t = matched_tier.get("clause_no")
            ctr_no_t = matched_tier.get("contract_no")
            if c_no_t and ctr_no_t:
                discount_clause = f"khoản {c_no_t} {ctr_no_t}"
            elif ctr_no_t:
                discount_clause = str(ctr_no_t)
            checks.append(
                _make_check(
                    code="DISCOUNT_TIER_APPLIED",
                    severity="INFO",
                    contract_value=discount_pct,
                    actual_value=qty_int,
                    unit="%",
                    contract_no=matched_tier["contract_no"],
                    clause_no=matched_tier.get("clause_no"),
                    term_id=matched_tier["id"],
                    source_chunk_id=matched_tier.get("source_chunk_id"),
                    source_quote=matched_tier.get("source_quote"),
                    message_vi=(
                        f"đạt bậc chiết khấu {_fmt_clean_num(discount_pct)}% "
                        f"cho số lượng từ {int(matched_tier['min_qty'])} đv"
                    ),
                )
            )
    elif "DISCOUNT_TIER" in pending_types:
        checks.append(
            _make_check(
                code="TERMS_UNCONFIRMED",
                severity="UNCHECKED",
                unit="%",
                contract_no=primary_contract_no,
                message_vi="chưa kiểm tra được bậc chiết khấu do điều khoản chưa được xác nhận",
            )
        )

    # Tổng tính từ đơn giá gốc (base_unit_price) nên có thể lệch vài xu so với qty × net_unit_price
    total_before = round(qty_int * u_price, 2)
    total_after = round(total_before * (1.0 - float(discount_pct) / 100.0), 2)

    return {
        "status": _compute_overall_status(checks),
        "contract_no": primary_contract_no,
        "checks": checks,
        "moq_used": moq_used,
        "lead_time_used": lead_time_used,
        "discount_source": discount_source,
        "discount_pct": discount_pct,
        "discount_clause": discount_clause,
        "total_before_discount": total_before,
        "total_after_discount": total_after,
    }


def get_supplier_compliance_summary(
    conn: Any,
    supplier_id: int,
    as_of: Optional[Union[dt.date, str]] = None,
) -> Optional[Dict[str, Any]]:
    """Tổng hợp trạng thái tuân thủ hợp đồng của một nhà cung cấp tại as_of (S4.1, S4.2)."""
    ref_date = _parse_as_of(as_of)
    sup_rows = query_rows(
        conn,
        "SELECT id, code, name, category, lead_time_days, moq FROM suppliers WHERE id = %(sid)s",
        {"sid": int(supplier_id)},
    )
    if not sup_rows:
        return None
    sup = sup_rows[0]

    eff = get_supplier_effective_terms(int(supplier_id), as_of=ref_date, conn=conn)
    active_contracts = eff.get("active_contracts") or []
    confirmed_terms = eff.get("terms") or []
    no_history = not supplier_has_history(conn, int(supplier_id))
    q_info = get_quarterly_on_time_rate(conn, int(supplier_id), ref_date)

    flags: List[str] = []

    def _add_flag(code: str) -> None:
        if code not in flags:
            flags.append(code)

    if not active_contracts:
        _add_flag("NO_ACTIVE_CONTRACT")
        no_contract_chk = _no_active_contract_check(conn, int(supplier_id), ref_date)
        return {
            "supplier": {
                "id": int(sup["id"]),
                "code": sup["code"],
                "name": sup["name"],
                "category": sup["category"],
                "lead_time_days": int(sup["lead_time_days"]),
                "moq": int(sup["moq"]),
            },
            "as_of": ref_date.isoformat(),
            "active_contract": None,
            "active_contracts": [],
            "terms_summary": {"confirmed_count": 0, "pending_count": 0},
            "on_time_performance": {
                **q_info,
                "committed_rate_pct": None,
                "status": "UNCHECKED",
                "message_vi": no_contract_chk["message_vi"],
            },
            "no_history": no_history,
            "moq_mismatches": [],
            "lead_time_mismatches": [],
            "price_ceiling_violations": [],
            "compliance_flags": flags,
        }

    primary_contract = active_contracts[0]
    base_ids = [int(c["id"]) for c in active_contracts]
    all_active_ids = _active_contract_and_amendment_ids(conn, base_ids, ref_date)
    cnt_rows = query_rows(
        conn,
        """SELECT COUNT(*) FILTER (WHERE status = 'CONFIRMED')::int AS confirmed_count,
                  COUNT(*) FILTER (WHERE status = 'PENDING')::int AS pending_count
           FROM contract_terms
           WHERE contract_id = ANY(%(cids)s)""",
        {"cids": all_active_ids},
    )
    confirmed_cnt = int(cnt_rows[0]["confirmed_count"]) if cnt_rows else 0
    pending_cnt = int(cnt_rows[0]["pending_count"]) if cnt_rows else 0
    if pending_cnt > 0:
        _add_flag("TERMS_UNCONFIRMED")

    by_type: Dict[str, List[Dict[str, Any]]] = {}
    for t in confirmed_terms:
        by_type.setdefault(str(t["term_type"]), []).append(t)

    # Tỉ lệ đúng hạn theo quý so với cam kết
    ot_terms = by_type.get("ON_TIME_RATE_PCT") or []
    ot_committed = ot_terms[0]["value_num"] if ot_terms else None
    if ot_committed is None:
        ot_status = "UNCHECKED"
        ot_msg = "chưa kiểm tra được tỉ lệ giao đúng hạn do điều khoản chưa được xác nhận"
    elif not q_info["available"] or q_info["rate_pct"] is None:
        ot_status = "UNCHECKED"
        ot_msg = f"chưa đủ dữ liệu giao hàng trong quý {q_info['quarter']}"
    elif float(q_info["rate_pct"]) < float(ot_committed) - 1e-9:
        ot_status = "WARN"
        _add_flag("ON_TIME_BELOW_COMMITMENT")
        ot_msg = _format_on_time_message(q_info, ot_committed, below=True)
    else:
        ot_status = "OK"
        ot_msg = _format_on_time_message(q_info, ot_committed, below=False)

    # Báo giá hiện hành tại as_of của NCC (mới nhất theo từng SKU × cửa hàng)
    active_quotes = query_rows(
        conn,
        """SELECT DISTINCT ON (sq.product_id, COALESCE(sq.location_id, 0))
                  sq.id AS quote_id, p.sku_code, l.code AS store_code,
                  sq.base_unit_price, sq.currency, sq.lead_time_days, sq.moq
           FROM supplier_quotes sq
           JOIN products p ON p.id = sq.product_id
           LEFT JOIN locations l ON l.id = sq.location_id
           WHERE sq.supplier_id = %(sid)s
             AND sq.valid_from <= %(as_of)s::date
             AND (sq.valid_to IS NULL OR sq.valid_to >= %(as_of)s::date)
           ORDER BY sq.product_id, COALESCE(sq.location_id, 0), sq.valid_from DESC, sq.id DESC""",
        {"sid": int(supplier_id), "as_of": ref_date},
    )

    # Lệch MOQ (trên hồ sơ NCC và báo giá hiện hành)
    moq_mismatches: List[Dict[str, Any]] = []
    moq_terms = by_type.get("MOQ") or []
    if moq_terms:
        mt = moq_terms[0]
        c_moq = int(round(float(mt["value_num"])))
        if int(sup["moq"]) != c_moq:
            _add_flag("MOQ_MISMATCH")
            moq_mismatches.append(
                {
                    "scope": "supplier",
                    "sku_code": None,
                    "store_code": None,
                    "data_moq": int(sup["moq"]),
                    "contract_moq": c_moq,
                    "moq_used": max(int(sup["moq"]), c_moq),
                    "contract_no": mt["contract_no"],
                    "clause_no": mt.get("clause_no"),
                }
            )
        for q in active_quotes:
            if int(q["moq"]) != c_moq:
                _add_flag("MOQ_MISMATCH")
                moq_mismatches.append(
                    {
                        "scope": "quote",
                        "quote_id": int(q["quote_id"]),
                        "sku_code": q["sku_code"],
                        "store_code": q["store_code"],
                        "data_moq": int(q["moq"]),
                        "contract_moq": c_moq,
                        "moq_used": max(int(q["moq"]), c_moq),
                        "contract_no": mt["contract_no"],
                        "clause_no": mt.get("clause_no"),
                    }
                )

    # Lệch thời gian giao
    lead_time_mismatches: List[Dict[str, Any]] = []
    lt_terms = by_type.get("LEAD_TIME_DAYS") or []
    if lt_terms:
        lt_t = lt_terms[0]
        c_lt = int(round(float(lt_t["value_num"])))
        if int(sup["lead_time_days"]) != c_lt:
            _add_flag("LEAD_TIME_MISMATCH")
            lead_time_mismatches.append(
                {
                    "scope": "supplier",
                    "sku_code": None,
                    "store_code": None,
                    "data_lead_time_days": int(sup["lead_time_days"]),
                    "contract_lead_time_days": c_lt,
                    "lead_time_used": max(int(sup["lead_time_days"]), c_lt),
                    "contract_no": lt_t["contract_no"],
                    "clause_no": lt_t.get("clause_no"),
                }
            )
        for q in active_quotes:
            if int(q["lead_time_days"]) != c_lt:
                _add_flag("LEAD_TIME_MISMATCH")
                lead_time_mismatches.append(
                    {
                        "scope": "quote",
                        "quote_id": int(q["quote_id"]),
                        "sku_code": q["sku_code"],
                        "store_code": q["store_code"],
                        "data_lead_time_days": int(q["lead_time_days"]),
                        "contract_lead_time_days": c_lt,
                        "lead_time_used": max(int(q["lead_time_days"]), c_lt),
                        "contract_no": lt_t["contract_no"],
                        "clause_no": lt_t.get("clause_no"),
                    }
                )

    # Danh sách SKU có báo giá hiện hành vượt giá trần
    price_violations: List[Dict[str, Any]] = []
    price_map: Dict[Tuple[str, str], Dict[str, Any]] = {
        (str(t.get("sku_code") or "").upper(), str(t.get("store_code") or "").upper()): t
        for t in (by_type.get("PRICE_CEILING") or [])
    }
    if price_map:
        for q in active_quotes:
            key = (str(q["sku_code"]).upper(), str(q["store_code"] or "").upper())
            pt = price_map.get(key)
            if pt is None:
                continue
            q_price = round(float(q["base_unit_price"]), 2)
            ceiling = round(float(pt["value_num"]), 2)
            if q_price > ceiling + 1e-9:
                _add_flag("PRICE_ABOVE_CEILING")
                price_violations.append(
                    {
                        "quote_id": int(q["quote_id"]),
                        "sku_code": q["sku_code"],
                        "store_code": q["store_code"],
                        "quote_price": q_price,
                        "ceiling_price": ceiling,
                        "unit": "USD",
                        "contract_no": pt["contract_no"],
                        "clause_no": pt.get("clause_no"),
                        "term_id": pt["id"],
                        "source_chunk_id": pt.get("source_chunk_id"),
                        "source_quote": pt.get("source_quote"),
                        "message_vi": f"đơn giá {_fmt_num(q_price, 2)} USD vượt giá trần {_fmt_num(ceiling, 2)} USD",
                    }
                )

    return {
        "supplier": {
            "id": int(sup["id"]),
            "code": sup["code"],
            "name": sup["name"],
            "category": sup["category"],
            "lead_time_days": int(sup["lead_time_days"]),
            "moq": int(sup["moq"]),
        },
        "as_of": ref_date.isoformat(),
        "active_contract": primary_contract,
        "active_contracts": active_contracts,
        "terms_summary": {
            "confirmed_count": confirmed_cnt,
            "pending_count": pending_cnt,
        },
        "on_time_performance": {
            **q_info,
            "committed_rate_pct": ot_committed,
            "status": ot_status,
            "message_vi": _clean_msg(ot_msg),
        },
        "no_history": no_history,
        "moq_mismatches": moq_mismatches,
        "lead_time_mismatches": lead_time_mismatches,
        "price_ceiling_violations": price_violations,
        "compliance_flags": flags,
    }
