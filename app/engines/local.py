"""Local engine: Chatterbox zero-shot voice cloning, fully offline after the first model download.

Speed notes (measured on a Ryzen 7 5700X + Arc B580, seconds of compute per second of audio):
  standard model, CPU   ~5.5
  turbo model, CPU      ~2.0
  turbo model, Arc GPU  ~1.2
So the default is the turbo model on the best device available.

The model runs in one of two places (see local_worker.py): inside this process when Chatterbox is
installed alongside the app, otherwise in a worker started with the offline engine add-on's Python.
"""
import atexit
import ctypes
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from .. import addon, audio, config
from .base import Engine, EngineError

WORKER = Path(__file__).with_name("local_worker.py")
if config.FROZEN:
    WORKER = config.ROOT / "worker" / "local_worker.py"

INSTALL_HINT = "Not installed. Use “Install offline engine” at the top of the window."


class LocalEngine(Engine):
    id = "local"
    label = "Local (Chatterbox, offline)"
    max_chars = 280  # Chatterbox drifts on long inputs; keep chunks to a few sentences
    chunk_gap = 0.12

    def __init__(self):
        self._turbo = config.env("LOCAL_MODEL", "turbo").lower() != "standard"
        self._device = ""
        self._box = None  # in-process model
        self._proc: subprocess.Popen | None = None  # add-on worker
        self._lock = threading.Lock()
        atexit.register(self.stop)

    @staticmethod
    def _in_process() -> bool:
        return importlib.util.find_spec("chatterbox") is not None

    def status(self) -> dict:
        kind = "turbo" if self._turbo else "standard"
        where = f"loaded on {self._device}" if self._device else "loads on first use"
        if self._in_process():
            return {"available": True, "detail": f"Installed, {kind} model, {where}."}
        state = addon.status()
        if state["state"] == "ready":
            return {"available": True, "detail": f"Installed, {kind} model, {where}.", "addon": state}
        detail = {"installing": "Installing…", "error": "The install failed. Try again."}.get(state["state"], INSTALL_HINT)
        return {"available": False, "detail": detail, "addon": state}

    # ---------- add-on worker ----------

    def _start(self) -> subprocess.Popen:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        if not addon.installed():
            raise EngineError("The offline engine is not installed. " + INSTALL_HINT)
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"}
        env.setdefault("NUMBA_CACHE_DIR", str(addon.home() / "numba"))
        for name in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"):
            env.pop(name, None)
        # In the packaged app stderr is the log file; a console-less process has no real handle otherwise.
        log = sys.stderr if getattr(sys.stderr, "fileno", None) else None
        try:
            log_handle = log.fileno() if log else subprocess.DEVNULL
        except (OSError, ValueError):
            log_handle = subprocess.DEVNULL
        restore = _clear_dll_directory()
        try:
            self._proc = subprocess.Popen(
                [str(addon.python()), "-u", str(WORKER)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log_handle, env=env,
                text=True, encoding="utf-8", bufsize=1, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        finally:
            restore()
        return self._proc

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            try:
                proc.stdin.close()  # the worker exits when its input ends
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()

    def _ask_worker(self, reference: Path, text: str, expressiveness: float):
        proc = self._start()
        with tempfile.TemporaryDirectory(prefix="voiceover-") as tmp:
            out = Path(tmp) / "chunk.wav"
            request = {"reference": str(reference), "text": text, "expressiveness": expressiveness, "out": str(out)}
            try:
                proc.stdin.write(json.dumps(request) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
            except OSError:
                line = ""
            if not line:
                self.stop()
                raise EngineError("The offline engine stopped unexpectedly. Try again; details are in app.log.")
            answer = json.loads(line)
            if not answer["ok"]:
                raise EngineError(answer["error"]) if answer.get("user") else RuntimeError(answer["error"])
            self._device = answer.get("device", "")
            return audio.read(out)

    # ---------- in-process ----------

    def _ask_here(self, reference: Path, text: str, expressiveness: float):
        from . import local_worker

        if self._box is None:
            self._box = local_worker.Chatterbox()
        try:
            data, rate = self._box.generate(reference, text, expressiveness)
        except local_worker.UserError as e:
            raise EngineError(str(e)) from e
        self._device = self._box.device
        return data, rate

    def synthesize(self, voice, voice_dir, text, settings, previous_text="", next_text=""):
        reference = voice_dir / "ref.wav"
        if not reference.exists():
            raise EngineError("This voice has no samples yet.")
        expressiveness = float(settings.get("expressiveness", 0.5))
        with self._lock:
            ask = self._ask_here if self._in_process() else self._ask_worker
            data, rate = ask(reference, text, expressiveness)
        # Chatterbox has no pace control, so speed is applied to the finished audio.
        speed = min(1.2, max(0.7, float(settings.get("speed", 1.0))))
        return audio.stretch(data, rate, speed), rate


def _clear_dll_directory():
    """The packaged app points Windows' DLL search at its own folder, and child processes inherit
    that. The add-on's Python must load its own DLLs, so lift it while the worker starts."""
    if not (config.FROZEN and os.name == "nt"):
        return lambda: None
    kernel32 = ctypes.windll.kernel32
    size = kernel32.GetDllDirectoryW(0, None)
    buffer = ctypes.create_unicode_buffer(max(size, 1))
    if size:
        kernel32.GetDllDirectoryW(size, buffer)
    kernel32.SetDllDirectoryW(None)
    return lambda: kernel32.SetDllDirectoryW(buffer.value) if size else None
