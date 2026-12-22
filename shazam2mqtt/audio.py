"""Audio capture, RMS-based noise gate and the monitor loop.

Audio comes from a pluggable source (see :mod:`shazam2mqtt.sources`): a local
sound card through sounddevice, or a raw PCM stream over UDP.
"""

import asyncio
import logging
import time
import wave
from io import BytesIO
from typing import Callable

import numpy as np

from shazam2mqtt.sources import AudioSourceError, SoundDeviceSource

logger = logging.getLogger(__name__)

CHANNELS = 1
DTYPE = np.int16
CHUNK_SECONDS = 1
DEFAULT_SAMPLE_RATE = 44100


def rms_to_dbfs(rms: float) -> float:
    """Convert RMS amplitude to dBFS for int16 audio."""
    if rms <= 0:
        return -np.inf
    return 20 * np.log10(rms / 32768.0)


def compute_dbfs(chunk: np.ndarray) -> float:
    rms = np.sqrt(np.mean(chunk.astype(np.float64) ** 2))
    return rms_to_dbfs(rms)


def list_input_devices() -> str:
    """Return a human-readable list of available input devices."""
    try:
        import sounddevice as sd

        devices = sd.query_devices()
        lines = ["Available audio devices:"]
        for i, dev in enumerate(devices):
            if dev["max_input_channels"] > 0:
                default_marker = " (DEFAULT)" if i == sd.default.device[0] else ""
                lines.append(
                    f"  [{i}] {dev['name']} — "
                    f"{dev['max_input_channels']} ch @ {int(dev['default_samplerate'])} Hz"
                    f"{default_marker}"
                )
        return "\n".join(lines)
    except Exception as exc:
        return f"Could not list audio devices: {exc}"


class NoiseGate:
    """Monitors incoming audio and triggers capture when loud enough."""

    def __init__(self, threshold_db: float, hysteresis_chunks: int = 3):
        self.threshold_db = threshold_db
        self.hysteresis_chunks = hysteresis_chunks
        self._loud_streak = 0

    def process(self, chunk: np.ndarray) -> bool:
        rms = np.sqrt(np.mean(chunk.astype(np.float64) ** 2))
        db = rms_to_dbfs(rms)
        if db > self.threshold_db:
            self._loud_streak += 1
        else:
            self._loud_streak = 0
        return self._loud_streak >= self.hysteresis_chunks

    def reset(self):
        self._loud_streak = 0


class AudioCapture:
    """Capture fixed-duration audio from an audio source.

    Without an explicit ``source`` this records from the default (or given)
    sound card, as in earlier versions.
    """

    def __init__(
        self,
        duration: int = 10,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        channels: int = CHANNELS,
        device: int | None = None,
        source=None,
    ):
        self.duration = duration
        self.sample_rate = sample_rate
        self.channels = channels
        self.device = device
        self.source = source or SoundDeviceSource(sample_rate, device=device, channels=channels)

    def _rec_kwargs(self, frames: int) -> dict:
        kwargs = {
            "frames": frames,
            "samplerate": self.sample_rate,
            "channels": self.channels,
            "dtype": DTYPE,
            "blocking": True,
        }
        if self.device is not None:
            kwargs["device"] = self.device
        return kwargs

    def capture(self) -> bytes:
        """Record from the sound card and return raw int16 bytes (not WAV wrapped)."""
        import sounddevice as sd

        logger.info("Capturing %d s of audio …", self.duration)
        frames = self.duration * self.sample_rate
        recording = sd.rec(**self._rec_kwargs(frames))
        return recording.tobytes()

    def to_wav(self, raw: bytes) -> bytes:
        """Wrap raw int16 mono samples in an in-memory WAV file."""
        buf = BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)  # int16 = 2 bytes
            wf.setframerate(self.sample_rate)
            wf.writeframes(raw)
        return buf.getvalue()

    def capture_to_wav(self) -> bytes:
        """Capture from the sound card and return a complete in-memory WAV file."""
        return self.to_wav(self.capture())

    async def capture_to_wav_async(self) -> bytes:
        """Capture ``duration`` seconds from the source and return WAV bytes."""
        logger.info("Capturing %d s of audio …", self.duration)
        chunk = await self.source.read(self.duration * self.sample_rate)
        return self.to_wav(chunk.astype(np.int16).tobytes())


