"""Starting the dashboard and opening the browser."""
from __future__ import annotations

import socket
import threading
import webbrowser
from typing import Optional

import httpx
import uvicorn

from stackbom import __version__
from stackbom.store import Store
from stackbom.web.server import create_app

HOST = "127.0.0.1"
PORT = 8420


def _free(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex((HOST, port)) != 0


def _running_version(port: int) -> Optional[str]:
    """The version of the StackBOM on this port; "" if it is too old to say; None if it is another program."""
    try:
        answer = httpx.get(f"http://{HOST}:{port}/api/ping", timeout=2, trust_env=False).json()
    except (httpx.HTTPError, ValueError):
        return None
    return str(answer.get("version", "")) if isinstance(answer, dict) and answer.get("app") == "stackbom" else None


def serve(port: Optional[int] = None, browser: bool = True) -> int:
    wanted = port or PORT
    if not _free(wanted):
        running = _running_version(wanted)
        if running is not None and running != __version__:
            shown = "".join(c for c in running if c.isalnum() or c in ".+-")[:30]
            print(f"stackbom: {'version ' + shown if shown else 'an older version'} is still running at http://{HOST}:{wanted}\n"
                  f"To use version {__version__}, press Ctrl+C in the window where the other one runs, then start StackBOM again.")
            return 2
        if running is not None:
            print(f"StackBOM is already running: http://{HOST}:{wanted}")
            if browser:
                webbrowser.open(f"http://{HOST}:{wanted}")
            return 0
        if port:
            print(f"stackbom: port {port} is in use by another program. Choose a different one with --port.")
            return 2
        wanted = next((p for p in range(PORT + 1, PORT + 20) if _free(p)), 0)
        if not wanted:
            print("stackbom: no free port found. Choose one with --port.")
            return 2
    app = create_app(Store())
    address = f"http://{HOST}:{wanted}"
    print(f"StackBOM dashboard: {address}\nKeep this window open. Press Ctrl+C to stop.")
    server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=wanted, log_level="warning", server_header=False))
    if browser:
        threading.Timer(1.0, webbrowser.open, (address,)).start()
    server.run()
    return 0
