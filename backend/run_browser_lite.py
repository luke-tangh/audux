import argparse
import multiprocessing
import os
import socket
import threading
import time
import webbrowser
from typing import TYPE_CHECKING

from app.version import APP_VERSION

if TYPE_CHECKING:
    from app.lite_instance import LiteInstance


BROWSER_PORT_ENV = "AUDUX_BROWSER_PORT"
BROWSER_OPEN_ENV = "AUDUX_BROWSER_OPEN"


def _parse_port(raw: str) -> int:
    try:
        port = int(raw)
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected an integer port") from error
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return port


def _requested_port() -> int:
    raw = os.getenv(BROWSER_PORT_ENV, "").strip()
    return _parse_port(raw) if raw else 0


def _should_open_browser() -> bool:
    return os.getenv(BROWSER_OPEN_ENV, "true").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


def _open_browser(url: str) -> None:
    try:
        if webbrowser.open(url, new=2):
            return
    except webbrowser.Error:
        pass
    print(f"Could not open a browser automatically. Open: {url}")


def _serve(instance: "LiteInstance", port: int, open_browser: bool) -> None:
    import uvicorn

    from app.browser_lite import create_browser_lite_app

    def shutdown() -> None:
        server.should_exit = True

    app = create_browser_lite_app(instance.identifier, shutdown)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if os.name == "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen(2048)
        port = int(listener.getsockname()[1])
        url = f"http://127.0.0.1:{port}"
        instance.publish(port)
        config = uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False)
        server = uvicorn.Server(config)

        def announce() -> None:
            while not server.started and not server.should_exit:
                time.sleep(0.05)
            if server.started and not server.should_exit:
                print(f"Open: {url}", flush=True)
                if open_browser:
                    _open_browser(url)

        print("Audux Lite. Keep this terminal open. Press Ctrl+C to stop.", flush=True)
        threading.Thread(target=announce, name="browser-lite-opener", daemon=True).start()
        # Run on the main thread so Uvicorn drains requests and runs lifespan cleanup
        # on signals as well as on a shutdown request from the browser.
        try:
            server.run(sockets=[listener])
        except KeyboardInterrupt:
            return
        if not server.started:
            raise RuntimeError("Audux failed to start")


def _run_browser(port: int, *, open_browser: bool, stop: bool = False) -> None:
    from app.db import APP_DATA_DIR
    from app.lite_instance import lite_instance, stop_instance

    with lite_instance(APP_DATA_DIR) as instance:
        if isinstance(instance, str):
            if stop:
                stop_instance(instance)
                print("Audux Lite is shutting down.")
            else:
                print(f"Audux Lite is already running. Open: {instance}", flush=True)
                if open_browser:
                    _open_browser(instance)
        elif stop:
            print("Audux Lite is not running.")
        else:
            _serve(instance, port, open_browser)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Run Audux Lite on this computer.", allow_abbrev=False
    )
    parser.add_argument("--version", action="version", version=f"Audux Lite {APP_VERSION}")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--stop", action="store_true", help="Stop Lite for this data directory")
    modes.add_argument("--mcp", action="store_true", help="Serve read-only MCP over stdio")
    parser.add_argument("--no-browser", action="store_true", help="Do not open a browser tab")
    parser.add_argument("--port", type=_parse_port, help="Local HTTP port (default: automatic)")
    args = parser.parse_args(argv)

    if (args.mcp or args.stop) and (args.port is not None or args.no_browser):
        parser.error("--mcp and --stop cannot be combined with HTTP options")

    # MCP owns stdout. Do not initialize the browser app, HTTP listener or workers.
    if args.mcp:
        from app.mcp_server import serve_stdio

        serve_stdio()
        return

    try:
        if args.stop:
            _run_browser(0, open_browser=False, stop=True)
            return
        port = args.port if args.port is not None else _requested_port()
        _run_browser(port, open_browser=not args.no_browser and _should_open_browser())
    except argparse.ArgumentTypeError as error:
        parser.error(f"{BROWSER_PORT_ENV}: {error}")
    except (OSError, RuntimeError) as error:
        parser.exit(1, f"Audux Lite: {error}\n")


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
