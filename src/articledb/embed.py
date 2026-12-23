"""Embeddings through a local Ollama server.

Ollama works through requests one after the other, so a search has to wait for whatever is being
embedded at that moment. Indexing therefore runs `in_background()`: it sends a few passages at a time
and lets everyone else's requests go first in between. (On the server a passage takes about 0.6 s,
and batches of 2 are only about 4% slower than batches of 16.)
"""

import threading
from collections import OrderedDict
from contextlib import contextmanager
from threading import Lock

import httpx
import numpy as np

from . import config


class EmbeddingError(RuntimeError):
    pass


BATCH = 16
BACKGROUND_BATCH = 2
MAX_YIELD = 30  # seconds a background batch lets others go first, so indexing never stops altogether

_mode = threading.local()
_waiting = 0  # requests someone is waiting for, now at Ollama
_idle = threading.Condition()


@contextmanager
def in_background():
    """Embedding in this thread is nobody's to wait for: let searches and the like go first."""
    before = getattr(_mode, "background", False)
    _mode.background = True
    try:
        yield
    finally:
        _mode.background = before


@contextmanager
def _turn(background: bool):
    global _waiting
    if background:
        with _idle:
            _idle.wait_for(lambda: _waiting == 0, timeout=MAX_YIELD)
        yield
        return
    with _idle:
        _waiting += 1
    try:
        yield
    finally:
        with _idle:
            _waiting -= 1
            _idle.notify_all()


def embed(texts: list[str]) -> np.ndarray:
    """Embed texts, returning an (n, dim) array of L2-normalised float32 vectors."""
    if not texts:
        return np.zeros((0, config.EMBED_DIM), dtype=np.float32)
    background = getattr(_mode, "background", False)
    batch_size = BACKGROUND_BATCH if background else BATCH
    vectors: list[list[float]] = []
    try:
        with httpx.Client(timeout=600) as client:
            for i in range(0, len(texts), batch_size):
                with _turn(background):
                    resp = client.post(
                        f"{config.OLLAMA_URL}/api/embed",
                        json={"model": config.EMBED_MODEL, "input": texts[i : i + batch_size], "truncate": True},
                    )
                if resp.status_code == 404 or "not found" in resp.text[:300].lower():
                    raise EmbeddingError(
                        f"Ollama model '{config.EMBED_MODEL}' is not installed. Run: ollama pull {config.EMBED_MODEL}"
                    )
                resp.raise_for_status()
                vectors.extend(resp.json()["embeddings"])
    except httpx.ConnectError as e:
        raise EmbeddingError(
            f"Ollama is not reachable at {config.OLLAMA_URL}. Start the Ollama app (or run `ollama serve`)."
        ) from e
    except httpx.HTTPError as e:
        raise EmbeddingError(f"Ollama embedding request failed: {e}") from e
    arr = np.asarray(vectors, dtype=np.float32)
    if arr.shape[1] != config.EMBED_DIM:
        raise EmbeddingError(
            f"Model {config.EMBED_MODEL} returned {arr.shape[1]}-dim vectors; expected {config.EMBED_DIM}."
        )
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    return arr / np.maximum(norms, 1e-12)


class _LRU:
    def __init__(self, size: int):
        self.size, self.data, self.lock = size, OrderedDict(), Lock()

    def get(self, key):
        with self.lock:
            if key in self.data:
                self.data.move_to_end(key)
                return self.data[key]
        return None

    def put(self, key, value):
        with self.lock:
            self.data[key] = value
            self.data.move_to_end(key)
            while len(self.data) > self.size:
                self.data.popitem(last=False)


_query_cache = _LRU(512)
# Passage text -> (sentence spans, vectors), used for in-article highlighting. Keyed by text, not
# chunk id: ids repeat across users' libraries and get reused after re-indexing.
sentence_cache = _LRU(2048)


def embed_query(query: str) -> np.ndarray:
    query = query.strip()
    vec = _query_cache.get(query)
    if vec is None:
        vec = embed([query])[0]
        _query_cache.put(query, vec)
    return vec


def ollama_status() -> dict:
    try:
        resp = httpx.get(f"{config.OLLAMA_URL}/api/tags", timeout=3)
        names = {m["name"].split(":")[0] for m in resp.json().get("models", [])}
        ok = config.EMBED_MODEL.split(":")[0] in names
        return {
            "ok": ok,
            "model": config.EMBED_MODEL,
            "message": "" if ok else f"Model not installed: run `ollama pull {config.EMBED_MODEL}`",
        }
    except httpx.HTTPError:
        return {"ok": False, "model": config.EMBED_MODEL, "message": "Ollama is not running"}
