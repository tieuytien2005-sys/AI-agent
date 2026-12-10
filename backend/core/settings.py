"""Quản lý thông số nghiệp vụ hệ thống (S1–S6): đọc có bộ nhớ đệm, xác thực, lưu phiên bản, xem trước ảnh hưởng."""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import sys
import threading
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

import backend.core.config as config
from backend.core.database import execute_sql, get_db, text

GROUP_LABELS_VI: Dict[str, str] = {
    "display": "Hiển thị",
    "alerts": "Cảnh báo",
    "scoring": "Chọn NCC",
    "contract": "Hợp đồng",
    "approval": "Duyệt phiếu",
    "import": "Nạp dữ liệu",
    "forecast": "Dự báo",
}

GROUP_ORDER: Tuple[str, ...] = (
    "display",
    "alerts",
    "scoring",
    "contract",
    "approval",
    "import",
    "forecast",
)

# Danh mục chuẩn 18 thông số nghiệp vụ theo S1 (thứ tự hiển thị ổn định)
SETTINGS_SPEC: List[Dict[str, Any]] = [
    {
        "key": "display.dashboard_default_store",
        "group_key": "display",
        "value_type": "string_or_null",
        "default_value": None,
        "constraints": {"nullable": True, "ref": "locations.code"},
        "affects_alerts": False,
        "label_vi": "Cửa hàng mặc định trên Dashboard",
        "description_vi": "Mã cửa hàng tự động lọc khi mở Dashboard (để trống để xem tất cả cửa hàng).",
    },
    {
        "key": "display.dashboard_default_scope",
        "group_key": "display",
        "value_type": "enum",
        "default_value": "ALERTS",
        "constraints": {"options": ["ALERTS", "ALL"]},
        "affects_alerts": False,
        "label_vi": "Phạm vi hiển thị mặc định trên Dashboard",
        "description_vi": "Chọn mặc định chỉ hiện các SKU có cảnh báo hoặc hiển thị tất cả SKU khi mở Dashboard.",
    },
    {
        "key": "display.default_forecast_horizon",
        "group_key": "display",
        "value_type": "int",
        "default_value": 7,
        "constraints": {"options": [7, 28]},
        "affects_alerts": False,
        "label_vi": "Kỳ dự báo mặc định (ngày)",
        "description_vi": "Số ngày dự báo mặc định khi tra cứu nhu cầu không nêu rõ kỳ hạn (7 hoặc 28 ngày).",
    },
    {
        "key": "alerts.excess_medium_days",
        "group_key": "alerts",
        "value_type": "int",
        "default_value": 56,
        "constraints": {"min": 14, "max": 180},
        "affects_alerts": True,
        "label_vi": "Ngưỡng dư hàng mức Trung bình (ngày)",
        "description_vi": "Số ngày đủ bán (tính cả hàng đang về) vượt mức này và vượt mức cần có sẽ cảnh báo dư hàng Trung bình.",
    },
    {
        "key": "alerts.excess_high_days",
        "group_key": "alerts",
        "value_type": "int",
        "default_value": 90,
        "constraints": {"min": 21, "max": 365, "gt_key": "alerts.excess_medium_days"},
        "affects_alerts": True,
        "label_vi": "Ngưỡng dư hàng mức Cao (ngày)",
        "description_vi": "Số ngày đủ bán vượt mức này và vượt mức cần có sẽ cảnh báo dư hàng Cao (phải lớn hơn ngưỡng Trung bình).",
    },
    {
        "key": "alerts.medium_rop_multiplier",
        "group_key": "alerts",
        "value_type": "float",
        "default_value": 1.3,
        "constraints": {"min": 1.0, "max": 3.0, "step": 0.1, "lt_key": "alerts.warning_rop_multiplier"},
        "affects_alerts": True,
        "label_vi": "Hệ số cảnh báo trung bình theo ROP",
        "description_vi": "Tổng tồn ≤ hệ số này × ROP sẽ được xếp mức rủi ro Trung bình (bước 0,1; phải nhỏ hơn hệ số cảnh báo thấp).",
    },
    {
        "key": "alerts.warning_rop_multiplier",
        "group_key": "alerts",
        "value_type": "float",
        "default_value": 1.5,
        "constraints": {"min": 1.0, "max": 3.0, "step": 0.1},
        "affects_alerts": True,
        "label_vi": "Hệ số cảnh báo thấp theo ROP",
        "description_vi": "Tổng tồn ≤ hệ số này × ROP sẽ được xếp mức rủi ro Thấp (bước 0,1).",
    },
    {
        "key": "scoring.weight_price",
        "group_key": "scoring",
        "value_type": "int",
        "default_value": 40,
        "constraints": {"min": 0, "max": 100, "sum_group": "scoring_weights", "sum_target": 100},
        "affects_alerts": True,
        "label_vi": "Trọng số đơn giá (%)",
        "description_vi": "Tỉ trọng tiêu chí đơn giá khi chấm điểm tổng hợp nhà cung cấp (tổng 3 trọng số = 100%).",
    },
    {
        "key": "scoring.weight_lead",
        "group_key": "scoring",
        "value_type": "int",
        "default_value": 30,
        "constraints": {"min": 0, "max": 100, "sum_group": "scoring_weights", "sum_target": 100},
        "affects_alerts": True,
        "label_vi": "Trọng số thời gian giao (%)",
        "description_vi": "Tỉ trọng tiêu chí tốc độ giao hàng khi chấm điểm nhà cung cấp (tổng 3 trọng số = 100%).",
    },
    {
        "key": "scoring.weight_reliability",
        "group_key": "scoring",
        "value_type": "int",
        "default_value": 30,
        "constraints": {"min": 0, "max": 100, "sum_group": "scoring_weights", "sum_target": 100},
        "affects_alerts": True,
        "label_vi": "Trọng số độ tin cậy giao đúng hạn (%)",
        "description_vi": "Tỉ trọng tiêu chí tỉ lệ giao đúng hạn khi chấm điểm nhà cung cấp (tổng 3 trọng số = 100%).",
    },
    {
        "key": "scoring.urgency_enabled",
        "group_key": "scoring",
        "value_type": "bool",
        "default_value": True,
        "constraints": {},
        "affects_alerts": True,
        "label_vi": "Bật quy tắc ưu tiên khẩn cấp",
        "description_vi": "Khi bật, nếu phương án điểm cao nhất về sau ngày dự kiến hết hàng ở mức Cao/Trung bình, hệ thống ưu tiên phương án về kịp hoặc sớm nhất.",
    },
    {
        "key": "contract.severity.NO_ACTIVE_CONTRACT",
        "group_key": "contract",
        "value_type": "enum",
        "default_value": "HARD",
        "constraints": {"options": ["HARD", "SOFT"]},
        "affects_alerts": True,
        "label_vi": "Mức kiểm tra: Không có hợp đồng còn hiệu lực",
        "description_vi": "HARD chặn chọn nhà cung cấp; SOFT chỉ gắn cảnh báo mềm.",
    },
    {
        "key": "contract.severity.PRICE_ABOVE_CEILING",
        "group_key": "contract",
        "value_type": "enum",
        "default_value": "HARD",
        "constraints": {"options": ["HARD", "SOFT"]},
        "affects_alerts": True,
        "label_vi": "Mức kiểm tra: Đơn giá vượt giá trần hợp đồng",
        "description_vi": "HARD chặn chọn nhà cung cấp; SOFT chỉ gắn cảnh báo mềm.",
    },
    {
        "key": "contract.severity.ON_TIME_BELOW_COMMITMENT",
        "group_key": "contract",
        "value_type": "enum",
        "default_value": "SOFT",
        "constraints": {"options": ["HARD", "SOFT"]},
        "affects_alerts": True,
        "label_vi": "Mức kiểm tra: Tỉ lệ giao đúng hạn thấp hơn cam kết",
        "description_vi": "HARD chặn chọn nhà cung cấp; SOFT chỉ gắn cảnh báo mềm.",
    },
    {
        "key": "contract.severity.SKU_NOT_IN_PRICE_TABLE",
        "group_key": "contract",
        "value_type": "enum",
        "default_value": "SOFT",
        "constraints": {"options": ["HARD", "SOFT"]},
        "affects_alerts": True,
        "label_vi": "Mức kiểm tra: Mã hàng chưa có trong bảng giá trần",
        "description_vi": "HARD chặn chọn nhà cung cấp; SOFT chỉ gắn cảnh báo mềm.",
    },
    {
        "key": "approval.select_option_statuses",
        "group_key": "approval",
        "value_type": "enum_list",
        "default_value": ["DRAFT", "PENDING_APPROVAL"],
        "constraints": {"options": ["DRAFT", "PENDING_APPROVAL"], "min_items": 1},
        "affects_alerts": False,
        "label_vi": "Trạng thái phiếu được phép đổi phương án",
        "description_vi": "Các trạng thái phiếu mà Quản lý/Quản trị được phép đổi phương án nhà cung cấp từ ảnh chụp.",
    },
    {
        "key": "approval.min_reason_chars",
        "group_key": "approval",
        "value_type": "int",
        "default_value": 10,
        "constraints": {"min": 5, "max": 200},
        "affects_alerts": False,
        "label_vi": "Độ dài tối thiểu của lý do (ký tự)",
        "description_vi": "Áp dụng cho lý do đổi phương án, từ chối phiếu, yêu cầu chỉnh sửa phiếu và thay đổi cài đặt.",
    },
    {
        "key": "import.max_sales_days_after_business_date",
        "group_key": "import",
        "value_type": "int",
        "default_value": 35,
        "constraints": {"min": 7, "max": 60},
        "affects_alerts": False,
        "label_vi": "Số ngày bán tối đa vượt ngày nghiệp vụ",
        "description_vi": "Từ chối toàn file bán hàng nếu có ngày bán vượt quá mốc huấn luyện nhiều hơn số ngày này.",
    },
    {
        "key": "forecast.min_history_days_lgbm",
        "group_key": "forecast",
        "value_type": "int",
        "default_value": 90,
        "constraints": {"min": 60, "max": 365},
        "affects_alerts": False,
        "label_vi": "Số ngày lịch sử tối thiểu dùng LightGBM",
        "description_vi": "Chuỗi có ít hơn số ngày lịch sử này sẽ dùng dự báo đơn giản trung bình 7 ngày (áp từ lần dự báo hoặc bổ sung tiếp theo).",
    },
]

