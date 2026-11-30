"""Local web UI for browsing history (`clipmind ui`). Opt-in; the capture daemon never imports this module.

Trust boundary, in short: loopback only, a random token on every API call, Host and Origin checks, no CORS,
locked until Windows Hello succeeds, locks and exits after idle. Details: THREAT_MODEL.md, "The ui command".
"""

import json
import logging
import re
import secrets
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import numpy as np
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from clipmind import filters, keys
from clipmind.search import Index
from clipmind.store import Store

log = logging.getLogger("clipmind.ui")

UI_DIR = Path(__file__).parent / "ui"
DEMO_CLIPS = Path(__file__).parent / "demo" / "clips.json"
PREVIEW_CHARS = 200  # one-line preview in the list
DETAIL_CHARS = 8_000  # the detail pane never gets more than this; Copy still copies the whole clip
MAX_RESULTS = 60
MAX_BODY = 1024
EXIT_GRACE_SECONDS = 20  # after the idle lock, the page can still ask why before the server exits

CSP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; font-src 'self'; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".woff2": "font/woff2", ".txt": "text/plain; charset=utf-8"}

_URL = re.compile(r"https?://\S+")
_PATH = re.compile(r"[A-Za-z]:\\\S|\\\\\S|~?/\S|\.{1,2}[\\/]\S")
_CODE = re.compile(
    r"[{}]|;\s*$|=>|\bdef \w+\(|\b(?:SELECT|INSERT INTO|UPDATE|DELETE FROM|CREATE TABLE)\b"
    r"|^\s*(?:import [\w.]+(?: as \w+)?$|from [\w.]+ import|(?:const|let|var) \w+\s*=|function\b)"
    r"|^[$>] |\b(?:git|docker|kubectl|pip|npm|python|ffmpeg|curl|sudo)\s+-?\w", re.MULTILINE)


def kind(text: str) -> str:
    """text, code or link. Paths count as code: they are shown in the mono face."""
    s = text.strip()
    if _URL.fullmatch(s):
        return "link"
    return "code" if _PATH.match(s) or _CODE.search(s) else "text"


def preview(text: str) -> str:
    line = next((" ".join(ln.split()) for ln in text.splitlines() if ln.strip()), "")
    return line if len(line) <= PREVIEW_CHARS else line[: PREVIEW_CHARS - 1] + "…"


def _hello_message(e: Exception) -> str:
    if isinstance(e, keys.KeyProblem):
        return "The Windows Hello prompt was cancelled." if "USER_CANCELED" in str(e) else str(e)
    return "Windows Hello didn't complete."


class Locked(Exception):
    pass


