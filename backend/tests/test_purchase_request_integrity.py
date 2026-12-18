import re
import time
import httpx
import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.core.config import OLLAMA_BASE_URL
from backend.core.database import execute_sql
from backend.agent.tools.stock_risk import get_stock_risk
from backend.agent.tools.supplier_options import evaluate_supplier_options
from backend.agent.tools.purchase_request import create_purchase_request
from backend.agent.orchestrator import run_agent

client = TestClient(app)


def _db_is_accessible() -> bool:
    try:
        execute_sql("SELECT 1;")
        return True
    except Exception:
        return False


def _ollama_is_accessible() -> bool:
    if not _db_is_accessible():
        return False
    try:
        r = httpx.get(f"{OLLAMA_BASE_URL.rstrip('/')}/models", timeout=2.0)
        return r.status_code == 200
    except Exception:
        return False


requires_db = pytest.mark.skipif(
    not _db_is_accessible(),
    reason="Không thể kết nối PostgreSQL trên localhost:5432."
)

ollama_mark = pytest.mark.skipif(
    not _ollama_is_accessible(),
    reason="Ollama không chạy hoặc không kết nối được."
)


def _prepare_context_foods_3_795(qty: int = 92) -> tuple[dict, dict, dict]:
    ctx = {
        "user_prompt": "Phân tích rủi ro tồn kho cho SKU FOODS_3_795 tại kho CA_1 và tạo đề xuất mua hàng.",
        "risk_targets": {},
        "evaluations": {},
        "limitations_and_skipped_checks": {},
    }
    risk = get_stock_risk(product_id="FOODS_3_795", location_id="CA_1", context=ctx)
    ev = evaluate_supplier_options(
        product_id=risk["product_id"],
        location_id=risk["location_id"],
        qty=qty,
        context=ctx,
    )
    return ctx, risk, ev


@requires_db
def test_rejects_without_evaluation():
    """1. Gọi create_purchase_request khi context chưa có đánh giá -> trả error, 0 dòng mới trong purchase_requests."""
    cnt_before = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]
    ctx = {"risk_targets": {}, "evaluations": {}}

    res = create_purchase_request(
        product_id="FOODS_3_795",
        location_id="CA_1",
        recommended_option="FASTEST",
        summary="Thử tạo phiếu khi chưa chạy evaluate_supplier_options",
        context=ctx,
    )
    assert "error" in res
    assert "evaluate_supplier_options" in res["error"]

    cnt_after = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]
    assert cnt_after == cnt_before


@requires_db
def test_builds_three_lines_from_evaluation():
    """2. Chạy get_stock_risk + evaluate_supplier_options cho FOODS_3_795 @ CA_1 rồi tạo phiếu -> 3 dòng khớp đánh giá và có lưu score."""
    ctx, risk, ev = _prepare_context_foods_3_795(qty=100)

    res = create_purchase_request(
        product_id=risk["product_id"],
        location_id=risk["location_id"],
        recommended_option=ev["recommended_option"],
        summary="Tạo phiếu từ kết quả đánh giá",
        context=ctx,
    )
    assert "error" not in res, res
    assert res["status"] == "DRAFT"
    assert res["lines_count"] == 3

    lines = execute_sql(
        """SELECT option_type, supplier_id, qty, unit_price, score, is_recommended
           FROM purchase_request_lines
           WHERE request_id = %(rid)s""",
        {"rid": res["request_id"]},
    )
    assert len(lines) == 3

    rec_lines = [l for l in lines if l["is_recommended"]]
    assert len(rec_lines) == 1
    assert rec_lines[0]["option_type"] == ev["recommended_option"]

    for line in lines:
        opt_key = line["option_type"]
        assert opt_key in ev["options"]
        expected_opt = ev["options"][opt_key]
        assert int(line["supplier_id"]) == int(expected_opt["supplier_id"])
        assert int(line["qty"]) == int(expected_opt["qty"])
        assert round(float(line["unit_price"]), 2) == round(float(expected_opt["unit_price"]), 2)
        assert line["score"] is not None
        assert round(float(line["score"]), 2) == round(float(expected_opt["score"]), 2)


