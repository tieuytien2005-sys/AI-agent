import datetime as dt
import json
from typing import Optional, List, Dict, Any
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from backend.core.database import execute_sql
from backend.core.security import get_current_user
from backend.agent.orchestrator import run_agent, _ensure_agent_runs_columns

router = APIRouter(prefix="/api/agent", tags=["AI Procurement Agent"])

_VN_TZ = dt.timezone(dt.timedelta(hours=7))


def _to_vn_iso(val: Any) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, dt.datetime):
        if val.tzinfo is None:
            val = val.replace(tzinfo=dt.timezone.utc)
        return val.astimezone(_VN_TZ).isoformat()
    return str(val)


def _write_run_audit(user_id: int, action: str, run_id: int, before_data: Optional[Dict[str, Any]], after_data: Optional[Dict[str, Any]]) -> None:
    execute_sql(
        """INSERT INTO audit_logs (actor_type, actor_id, action, entity, entity_id, before_data, after_data)
           VALUES ('USER', %(uid)s, %(action)s, 'agent_runs', %(eid)s, %(before)s::jsonb, %(after)s::jsonb)""",
        {
            "uid": user_id,
            "action": action,
            "eid": run_id,
            "before": json.dumps(before_data, default=str) if before_data is not None else None,
            "after": json.dumps(after_data, default=str) if after_data is not None else None,
        },
    )


class AgentRunRequest(BaseModel):
    prompt: str = Field(..., description="Yêu cầu từ người dùng hoặc quản lý mua hàng")
    user_id: Optional[int] = Field(None, description="Bỏ qua: hệ thống luôn ghi theo người dùng hiện tại")


class AgentRunResponse(BaseModel):
    run_id: int
    status: str
    business_date: Optional[str] = None
    response: str
    error_message: Optional[str] = None
    final_answer: Optional[str] = None
    final_answer_raw: Optional[str] = None
    final_answer_slots_used: List[str] = Field(default_factory=list)
    final_answer_rewrites: int = 0
    final_answer_validation_errors: List[str] = Field(default_factory=list)
    final_answer_source: Optional[str] = None
    final_answer_unverified_numbers: List[float] = Field(default_factory=list)
    final_answer_normalized: bool = False
    final_answer_normalized_tokens: List[Dict[str, str]] = Field(default_factory=list)
    citations: List[Dict[str, Any]] = Field(default_factory=list)
    purchase_request_code: Optional[str] = None
    purchase_request_skipped_reason: Optional[str] = None
    tool_calls_count: Optional[int] = 0
    timed_out: bool = False
    timeout_stage: Optional[str] = None
    duration_ms: Optional[int] = None


@router.post("/run", response_model=AgentRunResponse, summary="Kích hoạt Agent xử lý yêu cầu")
def trigger_agent(
    req: AgentRunRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """
    Kích hoạt AI Procurement Agent với mô hình Qwen 2.5 local qua Ollama.
    Luôn ghi nhận triggered_by = current_user['id'].
    """
    try:
        result = run_agent(
            prompt=req.prompt,
            user_id=current_user["id"],
            user_role=current_user.get("role"),
        )
        return result
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi khi thực thi Agent: {str(e)}"
        )


