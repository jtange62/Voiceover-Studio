"""Stitch narrated paragraphs into one track plus captions."""
import re

import numpy as np

from . import audio, store
from .config import EXPORT_RATE

PARAGRAPH_PAUSE = 0.55
HEADING_PAUSE = 1.0


def slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "narration"


def export(project: dict) -> dict:
    """Write WAV, MP3 and SRT into the project's exports folder. All sections must be done."""
    missing = [s for s in project["sections"] if s["status"] != "done"]
    if not project["sections"]:
        raise ValueError("The script is empty.")
    if missing:
        raise ValueError(f"{len(missing)} paragraph(s) are not narrated yet.")

    parts: list[np.ndarray] = []
    cues: list[tuple[float, float, str]] = []
    t = 0.0
    for i, section in enumerate(project["sections"]):
        if i:
            pause = HEADING_PAUSE if section["starts_heading"] else PARAGRAPH_PAUSE
            parts.append(audio.silence(pause, EXPORT_RATE))
            t += pause
        data, rate = audio.read(store.section_audio(project["id"], section["id"]))
        data = audio.resample(data, rate, EXPORT_RATE)
        parts.append(data)
        offset = t
        for chunk in section["chunks"]:
            cues += audio.sentence_cues(chunk["text"], offset, chunk["duration"])
            offset += chunk["duration"] + section.get("gap", 0.0)
        t += data.size / EXPORT_RATE

    track = audio.normalize_peak(np.concatenate(parts), -1.0)
    out = store.project_dir(project["id"]) / "exports"
    name = slug(project["title"])
    audio.write_wav(out / f"{name}.wav", track, EXPORT_RATE)
    audio.write_mp3(out / f"{name}.mp3", track, EXPORT_RATE)
    (out / f"{name}.srt").write_text(audio.to_srt(cues), encoding="utf-8")
    return {
        "duration": round(track.size / EXPORT_RATE, 1),
        "files": [f"{name}.wav", f"{name}.mp3", f"{name}.srt"],
        "folder": str(out),
    }
