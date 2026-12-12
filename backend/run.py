import multiprocessing
import os
import socket
import sys
from contextlib import suppress

import uvicorn


DEFAULT_API_PORT = 8765
API_PORT_ENV = "AUDUX_API_PORT"


def _api_port_from_env() -> int:
    raw = os.getenv(API_PORT_ENV, "").strip()

    if not raw:
        return DEFAULT_API_PORT

    try:
        port = int(raw)
    except Exception:
        return DEFAULT_API_PORT

    if 0 <= port <= 65535:
        return port

    return DEFAULT_API_PORT


def _bind_api_listener(port: int) -> socket.socket:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        listener.bind(("127.0.0.1", port))
        listener.listen(2048)
    except Exception:
        listener.close()
        raise
    return listener


def main():
    if "--mcp" in sys.argv[1:]:
        from app.mcp_server import serve_stdio

        serve_stdio()
        return
    listener = _bind_api_listener(_api_port_from_env())
    port = int(listener.getsockname()[1])
    print(f"Audux development API: http://127.0.0.1:{port}", flush=True)
    config = uvicorn.Config(
        "app.main:app",
        host="127.0.0.1",
        port=port,
        reload=False,
        log_level="info",
        access_log=False,
    )
    server = uvicorn.Server(config)
    try:
        server.run(sockets=[listener])
    finally:
        with suppress(OSError):
            listener.close()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
