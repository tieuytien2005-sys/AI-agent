"""Unit tests cho ml/eval/compare_baselines.py (Fix 14, B5)."""
import numpy as np
import pytest

from ml.eval.compare_baselines import compute_metrics, predict_ma28


def test_mape_excludes_zero_actuals():
    """Công thức MAPE loại đúng các điểm thực tế = 0 và đếm chính xác số điểm bị loại."""
    y_true = np.array([0.0, 10.0, 0.0, 20.0])
    y_pred = np.array([5.0, 12.0, 0.0, 15.0])
    m = compute_metrics(y_true, y_pred)
    # Chỉ tính trên (10, 12) -> 0.2 và (20, 15) -> 0.25 => TB = 0.225
    assert m["mape_excluded_zero"] == 2
    assert m["mape"] == pytest.approx(0.225, abs=1e-9)


def test_smape_zero_zero_is_zero():
    """sMAPE với cặp (0, 0) phải bằng 0, không bị NaN/chia cho 0."""
    y_true = np.array([0.0, 0.0, 0.0])
    y_pred = np.array([0.0, 0.0, 0.0])
    m = compute_metrics(y_true, y_pred)
    assert m["smape"] == 0.0
    assert m["mape_excluded_zero"] == 3
    assert np.isnan(m["mape"])

    # Kết hợp (0, 0) với (10, 10) -> vẫn bằng 0
    m2 = compute_metrics(np.array([0.0, 10.0]), np.array([0.0, 10.0]))
    assert m2["smape"] == 0.0


def test_ma28_constant_series_zero_error():
    """MA28 trên chuỗi hằng số cho sai số bằng 0 ở mọi chỉ số."""
    hist = np.full(60, 7.0)
    pred = predict_ma28(hist, horizon=28)
    actual = np.full(28, 7.0)
    m = compute_metrics(actual, pred)
    assert m["mae"] == 0.0
    assert m["rmse"] == 0.0
    assert m["wape"] == 0.0
    assert m["mape"] == 0.0
    assert m["smape"] == 0.0
    assert m["bias"] == 0.0
    assert m["mape_excluded_zero"] == 0
