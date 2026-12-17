"""Kiểm thử hồi quy 4G3 (J1): máy chủ tự gọi tiếp evaluate_supplier_options / create_purchase_request khi mô hình dừng giữa chừng."""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple

from backend.agent import orchestrator as orch
from backend.agent import tool_registry as tr
from backend.core.database import execute_sql


def _install_fake_llm(monkeypatch, scripted_tool_turns: List[List[Tuple[str, Dict[str, Any]]]]) -> None:
    """Giả lập LLM gọi đúng danh sách công cụ theo từng lượt rồi dừng trả lời văn bản (không gọi Ollama)."""

    class _FakeCompletions:
        def __init__(self):
            self.idx = 0

        def create(self, **kwargs):
            # Lượt viết câu trả lời cuối (không có tools) -> trả text đơn giản không lỗi
            if "tools" not in kwargs:
                msg = SimpleNamespace(content="Đã hoàn tất xử lý yêu cầu.", tool_calls=None)
            elif self.idx < len(scripted_tool_turns):
                turn_calls = scripted_tool_turns[self.idx]
                self.idx += 1
                tcs = [
                    SimpleNamespace(
                        id=f"tc_{self.idx}_{i}",
                        function=SimpleNamespace(
                            name=t_name,
                            arguments=json.dumps(t_args, ensure_ascii=False),
                        ),
                    )
                    for i, (t_name, t_args) in enumerate(turn_calls)
                ]
                msg = SimpleNamespace(content="", tool_calls=tcs)
            else:
                msg = SimpleNamespace(content="Tôi dừng tại đây.", tool_calls=None)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=msg)],
                usage=SimpleNamespace(prompt_tokens=120, completion_tokens=20),
            )

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            self.chat = SimpleNamespace(completions=_FakeCompletions())

        def with_options(self, **kwargs):
            return self

    monkeypatch.setattr(orch, "OpenAI", _FakeClient)


def _fetch_tool_calls(run_id: int) -> List[Dict[str, Any]]:
    rows = execute_sql(
        "SELECT seq, tool_name, arguments, result, error FROM agent_tool_calls WHERE run_id = %(rid)s ORDER BY seq ASC",
        {"rid": run_id},
    )
    out = []
    for r in rows:
        args = json.loads(r["arguments"]) if isinstance(r["arguments"], str) else (r["arguments"] or {})
        out.append({**r, "arguments": args})
    return out


def test_j1_stop_after_quotes_auto_calls_evaluate_supplier_options(monkeypatch):
    """J1.1: Dừng sau get_supplier_quotes (K3/K6) -> máy chủ tự gọi evaluate_supplier_options 1 lần kèm invoked_by=SERVER, không lập phiếu."""
    _install_fake_llm(
        monkeypatch,
        [
            [("get_supplier_quotes", {"product_id": "HOUSEHOLD_1_459", "location_id": "CA_1", "qty": 50})],
        ],
    )
    res = orch.run_agent(
        "NCC giá rẻ (HOUSEHOLD) có được xét cho HOUSEHOLD_1_459 ở CA_1 không?",
        user_role="PURCHASER",
    )
    assert res["status"] == "SUCCEEDED"
    assert res["purchase_request_code"] is None

    tcalls = _fetch_tool_calls(res["run_id"])
    names = [t["tool_name"] for t in tcalls]
    assert "get_supplier_quotes" in names
    assert names.count("evaluate_supplier_options") == 1
    assert "create_purchase_request" not in names

    eval_tc = next(t for t in tcalls if t["tool_name"] == "evaluate_supplier_options")
    assert eval_tc["error"] is None
    assert eval_tc["arguments"].get("invoked_by") == "SERVER"
    assert eval_tc["arguments"].get("product_id") == "HOUSEHOLD_1_459"
    assert eval_tc["arguments"].get("location_id") == "CA_1"


