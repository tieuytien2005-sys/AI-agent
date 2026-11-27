"""
Migration dữ liệu idempotent (2026112602):
- Thêm cột inventory_policies.lead_time_days và bảng log inventory_policy_changes.
- Đồng bộ thời gian giao hàng trong inventory_policies khớp báo giá hiệu lực của NCC mặc định.

Chạy:
  python db/migrations/2026112602_sync_policy_lead_time.py --business-date 2016-05-22
"""
import argparse
import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.core.lead_time import sync_policy_lead_times  # noqa: E402


def run_migration(business_date: str | None = None) -> dict:
    return sync_policy_lead_times(business_date=business_date)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--business-date", default=None, help="Ngày nghiệp vụ (YYYY-MM-DD), mặc định theo hệ thống")
    args = ap.parse_args()
    res = run_migration(business_date=args.business_date)
    print(json.dumps(res, ensure_ascii=False, indent=2))
