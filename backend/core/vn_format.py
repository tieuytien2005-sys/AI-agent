import datetime as dt
from typing import Optional, Union


def format_vn_number(value: Optional[Union[int, float]], decimals: int = 1) -> Optional[str]:
    """Hàm dùng chung định dạng số kiểu Việt Nam (vi-VN): dấu chấm hàng nghìn, dấu phẩy thập phân."""
    if value is None:
        return None
    val = float(value)
    if decimals <= 0:
        return f"{round(val):,}".replace(",", ".")
    return f"{val:,.{decimals}f}".replace(",", "_").replace(".", ",").replace("_", ".")


def fmt_number(x: Union[int, float], digits: int = 2) -> str:
    """Định dạng số theo chuẩn Việt Nam (wrapper tương thích ngược cho format_vn_number)."""
    return format_vn_number(x, digits) or "0"


def fmt_money(x: Union[int, float], currency: str = "USD") -> str:
    """Định dạng số tiền kèm mã tiền tệ, ví dụ: '123,88 USD'."""
    cur = str(currency or "USD").strip()
    return f"{fmt_number(x, 2)} {cur}"


def _to_date(d: Union[dt.date, dt.datetime, str]) -> dt.date:
    if isinstance(d, dt.datetime):
        return d.date()
    if isinstance(d, dt.date):
        return d
    return dt.date.fromisoformat(str(d)[:10])


def fmt_date(d: Union[dt.date, dt.datetime, str]) -> str:
    """Định dạng ngày dd/MM/yyyy, ví dụ: '08/06/2016'."""
    return _to_date(d).strftime("%d/%m/%Y")


def fmt_date_range(
    start: Union[dt.date, dt.datetime, str],
    end: Union[dt.date, dt.datetime, str],
) -> str:
    """Định dạng khoảng ngày ngắn gọn, ví dụ: '02/06–08/06/2016'."""
    s = _to_date(start)
    e = _to_date(end)
    if s.year == e.year:
        return f"{s.strftime('%d/%m')}–{e.strftime('%d/%m/%Y')}"
    return f"{s.strftime('%d/%m/%Y')}–{e.strftime('%d/%m/%Y')}"
