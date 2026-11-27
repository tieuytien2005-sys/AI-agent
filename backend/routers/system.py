from typing import Any, Dict, Optional
from fastapi import APIRouter, Depends, Query, Request

from backend.core.business_date import get_business_context
from backend.core.lead_time import check_policy_consistency
from backend.core.security import get_current_user, require_role

router = APIRouter(prefix="/api/system", tags=["System"])


@router.get("/business-date", summary="Lấy ngữ cảnh ngày nghiệp vụ hiện hành")
def read_business_date(
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    # Cache theo từng request để không truy vấn lặp trong cùng request, không cache toàn cục
    cached = getattr(request.state, "business_context", None)
    if cached is None:
        cached = get_business_context()
        request.state.business_context = cached
    return cached


@router.get("/policy-consistency", summary="Kiểm tra nhất quán thời gian giao giữa chính sách tồn kho và báo giá hiệu lực")
def read_policy_consistency(
    business_date: Optional[str] = Query(None, description="Ngày nghiệp vụ YYYY-MM-DD (mặc định ngày nghiệp vụ hiện hành)"),
    current_user: Dict[str, Any] = Depends(require_role("ADMIN", "MANAGER")),
):
    eff_date = business_date or get_business_context()["business_date"]
    issues = check_policy_consistency(eff_date)
    return {
        "business_date": eff_date,
        "consistent": len(issues) == 0,
        "inconsistent_count": len(issues),
        "issues": issues,
    }
