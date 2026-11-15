import os
import sys
from pathlib import Path

from dotenv import load_dotenv

FROZEN = getattr(sys, "frozen", False)  # True inside the packaged desktop app

if FROZEN:
    # Bundled read-only files live in PyInstaller's unpack folder; anything the user owns
    # (voices, projects, exports, .env, log) lives in Documents so it survives app updates.
    ROOT = Path(sys._MEIPASS)
    documents = Path.home() / "Documents"
    HOME = (documents if documents.is_dir() else Path.home()) / "Voiceover Studio"
    HOME.mkdir(parents=True, exist_ok=True)
    load_dotenv(HOME / ".env")
    load_dotenv(Path(sys.executable).parent / ".env")
    default_data = HOME
else:
    ROOT = Path(__file__).resolve().parent.parent
    HOME = ROOT
    load_dotenv(ROOT / ".env")
    default_data = ROOT / "data"

DATA = Path(os.environ.get("VOICEOVER_DATA", default_data))
VOICES = DATA / "voices"
PROJECTS = DATA / "projects"
STATIC = ROOT / "static"

EXPORT_RATE = 48_000  # standard for video timelines


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()
