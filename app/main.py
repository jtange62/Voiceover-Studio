import re
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import export as exporter
from . import addon, config, jobs, store
from .config import STATIC
from .engines import ENGINES, EngineError

LINKED_VOICE_ENGINE = "This is an ElevenLabs voice, so it only works with the ElevenLabs engine. Switch the engine or pick another voice."
MAX_SAMPLE_BYTES = 200 * 1024 * 1024
_SAFE = re.compile(r"^[A-Za-z0-9_.-]+$")


@asynccontextmanager
async def lifespan(_: FastAPI):
    jobs.start()
    yield


app = FastAPI(title="Voiceover Studio", lifespan=lifespan)


def _404(kind: str):
    return HTTPException(404, f"{kind} not found.")


def _project_view(project: dict) -> dict:
    view = dict(project)
    view["sections"] = [{**s, "stale": store.is_stale(project, s)} for s in project["sections"]]
    return view


# ---------- status ----------

@app.get("/api/status")
def status():
    return {"engines": [{"id": e.id, "label": e.label, **e.status()} for e in ENGINES.values()]}


@app.post("/api/engines/local/install")
def install_local_engine():
    """Download the offline engine add-on in the background; progress shows up in /api/status."""
    if ENGINES["local"].status()["available"]:
        return {"started": False}
    try:
        return addon.install()
    except RuntimeError as e:
        raise HTTPException(400, str(e))


# ---------- settings ----------

def _settings() -> dict:
    key = config.env("ELEVENLABS_API_KEY")
    # Never send the key back to the page: the last characters are enough to recognise it.
    return {"elevenlabs": {"has_key": bool(key), "hint": key[-4:] if len(key) >= 12 else ""},
            "file": str(config.ENV_FILE)}


@app.get("/api/settings")
def settings():
    return _settings()


class ApiKey(BaseModel):
    key: str = Field(min_length=1, max_length=300)


@app.put("/api/settings/elevenlabs-key")
def set_elevenlabs_key(body: ApiKey):
    key = body.key.strip()
    if not key or any(c.isspace() for c in key):
        raise HTTPException(400, "That does not look like an API key.")
    try:
        note = ENGINES["elevenlabs"].check_key(key)
    except EngineError as e:
        raise HTTPException(400, str(e))
    config.save_env("ELEVENLABS_API_KEY", key)
    return {**_settings(), "note": note}


@app.delete("/api/settings/elevenlabs-key")
def remove_elevenlabs_key():
    config.save_env("ELEVENLABS_API_KEY", "")
    return _settings()


# ---------- voices ----------

@app.get("/api/voices")
def voices():
    return store.list_voices()


async def _store_samples(voice: dict, files: list[UploadFile]) -> None:
    for upload in files:
        raw = await upload.read()
        if len(raw) > MAX_SAMPLE_BYTES:
            raise HTTPException(413, f"{upload.filename} is too large.")
        try:
            with store.LOCK:
                store.add_sample(voice, raw)
        except ValueError as e:
            raise HTTPException(400, f"{upload.filename}: {e}")


@app.post("/api/voices")
async def create_voice(
    name: str = Form(...),
    speaker_name: str = Form(...),
    consent: bool = Form(False),
    files: list[UploadFile] = File(...),
):
    name, speaker_name = name.strip(), speaker_name.strip()
    if not name or not speaker_name:
        raise HTTPException(400, "Give the voice a name and say whose voice it is.")
    if not consent:
        raise HTTPException(400, "Confirm that the speaker has consented to having their voice cloned.")
    voice = store.create_voice(name, speaker_name)
    try:
        await _store_samples(voice, files)
    except HTTPException:
        store.delete_voice(voice["id"])
        raise
    return voice


def _elevenlabs_voices() -> list[dict]:
    try:
        return ENGINES["elevenlabs"].list_voices()
    except EngineError as e:
        raise HTTPException(502, str(e))


@app.get("/api/elevenlabs/voices")
def elevenlabs_voices():
    """Voices in the ElevenLabs account, each marked with the local voice that already links to it."""
    linked = {v["elevenlabs_voice_id"]: v["id"] for v in store.list_voices() if v.get("linked")}
    return [{**v, "linked_as": linked.get(v["voice_id"])} for v in _elevenlabs_voices()]


class LinkVoice(BaseModel):
    voice_id: str = Field(min_length=1, max_length=100)


@app.post("/api/voices/link")
def link_voice(body: LinkVoice):
    # Name and preview come from ElevenLabs, not the browser, and this confirms the voice is in the account.
    cloud = next((v for v in _elevenlabs_voices() if v["voice_id"] == body.voice_id), None)
    if cloud is None:
        raise HTTPException(404, "That voice is not in your ElevenLabs account.")
    with store.LOCK:
        for voice in store.list_voices():
            if voice.get("linked") and voice["elevenlabs_voice_id"] == body.voice_id:
                return voice
        return store.link_voice(cloud)


@app.post("/api/voices/{voice_id}/samples")
async def add_samples(voice_id: str, files: list[UploadFile] = File(...)):
    try:
        voice = store.get_voice(voice_id)
    except store.NotFound:
        raise _404("Voice")
    if voice.get("linked"):
        raise HTTPException(400, "This is an ElevenLabs voice. It does not use samples.")
    await _store_samples(voice, files)
    return voice


