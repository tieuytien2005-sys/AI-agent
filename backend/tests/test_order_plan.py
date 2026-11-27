"""Tests hệ số khoảng liên tục, ROP theo thời gian chờ, kế hoạch đặt hàng và toàn vẹn run #16 (Part C1: #1–#5, #8)."""

from collections import defaultdict
import math
import pytest

from backend.agent.tools.purchase_request import compute_order_plan
from backend.agent.tools.stock_risk import get_stock_risk
from backend.core.business_date import q_ratio
from backend.core.database import execute_sql


def _get_run16_calib() -> dict:
    row = execute_sql("SELECT interval_calibration FROM forecast_runs WHERE id = 16", {})[0]
    return row["interval_calibration"]


def test_q_ratio_continuous():
    """C1.1: q_ratio(7) = h7, q_ratio(28) = h28, |q_ratio(14) - q_ratio(15)| < 0.02, không nhảy bậc."""
    cal = _get_run16_calib()
    for which in ("q10", "q90"):
        assert q_ratio(7, cal, which) == pytest.approx(float(cal["h7"][which]), abs=1e-9)
        assert q_ratio(1, cal, which) == pytest.approx(float(cal["h7"][which]), abs=1e-9)
        assert q_ratio(28, cal, which) == pytest.approx(float(cal["h28"][which]), abs=1e-9)
        assert q_ratio(60, cal, which) == pytest.approx(float(cal["h28"][which]), abs=1e-9)
        assert abs(q_ratio(14, cal, which) - q_ratio(15, cal, which)) < 0.02


def test_safety_stock_monotonic():
    """C1.2: Với mọi SKU của #16, ss(h) = (q_ratio(h, calib, 'q90') - 1) * total_mean(h) không giảm khi h = 1..60."""
    cal = _get_run16_calib()
    rows = execute_sql(
        """
        SELECT p.sku_code, l.code AS store_code, df.forecast_date, df.mean::float AS mean
        FROM demand_forecasts df
        JOIN products p ON p.id = df.product_id
        JOIN locations l ON l.id = df.location_id
        WHERE df.run_id = 16
        ORDER BY p.sku_code, l.code, df.forecast_date
        """,
        {},
    )
    by_sku: dict[tuple[str, str], list[float]] = defaultdict(list)
    for r in rows:
        by_sku[(r["sku_code"], r["store_code"])].append(r["mean"])
    assert len(by_sku) == 30

    for (sku, store), means in by_sku.items():
        avg = sum(means) / len(means)
        prev = -1.0
        for h in range(1, 61):
            tot = sum(means[:h]) if h <= len(means) else sum(means) + (h - len(means)) * avg
            ss = (q_ratio(h, cal, "q90") - 1.0) * tot
            assert ss >= prev - 1e-12, f"{sku}@{store} h={h}: ss giảm từ {prev} xuống {ss}"
            prev = ss


def test_rop_uses_lead_time_only():
    """C1.3: ROP chỉ phụ thuộc L. Đổi R thì ROP không đổi, còn order_up_to thay đổi."""
    cal = _get_run16_calib()
    daily = [3.0] * 28
    p_r14 = compute_order_plan(daily, lead_time_days=5, safety_days=7, target_cover_days=14, net_inventory=10, interval_calibration=cal, use_mean=True)
    p_r28 = compute_order_plan(daily, lead_time_days=5, safety_days=7, target_cover_days=28, net_inventory=10, interval_calibration=cal, use_mean=True)
    assert p_r14["reorder_point"] == p_r28["reorder_point"]
    assert p_r14["safety_stock"] == p_r28["safety_stock"]
    assert p_r28["order_up_to"] > p_r14["order_up_to"]
    assert p_r28["safety_stock_cover"] > p_r14["safety_stock_cover"]