class Session:
    """Everything decrypted lives here, only while unlocked. The private key is dropped right after loading."""

    def __init__(self, store, embedder, unlock: Callable[[], object] | None, idle_seconds: float,
                 write_clip: Callable[..., None], clock: Callable[[], float] = time.monotonic):
        self.store, self.embedder, self._unlock, self.idle_seconds = store, embedder, unlock, idle_seconds
        self.write_clip, self.clock = write_clip, clock
        self.mu = threading.RLock()
        self.index: Index | None = None
        self.unlocking = self.stopping = False
        self.reason = "start"  # why it is locked: start, manual, idle
        self.held_back = 0
        self.demo, self.demo_dir = False, None
        self.last_used = clock()

    def touch(self) -> None:
        self.last_used = self.clock()

    def state(self) -> dict:
        with self.mu:
            out = {"locked": self.index is None, "unlocking": self.unlocking, "reason": self.reason,
                   "stopping": self.stopping, "idle_seconds": self.idle_seconds, "demo": self.demo}
            if self.index is not None:
                out.update(count=len(self.index), held_back=self.held_back)
            return out

    def unlock(self) -> tuple[int, dict]:
        with self.mu:
            if self.stopping:
                return 410, {"error": "stopped", "message": "This session ended. Run clipmind ui again."}
            if self.index is not None:
                return 200, self.state()
            if self.unlocking:
                return 409, {"error": "unlocking", "message": "Waiting for Windows Hello."}
            self.unlocking = True
        try:
            priv = self._unlock()
            items = self.store.load(priv)
        except Exception as e:
            log.warning("unlock failed: %s", type(e).__name__)
            with self.mu:
                self.unlocking = False
            return 401, {"error": "hello_failed", "message": _hello_message(e)}
        index, held, dim = Index(self.embedder), 0, self.embedder.dim
        for item in sorted(items, key=lambda i: i.created_ms):
            if filters.check(item.text):  # stored before a filter got stricter: never serve it
                held += 1
                continue
            emb = np.frombuffer(item.embedding, dtype=np.float16)
            vec = emb.astype(np.float32) if emb.size == dim else self.embedder.embed(item.text)
            index.add(item.id, item.text, item.created_ms, vec)
        with self.mu:
            self.index, self.held_back, self.unlocking, self.reason = index, held, False, "unlocked"
            self.touch()
        log.info("unlocked items=%d held_back=%d", len(index), held)
        return 200, self.state()

    def start_demo(self) -> tuple[int, dict]:
        """Switch to a fresh throwaway store of made-up clips. Nothing secret is in it, so no Hello; the real store
        and key are never opened. The temp folder is deleted by cleanup()."""
        with self.mu:
            if self.stopping:
                return 410, {"error": "stopped", "message": "This session ended. Run clipmind ui again."}
            if self.unlocking:
                return 409, {"error": "unlocking", "message": "Waiting for Windows Hello."}
            if not self.demo:
                self.lock("manual")
                folder = Path(tempfile.mkdtemp(prefix="clipmind-demo-"))
                (folder / ".clipmind-demo").write_text("throwaway demo store", encoding="utf-8")
                priv = X25519PrivateKey.generate()
                store = Store(str(folder / "history.db"), priv.public_key())
                clips = json.loads(DEMO_CLIPS.read_text(encoding="utf-8"))
                now = time.time()
                for i, text in enumerate(clips):
                    store.add(text, self.embedder.embed(text).astype(np.float16).tobytes(),
                              now=now - (len(clips) - i) * 37 * 60)
                self.store, self._unlock, self.demo, self.demo_dir = store, (lambda: priv), True, folder
        return self.unlock()

    def cleanup(self) -> None:
        with self.mu:
            if self.demo_dir is not None:
                self.store.close()
                shutil.rmtree(self.demo_dir, ignore_errors=True)
                self.demo_dir = None

    def lock(self, reason: str = "manual") -> None:
        with self.mu:
            if self.index is not None:
                self.index.clear()
            self.index, self.reason = None, reason

    def idle_expired(self) -> bool:
        with self.mu:
            if self.stopping or self.clock() - self.last_used <= self.idle_seconds:
                return False
            self.lock("idle")
            self.stopping = True
            return True

    def _open(self) -> Index:
        if self.index is None:
            raise Locked
        self.touch()
        return self.index

    def search(self, query: str) -> dict:
        with self.mu:
            hits = self._open().search(query, k=MAX_RESULTS)
            return {"items": [{"id": h.id, "preview": preview(h.text), "kind": kind(h.text),
                               "created_ms": h.created_ms} for h in hits]}

    def _find(self, clip_id: int) -> tuple[Index, int] | None:
        index = self._open()
        return (index, index.ids.index(clip_id)) if clip_id in index.ids else None

    def item(self, clip_id: int) -> dict | None:
        with self.mu:
            found = self._find(clip_id)
            if found is None:
                return None
            index, i = found
            text = index.texts[i]
            return {"id": clip_id, "text": text[:DETAIL_CHARS], "chars": len(text),
                    "truncated": len(text) > DETAIL_CHARS, "kind": kind(text), "created_ms": index.created[i]}

    def copy(self, clip_id: int) -> bool:
        with self.mu:
            found = self._find(clip_id)
            if found is None:
                return False
            self.write_clip(found[0].texts[found[1]], private=True)  # private: Win+V and cloud clipboard skip it
            return True

    def delete(self, clip_id: int) -> bool:
        with self.mu:
            found = self._find(clip_id)
            if found is None:
                return False
            self.store.delete(clip_id)
            found[0].remove(clip_id)
            return True


class UiServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, session: Session, port: int = 0, token: str | None = None,
                 exit_grace: float = EXIT_GRACE_SECONDS):
        super().__init__(("127.0.0.1", port), Handler)
        self.session, self.exit_grace = session, exit_grace
        self.token = token or secrets.token_urlsafe(32)
        self.port = self.server_address[1]
        self.hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        self.files = {"/" + p.relative_to(UI_DIR).as_posix(): p for p in UI_DIR.rglob("*") if p.suffix in TYPES}
        self.files["/"] = UI_DIR / "index.html"
        self._stop = threading.Event()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/#t={self.token}"

    def run(self) -> None:
        threading.Thread(target=self._watch, name="ui-idle", daemon=True).start()
        try:
            self.serve_forever(poll_interval=0.2)
        finally:
            self._stop.set()
            self.session.lock("stopped")
            self.session.cleanup()
            self.server_close()

    def stop(self) -> None:
        self._stop.set()
        self.shutdown()

    def _watch(self) -> None:
        while not self._stop.wait(1.0):
            if self.session.idle_expired():
                log.info("idle: locked, exiting")
                self._stop.wait(self.exit_grace)
                self.shutdown()
                return


class Handler(BaseHTTPRequestHandler):
    server: UiServer

    def log_message(self, *args) -> None:  # request lines carry search text: log nothing
        pass

    def end_headers(self) -> None:
        for name, value in (("Cache-Control", "no-store"), ("Content-Security-Policy", CSP),
                            ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer")):
            self.send_header(name, value)
        super().end_headers()

    def _reply(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, obj: dict) -> None:
        self._reply(status, json.dumps(obj).encode("utf-8"), "application/json")

    def _allowed(self) -> bool:
        """DNS rebinding and cross-site requests: only our own origin may talk to us."""
        origin = self.headers.get("Origin")
        ok = self.headers.get("Host") in self.server.hosts and (
            origin is None or origin in {f"http://{h}" for h in self.server.hosts})
        if not ok:
            self._json(403, {"error": "forbidden"})
        return ok

    def _authorised(self) -> bool:
        ok = secrets.compare_digest(self.headers.get("X-Token", "").encode(), self.server.token.encode())
        if not ok:
            self._json(403, {"error": "bad_token"})
        return ok

    def do_GET(self) -> None:
        if not self._allowed():
            return
        url = urlsplit(self.path)
        if not url.path.startswith("/api/"):
            path = self.server.files.get(url.path)  # a fixed lookup table: no path arithmetic, no traversal
            if path is None:
                return self._json(404, {"error": "not_found"})
            return self._reply(200, path.read_bytes(), TYPES[path.suffix])
        if not self._authorised():
            return
        session, params = self.server.session, parse_qs(url.query)
        try:
            if url.path == "/api/state":
                return self._json(200, session.state())
            if url.path == "/api/search":
                return self._json(200, session.search(params.get("q", [""])[0]))
            if url.path == "/api/item":
                item = session.item(self._clip_id(params.get("id", [""])[0]))
                return self._json(*((200, item) if item else (404, {"error": "not_found"})))
        except Locked:
            return self._locked()
        except ValueError:
            return self._json(400, {"error": "bad_request"})
        self._json(404, {"error": "not_found"})

    def do_POST(self) -> None:
        if not self._allowed() or not self._authorised():
            return
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            return self._json(415, {"error": "json_only"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length)) if 0 < length <= MAX_BODY else {}
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._json(400, {"error": "bad_request"})
        session = self.server.session
        try:
            if self.path == "/api/unlock":
                return self._json(*session.unlock())
            if self.path == "/api/demo":
                return self._json(*session.start_demo())
            if self.path == "/api/lock":
                session.lock("manual")
                return self._json(200, session.state())
            if self.path in ("/api/copy", "/api/delete"):
                done = (session.copy if self.path == "/api/copy" else session.delete)(self._clip_id(body.get("id")))
                return self._json(*((200, {"ok": True}) if done else (404, {"error": "not_found"})))
        except Locked:
            return self._locked()
        except ValueError:
            return self._json(400, {"error": "bad_request"})
        self._json(404, {"error": "not_found"})

    def _locked(self) -> None:
        self._json(423, {"error": "locked", "locked": True, "reason": self.server.session.reason})

    @staticmethod
    def _clip_id(value) -> int:
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            raise ValueError
        return int(value)
