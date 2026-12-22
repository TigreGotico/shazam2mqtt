# Configuration

All settings are environment variables. There is no config file.

## Required

| Variable | Default | Description |
|----------|---------|-------------|
| `DEVICE_NAME` | `shazam` | Prefix for Home Assistant entity IDs. |
| `MQTT_HOST` | `localhost` | MQTT broker host. |
| `MQTT_PORT` | `1883` | MQTT broker port. |

## Optional

| Variable | Default | Description |
|----------|---------|-------------|
| `MQTT_USER` | *(none)* | MQTT username. |
| `MQTT_PASS` | *(none)* | MQTT password. |
| `NOISE_GATE_DB` | `-40` | dBFS threshold. Audio quieter than this counts as silence. |
| `LISTEN_DURATION` | `10` | Seconds of audio to capture for Shazam. |
| `COOLDOWN_SECONDS` | `60` | Minimum seconds between captures. |
| `SAME_SONG_COOLDOWN_SECONDS` | `300` | Extra cooldown when the same song repeats. |
| `HA_DISCOVERY_PREFIX` | `homeassistant` | HA MQTT discovery prefix. |
| `HA_ENABLED` | `true` | Set to `false` to disable HA discovery. |

## Audio source

| Variable | Default | Description |
|----------|---------|-------------|
| `AUDIO_SOURCE` | `sounddevice` | `sounddevice` = local sound card, `udp` = network stream. |
| `SAMPLE_RATE` | `44100` | Sample rate of the sound card or the UDP stream. |
| `SOUND_DEVICE` | *(none)* | PortAudio device index (sound card only). |
| `UDP_HOST` / `UDP_PORT` | `0.0.0.0` / `6056` | Where to listen for the UDP stream. |
| `UDP_CHANNELS` | `1` | Channels in the UDP stream; mixed down to mono. |
| `UDP_TIMEOUT` | `2.0` | Seconds without packets before the stream counts as silence. |
| `UDP_ALLOWED_SENDER` | *(none)* | Accept UDP audio only from this IP. |

See [udp_stream.md](udp_stream.md) for the stream format and sender examples.

## Tuning the noise gate

- **Quiet room, speaker close to mic:** `-40` dBFS works well.
- **Noisy room or distant speaker:** try `-35` or `-30`.
- **False triggers:** lower the value (for example `-50`), or check that the mic is not picking up fan noise.

## Hysteresis

The gate requires 3 consecutive loud seconds before it triggers. This value is hard-coded to avoid reacting to single pops or keyboard clicks.

---
[Home](README.md) · [Docker →](docker.md)