@requires_db
def test_ignores_llm_numbers():
    """3. Truyền thêm lines=[{product_id: FOODS_2_074, qty: 1000, unit_price: 10.0}] -> vẫn tạo FOODS_3_795 theo đánh giá."""
    ctx, risk, ev = _prepare_context_foods_3_795(qty=100)
    foods_2_074_id = execute_sql("SELECT id FROM products WHERE sku_code = 'FOODS_2_074' LIMIT 1")[0]["id"]

    res = create_purchase_request(
        product_id=risk["product_id"],
        location_id=risk["location_id"],
        recommended_option="BALANCED",
        summary="Kiểm tra bỏ qua tham số lines của LLM",
        lines=[{"product_id": foods_2_074_id, "qty": 1000, "unit_price": 10.0}],
        context=ctx,
    )
    assert "error" not in res, res
    assert res["lines_count"] == 3

    lines = execute_sql(
        """SELECT l.product_id, p.sku_code, l.qty, l.unit_price, l.option_type
           FROM purchase_request_lines l
           JOIN products p ON p.id = l.product_id
           WHERE l.request_id = %(rid)s""",
        {"rid": res["request_id"]},
    )
    assert len(lines) == 3
    for line in lines:
        assert line["sku_code"] == "FOODS_3_795"
        assert line["product_id"] != foods_2_074_id
        assert int(line["qty"]) == int(ev["options"][line["option_type"]]["qty"])
        assert round(float(line["unit_price"]), 2) == round(float(ev["options"][line["option_type"]]["unit_price"]), 2)


@requires_db
def test_rejects_sku_mismatch():
    """4. Lệnh người dùng nói FOODS_3_795 nhưng product_id là FOODS_2_074 -> lỗi, không ghi."""
    ctx, _, _ = _prepare_context_foods_3_795(qty=100)
    foods_2_074_id = execute_sql("SELECT id FROM products WHERE sku_code = 'FOODS_2_074' LIMIT 1")[0]["id"]
    cnt_before = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]

    res = create_purchase_request(
        product_id=foods_2_074_id,
        location_id=1,
        recommended_option="FASTEST",
        summary="Thử tạo lệch SKU",
        context=ctx,
    )
    assert "error" in res
    assert "FOODS_3_795" in res["error"] and "FOODS_2_074" in res["error"]

    cnt_after = execute_sql("SELECT COUNT(*) AS cnt FROM purchase_requests")[0]["cnt"]
    assert cnt_after == cnt_before


@requires_db
def test_summary_matches_line_sku():
    """5. SKU trong summary trùng với sku_code của dòng hàng."""
    ctx, risk, _ = _prepare_context_foods_3_795(qty=100)

    res = create_purchase_request(
        product_id=risk["product_id"],
        location_id=risk["location_id"],
        recommended_option="BALANCED",
        summary="Cần bổ sung hàng dự phòng cho kho.",
        context=ctx,
    )
    assert "error" not in res, res

    req_row = execute_sql("SELECT summary FROM purchase_requests WHERE id = %(rid)s", {"rid": res["request_id"]})[0]
    line_rows = execute_sql(
        """SELECT DISTINCT p.sku_code
           FROM purchase_request_lines l
           JOIN products p ON p.id = l.product_id
           WHERE l.request_id = %(rid)s""",
        {"rid": res["request_id"]},
    )
    assert len(line_rows) == 1
    line_sku = line_rows[0]["sku_code"]

    skus_in_summary = [m.group(0) for m in re.finditer(r"(FOODS|HOBBIES|HOUSEHOLD)_\d+_\d+", req_row["summary"])]
    assert len(skus_in_summary) >= 1
    assert all(s == line_sku for s in skus_in_summary)


@requires_db
def test_currency_from_quote():
    """6. currency của phiếu bằng currency của báo giá."""
    ctx, risk, ev = _prepare_context_foods_3_795(qty=100)

    res = create_purchase_request(
        product_id=risk["product_id"],
        location_id=risk["location_id"],
        recommended_option="BALANCED",
        summary="Kiểm tra tiền tệ từ báo giá",
        context=ctx,
    )
    assert "error" not in res, res

    rec_quote_id = ev["options"][ev["recommended_option"]]["quote_id"]
    quote_row = execute_sql("SELECT TRIM(currency) AS currency FROM supplier_quotes WHERE id = %(qid)s", {"qid": rec_quote_id})[0]
    req_row = execute_sql("SELECT TRIM(currency) AS currency FROM purchase_requests WHERE id = %(rid)s", {"rid": res["request_id"]})[0]

    assert req_row["currency"] == quote_row["currency"]
    assert res["currency"].strip() == quote_row["currency"]


