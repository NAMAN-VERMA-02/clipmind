"""`clipmind ui` wiring: the real path keeps keys.unlock, and --demo never opens the default store."""

import tempfile
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from test_search import ToyEmbedder

from clipmind import __main__ as cli
from clipmind import config, keys, ui_server, win32
from clipmind import embed as embed_mod
from clipmind import store as store_mod


@pytest.fixture
def wired(tmp_path, monkeypatch, loopback):
    data = tmp_path / "default-data"
    model = data / "models" / config.DEFAULTS["model"]
    model.mkdir(parents=True)
    (model / "model.safetensors").write_bytes(b"")
    monkeypatch.setattr(config, "data_dir", lambda: data)
    monkeypatch.setattr(embed_mod, "Embedder", lambda path: ToyEmbedder())
    monkeypatch.setattr(win32, "harden_process", lambda: None)
    seen = {"stores": [], "sessions": []}
    real_store = store_mod.Store

    def spy_store(path, *args, **kwargs):
        seen["stores"].append(Path(path))
        return real_store(path, *args, **kwargs)

    real_session = ui_server.Session

    def spy_session(*args, **kwargs):
        seen["sessions"].append(args)
        return real_session(*args, **kwargs)

    monkeypatch.setattr(store_mod, "Store", spy_store)
    monkeypatch.setattr(ui_server, "Store", spy_store)
    monkeypatch.setattr(ui_server, "Session", spy_session)
    monkeypatch.setattr(ui_server.UiServer, "run", lambda self: self.session.cleanup())
    seen["data"] = data
    return seen


def test_demo_never_touches_the_default_store_or_the_key(wired, monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("demo mode touched the real key")

    monkeypatch.setattr(keys, "public_key", boom)
    monkeypatch.setattr(keys, "unlock", boom)
    assert cli.ui(0, True, demo=True) == 0
    assert wired["stores"], "demo should open its own temp store"
    for path in wired["stores"]:
        assert wired["data"] not in path.parents and Path(tempfile.gettempdir()) in path.parents
    assert not (wired["data"] / "history.db").exists()


def test_real_ui_unlocks_through_keys_unlock_on_the_default_store(wired, monkeypatch):
    monkeypatch.setattr(keys, "public_key", lambda: X25519PrivateKey.generate().public_key())
    assert cli.ui(0, True) == 0
    assert wired["stores"] == [wired["data"] / "history.db"]
    store, _embedder, unlock, *_ = wired["sessions"][0]
    assert unlock is keys.unlock  # the real Hello path, unchanged
    assert store is not None