def test_order_qty_formula():
    """C1.4: Kiểm tra đúng ví dụ FOODS_3_795 @ CA_1 (on_hand=1, on_order=0, L=3, R=21) bằng số tính tay."""
    cal = _get_run16_calib()
    rows = execute_sql(
        """
        SELECT df.mean::float AS mean
        FROM demand_forecasts df
        JOIN products p ON p.id = df.product_id
        JOIN locations l ON l.id = df.location_id
        WHERE df.run_id = 16 AND p.sku_code = 'FOODS_3_795' AND l.code = 'CA_1'
        ORDER BY df.forecast_date
        """,
        {},
    )
    means = [r["mean"] for r in rows]
    mean_3 = sum(means[:3])
    mean_24 = sum(means[:24])
    q_3 = q_ratio(3, cal, "q90")
    q_24 = q_ratio(24, cal, "q90")

    exp_ss_L = round((q_3 - 1.0) * mean_3, 1)
    exp_rop = round(q_3 * mean_3, 1)
    exp_ss_LR = round((q_24 - 1.0) * mean_24, 1)
    exp_order_up_to = round(q_24 * mean_24, 1)
    exp_qty = math.ceil(max(0.0, q_24 * mean_24 - 1.0))

    rk = get_stock_risk("FOODS_3_795", "CA_1")
    assert rk["safety_stock"] == pytest.approx(exp_ss_L, abs=0.01)
    assert rk["reorder_point"] == pytest.approx(exp_rop, abs=0.01)
    assert rk["safety_stock_cover"] == pytest.approx(exp_ss_LR, abs=0.01)
    assert rk["order_up_to"] == pytest.approx(exp_order_up_to, abs=0.01)
    assert rk["recommended_qty"] == exp_qty == 103
    assert rk["reorder_point"] == 13.0
    assert rk["safety_stock"] == 4.5
    assert rk["safety_stock_cover"] == 28.1
    assert rk["order_up_to"] == 103.7


def test_legacy_run_formula_unchanged():
    """C1.5: Trên #13 (không có mean), ROP và số lượng đề xuất giữ nguyên công thức P50 cũ."""
    rows = execute_sql(
        """
        SELECT df.p50::float AS p50
        FROM demand_forecasts df
        JOIN products p ON p.id = df.product_id
        JOIN locations l ON l.id = df.location_id
        WHERE df.run_id = 13 AND p.sku_code = 'FOODS_3_795' AND l.code = 'CA_1'
        ORDER BY df.forecast_date
        """,
        {},
    )
    p50s = [r["p50"] for r in rows]
    avg_p50 = sum(p50s) / len(p50s)
    exp_ss = round(avg_p50 * 7.0, 1)
    exp_rop = round(avg_p50 * 3.0 + exp_ss, 1)
    exp_qty = max(1, round(max(0.0, exp_rop - 1.0 + 21.0 * avg_p50)))

    plan = compute_order_plan(
        daily_demand=p50s,
        lead_time_days=3,
        safety_days=7.0,
        target_cover_days=21.0,
        net_inventory=1.0,
        interval_calibration=None,
        use_mean=False,
    )
    assert plan["safety_stock_basis"] == "SAFETY_DAYS_LEGACY"
    assert plan["safety_stock"] == exp_ss == 21.0
    assert plan["reorder_point"] == exp_rop == 30.0
    assert plan["recommended_qty"] == exp_qty == 92


def test_forecasts_untouched():
    """C1.8: Tổng p10/p50/p90/mean của #16 bằng đúng ảnh chụp trước khi sửa."""
    row = execute_sql(
        """
        SELECT SUM(p10)::float AS sum_p10,
               SUM(p50)::float AS sum_p50,
               SUM(p90)::float AS sum_p90,
               SUM(mean)::float AS sum_mean,
               COUNT(*) AS cnt
        FROM demand_forecasts
        WHERE run_id = 16
        """,
        {},
    )[0]
    assert row["cnt"] == 840
    assert row["sum_p10"] == pytest.approx(598.17, abs=1e-2)
    assert row["sum_p50"] == pytest.approx(2812.61, abs=1e-2)
    assert row["sum_p90"] == pytest.approx(5995.80, abs=1e-2)
    assert row["sum_mean"] == pytest.approx(3254.12, abs=1e-2)
