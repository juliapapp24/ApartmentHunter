"""Start Apartment Hunter: python -m apthunter [--port 8765] [--no-browser]"""
from __future__ import annotations

import argparse
import logging
import socket
import sys
import threading
import webbrowser

from . import __version__, config, db
from .refresh import AutoRefresher


def _free_port(preferred: int) -> int:
    for port in list(range(preferred, preferred + 20)) + [0]:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    return preferred


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="apthunter", description="Apartment Hunter - Brooklyn & Queens rentals")
    ap.add_argument("--port", type=int, default=config.DEFAULT_PORT)
    ap.add_argument("--no-browser", action="store_true", help="don't open the web page automatically")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args(argv)

    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(config.DATA_DIR / "apthunter.log", encoding="utf-8")],
    )
    logging.getLogger("werkzeug").setLevel(logging.WARNING)

    with db.session():
        pass  # create the database on first run

    from .server import App

    app = App()
    AutoRefresher(app.refresh).start()
    port = _free_port(args.port)
    url = f"http://127.0.0.1:{port}/"
    print(f"\n  {config.APP_NAME} {__version__} is running at {url}\n  (leave this window open; press Ctrl+C to quit)\n",
          flush=True)
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    try:
        app.flask.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False, debug=False)
    finally:
        app.refresh.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
