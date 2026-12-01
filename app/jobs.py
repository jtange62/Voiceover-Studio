"""One background worker narrates queued paragraphs, one at a time."""
import queue
import threading
import traceback

from . import audio, store
from .engines import ENGINES, EngineError
from .script import chunk_text

_queue: "queue.Queue[tuple[str, str]]" = queue.Queue()
_started = False


def start() -> None:
    global _started
    if _started:
        return
    _started = True
    # Anything left mid-flight by a previous run goes back to rest.
    with store.LOCK:
        for project in store.list_projects():
            busy = [s for s in project["sections"] if s["status"] in ("queued", "generating")]
            for section in busy:
                store.settle(section, project["id"])
            if busy:
                store.save_project(project)
    threading.Thread(target=_run, name="narration-worker", daemon=True).start()


def enqueue(project: dict, section_ids: list[str]) -> int:
    """Mark sections queued (caller holds store.LOCK and saves the project)."""
    count = 0
    for section in project["sections"]:
        if section["id"] in section_ids and section["status"] not in ("queued", "generating"):
            section.update(status="queued", progress=0.0, error="")
            _queue.put((project["id"], section["id"]))
            count += 1
    return count


def _find(project: dict, section_id: str) -> dict | None:
    return next((s for s in project["sections"] if s["id"] == section_id), None)


def _update(project_id: str, section_id: str, **fields) -> None:
    with store.LOCK:
        try:
            project = store.get_project(project_id)
        except store.NotFound:
            return
        section = _find(project, section_id)
        if section:
            section.update(fields)
            store.save_project(project)


def _narrate(project_id: str, section_id: str) -> None:
    with store.LOCK:
        project = store.get_project(project_id)
        section = _find(project, section_id)
        if not section or section["status"] != "queued":
            return  # cancelled, or removed by a script edit
        section["status"] = "generating"
        store.save_project(project)
        text = section["text"]
        engine = ENGINES.get(project["engine"])
        gen = {"engine": project["engine"], "voice_id": project["voice_id"], "settings": dict(project["settings"])}
        if engine is None:
            raise EngineError("Unknown engine.")
        if not project["voice_id"]:
            raise EngineError("Pick a voice for this project first.")
        try:
            voice = store.get_voice(project["voice_id"])
        except store.NotFound as e:
            raise EngineError("The voice for this project no longer exists.") from e
        if voice.get("linked") and project["engine"] != "elevenlabs":
            raise EngineError("This is an ElevenLabs voice, so it only works with the ElevenLabs engine.")

    chunks = chunk_text(text, engine.max_chars)
    pieces, rate = [], 0
    cloud_id = voice.get("elevenlabs_voice_id")
    for i, chunk in enumerate(chunks):
        data, rate = engine.synthesize(
            voice,
            store.voice_dir(voice["id"]),
            chunk,
            gen["settings"],
            previous_text=" ".join(chunks[:i]),
            next_text=" ".join(chunks[i + 1 :]),
        )
        pieces.append(audio.trim_edges(data, rate))
        if voice.get("elevenlabs_voice_id") != cloud_id:
            cloud_id = voice["elevenlabs_voice_id"]
            with store.LOCK:
                current = store.get_voice(voice["id"])
                current["elevenlabs_voice_id"] = cloud_id
                store.save_voice(current)
        _update(project_id, section_id, progress=(i + 1) / len(chunks))

    joined, durations = audio.join(pieces, rate, engine.chunk_gap)
    with store.LOCK:
        project = store.get_project(project_id)
        section = _find(project, section_id)
        if not section:
            return
        audio.write_wav(store.section_audio(project_id, section_id), joined, rate)
        section.update(
            status="done",
            progress=1.0,
            error="",
            duration=round(joined.size / rate, 2),
            chunks=[{"text": t, "duration": d} for t, d in zip(chunks, durations)],
            gap=engine.chunk_gap,
            gen=gen,
        )
        store.save_project(project)


def _run() -> None:
    while True:
        project_id, section_id = _queue.get()
        try:
            _narrate(project_id, section_id)
        except store.NotFound:
            pass  # project deleted while queued
        except EngineError as e:
            _update(project_id, section_id, status="error", error=str(e), progress=0.0)
        except Exception as e:
            traceback.print_exc()
            _update(project_id, section_id, status="error", error=f"{type(e).__name__}: {e}", progress=0.0)
