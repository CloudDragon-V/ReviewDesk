"""Check the offline PCM and threading contract without opening an audio device."""

import io
import struct
import threading
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import Mock, patch

from reviewdesk_desktop import click_sounds as sounds


def samples(data: bytes) -> tuple[int, ...]:
    with wave.open(io.BytesIO(data)) as wav:
        return struct.unpack(f"<{wav.getnframes()}h", wav.readframes(wav.getnframes()))


class ClickSoundTests(unittest.TestCase):
    def test_distinct_short_pcm_tones_with_soft_edges_and_headroom(self):
        self.assertEqual(10, len(set(sounds.TONE_NAMES)))
        tones = [sounds.wave_bytes(i) for i in range(10)]
        self.assertEqual(10, len(set(tones)))
        for index, data in enumerate(tones):
            with self.subTest(index=index), wave.open(io.BytesIO(data)) as wav:
                self.assertEqual((1, 2, "NONE"), (wav.getnchannels(), wav.getsampwidth(), wav.getcomptype()))
                self.assertTrue(.02 <= wav.getnframes() / wav.getframerate() < .1)
                values = samples(data)
                self.assertEqual((0, 0), (values[0], values[-1]))
                peak = max(map(abs, values))
                self.assertTrue(1000 < peak < 4000)
                self.assertLess(peak, max(map(abs, samples(sounds.wave_bytes(index, 100)))))
                self.assertFalse(any(samples(sounds.wave_bytes(index, 0))))
                self.assertEqual(data, sounds.wave_bytes(index))

    def test_synchronous_memory_sound_never_uses_default_beep(self):
        api = SimpleNamespace(PlaySound=Mock(), SND_MEMORY=4, SND_SYNC=0, SND_NODEFAULT=2)
        with patch.dict("sys.modules", winsound=api):
            sounds._play_wave(b"fake")
        api.PlaySound.assert_called_once_with(b"fake", 6)

    def test_muted_closed_or_unknown_tones_never_start_audio(self):
        engine = sounds.ClickSounds()
        with patch.object(sounds, "_play_wave") as player:
            engine.play(0, 0)
            engine.play(-1)
            engine.play(10)
            engine.close()
            engine.close()
            engine.play(0)
            self.assertIsNone(engine._worker)
            player.assert_not_called()
        with self.assertRaises(ValueError):
            sounds.wave_bytes(-1)

    def test_burst_replaces_waiting_click_and_close_discards_remaining(self):
        engine = sounds.ClickSounds()
        started, second = threading.Event(), threading.Event()
        release, finished = threading.Event(), threading.Event()
        played = []

        def wait_for_release(data):
            played.append((threading.get_ident(), data))
            if len(played) == 1:
                started.set()
                release.wait(2)
            else:
                second.set()
                finished.wait(2)

        with patch.object(sounds, "_play_wave", wait_for_release), patch.object(sounds, "time") as clock:
            clock.monotonic.return_value = 0.
            try:
                engine.play(0)
                self.assertTrue(started.wait(2))
                for i in range(100):
                    engine.play(i % 10)
                release.set()
                self.assertTrue(second.wait(2))
                engine.play(4)
            finally:
                engine.close()
                release.set()
                finished.set()
                if engine._worker:
                    engine._worker.join(2)
        self.assertEqual([sounds.wave_bytes(0), sounds.wave_bytes(9)], [data for _, data in played])
        self.assertNotEqual(threading.get_ident(), played[0][0])
        self.assertEqual(played[0][0], played[1][0])
        assert engine._worker is not None
        self.assertTrue(engine._worker.daemon)
        self.assertFalse(engine._worker.is_alive())

    def test_unavailable_device_fails_silently_and_stops_worker(self):
        engine = sounds.ClickSounds()
        with patch.object(sounds, "_play_wave", side_effect=RuntimeError("no device")) as player:
            engine.play(6)
            assert engine._worker is not None
            engine._worker.join(2)
            self.assertFalse(engine._worker.is_alive())
            engine.play(1)
            player.assert_called_once()
