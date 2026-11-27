"""Tests dọn phiên Agent kẹt RUNNING quá hạn (A7 / Phần C)."""
import datetime as dt

from fastapi.testclient import TestClient

import backend.core.config as config
from backend.agent.orchestrator import STALE_RUN_ERROR_MESSAGE, cleanup_stale_agent_runs
from backend.core.database import execute_sql, get_db, text
from backend.main import app, run_stale_agent_runs_cleanup_once

client = TestClient(app)


def test_stale_run_cleanup(monkeypatch):
    """#13 (cập nhật Phần C): GET /api/agent/runs không ghi DB; hàm dọn định kỳ chuyển phiên quá hạn sang FAILED/STALE và ẩn được."""
    monkeypatch.setattr(config, "AGENT_RUN_TIMEOUT_SECONDS", 150.0)
    login = client.post("/api/auth/login", data={"username": "admin@poc.local", "password": "admin123"})
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    admin_id = execute_sql("SELECT id FROM users WHERE email = 'admin@poc.local' LIMIT 1")[0]["id"]

    now = dt.datetime.now(dt.timezone.utc)
    stale_started = now - dt.timedelta(seconds=config.AGENT_RUN_TIMEOUT_SECONDS + 120)
    fresh_started = now - dt.timedelta(seconds=30)

    with get_db() as session:
        stale_id = session.execute(
            text(
                """INSERT INTO agent_runs (trigger_type, triggered_by, model_name, status, started_at)
                   VALUES ('MANUAL', %(uid)s, 'qwen2.5:7b-instruct', 'RUNNING', %(st)s)
                   RETURNING id"""
            ),
            {"uid": admin_id, "st": stale_started},
        ).fetchone()[0]
        fresh_id = session.execute(
            text(
                """INSERT INTO agent_runs (trigger_type, triggered_by, model_name, status, started_at)
                   VALUES ('MANUAL', %(uid)s, 'qwen2.5:7b-instruct', 'RUNNING', %(st)s)
                   RETURNING id"""
            ),
            {"uid": admin_id, "st": fresh_started},
        ).fetchone()[0]

    try:
        # Phần C: Gọi GET /api/agent/runs là lệnh chỉ đọc -> phiên kẹt CHƯA bị đổi
        list_resp = client.get("/api/agent/runs?limit=50", headers=headers)
        assert list_resp.status_code == 200, list_resp.text
        before_rows = {
            r["id"]: r["status"]
            for r in execute_sql(
                "SELECT id, status FROM agent_runs WHERE id IN (%(a)s, %(b)s)",
                {"a": stale_id, "b": fresh_id},
            )
        }
        assert before_rows[stale_id] == "RUNNING"
        assert before_rows[fresh_id] == "RUNNING"

        # Gọi hàm dọn định kỳ -> phiên quá hạn được đổi sang FAILED/STALE, phiên hợp lệ giữ nguyên
        assert run_stale_agent_runs_cleanup_once() >= 1

        rows = {
            r["id"]: r
            for r in execute_sql(
                "SELECT id, status, timed_out, timeout_stage, output_summary FROM agent_runs WHERE id IN (%(a)s, %(b)s)",
                {"a": stale_id, "b": fresh_id},
            )
        }
        assert rows[stale_id]["status"] == "FAILED"
        assert rows[stale_id]["timed_out"] is True
        assert rows[stale_id]["timeout_stage"] == "STALE"
        assert STALE_RUN_ERROR_MESSAGE in (rows[stale_id]["output_summary"] or "")

        # Phiên đang chạy hợp lệ không bị đụng
        assert rows[fresh_id]["status"] == "RUNNING"
        assert rows[fresh_id]["timed_out"] is False
        assert rows[fresh_id]["timeout_stage"] is None

        # Chủ phiên ẩn được phiên đã dọn (204), nhưng không ẩn được phiên đang chạy hợp lệ (409)
        del_stale = client.delete(f"/api/agent/runs/{stale_id}", headers=headers)
        assert del_stale.status_code == 204
        del_fresh = client.delete(f"/api/agent/runs/{fresh_id}", headers=headers)
        assert del_fresh.status_code == 409

        # Gọi trực tiếp lần 2 không đụng phiên fresh
        assert cleanup_stale_agent_runs() == 0
    finally:
        execute_sql("DELETE FROM agent_runs WHERE id IN (%(a)s, %(b)s)", {"a": stale_id, "b": fresh_id})
