import datetime as dt
import json
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from backend.core.database import execute_sql
from backend.core.security import get_current_user, require_role

router = APIRouter(prefix="/api/requests", tags=["Purchase Requests"])


class ApproveRequest(BaseModel):
    reason: Optional[str] = Field(None, description="Lý do phê duyệt")


class ReasonRequiredRequest(BaseModel):
    reason: str = Field(..., min_length=1, description="Lý do bắt buộc")


def _get_request_or_404(request_id: int) -> Dict[str, Any]:
    rows = execute_sql(
        "SELECT * FROM purchase_requests WHERE id = %(id)s",
        {"id": request_id},
    )
    if not rows:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Không tìm thấy phiếu đề xuất có id={request_id}",
        )
    return rows[0]


def _build_snapshot(req: Dict[str, Any]) -> str:
    lines = execute_sql(
        """SELECT prl.product_id, p.sku_code, prl.supplier_id, prl.qty, prl.unit_price, prl.option_type
           FROM purchase_request_lines prl
           JOIN products p ON prl.product_id = p.id
           WHERE prl.request_id = %(req_id)s""",
        {"req_id": req["id"]},
    )
    snap = {
        "request_id": req["id"],
        "code": req["code"],
        "status_before": req["status"],
        "total_value": float(req["total_value"]) if req.get("total_value") is not None else 0.0,
        "lines": [
            {
                "product_id": l["product_id"],
                "sku_code": l["sku_code"],
                "supplier_id": l["supplier_id"],
                "qty": l["qty"],
                "unit_price": float(l["unit_price"]),
                "option_type": l["option_type"],
            }
            for l in lines
        ],
        "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    return json.dumps(snap)


@router.get("", summary="Lấy danh sách phiếu đề xuất mua hàng")
def list_requests(
    status_filter: Optional[str] = Query(None, alias="status", description="Lọc theo trạng thái"),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    count_rows = execute_sql(
        "SELECT COUNT(*) AS cnt FROM purchase_requests WHERE (%(st)s::text IS NULL OR status = %(st)s)",
        {"st": status_filter},
    )
    total = count_rows[0]["cnt"] if count_rows else 0

    items = execute_sql(
        """SELECT pr.id, pr.code, pr.status, pr.total_value, pr.currency,
                  pr.summary, pr.business_date, pr.recommendation_basis,
                  pr.created_by_run_id, pr.created_at,
                  pr.submitted_at, pr.decided_at,
                  COUNT(prl.id)::int AS lines_count,
                  COALESCE(AVG(prl.confidence), 0)::float AS confidence_avg,
                  COALESCE(BOOL_OR(fr.is_valid = FALSE), FALSE) AS based_on_invalid_forecast
           FROM purchase_requests pr
           LEFT JOIN purchase_request_lines prl ON pr.id = prl.request_id
           LEFT JOIN forecast_runs fr ON fr.id = prl.forecast_run_id
           WHERE (%(st)s::text IS NULL OR pr.status = %(st)s)
           GROUP BY pr.id
           ORDER BY pr.id DESC
           LIMIT %(limit)s OFFSET %(offset)s""",
        {"st": status_filter, "limit": limit, "offset": offset},
    )
    for item in items:
        item["business_date"] = str(item["business_date"]) if item.get("business_date") is not None else None
    return {"total": total, "items": items}


@router.get("/{id}", summary="Lấy chi tiết một phiếu đề xuất mua hàng")
def get_request_detail(
    id: int,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    req = _get_request_or_404(id)

    lines = execute_sql(
        """SELECT prl.id, prl.product_id, prl.location_id, p.sku_code, l.code AS store_code,
                  prl.supplier_id, s.code AS supplier_code, s.name AS supplier_name, prl.option_type,
                  prl.quote_id, sq.valid_from AS quote_valid_from, sq.valid_to AS quote_valid_to,
                  prl.qty, prl.unit_price, prl.line_value,
                  prl.needed_by_date, prl.is_recommended, prl.is_selected,
                  prl.score, prl.confidence, prl.reason, prl.forecast_run_id,
                  se.on_time_rate AS supplier_on_time_rate,
                  se.defect_rate AS supplier_defect_rate,
                  s.lead_time_days AS supplier_lead_time,
                  fr.is_valid AS _forecast_run_is_valid
           FROM purchase_request_lines prl
           JOIN products p ON prl.product_id = p.id
           JOIN locations l ON prl.location_id = l.id
           JOIN suppliers s ON prl.supplier_id = s.id
           LEFT JOIN supplier_quotes sq ON sq.id = prl.quote_id
           LEFT JOIN forecast_runs fr ON fr.id = prl.forecast_run_id
           LEFT JOIN LATERAL (
               SELECT on_time_rate, defect_rate
               FROM supplier_evaluations
               WHERE supplier_id = s.id
               ORDER BY evaluated_at DESC LIMIT 1
           ) se ON TRUE
           WHERE prl.request_id = %(req_id)s
           ORDER BY prl.id ASC""",
        {"req_id": id},
    )
    req_biz_date = req.get("business_date")
    if isinstance(req_biz_date, str):
        req_biz_date = dt.date.fromisoformat(req_biz_date[:10])
    for line in lines:
        line["score"] = float(line["score"]) if line.get("score") is not None else None
        line["expected_delivery_date"] = str(line["needed_by_date"]) if line.get("needed_by_date") is not None else None
        line["needed_by_date_basis"] = "LEAD_TIME"
        if line.get("quote_id") is None:
            line["quote_id"] = None
            line["quote_valid_from"] = None
            line["quote_valid_to"] = None
            line["quote_is_stale"] = None
        else:
            vf = line.get("quote_valid_from")
            vt = line.get("quote_valid_to")
            vt_date = dt.date.fromisoformat(str(vt)[:10]) if vt is not None else None
            line["quote_valid_from"] = str(vf) if vf is not None else None
            line["quote_valid_to"] = str(vt) if vt is not None else None
            line["quote_is_stale"] = bool(
                vt_date is not None and req_biz_date is not None and vt_date < req_biz_date
            )

    decisions = execute_sql(
        """SELECT rd.id, rd.actor_id, u.email AS actor_email, rd.action,
                  rd.reason, rd.created_at
           FROM request_decisions rd
           JOIN users u ON rd.actor_id = u.id
           WHERE rd.request_id = %(req_id)s
           ORDER BY rd.created_at ASC""",
        {"req_id": id},
    )

    res = dict(req)
    res["agent_note"] = req.get("agent_note")
    biz_d = req.get("business_date")
    res["business_date"] = str(biz_d) if biz_d is not None else None
    stockout_est = req.get("stockout_date_estimate")
    res["stockout_date_estimate"] = str(stockout_est) if stockout_est is not None else None
    res["recommendation_basis"] = req.get("recommendation_basis")
    res["recommendation_reason"] = req.get("recommendation_reason")
    raw_order_plan = req.get("order_plan")
    if isinstance(raw_order_plan, str):
        try:
            raw_order_plan = json.loads(raw_order_plan)
        except Exception:
            raw_order_plan = None
    res["order_plan"] = raw_order_plan
    res["based_on_invalid_forecast"] = any(line.pop("_forecast_run_is_valid", None) is False for line in lines)
    res["lines"] = lines
    res["decisions"] = decisions

    # A5: Đính kèm agent_trace theo quyền xem phiếu, không phụ thuộc quyền xem phiên hay trạng thái xóa mềm
    created_run_id = req.get("created_by_run_id")
    if created_run_id is not None:
        run_rows = execute_sql(
            "SELECT id, final_answer FROM agent_runs WHERE id = %(rid)s",
            {"rid": int(created_run_id)},
        )
        if run_rows:
            tcalls = execute_sql(
                """SELECT seq, tool_name, arguments, result
                   FROM agent_tool_calls
                   WHERE run_id = %(rid)s
                     AND tool_name IN ('get_forecasts_summary', 'evaluate_supplier_options')
                   ORDER BY seq ASC""",
                {"rid": int(created_run_id)},
            )
            for tc in tcalls:
                for field_name in ("arguments", "result"):
                    if isinstance(tc.get(field_name), str):
                        try:
                            tc[field_name] = json.loads(tc[field_name])
                        except Exception:
                            pass
            fc_tc = next((tc for tc in tcalls if tc["tool_name"] == "get_forecasts_summary"), None)
            ev_tc = next((tc for tc in tcalls if tc["tool_name"] == "evaluate_supplier_options"), None)
            res["agent_trace"] = {
                "agent_run_id": int(created_run_id),
                "final_answer": run_rows[0].get("final_answer"),
                "tool_calls": tcalls,
                "get_forecasts_summary": (
                    {"arguments": fc_tc["arguments"], "result": fc_tc["result"]} if fc_tc else None
                ),
                "evaluate_supplier_options": (
                    {"arguments": ev_tc["arguments"], "result": ev_tc["result"]} if ev_tc else None
                ),
            }
        else:
            res["agent_trace"] = None
    else:
        res["agent_trace"] = None

    return res


@router.post("/{id}/submit", summary="Gửi duyệt phiếu đề xuất (DRAFT -> PENDING_APPROVAL)")
def submit_request(
    id: int,
    current_user: Dict[str, Any] = Depends(require_role("PURCHASER", "MANAGER", "ADMIN")),
):
    req = _get_request_or_404(id)
    if req["status"] != "DRAFT":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Chỉ phiếu ở trạng thái DRAFT mới có thể gửi duyệt (trạng thái hiện tại: {req['status']})",
        )

    snap_json = _build_snapshot(req)
    now = dt.datetime.now(dt.timezone.utc)

    execute_sql(
        """UPDATE purchase_requests
           SET status = 'PENDING_APPROVAL', submitted_at = %(now)s
           WHERE id = %(id)s""",
        {"now": now, "id": id},
    )

    execute_sql(
        """INSERT INTO request_decisions (request_id, actor_id, action, reason, snapshot, created_at)
           VALUES (%(req_id)s, %(actor_id)s, 'SUBMIT', NULL, %(snap)s::jsonb, %(now)s)""",
        {
            "req_id": id,
            "actor_id": current_user["id"],
            "snap": snap_json,
            "now": now,
        },
    )

    return {
        "id": req["id"],
        "code": req["code"],
        "status": "PENDING_APPROVAL",
        "submitted_at": now,
    }


@router.post("/{id}/approve", summary="Phê duyệt phiếu đề xuất (PENDING_APPROVAL -> APPROVED)")
def approve_request(
    id: int,
    body: ApproveRequest = ApproveRequest(),
    current_user: Dict[str, Any] = Depends(require_role("MANAGER", "ADMIN")),
):
    req = _get_request_or_404(id)
    if req["status"] != "PENDING_APPROVAL":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Chỉ phiếu ở trạng thái PENDING_APPROVAL mới có thể phê duyệt (trạng thái hiện tại: {req['status']})",
        )

    snap_json = _build_snapshot(req)
    now = dt.datetime.now(dt.timezone.utc)

    execute_sql(
        """UPDATE purchase_requests
           SET status = 'APPROVED', decided_at = %(now)s, decided_by = %(actor_id)s
           WHERE id = %(id)s""",
        {"now": now, "actor_id": current_user["id"], "id": id},
    )

    execute_sql(
        """INSERT INTO request_decisions (request_id, actor_id, action, reason, snapshot, created_at)
           VALUES (%(req_id)s, %(actor_id)s, 'APPROVE', %(reason)s, %(snap)s::jsonb, %(now)s)""",
        {
            "req_id": id,
            "actor_id": current_user["id"],
            "reason": body.reason,
            "snap": snap_json,
            "now": now,
        },
    )

    return {
        "id": req["id"],
        "code": req["code"],
        "status": "APPROVED",
        "decided_at": now,
    }


@router.post("/{id}/reject", summary="Từ chối phiếu đề xuất (PENDING_APPROVAL -> REJECTED)")
def reject_request(
    id: int,
    body: ReasonRequiredRequest,
    current_user: Dict[str, Any] = Depends(require_role("MANAGER", "ADMIN")),
):
    if not body.reason or not body.reason.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Lý do từ chối là bắt buộc",
        )

    req = _get_request_or_404(id)
    if req["status"] != "PENDING_APPROVAL":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Chỉ phiếu ở trạng thái PENDING_APPROVAL mới có thể từ chối (trạng thái hiện tại: {req['status']})",
        )

    snap_json = _build_snapshot(req)
    now = dt.datetime.now(dt.timezone.utc)

    execute_sql(
        """UPDATE purchase_requests
           SET status = 'REJECTED', decided_at = %(now)s, decided_by = %(actor_id)s
           WHERE id = %(id)s""",
        {"now": now, "actor_id": current_user["id"], "id": id},
    )

    execute_sql(
        """INSERT INTO request_decisions (request_id, actor_id, action, reason, snapshot, created_at)
           VALUES (%(req_id)s, %(actor_id)s, 'REJECT', %(reason)s, %(snap)s::jsonb, %(now)s)""",
        {
            "req_id": id,
            "actor_id": current_user["id"],
            "reason": body.reason.strip(),
            "snap": snap_json,
            "now": now,
        },
    )

    return {
        "id": req["id"],
        "code": req["code"],
        "status": "REJECTED",
        "decided_at": now,
    }


