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
_CREATED_CONTRACT_STORAGE_DIR: str | None = None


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


def _ensure_test_contract_storage_dir() -> None:
    """Tách thư mục lưu file hợp đồng sang thư mục tạm khi chạy pytest."""
    global _CREATED_CONTRACT_STORAGE_DIR
    if _CREATED_CONTRACT_STORAGE_DIR is not None:
        return
    inherited = os.environ.get("PYTEST_ACTIVE_CONTRACT_STORAGE_DIR", "")
    if inherited:
        os.environ["CONTRACT_STORAGE_DIR"] = inherited
        return
    tmp_dir = tempfile.mkdtemp(prefix="procurement_test_contracts_")
    _CREATED_CONTRACT_STORAGE_DIR = tmp_dir
    os.environ["CONTRACT_STORAGE_DIR"] = tmp_dir
    os.environ["PYTEST_ACTIVE_CONTRACT_STORAGE_DIR"] = tmp_dir


def _cleanup_test_contract_storage_dir() -> None:
    global _CREATED_CONTRACT_STORAGE_DIR
    dir_to_rm = _CREATED_CONTRACT_STORAGE_DIR
    if not dir_to_rm:
        return
    _CREATED_CONTRACT_STORAGE_DIR = None
    shutil.rmtree(dir_to_rm, ignore_errors=True)


def pytest_configure(config):
    # Chạy sớm nhất để mọi test module import backend/ml đều nhận DATABASE_URL và MODEL_DIR của môi trường test
    _ensure_test_model_dir()
    _ensure_test_contract_storage_dir()
    _ensure_test_database()


def pytest_unconfigure(config):
    _drop_test_database()
    _cleanup_test_model_dir()
    _cleanup_test_contract_storage_dir()


@pytest.fixture(scope="session", autouse=True)
def isolated_test_database():
    """Fixture phạm vi session đảm bảo mọi test chạy trên DB procurement_test_* và dọn sạch khi kết thúc."""
    _ensure_test_model_dir()
    _ensure_test_contract_storage_dir()
    _ensure_test_database()
    db_name = _assert_test_db_safety()
    try:
        yield db_name
    finally:
        _drop_test_database()
        _cleanup_test_model_dir()
        _cleanup_test_contract_storage_dir()


def _check_ollama_reachable(base_url: str, timeout: float = 2.0) -> None:
    import httpx

    host_base = base_url.rstrip("/")
    if host_base.endswith("/v1"):
        host_base = host_base[:-3]
    if host_base.startswith("http://localhost:"):
        host_base = host_base.replace("http://localhost:", "http://127.0.0.1:", 1)
    r = httpx.get(f"{host_base}/api/tags", timeout=timeout)
    r.raise_for_status()


@pytest.fixture(scope="session")
def warmup_embed_model():
    """RAG 3B (0.6): Làm nóng mô hình bge-m3 một lần trước test @pytest.mark.embed đầu tiên; skip nếu Ollama tắt."""
    import backend.core.config as config
    from backend.core.embeddings import embed_texts

    try:
        _check_ollama_reachable(config.OLLAMA_BASE_URL)
        vecs = embed_texts(["làm nóng mô hình nhúng"], batch_size=1, timeout=60.0)
        if not vecs:
            pytest.skip(f"Không làm nóng được mô hình {config.EMBED_MODEL} trên Ollama (phản hồi rỗng).")
    except Exception as exc:
        pytest.skip(f"Không làm nóng được mô hình {config.EMBED_MODEL} trên Ollama: {exc}")


@pytest.fixture(scope="session")
def warmup_llm_model():
    """RAG 3B (0.6): Làm nóng mô hình Qwen một lần trước test @pytest.mark.llm đầu tiên; skip nếu Ollama tắt."""
    import httpx
    import backend.core.config as config

    base = config.OLLAMA_BASE_URL.rstrip("/")
    if base.startswith("http://localhost:"):
        base = base.replace("http://localhost:", "http://127.0.0.1:", 1)
    try:
        _check_ollama_reachable(config.OLLAMA_BASE_URL)
        r = httpx.post(
            f"{base}/chat/completions",
            json={
                "model": config.LLM_MODEL,
                "messages": [{"role": "user", "content": "Xin chào"}],
                "max_tokens": 8,
                "temperature": 0.0,
            },
            timeout=90.0,
        )
        r.raise_for_status()
    except Exception as exc:
        pytest.skip(f"Không làm nóng được mô hình {config.LLM_MODEL} trên Ollama: {exc}")


def pytest_collection_modifyitems(items):
    """Tự động gắn fixture làm nóng đúng nhóm test có mark embed hoặc llm (không chạy khi lọc not llm and not embed)."""
    for item in items:
        if item.get_closest_marker("embed") and "warmup_embed_model" not in item.fixturenames:
            item.fixturenames.append("warmup_embed_model")
        if item.get_closest_marker("llm") and "warmup_llm_model" not in item.fixturenames:
            item.fixturenames.append("warmup_llm_model")