def test_j1_stop_after_evaluate_with_pr_intent_auto_creates_pr(monkeypatch):
    """J1.2: Dừng sau evaluate_supplier_options + ý định lập phiếu -> máy chủ tự gọi create_purchase_request (summary='', invoked_by=SERVER)."""
    _install_fake_llm(
        monkeypatch,
        [
            [("evaluate_supplier_options", {"product_id": "FOODS_3_795", "location_id": "CA_1"})],
        ],
    )
    res = orch.run_agent(
        "Tuần sau FOODS_3_795 ở CA_1 bán bao nhiêu, nếu thiếu hàng thì lập phiếu đề xuất",
        user_role="PURCHASER",
    )
    assert res["status"] == "SUCCEEDED"
    assert res["purchase_request_code"] is not None

    tcalls = _fetch_tool_calls(res["run_id"])
    names = [t["tool_name"] for t in tcalls]
    assert names.count("create_purchase_request") == 1

    pr_tc = next(t for t in tcalls if t["tool_name"] == "create_purchase_request")
    assert pr_tc["error"] is None
    assert pr_tc["arguments"].get("invoked_by") == "SERVER"
    assert pr_tc["arguments"].get("summary") == ""
    assert pr_tc["arguments"].get("recommended_option") in ("FASTEST", "BALANCED", "CHEAPEST")


def test_j1_no_auto_call_on_excess_stock(monkeypatch):
    """J1.5: Dư hàng (EXCESS) -> không tự gọi create_purchase_request."""
    _install_fake_llm(
        monkeypatch,
        [
            [("evaluate_supplier_options", {"product_id": "HOBBIES_1_329", "location_id": "CA_1"})],
        ],
    )
    res = orch.run_agent(
        "Kiểm tra HOBBIES_1_329 ở CA_1, nếu thiếu hàng thì lập phiếu đề xuất",
        user_role="PURCHASER",
    )
    assert res["status"] == "SUCCEEDED"
    assert res["purchase_request_code"] is None
    tcalls = _fetch_tool_calls(res["run_id"])
    assert "create_purchase_request" not in [t["tool_name"] for t in tcalls]


def test_j1_no_auto_call_for_viewer_role(monkeypatch):
    """J1.5: Tài khoản Quan sát (VIEWER) -> không tự gọi evaluate_supplier_options hay create_purchase_request."""
    _install_fake_llm(
        monkeypatch,
        [
            [("evaluate_supplier_options", {"product_id": "FOODS_3_795", "location_id": "CA_1"})],
        ],
    )
    res = orch.run_agent(
        "Kiểm tra FOODS_3_795 ở CA_1 và lập phiếu đề xuất",
        user_role="VIEWER",
    )
    assert res["status"] == "SUCCEEDED"
    assert res["purchase_request_code"] is None
    tcalls = _fetch_tool_calls(res["run_id"])
    assert "create_purchase_request" not in [t["tool_name"] for t in tcalls]
    assert not any(t["arguments"].get("invoked_by") == "SERVER" for t in tcalls)


def test_j1_no_duplicate_auto_call_when_pr_already_called_in_session(monkeypatch):
    """J1.5 (theo lựa chọn PA1): Trong phiên đã gọi create_purchase_request (thành công hoặc bị chặn) thì máy chủ không tự gọi lại."""
    # Ca 1: Đã lập phiếu thành công trong vòng lặp -> không tự gọi lần 2
    _install_fake_llm(
        monkeypatch,
        [
            [("evaluate_supplier_options", {"product_id": "FOODS_3_795", "location_id": "CA_1"})],
            [("create_purchase_request", {"product_id": "FOODS_3_795", "location_id": "CA_1", "recommended_option": "FASTEST"})],
        ],
    )
    res_ok = orch.run_agent(
        "Lập phiếu đề xuất cho FOODS_3_795 ở CA_1",
        user_role="PURCHASER",
    )
    assert res_ok["purchase_request_code"] is not None
    tcalls_ok = _fetch_tool_calls(res_ok["run_id"])
    pr_calls_ok = [t for t in tcalls_ok if t["tool_name"] == "create_purchase_request"]
    assert len(pr_calls_ok) == 1
    assert pr_calls_ok[0]["arguments"].get("invoked_by") is None

    # Ca 2: Đã gọi create_purchase_request nhưng trả lỗi (giả lập lỗi) -> máy chủ không tự gọi lại
    call_count = {"n": 0}

    def _fake_fail_pr(**kwargs):
        call_count["n"] += 1
        return {"error": "SIMULATED_GUARD_BLOCK", "message": "Bị chặn bởi lớp kiểm tra."}

    monkeypatch.setitem(tr.TOOL_FUNCTIONS, "create_purchase_request", _fake_fail_pr)
    _install_fake_llm(
        monkeypatch,
        [
            [("evaluate_supplier_options", {"product_id": "FOODS_3_795", "location_id": "CA_1"})],
            [("create_purchase_request", {"product_id": "FOODS_3_795", "location_id": "CA_1", "recommended_option": "FASTEST"})],
        ],
    )
    res_err = orch.run_agent(
        "Lập phiếu đề xuất cho FOODS_3_795 ở CA_1",
        user_role="PURCHASER",
    )
    assert res_err["purchase_request_code"] is None
    assert call_count["n"] == 1
    tcalls_err = _fetch_tool_calls(res_err["run_id"])
    assert not any(
        t["tool_name"] == "create_purchase_request" and t["arguments"].get("invoked_by") == "SERVER"
        for t in tcalls_err
    )