@requires_db
def test_runs_list_has_prompt():
    """7. GET /api/agent/runs có input_snapshot / prompt (chỉ trả phiên của chính user đăng nhập)."""
    login = client.post("/api/auth/login", data={"username": "manager@poc.local", "password": "manager123"})
    assert login.status_code == 200
    token = login.json()["access_token"]

    mgr_id = int(execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"])
    run_id = int(
        execute_sql(
            """INSERT INTO agent_runs
                 (trigger_type, triggered_by, model_name, status, business_date, input_snapshot, finished_at)
               VALUES ('MANUAL', %(uid)s, 'test-fixture', 'SUCCEEDED', '2016-05-22',
                       '{"prompt": "Kiểm tra tồn kho FOODS_3_795 tại CA_1"}'::jsonb, now())
               RETURNING id""",
            {"uid": mgr_id},
        )[0]["id"]
    )
    try:
        resp = client.get("/api/agent/runs?limit=5", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert "runs" in body and len(body["runs"]) > 0
        for run in body["runs"]:
            assert "input_snapshot" in run
            assert "prompt" in run
    finally:
        execute_sql("DELETE FROM agent_runs WHERE id = %(id)s", {"id": run_id})


@requires_db
def test_recommended_is_highest_score():
    """
    A2.3a (cập nhật theo luật khẩn cấp A3):
    - SKU rủi ro LOW (HOUSEHOLD_1_409 @ CA_1): chọn phương án điểm cao nhất (SCORE), bỏ qua needed_by_date='2023-12-31'.
    - SKU rủi ro HIGH sắp hết hàng (FOODS_3_795 @ CA_1): luật khẩn cấp chọn FASTEST (URGENCY).
    """
    ev_low = evaluate_supplier_options(
        product_id="HOUSEHOLD_1_409",
        location_id="CA_1",
        qty=50,
        needed_by_date="2023-12-31",
    )
    scores_low = {k: float(v["score"]) for k, v in ev_low["options"].items()}
    assert scores_low[ev_low["recommended_option"]] == max(scores_low.values())
    assert ev_low["recommendation_basis"] == "SCORE"
    assert ev_low["needed_by_date"] != "2023-12-31"

    ev_urgent = evaluate_supplier_options(
        product_id="FOODS_3_795",
        location_id="CA_1",
        qty=92,
        needed_by_date="2023-12-31",
    )
    assert ev_urgent["recommended_option"] == "FASTEST"
    assert ev_urgent["recommendation_basis"] == "URGENCY"
    assert ev_urgent["needed_by_date"] != "2023-12-31"


@requires_db
def test_recommendation_ignores_llm_choice():
    """
    A2.3b (cập nhật theo luật khẩn cấp A3):
    Với FOODS_3_795 @ CA_1 (rủi ro HIGH, đủ hàng < 1 ngày), hệ thống chọn FASTEST theo luật khẩn cấp;
    truyền recommended_option='BALANCED' từ mô hình sẽ bị bỏ qua và ghi nhận vào limitations_and_skipped_checks.
    """
    ctx, risk, ev = _prepare_context_foods_3_795(qty=92)
    assert ev["recommended_option"] == "FASTEST"
    assert ev["recommendation_basis"] == "URGENCY"

    res = create_purchase_request(
        product_id=risk["product_id"],
        location_id=risk["location_id"],
        recommended_option="BALANCED",
        summary="Đề xuất bổ sung tồn kho theo chính sách an toàn.",
        context=ctx,
    )
    assert "error" not in res, res

    lines = execute_sql(
        "SELECT option_type, is_recommended FROM purchase_request_lines WHERE request_id = %(rid)s",
        {"rid": res["request_id"]},
    )
    rec_lines = [l for l in lines if l["is_recommended"]]
    assert len(rec_lines) == 1
    assert rec_lines[0]["option_type"] == "FASTEST"

    lims = ctx.get("limitations_and_skipped_checks") or {}
    assert "recommendation_override" in lims
    assert "Mô hình đề xuất BALANCED, hệ thống chọn FASTEST theo luật khẩn cấp" in lims["recommendation_override"]


@requires_db
def test_summary_no_contradiction():
    """
    A3.4 (cập nhật theo luật khẩn cấp A3):
    summary chứa đúng tên NCC khuyến nghị (NCC giao nhanh cho FASTEST/URGENCY),
    không chứa tên NCC khác, không có 'NCC NCC', không có nhãn tiếng Anh FASTEST/BALANCED/CHEAPEST.
    """
    ctx, risk, ev = _prepare_context_foods_3_795(qty=92)

    # Giả lập LLM viết câu mâu thuẫn nhắc tới NCC cân bằng trong khi luật khẩn cấp chọn FASTEST (NCC giao nhanh)
    res = create_purchase_request(
        product_id=risk["product_id"],
        location_id=risk["location_id"],
        recommended_option="BALANCED",
        summary="Đề xuất mua hàng từ NCC cân bằng (FOODS) để tiết kiệm chi phí.",
        context=ctx,
    )
    assert "error" not in res, res

    req_row = execute_sql(
        "SELECT summary, agent_note, stockout_date_estimate, recommendation_basis, recommendation_reason FROM purchase_requests WHERE id = %(rid)s",
        {"rid": res["request_id"]},
    )[0]
    summary_text = req_row["summary"]

    rec_opt = ev["options"][ev["recommended_option"]]
    assert rec_opt["supplier_name"] in summary_text
    for opt_info in ev["options"].values():
        if opt_info["supplier_code"] != rec_opt["supplier_code"]:
            assert opt_info["supplier_name"] not in summary_text
    assert "NCC NCC" not in summary_text
    for eng_label in ("FASTEST", "BALANCED", "CHEAPEST"):
        assert eng_label not in summary_text

    # agent_note mâu thuẫn với NCC khuyến nghị phải bị loại bỏ (None) và ghi nhận vào limitations_and_skipped_checks
    assert req_row["agent_note"] is None
    assert "agent_note_discarded" in (ctx.get("limitations_and_skipped_checks") or {})
    assert req_row["stockout_date_estimate"] is not None
    assert req_row["recommendation_basis"] == "URGENCY"
    assert req_row["recommendation_reason"]


@pytest.mark.llm
@pytest.mark.ollama
@pytest.mark.timeout(240)
@ollama_mark
def test_end_to_end_foods_3_795():
    """8 & A2.3c: Chạy thật lệnh của phiên 38 3 lần với Ollama. Cả 3 lần: SKU FOODS_3_795, 3 dòng, FASTEST/URGENCY, cùng qty & total_value."""
    _run_deterministic_three_times()


@pytest.mark.llm
@pytest.mark.ollama
@pytest.mark.timeout(240)
@ollama_mark
def test_end_to_end_deterministic():
    """A7.12: Chạy lệnh của run 38 3 lần, cả 3 lần đều ra FASTEST / URGENCY với cùng qty và total_value."""
    _run_deterministic_three_times()


def _run_deterministic_three_times():
    prompt = "Phân tích rủi ro tồn kho cho SKU FOODS_3_795 tại kho CA_1 và tạo đề xuất mua hàng."
    rec_options = []
    rec_bases = []
    qtys = []
    totals = []

    for i in range(3):
        t0 = time.perf_counter()
        res = run_agent(prompt=prompt, user_id=3)
        _ = round(time.perf_counter() - t0, 2)

        assert res["status"] == "SUCCEEDED"
        assert res["purchase_request_code"] is not None, f"Lần {i+1} không tạo được phiếu: {res}"

        pr_row = execute_sql(
            "SELECT id, code, total_value, summary, agent_note, recommendation_basis, recommendation_reason, business_date FROM purchase_requests WHERE code = %(c)s",
            {"c": res["purchase_request_code"]},
        )[0]
        lines = execute_sql(
            """SELECT l.qty, l.unit_price, l.score, l.is_recommended, l.option_type, p.sku_code
               FROM purchase_request_lines l
               JOIN products p ON p.id = l.product_id
               WHERE l.request_id = %(rid)s""",
            {"rid": pr_row["id"]},
        )
        assert len(lines) == 3
        assert all(l["sku_code"] == "FOODS_3_795" for l in lines)
        assert all(l["score"] is not None for l in lines)

        rec_lines = [l for l in lines if l["is_recommended"]]
        assert len(rec_lines) == 1
        rec = rec_lines[0]
        expected_total = round(int(rec["qty"]) * float(rec["unit_price"]), 2)
        actual_total = round(float(pr_row["total_value"]), 2)
        assert actual_total == expected_total

        rec_options.append(rec["option_type"])
        rec_bases.append(pr_row["recommendation_basis"])
        qtys.append(int(rec["qty"]))
        totals.append(actual_total)

    assert rec_options == ["FASTEST", "FASTEST", "FASTEST"], f"Kỳ vọng 3 lần FASTEST theo luật khẩn cấp, nhận: {rec_options}"
    assert rec_bases == ["URGENCY", "URGENCY", "URGENCY"], f"Kỳ vọng 3 lần URGENCY, nhận: {rec_bases}"
    assert len(set(qtys)) == 1, f"Số lượng qty không đồng nhất giữa 3 lần chạy: {qtys}"
    assert len(set(totals)) == 1, f"Tổng giá trị không đồng nhất giữa 3 lần chạy: {totals}"
    return (rec_options, qtys, totals)
