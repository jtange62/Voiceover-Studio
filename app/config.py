import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATA = Path(os.environ.get("VOICEOVER_DATA", ROOT / "data"))
VOICES = DATA / "voices"
PROJECTS = DATA / "projects"
STATIC = ROOT / "static"

EXPORT_RATE = 48_000  # standard for video timelines


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()
