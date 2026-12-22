"""Tests for the persistent PortAudio stream and the forced capture."""

import asyncio
import threading
import wave
from io import BytesIO

import numpy as np
import pytest
import sounddevice as sd

from shazam2mqtt.audio import AudioMonitor
from shazam2mqtt.sources import AudioSourceError, SoundDeviceSource


class FakeStream:
    """Stands in for ``sd.InputStream`` and records its lifecycle."""

    opened = []
    fail_next_read = False
    fail_start = False

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False
        FakeStream.opened.append(self)

    def start(self):
        if FakeStream.fail_start:
            raise sd.PortAudioError("device busy")

    def read(self, frames):
        if FakeStream.fail_next_read:
            FakeStream.fail_next_read = False
            raise sd.PortAudioError("device unplugged")
        return np.zeros((frames, self.kwargs["channels"]), dtype=np.int16), False

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def fake_stream(monkeypatch):
    FakeStream.opened = []
    FakeStream.fail_next_read = False
    FakeStream.fail_start = False
    monkeypatch.setattr(sd, "InputStream", FakeStream)


def test_reads_share_one_stream_and_stop_closes_it():
    async def run():
        src = SoundDeviceSource(sample_rate=8000, device=3)
        for frames in (8000, 8000, 80000):
            assert (await src.read(frames)).shape == (frames, 1)
        assert len(FakeStream.opened) == 1
        assert FakeStream.opened[0].kwargs["device"] == 3
        assert not FakeStream.opened[0].closed
        await src.stop()
        assert FakeStream.opened[0].closed

    asyncio.run(run())


def test_stream_is_reopened_after_a_portaudio_error():
    async def run():
        src = SoundDeviceSource(sample_rate=8000)
        await src.read(100)
        FakeStream.fail_next_read = True
        with pytest.raises(AudioSourceError):
            await src.read(100)
        assert FakeStream.opened[0].closed
        await src.read(100)
        assert len(FakeStream.opened) == 2

    asyncio.run(run())


def test_stream_that_does_not_start_is_closed():
    async def run():
        FakeStream.fail_start = True
        src = SoundDeviceSource(sample_rate=8000)
        with pytest.raises(AudioSourceError):
            await src.read(100)
        assert FakeStream.opened[0].closed

    asyncio.run(run())


def test_stop_waits_for_a_read_in_progress(monkeypatch):
    reading, release = threading.Event(), threading.Event()
    closed_during_read = []

    def slow_read(self, frames):
        reading.set()
        release.wait(timeout=5)
        closed_during_read.append(self.closed)
        return np.zeros((frames, 1), dtype=np.int16), False

    monkeypatch.setattr(FakeStream, "read", slow_read)

    async def run():
        src = SoundDeviceSource(sample_rate=8000)
        read = asyncio.create_task(src.read(100))
        assert await asyncio.to_thread(reading.wait, 5)
        stop = asyncio.create_task(src.stop())
        await asyncio.sleep(0.1)
        release.set()
        await asyncio.gather(read, stop)
        assert closed_during_read == [False]
        assert FakeStream.opened[0].closed

    asyncio.run(run())


def test_forced_listen_captures_in_a_quiet_room():
    async def run():
        monitor = AudioMonitor(capture_duration=2, sample_rate=8000)
        force_listen = asyncio.Event()
        force_listen.set()
        clips = []
        captured = asyncio.Event()

        async def on_trigger(wav):
            clips.append(wav)
            captured.set()

        task = asyncio.create_task(monitor.run(on_trigger=on_trigger, force_listen=force_listen))
        await asyncio.wait_for(captured.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert len(clips) == 1
        assert not force_listen.is_set()
        with wave.open(BytesIO(clips[0])) as wf:
            assert wf.getnframes() == 16000
        assert len(FakeStream.opened) == 1
        assert FakeStream.opened[0].closed

    asyncio.run(run())
