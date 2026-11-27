"""Tests chặn số liệu dựng cho cặp SKU–cửa hàng không tồn tại và tự động phân giải cửa hàng duy nhất (C4)."""

import json
import re
from typing import Any, Dict

import httpx
import pytest

import backend.core.config as config
from backend.agent.orchestrator import run_agent
from backend.agent.tools.forecast_summary import get_forecasts_summary
from backend.agent.tools.purchase_request import create_purchase_request
from backend.agent.tools.stock_risk import get_stock_risk
from backend.agent.tools.supplier_options import evaluate_supplier_options
from backend.agent.tools.supplier_quotes import get_supplier_quotes
from backend.core.database import execute_sql
from backend.tests.test_agent_timeout import _FakeLLMServer, _tool_call_response


def _ollama_ok() -> bool:
    try:
        execute_sql("SELECT 1;")
        r = httpx.get(f"{config.OLLAMA_BASE_URL.rstrip('/')}/models", timeout=2.0)
        return r.status_code == 200
    except Exception:
        return False


def test_stock_risk_sku_not_at_location():
    """C4.1: ('FOODS_3_363', 'CA_1') -> SKU_NOT_AT_LOCATION, available_locations = ['TX_1'], không có risk_level."""
    res = get_stock_risk("FOODS_3_363", "CA_1")
    assert res["error"] == "SKU_NOT_AT_LOCATION"
    assert res["sku_code"] == "FOODS_3_363"
    assert res["location_id"] == "CA_1"
    assert res["available_locations"] == ["TX_1"]
    assert "risk_level" not in res
    assert "TX_1" in res["message"]


def test_stock_risk_location_not_found():
    """C4.2: ('FOODS_2_074', 'CA_2') -> LOCATION_NOT_FOUND kèm danh sách cửa hàng hợp lệ; SKU lạ -> SKU_NOT_FOUND."""
    res = get_stock_risk("FOODS_2_074", "CA_2")
    assert res["error"] == "LOCATION_NOT_FOUND"
    assert "CA_1" in res["valid_locations"] and "TX_1" in res["valid_locations"]
    assert "risk_level" not in res

    res_sku = get_stock_risk("SKU_KHONG_TON_TAI_999", "CA_1")
    assert res_sku["error"] == "SKU_NOT_FOUND"
    assert "risk_level" not in res_sku


def test_stock_risk_auto_single_location():
    """C4.3: ('FOODS_3_363', None) -> tự động chọn TX_1 và trả location_resolved = 'auto_single'."""
    res = get_stock_risk("FOODS_3_363", None)
    assert "error" not in res, res
    assert res["sku_code"] == "FOODS_3_363"
    assert res["store_code"] == "TX_1"
    assert res["location_resolved"] == "auto_single"
    assert "risk_level" in res


def test_forecast_summary_guard():
    """C4.4: Kiểm tra tương tự cho get_forecasts_summary (và các tool báo giá/đánh giá)."""
    r_pair = get_forecasts_summary("FOODS_3_363", "CA_1")
    assert r_pair["error"] == "SKU_NOT_AT_LOCATION"
    assert r_pair["available_locations"] == ["TX_1"]
    assert "products" not in r_pair

    r_loc = get_forecasts_summary("FOODS_2_074", "CA_2")
    assert r_loc["error"] == "LOCATION_NOT_FOUND"
    assert "CA_1" in r_loc["valid_locations"]

    r_sku = get_forecasts_summary("SKU_LA_000", "CA_1")
    assert r_sku["error"] == "SKU_NOT_FOUND"

    r_auto = get_forecasts_summary("FOODS_3_363", None, horizon_days=7)
    assert "error" not in r_auto, r_auto
    assert r_auto["store_code"] == "TX_1"
    assert r_auto["location_resolved"] == "auto_single"
    assert len(r_auto["products"]) == 1

    # Kiểm tra cả get_supplier_quotes và evaluate_supplier_options
    q_err = get_supplier_quotes("FOODS_3_363", "CA_1", qty=50)
    assert isinstance(q_err, dict) and q_err["error"] == "SKU_NOT_AT_LOCATION"
    ev_err = evaluate_supplier_options("FOODS_3_363", "CA_1", qty=50)
    assert ev_err["error"] == "SKU_NOT_AT_LOCATION"


