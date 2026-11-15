"""Small audio helpers: everything is mono float32 numpy in memory, WAV on disk."""
import io
from pathlib import Path

import numpy as np
import soundfile as sf
import soxr

from .script import split_sentences


def _mono(data: np.ndarray) -> np.ndarray:
    if data.ndim > 1:
        data = data.mean(axis=1)
    return np.ascontiguousarray(data, dtype=np.float32)


def read(source: Path | bytes) -> tuple[np.ndarray, int]:
    target = io.BytesIO(source) if isinstance(source, bytes) else str(source)
    data, rate = sf.read(target, dtype="float32", always_2d=False)
    return _mono(data), rate


def write_wav(path: Path, data: np.ndarray, rate: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), np.clip(data, -1.0, 1.0), rate, subtype="PCM_16")


def write_mp3(path: Path, data: np.ndarray, rate: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), np.clip(data, -1.0, 1.0), rate, format="MP3")


def resample(data: np.ndarray, rate: int, target: int) -> np.ndarray:
    if rate == target or data.size == 0:
        return data
    return soxr.resample(data, rate, target).astype(np.float32)


def stretch(data: np.ndarray, rate: int, speed: float) -> np.ndarray:
    """Change speaking pace without changing pitch (WSOLA). speed < 1 is slower."""
    if abs(speed - 1.0) < 0.01 or data.size < rate // 10:
        return data
    n = int(rate * 0.04) // 2 * 2  # 40 ms window, 50% overlap
    hop_out = n // 2
    hop_in = hop_out * speed
    tol = int(rate * 0.01)  # how far a window may slide to line up with the previous one
    window = np.hanning(n + 1)[:n].astype(np.float32)
    frames = int(np.ceil(data.size / hop_in))
    padded = np.concatenate([np.zeros(tol, np.float32), data, np.zeros(3 * n + 2 * tol + int(hop_in), np.float32)])
    out = np.zeros(frames * hop_out + n, dtype=np.float32)
    shift = 0
    for i in range(frames):
        pos = int(round(i * hop_in)) + tol + shift
        out[i * hop_out : i * hop_out + n] += window * padded[pos : pos + n]
        # Pick the next window where it best continues what this one would have played next.
        follow = padded[pos + hop_out : pos + hop_out + n]
        nxt = int(round((i + 1) * hop_in))
        shift = int(np.argmax(np.correlate(padded[nxt : nxt + n + 2 * tol], follow, "valid"))) - tol
    return out[: int(round(data.size / speed))]


def silence(seconds: float, rate: int) -> np.ndarray:
    return np.zeros(int(round(seconds * rate)), dtype=np.float32)


def trim_edges(data: np.ndarray, rate: int, threshold: float = 0.004, keep: float = 0.04) -> np.ndarray:
    """Drop leading/trailing near-silence so pauses between pieces stay consistent."""
    loud = np.flatnonzero(np.abs(data) > threshold)
    if loud.size == 0:
        return data
    pad = int(keep * rate)
    return data[max(0, loud[0] - pad) : min(data.size, loud[-1] + pad)]


def normalize_peak(data: np.ndarray, peak_db: float = -1.0) -> np.ndarray:
    peak = float(np.max(np.abs(data))) if data.size else 0.0
    if peak < 1e-6:
        return data
    return data * (10 ** (peak_db / 20) / peak)


def join(pieces: list[np.ndarray], rate: int, gap: float) -> tuple[np.ndarray, list[float]]:
    """Concatenate pieces with a fixed gap. Returns audio and each piece's duration."""
    out: list[np.ndarray] = []
    durations: list[float] = []
    for i, piece in enumerate(pieces):
        if i:
            out.append(silence(gap, rate))
        out.append(piece)
        durations.append(piece.size / rate)
    audio = np.concatenate(out) if out else np.zeros(0, dtype=np.float32)
    return audio, durations


def _stamp(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def sentence_cues(text: str, start: float, duration: float) -> list[tuple[float, float, str]]:
    """Estimate per-sentence timings inside one chunk, proportional to length."""
    sentences = split_sentences(text) or [text]
    total = sum(len(s) for s in sentences) or 1
    cues = []
    t = start
    for s in sentences:
        d = duration * len(s) / total
        cues.append((t, t + d, s))
        t += d
    return cues


def to_srt(cues: list[tuple[float, float, str]]) -> str:
    blocks = [f"{i}\n{_stamp(a)} --> {_stamp(b)}\n{text}\n" for i, (a, b, text) in enumerate(cues, 1)]
    return "\n".join(blocks)
