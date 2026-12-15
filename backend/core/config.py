import os
from pathlib import Path
from dotenv import load_dotenv

# Tìm và nạp file .env từ thư mục gốc dự án
ROOT_DIR = Path(__file__).resolve().parent.parent.parent
load_dotenv(ROOT_DIR / ".env")

OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1")
LLM_MODEL = os.getenv("LLM_MODEL") or os.getenv("OLLAMA_MODEL") or "qwen2.5-7b-8k"
OLLAMA_MODEL = LLM_MODEL
OLLAMA_API_KEY = os.getenv("OLLAMA_API_KEY", "ollama")
EMBED_MODEL = os.getenv("EMBED_MODEL", "bge-m3")
EMBED_URL = os.getenv("EMBED_URL", "http://localhost:11434/api/embed")
RAG_TOP_K = int(os.getenv("RAG_TOP_K", "5"))
RAG_MIN_SCORE = float(os.getenv("RAG_MIN_SCORE", "0.52"))
CONTRACT_STORAGE_DIR = Path(
    os.getenv("CONTRACT_STORAGE_DIR", str(ROOT_DIR / "backend" / "storage" / "contracts"))
)


def get_contract_storage_dir() -> Path:
    raw = os.getenv("CONTRACT_STORAGE_DIR")
    return Path(raw) if raw else CONTRACT_STORAGE_DIR

# Đọc cấu hình kết nối DB
def get_database_url() -> str:
    raw = os.getenv("DATABASE_URL")
    if raw:
        if raw.startswith("postgresql://") and not raw.startswith("postgresql+psycopg://"):
            return raw.replace("postgresql://", "postgresql+psycopg://", 1)
        return raw
    db_user = os.getenv("POSTGRES_USER", "app")
    db_password = os.getenv("DB_PASSWORD", "postgreSQL123")
    db_host = os.getenv("DB_HOST", "localhost")
    db_port = os.getenv("DB_PORT", "5432")
    db_name = os.getenv("POSTGRES_DB", "procurement")
    return f"postgresql+psycopg://{db_user}:{db_password}@{db_host}:{db_port}/{db_name}"


def reload_database_url() -> str:
    global DATABASE_URL
    DATABASE_URL = get_database_url()
    try:
        from backend.core.settings import invalidate_settings_cache

        invalidate_settings_cache()
    except Exception:
        pass
    return DATABASE_URL


DATABASE_URL = get_database_url()

AGENT_MAX_ITERATIONS = int(os.getenv("AGENT_MAX_ITERATIONS", "10"))
AGENT_TEMPERATURE = float(os.getenv("AGENT_TEMPERATURE", "0.1"))
LLM_TIMEOUT_SECONDS = float(os.getenv("LLM_TIMEOUT_SECONDS", "60"))
AGENT_RUN_TIMEOUT_SECONDS = float(os.getenv("AGENT_RUN_TIMEOUT_SECONDS", "150"))
_prod_run_id = os.getenv("PRODUCTION_RUN_ID")
PRODUCTION_RUN_ID = int(_prod_run_id) if _prod_run_id and _prod_run_id.isdigit() else None

JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY", "dev_secret_change_in_prod")
JWT_EXPIRE_HOURS = int(os.getenv("JWT_EXPIRE_HOURS", "8"))

# Ngày nghiệp vụ mô phỏng ("simulation" mặc định) hoặc ngày thật ("live")
BUSINESS_DATE_MODE = os.getenv("BUSINESS_DATE_MODE", "simulation").strip().lower()
SIMULATION_TODAY_OVERRIDE = (os.getenv("SIMULATION_TODAY_OVERRIDE") or "").strip() or None
DATA_SOURCE_NAME = (os.getenv("DATA_SOURCE_NAME") or "Walmart M5").strip() or "Walmart M5"

# Ngưỡng cảnh báo dư hàng (inventory_policies chỉ có 1 cột max_stock_days=60 nên tách 2 mức ở config)
EXCESS_DAYS_MEDIUM = float(os.getenv("EXCESS_DAYS_MEDIUM", "56"))
EXCESS_DAYS_HIGH = float(os.getenv("EXCESS_DAYS_HIGH", "90"))


# 5A (A4.7): Thông số kết nối cửa hàng đặt qua biến môi trường (không thêm vào system_settings)
def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off", "")


def get_ingest_auto_forecast() -> bool:
    return _env_bool("INGEST_AUTO_FORECAST", True)


def get_ingest_auto_scan_alerts() -> bool:
    return _env_bool("INGEST_AUTO_SCAN_ALERTS", True)


def get_ingest_debounce_seconds() -> float:
    try:
        return max(0.0, float(os.getenv("INGEST_DEBOUNCE_SECONDS", "20")))
    except ValueError:
        return 20.0


def get_ingest_stale_days() -> int:
    try:
        return max(1, int(os.getenv("INGEST_STALE_DAYS", "2")))
    except ValueError:
        return 2

