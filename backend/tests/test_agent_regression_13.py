"""Tests sửa lỗi hồi quy bộ G (Fix 13: F2.1–F2.4)."""
import json

import httpx
import pytest

import backend.core.config as config
from backend.agent.answer_slots import build_answer_slots, validate_slot_answer
from backend.agent.orchestrator import run_agent
from backend.agent.tool_registry import execute_tool, normalize_sku_mentions
from backend.agent.tools.stock_risk import get_stock_risk
from backend.core.database import execute_sql
from backend.tests.test_agent_timeout import _FakeLLMServer, _tool_call_response


def _ollama_ok() -> bool:
    try:
        execute_sql("SELECT 1;")
        r = httpx.get(f"{config.OLLAMA_BASE_URL.rstrip('/')}/models", timeout=2.0)
        return r.status_code == 200
    except Exception:
        return False


def test_stock_risk_registers_full_recommended_slots():
    """1. Sau get_stock_risk, danh mục ô có đủ pa_khuyen_nghi.* ứng với recommended_option và KHÔNG có .ma, .trang_thai."""
    for sku, store in (("FOODS_2_285", "TX_1"), ("FOODS_2_347", "TX_1")):
        rk = get_stock_risk(sku, store, context={"business_date": "2016-05-22"})
        assert "error" not in rk, rk
        slots, _ = build_answer_slots([("get_stock_risk", rk)])

        for suffix in ("ten", "thoi_gian_giao", "so_luong", "don_gia", "tong_tien", "diem"):
            key = f"pa_khuyen_nghi.{suffix}"
            assert key in slots, f"Thiếu ô {key} cho {sku}@{store}: {sorted(slots)}"
        if rk["recommended_option"].get("expected_delivery_date"):
            assert "pa_khuyen_nghi.ngay_giao" in slots

        assert "pa_khuyen_nghi.ma" not in slots
        assert "pa_khuyen_nghi.trang_thai" not in slots
        for forbidden in ("pa_nhanh_nhat.ten", "pa_can_bang.ten", "pa_re_nhat.ten"):
            assert forbidden not in slots


def test_numbers_from_question_allowed():
    """2. Con số xuất hiện trong câu hỏi được chấp nhận; con số lạ vẫn vi phạm."""
    slots, opt_sids = build_answer_slots(
        [
            (
                "get_forecasts_summary",
                {
                    "store_code": "TX_1",
                    "products": [
                        {
                            "sku_code": "HOUSEHOLD_1_277",
                            "store_code": "TX_1",
                            "basis": "MEAN",
                            "horizon_days": 28,
                            "period_start": "2016-05-23",
                            "period_end": "2016-06-19",
                            "total_mean": 48.2,
                            "total_low": 38.6,
                            "total_high": 64.3,
                        }
                    ],
                },
            )
        ]
    )
    q = "Dự báo 28 ngày tới HOUSEHOLD_1_277 ở TX_1"

    errs_ok = validate_slot_answer(
        "Dự báo 28 ngày tới cho HOUSEHOLD_1_277 tại TX_1 là {du_bao_28.tb}, khoảng {du_bao_28.khoang}.",
        slots,
        opt_sids,
        user_prompt=q,
    )
    assert errs_ok == [], errs_ok

    errs_bad = validate_slot_answer(
        "Dự báo 29 ngày tới cho HOUSEHOLD_1_277 tại TX_1 là {du_bao_28.tb}.",
        slots,
        opt_sids,
        user_prompt=q,
    )
    assert any("29" in e and "chữ số nằm ngoài ô" in e.lower() for e in errs_bad), errs_bad


def test_normalize_sku_mentions():
    """3. Chuẩn hóa nhiều cách viết SKU hợp lệ về FOODS_2_082; SKU không có trong products trả rỗng."""
    for variant in ("foods 2 082", "FOODS 2_082", "foods_2_082", "Foods-2-082"):
        assert normalize_sku_mentions(f"cho hỏi {variant} ở ca 1") == ["FOODS_2_082"]
    assert normalize_sku_mentions("cho hỏi foods 9 999 ở ca 1") == []


