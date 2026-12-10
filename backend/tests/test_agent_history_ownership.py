"""Tests quyền sở hữu phiên Agent, xóa mềm, phân trang, agent_trace trên phiếu, chi tiết cảnh báo và số lượng phương án (A6–A8)."""

import datetime as dt
import json
import uuid
from typing import Dict, Any, Optional

import pytest
from fastapi.testclient import TestClient

import backend.core.config as config
from backend.agent.orchestrator import run_agent
from backend.agent.tools.forecast_summary import get_forecasts_summary
from backend.agent.tools.purchase_request import create_purchase_request
from backend.agent.tools.stock_risk import get_stock_risk
from backend.agent.tools.supplier_options import evaluate_supplier_options
from backend.core.database import execute_sql
from backend.core.security import create_access_token, hash_password
from backend.main import app
from backend.tests.test_agent_timeout import _FakeLLMServer, _tool_call_response

client = TestClient(app)


def _login_headers(email: str, password: str) -> Dict[str, str]:
    resp = client.post("/api/auth/login", data={"username": email, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


_DUMMY_PW_HASH = hash_password("pass1234")


def _create_isolated_user(role: str = "PURCHASER") -> tuple[int, Dict[str, str]]:
    email = f"own_{role.lower()}_{uuid.uuid4().hex[:8]}@poc.local"
    rows = execute_sql(
        """INSERT INTO users (email, full_name, password_hash, role, is_active)
           VALUES (%(email)s, %(name)s, %(pw)s, %(role)s, TRUE)
           RETURNING id""",
        {
            "email": email,
            "name": f"Test {role}",
            "pw": _DUMMY_PW_HASH,
            "role": role,
        },
    )
    uid = int(rows[0]["id"])
    tok = create_access_token(uid, role)
    return uid, {"Authorization": f"Bearer {tok}"}


def _insert_agent_run(
    user_id: Optional[int],
    prompt: str = "Kiểm tra tồn kho FOODS_3_795 tại CA_1",
    status: str = "SUCCEEDED",
    started_at: Optional[dt.datetime] = None,
    final_answer: str = "Kết quả kiểm tra tồn kho thử nghiệm.",
) -> int:
    st = started_at or dt.datetime.now(dt.timezone.utc)
    fin = (st + dt.timedelta(seconds=2)) if status != "RUNNING" else None
    rows = execute_sql(
        """INSERT INTO agent_runs (
               trigger_type, triggered_by, model_name, status, business_date,
               input_snapshot, final_answer, final_answer_source,
               tokens_in, tokens_out, cost_usd, started_at, finished_at
           ) VALUES (
               %(tt)s, %(uid)s, 'qwen2.5:7b-instruct', %(st)s, DATE '2016-05-22',
               %(snap)s::jsonb, %(fa)s, 'MODEL',
               10, 20, 0, %(started)s, %(finished)s
           ) RETURNING id""",
        {
            "tt": "SCHEDULED" if user_id is None else "MANUAL",
            "uid": user_id,
            "st": status,
            "snap": json.dumps({"prompt": prompt, "user_id": user_id}, ensure_ascii=False),
            "fa": final_answer if status != "RUNNING" else None,
            "started": st,
            "finished": fin,
        },
    )
    return int(rows[0]["id"])


@pytest.fixture(scope="module")
def initial_agent_runs_count() -> int:
    return int(execute_sql("SELECT COUNT(*) AS cnt FROM agent_runs")[0]["cnt"])


def test_list_only_own_runs(initial_agent_runs_count):
    """A6.1: Tạo phiên cho 3 user; mỗi user chỉ thấy phiên của mình, kể cả khi truyền user_id của người khác."""
    u1, h1 = _create_isolated_user("PURCHASER")
    u2, h2 = _create_isolated_user("MANAGER")
    u3, h3 = _create_isolated_user("VIEWER")

    r1_a = _insert_agent_run(u1, prompt="Câu hỏi riêng của U1 lần 1")
    r1_b = _insert_agent_run(u1, prompt="Câu hỏi riêng của U1 lần 2")
    r2_a = _insert_agent_run(u2, prompt="Câu hỏi riêng của U2")
    r3_a = _insert_agent_run(u3, prompt="Câu hỏi riêng của U3")
    r_null = _insert_agent_run(None, prompt="Phiên tự động không có người tạo")

    for uid, headers, expected_ids in [
        (u1, h1, {r1_a, r1_b}),
        (u2, h2, {r2_a}),
        (u3, h3, {r3_a}),
    ]:
        resp = client.get(f"/api/agent/runs?limit=50&user_id={u1 if uid != u1 else u2}", headers=headers)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["total"] == len(expected_ids)
        returned_ids = {item["id"] for item in body["items"]}
        assert returned_ids == expected_ids
        assert r_null not in returned_ids


def test_viewer_only_own():
    """A6.2: User Quan sát chỉ thấy phiên của chính mình."""
    viewer_id, viewer_headers = _create_isolated_user("VIEWER")
    other_id, _ = _create_isolated_user("PURCHASER")

    own_run = _insert_agent_run(viewer_id, prompt="Quan sát kiểm tra tồn kho")
    _insert_agent_run(other_id, prompt="Mua hàng kiểm tra tồn kho")

    resp = client.get("/api/agent/runs?limit=50", headers=viewer_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    assert [it["id"] for it in body["items"]] == [own_run]


def test_admin_manager_no_exception():
    """A6.3: ADMIN và MANAGER cũng chỉ thấy phiên của chính mình, không thấy của người khác."""
    admin_headers = _login_headers("admin@poc.local", "admin123")
    manager_headers = _login_headers("manager@poc.local", "manager123")
    admin_id = int(execute_sql("SELECT id FROM users WHERE email = 'admin@poc.local'")[0]["id"])
    manager_id = int(execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local'")[0]["id"])

    other_id, _ = _create_isolated_user("PURCHASER")
    other_run = _insert_agent_run(other_id, prompt="Phiên riêng của Mua hàng")

    for uid, hdrs in [(admin_id, admin_headers), (manager_id, manager_headers)]:
        resp = client.get(f"/api/agent/runs?limit=100&user_id={other_id}", headers=hdrs)
        assert resp.status_code == 200
        body = resp.json()
        for item in body["items"]:
            assert item["triggered_by"] == uid
            assert item["id"] != other_run
        assert client.get(f"/api/agent/runs/{other_run}", headers=hdrs).status_code == 404


def test_get_other_run_404():
    """A6.4: Đọc chi tiết phiên của người khác (hoặc triggered_by IS NULL) trả 404 (không phải 403)."""
    u_owner, _ = _create_isolated_user("MANAGER")
    _, h_viewer = _create_isolated_user("VIEWER")
    run_owner = _insert_agent_run(u_owner, prompt="Phiên mật của Quản lý")
    run_sched = _insert_agent_run(None, prompt="Phiên tự động")

    resp_other = client.get(f"/api/agent/runs/{run_owner}", headers=h_viewer)
    assert resp_other.status_code == 404

    resp_sched = client.get(f"/api/agent/runs/{run_sched}", headers=h_viewer)
    assert resp_sched.status_code == 404


def test_soft_delete_hides():
    """A6.5: Ẩn rồi thì list không có, detail trả 404, trong DB dòng vẫn còn và có deleted_at + audit log."""
    uid, headers = _create_isolated_user("PURCHASER")
    run_id = _insert_agent_run(uid, prompt="Phiên sắp xóa mềm")

    del_resp = client.delete(f"/api/agent/runs/{run_id}", headers=headers)
    assert del_resp.status_code == 204

    list_resp = client.get("/api/agent/runs", headers=headers)
    assert list_resp.status_code == 200
    assert list_resp.json()["total"] == 0
    assert list_resp.json()["items"] == []

    assert client.get(f"/api/agent/runs/{run_id}", headers=headers).status_code == 404
    # Xóa lần hai khi đã ẩn cũng trả 404
    assert client.delete(f"/api/agent/runs/{run_id}", headers=headers).status_code == 404

    db_row = execute_sql("SELECT id, deleted_at, deleted_by FROM agent_runs WHERE id = %(id)s", {"id": run_id})[0]
    assert db_row["deleted_at"] is not None
    assert int(db_row["deleted_by"]) == uid

    aud = execute_sql(
        """SELECT action, actor_id
           FROM audit_logs
           WHERE entity = 'agent_runs' AND entity_id = %(id)s AND action = 'AGENT_RUN_HIDE'
           ORDER BY id DESC LIMIT 1""",
        {"id": run_id},
    )
    assert len(aud) == 1 and int(aud[0]["actor_id"]) == uid


def test_soft_delete_other_404():
    """A6.6: Ẩn phiên của người khác -> 404, deleted_at của phiên đó vẫn NULL."""
    u_owner, _ = _create_isolated_user("MANAGER")
    _, h_attacker = _create_isolated_user("ADMIN")
    run_id = _insert_agent_run(u_owner, prompt="Phiên của chủ thực sự")

    resp = client.delete(f"/api/agent/runs/{run_id}", headers=h_attacker)
    assert resp.status_code == 404

    db_row = execute_sql("SELECT deleted_at, deleted_by FROM agent_runs WHERE id = %(id)s", {"id": run_id})[0]
    assert db_row["deleted_at"] is None
    assert db_row["deleted_by"] is None


def test_bulk_hide_only_own():
    """A6.7: DELETE /api/agent/runs chỉ ẩn phiên chưa ẩn của người gọi; người khác không bị ảnh hưởng."""
    u1, h1 = _create_isolated_user("PURCHASER")
    u2, h2 = _create_isolated_user("MANAGER")

    _insert_agent_run(u1, prompt="U1 - 1")
    _insert_agent_run(u1, prompt="U1 - 2")
    other_run = _insert_agent_run(u2, prompt="U2 - 1")

    resp = client.delete("/api/agent/runs", headers=h1)
    assert resp.status_code == 200
    assert resp.json() == {"hidden": 2}

    assert client.get("/api/agent/runs", headers=h1).json()["total"] == 0
    u2_list = client.get("/api/agent/runs", headers=h2).json()
    assert u2_list["total"] == 1
    assert u2_list["items"][0]["id"] == other_run
    assert execute_sql("SELECT deleted_at FROM agent_runs WHERE id = %(id)s", {"id": other_run})[0]["deleted_at"] is None


def test_restore():
    """A6.8: Khôi phục rồi thì phiên hiện lại đúng vị trí theo thời gian started_at DESC."""
    uid, headers = _create_isolated_user("PURCHASER")
    t_base = dt.datetime(2026, 11, 25, 8, 0, 0, tzinfo=dt.timezone.utc)
    r_old = _insert_agent_run(uid, prompt="Phiên cũ", started_at=t_base)
    r_mid = _insert_agent_run(uid, prompt="Phiên giữa", started_at=t_base + dt.timedelta(hours=1))
    r_new = _insert_agent_run(uid, prompt="Phiên mới", started_at=t_base + dt.timedelta(hours=2))

    assert client.delete(f"/api/agent/runs/{r_mid}", headers=headers).status_code == 204
    assert [it["id"] for it in client.get("/api/agent/runs", headers=headers).json()["items"]] == [r_new, r_old]

    res_restore = client.post(f"/api/agent/runs/{r_mid}/restore", headers=headers)
    assert res_restore.status_code == 200
    assert res_restore.json()["restored"] is True

    items_after = client.get("/api/agent/runs", headers=headers).json()["items"]
    assert [it["id"] for it in items_after] == [r_new, r_mid, r_old]

    aud = execute_sql(
        """SELECT action, actor_id
           FROM audit_logs
           WHERE entity = 'agent_runs' AND entity_id = %(id)s AND action = 'AGENT_RUN_RESTORE'
           ORDER BY id DESC LIMIT 1""",
        {"id": r_mid},
    )
    assert len(aud) == 1 and int(aud[0]["actor_id"]) == uid


def test_running_run_cannot_hide():
    """A6.9: Phiên đang chạy (RUNNING) không cho ẩn -> 409 kèm thông báo tiếng Việt."""
    uid, headers = _create_isolated_user("PURCHASER")
    run_id = _insert_agent_run(uid, prompt="Phiên đang chạy", status="RUNNING")
    try:
        resp = client.delete(f"/api/agent/runs/{run_id}", headers=headers)
        assert resp.status_code == 409
        assert "đang chạy" in resp.json()["detail"].lower()

        bulk_resp = client.delete("/api/agent/runs", headers=headers)
        assert bulk_resp.status_code == 409
    finally:
        execute_sql("UPDATE agent_runs SET status = 'FAILED', finished_at = now() WHERE id = %(id)s", {"id": run_id})


def test_request_trace_survives_hide():
    """A6.10: Mua hàng tạo phiếu qua Agent rồi ẩn phiên; Quản lý mở GET /api/requests/{id} vẫn có agent_trace đầy đủ."""
    purchaser_id, purchaser_headers = _create_isolated_user("PURCHASER")
    manager_headers = _login_headers("manager@poc.local", "manager123")

    run_id = _insert_agent_run(
        purchaser_id,
        prompt="Phân tích rủi ro FOODS_3_795 tại CA_1 và tạo phiếu đề xuất.",
        final_answer="Đã lập phiếu nháp bổ sung 103 đv FOODS_3_795 tại CA_1.",
    )
    ctx: Dict[str, Any] = {
        "run_id": run_id,
        "actor_id": purchaser_id,
        "user_prompt": "Phân tích rủi ro FOODS_3_795 tại CA_1 và tạo phiếu đề xuất.",
        "risk_targets": {},
        "evaluations": {},
        "limitations_and_skipped_checks": {},
    }
    rk = get_stock_risk("FOODS_3_795", "CA_1", context=ctx)
    fc = get_forecasts_summary(["FOODS_3_795"], "CA_1", horizon_days=28, context=ctx)
    ev = evaluate_supplier_options("FOODS_3_795", "CA_1", qty=rk["recommended_qty"], context=ctx)

    execute_sql(
        """INSERT INTO agent_tool_calls (run_id, seq, tool_name, arguments, result, duration_ms)
           VALUES
             (%(rid)s, 1, 'get_forecasts_summary', %(fc_a)s::jsonb, %(fc_r)s::jsonb, 12),
             (%(rid)s, 2, 'evaluate_supplier_options', %(ev_a)s::jsonb, %(ev_r)s::jsonb, 15)""",
        {
            "rid": run_id,
            "fc_a": json.dumps({"product_ids": ["FOODS_3_795"], "location_id": "CA_1", "horizon_days": 28}),
            "fc_r": json.dumps(fc, default=str),
            "ev_a": json.dumps({"product_id": "FOODS_3_795", "location_id": "CA_1"}),
            "ev_r": json.dumps(ev, default=str),
        },
    )
    pr = create_purchase_request(
        product_id=rk["product_id"],
        location_id=rk["location_id"],
        recommended_option=ev["recommended_option"],
        summary="Tạo phiếu kiểm tra agent_trace",
        run_id=run_id,
        actor_id=purchaser_id,
        context=ctx,
    )
    assert "error" not in pr, pr
    req_id = pr["request_id"]

    # Mua hàng ẩn phiên tạo phiếu
    assert client.delete(f"/api/agent/runs/{run_id}", headers=purchaser_headers).status_code == 204
    # Quản lý không đọc được phiên Agent trực tiếp (404)
    assert client.get(f"/api/agent/runs/{run_id}", headers=manager_headers).status_code == 404

    # Nhưng Quản lý đọc chi tiết phiếu vẫn có đầy đủ agent_trace
    req_resp = client.get(f"/api/requests/{req_id}", headers=manager_headers)
    assert req_resp.status_code == 200, req_resp.text
    req_body = req_resp.json()
    trace = req_body.get("agent_trace")
    assert isinstance(trace, dict)
    assert trace["agent_run_id"] == run_id
    assert "FOODS_3_795" in (trace["final_answer"] or "")
    assert trace["get_forecasts_summary"] is not None
    assert trace["get_forecasts_summary"]["result"]["products"][0]["sku_code"] == "FOODS_3_795"
    assert trace["evaluate_supplier_options"] is not None
    assert "FASTEST" in trace["evaluate_supplier_options"]["result"]["options"]


def test_pagination_total():
    """A6.11: Tạo 25 phiên cho 1 user; limit=20 trả 20 item, total=25; offset=20 trả 5."""
    uid, headers = _create_isolated_user("PURCHASER")
    t0 = dt.datetime(2026, 11, 20, 0, 0, 0, tzinfo=dt.timezone.utc)
    created_ids = [
        _insert_agent_run(uid, prompt=f"Phiên phân trang #{i} " + ("x" * 140), started_at=t0 + dt.timedelta(minutes=i))
        for i in range(25)
    ]

    p1 = client.get("/api/agent/runs?limit=20&offset=0", headers=headers)
    assert p1.status_code == 200
    b1 = p1.json()
    assert b1["total"] == 25
    assert len(b1["items"]) == 20
    assert b1["count"] == 20
    assert all(len(it["prompt"]) <= 120 for it in b1["items"])

    p2 = client.get("/api/agent/runs?limit=20&offset=20", headers=headers)
    assert p2.status_code == 200
    b2 = p2.json()
    assert b2["total"] == 25
    assert len(b2["items"]) == 5

    all_fetched = [it["id"] for it in b1["items"]] + [it["id"] for it in b2["items"]]
    assert all_fetched == list(reversed(created_ids))


def test_alert_details_have_on_order():
    """A7 (cập nhật báo cáo 12): Sau khi quét theo phương án khuyến nghị, mọi cảnh báo có đủ khóa mở rộng; với HOUSEHOLD_1_459: on_order = 200, net_inventory = 227."""
    admin_headers = _login_headers("admin@poc.local", "admin123")
    scan_resp = client.post("/api/alerts/scan", headers=admin_headers)
    assert scan_resp.status_code == 200, scan_resp.text
    # RAG 3A Q1 loại SUP_HOUS_CHEAP (HĐ hết hạn 31/03/2016) -> HOUSEHOLD_1_473 chuyển sang SUP_HOUS_BAL (7 ngày, MEDIUM)
    assert scan_resp.json()["alerts_by_severity"] == {"HIGH": 1, "MEDIUM": 8, "LOW": 0}

    list_resp = client.get("/api/alerts?status=OPEN", headers=admin_headers)
    assert list_resp.status_code == 200
    items = list_resp.json()["items"]
    assert len(items) == 9

    required_keys = {
        "on_hand",
        "reorder_point",
        "days_of_cover",
        "avg_daily_demand",
        "on_order",
        "net_inventory",
        "lead_time_days",
        "lead_time_source",
        "recommended_option",
        "default_supplier",
        "mean_total_lead",
        "safety_stock",
        "order_up_to",
        "recommended_qty",
        "basis",
        "forecast_run_id",
        "safety_days",
        "risk_reason",
        "qty_note",
    }
    valid_reason_codes = {
        "NET_LE_ROP", "DAYS_LT_2", "NET_LE_1_3_ROP", "DAYS_OF_COVER", "NET_LE_1_5_ROP",
        "DOS_GT_HIGH", "DOS_GT_MEDIUM",
    }

    hh_alert = None
    for a in items:
        det = a["details"]
        assert required_keys.issubset(det.keys()), f"Thiếu khóa ở {a['sku_code']}: {required_keys - set(det.keys())}"
        assert isinstance(det["risk_reason"], dict)
        assert det["risk_reason"]["code"] in valid_reason_codes
        assert det["risk_reason"]["text"]
        if a["sku_code"] == "HOUSEHOLD_1_459":
            hh_alert = a

    assert hh_alert is not None
    assert hh_alert["details"]["on_order"] == 200
    assert hh_alert["details"]["net_inventory"] == 227

    det_resp = client.get(f"/api/alerts/{hh_alert['id']}", headers=admin_headers)
    assert det_resp.status_code == 200
    assert required_keys.issubset(det_resp.json()["details"].keys())


def test_qty_zero_allowed(monkeypatch):
    """A8.5a: FOODS_3_625 @ CA_1 có recommended_qty = 0, có qty_note, không tạo phiếu."""
    rk = get_stock_risk("FOODS_3_625", "CA_1")
    assert "error" not in rk
    assert rk["risk_level"] == "MEDIUM"
    assert rk["recommended_qty"] == 0
    assert rk["qty_note"]
    assert "104" in rk["qty_note"] and "60,4" in rk["qty_note"]

    pr_before = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]

    def responder(call_idx: int, _payload: Dict[str, Any], _stop) -> Dict[str, Any]:
        if call_idx == 1:
            return _tool_call_response("c1", "get_stock_risk", {"product_id": "FOODS_3_625", "location_id": "CA_1"})
        if call_idx == 2:
            return _tool_call_response(
                "c2",
                "create_purchase_request",
                {"product_id": "FOODS_3_625", "location_id": "CA_1", "recommended_option": "FASTEST", "summary": "Thử lập phiếu"},
            )
        return {
            "id": "done",
            "object": "chat.completion",
            "created": 1,
            "model": "fake",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": rk["qty_note"]}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        }

    uid, _ = _create_isolated_user("PURCHASER")
    with _FakeLLMServer(responder) as srv:
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)
        res = run_agent("Kiểm tra FOODS_3_625 tại CA_1 và lập phiếu đề xuất mua hàng nếu cần.", user_id=uid)

    pr_after = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]
    assert pr_after == pr_before
    assert res["purchase_request_code"] is None
    assert res["purchase_request_skipped_reason"] == rk["qty_note"]


def test_line_qty_per_option():
    """A8.5b: Mỗi dòng phiếu có qty bằng đúng recommended_qty của phương án tương ứng."""
    ctx: Dict[str, Any] = {
        "user_prompt": "Phân tích rủi ro tồn kho SKU FOODS_3_795 tại CA_1 và lập phiếu đề xuất mua hàng.",
        "risk_targets": {},
        "evaluations": {},
        "limitations_and_skipped_checks": {},
    }
    rk = get_stock_risk("FOODS_3_795", "CA_1", context=ctx)
    ev = evaluate_supplier_options("FOODS_3_795", "CA_1", qty=rk["recommended_qty"], context=ctx)
    pr = create_purchase_request(
        product_id=rk["product_id"],
        location_id=rk["location_id"],
        recommended_option=ev["recommended_option"],
        summary="Kiểm tra qty riêng theo từng phương án",
        context=ctx,
    )
    assert "error" not in pr, pr

    plan_by_opt = {opt["option_type"]: opt for opt in pr["order_plan"]["options"]}
    lines = execute_sql(
        "SELECT option_type, qty, unit_price, line_value FROM purchase_request_lines WHERE request_id = %(rid)s",
        {"rid": pr["request_id"]},
    )
    assert len(lines) == 3
    by_opt = {l["option_type"]: l for l in lines}

    assert int(by_opt["FASTEST"]["qty"]) == int(plan_by_opt["FASTEST"]["recommended_qty"]) == 103
    assert int(by_opt["BALANCED"]["qty"]) == int(plan_by_opt["BALANCED"]["recommended_qty"]) == 119
    assert int(by_opt["CHEAPEST"]["qty"]) == int(plan_by_opt["CHEAPEST"]["recommended_qty"]) == 119
    for opt_k, line in by_opt.items():
        assert round(float(line["line_value"]), 2) == round(int(line["qty"]) * float(line["unit_price"]), 2)


def test_no_hard_delete(initial_agent_runs_count):
    """A6.12: Sau toàn bộ test, COUNT(*) của agent_runs không bao giờ giảm."""
    final_count = int(execute_sql("SELECT COUNT(*) AS cnt FROM agent_runs")[0]["cnt"])
    assert final_count >= initial_agent_runs_count
