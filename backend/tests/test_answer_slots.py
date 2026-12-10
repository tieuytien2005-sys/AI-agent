"""Tests hệ thống ô số liệu (A4), rút gọn dữ liệu gửi mô hình (A5) và định dạng số server (A6) (A9: #5–#12)."""
import json
import re
from typing import Any, Dict, List

import backend.core.config as config
from backend.agent.answer_slots import (
    build_answer_slots,
    render_slot_answer,
    validate_slot_answer,
)
from backend.agent.orchestrator import compact_tool_result_for_llm, run_agent
from backend.agent.tools.forecast_summary import get_forecasts_summary
from backend.agent.tools.purchase_request import create_purchase_request
from backend.agent.tools.stock_risk import get_stock_risk
from backend.agent.tools.supplier_options import evaluate_supplier_options
from backend.core.database import execute_sql
from backend.tests.test_agent_timeout import _FakeLLMServer, _tool_call_response


def _sample_tool_history():
    return [
        (
            "get_forecasts_summary",
            {
                "store_code": "CA_1",
                "products": [
                    {
                        "sku_code": "FOODS_3_795",
                        "store_code": "CA_1",
                        "basis": "MEAN",
                        "horizon_days": 7,
                        "period_start": "2016-05-23",
                        "period_end": "2016-05-29",
                        "total_mean": 22.9,
                        "total_low": 15.3,
                        "total_high": 34.9,
                    }
                ],
            },
        ),
        (
            "get_stock_risk",
            {
                "sku_code": "FOODS_3_795",
                "store_code": "CA_1",
                "on_hand": 1,
                "on_order": 0,
                "net_inventory": 1,
                "days_of_cover": 0.3,
                "reorder_point": 13.0,
                "order_up_to": 103.7,
                "risk_level": "HIGH",
                "risk_reason": {"code": "NET_LE_ROP", "text": "Cao vì tổng tồn 1 ≤ điểm đặt hàng lại 13,0"},
                "recommended_qty": 103,
            },
        ),
        (
            "evaluate_supplier_options",
            {
                "recommended_option": "FASTEST",
                "currency": "USD",
                "options": {
                    "FASTEST": {
                        "supplier_id": 1,
                        "supplier_name": "NCC giao nhanh (FOODS)",
                        "lead_time_days": 3,
                        "unit_price": 1.89,
                        "qty": 103,
                        "total_value": 194.67,
                        "currency": "USD",
                        "expected_delivery_date": "2016-05-25",
                        "score": 84.86,
                    },
                    "BALANCED": {
                        "supplier_id": 2,
                        "supplier_name": "NCC cân bằng (FOODS)",
                        "lead_time_days": 7,
                        "unit_price": 1.63,
                        "qty": 120,
                        "total_value": 195.60,
                        "currency": "USD",
                        "expected_delivery_date": "2016-05-29",
                        "score": 88.10,
                    },
                    "CHEAPEST": {
                        "supplier_id": 2,
                        "supplier_name": "NCC cân bằng (FOODS)",
                        "lead_time_days": 7,
                        "unit_price": 1.63,
                        "qty": 120,
                        "total_value": 195.60,
                        "currency": "USD",
                        "expected_delivery_date": "2016-05-29",
                        "score": 88.10,
                    },
                },
            },
        ),
    ]


def test_slot_render_self_labeled():
    """#5: {du_bao_7.tb} điền ra chuỗi có '7 ngày' và khoảng ngày; {pa_nhanh_nhat.ten} là tên NCC, {pa_nhanh_nhat.thoi_gian_giao} có số ngày giao; {pa_nhanh_nhat.tong_tien} có số lượng."""
    slots, _ = build_answer_slots(_sample_tool_history())
    raw = "Dự báo {du_bao_7.tb}, khoảng {du_bao_7.khoang}. Chọn {pa_nhanh_nhat.ten}, giao {pa_nhanh_nhat.thoi_gian_giao}, tổng {pa_nhanh_nhat.tong_tien}."
    rendered, used = render_slot_answer(raw, slots)

    assert "22,9 đv (7 ngày, 23/05–29/05/2016)" in rendered
    assert "15,3–34,9 đv (khoảng 80%, 7 ngày)" in rendered
    assert "NCC giao nhanh (FOODS), giao 3 ngày" in rendered
    assert "194,67 USD (103 đv)" in rendered
    assert used == ["du_bao_7.tb", "du_bao_7.khoang", "pa_nhanh_nhat.ten", "pa_nhanh_nhat.thoi_gian_giao", "pa_nhanh_nhat.tong_tien"]