class NoiseLevelThrottler:
    """Throttle noise-level MQTT publishes: only emit when the value
    changes significantly or enough time has passed.
    """

    def __init__(
        self,
        callback: Callable[[float], None],
        min_interval: float = 5.0,
        min_delta: float = 3.0,
    ):
        self.callback = callback
        self.min_interval = min_interval
        self.min_delta = min_delta
        self._last_db: float | None = None
        self._last_time = 0.0

    def maybe_publish(self, db: float) -> None:
        now = time.time()
        elapsed = now - self._last_time
        delta = abs(db - self._last_db) if self._last_db is not None else float("inf")

        if elapsed >= self.min_interval or delta >= self.min_delta:
            self.callback(db)
            self._last_db = db
            self._last_time = now


class AudioMonitor:
    """Continuously monitors the mic and yields trigger events + noise levels.

    When the noise gate fires, this class captures a full clip and passes
    it to the async ``on_trigger`` callback.  When the room has been quiet
    for ``quiet_hysteresis`` consecutive chunks, it calls ``on_quiet``.
    """

    def __init__(
        self,
        noise_gate_db: float = -40.0,
        hysteresis_chunks: int = 3,
        capture_duration: int = 10,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        device: int | None = None,
        noise_level_interval: float = 5.0,
        noise_level_delta: float = 3.0,
        quiet_hysteresis: int = 5,
        source=None,
    ):
        self.gate = NoiseGate(noise_gate_db, hysteresis_chunks)
        self.source = source or SoundDeviceSource(sample_rate, device=device)
        self.capture = AudioCapture(
            duration=capture_duration,
            sample_rate=sample_rate,
            device=device,
            source=self.source,
        )
        self.sample_rate = sample_rate
        self.device = device
        self.noise_level_interval = noise_level_interval
        self.noise_level_delta = noise_level_delta
        self.quiet_hysteresis = quiet_hysteresis
        self._chunk_samples = int(sample_rate * CHUNK_SECONDS)
        self._quiet_streak = 0

    async def run(
        self,
        on_trigger: Callable[[bytes], None],
        on_noise_level: Callable[[float], None] | None = None,
        on_quiet: Callable[[], None] | None = None,
        force_listen: asyncio.Event | None = None,
    ) -> None:
        await self.source.start()
        logger.info(self.source.describe())
        logger.info(
            "Audio monitor started (threshold=%.1f dBFS, hysteresis=%d s, "
            "sample_rate=%d Hz, source=%s, quiet_hysteresis=%d s)",
            self.gate.threshold_db,
            self.gate.hysteresis_chunks,
            self.sample_rate,
            type(self.source).__name__,
            self.quiet_hysteresis,
        )

        throttler = (
            NoiseLevelThrottler(
                on_noise_level,
                min_interval=self.noise_level_interval,
                min_delta=self.noise_level_delta,
            )
            if on_noise_level
            else None
        )

        try:
            await self._loop(on_trigger, throttler, on_quiet, force_listen)
        finally:
            await self.source.stop()

    async def _loop(self, on_trigger, throttler, on_quiet, force_listen) -> None:
        while True:
            try:
                if force_listen is not None and force_listen.is_set():
                    force_listen.clear()
                    logger.info("Forced listen requested — capturing now")
                    wav = await self.capture.capture_to_wav_async()
                    await on_trigger(wav)
                    self._quiet_streak = 0
                    self.gate.reset()
                    continue

                chunk = await self.source.read(self._chunk_samples)
                db = compute_dbfs(chunk)
                logger.debug("Noise level: %.1f dBFS", db)

                if throttler is not None:
                    throttler.maybe_publish(db)

                triggered = self.gate.process(chunk)
                if triggered:
                    self._quiet_streak = 0
                    logger.info("Noise gate triggered (%.1f dBFS)", db)
                    wav = await self.capture.capture_to_wav_async()
                    await on_trigger(wav)
                    await asyncio.sleep(1)
                    self.gate.reset()
                else:
                    self._quiet_streak += 1
                    if on_quiet and self._quiet_streak >= self.quiet_hysteresis:
                        logger.info("Room quiet for %d s", self.quiet_hysteresis)
                        await on_quiet()
                        self._quiet_streak = 0
            except AudioSourceError as exc:
                logger.error("Audio source error: %s", exc)
                await asyncio.sleep(5)
            except Exception as exc:
                logger.exception("Unexpected error in audio monitor: %s", exc)
                await asyncio.sleep(1)
