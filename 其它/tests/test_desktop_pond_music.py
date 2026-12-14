"""Verify the creek loop, device lifetime and retries without playing any sound."""

import os
import struct
import threading
import time
import unittest
import wave
from contextlib import contextmanager
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QObject
from PySide6.QtWidgets import QApplication
from reviewdesk_desktop import pond_music as music


class PondMusicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.parent = QObject()
        self.music = music.PondMusic(self.parent)
        self.errors = []
        self.music.failed.connect(self.errors.append)
        self.engine = self.music._playback

    def wait(self, predicate):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(.005)
        self.fail("Timed out waiting for pond music")

    def tearDown(self):
        self.music.close()
        self.wait(lambda: self.engine._thread is None)

    def test_packaged_wav_gain_and_seam(self):
        with wave.open(str(music.asset("creek-reverie.wav")), "rb") as track:
            self.assertEqual((2, 2, music._RATE), track.getparams()[:3])
            track.setpos(track.getnframes() - 17)
            tail = track.readframes(17)
            track.rewind()
            expected = tail + track.readframes(music._FRAMES - 17)
            track.setpos(track.getnframes() - 17)
            self.assertEqual(expected, music._block(track, 100))
            track.setpos(track.getnframes() - 17)
            softer = music._block(track, 25)
            fmt = f"<{music._FRAMES * 2}h"
            values = struct.unpack(fmt, expected)
            self.assertEqual(tuple(round(x / 4) for x in values), struct.unpack(fmt, softer))

    def test_device_reset_on_write_error_and_no_windows_volume_api(self):
        api = Mock(spec=["waveOutOpen", "waveOutPrepareHeader", "waveOutWrite", "waveOutReset",
                         "waveOutUnprepareHeader", "waveOutClose"])
        api.waveOutOpen.return_value = 0
        api.waveOutPrepareHeader.return_value = 0
        api.waveOutWrite.return_value = 1
        with (patch.object(music.ct, "WinDLL", return_value=api, create=True),
              patch.object(music.sys, "platform", "win32"),
              self.assertRaises(OSError), music._stream() as submit):
            submit(bytes(4 * music._FRAMES))
        self.assertEqual(music._BUFFERS, api.waveOutPrepareHeader.call_count)
        self.assertEqual(music._BUFFERS, api.waveOutUnprepareHeader.call_count)
        api.waveOutReset.assert_called_once()
        api.waveOutClose.assert_called_once()

    def test_pause_resume_and_volume_changes_never_overlap(self):
        started, ended, accepted = [], [], []

        @contextmanager
        def stream():
            started.append((threading.get_ident(), len(ended)))
            batch = []
            accepted.append(batch)

            def submit(data):
                if len(batch) == music._BUFFERS + 1:
                    return False
                batch.append(data)
                return True

            try:
                yield submit
            finally:
                ended.append(True)

        self.enterContext(patch.object(music, "_stream", stream))
        self.music.set_volume(0)
        self.music.set_active(True)
        self.assertIsNone(self.engine._thread)
        self.music.set_volume(25)
        self.wait(lambda: self.engine._position == music._FRAMES)
        for level in range(10, 101):
            self.music.set_volume(level)
        self.music.set_active(False)
        self.wait(lambda: self.engine._thread is None)
        self.assertEqual(1, len(ended))
        self.music.set_active(True)
        self.wait(lambda: self.engine._position == music._FRAMES * 2)
        self.music.set_volume(0)
        self.wait(lambda: self.engine._thread is None)
        self.assertEqual([0, 1], [closed for _, closed in started])
        self.assertTrue(all(ident != threading.get_ident() for ident, _ in started))
        self.assertEqual(2, len(ended))
        with wave.open(str(music.asset("creek-reverie.wav")), "rb") as track:
            track.setpos(music._FRAMES)
            self.assertEqual(track.readframes(music._FRAMES), accepted[1][0])
        self.assertEqual([], self.errors)

    def test_failed_device_can_retry_and_shutdown_suppresses_stale_errors(self):
        device = self.enterContext(patch.object(music, "_stream", side_effect=OSError("device gone")))
        self.music.set_active(True)
        self.wait(lambda: len(self.errors) == 1)
        self.assertNotIn("device gone", self.errors[0])
        self.music.set_active(True)
        self.wait(lambda: len(self.errors) == 2)
        self.assertEqual(2, device.call_count)
        self.music._error.emit(self.engine.ticket)
        self.music.close()
        self.music.close()
        self.music.set_active(True)
        self.music.set_volume(50)
        self.app.processEvents()
        self.assertEqual(2, device.call_count)
        self.assertEqual(2, len(self.errors))

    def test_deleting_parent_stops_the_worker(self):
        closed = threading.Event()

        @contextmanager
        def device():
            try:
                yield lambda data: False
            finally:
                closed.set()

        opened = self.enterContext(patch.object(music, "_stream", side_effect=device))
        self.music.set_active(True)
        self.wait(lambda: opened.called)
        self.parent.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.wait(closed.is_set)
