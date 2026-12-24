"""The ``shazam2mqtt`` program, an MQTT broker and Home Assistant.

The audio comes in over UDP, as from a network microphone. Shazam is fake.
"""
import array
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import uuid

import pytest

if not os.environ.get("TESTBED_HA"):
    pytest.skip("set TESTBED_HA to run the tests against a Home Assistant testbed", allow_module_level=True)

HA = os.environ["TESTBED_HA"]
CONTROL = os.environ.get("TESTBED_CONTROL", "http://127.0.0.1:8099")
MQTT_PORT = os.environ.get("TESTBED_MQTT_PORT", "1883")
RATE = 16000

# the program, with a recognizer that answers with the content of a JSON file
PROGRAM = """
import asyncio, json, runpy, sys, types

class Transport:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

class Recognizer:
    def __init__(self, transport):
        pass

    async def identify(self, wav):
        with open(sys.argv[1]) as answer:
            track = json.load(answer)
        return types.SimpleNamespace(matched=bool(track), track=types.SimpleNamespace(**track) if track else None)

    async def get_track_info(self, key):
        return None

sys.modules["xazam"] = types.SimpleNamespace(
    ShazamClient=Recognizer, ShazamTransport=Transport, RecognitionResult=object, Track=object)
runpy.run_module("shazam2mqtt", run_name="__main__")
"""


def song(title, artist, confidence):
    slug = title.lower().replace(" ", "-")
    return {"key": slug, "title": title, "subtitle": artist, "confidence": confidence,
            "apple_music_url": f"https://music.example/{slug}", "cover_art": f"https://art.example/{slug}.jpg",
            "url": f"https://shazam.example/{slug}", "genres": ["Folk"], "spotify_uri": "", "deezer_uri": "",
            "lyrics": "", "metadata_table": {}, "related_videos": []}


FIRST = song("Blue River", "The Testers", 7)
SECOND = song("Red Hill", "Ana Lima", 3)


def http(url, token=None, body=None):
    headers = {"Content-Type": "application/json"} | ({"Authorization": f"Bearer {token}"} if token else {})
    data = None if body is None else json.dumps(body).encode()
    with urllib.request.urlopen(urllib.request.Request(url, data, headers), timeout=10) as reply:
        return reply.read().decode()


def eventually(read, expected, seconds=30):
    end = time.monotonic() + seconds
    while (value := read()) != expected and time.monotonic() < end:
        time.sleep(0.2)
    assert value == expected


