"""
Migration dữ liệu idempotent (2026112603):
- A1: Đổi nhà cung cấp mặc định bị lấn át sang NCC điểm tổng hợp cao nhất và đồng bộ lead_time_days.
- A2: Kiểm tra tỉ lệ rẻ nhất của SUP_*_CHEAP tại ngày nghiệp vụ và đổi tên NCC gây hiểu nhầm.

Chạy:
  python db/migrations/2026112603_replace_dominated_default_supplier.py --business-date 2016-05-22
"""
import argparse
import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.core.lead_time import (  # noqa: E402
    rename_misleading_cheap_suppliers,
    replace_dominated_default_suppliers,
)


def run_migration(business_date: str | None = None, rename_suppliers: bool = True) -> dict:
    dom_res = replace_dominated_default_suppliers(business_date=business_date)
    ren_res = rename_misleading_cheap_suppliers(business_date=business_date) if rename_suppliers else None
    return {"dominance": dom_res, "supplier_rename": ren_res}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--business-date", default=None, help="Ngày nghiệp vụ (YYYY-MM-DD), mặc định theo hệ thống")
    ap.add_argument("--skip-rename", action="store_true", help="Chỉ chạy bước A1, bỏ qua bước A2")
    args = ap.parse_args()
    res = run_migration(business_date=args.business_date, rename_suppliers=not args.skip_rename)
    print(json.dumps(res, ensure_ascii=False, indent=2))