@app.get("/api/voices/{voice_id}/samples/{name}")
def sample(voice_id: str, name: str):
    path = store.voice_dir(voice_id) / "samples" / name
    if not (_SAFE.match(voice_id) and _SAFE.match(name) and path.is_file()):
        raise _404("Sample")
    return FileResponse(path, media_type="audio/wav")


@app.delete("/api/voices/{voice_id}")
def delete_voice(voice_id: str):
    with store.LOCK:
        try:
            voice = store.get_voice(voice_id)
        except store.NotFound:
            raise _404("Voice")
        store.delete_voice(voice_id)
    for engine in ENGINES.values():
        engine.forget_voice(voice)
    return {"ok": True}


# ---------- projects ----------

class NewProject(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class Settings(BaseModel):
    expressiveness: float = Field(0.5, ge=0, le=1)
    speed: float = Field(1.0, ge=0.7, le=1.2)


class ProjectUpdate(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=200)
    script: str | None = None
    voice_id: str | None = None
    engine: str | None = None
    settings: Settings | None = None


class GenerateRequest(BaseModel):
    section_ids: list[str] | None = None  # None = everything missing or out of date


@app.get("/api/projects")
def projects():
    return [{k: p[k] for k in ("id", "title", "created", "updated")} for p in store.list_projects()]


@app.post("/api/projects")
def create_project(body: NewProject):
    return _project_view(store.create_project(body.title.strip()))


def _get_project(project_id: str) -> dict:
    try:
        return store.get_project(project_id)
    except store.NotFound:
        raise _404("Project")


@app.get("/api/projects/{project_id}")
def get_project(project_id: str):
    return _project_view(_get_project(project_id))


@app.put("/api/projects/{project_id}")
def update_project(project_id: str, body: ProjectUpdate):
    with store.LOCK:
        project = _get_project(project_id)
        if body.title is not None:
            project["title"] = body.title.strip()
        if body.engine is not None:
            if body.engine not in ENGINES:
                raise HTTPException(400, "Unknown engine.")
            project["engine"] = body.engine
        if body.voice_id is not None:
            project["voice_id"] = body.voice_id or None
        if body.settings is not None:
            project["settings"] = body.settings.model_dump()
        if body.script is not None and body.script != project["script"]:
            store.apply_script(project, body.script)
        store.save_project(project)
    return _project_view(project)


@app.delete("/api/projects/{project_id}")
def delete_project(project_id: str):
    with store.LOCK:
        _get_project(project_id)
        store.delete_project(project_id)
    return {"ok": True}


@app.post("/api/projects/{project_id}/generate")
def generate(project_id: str, body: GenerateRequest):
    with store.LOCK:
        project = _get_project(project_id)
        if not project["voice_id"]:
            raise HTTPException(400, "Pick a voice for this project first.")
        engine = ENGINES[project["engine"]]
        try:
            voice = store.get_voice(project["voice_id"])
        except store.NotFound:
            raise HTTPException(400, "The voice for this project no longer exists. Pick another one.")
        if voice.get("linked") and engine.id != "elevenlabs":
            raise HTTPException(400, LINKED_VOICE_ENGINE)
        state = engine.status()
        if not state["available"]:
            raise HTTPException(400, f"{engine.label} is not ready. {state['detail']}")
        ids = body.section_ids
        if ids is None:
            ids = [
                s["id"]
                for s in project["sections"]
                if s["status"] in ("idle", "error") or store.is_stale(project, s)
            ]
        queued = jobs.enqueue(project, ids)
        store.save_project(project)
    return {"queued": queued, "project": _project_view(project)}


@app.post("/api/projects/{project_id}/cancel")
def cancel(project_id: str):
    """Drop paragraphs still waiting. The one being narrated right now finishes."""
    with store.LOCK:
        project = _get_project(project_id)
        for section in project["sections"]:
            if section["status"] == "queued":
                store.settle(section, project_id)
        store.save_project(project)
    return _project_view(project)


@app.get("/api/projects/{project_id}/sections/{section_id}/audio")
def section_audio(project_id: str, section_id: str):
    path = store.section_audio(project_id, section_id)
    if not (_SAFE.match(project_id) and _SAFE.match(section_id) and path.is_file()):
        raise _404("Audio")
    return FileResponse(path, media_type="audio/wav", headers={"Cache-Control": "no-store"})


@app.post("/api/projects/{project_id}/export")
def export(project_id: str):
    with store.LOCK:
        project = _get_project(project_id)
        try:
            return exporter.export(project)
        except ValueError as e:
            raise HTTPException(400, str(e))


@app.get("/api/projects/{project_id}/exports/{name}")
def export_file(project_id: str, name: str):
    path = store.project_dir(project_id) / "exports" / name
    if not (_SAFE.match(project_id) and _SAFE.match(name) and path.is_file()):
        raise _404("Export")
    return FileResponse(path, filename=name, headers={"Cache-Control": "no-store"})


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
