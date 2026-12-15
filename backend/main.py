import asyncio
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import httpx
from backend.core.config import OLLAMA_BASE_URL, OLLAMA_MODEL
from backend.core.database import get_db, text
from backend.core.ingest_pipeline import check_stale_stores_once, pipeline_coordinator
from backend.core.lead_time import check_policy_consistency
from backend.agent.orchestrator import cleanup_stale_agent_runs
from backend.agent.tools.contract_clauses import get_corpus_topic_stats, get_known_contracts
from backend.routers.agent import router as agent_router
from backend.routers.auth import router as auth_router
from backend.routers.requests import router as requests_router
from backend.routers.alerts import router as alerts_router
from backend.routers.forecasts import router as forecasts_router
from backend.routers.suppliers import router as suppliers_router
from backend.routers.imports import router as imports_router
from backend.routers.system import router as system_router
from backend.routers.contracts import router as contracts_router
from backend.routers.settings import router as settings_router
from backend.routers.dashboard import router as dashboard_router
from backend.routers.ingest import router as ingest_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("procurement_backend")


STALE_CLEANUP_INTERVAL_SECONDS = 60


def run_stale_agent_runs_cleanup_once() -> int:
    """Chạy một lượt dọn phiên Agent bị kẹt (RUNNING quá hạn) và ghi log nếu có dọn."""
    cleaned = cleanup_stale_agent_runs()
    if cleaned:
        logger.info("Đã dọn %d phiên Agent bị kẹt (RUNNING quá hạn) sang FAILED/STALE.", cleaned)
    return cleaned


async def _periodic_stale_runs_cleanup(interval_seconds: int = STALE_CLEANUP_INTERVAL_SECONDS) -> None:
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            await asyncio.to_thread(run_stale_agent_runs_cleanup_once)
        except Exception as exc:
            logger.warning("Không thể dọn phiên Agent bị kẹt định kỳ: %s", exc)


async def _periodic_stale_stores_check(interval_seconds: int = STALE_CLEANUP_INTERVAL_SECONDS) -> None:
    """5A (A5): Kiểm tra định kỳ cửa hàng chậm dữ liệu mỗi 60 giây (tự bỏ qua khi DB thiếu bảng 5A)."""
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            await asyncio.to_thread(check_stale_stores_once)
        except Exception as exc:
            logger.warning("Không thể kiểm tra cửa hàng chậm dữ liệu định kỳ: %s", exc)


def _preload_contract_caches_sync() -> tuple[int, int]:
    """4E (E5): Nạp sẵn bộ nhớ đệm thống kê DF K5 và danh sách số hợp đồng (không gọi mô hình nhúng)."""
    stats = get_corpus_topic_stats()
    contracts = get_known_contracts()
    return (len(stats["acc_df"]) if isinstance(stats, dict) else 0), len(contracts)


async def _preload_contract_caches_background() -> None:
    try:
        df_terms, contract_cnt = await asyncio.to_thread(_preload_contract_caches_sync)
        logger.info(
            "Đã nạp sẵn bộ nhớ đệm hợp đồng lúc khởi động: %d từ DF, %d số hợp đồng.",
            df_terms,
            contract_cnt,
        )
    except Exception as exc:
        logger.warning("Không thể nạp sẵn bộ nhớ đệm hợp đồng lúc khởi động: %s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    cleanup_task: asyncio.Task | None = None
    stale_stores_task: asyncio.Task | None = None
    preload_task: asyncio.Task | None = None
    # 1. Kiểm tra kết nối CSDL PostgreSQL
    try:
        with get_db() as session:
            session.execute(text("SELECT 1;"))
        logger.info("Đã kết nối thành công tới PostgreSQL Database.")
        try:
            run_stale_agent_runs_cleanup_once()
        except Exception as se:
            logger.warning("Không thể dọn phiên Agent bị kẹt khi khởi động: %s", se)
        try:
            inconsistencies = check_policy_consistency()
            if inconsistencies:
                logger.warning(
                    "Cảnh báo nhất quán chính sách thời gian giao: phát hiện %d cặp SKU–cửa hàng lệch (%s).",
                    len(inconsistencies),
                    ", ".join(f"{i['sku_code']}@{i['store_code']}:{i['issue']}" for i in inconsistencies[:10]),
                )
        except Exception as ce:
            logger.warning("Không thể kiểm tra nhất quán chính sách thời gian giao khi khởi động: %s", ce)
    except Exception as e:
        logger.warning("Cảnh báo: Chưa thể kết nối PostgreSQL. Vui lòng kiểm tra Docker container: %s", e)

    # 2. Kiểm tra kết nối Ollama
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(f"{OLLAMA_BASE_URL.rstrip('/')}/models")
            if resp.status_code == 200:
                logger.info("Đã kết nối thành công tới Ollama API (%s), model: %s", OLLAMA_BASE_URL, OLLAMA_MODEL)
            else:
                logger.warning("Ollama trả về mã lỗi: %s", resp.status_code)
    except Exception as e:
        logger.warning("Cảnh báo: Chưa thể kết nối tới Ollama API tại %s (%s). Vui lòng đảm bảo Ollama đang chạy.", OLLAMA_BASE_URL, e)

    # 3. Tác vụ nền dọn phiên Agent bị kẹt & kiểm tra cửa hàng chậm mỗi 60 giây và nạp sẵn cache hợp đồng (E5)
    cleanup_task = asyncio.create_task(_periodic_stale_runs_cleanup(STALE_CLEANUP_INTERVAL_SECONDS))
    stale_stores_task = asyncio.create_task(_periodic_stale_stores_check(STALE_CLEANUP_INTERVAL_SECONDS))
    preload_task = asyncio.create_task(_preload_contract_caches_background())
    try:
        yield
    finally:
        for bg_task in (preload_task, stale_stores_task, cleanup_task):
            if bg_task is not None and not bg_task.done():
                bg_task.cancel()
                try:
                    await bg_task
                except asyncio.CancelledError:
                    pass
        pipeline_coordinator.shutdown(timeout=5.0)
    logger.info("Ứng dụng FastAPI đang dừng.")


app = FastAPI(
    title="AI Procurement Agent Backend",
    description="Backend cung cấp API điều phối AI Procurement Agent với mô hình Qwen 2.5 local qua Ollama.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://localhost:5173", "*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(requests_router, prefix="/api/requests")
app.include_router(requests_router, prefix="/api/purchase-requests")
app.include_router(alerts_router)
app.include_router(forecasts_router)
app.include_router(suppliers_router)
app.include_router(agent_router)
app.include_router(imports_router)
app.include_router(system_router)
app.include_router(contracts_router)
app.include_router(settings_router)
app.include_router(dashboard_router)
app.include_router(ingest_router)


@app.get("/", summary="Healthcheck và thông tin hệ thống")
def root_info():
    return {
        "service": "AI Procurement Agent Backend",
        "status": "ONLINE",
        "llm_model": OLLAMA_MODEL,
        "docs_url": "/docs",
    }
