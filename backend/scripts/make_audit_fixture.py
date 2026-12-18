"""
RAG 4 (S4): Dựng bộ dữ liệu mẫu cố định cho hỏi đáp kiểm toán trên bản sao DB (procurement_test_*).
Tạo 5 phiếu qua công cụ + API thật (lập phiếu, nộp duyệt, đổi phương án, duyệt, từ chối),
kèm 1 phiếu cũ không có ảnh chụp trước 3A, và tính đáp án chuẩn bằng SQL xuất ra
backend/eval/audit_fixture_expected.json.

Tuyệt đối từ chối chạy trên DB thật 'procurement'.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import urlparse

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import backend.core.config as config
from backend.core.database import execute_sql

DEFAULT_EXPECTED_OUT = ROOT_DIR / "backend" / "eval" / "audit_fixture_expected.json"
FIXTURE_CHANGE_REASON = "Ưu tiên tiết kiệm chi phí đơn hàng này theo ngân sách quý"
FIXTURE_REJECT_REASON = "Tạm hoãn đặt hàng để rà soát lại kế hoạch khuyến mãi tại TX_1"
BIZ_DATE = "2016-05-22"


def _current_db_name() -> str:
    clean = config.get_database_url().replace("postgresql+psycopg://", "postgresql://", 1)
    return urlparse(clean).path.lstrip("/")


def _assert_test_db() -> str:
    db_name = _current_db_name()
    if db_name == "procurement" or not db_name.startswith("procurement_test_"):
        raise RuntimeError(
            f"CHỐT CHẶN AN TOÀN: make_audit_fixture.py chỉ được chạy trên bản sao DB test "
            f"(procurement_test_*), từ chối chạy trên '{db_name}'."
        )
    return db_name


def _create_pr_via_tool(sku: str, store: str, actor_id: int, summary: str) -> Dict[str, Any]:
    from backend.agent.tools.purchase_request import create_purchase_request
    from backend.agent.tools.stock_risk import get_stock_risk
    from backend.agent.tools.supplier_options import evaluate_supplier_options

    ctx: Dict[str, Any] = {
        "actor_id": actor_id,
        "actor_role": "MANAGER",
        "business_date": BIZ_DATE,
        "user_prompt": f"Kiểm tra tồn kho {sku} tại {store} và lập phiếu đề xuất",
        "risk_targets": {},
        "evaluations": {},
        "limitations_and_skipped_checks": {},
    }
    rk = get_stock_risk(sku, store, context=ctx)
    if "error" in rk:
        raise RuntimeError(f"get_stock_risk({sku}, {store}) lỗi: {rk}")
    ev = evaluate_supplier_options(sku, store, context=ctx)
    if "error" in ev or not ev.get("recommended_option"):
        raise RuntimeError(f"evaluate_supplier_options({sku}, {store}) lỗi: {ev}")
    pr = create_purchase_request(
        product_id=sku,
        location_id=store,
        recommended_option=ev["recommended_option"],
        summary=summary,
        context=ctx,
    )
    if "error" in pr:
        raise RuntimeError(f"create_purchase_request({sku}, {store}) lỗi: {pr}")
    return pr


def compute_expected_by_sql(fixture_prs: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Tính toàn bộ đáp án chuẩn bằng SQL trực tiếp từ DB hiện tại (không viết tay)."""
    from backend.agent.tools.audit import get_supplier_compliance

    def _run_sql_agg(where_clause: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        rows = execute_sql(
            f"""WITH pr_base AS (
                    SELECT pr.id, pr.code, pr.status, pr.total_value, pr.currency, pr.settings_version,
                           (EXISTS (SELECT 1 FROM purchase_request_options o0 WHERE o0.purchase_request_id = pr.id)) AS has_snapshot,
                           sel_opt.compliance_status AS selected_compliance,
                           COALESCE(sel_opt.compliance_checks, '[]'::jsonb) AS compliance_checks,
                           COALESCE(sel_opt.supplier_id, sel_line.supplier_id) AS selected_supplier_id,
                           sup.code AS selected_supplier_code,
                           sup.name AS selected_supplier_name,
                           (last_chg.id IS NOT NULL OR (sel_opt.id IS NOT NULL AND rec_opt.id IS NOT NULL AND sel_opt.id <> rec_opt.id)) AS option_changed,
                           last_chg.reason AS change_reason
                    FROM purchase_requests pr
                    LEFT JOIN LATERAL (
                        SELECT id, supplier_id, compliance_status, compliance_checks
                        FROM purchase_request_options WHERE purchase_request_id = pr.id AND is_selected = TRUE
                        ORDER BY id ASC LIMIT 1
                    ) sel_opt ON TRUE
                    LEFT JOIN LATERAL (
                        SELECT id, supplier_id
                        FROM purchase_request_options WHERE purchase_request_id = pr.id AND is_recommended = TRUE
                        ORDER BY id ASC LIMIT 1
                    ) rec_opt ON TRUE
                    LEFT JOIN LATERAL (
                        SELECT supplier_id
                        FROM purchase_request_lines WHERE request_id = pr.id
                        ORDER BY is_selected DESC, is_recommended DESC, id ASC LIMIT 1
                    ) sel_line ON TRUE
                    LEFT JOIN LATERAL (
                        SELECT id, reason
                        FROM purchase_request_option_changes WHERE purchase_request_id = pr.id
                        ORDER BY changed_at DESC, id DESC LIMIT 1
                    ) last_chg ON TRUE
                    LEFT JOIN suppliers sup ON sup.id = COALESCE(sel_opt.supplier_id, sel_line.supplier_id)
                )
                SELECT code, status, total_value, selected_compliance, selected_supplier_code, option_changed, change_reason, has_snapshot
                FROM pr_base
                WHERE {where_clause}
                ORDER BY id DESC""",
            params or {},
        )
        return {
            "count": len(rows),
            "total_value_sum": round(sum(float(r["total_value"] or 0) for r in rows), 2),
            "codes": [str(r["code"]) for r in rows],
            "top10_codes": [str(r["code"]) for r in rows[:10]],
        }

    approved_warn = _run_sql_agg("status = 'APPROVED' AND has_snapshot = TRUE AND selected_compliance = 'WARN'")
    approved_ok = _run_sql_agg("status = 'APPROVED' AND has_snapshot = TRUE AND selected_compliance = 'OK'")
    option_changed = _run_sql_agg("option_changed = TRUE")
    rejected_with_snap = _run_sql_agg("status = 'REJECTED' AND has_snapshot = TRUE")
    rejected_all = _run_sql_agg("status = 'REJECTED'")
    pending_with_snap = _run_sql_agg("status = 'PENDING_APPROVAL' AND has_snapshot = TRUE")
    pending_all = _run_sql_agg("status = 'PENDING_APPROVAL'")
    approved_food_cheap = _run_sql_agg("status = 'APPROVED' AND selected_supplier_code = 'SUP_FOOD_CHEAP'")
    approved_food_bal = _run_sql_agg("status = 'APPROVED' AND selected_supplier_code = 'SUP_FOOD_BAL'")
    approved_hous_bal = _run_sql_agg("status = 'APPROVED' AND selected_supplier_code = 'SUP_HOUS_BAL'")
    on_time_warn_approved = _run_sql_agg(
        "status = 'APPROVED' AND has_snapshot = TRUE AND EXISTS ("
        "SELECT 1 FROM jsonb_array_elements(compliance_checks) e WHERE e->>'code' = 'ON_TIME_BELOW_COMMITMENT')"
    )
    legacy_counts = execute_sql(
        """SELECT COUNT(*) FILTER (WHERE EXISTS (SELECT 1 FROM purchase_request_options o WHERE o.purchase_request_id = pr.id))::int AS with_snapshot,
                  COUNT(*) FILTER (WHERE NOT EXISTS (SELECT 1 FROM purchase_request_options o WHERE o.purchase_request_id = pr.id))::int AS without_snapshot
           FROM purchase_requests pr"""
    )[0]

    sup_comp = get_supplier_compliance(None, context={"business_date": BIZ_DATE})
    sup_mismatches = [
        {
            "code": s["supplier"]["code"],
            "name": s["supplier"]["name"],
            "flags": s["compliance_flags"],
            "moq_mismatches_count": len(s.get("moq_mismatches") or []),
            "lead_time_mismatches_count": len(s.get("lead_time_mismatches") or []),
            "price_violations_count": len(s.get("price_ceiling_violations") or []),
        }
        for s in (sup_comp.get("mismatched_suppliers") or [])
    ]

    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "business_date": BIZ_DATE,
        "fixture_prs": fixture_prs,
        "db_snapshot_counts": {
            "with_snapshot": int(legacy_counts["with_snapshot"]),
            "without_snapshot": int(legacy_counts["without_snapshot"]),
        },
        "queries": {
            "approved_warn": approved_warn,
            "approved_ok": approved_ok,
            "approved_on_time_warn": on_time_warn_approved,
            "option_changed": option_changed,
            "rejected_with_snapshot": rejected_with_snap,
            "rejected_all": rejected_all,
            "pending_with_snapshot": pending_with_snap,
            "pending_all": pending_all,
            "approved_SUP_FOOD_CHEAP": approved_food_cheap,
            "approved_SUP_FOOD_BAL": approved_food_bal,
            "approved_SUP_HOUS_BAL": approved_hous_bal,
        },
        "supplier_compliance_mismatches": sup_mismatches,
    }