@router.post("/{id}/revise", summary="Yêu cầu sửa đổi phiếu (PENDING_APPROVAL -> DRAFT)")
def revise_request(
    id: int,
    body: ReasonRequiredRequest,
    current_user: Dict[str, Any] = Depends(require_role("MANAGER", "ADMIN")),
):
    if not body.reason or not body.reason.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Lý do yêu cầu sửa đổi là bắt buộc",
        )

    req = _get_request_or_404(id)
    if req["status"] != "PENDING_APPROVAL":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Chỉ phiếu ở trạng thái PENDING_APPROVAL mới có thể yêu cầu sửa đổi (trạng thái hiện tại: {req['status']})",
        )

    snap_json = _build_snapshot(req)
    now = dt.datetime.now(dt.timezone.utc)

    execute_sql(
        "UPDATE purchase_requests SET status = 'DRAFT' WHERE id = %(id)s",
        {"id": id},
    )

    execute_sql(
        """INSERT INTO request_decisions (request_id, actor_id, action, reason, snapshot, created_at)
           VALUES (%(req_id)s, %(actor_id)s, 'REQUEST_CHANGES', %(reason)s, %(snap)s::jsonb, %(now)s)""",
        {
            "req_id": id,
            "actor_id": current_user["id"],
            "reason": body.reason.strip(),
            "snap": snap_json,
            "now": now,
        },
    )

    return {
        "id": req["id"],
        "code": req["code"],
        "status": "DRAFT",
    }


@router.get("/{id}/decisions", summary="Lấy lịch sử quyết định của phiếu")
def get_request_decisions(
    id: int,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    _get_request_or_404(id)
    rows = execute_sql(
        """SELECT rd.id, rd.action, rd.reason,
                  u.email AS actor_email, u.role AS actor_role,
                  rd.created_at, rd.snapshot
           FROM request_decisions rd
           JOIN users u ON rd.actor_id = u.id
           WHERE rd.request_id = %(req_id)s
           ORDER BY rd.created_at ASC""",
        {"req_id": id},
    )
    return rows

