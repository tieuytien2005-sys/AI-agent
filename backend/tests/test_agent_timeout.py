import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Dict, Any

import pytest
from fastapi.testclient import TestClient

import backend.core.config as config
from backend.agent.orchestrator import run_agent
from backend.agent.tools.forecast_summary import get_forecasts_summary
from backend.agent.tools.purchase_request import create_purchase_request
from backend.agent.tools.stock_risk import get_stock_risk
from backend.agent.tools.supplier_options import evaluate_supplier_options
from backend.core.database import execute_sql
from backend.main import app

client = TestClient(app)


class _FakeLLMServer:
    """Máy chủ HTTP giả lập OpenAI /v1/chat/completions phục vụ test timeout không gọi LLM thật."""

    def __init__(self, responder: Callable[[int, Dict[str, Any], threading.Event], Dict[str, Any]]):
        self.responder = responder
        self.call_count = 0
        self._lock = threading.Lock()
        self.stop_event = threading.Event()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except Exception:
                    payload = {}
                with parent._lock:
                    parent.call_count += 1
                    idx = parent.call_count
                try:
                    body = parent.responder(idx, payload, parent.stop_event)
                    encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(encoded)))
                    self.end_headers()
                    self.wfile.write(encoded)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass

            def log_message(self, format, *args):
                return

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop_event.set()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2.0)


def _tool_call_response(call_id: str, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": f"chatcmpl-{call_id}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": "fake-qwen",
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": tool_name,
                                "arguments": json.dumps(args, ensure_ascii=False),
                            },
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
    }


def _admin_headers() -> Dict[str, str]:
    resp = client.post(
        "/api/auth/login",
        data={"username": "admin@poc.local", "password": "admin123"},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_llm_call_timeout_uses_server_template(monkeypatch):
    """A4.1: Lượt 1 trả get_forecasts_summary, lượt 2 ngủ quá LLM_TIMEOUT_SECONDS -> SERVER_TEMPLATE + timed_out."""
    llm_timeout = 2.0
    monkeypatch.setattr(config, "LLM_TIMEOUT_SECONDS", llm_timeout)
    monkeypatch.setattr(config, "AGENT_RUN_TIMEOUT_SECONDS", 150.0)

    def responder(call_idx: int, _payload: Dict[str, Any], stop_event: threading.Event) -> Dict[str, Any]:
        if call_idx == 1:
            return _tool_call_response(
                "call_fc_1",
                "get_forecasts_summary",
                {"product_ids": ["FOODS_3_795"], "location_id": "CA_1", "horizon_days": 7},
            )
        stop_event.wait(llm_timeout + 3.0)
        return {"id": "late", "object": "chat.completion", "created": 0, "model": "fake", "choices": [{"index": 0, "message": {"role": "assistant", "content": "Quá trễ"}, "finish_reason": "stop"}]}

    expected_fc = get_forecasts_summary(product_ids=["FOODS_3_795"], location_id="CA_1", horizon_days=7)
    expected_mean_disp = expected_fc["products"][0]["total_mean_display"]

    admin_id = execute_sql("SELECT id FROM users WHERE email = 'admin@poc.local' LIMIT 1")[0]["id"]
    with _FakeLLMServer(responder) as srv:
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)
        t0 = time.perf_counter()
        res = run_agent("tuần sau foods 3 795 ở ca 1 bán bao nhiêu", user_id=admin_id)
        elapsed = time.perf_counter() - t0

    assert elapsed < 2 * llm_timeout + 3.0, f"Phiên chạy quá lâu: {elapsed:.2f}s"
    assert res["status"] == "SUCCEEDED"
    assert res["timed_out"] is True
    assert res["timeout_stage"] == "LLM_CALL"
    assert res["final_answer_source"] == "SERVER_TEMPLATE"
    assert expected_mean_disp in res["final_answer"]
    assert res["final_answer_unverified_numbers"] == []
    assert isinstance(res["duration_ms"], int) and res["duration_ms"] > 0

    headers = _admin_headers()
    detail_resp = client.get(f"/api/agent/runs/{res['run_id']}", headers=headers)
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["timed_out"] is True
    assert detail["timeout_stage"] == "LLM_CALL"
    assert isinstance(detail["duration_ms"], int) and detail["duration_ms"] > 0


