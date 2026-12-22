import asyncio
import socket
import wave
from io import BytesIO

import numpy as np
import pytest

from shazam2mqtt.audio import AudioCapture, AudioMonitor
from shazam2mqtt.config import Config
from shazam2mqtt.sources import AudioSourceError, SoundDeviceSource, UdpSource, create_source


def _send(port: int, payload: bytes, chunk: int = 1024) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for i in range(0, len(payload), chunk):
            sock.sendto(payload[i:i + chunk], ("127.0.0.1", port))
    finally:
        sock.close()


def _tone(seconds: float, rate: int, channels: int = 1, amp: int = 8000) -> np.ndarray:
    t = np.arange(int(seconds * rate)) / rate
    mono = (amp * np.sin(2 * np.pi * 440 * t)).astype(np.int16)
    if channels == 1:
        return mono
    return np.repeat(mono[:, None], channels, axis=1).reshape(-1)


async def _started(**kwargs) -> UdpSource:
    src = UdpSource(host="127.0.0.1", port=0, **kwargs)
    await src.start()
    return src


def test_reads_mono_stream():
    async def run():
        src = await _started(sample_rate=8000, channels=1, timeout=0.5)
        try:
            tone = _tone(0.5, 8000)
            _send(src.port, tone.astype("<i2").tobytes())
            out = await src.read(4000)
            assert out.shape == (4000, 1)
            assert out.dtype == np.int16
            np.testing.assert_array_equal(out[:, 0], tone)
        finally:
            await src.stop()

    asyncio.run(run())


def test_downmixes_stereo():
    async def run():
        src = await _started(sample_rate=8000, channels=2, timeout=0.5)
        try:
            left = np.full(800, 1000, dtype=np.int16)
            right = np.full(800, 3000, dtype=np.int16)
            inter = np.stack([left, right], axis=1).reshape(-1)
            _send(src.port, inter.astype("<i2").tobytes())
            out = await src.read(800)
            assert out.shape == (800, 1)
            assert np.all(out == 2000)
        finally:
            await src.stop()

    asyncio.run(run())


def test_pads_with_silence_when_stream_stops():
    async def run():
        src = await _started(sample_rate=8000, channels=1, timeout=0.2)
        try:
            _send(src.port, np.full(100, 500, dtype="<i2").tobytes())
            out = await src.read(1000)
            assert out.shape == (1000, 1)
            assert np.all(out[:100] == 500)
            assert np.all(out[100:] == 0)
            assert not src.streaming or src.buffered_seconds == 0
        finally:
            await src.stop()

    asyncio.run(run())


def test_rejects_unknown_sender():
    async def run():
        src = await _started(sample_rate=8000, channels=1, timeout=0.2, allowed_sender="10.9.9.9")
        try:
            _send(src.port, np.full(100, 500, dtype="<i2").tobytes())
            out = await src.read(100)
            assert np.all(out == 0)
            assert src.packets_rejected >= 1
        finally:
            await src.stop()

    asyncio.run(run())


def test_trims_partial_frames_and_caps_buffer():
    async def run():
        src = await _started(sample_rate=1000, channels=2, timeout=0.2, max_buffer_seconds=1)
        try:
            src._on_datagram(b"\x01\x00\x02\x00\x03", ("127.0.0.1", 1))  # 5 bytes -> 4 used
            assert len(src._buffer) == 4
            src._on_datagram(bytes(4 * 3000), ("127.0.0.1", 1))  # 3 s of audio
            assert len(src._buffer) == 4 * 1000  # capped at 1 s, frame aligned
        finally:
            await src.stop()

    asyncio.run(run())


def test_port_in_use_raises():
    async def run():
        a = await _started(sample_rate=8000)
        b = UdpSource(sample_rate=8000, host="127.0.0.1", port=a.port)
        try:
            with pytest.raises(AudioSourceError):
                await b.start()
        finally:
            await a.stop()

    asyncio.run(run())


def test_capture_to_wav_from_udp():
    async def run():
        src = await _started(sample_rate=8000, channels=1, timeout=0.5)
        try:
            cap = AudioCapture(duration=1, sample_rate=8000, source=src)
            _send(src.port, _tone(1.0, 8000).astype("<i2").tobytes())
            wav = await cap.capture_to_wav_async()
            with wave.open(BytesIO(wav)) as wf:
                assert wf.getnchannels() == 1
                assert wf.getframerate() == 8000
                assert wf.getnframes() == 8000
        finally:
            await src.stop()

    asyncio.run(run())


def test_monitor_triggers_on_udp_audio_and_goes_quiet():
    async def run():
        src = UdpSource(sample_rate=8000, host="127.0.0.1", port=0, timeout=0.3)
        monitor = AudioMonitor(
            noise_gate_db=-40,
            hysteresis_chunks=2,
            capture_duration=1,
            sample_rate=8000,
            quiet_hysteresis=2,
            source=src,
        )
        triggers, quiets = [], []

        async def on_trigger(wav):
            triggers.append(wav)

        async def on_quiet():
            quiets.append(True)

        task = asyncio.create_task(monitor.run(on_trigger=on_trigger, on_quiet=on_quiet))
        await asyncio.sleep(0.1)  # let the socket bind
        loud = _tone(3.2, 8000).astype("<i2").tobytes()
        # stream in real time-ish chunks
        for i in range(0, len(loud), 1600):
            _send(src.port, loud[i:i + 1600])
            await asyncio.sleep(0.05)
        await asyncio.sleep(3.5)  # stream stopped -> silence -> quiet
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(triggers) == 1
        assert quiets

    asyncio.run(run())


def _cfg(**overrides) -> Config:
    base = dict(
        device_name="t", mqtt_host="h", mqtt_port=1883, mqtt_user=None, mqtt_pass=None,
        noise_gate_db=-40, listen_duration=10, cooldown_seconds=60,
        same_song_cooldown_seconds=300, ha_discovery_prefix="homeassistant", ha_enabled=True,
        sample_rate=48000, sound_device=None, noise_level_interval=5.0, noise_level_delta=3.0,
        required_no_matches=2, quiet_hysteresis=5,
    )
    base.update(overrides)
    return Config(**base)


def test_create_source_from_config():
    udp = create_source(_cfg(audio_source="udp", udp_port=7000, udp_channels=2))
    assert isinstance(udp, UdpSource)
    assert (udp.port, udp.channels, udp.sample_rate) == (7000, 2, 48000)
    assert isinstance(create_source(_cfg()), SoundDeviceSource)
    with pytest.raises(ValueError):
        create_source(_cfg(audio_source="rtsp"))


def test_config_reads_udp_env(monkeypatch):
    monkeypatch.setenv("AUDIO_SOURCE", "UDP")
    monkeypatch.setenv("UDP_PORT", "6060")
    monkeypatch.setenv("UDP_CHANNELS", "2")
    monkeypatch.setenv("UDP_ALLOWED_SENDER", "192.168.3.212")
    cfg = Config.from_env()
    assert cfg.audio_source == "udp"
    assert cfg.udp_port == 6060
    assert cfg.udp_channels == 2
    assert cfg.udp_allowed_sender == "192.168.3.212"
