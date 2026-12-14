"""Short local click sounds. No audio files, device probing or system volume changes."""

import io
import math
import random
import struct
import threading
import time
import wave
from functools import lru_cache

DEFAULT_VOLUME = 35
_RATE = 22_050
# Name, duration (ms), frequency sweep (Hz), overtone ratio, breath, delayed tap (ms).
_TONES = (
    ("轻触", 32, 1080, 570, 1.60, .24, 0),
    ("木扣", 44,  525, 365, 2.78, .12, 0),
    ("水滴", 65,  670, 1830, 2.0, .02, 0),
    ("气泡", 55,  350, 1120, 1.5, .05, 0),
    ("玻璃", 74, 1570, 1550, 2.6, .01, 0),
    ("拨弦", 82,  753, 720, 3.00, .10, 0),
    ("微风", 56,  930, 450, 1.25, .85, 0),
    ("星点", 60, 2020, 2230, 1.5, .02, 0),
    ("双击", 29, 1260, 820, 2.15, .28, 26),
    ("回声", 54,  848, 594, 1.33, .08, 33),
)
TONE_NAMES: tuple[str, ...] = tuple(tone[0] for tone in _TONES)


@lru_cache(maxsize=24)
def wave_bytes(index: int, volume: int = DEFAULT_VOLUME) -> bytes:
    """Render a compact mono PCM WAV in memory. Scale samples, never the audio device."""
    if not 0 <= index < len(_TONES) or not 0 <= volume <= 100:
        raise ValueError("音色编号或音量超出范围。")
    _, duration, start, end, ratio, breath, delay = _TONES[index]
    count, lag = round(_RATE * duration / 1000), round(_RATE * delay / 1000)
    samples = [0.] * (count + lag)
    rng = random.Random(index)
    noise = 0.
    for i in range(count):
        t = i / _RATE
        u = i / (count - 1)
        # Integrate a linear pitch glide. Taper both ends to avoid hard PCM edges.
        phase = math.tau * t * (start + .5 * (end - start) * u)
        envelope = min(1., t / .0008, (1 - u) * 10) * math.exp(-4.6 * u)
        tone = math.sin(phase) + .29 * math.sin(phase * ratio) * math.exp(-3 * u)
        noise = .48 * noise + .52 * rng.uniform(-1., 1.)
        value = envelope * ((1 - breath) * tone + breath * noise)
        samples[i] += value
        if lag:
            samples[i + lag] += value * .57
    gain = volume * 95 / max(abs(v) for v in samples)
    pcm = struct.pack(f"<{len(samples)}h", *(round(s * gain) for s in samples))
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, _RATE, len(samples), "NONE", "not compressed"))
        wav.writeframes(pcm)
    return output.getvalue()


def _play_wave(data: bytes) -> None:
    import winsound

    # SND_MEMORY cannot be combined with SND_ASYNC. Only the worker waits for playback.
    winsound.PlaySound(data, winsound.SND_MEMORY | winsound.SND_SYNC | winsound.SND_NODEFAULT)


class ClickSounds:
    """One lazy audio worker with a single replaceable request for rapid clicks."""

    def __init__(self) -> None:
        self._ready = threading.Condition()
        self._pending: tuple[int, int, float] | None = None
        self._worker: threading.Thread | None = None
        self._closed = False

    def play(self, index: int, volume: int = DEFAULT_VOLUME) -> None:
        """Offer a click without waiting for synthesis or playback."""
        with self._ready:
            if self._closed or not 0 <= index < len(_TONES):
                return
            if volume <= 0:
                self._pending = None
                return
            self._pending = (index, min(volume, 100), time.monotonic())
            if self._worker is None:
                self._worker = threading.Thread(target=self._run, name="ClickSounds", daemon=True)
                try:
                    self._worker.start()
                except RuntimeError:
                    self.close()
            self._ready.notify()

    def _run(self) -> None:
        while True:
            with self._ready:
                self._ready.wait_for(lambda: self._closed or self._pending is not None)
                if self._closed or self._pending is None:
                    return
                index, volume, queued = self._pending
                self._pending = None
            if time.monotonic() - queued > .09:
                continue
            try:
                _play_wave(wave_bytes(index, volume))
            except (ImportError, OSError, RuntimeError):
                # An absent device or unavailable sound backend should leave the UI usable.
                self.close()
                return

    def close(self) -> None:
        """Discard queued clicks and let any short in-flight sound finish off the UI thread."""
        with self._ready:
            self._closed = True
            self._pending = None
            self._ready.notify()
