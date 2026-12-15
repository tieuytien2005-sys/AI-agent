"""5C (C2): Test mã hóa UTF-8 và xử lý an toàn stdout/stderr trong run_forecast_retrain_sync (không gọi mô hình)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import forecaster

ROOT_DIR = Path(__file__).resolve().parent.parent.parent


def _stub_retrain_preconditions(monkeypatch: pytest.MonkeyPatch, audits: List[tuple[str, Dict[str, Any]]]) -> None:
    monkeypatch.setattr(forecaster, "get_latest_sale_date_sync", lambda: "2016-05-25")
    monkeypatch.setattr(forecaster, "should_retrain_sync", lambda _d: True)
    monkeypatch.setattr(forecaster, "check_retrain_readiness", lambda _d: (True, None))
    monkeypatch.setattr(forecaster, "get_setting", lambda _k: 14)
    monkeypatch.setattr(forecaster, "_write_audit", lambda action, data: audits.append((action, data)))


def test_retrain_sync_utf8_vietnamese_under_cp1252_parent():
    """Tiến trình cha chạy ở cp1252 (PYTHONUTF8=0, PYTHONIOENCODING=cp1252) vẫn đọc được tiếng Việt UTF-8 từ tiến trình con."""
    driver = r"""
import json, subprocess, sys
from backend.core import forecaster

audits = []
forecaster.get_latest_sale_date_sync = lambda: "2016-05-25"
forecaster.should_retrain_sync = lambda _d: True
forecaster.check_retrain_readiness = lambda _d: (True, None)
forecaster.get_setting = lambda _k: 14
forecaster._write_audit = lambda action, data: audits.append((action, data))

real_run = subprocess.run
captured_kwargs = {}

def fake_run(cmd, **kwargs):
    captured_kwargs["encoding"] = kwargs.get("encoding")
    captured_kwargs["errors"] = kwargs.get("errors")
    captured_kwargs["child_pythonutf8"] = (kwargs.get("env") or {}).get("PYTHONUTF8")
    captured_kwargs["child_ioencoding"] = (kwargs.get("env") or {}).get("PYTHONIOENCODING")
    vi_cmd = [sys.executable, "-c", 'print("Đã lưu dự báo hoàn tất — 30 chuỗi SKU")']
    return real_run(vi_cmd, **kwargs)

forecaster.subprocess.run = fake_run
res = forecaster.run_forecast_retrain_sync(triggered_by="store_ingest", raise_on_error=True)
sys.stdout.buffer.write(
    json.dumps({"res": res, "audits": audits, "kwargs": captured_kwargs}, ensure_ascii=False).encode("utf-8")
)
"""
    parent_env = {**os.environ, "PYTHONUTF8": "0", "PYTHONIOENCODING": "cp1252"}
    proc = subprocess.run(
        [sys.executable, "-c", driver],
        cwd=str(ROOT_DIR),
        env=parent_env,
        capture_output=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    payload = json.loads(proc.stdout.decode("utf-8"))

    assert payload["res"] == {"status": "SUCCEEDED", "trained_until": "2016-05-25"}
    assert payload["kwargs"] == {
        "encoding": "utf-8",
        "errors": "replace",
        "child_pythonutf8": "1",
        "child_ioencoding": "utf-8",
    }
    assert len(payload["audits"]) == 1
    action, data = payload["audits"][0]
    assert action == "FORECAST_RETRAIN"
    assert "Đã lưu dự báo hoàn tất — 30 chuỗi SKU" in data["stdout_tail"]


def test_retrain_sync_handles_none_stdout_without_error(monkeypatch: pytest.MonkeyPatch):
    """stdout = None (không đọc được đầu ra) nhưng returncode = 0 -> vẫn SUCCEEDED, không ném lỗi."""
    audits: List[tuple[str, Dict[str, Any]]] = []
    _stub_retrain_preconditions(monkeypatch, audits)
    monkeypatch.setattr(
        forecaster.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(args=[], returncode=0, stdout=None, stderr=None),
    )

    res = forecaster.run_forecast_retrain_sync(triggered_by="store_ingest", raise_on_error=True)
    assert res == {"status": "SUCCEEDED", "trained_until": "2016-05-25"}
    assert len(audits) == 1
    assert audits[0][0] == "FORECAST_RETRAIN"
    assert audits[0][1]["stdout_tail"] == ""


def test_retrain_sync_nonzero_returncode_fails_and_raises_when_requested(monkeypatch: pytest.MonkeyPatch):
    """returncode != 0 -> trả FAILED khi raise_on_error=False và ném RuntimeError khi raise_on_error=True (kể cả khi stdout/stderr = None)."""
    audits: List[tuple[str, Dict[str, Any]]] = []
    _stub_retrain_preconditions(monkeypatch, audits)
    monkeypatch.setattr(
        forecaster.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(args=[], returncode=2, stdout=None, stderr="Lỗi huấn luyện mẫu"),
    )

    res = forecaster.run_forecast_retrain_sync(triggered_by="import_sales", raise_on_error=False)
    assert res["status"] == "FAILED"
    assert "Lỗi huấn luyện mẫu" in res["error"]
    assert audits[-1][0] == "FORECAST_RETRAIN_FAILED"

    monkeypatch.setattr(
        forecaster.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(args=[], returncode=3, stdout=None, stderr=None),
    )
    with pytest.raises(RuntimeError, match="returncode=3"):
        forecaster.run_forecast_retrain_sync(triggered_by="store_ingest", raise_on_error=True)
    assert audits[-1][0] == "FORECAST_RETRAIN_FAILED"
    assert audits[-1][1]["stderr_tail"] == "returncode=3"
