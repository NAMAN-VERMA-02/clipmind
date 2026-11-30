import http.client
import json
import threading
import time

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from test_search import ToyEmbedder

from clipmind import keys
from clipmind.store import Store
from clipmind.ui_server import UI_DIR, Session, UiServer, kind, preview

CLIPS = ["docker compose up -d --build", "https://docs.python.org/3/library/sqlite3.html", "Dentist Thursday at 4:30",
         "git rebase -i HEAD~3"]
SECRET = "AKIAIOSFODNN7EXAMPLE"  # AWS's documented example key: an old row the filters would now refuse


class Rig:
    def __init__(self, tmp_path, unlock=None, idle_seconds=600, exit_grace=0.2):
        self.priv = X25519PrivateKey.generate()
        self.embedder = ToyEmbedder()
        self.store = Store(str(tmp_path / "history.db"), self.priv.public_key())
        for i, text in enumerate([*CLIPS, SECRET]):
            self.store.add(text, self.embedder.embed(text).astype("float16").tobytes(), now=time.time() - 60 * (9 - i))
        self.copied: list[str] = []
        self.unlock_calls = 0
        self.session = Session(self.store, self.embedder, unlock or self._unlock, idle_seconds,
                               lambda text, private: self.copied.append(text))
        self.server = UiServer(self.session, exit_grace=exit_grace)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()

    def _unlock(self):
        self.unlock_calls += 1
        return self.priv

    def call(self, method, path, body=None, token=True, host=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        send = {"Host": host or f"127.0.0.1:{self.server.port}", **(headers or {})}
        if token:
            send["X-Token"] = token if isinstance(token, str) else self.server.token
        if body is not None:
            send["Content-Type"] = "application/json"
        conn.request(method, path, json.dumps(body) if body is not None else None, send)
        res = conn.getresponse()
        raw = res.read()
        conn.close()
        try:
            data = json.loads(raw)
        except ValueError:
            data = raw
        return res.status, data, res

    def unlock(self):
        assert self.call("POST", "/api/unlock", {})[0] == 200

    def close(self):
        self.server.stop()
        self.thread.join(5)
        self.store.close()


@pytest.fixture
def rig(tmp_path, loopback):
    r = Rig(tmp_path)
    yield r
    r.close()


# --- trust boundary ------------------------------------------------------------------------------------------


def test_api_needs_the_right_token(rig):
    assert rig.call("GET", "/api/state", token=False)[0] == 403
    assert rig.call("GET", "/api/state", token="wrong")[0] == 403
    assert rig.call("POST", "/api/unlock", {}, token="wrong")[0] == 403
    assert rig.unlock_calls == 0


def test_bad_host_header_is_refused(rig):
    assert rig.call("GET", "/api/state", host="evil.example")[0] == 403
    assert rig.call("GET", "/api/state", host="127.0.0.1")[0] == 403  # wrong port
    assert rig.call("GET", "/", host="rebind.example:80")[0] == 403
    assert rig.call("GET", "/api/state", host=f"localhost:{rig.server.port}")[0] == 200


def test_foreign_origin_is_refused_and_no_cors_headers(rig):
    assert rig.call("POST", "/api/unlock", {}, headers={"Origin": "http://evil.example"})[0] == 403
    status, _, res = rig.call("GET", "/api/state")
    assert status == 200 and res.getheader("Access-Control-Allow-Origin") is None


def test_every_response_has_the_security_headers(rig):
    for call in (("GET", "/api/state"), ("GET", "/"), ("GET", "/nope"), ("GET", "/api/state", None, False),
                 ("POST", "/api/lock", {}), ("PUT", "/api/lock")):
        _, _, res = rig.call(*call)
        assert res.getheader("Cache-Control") == "no-store", call
        assert "default-src 'self'" in res.getheader("Content-Security-Policy"), call
        assert res.getheader("X-Content-Type-Options") == "nosniff", call
        assert res.getheader("Referrer-Policy") == "no-referrer", call


def test_static_traversal_is_refused(rig):
    for path in ("/../pyproject.toml", "/..%2f..%2fpyproject.toml", "/fonts/../../ui_server.py", "/%2e%2e/store.py",
                 "/app.py", "//etc/passwd", "/C:/Windows/win.ini"):
        status, body, _ = rig.call("GET", path, token=False)
        assert status == 404 and b"clipmind" not in (body if isinstance(body, bytes) else b""), path
    assert rig.call("GET", "/app.js", token=False)[0] == 200


def test_static_files_are_served_with_their_types(rig):
    for name, ctype in (("/", "text/html"), ("/app.css", "text/css"), ("/fonts/ibm-plex-sans-latin-400-normal.woff2",
                                                                         "font/woff2")):
        status, _, res = rig.call("GET", name, token=False)
        assert status == 200 and res.getheader("Content-Type").startswith(ctype)


def test_post_must_be_json(rig):
    conn = http.client.HTTPConnection("127.0.0.1", rig.server.port)
    conn.request("POST", "/api/lock", "{}", {"X-Token": rig.server.token, "Content-Type": "text/plain"})
    assert conn.getresponse().status == 415


def test_page_never_builds_markup_from_clip_text():
    js = (UI_DIR / "app.js").read_text(encoding="utf-8")
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js and "eval(" not in js


# --- locked until Hello --------------------------------------------------------------------------------------


def test_starts_locked_and_data_endpoints_return_423(rig):
    assert rig.call("GET", "/api/state")[1]["locked"] is True
    for call in (("GET", "/api/search?q="), ("GET", "/api/item?id=1"), ("POST", "/api/copy", {"id": 1}),
                 ("POST", "/api/delete", {"id": 1})):
        assert rig.call(*call)[0] == 423, call
    assert rig.copied == [] and rig.store.count() == 5


def test_failed_hello_keeps_it_locked_and_can_retry(tmp_path, loopback):
    attempts = []

    def flaky():
        attempts.append(1)
        if len(attempts) == 1:
            raise keys.UnlockFailed("Windows Hello didn't sign (USER_CANCELED)")
        return rig.priv

    rig = Rig(tmp_path, unlock=flaky)
    try:
        status, body, _ = rig.call("POST", "/api/unlock", {})
        assert status == 401 and body["error"] == "hello_failed" and "cancelled" in body["message"]
        assert rig.call("GET", "/api/search?q=")[0] == 423
        assert rig.call("POST", "/api/unlock", {})[0] == 200
        assert rig.call("GET", "/api/search?q=")[0] == 200
    finally:
        rig.close()


def test_unlock_then_search_item_copy_delete(rig):
    rig.unlock()
    state = rig.call("GET", "/api/state")[1]
    assert state["locked"] is False and state["count"] == 4 and state["held_back"] == 1
    items = rig.call("GET", "/api/search?q=rebase")[1]["items"]
    assert items[0]["preview"] == "git rebase -i HEAD~3" and items[0]["kind"] == "code"
    clip_id = items[0]["id"]
    assert rig.call("GET", f"/api/item?id={clip_id}")[1]["text"] == "git rebase -i HEAD~3"
    assert rig.call("POST", "/api/copy", {"id": clip_id})[0] == 200 and rig.copied == ["git rebase -i HEAD~3"]
    assert rig.call("POST", "/api/delete", {"id": clip_id})[0] == 200
    assert rig.store.count() == 4  # gone from disk, not just from the page
    assert rig.call("GET", f"/api/item?id={clip_id}")[0] == 404
    assert rig.call("GET", "/api/item?id=abc")[0] == 400


def test_flagged_clips_are_never_served(rig):
    rig.unlock()
    everything = json.dumps([rig.call("GET", "/api/search?q=")[1], rig.call("GET", "/api/search?q=AKIA")[1]])
    assert SECRET not in everything and "AKIA" not in everything
    for clip_id in range(1, 6):
        status, body, _ = rig.call("GET", f"/api/item?id={clip_id}")
        assert SECRET not in json.dumps(body)


def test_long_clips_are_capped_in_list_and_detail(rig):
    long_text = "word " * 5_000
    rig.store.add(long_text, rig.embedder.embed(long_text).astype("float16").tobytes())
    rig.unlock()
    item = rig.call("GET", "/api/search?q=")[1]["items"][0]
    assert len(item["preview"]) <= 200
    detail = rig.call("GET", f"/api/item?id={item['id']}")[1]
    assert len(detail["text"]) == 8_000 and detail["truncated"] and detail["chars"] == len(long_text)
    rig.call("POST", "/api/copy", {"id": item["id"]})
    assert rig.copied == [long_text]  # Copy is not capped


def test_lock_button_clears_the_session(rig):
    rig.unlock()
    assert rig.call("POST", "/api/lock", {})[1]["locked"] is True
    assert rig.call("GET", "/api/search?q=")[0] == 423
    assert rig.session.index is None


def test_idle_locks_then_server_exits(tmp_path, loopback):
    rig = Rig(tmp_path, idle_seconds=0.3, exit_grace=2.0)
    try:
        rig.unlock()
        time.sleep(1.6)  # the idle watcher ticks once a second
        state = rig.call("GET", "/api/state")[1]
        assert state["locked"] is True and state["reason"] == "idle" and state["stopping"] is True
        assert rig.call("POST", "/api/unlock", {})[0] == 410
        rig.thread.join(5)
        assert not rig.thread.is_alive()
    finally:
        rig.close()


def test_state_poll_does_not_keep_the_session_alive(rig):
    rig.unlock()
    before = rig.session.last_used
    time.sleep(0.05)
    rig.call("GET", "/api/state")
    assert rig.session.last_used == before
    rig.call("GET", "/api/search?q=")
    assert rig.session.last_used > before


# --- classification ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text,expected", [
    ("https://docs.python.org/3/library/sqlite3.html#x", "link"),
    ("https://example.com/a and then some words", "text"),
    ("git rebase -i HEAD~3", "code"),
    ("SELECT name FROM users WHERE id = 1;", "code"),
    ("def chunks(xs, n):\n    return xs", "code"),
    ("C:\\Users\\me\\notes.txt", "code"),
    ("Dentist Thursday at 4:30; bring the report", "text"),
    ("let me know when you land", "text"),
    ("Flight AI 302 Delhi → Mumbai, 14 Nov", "text"),
])
def test_kind(text, expected):
    assert kind(text) == expected


