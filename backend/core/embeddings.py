"""Gọi Ollama /api/embed theo lô để tạo vector nhúng bge-m3 (1024 chiều)."""
from __future__ import annotations

import threading
import unicodedata
from typing import List, Optional, Sequence

import httpx

import backend.core.config as config

EMBED_DIM = 1024
MAX_EMBED_BATCH_SIZE = 16

_CLIENT_LOCK = threading.Lock()
_HTTP_CLIENT: Optional[httpx.Client] = None


class EmbeddingError(RuntimeError):
    """Lỗi khi gọi dịch vụ tạo vector nhúng (Ollama /api/embed)."""


def _get_http_client() -> httpx.Client:
    global _HTTP_CLIENT
    with _CLIENT_LOCK:
        if _HTTP_CLIENT is None or _HTTP_CLIENT.is_closed:
            _HTTP_CLIENT = httpx.Client(timeout=60.0)
        return _HTTP_CLIENT


def _resolve_embed_url() -> str:
    url = config.EMBED_URL
    # Tránh trễ ~2s trên Windows khi 'localhost' thử IPv6 ::1 trước IPv4 127.0.0.1
    if url.startswith("http://localhost:"):
        return url.replace("http://localhost:", "http://127.0.0.1:", 1)
    return url


def embed_texts(
    texts: Sequence[str],
    batch_size: int = MAX_EMBED_BATCH_SIZE,
    timeout: float = 60.0,
) -> List[List[float]]:
    """Nhúng danh sách văn bản theo lô (tối đa 16 đoạn/lần) bằng bge-m3."""
    if not texts:
        return []
    bs = max(1, min(int(batch_size), MAX_EMBED_BATCH_SIZE))
    normalized = [unicodedata.normalize("NFC", t or "") for t in texts]
    vectors: List[List[float]] = []
    url = _resolve_embed_url()
    client = _get_http_client()

    for i in range(0, len(normalized), bs):
        batch = normalized[i : i + bs]
        try:
            resp = client.post(
                url,
                json={"model": config.EMBED_MODEL, "input": batch},
                timeout=timeout,
            )
            resp.raise_for_status()
            payload = resp.json()
        except Exception as exc:
            raise EmbeddingError(
                f"Không thể tạo embedding từ {url} (model={config.EMBED_MODEL}): {exc}"
            ) from exc

        embs = payload.get("embeddings")
        if not isinstance(embs, list) or len(embs) != len(batch):
            raise EmbeddingError(
                f"Phản hồi /api/embed không khớp số lượng (kỳ vọng {len(batch)}, nhận {len(embs) if isinstance(embs, list) else 'invalid'})"
            )
        for vec in embs:
            if not isinstance(vec, list) or len(vec) != EMBED_DIM:
                raise EmbeddingError(
                    f"Số chiều vector không hợp lệ (kỳ vọng {EMBED_DIM}, nhận {len(vec) if isinstance(vec, list) else 'invalid'})"
                )
            vectors.append([float(x) for x in vec])
    return vectors


def embed_query(query: str, timeout: float = 15.0) -> List[float]:
    """Nhúng một câu hỏi đơn lẻ sau khi chuẩn hóa NFC."""
    return embed_texts([query], batch_size=1, timeout=timeout)[0]


def vector_to_pg_literal(vec: Sequence[float]) -> str:
    """Chuyển vector float sang chuỗi literal tương thích pgvector."""
    return "[" + ",".join(f"{float(x):.6f}" for x in vec) + "]"


def is_embed_available(timeout: float = 3.0) -> bool:
    """Kiểm tra nhanh dịch vụ Ollama bge-m3 có sẵn sàng không."""
    try:
        vecs = embed_texts(["ping"], batch_size=1, timeout=timeout)
        return len(vecs) == 1 and len(vecs[0]) == EMBED_DIM
    except Exception:
        return False
