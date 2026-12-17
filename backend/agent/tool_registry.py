import inspect
import json
import logging
import re
from typing import Dict, Any, List, Optional, Tuple
from backend.agent.tools.stock_risk import get_stock_risk
from backend.agent.tools.forecast_summary import get_forecasts_summary
from backend.agent.tools.supplier_quotes import get_supplier_quotes
from backend.agent.tools.supplier_options import evaluate_supplier_options
from backend.agent.tools.purchase_request import create_purchase_request
from backend.agent.tools.contract_clauses import search_contract_clauses
from backend.agent.tools.audit import (
    query_purchase_requests,
    get_purchase_request_audit,
    get_supplier_compliance,
)
from backend.core.database import execute_sql

logger = logging.getLogger("procurement_backend")
_SKU_MENTION_RE = re.compile(r"\b([A-Za-z]+)[\s_-]+(\d+)[\s_-]+(\d+)\b")


def normalize_sku_mentions(text: str) -> List[str]:
    """Chuẩn hóa mọi cách viết SKU trong văn bản (vd 'foods 2 082' -> 'FOODS_2_082'), chỉ giữ mã có trong bảng products."""
    if not text:
        return []
    candidates: List[str] = []
    seen = set()
    for m in _SKU_MENTION_RE.finditer(text):
        cand = f"{m.group(1).upper()}_{m.group(2)}_{m.group(3)}"
        if cand not in seen:
            seen.add(cand)
            candidates.append(cand)
    if not candidates:
        return []
    rows = execute_sql(
        "SELECT sku_code FROM products WHERE UPPER(sku_code) = ANY(%(codes)s)",
        {"codes": candidates},
    )
    valid_map = {str(r["sku_code"]).upper(): str(r["sku_code"]) for r in rows}
    return [valid_map[c] for c in candidates if c in valid_map]

