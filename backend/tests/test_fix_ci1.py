"""Bộ test Fix CI1 — Dữ liệu mẫu kiểm toán tự đủ phiếu cũ và dọn sạch khi chết giữa chừng."""
from __future__ import annotations

import re

import pytest

import backend.scripts.make_audit_fixture as maf
from backend.core.database import execute_sql


def _pending_term_ids() -> list[int]:
    return [
        int(r["id"])
        for r in execute_sql("SELECT id FROM contract_terms WHERE status = 'PENDING' ORDER BY id ASC")
    ]


def _pr_count() -> int:
    return int(execute_sql("SELECT COUNT(*)::int AS c FROM purchase_requests")[0]["c"])


def _matching_legacy_ids() -> list[int]:
    return [
        int(r["id"])
        for r in execute_sql(
            """SELECT pr.id
               FROM purchase_requests pr
               WHERE NOT EXISTS (SELECT 1 FROM purchase_request_options o WHERE o.purchase_request_id = pr.id)
                 AND pr.code ~ '^PR-[0-9]{8}-[0-9]{4}$'
                 AND pr.status = 'APPROVED'
               ORDER BY pr.id ASC"""
        )
    ]


def test_build_audit_fixture_creates_legacy_when_missing():
    """Chạy trên DB không có phiếu cũ: tự tạo đúng 1 phiếu cũ và xóa sạch sau dọn dẹp."""
    hidden_ids = _matching_legacy_ids()
    pr_before = _pr_count()
    pending_before = _pending_term_ids()
    created_ids: list[int] = []

    try:
        if hidden_ids:
            execute_sql(
                "UPDATE purchase_requests SET status = 'CANCELLED' WHERE id = ANY(%(ids)s)",
                {"ids": hidden_ids},
            )
        assert _matching_legacy_ids() == []

        try:
            expected = maf.build_audit_fixture(out_path=None, write_file=False, created_ids=created_ids)
            legacy = expected["fixture_prs"]["legacy"]
            assert legacy["created_by_fixture"] is True
            assert re.fullmatch(r"PR-20160522-9\d{3}", legacy["code"]), legacy
            assert legacy["has_snapshot"] is False
            assert legacy["id"] in created_ids
            assert len(created_ids) == 6  # 1 phiếu cũ + 5 phiếu mẫu
            assert _matching_legacy_ids() == [legacy["id"]]

            line_cnt = int(
                execute_sql(
                    "SELECT COUNT(*)::int AS c FROM purchase_request_lines WHERE request_id = %(rid)s",
                    {"rid": legacy["id"]},
                )[0]["c"]
            )
            opt_cnt = int(
                execute_sql(
                    "SELECT COUNT(*)::int AS c FROM purchase_request_options WHERE purchase_request_id = %(rid)s",
                    {"rid": legacy["id"]},
                )[0]["c"]
            )
            assert line_cnt == 1 and opt_cnt == 0
        finally:
            maf.cleanup_audit_fixture(created_ids, pending_before)

        assert _matching_legacy_ids() == []
        assert _pr_count() == pr_before
        assert _pending_term_ids() == pending_before
    finally:
        if hidden_ids:
            execute_sql(
                "UPDATE purchase_requests SET status = 'APPROVED' WHERE id = ANY(%(ids)s)",
                {"ids": hidden_ids},
            )


def test_build_audit_fixture_cleanup_on_midway_failure(monkeypatch):
    """Chết giữa chừng sau khi đã tạo ít nhất 2 phiếu: dọn sạch mọi phiếu tạo dở và trả điều khoản về PENDING."""
    pr_before = _pr_count()
    pending_before = _pending_term_ids()
    created_ids: list[int] = []

    real_create = maf._create_pr_via_tool
    call_count = 0

    def _failing_create(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 3:
            raise RuntimeError("Lỗi giả lập giữa chừng ở phiếu thứ 3")
        return real_create(*args, **kwargs)

    monkeypatch.setattr(maf, "_create_pr_via_tool", _failing_create)

    try:
        with pytest.raises(RuntimeError, match="giữa chừng"):
            maf.build_audit_fixture(out_path=None, write_file=False, created_ids=created_ids)
        assert len(created_ids) >= 2
    finally:
        maf.cleanup_audit_fixture(created_ids, pending_before)

    leftover = execute_sql(
        "SELECT id FROM purchase_requests WHERE id = ANY(%(ids)s)",
        {"ids": created_ids},
    )
    assert leftover == []
    assert _pr_count() == pr_before
    assert _pending_term_ids() == pending_before


def test_build_audit_fixture_reuses_existing_legacy_pr():
    """Chạy trên DB có sẵn phiếu cũ: dùng đúng phiếu đó, không tạo mới và không xóa khi dọn dẹp."""
    pending_before = _pending_term_ids()
    existing_ids = _matching_legacy_ids()
    seed_legacy_id: int | None = None

    if existing_ids:
        target_legacy_id = existing_ids[-1]
    else:
        mgr_id = int(
            execute_sql(
                "SELECT id FROM users WHERE role = 'MANAGER' AND is_active = TRUE ORDER BY id ASC LIMIT 1"
            )[0]["id"]
        )
        seeded_row, seeded_created = maf._ensure_legacy_pr(mgr_id)
        assert seeded_created is True
        seed_legacy_id = int(seeded_row["id"])
        target_legacy_id = seed_legacy_id

    pr_before = _pr_count()
    created_ids: list[int] = []
    try:
        try:
            expected = maf.build_audit_fixture(out_path=None, write_file=False, created_ids=created_ids)
            legacy = expected["fixture_prs"]["legacy"]
            assert legacy["id"] == target_legacy_id
            assert legacy["created_by_fixture"] is False
            assert target_legacy_id not in created_ids
            assert len(created_ids) == 5
        finally:
            maf.cleanup_audit_fixture(created_ids, pending_before)

        still_exists = execute_sql(
            "SELECT id FROM purchase_requests WHERE id = %(id)s",
            {"id": target_legacy_id},
        )
        assert len(still_exists) == 1
        assert _pr_count() == pr_before
        assert _pending_term_ids() == pending_before
    finally:
        if seed_legacy_id is not None:
            execute_sql("DELETE FROM purchase_requests WHERE id = %(id)s", {"id": seed_legacy_id})