_LEGACY_PR_SQL = """SELECT pr.id, pr.code, pr.status, pr.total_value, pr.currency
           FROM purchase_requests pr
           WHERE NOT EXISTS (SELECT 1 FROM purchase_request_options o WHERE o.purchase_request_id = pr.id)
             AND pr.code ~ '^PR-[0-9]{8}-[0-9]{4}$'
             AND pr.status = 'APPROVED'
           ORDER BY pr.id DESC
           LIMIT 1"""


def _ensure_legacy_pr(mgr_id: int) -> tuple[Dict[str, Any], bool]:
    """Lấy phiếu cũ sẵn có; nếu DB test (như CI) chưa có thì chèn 1 phiếu cũ không có ảnh chụp."""
    _assert_test_db()
    rows = execute_sql(_LEGACY_PR_SQL)
    if rows:
        return rows[0], False

    # Ưu tiên NCC ngoài 3 NCC cố định của bộ test 4B/4C (A13-A15) để không làm lệch tổng theo NCC
    quote = execute_sql(
        """SELECT sq.id, sq.product_id, sq.location_id, sq.supplier_id,
                  sq.base_unit_price, sq.moq
           FROM supplier_quotes sq
           JOIN suppliers s ON s.id = sq.supplier_id
           WHERE sq.location_id IS NOT NULL
             AND sq.valid_from <= %(bd)s
             AND (sq.valid_to IS NULL OR sq.valid_to >= %(bd)s)
           ORDER BY CASE WHEN s.code NOT IN ('SUP_FOOD_CHEAP', 'SUP_FOOD_BAL', 'SUP_HOUS_BAL') THEN 0 ELSE 1 END,
                    sq.id ASC
           LIMIT 1""",
        {"bd": BIZ_DATE},
    )[0]

    existing_codes = {
        str(r["code"])
        for r in execute_sql("SELECT code FROM purchase_requests WHERE code LIKE 'PR-20160522-9%'")
    }
    legacy_code = next(
        f"PR-20160522-{n}" for n in range(9000, 10000) if f"PR-20160522-{n}" not in existing_codes
    )
    qty = max(1, int(quote["moq"]))
    unit_price = round(float(quote["base_unit_price"]), 2)
    total_value = round(qty * unit_price, 2)

    legacy_row = execute_sql(
        """INSERT INTO purchase_requests
             (code, status, total_value, currency, summary, business_date,
              created_by_user, submitted_at, decided_at, decided_by, settings_version)
           VALUES (%(code)s, 'APPROVED', %(total)s, 'USD',
                   'Fixture S4: phiếu cũ trước 3A (không có ảnh chụp phương án)',
                   %(bd)s, %(uid)s, now(), now(), %(uid)s, 1)
           RETURNING id, code, status, total_value, currency""",
        {"code": legacy_code, "total": total_value, "bd": BIZ_DATE, "uid": mgr_id},
    )[0]
    execute_sql(
        """INSERT INTO purchase_request_lines
             (request_id, product_id, location_id, supplier_id, quote_id,
              option_type, qty, unit_price, needed_by_date,
              is_recommended, is_selected, reason)
           VALUES (%(rid)s, %(pid)s, %(lid)s, %(sid)s, %(qid)s,
                   'BALANCED', %(qty)s, %(price)s, %(bd)s,
                   TRUE, TRUE, 'Phiếu cũ trước 3A (dữ liệu mẫu kiểm toán)')""",
        {
            "rid": int(legacy_row["id"]),
            "pid": int(quote["product_id"]),
            "lid": int(quote["location_id"]),
            "sid": int(quote["supplier_id"]),
            "qid": int(quote["id"]),
            "qty": qty,
            "price": unit_price,
            "bd": BIZ_DATE,
        },
    )
    return legacy_row, True


