"""
Chỉ dùng trên DB TEST (procurement_test_*): xác nhận các điều khoản khớp data/contracts/answer_key.json
để phục vụ dữ liệu test cho giai đoạn 3 (RAG 2 B6). Tuyệt đối không chạy trên DB thật.

Cách dùng:
    DATABASE_URL=postgresql+psycopg://app:...@localhost:5432/procurement_test_xxx \
        python backend/scripts/confirm_terms_from_answer_key.py
"""
from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Tuple
from urllib.parse import urlparse

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import backend.core.config as config
from backend.core.database import execute_sql, get_db, text
from backend.scripts.eval_term_extraction import (
    DEFAULT_ANSWER_KEY,
    build_expected_terms_from_answer_key,
)


def _current_db_name() -> str:
    clean = config.get_database_url().replace("postgresql+psycopg://", "postgresql://", 1)
    return urlparse(clean).path.lstrip("/")


def confirm_matching_terms_in_test_db(
    answer_key_path: Path = DEFAULT_ANSWER_KEY,
    allow_production: bool = False,
) -> Dict[str, int]:
    db_name = _current_db_name()
    if db_name == "procurement" and not allow_production:
        raise RuntimeError(
            "CHỐT CHẶN AN TOÀN: Từ chối tự động xác nhận điều khoản trên DB thật 'procurement'. "
            "Chỉ chạy trên DB test (procurement_test_*), hoặc truyền cờ --i-know-this-is-production nếu chủ dự án thực sự chủ đích ghi DB thật."
        )
    if not db_name.startswith("procurement_test_") and not allow_production:
        raise RuntimeError(
            f"Từ chối tự động xác nhận trên DB '{db_name}'. "
            "Script này chỉ được chạy trên DB test (tên bắt đầu bằng 'procurement_test_'), "
            "trừ khi truyền cờ --i-know-this-is-production."
        )

    expected_map = build_expected_terms_from_answer_key(answer_key_path)
    admin_rows = execute_sql(
        "SELECT id FROM users WHERE role = 'ADMIN' AND is_active = TRUE ORDER BY id ASC LIMIT 1"
    )
    admin_id = int(admin_rows[0]["id"]) if admin_rows else None

    rows = execute_sql(
        """SELECT ct.id, ct.contract_id, c.contract_no, c.doc_type,
                  ct.term_type, ct.sku_code, ct.store_code, ct.min_qty,
                  ct.value_num, ct.unit, ct.clause_no, ct.status
           FROM contract_terms ct
           JOIN contracts c ON c.id = ct.contract_id
           WHERE c.archived_at IS NULL AND ct.status = 'PENDING'
           ORDER BY ct.id ASC"""
    )

    confirmed = 0
    skipped = 0

    with get_db() as db:
        for r in rows:
            exp_groups = expected_map.get(r["contract_no"])
            if not exp_groups:
                skipped += 1
                continue
            all_exp = exp_groups["RULE"] + exp_groups["LLM"]
            k: Tuple[str, str, str, int] = (
                str(r["term_type"]),
                str(r["sku_code"] or ""),
                str(r["store_code"] or ""),
                int(r["min_qty"] or 0),
            )
            matched_exp = next(
                (
                    et
                    for et in all_exp
                    if (
                        str(et["term_type"]),
                        str(et.get("sku_code") or ""),
                        str(et.get("store_code") or ""),
                        int(et.get("min_qty") or 0),
                    )
                    == k
                ),
                None,
            )
            if not matched_exp:
                skipped += 1
                continue
            if Decimal(str(r["value_num"])) != Decimal(str(matched_exp["value_num"])) or r["unit"] != matched_exp["unit"]:
                skipped += 1
                continue
            if r["doc_type"] == "AMENDMENT" and str(r["clause_no"] or "") != str(matched_exp["clause_no"]):
                skipped += 1
                continue

            tid = int(r["id"])
            db.execute(
                text(
                    """UPDATE contract_terms
                       SET status = 'CONFIRMED',
                           confirmed_by = %(uid)s,
                           confirmed_at = now(),
                           updated_at = now()
                       WHERE id = %(tid)s"""
                ),
                {"uid": admin_id, "tid": tid},
            )
            db.execute(
                text(
                    """INSERT INTO audit_logs
                         (actor_type, actor_id, action, entity, entity_id, before_data, after_data)
                       VALUES ('SYSTEM', %(uid)s, 'CONFIRM_CONTRACT_TERM', 'contract_terms', %(eid)s,
                               %(before)s::jsonb, %(after)s::jsonb)"""
                ),
                {
                    "uid": admin_id,
                    "eid": tid,
                    "before": json.dumps({"status": "PENDING"}, ensure_ascii=False),
                    "after": json.dumps({"status": "CONFIRMED", "via": "confirm_terms_from_answer_key"}, ensure_ascii=False),
                },
            )
            confirmed += 1

    return {"confirmed": confirmed, "skipped": skipped, "total_pending_checked": len(rows)}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Xác nhận các điều khoản khớp answer_key.json trên DB test (procurement_test_*)."
    )
    parser.add_argument("--answer-key", type=Path, default=DEFAULT_ANSWER_KEY)
    parser.add_argument(
        "--i-know-this-is-production",
        action="store_true",
        help="Bắt buộc truyền cờ này nếu chủ đích chạy trên DB thật 'procurement'.",
    )
    args = parser.parse_args()

    try:
        res = confirm_matching_terms_in_test_db(
            args.answer_key,
            allow_production=bool(args.i_know_this_is_production),
        )
    except RuntimeError as exc:
        print(f"LỖI: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
