import os
import shutil
import tempfile
import uuid
from pathlib import Path
from urllib.parse import urlparse

import psycopg
import pytest
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
TEST_DB_PREFIX = "procurement_test_"
TEMPLATE_DB = os.getenv("TEST_TEMPLATE_DB", "procurement_test_template")

_CREATED_TEST_DB: str | None = None
_ADMIN_DSN: str | None = None
_CREATED_MODEL_DIR: str | None = None


def _base_conn_params() -> dict:
    load_dotenv(ROOT_DIR / ".env")
    raw = os.getenv("DATABASE_URL")
    if raw:
        clean = raw.replace("postgresql+psycopg://", "postgresql://", 1)
        u = urlparse(clean)
        return {
            "user": u.username or os.getenv("POSTGRES_USER", "app"),
            "password": u.password or os.getenv("DB_PASSWORD", "postgreSQL123"),
            "host": u.hostname or os.getenv("DB_HOST", "localhost"),
            "port": u.port or int(os.getenv("DB_PORT", "5432")),
        }
    return {
        "user": os.getenv("POSTGRES_USER", "app"),
        "password": os.getenv("DB_PASSWORD", "postgreSQL123"),
        "host": os.getenv("DB_HOST", "localhost"),
        "port": int(os.getenv("DB_PORT", "5432")),
    }


def _extract_db_name(url: str) -> str:
    clean = url.replace("postgresql+psycopg://", "postgresql://", 1)
    return urlparse(clean).path.lstrip("/")


def _assert_test_db_safety() -> str:
    """Chốt an toàn: từ chối chạy test nếu DB không bắt đầu bằng procurement_test_."""
    import backend.core.config as config

    db_name = _extract_db_name(config.get_database_url())
    if not db_name.startswith(TEST_DB_PREFIX):
        pytest.exit(
            f"Từ chối chạy test trên DB không phải DB test (hiện tại: '{db_name}')",
            returncode=2,
        )
    return db_name


def _ensure_test_database() -> None:
    """Tạo DB test riêng từ template trước khi import module app/test (idempotent trong cùng process)."""
    global _CREATED_TEST_DB, _ADMIN_DSN
    if _CREATED_TEST_DB is not None:
        return

    # Nếu tiến trình cha (pytest) đã tạo DB test riêng, tiến trình con dùng lại DB đó và không drop
    inherited_db = os.environ.get("PYTEST_ACTIVE_TEST_DB", "")
    if inherited_db.startswith(TEST_DB_PREFIX):
        _assert_test_db_safety()
        return

    p = _base_conn_params()
    _ADMIN_DSN = f"postgresql://{p['user']}:{p['password']}@{p['host']}:{p['port']}/postgres"
    test_db = f"{TEST_DB_PREFIX}{uuid.uuid4().hex[:8]}"

    try:
        with psycopg.connect(_ADMIN_DSN, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f'CREATE DATABASE "{test_db}" TEMPLATE "{TEMPLATE_DB}"'
                )
    except psycopg.errors.InvalidCatalogName:
        pytest.exit(
            f"Không tìm thấy DB mẫu '{TEMPLATE_DB}'. Hãy chạy 'bash scripts/make_test_template.sh' trước khi chạy pytest.",
            returncode=2,
        )
    except Exception as exc:
        pytest.exit(
            f"Không thể tạo DB test '{test_db}' từ '{TEMPLATE_DB}': {exc}",
            returncode=2,
        )

    _CREATED_TEST_DB = test_db
    test_url = f"postgresql+psycopg://{p['user']}:{p['password']}@{p['host']}:{p['port']}/{test_db}"
    os.environ["POSTGRES_DB"] = test_db
    os.environ["DATABASE_URL"] = test_url
    os.environ["PYTEST_ACTIVE_TEST_DB"] = test_db

    import backend.core.config as config

    config.reload_database_url()
    _assert_test_db_safety()


def _drop_test_database() -> None:
    """Xóa DB test sau khi hết phiên pytest, kể cả khi có test lỗi."""
    global _CREATED_TEST_DB
    db_to_drop = _CREATED_TEST_DB
    if not db_to_drop or not _ADMIN_DSN:
        return
    if not db_to_drop.startswith(TEST_DB_PREFIX):
        return
    _CREATED_TEST_DB = None
    try:
        with psycopg.connect(_ADMIN_DSN, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT pg_terminate_backend(pid)
                    FROM pg_stat_activity
                    WHERE datname = %s AND pid <> pg_backend_pid()
                    """,
                    (db_to_drop,),
                )
                cur.execute(f'DROP DATABASE IF EXISTS "{db_to_drop}"')
    except Exception:
        pass


def _ensure_test_model_dir() -> None:
    """Tách thư mục lưu mô hình sang thư mục tạm khi chạy pytest."""
    global _CREATED_MODEL_DIR
    if _CREATED_MODEL_DIR is not None:
        return
    inherited = os.environ.get("PYTEST_ACTIVE_MODEL_DIR", "")
    if inherited:
        os.environ["MODEL_DIR"] = inherited
        return
    tmp_dir = tempfile.mkdtemp(prefix="procurement_test_models_")
    _CREATED_MODEL_DIR = tmp_dir
    os.environ["MODEL_DIR"] = tmp_dir
    os.environ["PYTEST_ACTIVE_MODEL_DIR"] = tmp_dir


def _cleanup_test_model_dir() -> None:
    global _CREATED_MODEL_DIR
    dir_to_rm = _CREATED_MODEL_DIR
    if not dir_to_rm:
        return
    _CREATED_MODEL_DIR = None
    shutil.rmtree(dir_to_rm, ignore_errors=True)


def pytest_configure(config):
    # Chạy sớm nhất để mọi test module import backend/ml đều nhận DATABASE_URL và MODEL_DIR của môi trường test
    _ensure_test_model_dir()
    _ensure_test_database()


def pytest_unconfigure(config):
    _drop_test_database()
    _cleanup_test_model_dir()


@pytest.fixture(scope="session", autouse=True)
def isolated_test_database():
    """Fixture phạm vi session đảm bảo mọi test chạy trên DB procurement_test_* và dọn sạch khi kết thúc."""
    _ensure_test_model_dir()
    _ensure_test_database()
    db_name = _assert_test_db_safety()
    try:
        yield db_name
    finally:
        _drop_test_database()
        _cleanup_test_model_dir()