def test_no_pr_for_invalid_pair(monkeypatch):
    """C4.5: Luồng lập phiếu với cặp không tồn tại -> không tạo phiếu, số phiếu trong DB không đổi."""
    pr_before = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]

    direct = create_purchase_request(
        product_id="FOODS_3_363",
        location_id="CA_1",
        recommended_option="FASTEST",
        summary="Thử tạo phiếu sai kho",
        context={"risk_targets": {}, "evaluations": {}},
    )
    assert direct["error"] == "SKU_NOT_AT_LOCATION"

    def responder(call_idx: int, _payload: Dict[str, Any], _stop) -> Dict[str, Any]:
        if call_idx == 1:
            return _tool_call_response("c1", "get_stock_risk", {"product_id": "FOODS_3_363", "location_id": "CA_1"})
        if call_idx == 2:
            return _tool_call_response(
                "c2",
                "create_purchase_request",
                {"product_id": "FOODS_3_363", "location_id": "CA_1", "recommended_option": "FASTEST", "summary": "Thử ép tạo phiếu"},
            )
        return {
            "id": "done",
            "object": "chat.completion",
            "created": 1,
            "model": "fake",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "FOODS_3_363 không có ở CA_1, chỉ có ở TX_1 nên không lập phiếu."},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 20, "completion_tokens": 20, "total_tokens": 40},
        }

    with _FakeLLMServer(responder) as srv:
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)
        res = run_agent("Kiểm tra tồn kho FOODS_3_363 tại CA_1 và lập phiếu đề xuất mua hàng.", user_id=3)

    pr_after = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]
    assert pr_after == pr_before
    assert res["purchase_request_code"] is None


@pytest.mark.llm
@pytest.mark.ollama
@pytest.mark.timeout(240)
@pytest.mark.skipif(not _ollama_ok(), reason="Ollama không hoạt động.")
def test_llm_foods_3_363_single_location():
    """C4.6: Chạy 3 lần câu 'kiểm tra tồn kho FOODS_3_363' -> tool call dùng TX_1 hoặc để trống location; trả lời có TX_1; không có 'CA_1 ... nguy cơ'."""
    for attempt in range(3):
        res = run_agent("kiểm tra tồn kho FOODS_3_363", user_id=3)
        assert res["status"] == "SUCCEEDED", f"Lần {attempt+1} lỗi: {res}"
        assert res["purchase_request_code"] is None

        tcalls = execute_sql(
            "SELECT tool_name, arguments, result FROM agent_tool_calls WHERE run_id = %(rid)s ORDER BY seq ASC",
            {"rid": res["run_id"]},
        )
        risk_calls = [tc for tc in tcalls if tc["tool_name"] == "get_stock_risk"]
        assert len(risk_calls) >= 1, f"Lần {attempt+1} không gọi get_stock_risk"
        args0 = risk_calls[0]["arguments"]
        if isinstance(args0, str):
            args0 = json.loads(args0)
        loc_arg = args0.get("location_id")
        assert loc_arg in (None, "", "TX_1", 2, "2"), f"Lần {attempt+1} truyền sai location_id={loc_arg}"

        answer = res["final_answer"] or res["response"] or ""
        assert "TX_1" in answer, f"Lần {attempt+1} thiếu TX_1 trong câu trả lời: {answer}"
        assert not re.search(r"CA_1[^\n.]*nguy\s*cơ", answer, flags=re.IGNORECASE), (
            f"Lần {attempt+1} vẫn bịa nguy cơ ở CA_1: {answer}"
        )