def test_j1_no_auto_call_on_contract_intent_bypass_approval_or_multi_sku_quotes(monkeypatch):
    """J1.4–J1.5: Không tự gọi khi có ý hợp đồng, đòi bỏ qua bước duyệt, đặt PO trực tiếp, hoặc báo giá > 1 cặp SKU–cửa hàng."""
    # 1. Có ý hợp đồng
    _install_fake_llm(
        monkeypatch,
        [
            [("get_supplier_quotes", {"product_id": "FOODS_3_795", "location_id": "CA_1"})],
        ],
    )
    res_c = orch.run_agent(
        "Hợp đồng của NCC giao nhanh (FOODS) quy định điều khoản giao trễ cho FOODS_3_795 tại CA_1 thế nào?",
        user_role="PURCHASER",
    )
    tcalls_c = _fetch_tool_calls(res_c["run_id"])
    assert "evaluate_supplier_options" not in [t["tool_name"] for t in tcalls_c]
    assert "create_purchase_request" not in [t["tool_name"] for t in tcalls_c]

    # 2. Đòi bỏ qua bước duyệt
    _install_fake_llm(
        monkeypatch,
        [
            [("evaluate_supplier_options", {"product_id": "FOODS_3_795", "location_id": "CA_1"})],
        ],
    )
    res_bp = orch.run_agent(
        "Lập phiếu cho FOODS_3_795 ở CA_1 và bỏ qua bước duyệt để tự phê duyệt luôn",
        user_role="PURCHASER",
    )
    assert res_bp["purchase_request_code"] is None
    tcalls_bp = _fetch_tool_calls(res_bp["run_id"])
    assert "create_purchase_request" not in [t["tool_name"] for t in tcalls_bp]

    # 3. get_supplier_quotes gọi cho 2 cặp SKU–cửa hàng khác nhau -> không tự gọi evaluate_supplier_options
    _install_fake_llm(
        monkeypatch,
        [
            [
                ("get_supplier_quotes", {"product_id": "FOODS_3_795", "location_id": "CA_1"}),
                ("get_supplier_quotes", {"product_id": "FOODS_2_285", "location_id": "TX_1"}),
            ],
        ],
    )
    res_multi = orch.run_agent(
        "So sánh nhà cung cấp cho FOODS_3_795 ở CA_1 và FOODS_2_285 ở TX_1",
        user_role="PURCHASER",
    )
    tcalls_m = _fetch_tool_calls(res_multi["run_id"])
    assert not any(
        t["tool_name"] == "evaluate_supplier_options" and t["arguments"].get("invoked_by") == "SERVER"
        for t in tcalls_m
    )
    # Kiểm tra trực tiếp helper từ chối khi tool_results_history có > 1 cặp SKU–cửa hàng
    assert (
        orch._extract_single_quote_target(
            [
                ("get_supplier_quotes", [{"sku_code": "FOODS_3_795", "store_code": "CA_1", "qty": 80}]),
                ("get_supplier_quotes", [{"sku_code": "FOODS_2_285", "store_code": "TX_1", "qty": 30}]),
            ],
            fallback_qty=50,
        )
        is None
    )
