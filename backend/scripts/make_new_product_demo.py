"""
SPM1 S8: Sinh bộ dữ liệu demo sản phẩm mới (seed cố định) vào data/new_product_demo/.
Mỗi kịch bản A, B, C, D gồm đủ 6 file CSV đúng định dạng trang Nạp dữ liệu;
kịch bản E gồm file A01_hop_le_23-29_05_2016.csv (30 chuỗi lõi M5, 23–29/05/2016).
"""
from __future__ import annotations

import csv
import datetime as dt
import math
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
OUT_DIR = ROOT_DIR / "data" / "new_product_demo"
M5_CSV = ROOT_DIR / "output" / "sales_clean_long.csv"

SEED = 20261208

FOODS_SUPPLIERS = [
    ("SUP_FOOD_FAST", "NCC giao nhanh (FOODS)", 3, 10, "FOODS", 30),
    ("SUP_FOOD_BAL", "NCC cân bằng (FOODS)", 7, 50, "FOODS", 30),
    ("SUP_FOOD_CHEAP", "NCC giao chậm (FOODS)", 14, 100, "FOODS", 15),
]

HOBBIES_SUPPLIERS = [
    ("SUP_HOBB_FAST", "NCC giao nhanh (HOBBIES)", 3, 10, "HOBBIES", 30),
    ("SUP_HOBB_BAL", "NCC cân bằng (HOBBIES)", 7, 50, "HOBBIES", 30),
    ("SUP_HOBB_CHEAP", "NCC giá rẻ (HOBBIES)", 14, 100, "HOBBIES", 30),
]


