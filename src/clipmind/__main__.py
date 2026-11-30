import argparse
import sys

from clipmind import __version__


def status() -> int:
    from clipmind import config, keys, win32

    cfg = config.load()
    data = config.data_dir()
    db = data / "history.db"
    model = data / "models" / cfg["model"] / "model.safetensors"
    print(f"data folder : {data}")
    print(f"history     : {'present' if db.exists() else 'none yet'} (encrypted; item count needs no unlock)")
    if db.exists():
        import sqlite3

        con = sqlite3.connect(db)
        (count,) = con.execute("SELECT COUNT(*) FROM items").fetchone()
        con.close()
        print(f"items       : {count}")
    print(f"key         : {'set up' if keys.public_key() else 'not set up'} (Credential Manager, Hello-wrapped)")
    print(f"model       : {'ok' if model.exists() else 'missing: python scripts/fetch_model.py'} ({cfg['model']})")
    print(f"hotkey      : {cfg['hotkey']}")
    for w in win32.windows_history_warnings():
        print(f"warning     : {w}: it keeps every copy, unfiltered")
    return 0


def wipe(yes: bool) -> int:
    from clipmind import config, keys, win32

    if not win32.single_instance():
        print("clipmind is running. Use 'Wipe all history' in its tray menu, or quit it first.")
        return 1
    if not yes and input("Delete ALL clipboard history and its keys? This can't be undone. [y/N] ").lower() != "y":
        print("Nothing deleted.")
        return 1
    db = config.data_dir() / "history.db"
    if db.exists():
        import sqlite3

        con = sqlite3.connect(db)
        con.execute("PRAGMA secure_delete=ON")
        with con:
            con.execute("DELETE FROM items")
        con.execute("VACUUM")
        con.close()
    keys.destroy()
    print("History and keys deleted.")
    return 0


def autostart(on: bool) -> int:
    from pathlib import Path

    from clipmind import win32

    pythonw = Path(sys.executable).with_name("pythonw.exe")
    win32.set_autostart(f'"{pythonw}" -m clipmind run' if on else None)
    print(f"autostart {'on' if on else 'off'}")
    return 0


def ui(port: int, no_open: bool, demo: bool = False) -> int:
    import os

    from clipmind import config, keys, win32
    from clipmind.embed import Embedder
    from clipmind.store import Store
    from clipmind.ui_server import Session, UiServer

    cfg = config.load()
    public = None if demo else keys.public_key()
    model = config.data_dir() / "models" / cfg["model"]  # model weights only; demo never opens history.db
    if public is None and not demo:
        print("No history yet. Run 'clipmind run' once to set up the key, or look around with 'clipmind ui --demo'.")
        return 1
    if not (model / "model.safetensors").exists():
        print(f"Model not found in {model}.\nRun once: python scripts/fetch_model.py {cfg['model']}")
        return 1
    win32.harden_process()
    store = None
    if not demo:
        store = Store(str(config.data_dir() / "history.db"), public, ttl_hours=cfg["ttl_days"] * 24,
                      max_items=cfg["max_items"])
        store.expire()
    session = Session(store, Embedder(model), keys.unlock, cfg["idle_lock_minutes"] * 60, win32.set_text)
    if demo:
        session.start_demo()
    server = UiServer(session, port)
    gate = "Demo data in a temp folder that is deleted on exit" if demo else "Locked until Windows Hello"
    print(f"clipmind ui: {server.url}\nLoopback only. {gate}; locks and exits after "
          f"{cfg['idle_lock_minutes']} minutes idle. Ctrl+C stops it.")
    if not no_open:
        os.startfile(server.url)  # noqa: S606 - opens the default browser on our own loopback URL
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    finally:
        if store is not None:
            store.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="clipmind", description="Private clipboard history for Windows.")
    parser.add_argument("--version", action="version", version=f"clipmind {__version__}")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("run", help="start clipmind (default)")
    sub.add_parser("status", help="show setup and warnings")
    w = sub.add_parser("wipe", help="delete all history and keys")
    w.add_argument("--yes", action="store_true", help="don't ask")
    a = sub.add_parser("autostart", help="start clipmind when you sign in")
    a.add_argument("state", choices=["on", "off"])
    u = sub.add_parser("ui", help="browse history in your browser (loopback only, Windows Hello unlock)")
    u.add_argument("--port", type=int, default=0, help="port on 127.0.0.1 (default: a free one)")
    u.add_argument("--no-open", action="store_true", help="print the URL, don't open the browser")
    u.add_argument("--demo", action="store_true", help="made-up clips in a temp store, no Hello, deleted on exit")
    args = parser.parse_args(argv)
    if args.cmd == "ui":
        return ui(args.port, args.no_open, args.demo)
    if args.cmd == "status":
        return status()
    if args.cmd == "wipe":
        return wipe(args.yes)
    if args.cmd == "autostart":
        return autostart(args.state == "on")
    from clipmind.app import run

    return run()


if __name__ == "__main__":
    sys.exit(main())