# Danh sách tool schema theo chuẩn OpenAI function calling
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_stock_risk",
            "description": "Kiểm tra mức độ rủi ro tồn kho (thiếu hàng hoặc dư hàng), tính toán ROP, tồn an toàn và số ngày cover cho SKU tại kho chỉ định; khi bỏ trống product_id thì trả danh sách các mặt hàng đang có cảnh báo mở từ Sổ cái tồn kho (lọc theo cửa hàng, loại cảnh báo SHORTAGE/EXCESS và mức rủi ro HIGH/MEDIUM/LOW). CHỈ gọi khi câu hỏi nhắc tới tồn kho, rủi ro, cảnh báo, hết hàng, đặt hàng, lập phiếu hoặc đánh giá nhà cung cấp; KHÔNG gọi cho câu chỉ hỏi dự báo bán hàng hoặc câu hỏi về giá trần, đơn giá trần, điều khoản, quy định, hợp đồng, phạt, chiết khấu của nhà cung cấp, kể cả khi câu có mã SKU.",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_id": {
                        "type": ["integer", "string"],
                        "description": "ID hoặc mã SKU của sản phẩm (ví dụ: 'FOODS_3_795' hoặc 1). Để trống khi hỏi danh sách mặt hàng có rủi ro theo cửa hàng hoặc toàn hệ thống."
                    },
                    "location_id": {
                        "type": ["integer", "string"],
                        "description": "Mã cửa hàng/kho CHỈ khi câu hỏi của người dùng có nêu rõ tên cửa hàng (vd 'CA_1', 'TX_1'). BẮT BUỘC ĐỂ TRỐNG nếu người dùng không nêu tên cửa hàng."
                    },
                    "alert_type": {
                        "type": "string",
                        "enum": ["SHORTAGE", "EXCESS"],
                        "description": "Tùy chọn khi hỏi danh sách không có SKU: lọc loại cảnh báo thiếu hàng (SHORTAGE) hoặc dư hàng (EXCESS)."
                    },
                    "risk_level": {
                        "type": "string",
                        "enum": ["HIGH", "MEDIUM", "LOW"],
                        "description": "Tùy chọn khi hỏi danh sách không có SKU: lọc mức rủi ro Cao (HIGH), Trung bình (MEDIUM) hoặc Thấp (LOW)."
                    },
                    "as_of_date": {
                        "type": "string",
                        "description": "Ngày kiểm tra (định dạng YYYY-MM-DD), mặc định là ngày hiện tại hoặc ngày snapshot mới nhất."
                    }
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_forecasts_summary",
            "description": "Lấy tóm tắt dự báo nhu cầu (dự báo trung bình total_mean, khoảng thấp-cao 80% total_low..total_high, basis, và p10/p50/p90) trong horizon_days ngày tới cho một hoặc nhiều sản phẩm tại kho. Dùng trực tiếp công cụ này (không gọi get_stock_risk) khi người dùng chỉ hỏi dự báo bán hàng hoặc nhu cầu.",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_ids": {
                        "type": "array",
                        "items": {"type": ["integer", "string"]},
                        "description": "Danh sách ID hoặc mã SKU cần lấy dự báo."
                    },
                    "location_id": {
                        "type": ["integer", "string"],
                        "description": "Mã cửa hàng/kho nếu người dùng có nêu rõ; để trống nếu câu hỏi không nêu cửa hàng."
                    },
                    "horizon_days": {
                        "type": "integer",
                        "description": "Số ngày dự báo tương lai (mặc định 28 ngày)."
                    }
                },
                "required": ["product_ids"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_supplier_quotes",
            "description": "Lấy danh sách báo giá hiệu lực của các nhà cung cấp cho sản phẩm theo số lượng dự kiến, có tính chiết khấu số lượng. KHÔNG gọi khi hỏi đơn giá trần theo hợp đồng.",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_id": {
                        "type": ["integer", "string"],
                        "description": "ID hoặc mã SKU sản phẩm."
                    },
                    "location_id": {
                        "type": ["integer", "string"],
                        "description": "ID hoặc mã kho."
                    },
                    "qty": {
                        "type": "integer",
                        "description": "Số lượng sản phẩm dự kiến đặt hàng."
                    },
                    "as_of_date": {
                        "type": "string",
                        "description": "Ngày áp dụng báo giá (YYYY-MM-DD)."
                    }
                },
                "required": ["product_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "evaluate_supplier_options",
            "description": "Đánh giá, kiểm tra tuân thủ hợp đồng, chấm điểm và xếp hạng 3 phương án nhà cung cấp hợp lệ: CHEAPEST (đơn giá thấp nhất), FASTEST (giao nhanh nhất), BALANCED (cân bằng tối ưu). Phương án có trạng thái BLOCKED đã bị hệ thống loại theo hợp đồng; không được khuyến nghị; phải nêu lý do loại khi trả lời về chọn NCC. Tự động tính số lượng đề xuất riêng theo thời gian giao và MOQ của từng phương án. BẮT BUỘC gọi (sau get_stock_risk, get_forecasts_summary, get_supplier_quotes) khi người dùng hỏi vì sao chọn, vì sao không chọn, NCC có được xét không, so sánh, thay vì, hoặc nên chọn nhà cung cấp nào; không gọi create_purchase_request nếu không yêu cầu lập phiếu.",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_id": {
                        "type": ["integer", "string"],
                        "description": "ID hoặc mã SKU."
                    },
                    "location_id": {
                        "type": ["integer", "string"],
                        "description": "ID hoặc mã kho."
                    },
                    "qty": {
                        "type": "integer",
                        "description": "Số lượng tham chiếu (tùy chọn; hệ thống tự tính recommended_qty riêng cho từng nhà cung cấp)."
                    },
                    "needed_by_date": {
                        "type": "string",
                        "description": "Ngày cần hàng có mặt tại kho (YYYY-MM-DD)."
                    },
                    "weights": {
                        "type": "object",
                        "description": "Trọng số tùy chỉnh cho giá, tốc độ và độ tin cậy. Mặc định {'price': 0.4, 'lead_time': 0.3, 'reliability': 0.3}"
                    }
                },
                "required": ["product_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "create_purchase_request",
            "description": "Tạo phiếu đề xuất mua hàng ở trạng thái DRAFT từ kết quả evaluate_supplier_options trong phiên. Tuyệt đối không tạo đơn đặt hàng thực tế.",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_id": {
                        "type": ["integer", "string"],
                        "description": "ID sản phẩm hoặc mã SKU (ví dụ: 7 hoặc 'FOODS_3_795') đã đánh giá."
                    },
                    "location_id": {
                        "type": ["integer", "string"],
                        "description": "ID kho hoặc mã kho (ví dụ: 1 hoặc 'CA_1') đã đánh giá."
                    },
                    "recommended_option": {
                        "type": "string",
                        "enum": ["FASTEST", "BALANCED", "CHEAPEST"],
                        "description": "Phương án mô hình đề xuất (chỉ dùng để đối chiếu; server sẽ tự động chọn phương án có điểm tổng hợp cao nhất làm khuyến nghị)."
                    },
                    "summary": {
                        "type": "string",
                        "description": "Ghi chú nhận xét bổ sung của Agent (lưu riêng vào agent_note tối đa 300 ký tự; summary chính của phiếu do server tự sinh)."
                    }
                },
                "required": ["product_id", "location_id", "recommended_option", "summary"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "search_contract_clauses",
            "description": "Tìm điều khoản hợp đồng và phụ lục của nhà cung cấp khi người dùng hỏi về hợp đồng, điều khoản, cam kết, thời gian giao hàng, phạt, thanh toán, đơn giá trần, MOQ, chiết khấu hoặc hiệu lực; truyền as_of nếu nêu thời điểm khác hiện tại (vd 'năm 2015', 'từ 01/07/2016'). Gọi công cụ này cho mọi câu hỏi nhắc tên nhà cung cấp mà KHÔNG có mã SKU và KHÔNG hỏi về dự báo, tồn kho hay đặt hàng (vd đơn giá gồm phí chở hàng/thuế chưa, kiểm tra khi nhận hàng, đổi trả hàng lỗi, bão lụt/bất khả kháng, chấm dứt, tranh chấp).",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Câu hỏi hoặc từ khóa điều khoản hợp đồng."
                    },
                    "supplier": {
                        "type": ["integer", "string"],
                        "description": "Tên đầy đủ hoặc mã nhà cung cấp nếu câu hỏi có nêu."
                    },
                    "as_of": {
                        "type": "string",
                        "description": "Ngày xét hiệu lực (YYYY-MM-DD) khi nêu thời điểm khác hiện tại."
                    }
                },
                "required": ["query"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "query_purchase_requests",
            "description": "Tra cứu lịch sử phiếu đề xuất mua hàng (CHỈ ĐỌC) theo trạng thái, nhà cung cấp, SKU, cửa hàng, khoảng ngày tạo, quản lý có đổi phương án không, trạng thái tuân thủ hợp đồng (OK/WARN/BLOCKED) hoặc mã cảnh báo hợp đồng. Dùng cho câu hỏi kiểm toán: phiếu nào, bao nhiêu phiếu, tổng giá trị phiếu, phiếu đã duyệt có cảnh báo hợp đồng, phiếu quản lý đổi phương án. KHÔNG gọi công cụ dự báo hay lập phiếu.",
            "parameters": {
                "type": "object",
                "properties": {
                    "status": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["DRAFT", "PENDING_APPROVAL", "APPROVED", "REJECTED", "REVISION_REQUESTED", "CANCELLED"]},
                        "description": "Lọc theo danh sách trạng thái phiếu (vd ['APPROVED'], ['PENDING_APPROVAL'], ['REJECTED'])."
                    },
                    "supplier": {
                        "type": ["integer", "string"],
                        "description": "Tên ĐẦY ĐỦ hoặc mã nhà cung cấp của phương án đang chọn (vd 'NCC giao chậm (FOODS)', 'NCC cân bằng (FOODS)', 'NCC cân bằng (HOUSEHOLD)', 'SUP_FOOD_CHEAP'). Bắt buộc giữ nguyên tên đầy đủ từ câu hỏi, không rút gọn."
                    },
                    "sku": {
                        "type": "string",
                        "description": "Mã SKU cần lọc (nếu có)."
                    },
                    "store": {
                        "type": "string",
                        "description": "Mã cửa hàng cần lọc (nếu có)."
                    },
                    "from_date": {
                        "type": "string",
                        "description": "Ngày tạo từ (YYYY-MM-DD)."
                    },
                    "to_date": {
                        "type": "string",
                        "description": "Ngày tạo đến (YYYY-MM-DD)."
                    },
                    "option_changed": {
                        "type": "boolean",
                        "description": "CHỈ truyền true khi câu hỏi hỏi về phiếu quản lý đổi / thay đổi / chọn phương án khác khuyến nghị của Agent. Bỏ trống nếu không hỏi đổi phương án."
                    },
                    "selected_compliance": {
                        "type": "string",
                        "enum": ["OK", "WARN", "BLOCKED"],
                        "description": "CHỈ truyền khi câu hỏi hỏi về trạng thái tuân thủ hoặc cảnh báo hợp đồng (WARN = có cảnh báo, OK = đạt, BLOCKED = bị chặn). Bỏ trống khi chỉ hỏi tổng giá trị hoặc số phiếu theo NCC."
                    },
                    "check_code": {
                        "type": "string",
                        "enum": [
                            "ON_TIME_BELOW_COMMITMENT",
                            "MOQ_MISMATCH",
                            "LEAD_TIME_MISMATCH",
                            "PRICE_ABOVE_CEILING",
                            "NO_ACTIVE_CONTRACT",
                            "SKU_NOT_IN_PRICE_TABLE",
                        ],
                        "description": "CHỈ truyền khi câu hỏi nêu đúng 1 loại lỗi cụ thể (vd ON_TIME_BELOW_COMMITMENT). Nếu chỉ hỏi chung 'có cảnh báo hợp đồng' thì KHÔNG truyền check_code, chỉ truyền selected_compliance='WARN'."
                    },
                    "has_snapshot": {
                        "type": "boolean",
                        "description": "Bỏ trống trừ khi câu hỏi hỏi riêng phiếu cũ chưa có ảnh chụp (false) hoặc chỉ phiếu có ảnh chụp (true)."
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Số dòng tối đa trả về (mặc định 20, tối đa 50)."
                    }
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_purchase_request_audit",
            "description": "Xem toàn bộ hồ sơ kiểm toán của MỘT phiếu đề xuất theo mã (dạng PR-YYYYMMDD-NNNN): ảnh chụp các phương án và kết quả kiểm tra hợp đồng kèm căn cứ điều khoản (contract_no, clause_no, source_quote), lịch sử đổi phương án, dòng thời gian duyệt và cấu hình lúc lập phiếu. Dùng khi câu hỏi nêu cụ thể một mã phiếu PR-... (CHỈ ĐỌC).",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "Mã phiếu đề xuất cần kiểm toán (vd 'PR-20261206-0001')."
                    }
                },
                "required": ["code"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_supplier_compliance",
            "description": "Kiểm tra đối chiếu dữ liệu nhà cung cấp hiện hành với hợp đồng đã xác nhận (lệch MOQ, lệch thời gian giao hàng, đơn giá vượt giá trần, tỉ lệ giao đúng hạn so với cam kết). Truyền tên/mã NCC nếu hỏi 1 NCC; BỎ TRỐNG supplier để rà soát TẤT CẢ nhà cung cấp đang lệch dữ liệu với hợp đồng (CHỈ ĐỌC).",
            "parameters": {
                "type": "object",
                "properties": {
                    "supplier": {
                        "type": ["integer", "string"],
                        "description": "Tên hoặc mã nhà cung cấp cần kiểm tra. Bỏ trống nếu hỏi 'NCC nào đang lệch dữ liệu với hợp đồng?'."
                    }
                }
            }
        }
    }
]

