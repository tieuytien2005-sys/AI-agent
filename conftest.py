# Áp dụng DB test riêng cho cả backend/tests và ml/tests khi chạy pytest từ thư mục gốc
from backend.tests.conftest import (  # noqa: F401
    isolated_test_database,
    pytest_configure,
    pytest_unconfigure,
)
