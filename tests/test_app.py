import io
import json
import time

import httpx
import numpy as np
import pytest
import soundfile as sf

from app.script import chunk_text, split_sections


def tone(seconds=2.0, rate=24_000, freq=220.0) -> np.ndarray:
    t = np.arange(int(seconds * rate)) / rate
    return (0.3 * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def wav_bytes(seconds=12.0) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, tone(seconds), 24_000, format="WAV")
    return buf.getvalue()


def mp3_bytes(seconds=1.0) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, tone(seconds, 44_100), 44_100, format="MP3")
    return buf.getvalue()


# ---------- script ----------

def test_sections_skip_headings_and_notes():
    script = "# Intro\n\nHello there. [B-ROLL: city]\nWelcome back.\n\n[cut]\n\n## Part two\nSecond *bold* idea.\n\nThird."
    sections = split_sections(script)
    assert [s["text"] for s in sections] == ["Hello there. Welcome back.", "Second bold idea.", "Third."]
    assert [s["heading"] for s in sections] == ["Intro", "Part two", "Part two"]
    assert [s["starts_heading"] for s in sections] == [True, True, False]


def test_duplicate_paragraphs_get_distinct_ids():
    ids = [s["id"] for s in split_sections("Same.\n\nSame.")]
    assert len(set(ids)) == 2


def test_chunks_respect_limit_and_keep_all_words():
    text = "One short sentence. " * 10 + "A very long sentence, " + "with many clauses, " * 30 + "ends here."
    chunks = chunk_text(text, 120)
    assert all(len(c) <= 120 for c in chunks)
    assert " ".join(chunks).split() == text.split()


# ---------- ElevenLabs request shaping (no network) ----------

def test_elevenlabs_creates_voice_then_speaks(tmp_path, monkeypatch):
    from app.engines.elevenlabs import ElevenLabsEngine

    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-key")
    (tmp_path / "samples").mkdir()
    (tmp_path / "samples" / "sample_01.wav").write_bytes(wav_bytes(2))
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.headers["xi-api-key"] == "test-key"
        if request.url.path == "/v1/voices/add":
            assert b"sample_01.wav" in request.content
            return httpx.Response(200, json={"voice_id": "v123"})
        assert request.url.path == "/v1/text-to-speech/v123"
        return httpx.Response(200, content=mp3_bytes())

    engine = ElevenLabsEngine(transport=httpx.MockTransport(handler))
    voice = {"name": "N", "samples": ["sample_01.wav"], "consent": {"speaker_name": "S"}, "elevenlabs_voice_id": None}
    data, rate = engine.synthesize(voice, tmp_path, "Hello.", {"expressiveness": 0.5, "speed": 1.1}, previous_text="Before.")

    assert voice["elevenlabs_voice_id"] == "v123"
    assert rate == 44_100 and data.size > 30_000
    body = json.loads(seen[-1].content)
    assert body["text"] == "Hello." and body["previous_text"] == "Before."
    assert body["voice_settings"]["speed"] == 1.1
    assert seen[-1].url.params["output_format"] == "mp3_44100_128"


def test_elevenlabs_error_is_readable(tmp_path, monkeypatch):
    from app.engines.base import EngineError
    from app.engines.elevenlabs import ElevenLabsEngine

    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-key")
    handler = lambda r: httpx.Response(401, json={"detail": {"status": "invalid_api_key", "message": "Invalid API key"}})
    engine = ElevenLabsEngine(transport=httpx.MockTransport(handler))
    with pytest.raises(EngineError, match="Invalid API key"):
        engine.synthesize({"elevenlabs_voice_id": "v1"}, tmp_path, "Hi.", {})


# ---------- full flow through the API with a fake engine ----------

