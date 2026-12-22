"""Audio sources for shazam2mqtt.

Every source delivers mono int16 audio in fixed-size blocks through an
async ``read(frames)`` call, so the noise gate and the capture logic do not
need to know where the audio comes from.

* :class:`SoundDeviceSource` records from a local sound card (PortAudio).
* :class:`UdpSource` receives a raw PCM stream over UDP, for example from an
  ESPHome device with a microphone or a USB sound card, or from
  ``ffmpeg``/``arecord`` on another machine.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time

import numpy as np

logger = logging.getLogger(__name__)

DTYPE = np.int16
BYTES_PER_SAMPLE = 2  # signed 16-bit little-endian


class AudioSourceError(Exception):
    """Raised when a source cannot deliver audio (device missing, port busy …)."""


class SoundDeviceSource:
    """Read audio from a local input device via ``sounddevice``/PortAudio.

    One ``InputStream`` stays open between reads. After a PortAudio error the
    stream is closed, and the next read opens a new one.
    """

    def __init__(self, sample_rate: int, device: int | None = None, channels: int = 1):
        self.sample_rate = sample_rate
        self.device = device
        self.channels = channels
        self._stream = None
        # Closing a PortAudio stream while another thread reads it can crash.
        self._stream_lock = threading.Lock()

    async def start(self) -> None:
        # Import lazily: hosts that only use the UDP source do not need PortAudio.
        try:
            import sounddevice  # noqa: F401
        except OSError as exc:  # libportaudio missing
            raise AudioSourceError(f"PortAudio not available: {exc}") from exc

    async def stop(self) -> None:
        await asyncio.to_thread(self._close)

    def describe(self) -> str:
        from shazam2mqtt.audio import list_input_devices

        return list_input_devices()

    def _open(self):
        import sounddevice as sd

        kwargs = {
            "samplerate": self.sample_rate,
            "channels": self.channels,
            "dtype": DTYPE,
            "blocksize": self.sample_rate,
        }
        if self.device is not None:
            kwargs["device"] = self.device
        stream = sd.InputStream(**kwargs)
        try:
            stream.start()
        except sd.PortAudioError:
            stream.close()
            raise
        return stream

    def _close(self) -> None:
        with self._stream_lock:
            self._discard_stream()

    def _discard_stream(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.close()

    def _read(self, frames: int) -> np.ndarray:
        import sounddevice as sd

        with self._stream_lock:
            try:
                if self._stream is None:
                    self._stream = self._open()
                chunk, overflowed = self._stream.read(frames)
            except sd.PortAudioError as exc:
                self._discard_stream()
                raise AudioSourceError(f"PortAudio error: {exc}") from exc
        if overflowed:
            logger.debug("Input overflow: some samples were lost")
        return chunk

    async def read(self, frames: int) -> np.ndarray:
        chunk = await asyncio.to_thread(self._read, frames)
        if chunk.ndim == 2 and chunk.shape[1] > 1:
            chunk = chunk.mean(axis=1, dtype=np.float64).astype(DTYPE).reshape(-1, 1)
        return chunk


class _UdpProtocol(asyncio.DatagramProtocol):
    def __init__(self, source: "UdpSource"):
        self.source = source

    def datagram_received(self, data: bytes, addr) -> None:  # noqa: D401
        self.source._on_datagram(data, addr)

    def error_received(self, exc: Exception) -> None:
        logger.warning("UDP socket error: %s", exc)


class UdpSource:
    """Receive raw PCM audio (signed 16-bit little-endian) over UDP.

    The sender streams interleaved samples with ``channels`` channels at
    ``sample_rate`` Hz, with no header.  Packets may have any size; a packet
    that does not hold whole frames is trimmed.  Multi-channel audio is
    mixed down to mono.

    While no packets arrive, :meth:`read` returns silence after ``timeout``
    seconds instead of blocking forever.  The noise gate then sees a quiet
    room, so Home Assistant shows the idle state when the sender stops.
    """

    def __init__(
        self,
        sample_rate: int,
        host: str = "0.0.0.0",
        port: int = 6056,
        channels: int = 1,
        timeout: float = 2.0,
        max_buffer_seconds: float = 30.0,
        allowed_sender: str | None = None,
    ):
        if channels < 1:
            raise ValueError("channels must be >= 1")
        self.sample_rate = sample_rate
        self.host = host
        self.port = port
        self.channels = channels
        self.timeout = timeout
        self.allowed_sender = allowed_sender or None
        self._frame_bytes = BYTES_PER_SAMPLE * channels
        self._max_buffer = int(max_buffer_seconds * sample_rate) * self._frame_bytes
        self._buffer = bytearray()
        self._data_event = asyncio.Event()
        self._transport: asyncio.DatagramTransport | None = None
        self._last_packet = 0.0
        self._last_sender: str | None = None
        self._streaming = False
        self.packets_received = 0
        self.packets_rejected = 0

    # ------------------------------------------------------------------ #
    # lifecycle
    # ------------------------------------------------------------------ #

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            self._transport, _ = await loop.create_datagram_endpoint(
                lambda: _UdpProtocol(self), local_addr=(self.host, self.port)
            )
        except OSError as exc:
            raise AudioSourceError(
                f"Cannot listen on UDP {self.host}:{self.port}: {exc}"
            ) from exc
        # The real port matters when port 0 was requested (tests).
        self.port = self._transport.get_extra_info("sockname")[1]

    async def stop(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None

    def describe(self) -> str:
        sender = f", only from {self.allowed_sender}" if self.allowed_sender else ""
        return (
            f"UDP audio source on {self.host}:{self.port} "
            f"({self.sample_rate} Hz, {self.channels} ch, s16le{sender})"
        )

    @property
    def streaming(self) -> bool:
        """True while packets arrived within the last ``timeout`` seconds."""
        return self._last_packet > 0 and (time.monotonic() - self._last_packet) < self.timeout

    @property
    def buffered_seconds(self) -> float:
        return len(self._buffer) / self._frame_bytes / self.sample_rate

    # ------------------------------------------------------------------ #
    # receiving
    # ------------------------------------------------------------------ #

    def _on_datagram(self, data: bytes, addr) -> None:
        sender = addr[0] if addr else None
        if self.allowed_sender and sender != self.allowed_sender:
            self.packets_rejected += 1
            if self.packets_rejected == 1 or self.packets_rejected % 1000 == 0:
                logger.warning(
                    "Ignoring UDP audio from %s (only %s is allowed, %d packets ignored)",
                    sender, self.allowed_sender, self.packets_rejected,
                )
            return

        usable = len(data) - (len(data) % self._frame_bytes)
        if usable <= 0:
            return
        if usable != len(data):
            logger.debug("Trimmed %d stray bytes from UDP packet", len(data) - usable)

        if not self._streaming:
            logger.info("UDP audio stream started from %s", sender)
            self._streaming = True
        self._last_sender = sender
        self._last_packet = time.monotonic()
        self.packets_received += 1

        self._buffer.extend(data[:usable])
        overflow = len(self._buffer) - self._max_buffer
        if overflow > 0:
            overflow += (-overflow) % self._frame_bytes  # keep frame alignment
            del self._buffer[:overflow]
        self._data_event.set()

    # ------------------------------------------------------------------ #
    # reading
    # ------------------------------------------------------------------ #

    def _take(self, nbytes: int) -> bytes:
        chunk = bytes(self._buffer[:nbytes])
        del self._buffer[:nbytes]
        return chunk

    def _to_mono(self, raw: bytes) -> np.ndarray:
        samples = np.frombuffer(raw, dtype="<i2")
        if self.channels > 1:
            samples = samples.reshape(-1, self.channels).mean(axis=1, dtype=np.float64)
            samples = np.round(samples).astype(DTYPE)
        return samples.astype(DTYPE, copy=False).reshape(-1, 1)

    async def read(self, frames: int) -> np.ndarray:
        """Return ``frames`` mono samples, padded with silence on a stall."""
        needed = frames * self._frame_bytes
        collected = bytearray()

        while len(collected) < needed:
            if self._buffer:
                collected += self._take(min(needed - len(collected), len(self._buffer)))
                continue

            self._data_event.clear()
            # Wait for more data; give up after `timeout` seconds of silence.
            try:
                await asyncio.wait_for(self._data_event.wait(), timeout=self.timeout)
            except asyncio.TimeoutError:
                if self._streaming:
                    logger.info("UDP audio stream stopped (no packets for %.1f s)", self.timeout)
                    self._streaming = False
                break

        if len(collected) < needed:
            collected += bytes(needed - len(collected))  # zero padding = silence
        return self._to_mono(bytes(collected))


def create_source(cfg) -> SoundDeviceSource | UdpSource:
    """Build the audio source described by a :class:`~shazam2mqtt.config.Config`."""
    kind = cfg.audio_source
    if kind == "udp":
        return UdpSource(
            sample_rate=cfg.sample_rate,
            host=cfg.udp_host,
            port=cfg.udp_port,
            channels=cfg.udp_channels,
            timeout=cfg.udp_timeout,
            allowed_sender=cfg.udp_allowed_sender,
        )
    if kind in ("sounddevice", "alsa", "local"):
        return SoundDeviceSource(sample_rate=cfg.sample_rate, device=cfg.sound_device)
    raise ValueError(f"Unknown AUDIO_SOURCE {kind!r} (use 'sounddevice' or 'udp')")
