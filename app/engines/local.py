"""Local engine: Chatterbox zero-shot voice cloning, fully offline after the first model download.

Speed notes (measured on a Ryzen 7 5700X + Arc B580, seconds of compute per second of audio):
  standard model, CPU   ~5.5
  turbo model, CPU      ~2.0
  turbo model, Arc GPU  ~1.2
So the default is the turbo model on the best device available.
"""
import importlib.util
import threading

import numpy as np

from ..audio import stretch
from ..config import env
from .base import Engine, EngineError

MIN_REFERENCE_SECONDS = 5.5  # the turbo model refuses shorter prompts


def pick_device() -> str:
    choice = env("LOCAL_DEVICE", "auto").lower()
    if choice != "auto":
        return choice
    import torch

    if torch.cuda.is_available():
        return "cuda"
    if hasattr(torch, "xpu") and torch.xpu.is_available():
        return "xpu"  # Intel Arc
    return "cpu"


class LocalEngine(Engine):
    id = "local"
    label = "Local (Chatterbox, offline)"
    max_chars = 280  # Chatterbox drifts on long inputs; keep chunks to a few sentences
    chunk_gap = 0.12

    def __init__(self):
        self._model = None
        self._device = ""
        self._turbo = env("LOCAL_MODEL", "turbo").lower() != "standard"
        self._conditioned_on = None  # (reference path, mtime) the model is currently set up for
        self._lock = threading.Lock()

    def status(self) -> dict:
        if importlib.util.find_spec("chatterbox") is None:
            return {"available": False, "detail": "Not installed. Run: uv sync --extra local"}
        kind = "turbo" if self._turbo else "standard"
        where = f"loaded on {self._device}" if self._model is not None else "loads on first use"
        return {"available": True, "detail": f"Installed, {kind} model, {where}."}

    def _load(self):
        if self._model is not None:
            return self._model
        try:
            if self._turbo:
                from chatterbox.tts_turbo import ChatterboxTurboTTS as Model
            else:
                from chatterbox.tts import ChatterboxTTS as Model
        except ImportError as e:
            raise EngineError("Local engine is not installed. Run: uv sync --extra local") from e

        device = pick_device()
        # Chatterbox can only deserialize its checkpoints onto CPU/CUDA, so load on CPU and move.
        model = Model.from_pretrained(device="cpu")
        if device != "cpu":
            try:
                for part in (model.t3, model.s3gen, model.ve):
                    part.to(device)
                model.device = device
            except Exception:
                for part in (model.t3, model.s3gen, model.ve):
                    part.to("cpu")
                model.device = device = "cpu"
        model.conds = None
        self._model, self._device = model, device
        return model

    def _condition(self, model, reference) -> None:
        """Voice analysis is the same for every chunk: redo it only when the reference changes."""
        key = (str(reference), reference.stat().st_mtime_ns)
        if self._conditioned_on == key:
            return
        import soundfile as sf

        if sf.info(str(reference)).duration < MIN_REFERENCE_SECONDS and self._turbo:
            raise EngineError("The local engine needs at least 6 seconds of sample audio. Add a longer sample to this voice.")
        model.prepare_conditionals(str(reference))
        self._conditioned_on = key

    def synthesize(self, voice, voice_dir, text, settings, previous_text="", next_text=""):
        import torch

        reference = voice_dir / "ref.wav"
        if not reference.exists():
            raise EngineError("This voice has no samples yet.")
        expressiveness = float(settings.get("expressiveness", 0.5))
        with self._lock, torch.inference_mode():
            model = self._load()
            self._condition(model, reference)
            if self._turbo:
                # Turbo has no emotion control; sampling temperature is the closest lever.
                wav = model.generate(text, temperature=0.6 + 0.4 * expressiveness)
            else:
                wav = model.generate(text, exaggeration=0.25 + 0.5 * expressiveness, cfg_weight=0.5)
        data = wav.squeeze().detach().cpu().numpy().astype(np.float32)
        # Chatterbox has no pace control, so speed is applied to the finished audio.
        speed = min(1.2, max(0.7, float(settings.get("speed", 1.0))))
        return stretch(data, int(model.sr), speed), int(model.sr)