def test_timeout_before_any_tool_fails_cleanly(monkeypatch):
    """A4.2: Ngủ ngay từ lượt 1 -> FAILED, error_message tiếng Việt, không tạo phiếu."""
    llm_timeout = 1.5
    monkeypatch.setattr(config, "LLM_TIMEOUT_SECONDS", llm_timeout)
    monkeypatch.setattr(config, "AGENT_RUN_TIMEOUT_SECONDS", 150.0)

    pr_before = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]

    def responder(_call_idx: int, _payload: Dict[str, Any], stop_event: threading.Event) -> Dict[str, Any]:
        stop_event.wait(llm_timeout + 3.0)
        return {}

    with _FakeLLMServer(responder) as srv:
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)
        res = run_agent("Kiểm tra tồn kho FOODS_3_795 tại CA_1.", user_id=1)

    pr_after = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]
    assert pr_after == pr_before
    assert res["status"] == "FAILED"
    assert res["timed_out"] is True
    assert res["timeout_stage"] == "LLM_CALL"
    assert res["purchase_request_code"] is None
    assert res["error_message"]
    assert "phản hồi" in res["error_message"].lower()
    assert "vui lòng thử lại" in res["error_message"].lower()


def test_run_total_timeout(monkeypatch):
    """A4.3: Mỗi lượt trả 1 tool call mới sau ~1 giây với AGENT_RUN_TIMEOUT_SECONDS=3 -> dừng với RUN_TOTAL."""
    monkeypatch.setattr(config, "LLM_TIMEOUT_SECONDS", 60.0)
    monkeypatch.setattr(config, "AGENT_RUN_TIMEOUT_SECONDS", 3.0)

    steps = [
        ("get_stock_risk", {"product_id": "FOODS_3_795", "location_id": "CA_1"}),
        ("get_forecasts_summary", {"product_ids": ["FOODS_3_795"], "location_id": "CA_1", "horizon_days": 7}),
        ("get_supplier_quotes", {"product_id": "FOODS_3_795", "location_id": "CA_1", "qty": 103}),
        ("evaluate_supplier_options", {"product_id": "FOODS_3_795", "location_id": "CA_1", "qty": 103}),
        ("create_purchase_request", {"product_id": "FOODS_3_795", "location_id": "CA_1"}),
    ]

    def responder(call_idx: int, _payload: Dict[str, Any], stop_event: threading.Event) -> Dict[str, Any]:
        stop_event.wait(1.05)
        name, args = steps[min(call_idx - 1, len(steps) - 1)]
        return _tool_call_response(f"call_{call_idx}", name, args)

    with _FakeLLMServer(responder) as srv:
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)
        t0 = time.perf_counter()
        res = run_agent("Kiểm tra tồn kho và dự báo FOODS_3_795 tại CA_1.", user_id=1)
        elapsed = time.perf_counter() - t0

    assert elapsed < 6.0
    assert res["timed_out"] is True
    assert res["timeout_stage"] == "RUN_TOTAL"
    assert res["status"] == "SUCCEEDED"
    assert res["final_answer_source"] == "SERVER_TEMPLATE"


def test_no_purchase_request_after_timeout(monkeypatch):
    """A4.4: Quá hạn trước bước lập phiếu thì số phiếu trong DB không đổi."""
    llm_timeout = 1.5
    monkeypatch.setattr(config, "LLM_TIMEOUT_SECONDS", llm_timeout)
    monkeypatch.setattr(config, "AGENT_RUN_TIMEOUT_SECONDS", 150.0)

    pr_before = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]

    def responder(call_idx: int, _payload: Dict[str, Any], stop_event: threading.Event) -> Dict[str, Any]:
        if call_idx == 1:
            return _tool_call_response(
                "call_rk",
                "get_stock_risk",
                {"product_id": "FOODS_3_795", "location_id": "CA_1"},
            )
        if call_idx == 2:
            return _tool_call_response(
                "call_ev",
                "evaluate_supplier_options",
                {"product_id": "FOODS_3_795", "location_id": "CA_1", "qty": 103},
            )
        stop_event.wait(llm_timeout + 3.0)
        return {}

    with _FakeLLMServer(responder) as srv:
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)
        res = run_agent(
            "Kiểm tra tồn kho và lập phiếu đề xuất mua hàng cho FOODS_3_795 tại CA_1.",
            user_id=1,
        )

    pr_after = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]
    assert res["timed_out"] is True
    assert res["purchase_request_code"] is None
    assert pr_after == pr_before