SPEC_BY_KEY: Dict[str, Dict[str, Any]] = {item["key"]: item for item in SETTINGS_SPEC}
DEFAULT_SETTINGS: Dict[str, Any] = {item["key"]: item["default_value"] for item in SETTINGS_SPEC}
SCORING_WEIGHT_KEYS: Tuple[str, str, str] = (
    "scoring.weight_price",
    "scoring.weight_lead",
    "scoring.weight_reliability",
)

_CACHE_LOCK = threading.RLock()
_CACHE_BY_DB: Dict[str, Tuple[Dict[str, Any], int]] = {}
_SETTINGS_OVERRIDE: contextvars.ContextVar[Optional[Dict[str, Any]]] = contextvars.ContextVar(
    "_SETTINGS_OVERRIDE", default=None
)


def _decode_json_val(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:
            return raw
    return raw


def _db_cache_key() -> str:
    return config.get_database_url()


def invalidate_settings_cache() -> None:
    """Xóa bộ nhớ đệm cấu hình ngay lập tức (gọi sau mọi lệnh lưu / khôi phục)."""
    with _CACHE_LOCK:
        _CACHE_BY_DB.clear()


@contextlib.contextmanager
def override_settings(overrides: Dict[str, Any]) -> Iterator[None]:
    """Ghi đè tạm cấu hình trong phạm vi luồng/request hiện tại (dùng cho POST /api/settings/preview, không ghi DB)."""
    base = _SETTINGS_OVERRIDE.get() or {}
    merged = {**base, **overrides}
    tok = _SETTINGS_OVERRIDE.set(merged)
    try:
        yield
    finally:
        _SETTINGS_OVERRIDE.reset(tok)


def _load_db_settings_uncached() -> Tuple[Dict[str, Any], int]:
    values = dict(DEFAULT_SETTINGS)
    version = 1
    try:
        rows = execute_sql("SELECT key, value FROM system_settings", {})
        for r in rows:
            k = str(r["key"])
            if k in SPEC_BY_KEY:
                values[k] = _decode_json_val(r["value"])
        vrows = execute_sql("SELECT COALESCE(MAX(version), 1) AS v FROM settings_versions", {})
        if vrows and vrows[0].get("v") is not None:
            version = int(vrows[0]["v"])
    except Exception:
        # Bảng chưa được migrate (vd chạy trên DB cũ trước migration): trả giá trị mặc định
        return values, version
    return values, version


def _get_cached_state() -> Tuple[Dict[str, Any], int]:
    db_key = _db_cache_key()
    with _CACHE_LOCK:
        entry = _CACHE_BY_DB.get(db_key)
        if entry is not None:
            return entry
    loaded = _load_db_settings_uncached()
    with _CACHE_LOCK:
        _CACHE_BY_DB[db_key] = loaded
    return loaded


def get_settings_snapshot() -> Dict[str, Any]:
    """Trả bản sao toàn bộ thông số cấu hình hiện hành (áp dụng override tạm nếu đang trong preview)."""
    values, _ = _get_cached_state()
    snap = dict(values)
    ov = _SETTINGS_OVERRIDE.get()
    if ov:
        for k, v in ov.items():
            if k in SPEC_BY_KEY:
                snap[k] = v
    return snap


def get_setting(key: str) -> Any:
    """Đọc giá trị hiện hành của một khóa cấu hình."""
    if key not in SPEC_BY_KEY:
        raise KeyError(f"Khóa cấu hình không hợp lệ: {key}")
    ov = _SETTINGS_OVERRIDE.get()
    if ov and key in ov:
        return ov[key]
    values, _ = _get_cached_state()
    return values.get(key, SPEC_BY_KEY[key]["default_value"])


def get_current_settings_version() -> int:
    """Trả số phiên bản cấu hình hiện tại trong settings_versions."""
    _, ver = _get_cached_state()
    return ver


def get_scoring_weights() -> Dict[str, float]:
    """Trả bộ trọng số chấm điểm NCC theo tỉ lệ 0..1 từ cấu hình."""
    snap = get_settings_snapshot()
    return {
        "price": float(snap["scoring.weight_price"]) / 100.0,
        "lead_time": float(snap["scoring.weight_lead"]) / 100.0,
        "reliability": float(snap["scoring.weight_reliability"]) / 100.0,
    }


def get_settings_hash(snapshot: Optional[Dict[str, Any]] = None) -> str:
    """Băm SHA-256 ổn định của ảnh chụp cấu hình (S5)."""
    snap = get_settings_snapshot() if snapshot is None else snapshot
    canonical = {k: snap.get(k, DEFAULT_SETTINGS[k]) for k in sorted(DEFAULT_SETTINGS.keys())}
    blob = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _values_equal(a: Any, b: Any, value_type: str) -> bool:
    if value_type == "float":
        try:
            return abs(float(a) - float(b)) <= 1e-9
        except (TypeError, ValueError):
            return False
    if value_type == "enum_list":
        if not isinstance(a, list) or not isinstance(b, list):
            return False
        return list(a) == list(b)
    return a == b


def is_default_settings(snapshot: Optional[Dict[str, Any]] = None) -> Tuple[bool, List[Dict[str, Any]]]:
    """Kiểm tra cấu hình hiện tại có khớp hoàn toàn giá trị mặc định hay không."""
    snap = get_settings_snapshot() if snapshot is None else snapshot
    diffs: List[Dict[str, Any]] = []
    for spec in SETTINGS_SPEC:
        k = spec["key"]
        cur = snap.get(k, spec["default_value"])
        dval = spec["default_value"]
        if not _values_equal(cur, dval, spec["value_type"]):
            diffs.append({"key": k, "current": cur, "default": dval})
    return len(diffs) == 0, diffs


def assert_default_settings_or_exit(allow_nondefault: bool = False) -> Dict[str, Any]:
    """
    S5: Khóa cấu hình mặc định cho mọi bộ đo (bench_agent, eval_contract_qa, eval_contract_check, compare_baselines).
    Trả metadata {settings_version, settings_hash, is_default, nondefault_keys} để ghi vào đầu file bằng chứng.
    """
    invalidate_settings_cache()
    snap = get_settings_snapshot()
    ver = get_current_settings_version()
    shash = get_settings_hash(snap)
    is_def, diffs = is_default_settings(snap)
    if not is_def and not allow_nondefault:
        diff_txt = "; ".join(f"{d['key']}={d['current']!r} (mặc định {d['default']!r})" for d in diffs)
        msg = (
            f"Từ chối chạy bộ đo vì cấu hình hệ thống (phiên bản {ver}) khác mặc định: {diff_txt}. "
            "Hãy khôi phục mặc định hoặc truyền --allow-nondefault-settings để bỏ qua khóa này."
        )
        print(f"[settings-lock] {msg}", file=sys.stderr, flush=True)
        raise SystemExit(2)
    return {
        "settings_version": ver,
        "settings_hash": shash,
        "is_default": is_def,
        "nondefault_keys": [d["key"] for d in diffs],
    }


def _normalize_value_for_spec(spec: Dict[str, Any], raw_val: Any, valid_stores: Optional[Set[str]]) -> Tuple[Any, Optional[str]]:
    vtype = spec["value_type"]
    cons = spec.get("constraints") or {}
    label = spec["label_vi"]

    if vtype == "int":
        if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
            return raw_val, f"{label}: phải là số nguyên."
        if isinstance(raw_val, float) and not raw_val.is_integer():
            return raw_val, f"{label}: phải là số nguyên."
        ival = int(raw_val)
        if "options" in cons and ival not in cons["options"]:
            opts_txt = ", ".join(str(x) for x in cons["options"])
            return raw_val, f"{label}: chỉ chấp nhận một trong các giá trị ({opts_txt})."
        if "min" in cons and ival < int(cons["min"]):
            return raw_val, f"{label}: tối thiểu là {cons['min']}."
        if "max" in cons and ival > int(cons["max"]):
            return raw_val, f"{label}: tối đa là {cons['max']}."
        return ival, None

    if vtype == "float":
        if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
            return raw_val, f"{label}: phải là số thập phân."
        fval = round(float(raw_val), 4)
        min_v = cons.get("min")
        max_v = cons.get("max")
        step_v = cons.get("step")
        if min_v is not None and fval < float(min_v) - 1e-9:
            return raw_val, f"{label}: tối thiểu là {min_v}."
        if max_v is not None and fval > float(max_v) + 1e-9:
            return raw_val, f"{label}: tối đa là {max_v}."
        if step_v is not None:
            ratio = round((fval - float(min_v or 0.0)) / float(step_v))
            expected = float(min_v or 0.0) + ratio * float(step_v)
            if abs(fval - expected) > 1e-6:
                return raw_val, f"{label}: phải theo bước {step_v}."
        return round(fval, 1), None

    if vtype == "bool":
        if not isinstance(raw_val, bool):
            return raw_val, f"{label}: phải là giá trị đúng/sai (boolean)."
        return raw_val, None

    if vtype == "enum":
        if not isinstance(raw_val, str) or raw_val not in (cons.get("options") or []):
            opts_txt = ", ".join(cons.get("options") or [])
            return raw_val, f"{label}: chỉ chấp nhận một trong các giá trị ({opts_txt})."
        return raw_val, None

    if vtype == "string_or_null":
        if raw_val is None or (isinstance(raw_val, str) and not raw_val.strip()):
            return None, None
        if not isinstance(raw_val, str):
            return raw_val, f"{label}: phải là mã cửa hàng hoặc để trống."
        code = raw_val.strip()
        if valid_stores is not None and code not in valid_stores:
            return raw_val, f"{label}: cửa hàng '{code}' không tồn tại trong hệ thống."
        return code, None

    if vtype == "enum_list":
        if not isinstance(raw_val, list):
            return raw_val, f"{label}: phải là danh sách giá trị."
        allowed = list(cons.get("options") or [])
        cleaned: List[str] = []
        for item in raw_val:
            if not isinstance(item, str) or item not in allowed:
                opts_txt = ", ".join(allowed)
                return raw_val, f"{label}: chứa giá trị không hợp lệ (chỉ chấp nhận: {opts_txt})."
            if item not in cleaned:
                cleaned.append(item)
        if len(cleaned) < int(cons.get("min_items", 1)):
            return raw_val, f"{label}: phải chọn ít nhất {cons.get('min_items', 1)} trạng thái."
        # Giữ thứ tự chuẩn theo allowed
        ordered = [x for x in allowed if x in cleaned]
        return ordered, None

    return raw_val, f"Không hỗ trợ kiểu dữ liệu {vtype}."


def validate_settings_changes(
    changes: Dict[str, Any],
    current_values: Optional[Dict[str, Any]] = None,
    valid_stores: Optional[Set[str]] = None,
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """
    Xác thực tập thay đổi cấu hình (kể cả ràng buộc liên thông số).
    Trả về (normalized_changes, errors_by_key).
    """
    if current_values is None:
        current_values = get_settings_snapshot()
    if valid_stores is None and "display.dashboard_default_store" in changes:
        store_rows = execute_sql("SELECT code FROM locations", {})
        valid_stores = {str(r["code"]) for r in store_rows}

    normalized: Dict[str, Any] = {}
    errors: Dict[str, str] = {}

    for key, raw_val in changes.items():
        spec = SPEC_BY_KEY.get(key)
        if spec is None:
            errors[key] = f"Thông số '{key}' không được phép cấu hình hoặc không tồn tại."
            continue
        norm_val, err = _normalize_value_for_spec(spec, raw_val, valid_stores)
        if err:
            errors[key] = err
        else:
            normalized[key] = norm_val

    candidate = {**current_values, **normalized}

    # Ràng buộc liên thông số 1: alerts.excess_high_days > alerts.excess_medium_days
    if "alerts.excess_medium_days" not in errors and "alerts.excess_high_days" not in errors:
        med_v = int(candidate["alerts.excess_medium_days"])
        high_v = int(candidate["alerts.excess_high_days"])
        if high_v <= med_v:
            msg = f"Ngưỡng dư hàng Cao ({high_v} ngày) phải lớn hơn ngưỡng dư hàng Trung bình ({med_v} ngày)."
            errors["alerts.excess_high_days"] = msg

    # Ràng buộc liên thông số 1b: alerts.medium_rop_multiplier < alerts.warning_rop_multiplier
    if "alerts.medium_rop_multiplier" not in errors and "alerts.warning_rop_multiplier" not in errors:
        med_rop = float(candidate["alerts.medium_rop_multiplier"])
        warn_rop = float(candidate["alerts.warning_rop_multiplier"])
        if med_rop >= warn_rop - 1e-9:
            msg = f"Hệ số cảnh báo trung bình ({med_rop}) phải nhỏ hơn hệ số cảnh báo thấp ({warn_rop})."
            errors["alerts.medium_rop_multiplier"] = msg

    # Ràng buộc liên thông số 2: tổng 3 trọng số chấm điểm NCC = 100
    if not any(k in errors for k in SCORING_WEIGHT_KEYS):
        w_sum = sum(int(candidate[k]) for k in SCORING_WEIGHT_KEYS)
        if w_sum != 100:
            msg = f"Tổng 3 trọng số chấm điểm NCC phải bằng 100% (hiện tại: {w_sum}%)."
            for wk in SCORING_WEIGHT_KEYS:
                if wk in changes or not any(k in changes for k in SCORING_WEIGHT_KEYS):
                    errors[wk] = msg

    return normalized, errors


def validate_reason_length(reason: Optional[str], min_chars: Optional[int] = None) -> Tuple[str, Optional[str]]:
    req_min = int(get_setting("approval.min_reason_chars") if min_chars is None else min_chars)
    clean = (reason or "").strip()
    if len(clean) < req_min:
        return clean, f"Lý do bắt buộc phải có ít nhất {req_min} ký tự (hiện có {len(clean)} ký tự)."
    return clean, None


def get_all_settings_metadata() -> Dict[str, Any]:
    """Trả payload đầy đủ cho GET /api/settings kèm thông tin hệ thống chỉ xem và danh sách cửa hàng."""
    rows = execute_sql(
        """SELECT s.key, s.value, s.value_type, s.group_key, s.label_vi, s.description_vi,
                  s.constraints, s.default_value, s.affects_alerts, s.updated_by, s.updated_at,
                  u.email AS updated_by_email, u.full_name AS updated_by_name
           FROM system_settings s
           LEFT JOIN users u ON u.id = s.updated_by""",
        {},
    )
    by_key = {str(r["key"]): r for r in rows}
    ver = get_current_settings_version()

    items: List[Dict[str, Any]] = []
    for spec in SETTINGS_SPEC:
        k = spec["key"]
        row = by_key.get(k)
        val = _decode_json_val(row["value"]) if row else spec["default_value"]
        dval = _decode_json_val(row["default_value"]) if row else spec["default_value"]
        cons = _decode_json_val(row["constraints"]) if row else spec["constraints"]
        items.append(
            {
                "key": k,
                "value": val,
                "default_value": dval,
                "value_type": spec["value_type"],
                "group_key": spec["group_key"],
                "group_label_vi": GROUP_LABELS_VI.get(spec["group_key"], spec["group_key"]),
                "label_vi": row["label_vi"] if row else spec["label_vi"],
                "description_vi": row["description_vi"] if row else spec["description_vi"],
                "constraints": cons,
                "affects_alerts": bool(row["affects_alerts"]) if row else bool(spec["affects_alerts"]),
                "is_default": _values_equal(val, dval, spec["value_type"]),
                "updated_by": int(row["updated_by"]) if row and row.get("updated_by") is not None else None,
                "updated_by_email": row.get("updated_by_email") if row else None,
                "updated_by_name": row.get("updated_by_name") if row else None,
                "updated_at": (
                    row["updated_at"].isoformat()
                    if row and hasattr(row.get("updated_at"), "isoformat")
                    else (row.get("updated_at") if row else None)
                ),
            }
        )

    stores = execute_sql("SELECT code, name FROM locations ORDER BY code ASC", {})
    from backend.core.business_date import get_active_forecast_run, get_business_context

    biz = get_business_context()
    active_run = get_active_forecast_run()
    system_info = {
        "business_date": biz.get("business_date"),
        "business_date_mode": biz.get("mode"),
        "active_forecast_run": (
            {
                "id": int(active_run["id"]),
                "model_name": active_run.get("model_name"),
                "model_version": active_run.get("model_version"),
                "trained_until": str(active_run.get("trained_until"))[:10] if active_run.get("trained_until") else None,
            }
            if active_run
            else None
        ),
        "llm_model": config.LLM_MODEL,
        "embed_model": config.EMBED_MODEL,
        "current_settings_version": ver,
    }

    return {
        "current_version": ver,
        "groups": [{"key": gk, "label_vi": GROUP_LABELS_VI[gk]} for gk in GROUP_ORDER],
        "items": items,
        "stores": [{"code": str(s["code"]), "name": str(s["name"])} for s in stores],
        "system_info": system_info,
    }


def _count_open_alerts_by_bucket(rows: List[Dict[str, Any]]) -> Dict[str, int]:
    counts = {
        "HIGH": 0,
        "MEDIUM": 0,
        "LOW": 0,
        "SHORTAGE_HIGH": 0,
        "SHORTAGE_MEDIUM": 0,
        "SHORTAGE_LOW": 0,
        "EXCESS_HIGH": 0,
        "EXCESS_MEDIUM": 0,
        "TOTAL": 0,
    }
    for r in rows:
        sev = str(r.get("severity") or r.get("risk_level") or "").upper()
        atype = str(r.get("alert_type") or r.get("risk_type") or "SHORTAGE").upper()
        if sev not in ("HIGH", "MEDIUM", "LOW"):
            continue
        counts[sev] += 1
        counts["TOTAL"] += 1
        bucket = f"{atype}_{sev}"
        if bucket in counts:
            counts[bucket] += 1
    return counts


def _compute_simulated_alerts(overrides: Optional[Dict[str, Any]] = None) -> Dict[Tuple[int, int], Dict[str, Any]]:
    """Chạy thử quét rủi ro cho mọi chuỗi có tồn kho (không ghi DB) với cấu hình hiện tại hoặc tạm."""
    from backend.agent.tools.stock_risk import get_stock_risk
    from backend.core.lead_time import preload_scan_cache

    scan_cache = preload_scan_cache()
    pair_order = scan_cache["pair_order"]
    scan_ctx = {"business_date": scan_cache["business_date"], "_scan_cache": scan_cache}

    def _run() -> Dict[Tuple[int, int], Dict[str, Any]]:
        out: Dict[Tuple[int, int], Dict[str, Any]] = {}
        for pid, lid in pair_order:
            try:
                risk = get_stock_risk(pid, lid, context=scan_ctx)
            except Exception:
                continue
            if isinstance(risk, dict) and "error" in risk:
                continue
            r_level = str(risk.get("risk_level") or "NONE").upper()
            if r_level == "NONE":
                continue
            r_type = str(risk.get("risk_type") or "SHORTAGE").upper()
            if r_type not in ("SHORTAGE", "EXCESS"):
                r_type = "SHORTAGE"
            rec_opt = risk.get("recommended_option")
            out[(pid, lid)] = {
                "product_id": pid,
                "location_id": lid,
                "sku_code": str(risk.get("sku_code") or ""),
                "store_code": str(risk.get("store_code") or ""),
                "alert_type": r_type,
                "severity": r_level,
                "recommended_qty": 0 if r_type == "EXCESS" else int(risk.get("recommended_qty") or 0),
                "recommended_supplier": (rec_opt or {}).get("supplier_name") if isinstance(rec_opt, dict) else None,
            }
        return out

    if overrides:
        with override_settings(overrides):
            return _run()
    return _run()


def preview_settings_impact(changes: Dict[str, Any]) -> Dict[str, Any]:
    """
    S4 (POST /api/settings/preview): Chạy thử quét cảnh báo với cấu hình tạm, KHÔNG ghi gì vào DB.
    So sánh tập cảnh báo đang mở hiện tại (before) với tập cảnh báo tính lại (after).
    """
    cur_rows = execute_sql(
        """SELECT sa.product_id, sa.location_id, p.sku_code, l.code AS store_code,
                  sa.alert_type, sa.severity, sa.details
           FROM stock_alerts sa
           JOIN products p ON p.id = sa.product_id
           JOIN locations l ON l.id = sa.location_id
           WHERE sa.status = 'OPEN'""",
        {},
    )
    before_map: Dict[Tuple[int, int], Dict[str, Any]] = {}
    for r in cur_rows:
        det = _decode_json_val(r.get("details")) or {}
        rec_opt = det.get("recommended_option") if isinstance(det, dict) else None
        before_map[(int(r["product_id"]), int(r["location_id"]))] = {
            "product_id": int(r["product_id"]),
            "location_id": int(r["location_id"]),
            "sku_code": str(r["sku_code"]),
            "store_code": str(r["store_code"]),
            "alert_type": str(r["alert_type"]).upper(),
            "severity": str(r["severity"]).upper(),
            "recommended_qty": int(det.get("recommended_qty") or 0) if isinstance(det, dict) else 0,
            "recommended_supplier": (rec_opt or {}).get("supplier_name") if isinstance(rec_opt, dict) else None,
        }

    after_map = _compute_simulated_alerts(overrides=changes)
    before_counts = _count_open_alerts_by_bucket(list(before_map.values()))
    after_counts = _count_open_alerts_by_bucket(list(after_map.values()))

    sku_changes: List[Dict[str, Any]] = []
    all_keys = sorted(set(before_map.keys()) | set(after_map.keys()))
    for k in all_keys:
        b = before_map.get(k)
        a = after_map.get(k)
        if b is None and a is not None:
            sku_changes.append(
                {
                    "change_type": "ADDED",
                    "sku_code": a["sku_code"],
                    "store_code": a["store_code"],
                    "before_type": None,
                    "before_severity": None,
                    "after_type": a["alert_type"],
                    "after_severity": a["severity"],
                    "before_supplier": None,
                    "after_supplier": a["recommended_supplier"],
                }
            )
        elif b is not None and a is None:
            sku_changes.append(
                {
                    "change_type": "REMOVED",
                    "sku_code": b["sku_code"],
                    "store_code": b["store_code"],
                    "before_type": b["alert_type"],
                    "before_severity": b["severity"],
                    "after_type": None,
                    "after_severity": None,
                    "before_supplier": b["recommended_supplier"],
                    "after_supplier": None,
                }
            )
        elif b is not None and a is not None:
            if (
                b["severity"] != a["severity"]
                or b["alert_type"] != a["alert_type"]
                or b["recommended_supplier"] != a["recommended_supplier"]
            ):
                sku_changes.append(
                    {
                        "change_type": "CHANGED",
                        "sku_code": a["sku_code"],
                        "store_code": a["store_code"],
                        "before_type": b["alert_type"],
                        "before_severity": b["severity"],
                        "after_type": a["alert_type"],
                        "after_severity": a["severity"],
                        "before_supplier": b["recommended_supplier"],
                        "after_supplier": a["recommended_supplier"],
                    }
                )

    sku_changes.sort(key=lambda x: (x["store_code"], x["sku_code"]))
    return {
        "before": before_counts,
        "after": after_counts,
        "changed_count": len(sku_changes),
        "changes": sku_changes,
    }


def _open_alert_counts_db() -> Dict[str, int]:
    rows = execute_sql("SELECT alert_type, severity FROM stock_alerts WHERE status = 'OPEN'", {})
    return _count_open_alerts_by_bucket(rows)


def apply_settings_update(
    *,
    normalized_changes: Dict[str, Any],
    reason: str,
    actor_id: Optional[int],
    rescan: bool = False,
    audit_action: str = "SETTINGS_UPDATE",
) -> Dict[str, Any]:
    """Lưu thay đổi cấu hình thành phiên bản mới, xóa cache, ghi audit_logs và tùy chọn quét lại cảnh báo."""
    current = get_settings_snapshot()
    diff_list: List[Dict[str, Any]] = []
    before_map: Dict[str, Any] = {}
    after_map: Dict[str, Any] = {}

    for k, new_v in normalized_changes.items():
        spec = SPEC_BY_KEY[k]
        old_v = current.get(k, spec["default_value"])
        if not _values_equal(old_v, new_v, spec["value_type"]):
            diff_list.append({"key": k, "old": old_v, "new": new_v})
            before_map[k] = old_v
            after_map[k] = new_v

    if not diff_list:
        cur_ver = get_current_settings_version()
        return {
            "version": cur_ver,
            "changes": [],
            "reason": reason,
            "rescan_result": None,
            "no_changes": True,
        }

    alerts_before = _open_alert_counts_db() if rescan else None
    old_version = get_current_settings_version()
    any_affects_alerts = any(bool(SPEC_BY_KEY[ch["key"]]["affects_alerts"]) for ch in diff_list)

    with get_db() as session:
        for ch in diff_list:
            spec = SPEC_BY_KEY[ch["key"]]
            session.execute(
                text(
                    """INSERT INTO system_settings (
                           key, value, value_type, group_key, label_vi, description_vi,
                           constraints, default_value, affects_alerts, updated_by, updated_at
                       ) VALUES (
                           %(key)s, %(val)s::jsonb, %(vtype)s, %(gkey)s, %(label)s, %(desc)s,
                           %(cons)s::jsonb, %(dval)s::jsonb, %(aff)s, %(uid)s, now()
                       )
                       ON CONFLICT (key) DO UPDATE SET
                           value = EXCLUDED.value,
                           updated_by = EXCLUDED.updated_by,
                           updated_at = now()"""
                ),
                {
                    "key": ch["key"],
                    "val": json.dumps(ch["new"], ensure_ascii=False),
                    "vtype": spec["value_type"],
                    "gkey": spec["group_key"],
                    "label": spec["label_vi"],
                    "desc": spec["description_vi"],
                    "cons": json.dumps(spec["constraints"], ensure_ascii=False),
                    "dval": json.dumps(spec["default_value"], ensure_ascii=False),
                    "aff": bool(spec["affects_alerts"]),
                    "uid": actor_id,
                },
            )
        ver_row = session.execute(
            text(
                """INSERT INTO settings_versions (changes, changed_by, reason, rescan_result)
                   VALUES (%(changes)s::jsonb, %(uid)s, %(reason)s, NULL)
                   RETURNING version, created_at"""
            ),
            {
                "changes": json.dumps(diff_list, ensure_ascii=False),
                "uid": actor_id,
                "reason": reason,
            },
        ).cursor.fetchone()
        new_version = int(ver_row["version"])
        created_at = ver_row["created_at"]

        # Nếu thay đổi KHÔNG ảnh hưởng cảnh báo và cảnh báo đang ở phiên bản hiện hành, giữ khớp phiên bản để không báo cũ nhầm
        if not any_affects_alerts and not rescan:
            session.execute(
                text(
                    """UPDATE stock_alerts
                       SET settings_version = %(new_v)s
                       WHERE status = 'OPEN' AND settings_version = %(old_v)s"""
                ),
                {"new_v": new_version, "old_v": old_version},
            )

        session.execute(
            text(
                """INSERT INTO audit_logs
                     (actor_type, actor_id, action, entity, entity_id, before_data, after_data)
                   VALUES ('USER', %(uid)s, %(action)s, 'system_settings', %(ver)s, %(before)s::jsonb, %(after)s::jsonb)"""
            ),
            {
                "uid": actor_id,
                "action": audit_action,
                "ver": new_version,
                "before": json.dumps(before_map, ensure_ascii=False),
                "after": json.dumps(
                    {"version": new_version, "reason": reason, "values": after_map, "rescan": bool(rescan)},
                    ensure_ascii=False,
                ),
            },
        )

    invalidate_settings_cache()

    rescan_result: Optional[Dict[str, Any]] = None
    if rescan:
        from backend.routers.alerts import run_alert_scan_internal

        scan_out = run_alert_scan_internal(settings_version=new_version)
        alerts_after = _open_alert_counts_db()
        rescan_result = {
            "before": alerts_before,
            "after": alerts_after,
            "scanned": scan_out["scanned"],
            "new_alerts": scan_out["new_alerts"],
            "updated_alerts": scan_out["updated_alerts"],
            "settings_version": new_version,
        }
        with get_db() as session:
            session.execute(
                text(
                    "UPDATE settings_versions SET rescan_result = %(rr)s::jsonb WHERE version = %(ver)s"
                ),
                {"rr": json.dumps(rescan_result, ensure_ascii=False), "ver": new_version},
            )
            session.execute(
                text(
                    """INSERT INTO audit_logs
                         (actor_type, actor_id, action, entity, entity_id, before_data, after_data)
                       VALUES ('USER', %(uid)s, 'ALERTS_RESCAN', 'stock_alerts', %(ver)s, %(before)s::jsonb, %(after)s::jsonb)"""
                ),
                {
                    "uid": actor_id,
                    "ver": new_version,
                    "before": json.dumps(alerts_before, ensure_ascii=False),
                    "after": json.dumps(
                        {"settings_version": new_version, "alerts_after": alerts_after, "trigger": audit_action},
                        ensure_ascii=False,
                    ),
                },
            )

    return {
        "version": new_version,
        "changes": diff_list,
        "reason": reason,
        "created_at": created_at.isoformat() if hasattr(created_at, "isoformat") else created_at,
        "rescan_result": rescan_result,
        "no_changes": False,
    }


def get_settings_history(limit: int = 50) -> List[Dict[str, Any]]:
    rows = execute_sql(
        """SELECT sv.version, sv.changes, sv.changed_by, sv.reason, sv.created_at, sv.rescan_result,
                  u.email AS changed_by_email, u.full_name AS changed_by_name
           FROM settings_versions sv
           LEFT JOIN users u ON u.id = sv.changed_by
           ORDER BY sv.version DESC
           LIMIT %(lim)s""",
        {"lim": int(limit)},
    )
    out: List[Dict[str, Any]] = []
    for r in rows:
        out.append(
            {
                "version": int(r["version"]),
                "changes": _decode_json_val(r.get("changes")) or [],
                "changed_by": int(r["changed_by"]) if r.get("changed_by") is not None else None,
                "changed_by_email": r.get("changed_by_email"),
                "changed_by_name": r.get("changed_by_name"),
                "reason": r.get("reason"),
                "created_at": r["created_at"].isoformat() if hasattr(r.get("created_at"), "isoformat") else r.get("created_at"),
                "rescan_result": _decode_json_val(r.get("rescan_result")),
            }
        )
    return out
