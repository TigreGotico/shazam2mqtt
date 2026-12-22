import asyncio
from unittest.mock import MagicMock

import numpy as np

from shazam2mqtt import __main__ as app


def test_listen_now_captures_in_a_quiet_room(monkeypatch):
    class SilentSource:
        async def start(self):
            pass

        async def stop(self):
            pass

        def describe(self):
            return "silence"

        async def read(self, frames):
            await asyncio.sleep(0.01)
            return np.zeros((frames, 1), dtype=np.int16)

    clips = []

    async def on_trigger(self, wav):
        clips.append(wav)

    mqtt = MagicMock()
    monkeypatch.setattr(app, "create_source", lambda cfg: SilentSource())
    monkeypatch.setattr(app, "MqttClient", lambda cfg: mqtt)
    monkeypatch.setattr(app.ShazamStateMachine, "on_trigger", on_trigger)

    async def run():
        task = asyncio.create_task(app.main())
        await asyncio.sleep(0.2)
        mqtt.set_listen_callback.call_args.args[0]()  # MQTT command "listen_now"
        await asyncio.sleep(0.5)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())
    assert len(clips) == 1
