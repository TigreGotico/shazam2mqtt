# UDP audio stream

shazam2mqtt can listen to a raw PCM stream over UDP instead of a local sound
card. Use this when the audio source is on another machine, for example:

- an ESPHome device with a microphone or a USB sound card,
- a turntable or hi-fi amplifier that feeds a small sender next to it,
- `ffmpeg` or `arecord` on another Linux host.

The container then needs no `/dev/snd` and can run on any server.

## Stream format

| Property | Value |
|----------|-------|
| Encoding | signed 16-bit little-endian PCM (`s16le`), no header |
| Channels | `UDP_CHANNELS` (interleaved; mixed down to mono) |
| Sample rate | `SAMPLE_RATE` |
| Packet size | any; a packet that does not hold whole frames is trimmed |

The sender decides when to stream. When no packets arrive for `UDP_TIMEOUT`
seconds, shazam2mqtt treats the stream as silence. The noise gate then sees a
quiet room and the sensors go back to idle.

## Settings

| Variable | Default | Description |
|----------|---------|-------------|
| `AUDIO_SOURCE` | `sounddevice` | Set to `udp` to receive a network stream. |
| `UDP_HOST` | `0.0.0.0` | Address to listen on. |
| `UDP_PORT` | `6056` | UDP port to listen on. |
| `UDP_CHANNELS` | `1` | Channels in the stream (1 = mono, 2 = stereo). |
| `UDP_TIMEOUT` | `2.0` | Seconds without packets before the stream counts as stopped. |
| `UDP_ALLOWED_SENDER` | *(none)* | Accept packets only from this IP address. Recommended. |

`SAMPLE_RATE` must match the stream. The noise gate, `LISTEN_DURATION` and all
cooldowns work the same as with a sound card.

## Docker

Use [`docker-compose.udp.yml`](../docker-compose.udp.yml):

```bash
cp examples/.env.example .env   # set MQTT_*, SAMPLE_RATE, UDP_*
docker compose -f docker-compose.udp.yml up -d
```

The compose file publishes the UDP port and does not pass `/dev/snd`.

## Test with ffmpeg

Send any audio file as a stream (here: mono, 48 kHz):

```bash
ffmpeg -re -i song.mp3 -ac 1 -ar 48000 -f s16le udp://SERVER_IP:6056?pkt_size=1024
```

Or stream a local line-in with `arecord`:

```bash
arecord -f S16_LE -r 48000 -c 2 -t raw | socat - UDP:SERVER_IP:6056
```

## ESPHome example

This sends a USB sound card (for example a Behringer UCA222 on the line
output of an amplifier) from an ESP32-S3 to shazam2mqtt. The ESPHome
`udp` component sends each microphone block as one packet.

```yaml
usb_audio:
  id: usb_audio_hub

microphone:
  - platform: usb_audio
    id: line_in
    sample_rate: 48000
    bits_per_sample: 16bit
    num_channels: 2
    on_data:
      - udp.write:
          id: shazam_udp
          data: !lambda "return x;"

udp:
  - id: shazam_udp
    addresses: ["192.168.7.20"]   # host running shazam2mqtt
    port: 6056
```

Matching settings: `AUDIO_SOURCE=udp`, `SAMPLE_RATE=48000`, `UDP_CHANNELS=2`,
`UDP_ALLOWED_SENDER=<ESP IP>`.

Start and stop the capture with `microphone.capture` and
`microphone.stop_capture`, so the device streams only while music can play
(for example only for some inputs of an amplifier).

Stereo 48 kHz is about 1.5 Mbit/s. On weak Wi-Fi, use mono or a lower sample
rate if your sound card supports it.

---
[Home](README.md) · [Configuration](configuration.md)
