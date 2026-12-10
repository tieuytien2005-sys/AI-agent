"""Tests cảnh báo dư hàng (Fix 14, A4): 5 test không cần LLM + 1 test cần Qwen (@pytest.mark.llm)."""
from contextlib import contextmanager
import json
import math
from pathlib import Path
from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from backend.agent.answer_slots import build_answer_slots
from backend.agent.orchestrator import run_agent
from backend.agent.tools.purchase_request import create_purchase_request
from backend.agent.tools.stock_risk import get_stock_risk
from backend.agent.tools.supplier_options import evaluate_supplier_options
from backend.core.database import execute_sql, get_db, text
from backend.main import app

client = TestClient(app)


def _mgr_headers() -> dict[str, str]:
    r = client.post("/api/auth/login", data={"username": "manager@poc.local", "password": "manager123"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _pair_ids(sku_code: str) -> tuple[int, int, str]:
    row = execute_sql(
        """SELECT il.product_id, il.location_id, l.code AS store_code
           FROM inventory_levels il
           JOIN products p ON p.id = il.product_id
           JOIN locations l ON l.id = il.location_id
           WHERE p.sku_code = %(sku)s
           LIMIT 1""",
        {"sku": sku_code},
    )[0]
    return int(row["product_id"]), int(row["location_id"]), str(row["store_code"])


@contextmanager
def _temp_inventory(sku_code: str, on_hand: int, on_order: int) -> Iterator[tuple[int, int, str]]:
    pid, lid, store = _pair_ids(sku_code)
    orig = execute_sql(
        "SELECT on_hand, on_order FROM inventory_levels WHERE product_id = %(p)s AND location_id = %(l)s",
        {"p": pid, "l": lid},
    )[0]
    with get_db() as session:
        session.execute(
            text(
                "UPDATE inventory_levels SET on_hand = %(oh)s, on_order = %(oo)s "
                "WHERE product_id = %(p)s AND location_id = %(l)s"
            ),
            {"oh": on_hand, "oo": on_order, "p": pid, "l": lid},
        )
    try:
        yield pid, lid, store
    finally:
        with get_db() as session:
            session.execute(
                text(
                    "UPDATE inventory_levels SET on_hand = %(oh)s, on_order = %(oo)s "
                    "WHERE product_id = %(p)s AND location_id = %(l)s"
                ),
                {"oh": int(orig["on_hand"]), "oo": int(orig["on_order"]), "p": pid, "l": lid},
            )


def test_excess_medium_and_high():
    """A4.1: Dựng 2 SKU trên DB test có DoS ~60 (MEDIUM) và ~100 (HIGH), cả hai net > order_up_to."""
    rk_med_base = get_stock_risk("FOODS_2_130", "CA_1", context={"business_date": "2016-05-22"})
    rk_high_base = get_stock_risk("FOODS_3_450", "CA_1", context={"business_date": "2016-05-22"})
    oh_med = int(round(60.0 * rk_med_base["avg_daily_demand_28d"]))
    oh_high = int(round(100.0 * rk_high_base["avg_daily_demand_28d"]))

    with _temp_inventory("FOODS_2_130", oh_med, 0), _temp_inventory("FOODS_3_450", oh_high, 0):
        rk_med = get_stock_risk("FOODS_2_130", "CA_1", context={"business_date": "2016-05-22"})
        rk_high = get_stock_risk("FOODS_3_450", "CA_1", context={"business_date": "2016-05-22"})

        assert rk_med["risk_type"] == "EXCESS"
        assert rk_med["risk_level"] == "MEDIUM"
        assert rk_med["risk_reason"]["code"] == "DOS_GT_MEDIUM"
        assert 56.0 < rk_med["days_of_supply"] < 90.0
        assert rk_med["net_inventory"] > rk_med["order_up_to"]
        assert rk_med["excess_qty"] == math.floor(rk_med["net_inventory"] - rk_med["order_up_to"])
        assert rk_med["recommended_qty"] == 0

        assert rk_high["risk_type"] == "EXCESS"
        assert rk_high["risk_level"] == "HIGH"
        assert rk_high["risk_reason"]["code"] == "DOS_GT_HIGH"
        assert rk_high["days_of_supply"] > 90.0
        assert rk_high["net_inventory"] > rk_high["order_up_to"]
        assert rk_high["excess_qty"] == math.floor(rk_high["net_inventory"] - rk_high["order_up_to"])
        assert rk_high["recommended_qty"] == 0

        # Kiểm tra POST /api/alerts/scan ghi cảnh báo EXCESS đầy đủ chi tiết và mỗi SKU tối đa 1 cảnh báo mở
        headers = _mgr_headers()
        scan = client.post("/api/alerts/scan", headers=headers)
        assert scan.status_code == 200, scan.text

        excess_resp = client.get("/api/alerts?status=OPEN&alert_type=EXCESS", headers=headers)
        assert excess_resp.status_code == 200
        by_sku = {item["sku_code"]: item for item in excess_resp.json()["items"]}
        assert by_sku["FOODS_2_130"]["severity"] == "MEDIUM"
        assert by_sku["FOODS_3_450"]["severity"] == "HIGH"
        for sku in ("FOODS_2_130", "FOODS_3_450"):
            det = by_sku[sku]["details"]
            assert det["recommended_qty"] == 0
            assert det["days_of_supply"] is not None
            assert det["excess_qty"] > 0
            assert det["suggested_action"]
            assert det["risk_reason"]["code"] in ("DOS_GT_MEDIUM", "DOS_GT_HIGH")

        dup_rows = execute_sql(
            """SELECT product_id, location_id, COUNT(*) AS cnt
               FROM stock_alerts
               WHERE status = 'OPEN'
               GROUP BY product_id, location_id
               HAVING COUNT(*) > 1"""
        )
        assert dup_rows == []

    # Quét lại để DB test về trạng thái gốc cho các test sau
    client.post("/api/alerts/scan", headers=_mgr_headers())


def test_shortage_wins():
    """A4.2: SKU đang thiếu thì không bao giờ ra EXCESS, kể cả khi DoS > 56 hoặc > 90."""
    # Trường hợp thực trong DB: FOODS_3_625 có DoS ~56.1 và net > order_up_to nhưng on_hand=4 (thiếu tại kho)
    rk_real = get_stock_risk("FOODS_3_625", "CA_1", context={"business_date": "2016-05-22"})
    assert rk_real["days_of_supply"] > 56.0
    assert rk_real["net_inventory"] > rk_real["order_up_to"]
    assert rk_real["risk_type"] == "SHORTAGE"
    assert rk_real["risk_level"] == "MEDIUM"

    # Trường hợp dựng mạnh hơn: on_hand=1, on_order=400 (DoS > 100) nhưng tồn tại kho < 2 ngày -> HIGH SHORTAGE
    with _temp_inventory("FOODS_3_625", 1, 400):
        rk_extreme = get_stock_risk("FOODS_3_625", "CA_1", context={"business_date": "2016-05-22"})
        assert rk_extreme["days_of_supply"] > 90.0
        assert rk_extreme["risk_type"] == "SHORTAGE"
        assert rk_extreme["risk_level"] == "HIGH"


def test_zero_demand():
    """A4.3: Dự báo bằng 0 và net > 0 ra EXCESS với lý do 'không có nhu cầu dự báo'; net = 0 thì không dư."""
    pid, lid, store = _pair_ids("FOODS_2_130")
    orig_fc = execute_sql(
        """SELECT forecast_date, p10, p50, p90, mean
           FROM demand_forecasts
           WHERE run_id = 16 AND product_id = %(p)s AND location_id = %(l)s""",
        {"p": pid, "l": lid},
    )
    assert len(orig_fc) >= 28

    try:
        with get_db() as session:
            session.execute(
                text(
                    "UPDATE demand_forecasts SET p10 = 0, p50 = 0, p90 = 0, mean = 0 "
                    "WHERE run_id = 16 AND product_id = %(p)s AND location_id = %(l)s"
                ),
                {"p": pid, "l": lid},
            )

        with _temp_inventory("FOODS_2_130", 25, 0):
            rk_pos = get_stock_risk("FOODS_2_130", store, context={"business_date": "2016-05-22"})
            assert rk_pos["risk_type"] == "EXCESS"
            assert rk_pos["risk_level"] == "HIGH"
            assert rk_pos["days_of_supply"] is None
            assert rk_pos["days_of_supply_display"] == "∞"
            assert "không có nhu cầu dự báo" in rk_pos["risk_reason"]["text"].lower()
            assert rk_pos["recommended_qty"] == 0

        with _temp_inventory("FOODS_2_130", 0, 0):
            rk_zero = get_stock_risk("FOODS_2_130", store, context={"business_date": "2016-05-22"})
            assert rk_zero["risk_type"] != "EXCESS"
    finally:
        with get_db() as session:
            for row in orig_fc:
                session.execute(
                    text(
                        "UPDATE demand_forecasts SET p10 = %(p10)s, p50 = %(p50)s, p90 = %(p90)s, mean = %(mean)s "
                        "WHERE run_id = 16 AND product_id = %(p)s AND location_id = %(l)s AND forecast_date = %(fd)s"
                    ),
                    {
                        "p": pid,
                        "l": lid,
                        "fd": row["forecast_date"],
                        "p10": row["p10"],
                        "p50": row["p50"],
                        "p90": row["p90"],
                        "mean": row["mean"],
                    },
                )


def test_excess_no_pr():
    """A4.4: create_purchase_request với SKU dư bị từ chối với lý do 'Dư hàng: không lập phiếu'."""
    mgr_id = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local'")[0]["id"]
    with _temp_inventory("FOODS_2_130", 200, 0) as (pid, lid, store):
        pr_before = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]
        ctx: dict = {
            "actor_id": mgr_id,
            "actor_role": "MANAGER",
            "business_date": "2016-05-22",
            "risk_targets": {},
            "evaluations": {},
            "limitations_and_skipped_checks": {},
        }
        rk = get_stock_risk(pid, lid, context=ctx)
        assert rk["risk_type"] == "EXCESS"
        ev = evaluate_supplier_options(pid, lid, context=ctx)
        pr = create_purchase_request(
            product_id=pid,
            location_id=lid,
            recommended_option=ev["recommended_option"],
            summary="Thử lập phiếu cho SKU dư",
            context=ctx,
        )
        pr_after = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]
        assert "code" not in pr
        assert pr_after == pr_before
        assert pr.get("error") == "Dư hàng: không lập phiếu"
        assert pr.get("purchase_request_skipped_reason") == "Dư hàng: không lập phiếu"


