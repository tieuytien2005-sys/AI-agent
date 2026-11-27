import datetime as dt
import math
import re
import subprocess
import sys

import httpx
import pytest
from fastapi.testclient import TestClient

import backend.core.config as config
from backend.agent.orchestrator import finalize_agent_answer, run_agent, verify_answer_numbers
from backend.agent.tools.forecast_summary import get_forecasts_summary
from backend.agent.tools.purchase_request import create_purchase_request
from backend.agent.tools.stock_risk import get_stock_risk
from backend.agent.tools.supplier_options import evaluate_supplier_options
from backend.core.business_date import get_active_forecast_run, get_business_context
from backend.core.database import execute_sql
from backend.core.vn_format import fmt_date, fmt_money, fmt_number
from backend.main import app

client = TestClient(app)


def _db_ok() -> bool:
    try:
        execute_sql("SELECT 1;")
        return True
    except Exception:
        return False


def _ollama_ok() -> bool:
    if not _db_ok():
        return False
    try:
        r = httpx.get(f"{config.OLLAMA_BASE_URL.rstrip('/')}/models", timeout=2.0)
        return r.status_code == 200
    except Exception:
        return False


requires_db = pytest.mark.skipif(not _db_ok(), reason="Không thể kết nối PostgreSQL.")
requires_ollama = pytest.mark.skipif(not _ollama_ok(), reason="Ollama không hoạt động.")


