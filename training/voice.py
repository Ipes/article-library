"""The narrator: Kokoro (kokoro-onnx), voice af_heart (American English, female). Each sentence is
synthesised once and cached by its text, so re-recording only voices what changed."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import numpy as np
import soundfile as sf

HERE = Path(__file__).resolve().parent
MODELS = HERE / ".cache" / "kokoro"
CACHE = HERE / ".cache" / "voice"
MODEL_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
VOICE = "af_heart"
SPEED = 1.12  # a little brisker than Kokoro's default; still easy to follow
RATE = 24000

# Words Kokoro says better when spelled the way they sound. Only the audio uses these; captions keep the
# real spelling.
SAY_AS = {
    r"\bLoRA\b": "Lora",
    r"\barXiv\b": "archive",
    r"\bRAG\b": "rag",
    r"\bPDFs\b": "P D Fs",
    r"\bPDF\b": "P D F",
    r"\bURL\b": "U R L",
    r"\bUI\b": "U I",
    r"\bBERT\b": "Bert",
    r"\be\.g\.": "for example",
    r"→": ",",
    r"›": ",",
}

_kokoro = None


def _model():
    global _kokoro
    if _kokoro is None:
        import httpx
        from kokoro_onnx import Kokoro

        MODELS.mkdir(parents=True, exist_ok=True)
        for name in ("kokoro-v1.0.onnx", "voices-v1.0.bin"):
            if not (MODELS / name).exists():
                print(f"downloading {name}")
                with httpx.stream("GET", MODEL_URL + name, follow_redirects=True, timeout=600) as r:
                    r.raise_for_status()
                    with open(MODELS / f"{name}.part", "wb") as f:
                        f.writelines(r.iter_bytes())
                (MODELS / f"{name}.part").rename(MODELS / name)
        _kokoro = Kokoro(str(MODELS / "kokoro-v1.0.onnx"), str(MODELS / "voices-v1.0.bin"))
    return _kokoro


def spoken(text: str) -> str:
    for pattern, replacement in SAY_AS.items():
        text = re.sub(pattern, replacement, text)
    return text


def speak(text: str) -> tuple[Path, float]:
    """The narration for `text` as a WAV file, and its length in seconds."""
    said = spoken(text)
    key = hashlib.sha1(f"{VOICE}|{SPEED}|{said}".encode()).hexdigest()[:16]
    path = CACHE / f"{key}.wav"
    if not path.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        samples, rate = _model().create(said, voice=VOICE, speed=SPEED, lang="en-us")
        samples = _trim(np.asarray(samples, dtype=np.float32), rate)
        sf.write(path, samples, rate)
    info = sf.info(path)
    return path, info.frames / info.samplerate


def _trim(samples: np.ndarray, rate: int) -> np.ndarray:
    """Without the silence Kokoro leaves at the start and end, so the pacing is the script's."""
    loud = np.flatnonzero(np.abs(samples) > 0.01)
    if not len(loud):
        return samples
    pad = int(0.04 * rate)
    return samples[max(0, loud[0] - pad): loud[-1] + pad]