@router.get("/runs/{run_id}", summary="Lấy chi tiết một phiên chạy của Agent kèm vết gọi tool")
def get_agent_run_detail(
    run_id: int,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """
    Chỉ chủ phiên mới xem được phiên chưa bị ẩn; mọi trường hợp khác trả 404.
    """
    _ensure_agent_runs_columns()
    run_rows = execute_sql(
        """SELECT ar.*, pr.code AS pr_code, pr.id AS pr_id
           FROM agent_runs ar
           LEFT JOIN LATERAL (
               SELECT id, code FROM purchase_requests
               WHERE created_by_run_id = ar.id
               ORDER BY id DESC LIMIT 1
           ) pr ON TRUE
           WHERE ar.id = %(run_id)s""",
        {"run_id": run_id}
    )
    if (
        not run_rows
        or run_rows[0].get("triggered_by") != current_user["id"]
        or run_rows[0].get("deleted_at") is not None
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Không tìm thấy phiên chạy agent với run_id={run_id}"
        )
    run_info = run_rows[0]
    pr_code = run_info.pop("pr_code", None)
    pr_id = run_info.pop("pr_id", None)

    if run_info.get("output_summary") and isinstance(run_info["output_summary"], str):
        try:
            run_info["output_summary"] = json.loads(run_info["output_summary"])
        except Exception:
            pass

    skipped_reason = None
    error_message = None
    if isinstance(run_info.get("output_summary"), dict):
        out_sum = run_info["output_summary"]
        if not pr_code:
            pr_code = (out_sum.get("summary") or {}).get("purchase_request_code")
        if run_info.get("status") == "FAILED":
            error_message = out_sum.get("error_message") or out_sum.get("error")
        skipped_reason = (
            out_sum.get("purchase_request_skipped_reason")
            or (out_sum.get("summary") or {}).get("purchase_request_skipped_reason")
        )
        if not skipped_reason and not pr_code:
            lims = out_sum.get("limitations_and_skipped_checks") or {}
            if isinstance(lims, dict) and lims.get("purchase_request_skipped"):
                skipped_reason = str(lims["purchase_request_skipped"]).replace("Không lập phiếu: ", "")
            else:
                skipped_reason = "Phiên kết thúc mà chưa gọi create_purchase_request"

    run_info["purchase_request_code"] = pr_code
    if pr_id is not None:
        run_info["request_id"] = pr_id
    run_info["purchase_request_skipped_reason"] = skipped_reason
    run_info["error_message"] = error_message
    run_info["timed_out"] = bool(run_info.get("timed_out", False))
    run_info["timeout_stage"] = run_info.get("timeout_stage")
    run_info["duration_ms"] = run_info.get("duration_ms")
    run_info["started_at"] = _to_vn_iso(run_info.get("started_at"))
    run_info["finished_at"] = _to_vn_iso(run_info.get("finished_at"))

    snap = run_info.get("input_snapshot")
    if isinstance(snap, str):
        try:
            snap = json.loads(snap)
            run_info["input_snapshot"] = snap
        except Exception:
            pass
    run_info["prompt"] = snap.get("prompt") if isinstance(snap, dict) else None
    run_info["business_date"] = str(run_info["business_date"]) if run_info.get("business_date") is not None else None
    unverified = run_info.get("final_answer_unverified_numbers")
    if isinstance(unverified, str):
        try:
            unverified = json.loads(unverified)
        except Exception:
            unverified = []
    run_info["final_answer_unverified_numbers"] = unverified if isinstance(unverified, list) else ([] if run_info.get("final_answer") else None)
    for jfield in ("final_answer_slots_used", "final_answer_validation_errors", "citations"):
        val = run_info.get(jfield)
        if isinstance(val, str):
            try:
                val = json.loads(val)
            except Exception:
                val = []
        run_info[jfield] = val if isinstance(val, list) else []
    run_info["final_answer_rewrites"] = int(run_info.get("final_answer_rewrites") or 0)

    tcall_rows = execute_sql(
        """SELECT seq, tool_name, arguments, result, error, duration_ms, created_at
           FROM agent_tool_calls
           WHERE run_id = %(run_id)s
           ORDER BY seq ASC""",
        {"run_id": run_id}
    )
    for t in tcall_rows:
        for f in ["arguments", "result"]:
            if t.get(f) and isinstance(t[f], str):
                try:
                    t[f] = json.loads(t[f])
                except Exception:
                    pass
        if t.get("error") and isinstance(t.get("result"), dict) and t["result"].get("message_vi"):
            t["error_code"] = t["error"]
            t["error"] = str(t["result"]["message_vi"])

    run_info["tool_calls"] = tcall_rows
    return run_info


@router.get("/runs", summary="Lấy danh sách lịch sử phiên chạy Agent của người dùng hiện tại")
def list_agent_runs(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """
    Chỉ trả các phiên có triggered_by = current_user['id'] và deleted_at IS NULL.
    Sắp xếp theo started_at giảm dần (giờ Việt Nam).
    """
    _ensure_agent_runs_columns()
    uid = current_user["id"]
    total_rows = execute_sql(
        """SELECT COUNT(*)::int AS cnt
           FROM agent_runs
           WHERE triggered_by = %(uid)s AND deleted_at IS NULL""",
        {"uid": uid},
    )
    total = total_rows[0]["cnt"] if total_rows else 0

    rows = execute_sql(
        """SELECT ar.id, ar.trigger_type, ar.triggered_by, ar.model_name, ar.status, ar.business_date,
                  ar.input_snapshot, ar.output_summary, ar.final_answer, ar.final_answer_source,
                  ar.final_answer_raw, ar.final_answer_slots_used, ar.final_answer_rewrites,
                  ar.final_answer_validation_errors,
                  ar.timed_out, ar.timeout_stage, ar.duration_ms,
                  ar.tokens_in, ar.tokens_out, ar.started_at, ar.finished_at,
                  pr.code AS pr_code, pr.id AS pr_id
           FROM agent_runs ar
           LEFT JOIN LATERAL (
               SELECT id, code FROM purchase_requests
               WHERE created_by_run_id = ar.id
               ORDER BY id DESC LIMIT 1
           ) pr ON TRUE
           WHERE ar.triggered_by = %(uid)s AND ar.deleted_at IS NULL
           ORDER BY ar.started_at DESC, ar.id DESC
           LIMIT %(limit)s OFFSET %(offset)s""",
        {"uid": uid, "limit": limit, "offset": offset}
    )
    for r in rows:
        snap = r.get("input_snapshot")
        if isinstance(snap, str):
            try:
                snap = json.loads(snap)
                r["input_snapshot"] = snap
            except Exception:
                pass
        out_sum = r.pop("output_summary", None)
        if isinstance(out_sum, str):
            try:
                out_sum = json.loads(out_sum)
            except Exception:
                out_sum = None

        pr_code = r.pop("pr_code", None)
        pr_id = r.pop("pr_id", None)
        if not pr_code and isinstance(out_sum, dict):
            pr_code = (out_sum.get("summary") or {}).get("purchase_request_code")

        r["purchase_request_code"] = pr_code
        if pr_id is not None:
            r["request_id"] = pr_id
        r["error_message"] = (
            (out_sum.get("error_message") or out_sum.get("error"))
            if r.get("status") == "FAILED" and isinstance(out_sum, dict)
            else None
        )
        r["timed_out"] = bool(r.get("timed_out", False))
        r["timeout_stage"] = r.get("timeout_stage")
        r["duration_ms"] = r.get("duration_ms")
        raw_prompt = snap.get("prompt") if isinstance(snap, dict) else None
        r["prompt"] = (raw_prompt.strip()[:120] if isinstance(raw_prompt, str) and raw_prompt.strip() else raw_prompt)
        r["business_date"] = str(r["business_date"]) if r.get("business_date") is not None else None
        r["started_at"] = _to_vn_iso(r.get("started_at"))
        r["finished_at"] = _to_vn_iso(r.get("finished_at"))
        fa = r.pop("final_answer", None)
        r["final_answer_preview"] = (fa.strip()[:160] if isinstance(fa, str) and fa.strip() else None)
        for jfield in ("final_answer_slots_used", "final_answer_validation_errors"):
            val = r.get(jfield)
            if isinstance(val, str):
                try:
                    val = json.loads(val)
                except Exception:
                    val = []
            r[jfield] = val if isinstance(val, list) else []
        r["final_answer_rewrites"] = int(r.get("final_answer_rewrites") or 0)

    return {"total": total, "items": rows, "count": len(rows), "runs": rows}


@router.delete("/runs/{run_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Ẩn một phiên khỏi lịch sử của người gọi")
def soft_delete_agent_run(
    run_id: int,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    _ensure_agent_runs_columns()
    uid = current_user["id"]
    rows = execute_sql(
        "SELECT id, triggered_by, status, deleted_at FROM agent_runs WHERE id = %(id)s",
        {"id": run_id},
    )
    if not rows or rows[0].get("triggered_by") != uid or rows[0].get("deleted_at") is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Không tìm thấy phiên chạy agent với run_id={run_id}",
        )
    if rows[0].get("status") == "RUNNING":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Phiên đang chạy, chưa hoàn tất nên không thể ẩn khỏi lịch sử.",
        )

    now = dt.datetime.now(dt.timezone.utc)
    execute_sql(
        """UPDATE agent_runs
           SET deleted_at = %(now)s, deleted_by = %(uid)s
           WHERE id = %(id)s""",
        {"now": now, "uid": uid, "id": run_id},
    )
    _write_run_audit(
        user_id=uid,
        action="AGENT_RUN_HIDE",
        run_id=run_id,
        before_data={"deleted_at": None, "deleted_by": None},
        after_data={"deleted_at": now.isoformat(), "deleted_by": uid},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/runs", summary="Ẩn toàn bộ lịch sử phiên của chính người gọi")
def soft_delete_all_own_agent_runs(
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    _ensure_agent_runs_columns()
    uid = current_user["id"]
    running = execute_sql(
        """SELECT id FROM agent_runs
           WHERE triggered_by = %(uid)s AND deleted_at IS NULL AND status = 'RUNNING'
           LIMIT 1""",
        {"uid": uid},
    )
    if running:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Bạn đang có phiên Agent chưa hoàn tất, không thể ẩn lịch sử lúc này.",
        )

    now = dt.datetime.now(dt.timezone.utc)
    hidden_rows = execute_sql(
        """UPDATE agent_runs
           SET deleted_at = %(now)s, deleted_by = %(uid)s
           WHERE triggered_by = %(uid)s AND deleted_at IS NULL
           RETURNING id""",
        {"now": now, "uid": uid},
    )
    for r in hidden_rows:
        _write_run_audit(
            user_id=uid,
            action="AGENT_RUN_HIDE",
            run_id=r["id"],
            before_data={"deleted_at": None, "deleted_by": None},
            after_data={"deleted_at": now.isoformat(), "deleted_by": uid, "bulk": True},
        )
    return {"hidden": len(hidden_rows)}


@router.post("/runs/{run_id}/restore", summary="Khôi phục một phiên đã ẩn của chính người gọi")
def restore_agent_run(
    run_id: int,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    _ensure_agent_runs_columns()
    uid = current_user["id"]
    rows = execute_sql(
        "SELECT id, triggered_by, deleted_at, deleted_by FROM agent_runs WHERE id = %(id)s",
        {"id": run_id},
    )
    if not rows or rows[0].get("triggered_by") != uid or rows[0].get("deleted_at") is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Không tìm thấy phiên đã ẩn với run_id={run_id}",
        )

    prev_deleted_at = rows[0].get("deleted_at")
    prev_deleted_by = rows[0].get("deleted_by")
    execute_sql(
        """UPDATE agent_runs
           SET deleted_at = NULL, deleted_by = NULL
           WHERE id = %(id)s""",
        {"id": run_id},
    )
    _write_run_audit(
        user_id=uid,
        action="AGENT_RUN_RESTORE",
        run_id=run_id,
        before_data={"deleted_at": str(prev_deleted_at), "deleted_by": prev_deleted_by},
        after_data={"deleted_at": None, "deleted_by": None},
    )
    return {"id": run_id, "restored": True}