def cleanup_audit_fixture(
    created_ids: Sequence[int],
    pending_before: Sequence[int],
) -> None:
    """Xóa mọi phiếu fixture đã tạo (gồm phiếu cũ tự tạo nếu có) và trả điều khoản về PENDING."""
    _assert_test_db()
    ids = [int(i) for i in created_ids]
    if ids:
        execute_sql("DELETE FROM purchase_orders WHERE request_id = ANY(%(ids)s)", {"ids": ids})
        execute_sql("DELETE FROM request_decisions WHERE request_id = ANY(%(ids)s)", {"ids": ids})
        execute_sql("DELETE FROM purchase_requests WHERE id = ANY(%(ids)s)", {"ids": ids})
    p_ids = [int(i) for i in pending_before]
    if p_ids:
        execute_sql(
            """UPDATE contract_terms
               SET status = 'PENDING', confirmed_by = NULL, confirmed_at = NULL
               WHERE id = ANY(%(ids)s)""",
            {"ids": p_ids},
        )


def build_audit_fixture(
    out_path: Optional[Path] = DEFAULT_EXPECTED_OUT,
    write_file: bool = True,
    created_ids: Optional[List[int]] = None,
) -> Dict[str, Any]:
    """Xác nhận điều khoản, bảo đảm có 1 phiếu cũ không có ảnh chụp + tạo 5 phiếu qua API thật, xuất JSON đáp án SQL."""
    _assert_test_db()
    from fastapi.testclient import TestClient
    from backend.core.security import create_access_token
    from backend.main import app
    from backend.scripts.confirm_terms_from_answer_key import confirm_matching_terms_in_test_db

    tracked_ids = created_ids if created_ids is not None else []
    confirm_matching_terms_in_test_db()

    mgr_row = execute_sql(
        "SELECT id, role FROM users WHERE role = 'MANAGER' AND is_active = TRUE ORDER BY id ASC LIMIT 1"
    )[0]
    mgr_id = int(mgr_row["id"])

    # Bảo đảm có sẵn 1 phiếu cũ không có ảnh chụp ngay sau khi xác nhận điều khoản, trước mọi bước đếm/tổng hợp
    legacy_row, legacy_created = _ensure_legacy_pr(mgr_id)
    if legacy_created:
        tracked_ids.append(int(legacy_row["id"]))

    mgr_headers = {"Authorization": f"Bearer {create_access_token(user_id=mgr_id, role='MANAGER')}"}
    client = TestClient(app)

    # 1. Phiếu đã duyệt, giữ khuyến nghị, phương án OK (HOUSEHOLD_1_473 @ CA_1 -> SUP_HOUS_BAL OK)
    pr1 = _create_pr_via_tool("HOUSEHOLD_1_473", "CA_1", mgr_id, "Fixture S4: đã duyệt giữ khuyến nghị OK")
    pr1_id = int(pr1["request_id"])
    tracked_ids.append(pr1_id)
    assert client.post(f"/api/requests/{pr1_id}/submit", headers=mgr_headers).status_code == 200
    assert client.post(
        f"/api/requests/{pr1_id}/approve",
        headers=mgr_headers,
        json={"reason": "Phê duyệt phiếu tuân thủ hợp đồng (OK)"},
    ).status_code == 200

    # 2. Phiếu đã duyệt, giữ khuyến nghị, phương án WARN (FOODS_3_795 @ CA_1 -> SUP_FOOD_BAL WARN)
    pr2 = _create_pr_via_tool("FOODS_3_795", "CA_1", mgr_id, "Fixture S4: đã duyệt giữ khuyến nghị WARN")
    pr2_id = int(pr2["request_id"])
    tracked_ids.append(pr2_id)
    assert client.post(f"/api/requests/{pr2_id}/submit", headers=mgr_headers).status_code == 200
    assert client.post(
        f"/api/requests/{pr2_id}/approve",
        headers=mgr_headers,
        json={"reason": "Phê duyệt phiếu dù có cảnh báo mềm giao đúng hạn"},
    ).status_code == 200

    # 3. Phiếu đã duyệt, quản lý đổi sang NCC giao chậm (FOODS) có lý do (FOODS_2_285 @ TX_1)
    pr3 = _create_pr_via_tool("FOODS_2_285", "TX_1", mgr_id, "Fixture S4: đã duyệt, quản lý đổi sang SUP_FOOD_CHEAP")
    pr3_id = int(pr3["request_id"])
    tracked_ids.append(pr3_id)
    pr3_detail = client.get(f"/api/requests/{pr3_id}", headers=mgr_headers).json()
    cheap_opt = next(o for o in pr3_detail["options"] if o["supplier_code"] == "SUP_FOOD_CHEAP")
    r_sel = client.post(
        f"/api/requests/{pr3_id}/select-option",
        headers=mgr_headers,
        json={"option_id": int(cheap_opt["id"]), "reason": FIXTURE_CHANGE_REASON},
    )
    assert r_sel.status_code == 200, r_sel.text
    assert client.post(f"/api/requests/{pr3_id}/submit", headers=mgr_headers).status_code == 200
    assert client.post(
        f"/api/requests/{pr3_id}/approve",
        headers=mgr_headers,
        json={"reason": "Duyệt phương án NCC giao chậm sau khi đã đổi"},
    ).status_code == 200

    # 4. Phiếu bị từ chối (FOODS_3_363 @ TX_1)
    pr4 = _create_pr_via_tool("FOODS_3_363", "TX_1", mgr_id, "Fixture S4: phiếu bị từ chối")
    pr4_id = int(pr4["request_id"])
    tracked_ids.append(pr4_id)
    assert client.post(f"/api/requests/{pr4_id}/submit", headers=mgr_headers).status_code == 200
    r_rej = client.post(
        f"/api/requests/{pr4_id}/reject",
        headers=mgr_headers,
        json={"reason": FIXTURE_REJECT_REASON},
    )
    assert r_rej.status_code == 200, r_rej.text

    # 5. Phiếu chờ duyệt (HOBBIES_1_134 @ TX_1)
    pr5 = _create_pr_via_tool("HOBBIES_1_134", "TX_1", mgr_id, "Fixture S4: phiếu chờ duyệt")
    pr5_id = int(pr5["request_id"])
    tracked_ids.append(pr5_id)
    assert client.post(f"/api/requests/{pr5_id}/submit", headers=mgr_headers).status_code == 200

    def _pr_snap(pid: int, label: str) -> Dict[str, Any]:
        det = client.get(f"/api/requests/{pid}", headers=mgr_headers).json()
        sel = next((o for o in (det.get("options") or []) if o.get("is_selected")), None)
        return {
            "label": label,
            "id": pid,
            "code": det["code"],
            "status": det["status"],
            "total_value": round(float(det["total_value"]), 2),
            "currency": det.get("currency", "USD"),
            "settings_version": int(det.get("settings_version") or 1),
            "has_snapshot": bool(det.get("options")),
            "selected_supplier_code": sel["supplier_code"] if sel else None,
            "selected_supplier_name": sel["supplier_name"] if sel else None,
            "selected_compliance": sel["compliance_status"] if sel else None,
            "compliance_check_codes": [c["code"] for c in (sel.get("compliance_checks") or [])] if sel else [],
            "option_changes_count": len(det.get("option_changes") or []),
            "change_reason": det["option_changes"][-1]["reason"] if det.get("option_changes") else None,
        }

    fixture_prs = {
        "approved_ok": _pr_snap(pr1_id, "approved_ok"),
        "approved_warn": _pr_snap(pr2_id, "approved_warn"),
        "approved_changed": _pr_snap(pr3_id, "approved_changed"),
        "rejected": _pr_snap(pr4_id, "rejected"),
        "pending": _pr_snap(pr5_id, "pending"),
        "legacy": {
            "label": "legacy",
            "id": int(legacy_row["id"]),
            "code": str(legacy_row["code"]),
            "status": str(legacy_row["status"]),
            "total_value": round(float(legacy_row["total_value"]), 2),
            "currency": str(legacy_row.get("currency") or "USD"),
            "has_snapshot": False,
            "selected_compliance": None,
            "created_by_fixture": legacy_created,
        },
    }

    expected = compute_expected_by_sql(fixture_prs)
    if write_file and out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(expected, ensure_ascii=False, indent=2), encoding="utf-8")
    return expected


def main() -> None:
    parser = argparse.ArgumentParser(description="Tạo bộ phiếu mẫu kiểm toán (S4) trên bản sao DB test.")
    parser.add_argument("--out", default=str(DEFAULT_EXPECTED_OUT), help="Đường dẫn file JSON đáp án chuẩn.")
    args = parser.parse_args()
    expected = build_audit_fixture(out_path=Path(args.out), write_file=True)
    print(f"[make_audit_fixture] Đã xuất đáp án chuẩn vào {args.out}")
    for k, v in expected["fixture_prs"].items():
        print(f"  - {k}: {v['code']} ({v['status']}, snap={v['has_snapshot']}, comp={v.get('selected_compliance')}, total={v['total_value']})")


if __name__ == "__main__":
    main()