@requires_db
def test_business_date_from_forecast_run(monkeypatch):
    """A7.1: Không ghi đè -> business_date == trained_until của lần chạy dự báo mới nhất, source == FORECAST_RUN."""
    monkeypatch.setattr(config, "BUSINESS_DATE_MODE", "simulation")
    monkeypatch.setattr(config, "SIMULATION_TODAY_OVERRIDE", None)

    active = get_active_forecast_run()
    assert active is not None

    ctx = get_business_context()
    assert ctx["mode"] == "SIMULATION"
    assert ctx["source"] == "FORECAST_RUN"
    assert ctx["business_date"] == str(active["trained_until"])
    assert ctx["forecast_run_id"] == int(active["id"])
    assert ctx["forecast_start"] == str(active["forecast_start"])
    assert ctx["forecast_end"] == str(active["forecast_end"])

    # Kiểm tra luôn endpoint GET /api/system/business-date với vai trò VIEWER
    login = client.post("/api/auth/login", data={"username": "viewer@poc.local", "password": "viewer123"})
    assert login.status_code == 200
    token = login.json()["access_token"]
    resp = client.get("/api/system/business-date", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["business_date"] == ctx["business_date"]
    assert body["source"] == "FORECAST_RUN"
    assert body["history_start"] == "2011-01-29"
    assert body["history_end"] == "2016-05-22"
    assert body["data_label"] == "Walmart M5 (29/01/2011–22/05/2016)"


@requires_db
def test_business_date_override(monkeypatch):
    """A7.2a: SIMULATION_TODAY_OVERRIDE ghi đè ngày nghiệp vụ với source == CONFIG."""
    monkeypatch.setattr(config, "BUSINESS_DATE_MODE", "simulation")
    monkeypatch.setattr(config, "SIMULATION_TODAY_OVERRIDE", "2016-05-15")

    ctx = get_business_context()
    assert ctx["mode"] == "SIMULATION"
    assert ctx["source"] == "CONFIG"
    assert ctx["business_date"] == "2016-05-15"


@requires_db
def test_business_date_live_mode(monkeypatch):
    """A7.2b: BUSINESS_DATE_MODE=live -> dùng ngày hệ thống, source == SYSTEM_CLOCK."""
    monkeypatch.setattr(config, "BUSINESS_DATE_MODE", "live")
    monkeypatch.setattr(config, "SIMULATION_TODAY_OVERRIDE", "2016-05-15")

    ctx = get_business_context()
    assert ctx["mode"] == "LIVE"
    assert ctx["source"] == "SYSTEM_CLOCK"
    assert ctx["business_date"] == dt.date.today().isoformat()


@requires_db
def test_expected_delivery_uses_business_date(monkeypatch):
    """A7.3: expected_delivery_date == business_date + lead_time_days; bỏ qua needed_by_date='2023-12-31'."""
    monkeypatch.setattr(config, "BUSINESS_DATE_MODE", "simulation")
    monkeypatch.setattr(config, "SIMULATION_TODAY_OVERRIDE", None)

    biz = dt.date.fromisoformat(get_business_context()["business_date"])
    ctx = {"business_date": str(biz), "risk_targets": {}, "evaluations": {}}
    get_stock_risk(product_id="FOODS_3_795", location_id="CA_1", context=ctx)
    ev = evaluate_supplier_options(
        product_id="FOODS_3_795",
        location_id="CA_1",
        qty=76,
        needed_by_date="2023-12-31",
        context=ctx,
    )
    assert ev["needed_by_date"] != "2023-12-31"
    for opt in ev["options"].values():
        expected = str(biz + dt.timedelta(days=int(opt["lead_time_days"])))
        assert opt["expected_delivery_date"] == expected


@requires_db
def test_stockout_date_uses_business_date(monkeypatch):
    """A7.4: projected_stockout_date và stockout_date_estimate = business_date + floor(days_of_cover)."""
    monkeypatch.setattr(config, "BUSINESS_DATE_MODE", "simulation")
    monkeypatch.setattr(config, "SIMULATION_TODAY_OVERRIDE", None)

    biz = dt.date.fromisoformat(get_business_context()["business_date"])
    ctx = {"business_date": str(biz), "risk_targets": {}, "evaluations": {}}
    rk = get_stock_risk(product_id="FOODS_3_795", location_id="CA_1", context=ctx)
    expected_stockout = str(biz + dt.timedelta(days=max(0, math.floor(float(rk["days_of_cover"])))))
    assert rk["projected_stockout_date"] == expected_stockout

    ev = evaluate_supplier_options(product_id="FOODS_3_795", location_id="CA_1", qty=76, context=ctx)
    assert ev["stockout_date_estimate"] == expected_stockout


@requires_db
def test_urgency_picks_fastest_for_foods_3_795(monkeypatch):
    """A7.5: FOODS_3_795 @ CA_1 (đủ hàng < 1 ngày) -> FASTEST, basis == URGENCY, reason có chênh lệch chi phí."""
    monkeypatch.setattr(config, "BUSINESS_DATE_MODE", "simulation")
    monkeypatch.setattr(config, "SIMULATION_TODAY_OVERRIDE", None)

    biz = get_business_context()["business_date"]
    ctx = {"business_date": biz, "risk_targets": {}, "evaluations": {}}
    rk = get_stock_risk(product_id="FOODS_3_795", location_id="CA_1", context=ctx)
    assert rk["risk_level"] == "HIGH"
    assert rk["days_of_cover"] < 1.0

    ev = evaluate_supplier_options(product_id="FOODS_3_795", location_id="CA_1", qty=76, context=ctx)
    assert ev["recommended_option"] == "FASTEST"
    assert ev["recommendation_basis"] == "URGENCY"

    cost_diff = round(ev["options"]["FASTEST"]["total_value"] - ev["options"]["BALANCED"]["total_value"], 2)
    assert fmt_money(abs(cost_diff), ev["currency"]) in ev["recommendation_reason"]
    assert "Khẩn cấp" in ev["recommendation_reason"]


@requires_db
def test_low_risk_uses_score(monkeypatch):
    """A7.6: Một SKU rủi ro LOW -> basis == SCORE."""
    monkeypatch.setattr(config, "BUSINESS_DATE_MODE", "simulation")
    monkeypatch.setattr(config, "SIMULATION_TODAY_OVERRIDE", None)

    biz = get_business_context()["business_date"]
    ctx = {"business_date": biz, "risk_targets": {}, "evaluations": {}}
    rk = get_stock_risk(product_id="FOODS_2_130", location_id="CA_1", context=ctx)
    assert rk["risk_level"] in ("LOW", "NONE")

    ev = evaluate_supplier_options(product_id="FOODS_2_130", location_id="CA_1", qty=50, context=ctx)
    assert ev["recommendation_basis"] == "SCORE"
    scores = {k: float(v["score"]) for k, v in ev["options"].items()}
    assert scores[ev["recommended_option"]] == max(scores.values())


def test_final_answer_fallback():
    """A7.7: Mô hình trả câu không có số -> SERVER_TEMPLATE có số P50 / P90 và khoảng ngày."""
    tool_history = [
        (
            "get_stock_risk",
            {"sku_code": "FOODS_3_795", "store_code": "CA_1", "on_hand": 1, "risk_level": "HIGH", "days_of_cover": 0.4},
        ),
        (
            "get_forecasts_summary",
            {
                "store_code": "CA_1",
                "products": [
                    {
                        "sku_code": "FOODS_3_795",
                        "store_code": "CA_1",
                        "horizon_days": 7,
                        "period_start": "2016-06-02",
                        "period_end": "2016-06-08",
                        "total_demand_p50": 20.0,
                        "total_demand_p90": 47.4,
                        "avg_daily_p50": 2.85,
                        "avg_daily_p90": 6.77,
                    }
                ],
            },
        ),
    ]
    ans, src, unverified = finalize_agent_answer(
        raw_model_answer="Hoàn thành phân tích và xử lý yêu cầu. Không có phiếu tạo.",
        tool_results_history=tool_history,
    )
    assert src == "SERVER_TEMPLATE"
    assert "02/06–08/06/2016" in ans
    assert "20" in ans and "47" in ans
    assert "P50" in ans and "P90" in ans
    assert unverified == []


def test_unverified_numbers_flagged():
    """A7.8: final_answer chứa số không có trong kết quả tool -> nằm trong final_answer_unverified_numbers."""
    tool_results = [
        {
            "sku_code": "FOODS_3_795",
            "store_code": "CA_1",
            "horizon_days": 7,
            "total_demand_p50": 20.0,
            "total_demand_p90": 47.4,
            "avg_daily_p50": 2.85,
            "on_hand": 1,
        }
    ]
    ans = (
        "Dự báo 7 ngày (02/06–08/06/2016) cho FOODS_3_795 tại CA_1: "
        "P50 khoảng 20 đv, nhưng tôi ước tính thêm 350 đv và giá 99,5 USD."
    )
    unverified = verify_answer_numbers(ans, tool_results)
    assert 350 in unverified
    assert 99.5 in unverified
    assert 20 not in unverified
    assert 7 not in unverified


@requires_db
def test_summary_vn_format(monkeypatch):
    """A7.9: summary dùng dấu phẩy thập phân ('1,95' / '1,63'), định dạng ngày dd/MM/yyyy, không còn '2026-'."""
    monkeypatch.setattr(config, "BUSINESS_DATE_MODE", "simulation")
    monkeypatch.setattr(config, "SIMULATION_TODAY_OVERRIDE", None)

    biz = get_business_context()["business_date"]
    ctx = {
        "user_prompt": "Phân tích rủi ro tồn kho cho SKU FOODS_3_795 tại kho CA_1 và tạo đề xuất mua hàng.",
        "business_date": biz,
        "risk_targets": {},
        "evaluations": {},
        "limitations_and_skipped_checks": {},
    }
    rk = get_stock_risk(product_id="FOODS_3_795", location_id="CA_1", context=ctx)
    ev = evaluate_supplier_options(product_id=rk["product_id"], location_id=rk["location_id"], qty=76, context=ctx)
    res = create_purchase_request(
        product_id=rk["product_id"],
        location_id=rk["location_id"],
        recommended_option=ev["recommended_option"],
        summary="Bổ sung hàng khẩn cấp.",
        context=ctx,
    )
    assert "error" not in res, res
    try:
        summary = res["summary"]
        assert "2026-" not in summary
        assert re.search(r"\d+,\d{2} USD", summary)
        assert fmt_date(ev["options"][ev["recommended_option"]]["expected_delivery_date"]) in summary
        assert res["business_date"] == biz
        assert res["recommendation_basis"] == "URGENCY"
        assert fmt_number(1.63, 2) == "1,63"
    finally:
        execute_sql("DELETE FROM purchase_requests WHERE id = %(rid)s", {"rid": res["request_id"]})


@requires_db
def test_crud_no_leftover():
    """A7.10: Chạy bộ test_crud.py xong, số phiếu PR-T-% trong DB không đổi."""
    before = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests WHERE code LIKE 'PR-T-%%'")[0]["cnt"]
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "backend/tests/test_crud.py", "-q"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, f"test_crud.py failed:\n{proc.stdout}\n{proc.stderr}"
    after = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests WHERE code LIKE 'PR-T-%%'")[0]["cnt"]
    assert after == before


@pytest.mark.llm
@pytest.mark.ollama
@pytest.mark.timeout(240)
@requires_ollama
def test_e2e_forecast_question():
    """A7.11: Câu hỏi phiên #51 -> không lập phiếu, final_answer có số dự báo trung bình (~22.9) và khoảng ngày 23/05–29/05/2016."""
    prompt = "tuần sau mặt hàng foods 3 795 ở cửa hàng ca 1 chắc bán được khoảng bao nhiêu cái vậy?"
    res = run_agent(prompt=prompt, user_id=4)
    assert res["status"] == "SUCCEEDED"
    assert res["purchase_request_code"] is None
    assert res["final_answer"]
    assert res["final_answer_source"] in ("MODEL", "MODEL_SLOTS", "SERVER_TEMPLATE")

    ans = res["final_answer"]
    # Kiểm tra có con số dự báo trung bình (~22.9, chấp nhận 20..25) và nhắc tới khoảng ngày 23/05–29/05/2016
    nums = [float(x.replace(",", ".")) for x in re.findall(r"\b\d+(?:[.,]\d+)?\b", ans)]
    assert any(20.0 <= n <= 25.0 for n in nums), f"Không thấy số dự báo trung bình (~22.9) trong final_answer: {ans}"
    assert ("23/05" in ans or "23/5" in ans or "2016-05-23" in ans) and ("29/05" in ans or "29/5" in ans or "2016-05-29" in ans), (
        f"Không thấy khoảng ngày 23/05–29/05/2016 trong final_answer: {ans}"
    )
