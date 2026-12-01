"""The offline engine add-on: PyTorch and Chatterbox in their own Python, installed on demand.

The desktop app ships without them (they are several GB). When the user asks for the offline
engine, the bundled `uv` creates a Python environment under the user's local app data and installs
the pinned packages into it. The local engine then runs its worker with that Python.
"""
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import config

TORCH = "2.6.0"
# Which PyTorch build to fetch. "cpu" works everywhere and is by far the smallest download.
TORCH_INDEX = {
    "cuda": "https://download.pytorch.org/whl/cu124",  # NVIDIA
    "xpu": "https://download.pytorch.org/whl/xpu",  # Intel Arc
    "cpu": "https://download.pytorch.org/whl/cpu",
}
CONSTRAINTS = Path(__file__).with_name("local-constraints.txt")
if config.FROZEN:
    CONSTRAINTS = config.ROOT / "worker" / "local-constraints.txt"

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_lock = threading.Lock()
_job = {"state": "idle", "step": "", "detail": "", "error": "", "started": 0.0}


def home() -> Path:
    override = os.environ.get("VOICEOVER_ADDON_DIR")
    if override:
        return Path(override)
    # Not in Documents: this is several GB of program files, not something to back up or sync.
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "Voiceover Studio" / "local-engine"


def python() -> Path:
    venv = home() / "venv"
    return venv / "Scripts" / "python.exe" if os.name == "nt" else venv / "bin" / "python"


def _marker() -> Path:
    return home() / "installed.json"


def installed() -> bool:
    return _marker().is_file() and python().is_file()


def uv() -> str | None:
    bundled = config.ROOT / "bin" / ("uv.exe" if os.name == "nt" else "uv")
    return str(bundled) if bundled.is_file() else shutil.which("uv")


def detect_variant() -> str:
    choice = config.env("LOCAL_TORCH").lower()
    if choice in TORCH_INDEX:
        return choice
    if os.name != "nt":
        return "cpu"
    try:
        names = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_VideoController).Name"],
            capture_output=True, text=True, timeout=30, creationflags=_NO_WINDOW,
        ).stdout.lower()
    except (OSError, subprocess.SubprocessError):
        return "cpu"
    if "nvidia" in names:
        return "cuda"
    if "intel" in names and "arc" in names:
        return "xpu"
    return "cpu"


def status() -> dict:
    with _lock:
        job = dict(_job)
    if job["state"] == "installing":
        return {"state": "installing", "step": job["step"], "detail": job["detail"],
                "seconds": int(time.time() - job["started"])}
    if installed():
        info = json.loads(_marker().read_text(encoding="utf-8"))
        return {"state": "ready", "variant": info.get("variant", ""), "torch": info.get("torch", "")}
    if job["state"] == "error":
        return {"state": "error", "error": job["error"]}
    return {"state": "absent", "can_install": uv() is not None}


def _set(**fields) -> None:
    with _lock:
        _job.update(fields)


def _run(step: str, command: list[str], env: dict) -> str:
    """Run one install step, mirroring its output to the log. Returns the output."""
    _set(step=step, detail="")
    print(f"[offline engine] {step}: {' '.join(command)}", flush=True)
    proc = subprocess.Popen(
        command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace", creationflags=_NO_WINDOW,
    )
    lines = []
    for line in proc.stdout:
        line = line.rstrip()
        if line:
            lines.append(line)
            print(f"[offline engine] {line}", flush=True)
            _set(detail=line[:200])
    if proc.wait() != 0:
        raise RuntimeError(f"{step} failed: " + " | ".join(lines[-4:])[:600])
    return "\n".join(lines)


def _install() -> None:
    tool, root, py = uv(), home(), str(python())
    variant = detect_variant()
    root.mkdir(parents=True, exist_ok=True)
    _marker().unlink(missing_ok=True)
    # Keep uv's downloads and its Python inside the add-on folder, so removing that folder removes everything.
    env = {**os.environ, "UV_CACHE_DIR": str(root / "cache"), "UV_PYTHON_INSTALL_DIR": str(root / "python"),
           "UV_NO_PROGRESS": "1", "PYTHONUTF8": "1"}
    for name in ("VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME", "UV_PROJECT_ENVIRONMENT"):
        env.pop(name, None)

    _run("Setting up Python", [tool, "venv", "--python", "3.12", "--python-preference", "only-managed",
                               "--clear", str(root / "venv")], env)
    _run("Downloading PyTorch (the largest part)",
         [tool, "pip", "install", "--python", py, f"torch=={TORCH}", f"torchaudio=={TORCH}",
          "--index-url", TORCH_INDEX[variant]], env)
    _run("Installing the voice model libraries",
         [tool, "pip", "install", "--python", py, "chatterbox-tts", "setuptools<81", "-c", str(CONSTRAINTS)], env)
    version = _run("Checking the install", [py, "-c", "import chatterbox, torch; print(torch.__version__)"], env)
    version = version.splitlines()[-1].strip()
    if {"cuda": "+cu", "xpu": "+xpu", "cpu": ""}[variant] not in version:
        raise RuntimeError(f"Expected the {variant} build of PyTorch but got {version}.")
    _marker().write_text(json.dumps({"variant": variant, "torch": version, "installed": time.strftime("%Y-%m-%dT%H:%M:%S")}),
                         encoding="utf-8")


def _worker() -> None:
    try:
        _install()
        _set(state="idle", step="", detail="", error="")
    except Exception as e:
        print(f"[offline engine] install failed: {e}", flush=True)
        _set(state="error", error=str(e), step="", detail="")


def install() -> dict:
    """Start installing in the background. Safe to call again while it runs."""
    with _lock:
        if _job["state"] == "installing":
            return {"started": False}
        if uv() is None:
            raise RuntimeError("The installer tool (uv) is missing from this copy of the app.")
        _job.update(state="installing", step="Starting", detail="", error="", started=time.time())
    threading.Thread(target=_worker, name="offline-engine-install", daemon=True).start()
    return {"started": True}