def test_slot_unknown_rejected():
    """#6a: Ô không tồn tại trong danh mục bị từ chối."""
    slots, opt_sids = build_answer_slots(_sample_tool_history())
    errs = validate_slot_answer("Dự báo là {du_bao_99.tb}.", slots, opt_sids)
    assert any("du_bao_99.tb" in e for e in errs)


def test_slot_missing_data_rejected():
    """#6b: Ô không có dữ liệu trong phiên (vd phieu.ma khi chưa lập phiếu) không có trong danh mục và bị từ chối."""
    slots, opt_sids = build_answer_slots(_sample_tool_history(), created_pr_code=None)
    assert "phieu.ma" not in slots
    errs = validate_slot_answer("Đã lập phiếu {phieu.ma} cho FOODS_3_795.", slots, opt_sids)
    assert any("phieu.ma" in e for e in errs)


def test_digits_outside_slots_rejected():
    """#7: 'bán 22.9 đơn vị' -> không hợp lệ; 'FOODS_3_795 ở CA_1, phiếu PR-20261126-0003' -> hợp lệ."""
    slots, opt_sids = build_answer_slots(_sample_tool_history(), created_pr_code="PR-20261126-0003")

    errs_bad = validate_slot_answer("Dự báo bán 22.9 đơn vị cho FOODS_3_795 ({du_bao_7.tb}).", slots, opt_sids)
    assert any("chữ số nằm ngoài ô" in e.lower() for e in errs_bad)

    errs_ok = validate_slot_answer(
        "FOODS_3_795 ở CA_1, phiếu PR-20261126-0003 ở trạng thái {phieu.trang_thai}, dự báo {du_bao_7.tb}.",
        slots,
        opt_sids,
    )
    assert errs_ok == [], errs_ok


def test_period_mismatch_rejected():
    """#8: '28 ngày tới bán {du_bao_7.tb}' -> không hợp lệ."""
    slots, opt_sids = build_answer_slots(_sample_tool_history())
    errs = validate_slot_answer("Dự báo 28 ngày tới bán {du_bao_7.tb}.", slots, opt_sids)
    assert any("sai kỳ" in e.lower() for e in errs)


def test_option_label_mismatch_rejected():
    """#9: 'rẻ nhất là {pa_nhanh_nhat.ten}' khi hai phương án khác NCC -> không hợp lệ; trùng NCC -> hợp lệ."""
    slots, opt_sids = build_answer_slots(_sample_tool_history())
    # FASTEST (sid=1) != CHEAPEST (sid=2) -> bị từ chối
    errs_diff = validate_slot_answer("Phương án rẻ nhất là {pa_nhanh_nhat.ten}.", slots, opt_sids)
    assert any("gọi nhầm tên phương án" in e.lower() for e in errs_diff)

    # BALANCED (sid=2) == CHEAPEST (sid=2) -> được phép
    errs_same = validate_slot_answer("Phương án rẻ nhất là {pa_can_bang.ten}.", slots, opt_sids)
    assert errs_same == [], errs_same


