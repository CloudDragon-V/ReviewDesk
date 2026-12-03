"""Render the original Creek Reverie loop using only the Python standard library.

This is deterministic additive synthesis of a newly authored score, not a model
generation or a recording of acoustic instruments. No samples are downloaded.
"""

from array import array
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
import wave


SAMPLE_RATE = 22050
BPM = 72
BEAT = 60 / BPM
BARS = 16
DURATION = BARS * 4 * BEAT
FRAME_COUNT = round(DURATION * SAMPLE_RATE)
OUTPUT = Path(__file__).resolve().parents[2] / "前端功能/web/src/assets/fishing/creek-reverie.wav"

# A quiet C-major / relative-minor sequence. The melodic phrases have deliberate
# rests so the accompaniment remains unobtrusive beside the code editor.
CHORDS = [
    [48, 55, 59, 64], [45, 52, 55, 60], [41, 48, 55, 57], [43, 50, 57, 62],
    [48, 55, 59, 64], [45, 52, 55, 60], [41, 48, 55, 57], [43, 50, 55, 59],
    [52, 55, 59, 62], [45, 52, 55, 60], [41, 48, 52, 57], [43, 50, 57, 62],
    [48, 55, 59, 64], [41, 48, 55, 57], [43, 50, 55, 59], [48, 55, 59, 62],
]
# Tuples are (beat within bar, MIDI pitch, sounding length in beats).
MELODY = [
    [(0.5, 64, 1.2), (2, 67, 1.5)], [(0, 69, 1.5), (2.5, 67, 1)],
    [(0.5, 64, 1), (2, 62, 1.4)], [(0, 62, 1), (1.5, 59, 1.5)],
    [(0.5, 64, 1), (2, 67, 1), (3, 71, 0.8)], [(0.5, 69, 1.5)],
    [(0, 67, 1.5), (2, 64, 1.5)], [(0.5, 62, 2)],
    [(0, 67, 1.2), (1.5, 71, 1.4)], [(0.5, 69, 1.2), (2, 64, 1.4)],
    [(0, 65, 1.2), (1.5, 64, 1), (3, 60, 0.8)], [(0.5, 62, 1.5), (2.5, 67, 1)],
    [(0, 64, 1.5), (2, 62, 1)], [(0.5, 60, 2)],
    [(0, 59, 1), (1.5, 62, 1.5)], [(0.5, 64, 2)],
]


def render() -> dict:
    """Write stereo PCM16 and a provenance/technical report; return that report."""
    left = array("d", [0.0]) * FRAME_COUNT
    right = array("d", [0.0]) * FRAME_COUNT

    def note(start: float, midi: int, duration: float, gain: float, pan: float, pad: bool = False) -> None:
        # Circular deposition carries the final reverb/note tails into the first
        # bar, avoiding a silence gap at the native audio element's loop point.
        frequency = 440 * 2 ** ((midi - 69) / 12)
        total = duration + (1.8 if pad else 2.4)
        size = round(total * SAMPLE_RATE)
        offset = round(start * SAMPLE_RATE)
        phase_step = 2 * math.pi * frequency / SAMPLE_RATE
        attack = .65 if pad else .018
        lg = math.sqrt((1 - pan) / 2) * gain
        rg = math.sqrt((1 + pan) / 2) * gain
        for i in range(size):
            t = i / SAMPLE_RATE
            attack_envelope = min(1.0, t / attack)
            if pad:
                release = max(0, t - duration)
                envelope = attack_envelope * math.exp(-release * 2.7)
                value = (math.sin(phase_step * i) + .16 * math.sin(phase_step * 2 * i)) * envelope
            else:
                release = max(0, t - duration)
                envelope = attack_envelope * math.exp(-t * .92 - release * 2.4)
                # Mellow hammer/plucked-string tone: upper partials decay sooner.
                value = envelope * (math.sin(phase_step * i)
                    + .22 * math.exp(-t * 1.6) * math.sin(phase_step * 2.002 * i)
                    + .10 * math.exp(-t * 2.1) * math.sin(phase_step * 3.004 * i)
                    + .035 * math.exp(-t * 3) * math.sin(phase_step * 4.008 * i))
            # A short release reaches zero even at the final sample of a voice.
            value *= min(1.0, (size - i) / (SAMPLE_RATE * .04))
            index = (offset + i) % FRAME_COUNT
            left[index] += value * lg
            right[index] += value * rg

    for bar, chord in enumerate(CHORDS):
        base = bar * 4 * BEAT
        for voice, pitch in enumerate(chord[:3]):
            note(base, pitch, 3.8 * BEAT, .014, (voice - 1) * .4, pad=True)
        for step, voice in enumerate([0, 2, 1, 3]):
            note(base + step * BEAT + .03, chord[voice] + 12, .85 * BEAT,
                 .062 if step % 2 == 0 else .047, -.24 if step % 2 == 0 else .24)
        for beat, pitch, length in MELODY[bar]:
            note(base + beat * BEAT, pitch, length * BEAT, .10, .08)

    # Circular, feed-forward stereo room reflections: no unstable feedback or
    # random noise, and the exact same sound can be rebuilt on any Python host.
    dry_left, dry_right = array("d", left), array("d", right)
    for seconds, level in [(.173, .20), (.317, .14), (.491, .10), (.733, .065), (1.109, .04)]:
        delay = round(seconds * SAMPLE_RATE)
        for i in range(FRAME_COUNT):
            previous = (i - delay) % FRAME_COUNT
            left[i] += dry_right[previous] * level
            right[i] += dry_left[previous] * level
    # Remove any DC offset before normalizing; retain substantial headroom.
    for channel in (left, right):
        mean = sum(channel) / FRAME_COUNT
        for i in range(FRAME_COUNT):
            channel[i] -= mean
    peak = max(max(map(abs, left)), max(map(abs, right)))
    scale = .62 / peak
    pcm = array("h")
    energy = 0.0
    for lsample, rsample in zip(left, right):
        lsample *= scale
        rsample *= scale
        energy += lsample * lsample + rsample * rsample
        pcm.extend((round(lsample * 32767), round(rsample * 32767)))
    if sys.byteorder != "little":
        pcm.byteswap()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(OUTPUT), "wb") as stream:
        stream.setparams((2, 2, SAMPLE_RATE, FRAME_COUNT, "NONE", "not compressed"))
        stream.writeframes(pcm.tobytes())
    report = {
        "title": "林间慢时光 / Creek Reverie",
        "creation": "Original score and deterministic local additive synthesis; no model, external samples or recordings.",
        "tool": "Python standard library; compose_fishing_music.py",
        "date": "2026-12-03",
        "bpm": BPM, "bars": BARS, "duration_seconds": FRAME_COUNT / SAMPLE_RATE,
        "sample_rate": SAMPLE_RATE, "channels": 2, "bits_per_sample": 16,
        "peak": .62, "rms": math.sqrt(energy / (2 * FRAME_COUNT)),
        "boundary_step": max(abs(left[0] - left[-1]), abs(right[0] - right[-1])) * scale,
        "bytes": OUTPUT.stat().st_size, "sha256": sha256(OUTPUT.read_bytes()).hexdigest(),
        "score": {"chords_midi": CHORDS, "melody_midi": MELODY},
    }
    OUTPUT.with_suffix(".json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    info = render()
    print(json.dumps({key: value for key, value in info.items() if key != "score"}, ensure_ascii=False, indent=2))
