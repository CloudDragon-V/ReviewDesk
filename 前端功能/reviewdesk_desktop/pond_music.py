"""Loop the original creek music on a private Windows PCM stream."""

import ctypes as ct
import struct
import sys
import threading
import time
import wave
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress

from PySide6.QtCore import QObject, Qt, Signal

from .pond_assets import asset

_RATE = 22_050
_FRAMES = 882  # 40 ms of stereo signed 16-bit PCM
_BUFFERS = 3
_IN_QUEUE = 0x10


class _Header(ct.Structure):
    """WinMM WAVEHDR includes pointer-sized fields even on 64-bit Windows."""

    _fields_ = [
        ("data", ct.c_void_p), ("length", ct.c_uint32), ("recorded", ct.c_uint32),
        ("user", ct.c_size_t), ("flags", ct.c_uint32), ("loops", ct.c_uint32),
        ("next", ct.c_void_p), ("reserved", ct.c_size_t),
    ]


def _check(status: int) -> None:
    if status:
        raise OSError("无法播放鱼塘配乐。")


@contextmanager
def _stream() -> Generator[Callable[[bytes], bool]]:
    """Keep buffers pinned until waveOutReset returns them to the application."""
    if sys.platform != "win32":
        raise OSError("需要 Windows 音频设备。")
    api = ct.WinDLL("winmm.dll", winmode=0x800)  # System32
    handle = ct.c_void_p()
    fmt = struct.pack("<HHIIHHH", 1, 2, _RATE, 4 * _RATE, 4, 16, 0)
    size = ct.sizeof(_Header)
    buffers = [ct.create_string_buffer(4 * _FRAMES) for _ in range(_BUFFERS)]
    headers = []
    index = 0

    def submit(pcm: bytes) -> bool:
        nonlocal index
        header = headers[index]
        if header.flags & _IN_QUEUE:
            return False
        buffers[index].raw = pcm
        _check(api.waveOutWrite(handle, ct.byref(header), size))
        index = (index + 1) % len(buffers)
        return True

    _check(api.waveOutOpen(ct.byref(handle), -1, fmt, 0, 0, 0))
    try:
        for buffer in buffers:
            header = _Header(ct.addressof(buffer), len(buffer))
            _check(api.waveOutPrepareHeader(handle, ct.byref(header), size))
            headers.append(header)
        yield submit
    finally:
        api.waveOutReset(handle)
        for header in headers:
            api.waveOutUnprepareHeader(handle, ct.byref(header), size)
        api.waveOutClose(handle)


def _block(track: wave.Wave_read, volume: int) -> bytes:
    """Fill a block across the loop boundary. Change only these music samples."""
    data = bytearray(track.readframes(_FRAMES))
    if len(data) < 4 * _FRAMES:
        track.rewind()
        data.extend(track.readframes(_FRAMES - len(data) // 4))
    if len(data) != 4 * _FRAMES:
        raise OSError("配乐音频不完整。")
    if volume < 100:
        samples = memoryview(data).cast("h")
        for i, sample in enumerate(samples):
            samples[i] = round(sample * volume / 100)
    return bytes(data)


class _Playback:
    """A single lazy worker. Release the file and device even on a temporary pause."""

    def __init__(self, report: Callable[[int], None]):
        self._report = report
        self._lock = threading.Condition()
        self._thread: threading.Thread | None = None
        self._position = 0
        self._volume = 0
        self.ticket = 0

    def set_level(self, value: int) -> None:
        with self._lock:
            self.ticket += 1
            self._volume = value
            if value and self._thread is None:
                self._thread = threading.Thread(target=self._run, name="PondMusic", daemon=True)
                try:
                    self._thread.start()
                except RuntimeError:
                    self._thread = None
                    self._report(self.ticket)
            self._lock.notify()

    def stop(self) -> None:
        self.set_level(0)

    def _run(self) -> None:
        while True:
            with self._lock:
                if not self._volume:
                    self._thread = None
                    return
                ticket = self.ticket
            try:
                self._play()
            except (OSError, EOFError, ValueError, wave.Error, struct.error):
                with self._lock:
                    if self.ticket == ticket:
                        self._volume = 0
                        with suppress(RuntimeError):  # Parent window may already have been deleted.
                            self._report(ticket)

    def _play(self) -> None:
        with wave.open(str(asset("creek-reverie.wav")), "rb") as track:
            if (track.getparams()[:3] != (2, 2, _RATE) or track.getnframes() < _FRAMES
                    or track.getcomptype() != "NONE"):
                raise OSError("鱼塘配乐格式不匹配。")
            track.setpos(self._position % track.getnframes())
            with _stream() as submit:
                queued = 0
                while True:
                    with self._lock:
                        if not self._volume:
                            return
                        volume = self._volume
                    block = _block(track, volume)
                    deadline = time.monotonic() + 3
                    while not submit(block):
                        with self._lock:
                            if not self._volume:
                                return
                            if time.monotonic() >= deadline:
                                raise OSError("音频设备未响应。")
                            self._lock.wait(.015)
                    # Only advance the resume point when the oldest buffer has finished.
                    if queued == _BUFFERS:
                        self._position = (self._position + _FRAMES) % track.getnframes()
                    else:
                        queued += 1


class PondMusic(QObject):
    """Local background loop controlled independently of the desktop click sounds."""

    failed = Signal(str)
    _error = Signal(int)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._error.connect(self._on_error, Qt.ConnectionType.QueuedConnection)
        self._playback = _Playback(self._error.emit)
        self.destroyed.connect(self._playback.stop)
        self._volume = 25
        self._active = self._closed = False

    def _on_error(self, ticket: int) -> None:
        if self._active and not self._closed and self._volume and ticket == self._playback.ticket:
            self.failed.emit("配乐暂时无法播放，请检查音频设备后重新开启。")

    def set_volume(self, volume: int) -> None:
        """Scale just the pond music. Zero pauses the stream."""
        self._volume = max(0, min(100, volume))
        if self._active and not self._closed:
            self._playback.set_level(self._volume)

    def set_active(self, active: bool) -> None:
        """Resume, retry a failed start or pause without losing the position."""
        if not self._closed:
            self._active = active
            self._playback.set_level(self._volume if active else 0)

    def close(self) -> None:
        """Permanently stop playback and suppress late device notifications."""
        self._closed = True
        self._playback.stop()