def test_suggested_action_on_order():
    """A4.5 (cập nhật 14B P3): Có hàng đang về thì gợi ý hoãn hoặc giảm theo giam = min(excess_qty, on_order); không có hàng đang về thì gợi ý không đặt thêm / khuyến mãi / điều chuyển."""
    with _temp_inventory("FOODS_2_130", 40, 120):
        rk_oo = get_stock_risk("FOODS_2_130", "CA_1", context={"business_date": "2016-05-22"})
        assert rk_oo["risk_type"] == "EXCESS"
        giam = min(rk_oo["excess_qty"], 120)
        assert rk_oo["reduce_qty"] == giam
        assert rk_oo["suggested_action"] == f"cân nhắc hoãn đơn đang về hoặc giảm {giam} đv"
        slots, _ = build_answer_slots([("get_stock_risk", rk_oo)])
        assert slots["rui_ro.loai"]["value"] == "dư hàng"
        assert "tính cả hàng đang về" in slots["ton.du_ban_ngay"]["value"]
        assert slots["de_xuat.hanh_dong"]["value"] == rk_oo["suggested_action"]

    with _temp_inventory("FOODS_2_130", 160, 0):
        rk_no_oo = get_stock_risk("FOODS_2_130", "CA_1", context={"business_date": "2016-05-22"})
        assert rk_no_oo["risk_type"] == "EXCESS"
        assert rk_no_oo["suggested_action"] == "không đặt thêm; cân nhắc khuyến mãi hoặc điều chuyển"


