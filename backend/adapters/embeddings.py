"""Local, lazy, serialized CPU inference for multilingual E5."""
from functools import lru_cache
from pathlib import Path
from threading import Lock

MODEL = str(Path.home() / ".cache/mase/e5-small")
_lock = Lock()


@lru_cache(maxsize=1)
def model():
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(MODEL, device="cpu", local_files_only=True)


def embed(texts: list[str], *, query: bool = False):
    prefix = "query: " if query else "passage: "
    with _lock:
        return model().encode(
            [prefix + text for text in texts], normalize_embeddings=True,
            batch_size=8, show_progress_bar=False,
        ).tolist()
