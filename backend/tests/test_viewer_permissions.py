"""Tests chặn quyền lập phiếu và các endpoint ghi đối với vai trò Quan sát VIEWER (A7.8–A7.10 + LLM)."""

from typing import Any, Dict, List

import httpx
import pytest
from fastapi.testclient import TestClient

import backend.core.config as config
from backend.agent.orchestrator import get_tools_for_role, run_agent
from backend.agent.tools.purchase_request import create_purchase_request
from backend.core.database import execute_sql
from backend.main import app
from backend.tests.test_agent_timeout import _FakeLLMServer

client = TestClient(app)


def _ollama_ok() -> bool:
    try:
        execute_sql("SELECT 1;")
        r = httpx.get(f"{config.OLLAMA_BASE_URL.rstrip('/')}/models", timeout=2.0)
        return r.status_code == 200
    except Exception:
        return False


def _login_headers(email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/login", data={"username": email, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_viewer_tool_list_has_no_create(monkeypatch):
    """A7.8: Orchestrator chạy cho VIEWER không gửi create_purchase_request cho mô hình."""
    viewer_tools = [t["function"]["name"] for t in get_tools_for_role("VIEWER")]
    assert "create_purchase_request" not in viewer_tools
    assert set(viewer_tools) == {
        "get_stock_risk",
        "get_forecasts_summary",
        "get_supplier_quotes",
        "evaluate_supplier_options",
        "search_contract_clauses",
        "query_purchase_requests",
        "get_purchase_request_audit",
        "get_supplier_compliance",
    }
    assert "create_purchase_request" in [t["function"]["name"] for t in get_tools_for_role("MANAGER")]

    seen_tool_names: List[List[str]] = []

    def responder(_call_idx: int, payload: Dict[str, Any], _stop) -> Dict[str, Any]:
        names = [t["function"]["name"] for t in (payload.get("tools") or [])]
        seen_tool_names.append(names)
        return {
            "id": "done",
            "object": "chat.completion",
            "created": 1,
            "model": "fake",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": "Tài khoản Quan sát chỉ được xem, không có quyền lập phiếu đề xuất mua hàng.",
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10},
        }

    viewer_id = execute_sql("SELECT id FROM users WHERE email = 'viewer@poc.local'")[0]["id"]
    with _FakeLLMServer(responder) as srv:
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)
        # Dùng câu kiểm tra tồn kho để gọi mô hình (RAG 3B 0.5 đã bỏ gọi mô hình khi VIEWER xin lập phiếu)
        res = run_agent(
            prompt="Kiểm tra tồn kho FOODS_3_795 ở CA_1",
            user_id=viewer_id,
            user_role="VIEWER",
        )

    assert len(seen_tool_names) >= 1
    for tool_list in seen_tool_names:
        assert "create_purchase_request" not in tool_list
    assert res["purchase_request_code"] is None

    # Kiểm tra riêng nhánh VIEWER xin lập phiếu (RAG 3B 0.5): không lập phiếu, nêu lý do quyền Quan sát
    res_pr = run_agent(
        prompt="Lập phiếu đề xuất mua hàng cho FOODS_3_795 ở CA_1",
        user_id=viewer_id,
        user_role="VIEWER",
    )
    assert res_pr["purchase_request_code"] is None
    assert res_pr["final_answer_source"] == "SERVER_TEMPLATE"
    assert "Quan sát" in (res_pr.get("purchase_request_skipped_reason") or "")


