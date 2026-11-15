from pathlib import Path

import numpy as np


class EngineError(Exception):
    """A failure the user can act on; the message is shown in the UI."""


class Engine:
    id = ""
    label = ""
    max_chars = 400  # longest text passed to one synthesize() call
    chunk_gap = 0.12  # seconds of silence between chunks of one paragraph

    def status(self) -> dict:
        """{'available': bool, 'detail': str}"""
        raise NotImplementedError

    def synthesize(
        self,
        voice: dict,
        voice_dir: Path,
        text: str,
        settings: dict,
        previous_text: str = "",
        next_text: str = "",
    ) -> tuple[np.ndarray, int]:
        """Return (mono float32 audio, sample rate). May update `voice` in place."""
        raise NotImplementedError

    def forget_voice(self, voice: dict) -> None:
        """Release anything the engine holds for a voice that is being deleted."""
