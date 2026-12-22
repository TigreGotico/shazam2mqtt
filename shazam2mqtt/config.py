"""Environment-based configuration with sensible defaults."""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    device_name: str
    mqtt_host: str
    mqtt_port: int
    mqtt_user: str | None
    mqtt_pass: str | None
    noise_gate_db: float
    listen_duration: int
    cooldown_seconds: int
    same_song_cooldown_seconds: int
    ha_discovery_prefix: str
    ha_enabled: bool
    sample_rate: int
    sound_device: int | None
    noise_level_interval: float
    noise_level_delta: float
    required_no_matches: int
    quiet_hysteresis: int
    audio_source: str = "sounddevice"
    udp_host: str = "0.0.0.0"
    udp_port: int = 6056
    udp_channels: int = 1
    udp_timeout: float = 2.0
    udp_allowed_sender: str | None = None

    @classmethod
    def from_env(cls) -> "Config":
        raw_device = os.getenv("SOUND_DEVICE")
        return cls(
            device_name=os.getenv("DEVICE_NAME", "shazam"),
            mqtt_host=os.getenv("MQTT_HOST", "localhost"),
            mqtt_port=int(os.getenv("MQTT_PORT", "1883")),
            mqtt_user=os.getenv("MQTT_USER") or None,
            mqtt_pass=os.getenv("MQTT_PASS") or None,
            noise_gate_db=float(os.getenv("NOISE_GATE_DB", "-40")),
            listen_duration=int(os.getenv("LISTEN_DURATION", "10")),
            cooldown_seconds=int(os.getenv("COOLDOWN_SECONDS", "60")),
            same_song_cooldown_seconds=int(os.getenv("SAME_SONG_COOLDOWN_SECONDS", "300")),
            ha_discovery_prefix=os.getenv("HA_DISCOVERY_PREFIX", "homeassistant"),
            ha_enabled=os.getenv("HA_ENABLED", "true").lower() in ("1", "true", "yes"),
            sample_rate=int(os.getenv("SAMPLE_RATE", "44100")),
            sound_device=int(raw_device) if raw_device else None,
            noise_level_interval=float(os.getenv("NOISE_LEVEL_INTERVAL", "5.0")),
            noise_level_delta=float(os.getenv("NOISE_LEVEL_DELTA", "3.0")),
            required_no_matches=int(os.getenv("REQUIRED_NO_MATCHES", "2")),
            quiet_hysteresis=int(os.getenv("QUIET_HYSTERESIS", "5")),
            audio_source=os.getenv("AUDIO_SOURCE", "sounddevice").strip().lower(),
            udp_host=os.getenv("UDP_HOST", "0.0.0.0"),
            udp_port=int(os.getenv("UDP_PORT", "6056")),
            udp_channels=int(os.getenv("UDP_CHANNELS", "1")),
            udp_timeout=float(os.getenv("UDP_TIMEOUT", "2.0")),
            udp_allowed_sender=os.getenv("UDP_ALLOWED_SENDER") or None,
        )