TOOL_FUNCTIONS = {
    "get_stock_risk": get_stock_risk,
    "get_forecasts_summary": get_forecasts_summary,
    "get_supplier_quotes": get_supplier_quotes,
    "evaluate_supplier_options": evaluate_supplier_options,
    "create_purchase_request": create_purchase_request,
    "search_contract_clauses": search_contract_clauses,
    "query_purchase_requests": query_purchase_requests,
    "get_purchase_request_audit": get_purchase_request_audit,
    "get_supplier_compliance": get_supplier_compliance,
}


TOOL_SCHEMAS: Dict[str, Dict[str, Any]] = {
    t["function"]["name"]: (t["function"].get("parameters") or {})
    for t in TOOLS
    if isinstance(t, dict) and isinstance(t.get("function"), dict) and t["function"].get("name")
}


# 4G2 (H1.1): Bảng chuẩn hóa tên tham số gọi thay thế theo từng công cụ trước khi kiểm tra lược đồ
TOOL_ARGUMENT_ALIASES: Dict[str, Dict[str, Tuple[str, str]]] = {
    "get_forecasts_summary": {
        "product_id": ("product_ids", "wrap_list"),
    },
    "get_stock_risk": {
        "product_ids": ("product_id", "unwrap_single"),
    },
    "get_supplier_quotes": {
        "product_ids": ("product_id", "unwrap_single"),
    },
    "evaluate_supplier_options": {
        "product_ids": ("product_id", "unwrap_single"),
    },
    "create_purchase_request": {
        "product_ids": ("product_id", "unwrap_single"),
    },
}