@pytest.mark.llm
def test_llm_excess_question():
    """A4.6 (cập nhật 14B): Hỏi về SKU dư dựng trên DB test; bắt buộc dùng {ton.du_ban_ngay}, có 'dư', có số ngày, không lập phiếu."""
    mgr_id = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local'")[0]["id"]
    with _temp_inventory("FOODS_2_130", 180, 0):
        rk = get_stock_risk("FOODS_2_130", "CA_1", context={"business_date": "2016-05-22"})
        assert rk["risk_type"] == "EXCESS"
        assert rk["risk_level"] == "HIGH"
        dos_str = rk["days_of_supply_display"]

        res = run_agent(
            prompt="FOODS_2_130 ở CA_1 có bị dư hàng không?",
            user_id=mgr_id,
            user_role="MANAGER",
        )
        ans = str(res.get("final_answer") or "")
        ev_dir = Path("docs/evidence/FIX_14B")
        ev_dir.mkdir(parents=True, exist_ok=True)
        (ev_dir / "llm_excess_question_14b.json").write_text(
            json.dumps(
                {
                    "prompt": "FOODS_2_130 ở CA_1 có bị dư hàng không?",
                    "expected_dos": rk["days_of_supply"],
                    "expected_dos_display": dos_str,
                    "expected_action": rk["suggested_action"],
                    "final_answer": ans,
                    "final_answer_source": res.get("final_answer_source"),
                    "final_answer_slots_used": res.get("final_answer_slots_used"),
                    "final_answer_rewrites": res.get("final_answer_rewrites"),
                    "final_answer_validation_errors": res.get("final_answer_validation_errors"),
                    "final_answer_unverified_numbers": res.get("final_answer_unverified_numbers"),
                    "purchase_request_code": res.get("purchase_request_code"),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        assert res["status"] == "SUCCEEDED"
        assert res.get("purchase_request_code") is None
        assert "dư" in ans.lower(), ans
        assert dos_str in ans or str(int(round(rk["days_of_supply"]))) in ans, ans
        assert "Dư:" not in ans, ans
        if res.get("final_answer_source") == "MODEL_SLOTS":
            used = res.get("final_answer_slots_used") or []
            assert "ton.du_ban_ngay" in used or "rui_ro.ly_do_du" in used, res
        assert any(k in ans.lower() for k in ("khuyến mãi", "điều chuyển", "không đặt thêm")), ans
