"""API quản trị cấu hình nghiệp vụ (S4): GET/PUT /api/settings, preview, reset, history."""
from __future__ import annotations

from typing import Any, Dict, List, Union
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from backend.core.security import require_role
from backend.core.settings import (
    DEFAULT_SETTINGS,
    SPEC_BY_KEY,
    apply_settings_update,
    get_all_settings_metadata,
    get_settings_history,
    preview_settings_impact,
    validate_reason_length,
    validate_settings_changes,
)

router = APIRouter(prefix="/api/settings", tags=["System Settings"])


class SettingsPreviewRequest(BaseModel):
    changes: Dict[str, Any] = Field(default_factory=dict, description="Bản đồ {key: value} cần xem trước")


class SettingsUpdateRequest(BaseModel):
    changes: Dict[str, Any] = Field(..., description="Bản đồ {key: value} cần lưu")
    reason: str = Field(..., description="Lý do thay đổi cấu hình (bắt buộc)")
    rescan: bool = Field(False, description="Quét lại cảnh báo ngay sau khi lưu")


class SettingsResetRequest(BaseModel):
    keys: Union[str, List[str]] = Field("ALL", description="Danh sách khóa cần khôi phục hoặc 'ALL'")
    reason: str = Field(..., description="Lý do khôi phục mặc định (bắt buộc)")
    rescan: bool = Field(False, description="Quét lại cảnh báo ngay sau khi khôi phục")


@router.get("", summary="Lấy toàn bộ thông số cấu hình nghiệp vụ và thông tin hệ thống chỉ xem")
def read_settings(
    current_user: Dict[str, Any] = Depends(require_role("ADMIN", "MANAGER")),
):
    return get_all_settings_metadata()


@router.post("/preview", summary="Xem trước ảnh hưởng tới cảnh báo khi đổi cấu hình (không ghi DB)")
def preview_settings(
    body: SettingsPreviewRequest,
    current_user: Dict[str, Any] = Depends(require_role("ADMIN")),
):
    normalized, errors = validate_settings_changes(body.changes)
    if errors:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": "Giá trị cấu hình không hợp lệ.", "errors": errors},
        )
    return preview_settings_impact(normalized)


@router.put("", summary="Lưu thay đổi cấu hình nghiệp vụ (tạo phiên bản mới)")
def update_settings(
    body: SettingsUpdateRequest,
    current_user: Dict[str, Any] = Depends(require_role("ADMIN")),
):
    if not body.changes:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": "Chưa có thông số nào cần thay đổi.", "errors": {}},
        )
    normalized, errors = validate_settings_changes(body.changes)
    clean_reason, reason_err = validate_reason_length(body.reason)
    if reason_err:
        errors["reason"] = reason_err
    if errors:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": "Dữ liệu cấu hình không hợp lệ.", "errors": errors},
        )
    return apply_settings_update(
        normalized_changes=normalized,
        reason=clean_reason,
        actor_id=current_user.get("id"),
        rescan=bool(body.rescan),
        audit_action="SETTINGS_UPDATE",
    )


@router.post("/reset", summary="Khôi phục mặc định cho một số khóa hoặc toàn bộ cấu hình")
def reset_settings(
    body: SettingsResetRequest,
    current_user: Dict[str, Any] = Depends(require_role("ADMIN")),
):
    if isinstance(body.keys, str):
        if body.keys.strip().upper() != "ALL":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"message": "Tham số keys phải là danh sách khóa hoặc 'ALL'.", "errors": {"keys": "Giá trị không hợp lệ."}},
            )
        target_keys = list(DEFAULT_SETTINGS.keys())
    else:
        target_keys = [str(k) for k in body.keys]
        unknown = [k for k in target_keys if k not in SPEC_BY_KEY]
        if not target_keys or unknown:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "message": "Danh sách khóa cần khôi phục không hợp lệ.",
                    "errors": {k: "Khóa cấu hình không tồn tại." for k in unknown} or {"keys": "Danh sách rỗng."},
                },
            )

    reset_changes = {k: DEFAULT_SETTINGS[k] for k in target_keys}
    normalized, errors = validate_settings_changes(reset_changes)
    clean_reason, reason_err = validate_reason_length(body.reason)
    if reason_err:
        errors["reason"] = reason_err
    if errors:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": "Không thể khôi phục mặc định.", "errors": errors},
        )
    return apply_settings_update(
        normalized_changes=normalized,
        reason=clean_reason,
        actor_id=current_user.get("id"),
        rescan=bool(body.rescan),
        audit_action="SETTINGS_RESET",
    )


@router.get("/history", summary="Lịch sử phiên bản cấu hình")
def read_settings_history(
    limit: int = Query(50, ge=1, le=200),
    current_user: Dict[str, Any] = Depends(require_role("ADMIN", "MANAGER")),
):
    items = get_settings_history(limit=limit)
    return {"total": len(items), "items": items}
