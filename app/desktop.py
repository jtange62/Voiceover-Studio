"""Desktop entry point: runs the server in-process and shows it in a native window."""
import multiprocessing
import os
import socket
import sys
import threading
import time

PREFERRED_PORT = 8321


def _redirect_output(log_path) -> None:
    """A windowed .exe has no console: sys.stdout is None, which breaks logging and progress bars."""
    log = open(log_path, "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = log


def _free_port() -> int:
    for port in (PREFERRED_PORT, 0):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    raise RuntimeError("No free port.")


def main() -> None:
    multiprocessing.freeze_support()
    from app import config

    if config.FROZEN or sys.stdout is None:
        _redirect_output(config.HOME / "app.log")
    # librosa's numba cache cannot be written inside the app bundle.
    os.environ.setdefault("NUMBA_CACHE_DIR", str(config.HOME / "cache" / "numba"))

    import uvicorn
    import webview

    from app.main import app

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None))
    threading.Thread(target=server.run, name="server", daemon=True).start()
    deadline = time.time() + 30
    while not server.started:
        if time.time() > deadline:
            raise RuntimeError("The app's server did not start.")
        time.sleep(0.05)

    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.create_window(
        "Voiceover Studio",
        f"http://127.0.0.1:{port}",
        width=1320,
        height=880,
        min_size=(900, 600),
    )
    # Not private: keeps "last opened project" and the microphone permission between runs.
    webview.start(private_mode=False, storage_path=str(config.HOME / "cache" / "webview"))
    server.should_exit = True


if __name__ == "__main__":
    main()
