"""File-backed storage: one folder per voice and per project under data/."""
import json
import os
import shutil
import threading
import time
import uuid
from pathlib import Path

import numpy as np

from . import audio
from .config import PROJECTS, VOICES
from .script import split_sections

# Every read-modify-write of a voice or project happens under this lock.
LOCK = threading.RLock()

REFERENCE_SECONDS = 30
DEFAULT_SETTINGS = {"expressiveness": 0.5, "speed": 1.0}


class NotFound(Exception):
    pass


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise NotFound(path.parent.name) from e


def _write(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _list(root: Path, filename: str) -> list[dict]:
    if not root.exists():
        return []
    items = [_read(p) for p in root.glob(f"*/{filename}")]
    return sorted(items, key=lambda x: x["created"])


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


# ---------- voices ----------

def voice_dir(voice_id: str) -> Path:
    return VOICES / voice_id


def list_voices() -> list[dict]:
    return _list(VOICES, "voice.json")


def get_voice(voice_id: str) -> dict:
    return _read(voice_dir(voice_id) / "voice.json")


def save_voice(voice: dict) -> None:
    _write(voice_dir(voice["id"]) / "voice.json", voice)


def create_voice(name: str, speaker_name: str) -> dict:
    voice = {
        "id": uuid.uuid4().hex[:10],
        "name": name,
        "created": _now(),
        "consent": {"speaker_name": speaker_name, "attested_at": _now()},
        "samples": [],
        "sample_seconds": 0.0,
        "elevenlabs_voice_id": None,
    }
    save_voice(voice)
    return voice


def link_voice(cloud: dict) -> dict:
    """A voice that already exists in the ElevenLabs account. It has no samples of its own."""
    voice = {
        "id": uuid.uuid4().hex[:10],
        "name": cloud["name"],
        "created": _now(),
        "linked": True,
        "category": cloud.get("category", ""),
        "traits": cloud.get("traits", ""),
        "preview_url": cloud.get("preview_url", ""),
        "consent": None,
        "samples": [],
        "sample_seconds": 0.0,
        "elevenlabs_voice_id": cloud["voice_id"],
    }
    save_voice(voice)
    return voice


def add_sample(voice: dict, raw: bytes) -> None:
    """Validate an uploaded clip, store it as mono WAV and rebuild the reference clip."""
    try:
        data, rate = audio.read(raw)
    except Exception as e:  # soundfile raises several unrelated types
        raise ValueError("Could not read that audio file.") from e
    if data.size / rate < 1.0:
        raise ValueError("Each sample must be at least 1 second long.")
    data = audio.normalize_peak(audio.trim_edges(data, rate), -1.0)

    samples = voice_dir(voice["id"]) / "samples"
    name = f"sample_{len(voice['samples']) + 1:02}.wav"
    audio.write_wav(samples / name, data, rate)
    voice["samples"].append(name)
    voice["sample_seconds"] = round(voice["sample_seconds"] + data.size / rate, 1)
    voice["elevenlabs_voice_id"] = None  # cloud clone is rebuilt from the new sample set
    _build_reference(voice)
    save_voice(voice)


def _build_reference(voice: dict) -> None:
    """The local engine conditions on one clip: join samples up to REFERENCE_SECONDS."""
    rate = 24_000
    pieces: list[np.ndarray] = []
    budget = REFERENCE_SECONDS * rate
    for name in voice["samples"]:
        if budget <= 0:
            break
        data, sr = audio.read(voice_dir(voice["id"]) / "samples" / name)
        data = audio.resample(data, sr, rate)[:budget]
        pieces.append(data)
        budget -= data.size
    joined, _ = audio.join(pieces, rate, gap=0.3)
    audio.write_wav(voice_dir(voice["id"]) / "ref.wav", joined, rate)


def delete_voice(voice_id: str) -> None:
    shutil.rmtree(voice_dir(voice_id), ignore_errors=True)


# ---------- projects ----------

def project_dir(project_id: str) -> Path:
    return PROJECTS / project_id


def section_audio(project_id: str, section_id: str) -> Path:
    return project_dir(project_id) / "audio" / f"{section_id}.wav"


def list_projects() -> list[dict]:
    return _list(PROJECTS, "project.json")


def get_project(project_id: str) -> dict:
    return _read(project_dir(project_id) / "project.json")


def save_project(project: dict) -> None:
    project["updated"] = _now()
    _write(project_dir(project["id"]) / "project.json", project)


def create_project(title: str) -> dict:
    project = {
        "id": uuid.uuid4().hex[:10],
        "title": title,
        "created": _now(),
        "script": "",
        "voice_id": None,
        "engine": "elevenlabs",
        "settings": dict(DEFAULT_SETTINGS),
        "sections": [],
    }
    save_project(project)
    return project


def delete_project(project_id: str) -> None:
    shutil.rmtree(project_dir(project_id), ignore_errors=True)


def apply_script(project: dict, script: str) -> None:
    """Re-split the script, keeping audio for paragraphs whose text did not change."""
    old = {s["id"]: s for s in project["sections"]}
    sections = []
    for fresh in split_sections(script):
        kept = old.pop(fresh["id"], None)
        base = {"status": "idle", "progress": 0.0, "duration": 0.0, "chunks": [], "error": "", "gen": None}
        sections.append({**base, **(kept or {}), **fresh})
    for orphan in old:
        section_audio(project["id"], orphan).unlink(missing_ok=True)
    project["script"] = script
    project["sections"] = sections


def settle(section: dict, project_id: str) -> None:
    """Return a queued/generating section to its resting state."""
    has_audio = section.get("gen") and section_audio(project_id, section["id"]).exists()
    section["status"] = "done" if has_audio else "idle"
    section["progress"] = 0.0


def is_stale(project: dict, section: dict) -> bool:
    gen = section.get("gen")
    if section["status"] != "done" or not gen:
        return False
    return (
        gen["engine"] != project["engine"]
        or gen["voice_id"] != project["voice_id"]
        or gen["settings"] != project["settings"]
    )
