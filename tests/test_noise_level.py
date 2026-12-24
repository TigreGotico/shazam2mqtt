from types import SimpleNamespace

import pytest

from shazam2mqtt.audio import rms_to_dbfs
from shazam2mqtt.mqtt_client import MqttClient


@pytest.mark.parametrize("rms, payload", [(0, "-96.0"), (3276.8, "-20.0"), (32768, "0.0")])
def test_the_noise_level_is_a_number_that_home_assistant_takes(monkeypatch, rms, payload):
    client = MqttClient(SimpleNamespace(device_name="t", mqtt_user=None, mqtt_pass=None))
    sent = []
    monkeypatch.setattr(client, "_pub", lambda topic, value: sent.append((topic, value)))
    client.publish_noise_level(rms_to_dbfs(rms))
    assert sent == [("shazam2mqtt/t/noise_level", payload)]