class Microphone:
    """Sends sound of a constant level over UDP, in real time. Level 0 sends nothing."""

    def __init__(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        self.amplitude = 0
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self.send, daemon=True)
        self.thread.start()

    def send(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            while not self.closed.wait(0.05):
                if self.amplitude:
                    block = array.array("h", [int(self.amplitude * 32768)]) * (RATE // 20)
                    sock.sendto(block.tobytes(), ("127.0.0.1", self.port))


class Bridge:
    def __init__(self, path):
        self.name = f"e2e{uuid.uuid4().hex[:8]}"
        self.device_name = f"{self.name.title()} Shazam"
        self.token = json.loads(http(CONTROL + "/token"))["token"]
        self.answer = path / "answer.json"
        self.log = path / "program.log"
        self.microphone = Microphone()
        self.process = None
        self.recognize(FIRST)

    def recognize(self, track):
        new = self.answer.with_suffix(".new")
        new.write_text(json.dumps(track))
        new.replace(self.answer)

    def start(self):
        env = os.environ | {
            "DEVICE_NAME": self.name, "MQTT_HOST": "127.0.0.1", "MQTT_PORT": MQTT_PORT,
            "AUDIO_SOURCE": "udp", "UDP_HOST": "127.0.0.1", "UDP_PORT": str(self.microphone.port),
            "SAMPLE_RATE": str(RATE), "LISTEN_DURATION": "1", "COOLDOWN_SECONDS": "1",
            "SAME_SONG_COOLDOWN_SECONDS": "1", "NOISE_LEVEL_INTERVAL": "1", "QUIET_HYSTERESIS": "3"}
        with open(self.log, "w") as log:
            self.process = subprocess.Popen([sys.executable, "-c", PROGRAM, str(self.answer)],
                                            env=env, stdout=log, stderr=log)
        eventually(lambda: self.state("Status") is None, False)

    def stop(self, how=signal.SIGTERM):
        self.process.send_signal(how)
        try:
            self.process.wait(20)
        finally:
            self.process.kill()

    def entity(self, label):
        name = f"{self.device_name} {label}"
        for state in json.loads(http(f"{HA}/api/states", self.token)):
            if state["attributes"].get("friendly_name") == name:
                return state
        return {"entity_id": "", "state": None, "attributes": {}}

    def state(self, label):
        return self.entity(label)["state"]

    def device(self, label, attribute):
        template = f"{{{{ device_attr('{self.entity(label)['entity_id']}', '{attribute}') }}}}"
        return http(f"{HA}/api/template", self.token, {"template": template})


@pytest.fixture
def bridge(tmp_path):
    bridge = Bridge(tmp_path)
    yield bridge
    bridge.microphone.closed.set()
    if bridge.process:
        bridge.stop()


@pytest.fixture
def playing(bridge):
    bridge.start()
    bridge.microphone.amplitude = 0.1
    eventually(lambda: bridge.state("Status"), "playing")
    return bridge


@pytest.mark.parametrize("label, state, unit, device_class", [
    ("Now Playing", "Blue River — The Testers", None, None),
    ("Status", "playing", None, None),
    ("Track", "Blue River", None, None),
    ("Artist", "The Testers", None, None),
    ("Confidence", "7", "matches", None),
    ("Apple Music URL", "https://music.example/blue-river", None, None),
    ("Artwork URL", "https://art.example/blue-river.jpg", None, None),
    ("Matched", "on", None, "sound"),
    # 20 * log10(0.1) is -20 dBFS
    ("Noise Level", "-20.0", "dB", "sound_pressure"),
])
def test_a_song(playing, label, state, unit, device_class):
    eventually(lambda: playing.state(label), state)
    attributes = playing.entity(label)["attributes"]
    assert attributes.get("unit_of_measurement") == unit
    assert attributes.get("device_class") == device_class
    assert playing.device(label, "name") == playing.device_name
    assert playing.device(label, "manufacturer") == "TigreGotico"
    assert playing.device(label, "model") == "Shazam2MQTT"


def test_the_song_data_are_attributes(playing):
    eventually(lambda: playing.entity("Now Playing")["attributes"].get("title"), "Blue River")
    attributes = playing.entity("Now Playing")["attributes"]
    assert attributes["artist"] == "The Testers"
    assert attributes["genres"] == ["Folk"]
    assert attributes["artwork_url"] == "https://art.example/blue-river.jpg"


def test_the_next_song_and_then_no_match(playing):
    playing.recognize(SECOND)
    eventually(lambda: playing.state("Track"), "Red Hill")
    eventually(lambda: playing.state("Artist"), "Ana Lima")
    playing.recognize(None)
    eventually(lambda: playing.state("Status"), "unknown")
    eventually(lambda: playing.state("Matched"), "off")


def test_a_quiet_room(playing):
    playing.microphone.amplitude = 0
    eventually(lambda: playing.state("Status"), "silence")
    eventually(lambda: playing.state("Now Playing"), "Silence")
    eventually(lambda: playing.state("Noise Level"), "-96.0")
    eventually(lambda: playing.state("Matched"), "off")


@pytest.mark.parametrize("how", [signal.SIGTERM, signal.SIGKILL])
def test_the_entities_are_unavailable_after_the_program_stops(playing, how):
    playing.stop(how)
    for label in ("Status", "Track", "Matched"):
        eventually(lambda: playing.state(label), "unavailable")