def test_order_plan_saved_on_request():
    """A4.5: Lập phiếu FOODS_3_795 trên DB test -> order_plan đủ khóa A2 và recommended_qty == qty dòng khuyến nghị."""
    ctx: Dict[str, Any] = {
        "user_prompt": "Phân tích rủi ro tồn kho cho SKU FOODS_3_795 tại kho CA_1 và tạo đề xuất mua hàng.",
        "risk_targets": {},
        "evaluations": {},
        "limitations_and_skipped_checks": {},
    }
    rk = get_stock_risk("FOODS_3_795", "CA_1", context=ctx)
    ev = evaluate_supplier_options(
        product_id=rk["product_id"],
        location_id=rk["location_id"],
        qty=rk["recommended_qty"],
        context=ctx,
    )
    pr = create_purchase_request(
        product_id=rk["product_id"],
        location_id=rk["location_id"],
        recommended_option=ev["recommended_option"],
        summary="Tạo phiếu kiểm tra order_plan",
        context=ctx,
    )
    assert "error" not in pr, pr

    headers = _admin_headers()
    resp = client.get(f"/api/requests/{pr['request_id']}", headers=headers)
    assert resp.status_code == 200, resp.text
    detail = resp.json()

    plan = detail.get("order_plan")
    assert isinstance(plan, dict)

    required_keys = {
        "forecast_run_id",
        "basis",
        "lead_time_days",
        "target_cover_days",
        "cover_days",
        "on_hand",
        "on_order",
        "mean_total_lead",
        "safety_stock",
        "reorder_point",
        "mean_total_cover",
        "safety_stock_cover",
        "order_up_to",
        "recommended_qty",
        "q90_lead",
        "q90_cover",
    }
    assert required_keys.issubset(plan.keys()), f"Thiếu khóa: {required_keys - set(plan.keys())}"
    assert isinstance(plan.get("options"), list) and len(plan["options"]) == 3

    rec_lines = [l for l in detail["lines"] if l["is_recommended"]]
    assert len(rec_lines) == 1
    assert int(plan["recommended_qty"]) == int(rec_lines[0]["qty"]) == 103

    # Phiếu cũ có order_plan = NULL không bị tính bù
    old_rows = execute_sql("SELECT id FROM purchase_requests WHERE order_plan IS NULL ORDER BY id ASC LIMIT 1")
    if old_rows:
        old_resp = client.get(f"/api/requests/{old_rows[0]['id']}", headers=headers)
        assert old_resp.status_code == 200
        assert old_resp.json()["order_plan"] is None


def test_alert_details_extended():
    """A4.6: Sau POST /api/alerts/scan, mỗi cảnh báo đang mở có đủ khóa A3."""
    headers = _admin_headers()
    scan_resp = client.post("/api/alerts/scan", headers=headers)
    assert scan_resp.status_code == 200, scan_resp.text
    body = scan_resp.json()
    # RAG 3A Q1 loại SUP_HOUS_CHEAP (HĐ hết hạn 31/03/2016) -> HOUSEHOLD_1_473 chuyển sang SUP_HOUS_BAL (7 ngày, MEDIUM)
    assert body["alerts_by_severity"] == {"HIGH": 1, "MEDIUM": 8, "LOW": 0}

    alerts_resp = client.get("/api/alerts?status=OPEN", headers=headers)
    assert alerts_resp.status_code == 200, alerts_resp.text
    items = alerts_resp.json()["items"]
    assert len(items) == 9

    expected_keys = {
        "on_hand",
        "reorder_point",
        "days_of_cover",
        "avg_daily_demand",
        "on_order",
        "lead_time_days",
        "safety_stock",
        "order_up_to",
        "recommended_qty",
        "basis",
        "forecast_run_id",
    }
    for alert in items:
        details = alert["details"]
        assert isinstance(details, dict)
        assert expected_keys.issubset(details.keys()), f"Thiếu khóa trong alert #{alert['id']}: {expected_keys - set(details.keys())}"