def _normalize_tool_arguments(name: str, kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """Chuẩn hóa các tên tham số gọi thay thế (product_id <-> product_ids) trước bước kiểm tra lược đồ."""
    aliases = TOOL_ARGUMENT_ALIASES.get(name)
    if not aliases:
        return kwargs
    for alias_key, (target_key, mode) in aliases.items():
        if alias_key not in kwargs:
            continue
        val = kwargs.pop(alias_key)
        cur = kwargs.get(target_key)
        target_empty = (
            target_key not in kwargs
            or cur is None
            or (isinstance(cur, str) and cur.strip() == "")
            or (isinstance(cur, list) and len(cur) == 0)
        )
        if not target_empty:
            continue
        if mode == "wrap_list":
            if val is not None and not (isinstance(val, str) and val.strip() == ""):
                kwargs[target_key] = list(val) if isinstance(val, (list, tuple)) else [val]
        elif mode == "unwrap_single":
            if isinstance(val, (list, tuple)):
                if len(val) == 1:
                    kwargs[target_key] = val[0]
            elif val is not None and not (isinstance(val, str) and val.strip() == ""):
                kwargs[target_key] = val
    return kwargs


def _missing_arg_payload(name: str, arg_name: str) -> str:
    return json.dumps(
        {
            "error": "MISSING_ARGUMENT",
            "argument": arg_name,
            "message_vi": f"Thiếu tham số bắt buộc '{arg_name}' khi gọi công cụ '{name}'.",
        },
        ensure_ascii=False,
    )


def _invalid_arg_payload(name: str, arg_name: Optional[str] = None) -> str:
    msg = (
        f"Tham số '{arg_name}' không hợp lệ khi gọi công cụ '{name}'."
        if arg_name
        else f"Tham số truyền vào công cụ '{name}' không hợp lệ."
    )
    return json.dumps(
        {
            "error": "INVALID_ARGUMENT",
            "argument": arg_name,
            "message_vi": msg,
        },
        ensure_ascii=False,
    )


def execute_tool(name: str, arguments: Dict[str, Any], context: Optional[Dict[str, Any]] = None) -> str:
    """
    Thực thi hàm tool theo tên và tham số truyền vào, trả về chuỗi JSON kết quả.
    Tự động kiểm tra tham số theo lược đồ/chữ ký hàm (4G G3) và đưa ngoại lệ về JSON error chuẩn.
    """
    if name not in TOOL_FUNCTIONS:
        return json.dumps(
            {
                "error": "UNKNOWN_TOOL",
                "message_vi": f"Công cụ '{name}' không tồn tại trong hệ thống.",
            },
            ensure_ascii=False,
        )

    func = TOOL_FUNCTIONS[name]
    if not isinstance(arguments, dict):
        return _invalid_arg_payload(name)
    kwargs = _normalize_tool_arguments(name, dict(arguments))

    # 4G (G3) + 4G2 (H1.2): Kiểm tra tham số bắt buộc; hàm có **kwargs không chặn tham số lạ bằng INVALID_ARGUMENT
    schema = TOOL_SCHEMAS.get(name) or {}
    sig = inspect.signature(func)
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    if not has_var_kw:
        allowed_keys = set((schema.get("properties") or {}).keys()) | {
            p_name for p_name in sig.parameters if p_name != "context"
        }
        for arg_k in kwargs:
            if allowed_keys and arg_k not in allowed_keys:
                return _invalid_arg_payload(name, str(arg_k))
    for req_arg in schema.get("required") or []:
        val = kwargs.get(req_arg)
        is_empty = (
            req_arg not in kwargs
            or val is None
            or (req_arg != "summary" and isinstance(val, str) and val.strip() == "")
            or (isinstance(val, list) and len(val) == 0)
        )
        if is_empty:
            return _missing_arg_payload(name, str(req_arg))

    if name in (
        "get_stock_risk",
        "get_forecasts_summary",
        "get_supplier_quotes",
        "evaluate_supplier_options",
        "search_contract_clauses",
        "query_purchase_requests",
        "get_purchase_request_audit",
        "get_supplier_compliance",
    ) and context is not None:
        kwargs["context"] = context
    elif name == "create_purchase_request":
        ctx = context if context is not None else {}
        if "run_id" in ctx and "run_id" not in kwargs:
            kwargs["run_id"] = ctx["run_id"]
        if "actor_id" in ctx and "actor_id" not in kwargs:
            kwargs["actor_id"] = ctx["actor_id"]
        kwargs["context"] = ctx

    # 4G (G3): Bắt riêng lỗi thiếu/sai tham số theo chữ ký hàm, không trả nguyên văn TypeError Python
    try:
        inspect.signature(func).bind(**kwargs)
    except TypeError as te:
        te_msg = str(te)
        m_miss = re.search(r"missing a required argument:\s*'([^']+)'", te_msg)
        if m_miss:
            return _missing_arg_payload(name, m_miss.group(1))
        m_unexp = re.search(r"got an unexpected keyword argument\s+'([^']+)'", te_msg)
        if m_unexp:
            return _invalid_arg_payload(name, m_unexp.group(1))
        return _invalid_arg_payload(name)

    try:
        result = func(**kwargs)
        if isinstance(result, dict) and result.get("error") == "SKU_NOT_FOUND" and isinstance(context, dict):
            user_prompt = str(context.get("user_prompt") or context.get("prompt") or "")
            valid_skus = normalize_sku_mentions(user_prompt) if user_prompt else []
            if len(valid_skus) == 1:
                corrected_sku = valid_skus[0]
                bad_sku = str(result.get("product_id") or kwargs.get("product_id") or "")
                if not bad_sku and isinstance(kwargs.get("product_ids"), list) and kwargs["product_ids"]:
                    bad_sku = str(kwargs["product_ids"][0])
                if bad_sku.upper() != corrected_sku.upper():
                    retry_kwargs = dict(kwargs)
                    if name == "get_forecasts_summary":
                        retry_kwargs["product_ids"] = [corrected_sku]
                    else:
                        retry_kwargs["product_id"] = corrected_sku
                    retry_res = func(**retry_kwargs)
                    logger.info(
                        "SKU guard: chuẩn hóa SKU từ '%s' sang '%s' theo câu hỏi người dùng (tool=%s)",
                        bad_sku,
                        corrected_sku,
                        name,
                    )
                    context["_last_sku_correction"] = {"from": bad_sku, "to": corrected_sku}
                    if isinstance(retry_res, dict):
                        retry_res["sku_corrected_from"] = bad_sku
                    result = retry_res
        return json.dumps(result, ensure_ascii=False, default=str)
    except Exception as e:
        logger.warning("Lỗi thực thi tool '%s': %s", name, e)
        return json.dumps(
            {
                "error": "TOOL_EXECUTION_ERROR",
                "message_vi": f"Không thể thực thi công cụ '{name}' do lỗi hệ thống.",
            },
            ensure_ascii=False,
        )

