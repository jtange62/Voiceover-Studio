"""The Chatterbox model itself. Used two ways:

- imported by the local engine when Chatterbox is installed next to the app (running from source,
  or the "full" desktop build);
- run as a script by the offline engine add-on's own Python, taking one JSON request per line on
  stdin and answering one JSON line on stdout. The small desktop build has no PyTorch inside it.

So this file must not import anything from the app.
"""
import json
import os
import sys
from pathlib import Path

MIN_REFERENCE_SECONDS = 5.5  # the turbo model refuses shorter prompts


class UserError(Exception):
    """A failure the user can act on; the message is shown in the UI."""


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).strip().lower()


def pick_device() -> str:
    choice = _env("LOCAL_DEVICE", "auto")
    if choice != "auto":
        return choice
    import torch

    if torch.cuda.is_available():
        return "cuda"
    if hasattr(torch, "xpu") and torch.xpu.is_available():
        return "xpu"  # Intel Arc
    return "cpu"


class Chatterbox:
    def __init__(self):
        self.turbo = _env("LOCAL_MODEL", "turbo") != "standard"
        self.device = ""
        self.model = None
        self._conditioned_on = None  # (reference path, mtime) the model is currently set up for

    def _load(self):
        if self.model is not None:
            return self.model
        if self.turbo:
            from chatterbox.tts_turbo import ChatterboxTurboTTS as Model
        else:
            from chatterbox.tts import ChatterboxTTS as Model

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
        self.model, self.device = model, device
        return model

    def _condition(self, model, reference: Path) -> None:
        """Voice analysis is the same for every chunk: redo it only when the reference changes."""
        key = (str(reference), reference.stat().st_mtime_ns)
        if self._conditioned_on == key:
            return
        import soundfile as sf

        if sf.info(str(reference)).duration < MIN_REFERENCE_SECONDS and self.turbo:
            raise UserError("The local engine needs at least 6 seconds of sample audio. Add a longer sample to this voice.")
        model.prepare_conditionals(str(reference))
        self._conditioned_on = key

    def generate(self, reference: Path, text: str, expressiveness: float):
        """Return (mono float32 numpy audio, sample rate)."""
        import numpy as np
        import torch

        with torch.inference_mode():
            model = self._load()
            self._condition(model, Path(reference))
            if self.turbo:
                # Turbo has no emotion control; sampling temperature is the closest lever.
                wav = model.generate(text, temperature=0.6 + 0.4 * expressiveness)
            else:
                wav = model.generate(text, exaggeration=0.25 + 0.5 * expressiveness, cfg_weight=0.5)
        return wav.squeeze().detach().cpu().numpy().astype(np.float32), int(model.sr)


def serve() -> None:
    # Libraries print progress to stdout; keep the real stdout for answers only.
    answers = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr

    import soundfile as sf

    box = Chatterbox()
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            request = json.loads(line)
            data, rate = box.generate(Path(request["reference"]), request["text"], float(request["expressiveness"]))
            sf.write(request["out"], data, rate, subtype="FLOAT")
            answer = {"ok": True, "rate": rate, "device": box.device}
        except UserError as e:
            answer = {"ok": False, "user": True, "error": str(e)}
        except Exception as e:
            import traceback

            traceback.print_exc()
            answer = {"ok": False, "user": False, "error": f"{type(e).__name__}: {e}"}
        answers.write(json.dumps(answer) + "\n")


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    serve()
