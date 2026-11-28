"""Serves the web UI over a made-up history, with a fake Windows Hello. FOR SCREENSHOTS AND MANUAL TRYING ONLY.

    python scripts/ui_demo.py --fake-unlock [--dir D:/tmp-ui/demo] [--empty] [--unlock-delay 2] [--fail-first]

It builds its own throwaway store from eval/search_targets.jsonl (hand-written, nothing real), never touches the
real history or key, and refuses any folder it didn't create itself. Copy goes to an in-memory list, not the
Windows clipboard. The fake unlock lives in this script only: `clipmind ui` has no such option.
"""

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from clipmind import config, keys
from clipmind.embed import Embedder
from clipmind.store import Store
from clipmind.ui_server import Session, UiServer

ROOT = Path(__file__).resolve().parents[1]
SENTINEL = ".clipmind-ui-demo"
EXTRA = [  # a few shapes the eval targets lack: multi-line code, a long note
    "def chunks(xs, n):\n    return [xs[i:i + n] for i in range(0, len(xs), n)]",
    "Meeting notes: " + "the quarterly review covers hiring, the reading list and the offsite budget. " * 14,
]


def demo_dir(arg: str) -> Path:
    folder = Path(arg).resolve()
    real = config.data_dir().resolve()
    if folder == real or real in folder.parents or folder in real.parents:
        sys.exit(f"Refusing: {folder} is (or contains) the real clipmind data folder.")
    if folder.exists() and not (folder / SENTINEL).exists():
        sys.exit(f"Refusing: {folder} exists and wasn't created by this script. Pick a new folder.")
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    (folder / SENTINEL).write_text("throwaway store for scripts/ui_demo.py\n", encoding="utf-8")
    return folder


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--fake-unlock", action="store_true", required=True, help="required: this script never uses Hello")
    ap.add_argument("--dir", default="D:/tmp-ui/demo")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--empty", action="store_true", help="no clips, to see the empty state")
    ap.add_argument("--unlock-delay", type=float, default=0.0, help="seconds the fake Hello prompt takes")
    ap.add_argument("--fail-first", action="store_true", help="the first unlock is cancelled")
    ap.add_argument("--idle-seconds", type=float, default=600)
    args = ap.parse_args()

    folder = demo_dir(args.dir)
    cfg = config.load()
    embedder = Embedder(config.data_dir() / "models" / cfg["model"])  # model weights only, no history
    priv = X25519PrivateKey.generate()
    store = Store(str(folder / "history.db"), priv.public_key())
    if not args.empty:
        texts = [json.loads(line)["text"] for line in (ROOT / "eval" / "search_targets.jsonl").read_text(
            encoding="utf-8").splitlines()][:40] + EXTRA
        now = time.time()
        for i, text in enumerate(texts):
            store.add(text, embedder.embed(text).astype("float16").tobytes(), now=now - (len(texts) - i) * 37 * 60)
    calls = []

    def fake_unlock():
        calls.append(1)
        time.sleep(args.unlock_delay)
        if args.fail_first and len(calls) == 1:
            raise keys.UnlockFailed("Windows Hello didn't sign (USER_CANCELED)")
        return priv

    copied: list[str] = []
    session = Session(store, embedder, fake_unlock, args.idle_seconds, lambda text, private: copied.append(text))
    server = UiServer(session, args.port)
    print(f"demo store: {folder}\n{server.url}", flush=True)
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