def _write_csv(path: Path, headers: List[str], rows: List[List[Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(headers)
        w.writerows(rows)


def _gen_weekly_sales(
    sku: str,
    store: str,
    end_date: dt.date,
    n_days: int,
    base_mean: float,
    price: float,
    rng: np.random.Generator,
) -> List[List[Any]]:
    # Chu kỳ tuần: cuối tuần (T6–CN) cao hơn đầu tuần
    dow_mult = [0.85, 0.85, 0.90, 0.95, 1.10, 1.25, 1.15]
    start_date = end_date - dt.timedelta(days=n_days - 1)
    rows: List[List[Any]] = []
    for i in range(n_days):
        d = start_date + dt.timedelta(days=i)
        lam = max(0.5, base_mean * dow_mult[d.weekday()])
        qty = int(rng.poisson(lam))
        rows.append([sku, store, d.isoformat(), qty, f"{price:.2f}"])
    return rows


def _write_scenario_bundle(
    folder: Path,
    *,
    products: List[List[Any]],
    locations: List[List[Any]],
    suppliers: List[tuple],
    quotes: List[List[Any]],
    inventory: List[List[Any]],
    sales: List[List[Any]],
) -> None:
    _write_csv(folder / "01_products.csv", ["sku_code", "name", "category", "unit"], products)
    _write_csv(folder / "02_locations.csv", ["code", "name", "region"], locations)
    _write_csv(
        folder / "03_suppliers.csv",
        ["supplier_code", "name", "lead_time_days", "moq", "category", "payment_terms_days"],
        [list(s) for s in suppliers],
    )
    _write_csv(
        folder / "04_quotes.csv",
        [
            "supplier_code",
            "item_id",
            "store_id",
            "unit_cost",
            "month",
            "lead_time_days",
            "moq",
            "tier1_min_qty",
            "tier1_discount",
            "tier2_min_qty",
            "tier2_discount",
        ],
        quotes,
    )
    _write_csv(folder / "05_inventory.csv", ["item_id", "store_id", "on_hand", "on_order"], inventory)
    _write_csv(folder / "06_sales.csv", ["item_id", "store_id", "date", "qty_sold", "sell_price"], sales)


def _generate_scenario_e_sales(out_path: Path, rng: np.random.Generator) -> int:
    """Sinh A01_hop_le_23-29_05_2016.csv cho 30 chuỗi lõi M5 trong 7 ngày 2016-05-23..2016-05-29."""
    df = pd.read_csv(M5_CSV, usecols=["item_id", "store_id", "date", "sales", "sell_price"])
    df["date"] = pd.to_datetime(df["date"])
    recent = df[df["date"] > pd.Timestamp("2016-04-24")].sort_values("date")
    series_stats = (
        recent.groupby(["item_id", "store_id"], as_index=False)
        .agg(mean_sales=("sales", "mean"), last_price=("sell_price", "last"))
        .sort_values(["item_id", "store_id"])
    )
    rows: List[List[Any]] = []
    start_d = dt.date(2016, 5, 23)
    for _, s in series_stats.iterrows():
        lam = max(0.3, float(s["mean_sales"]))
        price = float(s["last_price"]) if pd.notna(s["last_price"]) and float(s["last_price"]) > 0 else 2.50
        for offset in range(7):
            d = start_d + dt.timedelta(days=offset)
            qty = int(rng.poisson(lam))
            rows.append([str(s["item_id"]), str(s["store_id"]), d.isoformat(), qty, f"{price:.2f}"])
    _write_csv(out_path, ["item_id", "store_id", "date", "qty_sold", "sell_price"], rows)
    return len(rows)


def generate_all(out_dir: Path = OUT_DIR) -> Dict[str, Any]:
    rng = np.random.default_rng(SEED)

    # Kịch bản A: SKU mới, cửa hàng cũ (CA_1), 120 ngày đến 22/05/2016, tồn thiếu hàng (on_hand=3)
    sales_a = _gen_weekly_sales("FOODS_3_901", "CA_1", dt.date(2016, 5, 22), 120, 4.0, 2.80, rng)
    quotes_a = [
        ["SUP_FOOD_FAST", "FOODS_3_901", "CA_1", "2.15", "2016-05", 3, 10, 100, "0.03", 300, "0.06"],
        ["SUP_FOOD_BAL", "FOODS_3_901", "CA_1", "1.85", "2016-05", 7, 50, 100, "0.03", 300, "0.05"],
        ["SUP_FOOD_CHEAP", "FOODS_3_901", "CA_1", "1.65", "2016-05", 14, 100, 200, "0.04", 500, "0.07"],
    ]
    _write_scenario_bundle(
        out_dir / "scenario_A",
        products=[["FOODS_3_901", "Sản phẩm thử nghiệm A", "FOODS", "pcs"]],
        locations=[["CA_1", "California Store 1", "CA"]],
        suppliers=FOODS_SUPPLIERS,
        quotes=quotes_a,
        inventory=[["FOODS_3_901", "CA_1", 3, 0]],
        sales=sales_a,
    )

    # Kịch bản B: SKU mới, cửa hàng mới (HCM_1), 35 ngày đến 22/05/2016, tồn đủ dùng ~30 ngày (An toàn)
    sales_b = _gen_weekly_sales("HOBBIES_2_901", "HCM_1", dt.date(2016, 5, 22), 35, 3.0, 4.50, rng)
    mean_last7_b = sum(int(r[3]) for r in sales_b[-7:]) / 7.0
    on_hand_b = max(60, int(round(mean_last7_b * 30)))
    quotes_b = [
        ["SUP_HOBB_FAST", "HOBBIES_2_901", "HCM_1", "3.40", "2016-05", 3, 10, 100, "0.03", 300, "0.06"],
        ["SUP_HOBB_BAL", "HOBBIES_2_901", "HCM_1", "3.00", "2016-05", 7, 50, 100, "0.03", 300, "0.05"],
        ["SUP_HOBB_CHEAP", "HOBBIES_2_901", "HCM_1", "2.70", "2016-05", 14, 100, 200, "0.04", 500, "0.07"],
    ]
    _write_scenario_bundle(
        out_dir / "scenario_B",
        products=[["HOBBIES_2_901", "Sản phẩm thử nghiệm B", "HOBBIES", "pcs"]],
        locations=[["HCM_1", "Cửa hàng TP.HCM 1", "VN"]],
        suppliers=HOBBIES_SUPPLIERS,
        quotes=quotes_b,
        inventory=[["HOBBIES_2_901", "HCM_1", on_hand_b, 0]],
        sales=sales_b,
    )

    # Kịch bản C: Giống A nhưng ngày bán năm 2026 (kết thúc 2026-11-30) -> bị chốt chặn S3.1 từ chối 422
    sales_c = _gen_weekly_sales("FOODS_3_901", "CA_1", dt.date(2026, 11, 30), 120, 4.0, 2.80, rng)
    _write_scenario_bundle(
        out_dir / "scenario_C",
        products=[["FOODS_3_901", "Sản phẩm thử nghiệm A", "FOODS", "pcs"]],
        locations=[["CA_1", "California Store 1", "CA"]],
        suppliers=FOODS_SUPPLIERS,
        quotes=quotes_a,
        inventory=[["FOODS_3_901", "CA_1", 3, 0]],
        sales=sales_c,
    )

    # Kịch bản D: Chuỗi trễ — FOODS_3_902, 100 ngày bán đến 15/05/2016 (lag_days = 7)
    sales_d = _gen_weekly_sales("FOODS_3_902", "CA_1", dt.date(2016, 5, 15), 100, 3.5, 2.60, rng)
    quotes_d = [
        ["SUP_FOOD_FAST", "FOODS_3_902", "CA_1", "2.10", "2016-05", 3, 10, 100, "0.03", 300, "0.06"],
        ["SUP_FOOD_BAL", "FOODS_3_902", "CA_1", "1.80", "2016-05", 7, 50, 100, "0.03", 300, "0.05"],
        ["SUP_FOOD_CHEAP", "FOODS_3_902", "CA_1", "1.60", "2016-05", 14, 100, 200, "0.04", 500, "0.07"],
    ]
    _write_scenario_bundle(
        out_dir / "scenario_D",
        products=[["FOODS_3_902", "Sản phẩm thử nghiệm D (trễ)", "FOODS", "pcs"]],
        locations=[["CA_1", "California Store 1", "CA"]],
        suppliers=FOODS_SUPPLIERS,
        quotes=quotes_d,
        inventory=[["FOODS_3_902", "CA_1", 40, 0]],
        sales=sales_d,
    )

    # Kịch bản E: 30 chuỗi M5, 23–29/05/2016
    e_path = out_dir / "scenario_E" / "A01_hop_le_23-29_05_2016.csv"
    e_rows = _generate_scenario_e_sales(e_path, rng)

    return {
        "out_dir": str(out_dir),
        "scenario_A_sales": len(sales_a),
        "scenario_B_sales": len(sales_b),
        "scenario_B_on_hand": on_hand_b,
        "scenario_B_mean_last7": round(mean_last7_b, 2),
        "scenario_C_sales": len(sales_c),
        "scenario_D_sales": len(sales_d),
        "scenario_E_sales": e_rows,
        "scenario_E_file": str(e_path),
    }


if __name__ == "__main__":
    summary = generate_all()
    for k, v in summary.items():
        print(f"{k}: {v}")