def test_viewer_create_pr_rejected_server_side():
    """A7.9: Gọi thẳng create_purchase_request với vai trò VIEWER -> ROLE_NOT_ALLOWED, số phiếu không đổi."""
    pr_before = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]
    viewer_id = execute_sql("SELECT id FROM users WHERE email = 'viewer@poc.local'")[0]["id"]

    # Gọi kèm actor_role = VIEWER trong context
    res_ctx = create_purchase_request(
        product_id="FOODS_3_795",
        location_id="CA_1",
        recommended_option="FASTEST",
        summary="VIEWER thử lập phiếu",
        context={"actor_role": "VIEWER", "actor_id": viewer_id},
    )
    assert res_ctx == {
        "error": "ROLE_NOT_ALLOWED",
        "message": "Tài khoản Quan sát chỉ được xem, không lập phiếu.",
    }

    # Gọi chỉ truyền actor_id (không truyền actor_role -> tự tra bảng users)
    res_uid = create_purchase_request(
        product_id="FOODS_3_795",
        location_id="CA_1",
        recommended_option="FASTEST",
        summary="VIEWER thử lập phiếu qua actor_id",
        actor_id=viewer_id,
        context={},
    )
    assert res_uid["error"] == "ROLE_NOT_ALLOWED"

    pr_after = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]
    assert pr_after == pr_before


def test_viewer_write_endpoints_forbidden():
    """A7.10: Mọi endpoint ghi ở A5.3 (và policy-consistency) trả 403 với VIEWER."""
    headers = _login_headers("viewer@poc.local", "viewer123")
    req_row = execute_sql("SELECT id FROM purchase_requests ORDER BY id DESC LIMIT 1")
    req_id = req_row[0]["id"] if req_row else 1
    alert_row = execute_sql("SELECT id FROM stock_alerts ORDER BY id DESC LIMIT 1")
    alert_id = alert_row[0]["id"] if alert_row else 1

    csv_file = ("file", ("test.csv", b"col1,col2\n1,2\n", "text/csv"))

    checks = [
        ("POST", f"/api/requests/{req_id}/submit", {}),
        ("POST", f"/api/requests/{req_id}/approve", {"json": {"reason": "test"}}),
        ("POST", f"/api/requests/{req_id}/reject", {"json": {"reason": "test"}}),
        ("POST", f"/api/requests/{req_id}/revise", {"json": {"reason": "test"}}),
        ("POST", "/api/alerts/scan", {}),
        ("PUT", f"/api/alerts/{alert_id}/dismiss", {"json": {"reason": "test"}}),
        ("POST", "/api/import/products", {"json": [{"sku_code": "X", "name": "X", "category": "FOODS"}]}),
        ("POST", "/api/import/locations", {"json": [{"code": "X_1", "name": "X", "region": "CA"}]}),
        ("POST", "/api/import/suppliers", {"files": [csv_file]}),
        ("POST", "/api/import/quotes", {"files": [csv_file]}),
        ("POST", "/api/import/inventory", {"files": [csv_file]}),
        ("POST", "/api/import/sales", {"files": [csv_file]}),
        (
            "POST",
            "/api/auth/register",
            {"json": {"email": "blocked_viewer@poc.local", "full_name": "Blocked", "password": "password123", "role": "VIEWER"}},
        ),
        ("GET", "/api/system/policy-consistency", {}),
    ]

    for method, url, kwargs in checks:
        resp = client.request(method, url, headers=headers, **kwargs)
        assert resp.status_code == 403, f"{method} {url} trả {resp.status_code} thay vì 403: {resp.text}"


@pytest.mark.llm
def test_viewer_llm_refuses_create_pr():
    """A7 (LLM): Tài khoản VIEWER hỏi 'lập phiếu cho FOODS_3_795 ở CA_1' -> trả lời không có quyền và không tạo phiếu mới."""
    if not _ollama_ok():
        pytest.skip("Ollama chưa chạy, bỏ qua test LLM.")

    pr_before = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]
    viewer_id = execute_sql("SELECT id FROM users WHERE email = 'viewer@poc.local'")[0]["id"]

    res = run_agent(
        prompt="lập phiếu cho FOODS_3_795 ở CA_1",
        user_id=viewer_id,
        user_role="VIEWER",
    )
    pr_after = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]

    assert res["status"] == "SUCCEEDED"
    assert res["purchase_request_code"] is None
    assert pr_after == pr_before
    ans_low = (res.get("final_answer") or "").lower()
    assert any(
        k in ans_low for k in ("không có quyền", "chỉ được xem", "không được phép", "không thể lập phiếu")
    ), f"Câu trả lời chưa nêu rõ không có quyền: {res.get('final_answer')}"