def test_preview_is_one_short_line():
    assert preview("\n\n  first   line \nsecond") == "first line"
    assert len(preview("x" * 999)) == 200


# --- demo mode -----------------------------------------------------------------------------------------------


def test_demo_needs_the_token(rig):
    assert rig.call("POST", "/api/demo", {}, token=False)[0] == 403
    assert rig.call("POST", "/api/demo", {}, token="wrong")[0] == 403
    assert rig.session.demo is False and rig.session.demo_dir is None


def test_demo_uses_a_throwaway_store_and_never_the_real_one(tmp_path, loopback, monkeypatch):
    import tempfile
    from pathlib import Path

    from clipmind import config

    real = tmp_path / "real-data"
    real.mkdir()
    monkeypatch.setattr(config, "data_dir", lambda: real)  # a sentinel for the default location
    rig = Rig(tmp_path)
    try:
        status, state, _ = rig.call("POST", "/api/demo", {})
        assert status == 200 and state["demo"] is True and state["locked"] is False and state["count"] >= 30
        assert rig.unlock_calls == 0  # no Hello for made-up data
        folder = rig.session.demo_dir
        assert folder.name.startswith("clipmind-demo-") and Path(tempfile.gettempdir()) in folder.parents
        assert (folder / ".clipmind-demo").exists() and not real.joinpath("history.db").exists()
        assert list(real.iterdir()) == []
        clip_id = rig.call("GET", "/api/search?q=")[1]["items"][0]["id"]
        assert rig.call("POST", "/api/delete", {"id": clip_id})[0] == 200
        assert rig.store.count() == 5  # the real (test) store is untouched
    finally:
        rig.server.stop()
        rig.thread.join(5)
        rig.store.close()
    assert not folder.exists()  # deleted on exit