def test_rewrite_then_fallback(monkeypatch):
    """#10: LLM giả trả sai quy tắc ô 2 lần -> SERVER_TEMPLATE, final_answer_rewrites = 1, có validation_errors."""
    seen_payloads: List[Dict[str, Any]] = []

    def responder(call_idx: int, payload: Dict[str, Any], _stop) -> Dict[str, Any]:
        seen_payloads.append(payload)
        if call_idx == 1:
            return _tool_call_response(
                "c_fc",
                "get_forecasts_summary",
                {"product_ids": ["FOODS_3_795"], "location_id": "CA_1", "horizon_days": 7},
            )
        # Lượt 2 (lần đầu viết ô) và lượt 3 (viết lại) đều cố tình vi phạm chữ số ngoài ô
        return {
            "id": f"bad-{call_idx}",
            "object": "chat.completion",
            "created": 1,
            "model": "fake",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "Tuần sau bán khoảng 22.9 đơn vị."},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 50, "completion_tokens": 15, "total_tokens": 65},
        }

    uid = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]
    with _FakeLLMServer(responder) as srv:
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)
        res = run_agent("Tuần sau FOODS_3_795 ở CA_1 bán bao nhiêu?", user_id=uid, user_role="MANAGER")

    assert res["status"] == "SUCCEEDED"
    assert res["final_answer_source"] == "SERVER_TEMPLATE"
    assert res["final_answer_rewrites"] == 1
    assert len(res["final_answer_validation_errors"]) >= 1
    assert res["final_answer_unverified_numbers"] == []
    # Lượt cuối dùng temperature=0 và chỉ lượt cuối mới có danh mục ô
    assert len(seen_payloads) == 3
    assert seen_payloads[1].get("temperature") == 0.0
    assert seen_payloads[2].get("temperature") == 0.0
    assert "du_bao_7.tb" not in json.dumps(seen_payloads[0], ensure_ascii=False)
    assert "du_bao_7.tb" in json.dumps(seen_payloads[1], ensure_ascii=False)


def test_compact_tool_payload(monkeypatch):
    """#11: Payload gửi mô hình của get_forecasts_summary không có daily_forecasts khi hỏi theo kỳ; bản lưu DB vẫn đầy đủ."""
    fc_full = get_forecasts_summary(product_ids=["FOODS_3_795"], location_id="CA_1", horizon_days=28)
    assert len(fc_full["products"][0]["daily_forecasts"]) == 28

    compact_str = compact_tool_result_for_llm("get_forecasts_summary", fc_full, "28 ngày tới FOODS_3_795 ở CA_1 bán bao nhiêu?")
    compact_obj = json.loads(compact_str)
    assert "daily_forecasts" not in compact_obj["products"][0]
    assert compact_obj["products"][0]["total_mean_display"] == fc_full["products"][0]["total_mean_display"]

    # Khi hỏi ngày cụ thể thì giữ daily_forecasts
    compact_day = json.loads(
        compact_tool_result_for_llm("get_forecasts_summary", fc_full, "Ngày 25/05/2016 FOODS_3_795 ở CA_1 bán bao nhiêu?")
    )
    assert "daily_forecasts" in compact_day["products"][0]

    # Kiểm tra qua run_agent: bản gửi mô hình rút gọn, bản lưu agent_tool_calls vẫn có đủ daily_forecasts
    seen_tool_msgs: List[str] = []

    def responder(call_idx: int, payload: Dict[str, Any], _stop) -> Dict[str, Any]:
        for m in payload.get("messages") or []:
            if m.get("role") == "tool" and m.get("name") == "get_forecasts_summary":
                seen_tool_msgs.append(m.get("content") or "")
        if call_idx == 1:
            return _tool_call_response(
                "c1",
                "get_forecasts_summary",
                {"product_ids": ["FOODS_3_795"], "location_id": "CA_1", "horizon_days": 28},
            )
        if call_idx == 2:
            return _tool_call_response(
                "c2",
                "evaluate_supplier_options",
                {"product_id": "FOODS_3_795", "location_id": "CA_1", "qty": 103},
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
                        "content": "Dự báo cho FOODS_3_795 tại CA_1 là {du_bao_28.tb}, khuyến nghị {pa_khuyen_nghi.ten}. Lưu ý: {hop_dong.chua_kiem}.",
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 50, "completion_tokens": 15, "total_tokens": 65},
        }

    uid = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]
    with _FakeLLMServer(responder) as srv:
        monkeypatch.setattr(config, "OLLAMA_BASE_URL", srv.base_url)
        res = run_agent("Dự báo 28 ngày tới và so sánh nhà cung cấp cho FOODS_3_795 ở CA_1", user_id=uid, user_role="MANAGER")

    assert res["final_answer_source"] == "MODEL_SLOTS"
    assert seen_tool_msgs and "daily_forecasts" not in seen_tool_msgs[0]

    db_tc = execute_sql(
        "SELECT result FROM agent_tool_calls WHERE run_id = %(rid)s AND tool_name = 'get_forecasts_summary'",
        {"rid": res["run_id"]},
    )[0]
    db_res = json.loads(db_tc["result"]) if isinstance(db_tc["result"], str) else db_tc["result"]
    assert len(db_res["products"][0]["daily_forecasts"]) == 28


