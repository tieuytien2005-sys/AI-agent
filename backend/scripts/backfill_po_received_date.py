"""
Điền purchase_orders.received_date từ procurement_data/purchase_orders.csv (RAG 3B — 0.1).
Chạy được nhiều lần (idempotent), chỉ cập nhật dòng RECEIVED khớp po_number = POS-{i:05d}.

Cách dùng:
    python backend/scripts/backfill_po_received_date.py --dry-run
    python backend/scripts/backfill_po_received_date.py
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.core.database import execute_sql, get_db, text

DEFAULT_CSV_PATH = ROOT_DIR / "procurement_data" / "purchase_orders.csv"


def _load_expected_received_dates(csv_path: Path) -> Dict[str, dt.date]:
    df = pd.read_csv(csv_path)
    mapping: Dict[str, dt.date] = {}
    for i, r in enumerate(df.itertuples(index=False), start=1):
        if str(r.status).strip().upper() != "RECEIVED":
            continue
        if pd.isna(r.actual_arrival_d) or pd.isna(r.order_d):
            continue
        order_date = pd.to_datetime(r.order_date).date()
        actual_lead = int(round(float(r.actual_arrival_d))) - int(r.order_d)
        mapping[f"POS-{i:05d}"] = order_date + dt.timedelta(days=actual_lead)
    return mapping


def backfill_po_received_dates(
    csv_path: Path = DEFAULT_CSV_PATH,
    *,
    dry_run: bool = False,
) -> Dict[str, Any]:
    expected_map = _load_expected_received_dates(csv_path)
    db_rows = execute_sql(
        """SELECT id, po_number, status, received_date
           FROM purchase_orders
           WHERE source = 'SIMULATED'
           ORDER BY id ASC"""
    )

    to_update: List[Tuple[int, str, dt.date]] = []
    already_set = 0
    not_received_or_missing = 0

    for row in db_rows:
        pno = str(row["po_number"])
        rd = expected_map.get(pno)
        if rd is None or str(row["status"]).upper() != "RECEIVED":
            not_received_or_missing += 1
            continue
        if row["received_date"] == rd:
            already_set += 1
            continue
        to_update.append((int(row["id"]), pno, rd))

    print(
        f"[backfill_po_received_date] CSV RECEIVED={len(expected_map)} | "
        f"DB SIMULATED={len(db_rows)} | sẽ cập nhật={len(to_update)} | "
        f"đã đúng sẵn={already_set} | bỏ qua (chưa nhận/không khớp)={not_received_or_missing}",
        flush=True,
    )

    updated = 0
    if not dry_run and to_update:
        with get_db() as session:
            for po_id, _, rd in to_update:
                session.execute(
                    text(
                        """UPDATE purchase_orders
                           SET received_date = %(rd)s::date
                           WHERE id = %(id)s AND received_date IS DISTINCT FROM %(rd)s::date"""
                    ),
                    {"id": po_id, "rd": rd},
                )
                updated += 1

    return {
        "csv_received_rows": len(expected_map),
        "db_simulated_rows": len(db_rows),
        "to_update": len(to_update),
        "updated": updated,
        "already_up_to_date": already_set,
        "skipped": not_received_or_missing,
        "dry_run": dry_run,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Backfill purchase_orders.received_date từ CSV mô phỏng.")
    ap.add_argument("--csv", type=Path, default=DEFAULT_CSV_PATH)
    ap.add_argument("--dry-run", action="store_true", help="Chỉ đếm số dòng sẽ cập nhật, không ghi DB.")
    args = ap.parse_args()

    stats = backfill_po_received_dates(args.csv, dry_run=args.dry_run)
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