@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app import config, jobs, main, store
    from app.engines import ENGINES
    from app.engines.base import Engine

    monkeypatch.setattr(config, "VOICES", tmp_path / "voices")
    monkeypatch.setattr(config, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(store, "VOICES", tmp_path / "voices")
    monkeypatch.setattr(store, "PROJECTS", tmp_path / "projects")

    class Fake(Engine):
        id, label, max_chars = "local", "Fake", 40

        def status(self):
            return {"available": True, "detail": "ok"}

        def synthesize(self, voice, voice_dir, text, settings, previous_text="", next_text=""):
            if "FAIL" in text:
                raise RuntimeError("boom")
            return tone(len(text) / 20), 24_000

    monkeypatch.setitem(ENGINES, "local", Fake())
    monkeypatch.setattr(jobs, "_started", False)
    with TestClient(main.app) as c:
        yield c


def wait_idle(client, pid, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        project = client.get(f"/api/projects/{pid}").json()
        if not any(s["status"] in ("queued", "generating") for s in project["sections"]):
            return project
        time.sleep(0.05)
    raise AssertionError("generation did not finish")


def make_voice(client):
    r = client.post(
        "/api/voices",
        data={"name": "Narrator", "speaker_name": "Pat Example", "consent": "true"},
        files=[("files", ("a.wav", wav_bytes(), "audio/wav"))],
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_voice_requires_consent(client):
    r = client.post(
        "/api/voices",
        data={"name": "N", "speaker_name": "S", "consent": "false"},
        files=[("files", ("a.wav", wav_bytes(), "audio/wav"))],
    )
    assert r.status_code == 400 and "consent" in r.json()["detail"]
    assert client.get("/api/voices").json() == []


def test_voice_rejects_non_audio(client):
    r = client.post(
        "/api/voices",
        data={"name": "N", "speaker_name": "S", "consent": "true"},
        files=[("files", ("a.wav", b"not audio", "audio/wav"))],
    )
    assert r.status_code == 400
    assert client.get("/api/voices").json() == []


def test_generate_edit_and_export(client, tmp_path):
    voice = make_voice(client)
    assert voice["sample_seconds"] > 10 and voice["consent"]["speaker_name"] == "Pat Example"

    pid = client.post("/api/projects", json={"title": "My Video!"}).json()["id"]
    script = "# Intro\n\nFirst paragraph here. It has two sentences that need chunking.\n\n# Next\n\nSecond paragraph."
    r = client.put(f"/api/projects/{pid}", json={"script": script, "voice_id": voice["id"], "engine": "local"})
    assert len(r.json()["sections"]) == 2

    assert client.post(f"/api/projects/{pid}/export").status_code == 400  # nothing narrated yet

    assert client.post(f"/api/projects/{pid}/generate", json={}).json()["queued"] == 2
    project = wait_idle(client, pid)
    assert [s["status"] for s in project["sections"]] == ["done", "done"]
    first = project["sections"][0]
    assert len(first["chunks"]) == 2 and first["duration"] > 0
    assert client.get(f"/api/projects/{pid}/sections/{first['id']}/audio").status_code == 200

    # Editing one paragraph keeps the other's audio.
    r = client.put(f"/api/projects/{pid}", json={"script": script.replace("Second paragraph.", "Changed ending.")})
    assert [s["status"] for s in r.json()["sections"]] == ["done", "idle"]

    # Changing settings marks finished audio as out of date; generate picks both up.
    r = client.put(f"/api/projects/{pid}", json={"settings": {"expressiveness": 0.8, "speed": 1.0}})
    assert r.json()["sections"][0]["stale"] is True
    assert client.post(f"/api/projects/{pid}/generate", json={}).json()["queued"] == 2
    project = wait_idle(client, pid)
    assert not any(s["stale"] for s in project["sections"])

    result = client.post(f"/api/projects/{pid}/export").json()
    assert result["files"] == ["my-video.wav", "my-video.mp3", "my-video.srt"]
    data, rate = sf.read(tmp_path / "projects" / pid / "exports" / "my-video.wav")
    assert rate == 48_000 and abs(len(data) / rate - result["duration"]) < 0.1
    srt = client.get(f"/api/projects/{pid}/exports/my-video.srt").text
    assert "First paragraph here." in srt and "Changed ending." in srt and srt.count("-->") == 3
    assert client.get(f"/api/projects/{pid}/exports/my-video.mp3").status_code == 200


def test_failed_paragraph_reports_error(client):
    voice = make_voice(client)
    pid = client.post("/api/projects", json={"title": "T"}).json()["id"]
    client.put(f"/api/projects/{pid}", json={"script": "This will FAIL.", "voice_id": voice["id"], "engine": "local"})
    client.post(f"/api/projects/{pid}/generate", json={})
    section = wait_idle(client, pid)["sections"][0]
    assert section["status"] == "error" and "boom" in section["error"]


def test_generate_needs_a_voice(client):
    pid = client.post("/api/projects", json={"title": "T"}).json()["id"]
    client.put(f"/api/projects/{pid}", json={"script": "Hello."})
    assert client.post(f"/api/projects/{pid}/generate", json={}).status_code == 400


# ---------- voices that already exist in the ElevenLabs account ----------

@pytest.fixture
def cloud(client, monkeypatch):
    """A fake ElevenLabs account with two voices; records every request the app makes."""
    from app.engines import ENGINES
    from app.engines.elevenlabs import ElevenLabsEngine

    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-key")
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "GET" and request.url.path == "/v1/voices":
            return httpx.Response(200, json={"voices": [
                {"voice_id": "zed9", "name": "Zed", "category": "cloned", "preview_url": ""},
                {"voice_id": "ada1", "name": "Ada", "category": "premade", "preview_url": "https://example.test/ada.mp3",
                 "labels": {"gender": "female", "accent": "british"}},
            ]})
        if request.url.path == "/v1/text-to-speech/ada1":
            return httpx.Response(200, content=mp3_bytes())
        return httpx.Response(404, json={"detail": {"message": "voice_not_found"}})

    monkeypatch.setitem(ENGINES, "elevenlabs", ElevenLabsEngine(transport=httpx.MockTransport(handler)))
    return seen


def test_link_account_voice_and_narrate(client, cloud):
    listed = client.get("/api/elevenlabs/voices").json()
    assert [v["name"] for v in listed] == ["Ada", "Zed"]
    assert listed[0]["traits"] == "female, british" and listed[0]["linked_as"] is None

    voice = client.post("/api/voices/link", json={"voice_id": "ada1"}).json()
    assert voice["linked"] is True and voice["name"] == "Ada" and voice["elevenlabs_voice_id"] == "ada1"
    assert client.post("/api/voices/link", json={"voice_id": "ada1"}).json()["id"] == voice["id"]  # no duplicate
    assert len(client.get("/api/voices").json()) == 1
    assert client.get("/api/elevenlabs/voices").json()[0]["linked_as"] == voice["id"]

    assert client.post("/api/voices/link", json={"voice_id": "nope"}).status_code == 404
    r = client.post(f"/api/voices/{voice['id']}/samples", files=[("files", ("a.wav", wav_bytes(), "audio/wav"))])
    assert r.status_code == 400

    pid = client.post("/api/projects", json={"title": "T"}).json()["id"]
    client.put(f"/api/projects/{pid}", json={"script": "Hello there.", "voice_id": voice["id"], "engine": "local"})
    r = client.post(f"/api/projects/{pid}/generate", json={})
    assert r.status_code == 400 and "ElevenLabs engine" in r.json()["detail"]

    client.put(f"/api/projects/{pid}", json={"engine": "elevenlabs"})
    assert client.post(f"/api/projects/{pid}/generate", json={}).json()["queued"] == 1
    assert wait_idle(client, pid)["sections"][0]["status"] == "done"
    assert not any(r.url.path == "/v1/voices/add" for r in cloud)  # used as is, never re-cloned


def test_removing_linked_voice_keeps_it_on_elevenlabs(client, cloud):
    voice = client.post("/api/voices/link", json={"voice_id": "ada1"}).json()
    assert client.delete(f"/api/voices/{voice['id']}").status_code == 200
    assert client.get("/api/voices").json() == []
    assert not any(r.method == "DELETE" for r in cloud)


def test_linked_voice_missing_from_account_is_readable(client, cloud):
    voice = client.post("/api/voices/link", json={"voice_id": "zed9"}).json()
    pid = client.post("/api/projects", json={"title": "T"}).json()["id"]
    client.put(f"/api/projects/{pid}", json={"script": "Hello.", "voice_id": voice["id"]})
    client.post(f"/api/projects/{pid}/generate", json={})
    section = wait_idle(client, pid)["sections"][0]
    assert section["status"] == "error" and "no longer in your account" in section["error"]
    assert client.get("/api/voices").json()[0]["elevenlabs_voice_id"] == "zed9"


# ---------- ElevenLabs key set from inside the app ----------

def test_api_key_is_checked_saved_and_removable(client, tmp_path, monkeypatch):
    from app import config
    from app.engines import ENGINES
    from app.engines.elevenlabs import ElevenLabsEngine

    env_file = tmp_path / "home" / ".env"
    env_file.parent.mkdir()
    env_file.write_text("ELEVENLABS_MODEL=eleven_multilingual_v2\n", encoding="utf-8")
    monkeypatch.setattr(config, "ENV_FILE", env_file)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)

    def handler(request: httpx.Request) -> httpx.Response:
        key = request.headers["xi-api-key"]
        if key == "good-key-1234567890":
            return httpx.Response(200, json={"voices": []})
        if key == "limited-key-1234567":
            return httpx.Response(401, json={"detail": {"status": "missing_permissions", "message": "Missing voices_read."}})
        return httpx.Response(401, json={"detail": {"status": "invalid_api_key", "message": "Invalid API key"}})

    monkeypatch.setitem(ENGINES, "elevenlabs", ElevenLabsEngine(transport=httpx.MockTransport(handler)))
    eleven = lambda: next(e for e in client.get("/api/status").json()["engines"] if e["id"] == "elevenlabs")

    assert client.get("/api/settings").json()["elevenlabs"] == {"has_key": False, "hint": ""}
    assert eleven()["available"] is False and "Settings" in eleven()["detail"]

    # A rejected key is not saved.
    r = client.put("/api/settings/elevenlabs-key", json={"key": "wrong-key-000000000"})
    assert r.status_code == 400 and "did not accept" in r.json()["detail"]
    assert "ELEVENLABS_API_KEY" not in env_file.read_text(encoding="utf-8")
    assert client.put("/api/settings/elevenlabs-key", json={"key": "has a space"}).status_code == 400

    # A good key works at once, survives a restart via the file, and is never sent back whole.
    r = client.put("/api/settings/elevenlabs-key", json={"key": "  good-key-1234567890\n"})
    assert r.status_code == 200 and r.json()["note"] == ""
    assert r.json()["elevenlabs"] == {"has_key": True, "hint": "7890"} and "good-key" not in r.text
    assert eleven()["available"] is True
    saved = env_file.read_text(encoding="utf-8")
    assert "ELEVENLABS_API_KEY=good-key-1234567890" in saved and "ELEVENLABS_MODEL=eleven_multilingual_v2" in saved

    # A key with restricted permissions is real: saved, with a warning.
    r = client.put("/api/settings/elevenlabs-key", json={"key": "limited-key-1234567"})
    assert r.status_code == 200 and "restricted permissions" in r.json()["note"]

    assert client.delete("/api/settings/elevenlabs-key").json()["elevenlabs"]["has_key"] is False
    assert "ELEVENLABS_API_KEY" not in env_file.read_text(encoding="utf-8")
    assert eleven()["available"] is False


# ---------- offline engine as an add-on (the small desktop build has no PyTorch inside) ----------

FAKE_WORKER = '''
import json, sys
import numpy as np, soundfile as sf
for line in sys.stdin:
    r = json.loads(line)
    print("library chatter that must not be read as an answer", file=sys.stderr)
    if "CRASH" in r["text"]:
        sys.exit(3)
    if "SHORT" in r["text"]:
        print(json.dumps({"ok": False, "user": True, "error": "needs at least 6 seconds"}), flush=True)
        continue
    sf.write(r["out"], np.full(24000, 0.25, dtype="float32"), 24000, subtype="FLOAT")
    print(json.dumps({"ok": True, "rate": 24000, "device": "cpu"}), flush=True)
'''


@pytest.fixture
def addon_engine(tmp_path, monkeypatch):
    """A local engine with no Chatterbox in this process and a stand-in add-on worker."""
    import sys

    from app import addon
    from app.engines import local

    worker = tmp_path / "worker.py"
    worker.write_text(FAKE_WORKER, encoding="utf-8")
    monkeypatch.setenv("VOICEOVER_ADDON_DIR", str(tmp_path / "addon"))
    monkeypatch.setattr(local, "WORKER", worker)
    monkeypatch.setattr(local.LocalEngine, "_in_process", staticmethod(lambda: False))
    monkeypatch.setattr(addon, "python", lambda: __import__("pathlib").Path(sys.executable))
    monkeypatch.setattr(addon, "_job", {"state": "idle", "step": "", "detail": "", "error": "", "started": 0.0})
    engine = local.LocalEngine()
    yield engine
    engine.stop()


def test_local_engine_reports_addon_missing_then_ready(addon_engine, tmp_path):
    from app import addon
    from app.engines.base import EngineError

    state = addon_engine.status()
    assert state["available"] is False and state["addon"]["state"] == "absent"
    (tmp_path / "ref.wav").write_bytes(wav_bytes(8))
    with pytest.raises(EngineError, match="not installed"):
        addon_engine.synthesize({}, tmp_path, "Hello.", {})

    addon.home().mkdir(parents=True)
    (addon.home() / "installed.json").write_text('{"variant": "cpu", "torch": "2.6.0+cpu"}', encoding="utf-8")
    state = addon_engine.status()
    assert state["available"] is True and state["addon"] == {"state": "ready", "variant": "cpu", "torch": "2.6.0+cpu"}


def test_local_engine_talks_to_addon_worker(addon_engine, tmp_path):
    from app import addon
    from app.engines.base import EngineError

    addon.home().mkdir(parents=True)
    (addon.home() / "installed.json").write_text("{}", encoding="utf-8")
    (tmp_path / "ref.wav").write_bytes(wav_bytes(8))

    data, rate = addon_engine.synthesize({}, tmp_path, "Hello “there”.", {"speed": 1.0})
    assert rate == 24_000 and data.size == 24_000 and abs(float(data[100]) - 0.25) < 1e-6
    first = addon_engine._proc
    addon_engine.synthesize({}, tmp_path, "Again.", {})
    assert addon_engine._proc is first  # one worker, kept warm between paragraphs
    assert "cpu" in addon_engine.status()["detail"]

    with pytest.raises(EngineError, match="6 seconds"):
        addon_engine.synthesize({}, tmp_path, "SHORT", {})
    with pytest.raises(EngineError, match="stopped unexpectedly"):
        addon_engine.synthesize({}, tmp_path, "CRASH", {})
    assert addon_engine.synthesize({}, tmp_path, "Recovered.", {})[1] == 24_000  # a new worker starts


def test_addon_install_runs_steps_and_records_result(tmp_path, monkeypatch):
    from app import addon

    monkeypatch.setenv("VOICEOVER_ADDON_DIR", str(tmp_path / "addon"))
    monkeypatch.setenv("LOCAL_TORCH", "cuda")
    monkeypatch.setattr(addon, "uv", lambda: "uv")
    monkeypatch.setattr(addon, "_job", {"state": "idle", "step": "", "detail": "", "error": "", "started": 0.0})
    steps = []

    def fake_run(step, command, env):
        steps.append(command)
        assert env["UV_CACHE_DIR"].startswith(str(tmp_path))
        if command[1] == "venv":
            addon.python().parent.mkdir(parents=True)
            addon.python().write_bytes(b"")
        return "2.6.0+cu124"

    monkeypatch.setattr(addon, "_run", fake_run)
    assert addon.install() == {"started": True}
    for _ in range(100):
        if addon.status()["state"] != "installing":
            break
        time.sleep(0.02)
    assert addon.status() == {"state": "ready", "variant": "cuda", "torch": "2.6.0+cu124"}
    assert "https://download.pytorch.org/whl/cu124" in steps[1]
    assert "chatterbox-tts" in steps[2] and "-c" in steps[2]

    # A failing step is reported, and the add-on is not marked installed.
    (tmp_path / "addon" / "installed.json").unlink()
    monkeypatch.setattr(addon, "_run", lambda *a: (_ for _ in ()).throw(RuntimeError("Downloading PyTorch failed: no network")))
    addon.install()
    for _ in range(100):
        if addon.status()["state"] != "installing":
            break
        time.sleep(0.02)
    assert addon.status() == {"state": "error", "error": "Downloading PyTorch failed: no network"}


def test_install_endpoint_and_status(client, addon_engine, monkeypatch):
    from app import addon
    from app.engines import ENGINES

    monkeypatch.setitem(ENGINES, "local", addon_engine)
    monkeypatch.setattr(addon, "uv", lambda: "uv")
    called = []
    monkeypatch.setattr(addon, "_install", lambda: called.append(True))

    local = next(e for e in client.get("/api/status").json()["engines"] if e["id"] == "local")
    assert local["available"] is False and local["addon"] == {"state": "absent", "can_install": True}
    assert client.post("/api/engines/local/install").json() == {"started": True}
    for _ in range(100):
        if called:
            break
        time.sleep(0.02)
    assert called


def test_stretch_changes_length_not_pitch():
    import numpy as np

    from app import audio

    rate = 24_000
    tone = np.sin(2 * np.pi * 220 * np.arange(rate * 2) / rate).astype(np.float32)
    for speed in (0.8, 1.2):
        out = audio.stretch(tone, rate, speed)
        assert abs(out.size - tone.size / speed) <= 1
        middle = out[rate // 4 : -rate // 4]
        spectrum = np.abs(np.fft.rfft(middle))
        assert abs(np.argmax(spectrum) * rate / middle.size - 220) < 3
        assert 0.9 < np.max(np.abs(middle)) < 1.1
    assert audio.stretch(tone, rate, 1.0) is tone