def test_server_strings_vn_format():
    """#12: Quét toàn bộ 30 SKU: không có mẫu \\d+\\.\\d+ trong risk_reason.text, qty_note, recommendation_reason, purchase_request_skipped_reason."""
    dot_decimal = re.compile(r"\d+\.\d+")
    pairs = execute_sql(
        """SELECT ip.product_id, ip.location_id, p.sku_code, l.code AS store_code
           FROM inventory_policies ip
           JOIN products p ON p.id = ip.product_id
           JOIN locations l ON l.id = ip.location_id
           ORDER BY p.sku_code, l.code"""
    )
    assert len(pairs) >= 30
    mgr_id = execute_sql("SELECT id FROM users WHERE email = 'manager@poc.local' LIMIT 1")[0]["id"]

    for pair in pairs:
        pid, lid = int(pair["product_id"]), int(pair["location_id"])
        ctx: Dict[str, Any] = {
            "actor_id": mgr_id,
            "actor_role": "MANAGER",
            "business_date": "2016-05-22",
            "risk_targets": {},
            "evaluations": {},
            "limitations_and_skipped_checks": {},
        }
        rk = get_stock_risk(pid, lid, context=ctx)
        ev = evaluate_supplier_options(pid, lid, context=ctx)

        strings_to_check: List[tuple[str, str]] = []
        if isinstance(rk.get("risk_reason"), dict) and rk["risk_reason"].get("text"):
            strings_to_check.append(("risk_reason.text", str(rk["risk_reason"]["text"])))
        if rk.get("qty_note"):
            strings_to_check.append(("qty_note", str(rk["qty_note"])))
        if rk.get("recommendation"):
            strings_to_check.append(("recommendation", str(rk["recommendation"])))
        if ev.get("recommendation_reason"):
            strings_to_check.append(("recommendation_reason", str(ev["recommendation_reason"])))

        # Với các SKU bị skip (qty=0 hoặc recheck=NONE), gọi create_purchase_request để kiểm tra purchase_request_skipped_reason (không ghi DB)
        if rk["risk_level"] in ("LOW", "NONE") or rk["recommended_qty"] == 0:
            pr_res = create_purchase_request(
                product_id=pid,
                location_id=lid,
                recommended_option=ev["recommended_option"],
                summary="",
                context=ctx,
            )
            if isinstance(pr_res, dict) and pr_res.get("purchase_request_skipped_reason"):
                strings_to_check.append(("purchase_request_skipped_reason", str(pr_res["purchase_request_skipped_reason"])))
            elif isinstance(pr_res, dict) and pr_res.get("code"):
                # Dọn nếu lỡ tạo (trường hợp LOW/NONE mà có rec_qty>0)
                execute_sql("DELETE FROM purchase_requests WHERE id = %(id)s", {"id": pr_res["request_id"]})

        for label, txt in strings_to_check:
            assert not dot_decimal.search(txt), (
                f"Phát hiện số thập phân kiểu Anh trong {label} của {pair['sku_code']}@{pair['store_code']}: {txt}"
            )
