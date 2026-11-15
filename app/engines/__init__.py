from .base import Engine, EngineError
from .elevenlabs import ElevenLabsEngine
from .local import LocalEngine

ENGINES: dict[str, Engine] = {e.id: e for e in (ElevenLabsEngine(), LocalEngine())}

__all__ = ["ENGINES", "Engine", "EngineError"]
