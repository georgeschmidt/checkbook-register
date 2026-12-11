"""Optional tier-3 semantic categorization (off by default).

Uses fastembed (ONNX, no PyTorch) so it stays light on Windows. The whole tier
is dormant unless config.ENABLE_EMBEDDINGS is set AND fastembed is installed.
Vectors live in the payee_vectors table as float32 little-endian blobs and are
scanned brute-force in pure Python (a few hundred rows at most).
"""

import struct
from datetime import datetime, timezone

import config

try:
    from fastembed import TextEmbedding  # type: ignore
    EMBED_AVAILABLE = True
except Exception:  # pragma: no cover - optional dep
    TextEmbedding = None
    EMBED_AVAILABLE = False

_model = None


def enabled() -> bool:
    return config.ENABLE_EMBEDDINGS and EMBED_AVAILABLE


def _get_model():
    global _model
    if _model is None:
        _model = TextEmbedding(model_name=config.EMBED_MODEL)
    return _model


def embed(text: str) -> list[float]:
    """Return the embedding vector for a single string."""
    vec = next(iter(_get_model().embed([text])))
    return [float(x) for x in vec]


def to_blob(vec: list[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *vec)


def from_blob(blob: bytes, dim: int) -> list[float]:
    return list(struct.unpack(f"<{dim}f", blob))


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def nearest(conn, payee_norm: str) -> tuple[str, float] | None:
    """Return (category, similarity) for the closest stored payee, or None."""
    if not enabled() or not payee_norm:
        return None
    rows = conn.execute(
        "SELECT payee_norm, category, dim, vector FROM payee_vectors"
    ).fetchall()
    if not rows:
        return None

    query = embed(payee_norm)
    best_cat, best_sim = None, -1.0
    for r in rows:
        vec = from_blob(r["vector"], r["dim"])
        sim = _cosine(query, vec)
        if sim > best_sim:
            best_sim, best_cat = sim, r["category"]
    if best_cat is None:
        return None
    return best_cat, best_sim


def remember(conn, payee_norm: str, category: str) -> None:
    """Store/refresh the embedding for an approved payee (no-op if disabled)."""
    if not enabled() or not payee_norm:
        return
    vec = embed(payee_norm)
    blob = to_blob(vec)
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO payee_vectors(payee_norm, category, dim, vector, model, updated_at) "
        "VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(payee_norm) DO UPDATE SET category=excluded.category, "
        "dim=excluded.dim, vector=excluded.vector, model=excluded.model, "
        "updated_at=excluded.updated_at",
        (payee_norm, category, len(vec), blob, config.EMBED_MODEL, ts),
    )
