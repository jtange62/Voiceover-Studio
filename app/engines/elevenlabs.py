"""ElevenLabs engine: instant voice clone + text-to-speech over their HTTP API."""
from pathlib import Path

import httpx
import numpy as np

from .. import audio
from ..config import env
from .base import Engine, EngineError

API = "https://api.elevenlabs.io/v1"
NO_KEY = "No ElevenLabs API key yet. Add one in Settings."


def _detail(response: httpx.Response) -> str:
    try:
        detail = response.json().get("detail")
        if isinstance(detail, dict):
            return detail.get("message") or detail.get("status") or str(detail)
        if detail:
            return str(detail)
    except ValueError:
        pass
    return response.text[:300] or response.reason_phrase


class ElevenLabsEngine(Engine):
    id = "elevenlabs"
    label = "ElevenLabs (cloud)"
    max_chars = 2500
    chunk_gap = 0.2

    def __init__(self, transport: httpx.BaseTransport | None = None):
        self._transport = transport

    def _client(self, key: str = "") -> httpx.Client:
        key = key or env("ELEVENLABS_API_KEY")
        if not key:
            raise EngineError(NO_KEY)
        return httpx.Client(
            base_url=API, headers={"xi-api-key": key}, timeout=180, transport=self._transport
        )

    def status(self) -> dict:
        if env("ELEVENLABS_API_KEY"):
            return {"available": True, "detail": "API key found."}
        return {"available": False, "detail": NO_KEY}

    def check_key(self, key: str) -> str:
        """Ask ElevenLabs whether a key works. Returns a note for the user ("" if all is well);
        raises EngineError if the key is rejected or ElevenLabs cannot be reached."""
        try:
            with self._client(key) as client:
                r = client.get("/voices")
        except httpx.HTTPError as e:
            raise EngineError(f"Could not reach ElevenLabs to check the key: {e}") from e
        if r.status_code < 400:
            return ""
        try:
            detail = r.json().get("detail")
            code = detail.get("status", "") if isinstance(detail, dict) else ""
        except ValueError:
            code = ""
        if code == "missing_permissions":
            # A real key that was created with restricted access.
            return "Saved, but this key has restricted permissions, so some features may not work. " + _detail(r)
        if r.status_code in (401, 403):
            raise EngineError("ElevenLabs did not accept that key. Check that you copied all of it.")
        raise EngineError(f"ElevenLabs error ({r.status_code}): {_detail(r)}")

    def list_voices(self) -> list[dict]:
        """Voices already in the ElevenLabs account: premade, library and ones cloned on their site."""
        try:
            with self._client() as client:
                r = client.get("/voices")
        except httpx.HTTPError as e:
            raise EngineError(f"Could not reach ElevenLabs: {e}") from e
        if r.status_code >= 400:
            raise EngineError(f"ElevenLabs error ({r.status_code}): {_detail(r)}")
        voices = []
        for v in r.json().get("voices", []):
            labels = v.get("labels") or {}
            traits = [labels[k].replace("_", " ") for k in ("gender", "age", "accent", "use_case") if labels.get(k)]
            voices.append({
                "voice_id": v["voice_id"],
                "name": v.get("name") or v["voice_id"],
                "category": v.get("category") or "",
                "traits": ", ".join(traits),
                "preview_url": v.get("preview_url") or "",
            })
        return sorted(voices, key=lambda v: v["name"].lower())

    def _create_voice(self, client: httpx.Client, voice: dict, voice_dir: Path) -> str:
        samples = [voice_dir / "samples" / name for name in voice["samples"]]
        if not samples:
            raise EngineError("This voice has no samples yet.")
        files = [("files", (p.name, p.read_bytes(), "audio/wav")) for p in samples]
        data = {
            "name": voice["name"],
            "description": f"Created by Voiceover Studio with the consent of {voice['consent']['speaker_name']}.",
        }
        r = client.post("/voices/add", data=data, files=files)
        if r.status_code >= 400:
            raise EngineError(f"ElevenLabs could not create the voice: {_detail(r)}")
        return r.json()["voice_id"]

    def synthesize(self, voice, voice_dir, text, settings, previous_text="", next_text=""):
        expressiveness = float(settings.get("expressiveness", 0.5))
        body = {
            "text": text,
            "model_id": env("ELEVENLABS_MODEL", "eleven_multilingual_v2"),
            "voice_settings": {
                "stability": round(0.75 - 0.5 * expressiveness, 3),
                "similarity_boost": 0.8,
                "speed": min(1.2, max(0.7, float(settings.get("speed", 1.0)))),
            },
        }
        if previous_text:
            body["previous_text"] = previous_text[-500:]
        if next_text:
            body["next_text"] = next_text[:500]

        with self._client() as client:
            for attempt in range(2):
                if not voice.get("elevenlabs_voice_id"):
                    voice["elevenlabs_voice_id"] = self._create_voice(client, voice, voice_dir)
                r = client.post(
                    f"/text-to-speech/{voice['elevenlabs_voice_id']}",
                    params={"output_format": "mp3_44100_128"},
                    json=body,
                )
                if r.status_code == 404 and voice.get("linked"):
                    raise EngineError(
                        "This ElevenLabs voice is no longer in your account. Add it again on elevenlabs.io or pick another voice."
                    )
                # The cloned voice was removed on their side: recreate it once.
                if r.status_code == 404 and attempt == 0:
                    voice["elevenlabs_voice_id"] = None
                    continue
                break
            if r.status_code >= 400:
                raise EngineError(f"ElevenLabs error ({r.status_code}): {_detail(r)}")
            data, rate = audio.read(r.content)
            return np.asarray(data), rate

    def forget_voice(self, voice: dict) -> None:
        voice_id = voice.get("elevenlabs_voice_id")
        # A linked voice belongs to the ElevenLabs account, not to this app: never delete it there.
        if voice.get("linked") or not voice_id or not env("ELEVENLABS_API_KEY"):
            return
        try:
            with self._client() as client:
                client.delete(f"/voices/{voice_id}")
        except httpx.HTTPError:
            pass
