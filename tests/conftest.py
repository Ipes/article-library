"""Shared fixtures: a temporary data folder, and stand-ins for Ollama and online lookups."""

import hashlib
import re

import numpy as np
import pytest

from articledb import config, db, ingest, libraries, search


def fake_embed(texts):
    """Deterministic bag-of-words vectors so tests run without Ollama."""
    out = np.zeros((len(texts), config.EMBED_DIM), dtype=np.float32)
    for i, t in enumerate(texts):
        for w in re.findall(r"\w+", t.lower()):
            out[i, int(hashlib.md5(w.encode()).hexdigest(), 16) % config.EMBED_DIM] += 1
    return out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-9)


@pytest.fixture
def fake_ai(monkeypatch):
    monkeypatch.setattr(config, "ONLINE_METADATA", False)
    monkeypatch.setattr(ingest, "embed", fake_embed)
    monkeypatch.setattr(search, "embed", fake_embed)
    monkeypatch.setattr(search, "embed_query", lambda q: fake_embed([q])[0])
    monkeypatch.setattr(search, "SEM_MIN", 0.0)  # bag-of-words similarities are lower than bge-m3's
    monkeypatch.setattr(search, "SIMILAR_MIN", 0.0)


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "USERS_DIR", tmp_path / "data" / "users")
    monkeypatch.setattr(config, "PROJECTS_DIR", tmp_path / "data" / "projects")
    return tmp_path / "data"


@pytest.fixture
def library(data_dir, fake_ai):
    path = libraries.library_dir("tester")
    db.init_db(path)
    conn = db.connect(path)
    yield conn
    conn.close()


@pytest.fixture(autouse=True)
def fresh_login_throttle(monkeypatch):
    """Failed sign-ins in one test must not lock out the next."""
    from articledb import accounts, limits, webauth

    monkeypatch.setattr(webauth, "throttle", accounts.LoginThrottle())
    monkeypatch.setattr(limits, "throttle", limits.new_throttle())