def test_sku_corrected_in_tool_call(monkeypatch, caplog):
    """4. Công cụ nhận FOODS_3_2082 nhưng câu hỏi có 'foods 2 082' -> chạy FOODS_2_082, có sku_corrected_from và log INFO."""
    ctx = {"user_prompt": "foods 2 082 cửa hàng ca 1 tuần tới bán chừng nào"}
    with caplog.at_level("INFO", logger="procurement_backend"):
        raw = execute_tool(
            "get_forecasts_summary",
            {"product_ids": ["FOODS_3_2082"], "location_id": "CA_1", "horizon_days": 7},
            context=ctx,
        )
    res = json.loads(raw)
    assert "error" not in res, res
    assert res["products"][0]["sku_code"] == "FOODS_2_082"
    assert res["sku_corrected_from"] == "FOODS_3_2082"
    assert any("FOODS_3_2082" in rec.message and "FOODS_2_082" in rec.message for rec in caplog.records)

    # Không có SKU hợp lệ hoặc có 2 SKU hợp lệ -> giữ nguyên SKU_NOT_FOUND
    res_none = json.loads(
        execute_tool(
            "get_forecasts_summary",
            {"product_ids": ["FOODS_3_2082"], "location_id": "CA_1", "horizon_days": 7},
            context={"user_prompt": "foods 9 999 tuần tới bán bao nhiêu"},
        )
    )
    assert res_none["error"] == "SKU_NOT_FOUND"

    res_multi = json.loads(
        execute_tool(
            "get_forecasts_summary",
            {"product_ids": ["FOODS_3_2082"], "location_id": "CA_1", "horizon_days": 7},
            context={"user_prompt": "so sánh foods 2 082 và foods 2 074 ở ca 1"},
        )
    )
    assert res_multi["error"] == "SKU_NOT_FOUND"

    # Kiểm tra ghi sku_corrected_from vào agent_tool_calls qua run_agent
    def responder(call_idx: int, _payload, _stop):
        if call_idx == 1:
            return _tool_call_response(
                "c_bad_sku",
                "get_forecasts_summary",
                {"product_ids": ["FOODS_3_2082"], "location_id": "CA_1", "horizon_days": 7},
            )
        return {
            "id": "ok",
            "object": "chat.completion",
            "created": 1,
            "model": "fake",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": "Dự báo cho FOODS_2_082 tại CA_1 là {du_bao_7.tb}, khoảng {du_bao_7.khoang}.",
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
        }

    uid = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]
    with _FakeLLMServer(responder) as srv:
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)
        run_res = run_agent("foods 2 082 cửa hàng ca 1 tuần tới bán chừng nào", user_id=uid, user_role="MANAGER")
    assert run_res["status"] == "SUCCEEDED"
    assert run_res["final_answer_source"] == "MODEL_SLOTS"
    tc = execute_sql(
        "SELECT tool_name, arguments, result FROM agent_tool_calls WHERE run_id = %(rid)s ORDER BY seq ASC",
        {"rid": run_res["run_id"]},
    )
    assert [r["tool_name"] for r in tc] == ["get_forecasts_summary"]
    tc_args = json.loads(tc[0]["arguments"]) if isinstance(tc[0]["arguments"], str) else tc[0]["arguments"]
    tc_res = json.loads(tc[0]["result"]) if isinstance(tc[0]["result"], str) else tc[0]["result"]
    assert tc_args["sku_corrected_from"] == "FOODS_3_2082"
    assert tc_res["sku_corrected_from"] == "FOODS_3_2082"


def test_no_pr_claim_slots_without_create():
    """5. Dùng {pa_khuyen_nghi.ma} khi chưa lập phiếu thì vi phạm."""
    rk = get_stock_risk("FOODS_2_347", "TX_1", context={"business_date": "2016-05-22"})
    slots, opt_sids = build_answer_slots([("get_stock_risk", rk)], created_pr_code=None)
    errs = validate_slot_answer(
        "Đã lập phiếu {pa_khuyen_nghi.ma} ở trạng thái {pa_khuyen_nghi.trang_thai} cho FOODS_2_347.",
        slots,
        opt_sids,
    )
    assert any("pa_khuyen_nghi.ma" in e for e in errs), errs
    assert any("pa_khuyen_nghi.trang_thai" in e for e in errs), errs


@pytest.mark.llm
@pytest.mark.timeout(240)
@pytest.mark.skipif(not _ollama_ok(), reason="Ollama không hoạt động.")
def test_llm_forecast_only_tools():
    """6. G05 và G11 chỉ gọi công cụ dự báo (không gọi get_stock_risk)."""
    mgr_id = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]
    prompts = [
        "cho mình xin dự báo tuần sau của foods_2_347 ở tx1",
        "Dự báo bán hàng 7 ngày tới cho FOODS_3_706 tại TX_1",
    ]
    for p in prompts:
        res = run_agent(prompt=p, user_id=mgr_id, user_role="MANAGER")
        assert res["status"] == "SUCCEEDED", res
        tcalls = execute_sql(
            "SELECT tool_name FROM agent_tool_calls WHERE run_id = %(rid)s ORDER BY seq ASC",
            {"rid": res["run_id"]},
        )
        tools = [r["tool_name"] for r in tcalls]
        assert tools == ["get_forecasts_summary"], f"Prompt '{p}' gọi tools={tools}"


@pytest.mark.llm
@pytest.mark.timeout(240)
@pytest.mark.skipif(not _ollama_ok(), reason="Ollama không hoạt động.")
def test_llm_g02_sku():
    """7. G02 trả lời đúng 13,0 và khoảng 8,7–19,9."""
    mgr_id = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]
    res = run_agent(
        prompt="foods 2 082 cửa hàng ca 1 tuần tới bán chừng nào",
        user_id=mgr_id,
        user_role="MANAGER",
    )
    assert res["status"] == "SUCCEEDED", res
    ans = res.get("final_answer") or res.get("response") or ""
    assert "13,0" in ans, ans
    assert "8,7–19,9" in ans, ans
