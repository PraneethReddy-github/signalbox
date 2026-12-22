"""Run: python3 test_ledd.py"""

from pathlib import Path
from tempfile import mkdtemp
from threading import Thread
from time import sleep

import agent_hooks
import ledd
from ledd import (ALERT, DEFAULTS, GLOW_AFTER, LIVE_SCENES, SCENES, Service, compose, mark_seen, scene_light, scene_rgb,
                  seconds_per_colour, valid_settings, weather_kind)


def live(*agents, **changes):
    found = {("agent", i): {"state": a[0], "at": a[1], "seen": a[2] if len(a) > 2 else a[1]}
             for i, a in enumerate(agents)}
    return {"agents": found, "phase": 0.0, "hour": 12.0, "playing": "", "locked": False, "weather": None} | changes


def source(*agents, now=121, settings=None, **changes):
    return compose(DEFAULTS | (settings or {}), live(*agents, **changes), now)[0]


# Settings from disk or HTTP cannot carry junk.
assert valid_settings({"colour": "#12ab9F", "brightness": 40, "effect": "Ocean", "city": "Wien"}) == {
    "colour": "#12ab9F", "brightness": 40, "effect": "Ocean", "city": "Wien"}
assert valid_settings({"colour": "red", "brightness": 101, "speed": True, "effect": ["x"], "media_scene": {},
                       "city": 5, "power": 1, "z": 1}) == {}

# Across agents: needs you, error, just finished, working, finished.
fresh, old = 120, 121 - ALERT
assert source(("working", fresh), ("waiting", 50)) == "agent-waiting"
assert source(("failed", fresh), ("waiting", 50)) == "agent-waiting"
assert source(("failed", 50), ("done", fresh)) == source(("failed", fresh), ("done", 50)) == "agent-failed"
assert source(("working", 50), ("done", fresh)) == "agent-done"
assert source(("working", 50), ("done", old)) == "agent-working"
assert source(("done", old)) == "agent-done"

# Active agents beat a movie; idle or finished ones give way to it.
for state in ("working", "waiting", "failed"):
    assert source((state, 50), playing="Film") == f"agent-{state}"
assert source(("done", fresh), playing="Film") == "agent-done"
assert source(("done", old), playing="Film") == source(playing="Film") == "media"
assert source(playing="Film", settings={"media": False}) == source() == "ambient"
assert source(("waiting", 50), settings={"power": False}) == "off"
assert source(("waiting", 50), settings={"agents": False}) == "ambient"

# Locked screen: light out, but agents can still call you.
assert source(locked=True) == "ambient" and source(locked=True, settings={"away": True}) == "away"
assert source(("waiting", 50), locked=True, settings={"away": True}) == "agent-waiting"

# Finished while you were away: bright, then a faint glow all night, then bright again when you unlock.
def brightness(*agent, now, **changes):
    return compose(DEFAULTS, live(agent, **changes), now)[2][1]


morning = 8 * 3600
assert source(("done", 1, None), now=morning, locked=True) == "agent-done"
assert 0 < brightness("done", 1, None, now=morning, locked=True) < 10 < brightness("done", 1, None, now=GLOW_AFTER, locked=True)
left = live(("done", 1, None), ("working", 1))["agents"]
assert [a["seen"] for a in mark_seen(left, True, True, morning).values()] == [None, 1]
back = mark_seen(left, False, True, morning)
assert back["agent", 0]["seen"] == morning
assert brightness("done", 1, morning, now=morning + 60) == DEFAULTS["brightness"]
assert source(("done", 1, morning), now=morning + 301) == "ambient"
# It finished after you left but before the screen locked itself.
assert mark_seen(live(("done", 100))["agents"], True, False, 500)["agent", 0]["seen"] is None
assert mark_seen(live(("done", 100))["agents"], True, False, 5000)["agent", 0]["seen"] == 100

# One agent recovering, answering, and being dismissed.
service = Service()
service.running.set()
service.agent("claude", "a", "failed", "LED")
service.agent("claude", "a", "working")
assert [(a["state"], a["folder"]) for a in service.snapshot()["agents"]] == [("working", "LED")]
service.agent("codex", "b", "waiting")
service.agent("claude", "c", "done")
service.agent("claude", "c", "clear")
assert len(service.snapshot()["agents"]) == 3, "closing a session keeps its result"
service.dismiss()
assert [a["name"] for a in service.snapshot()["agents"]] == ["claude"]

# Weather, with falling weather ahead of temperature.
for reading, kind in {(-5, 3, 1): "very cold", (-5, 73, 1): "snow", (10, 61, 0): "rain", (30, 0, 1): "hot",
                      (15, 0, 1): "sunny", (15, 1, 0): "clear", (15, 3, 1): "cloudy", (15, 45, 1): "cloudy",
                      (20, 95, 1): "storm", (1, 85, 1): "snow", (12, 81, 1): "rain"}.items():
    assert weather_kind(*reading) == kind, reading

# Every scene gives a valid light at any hour, with or without a weather report.
for name in SCENES | LIVE_SCENES:
    for step in range(0, 240):
        for weather in (None, {"kind": "storm"}):
            rgb, share = scene_light(name, live(hour=step / 10, phase=step / 7, weather=weather), step * 0.37)
            assert 0 <= share <= 1.001 and all(0 <= c <= 255.001 for c in rgb), name

# Colour-list scenes stay vivid, never jump, and loop without a seam.
for name, colours in SCENES.items():
    path = [scene_rgb(name, i / 100) for i in range(100 * len(colours) + 1)]
    assert all(max(c) > 254 and min(c) < 1 for c in path), name
    assert all(abs(x - y) < 13 for a, b in zip(path, path[1:]) for x, y in zip(a, b)), name
    assert all(abs(x - y) < 1 for x, y in zip(path[0], path[-1])), name
assert seconds_per_colour(1) == 60 and round(seconds_per_colour(10)) == 2


# Ten tries, then silence until asked. Someone else's strip is never touched.
class Radio:
    scans, joined, devices = 0, [], {"other": ("/dev_11_11_11_11_11_11", "BJ_LED")}

    def scan(self):
        self.scans += 1
        return self.devices

    def connect(self, path, name):
        self.joined.append(path)

    def send(self, packet):
        pass

    def disconnect(self):
        pass


def until(check):
    for _ in range(300):
        if check():
            return True
        sleep(0.01)
    return False


ledd.SETTINGS_FILE = Path(mkdtemp()) / "settings.json"
ledd.WAITS = (0,) * 9
service = Service()
service.settings = DEFAULTS | {"strip": "22:22:22:22:22:22"}
service.bluetooth = radio = Radio()
service.agent("claude", "a", "working")
Thread(target=service.run_strip, daemon=True).start()
assert until(lambda: radio.scans == 10 and not service.running.is_set())
sleep(0.1)
assert radio.scans == 10 and radio.joined == []
service.agent("claude", "a", "done")
assert service.snapshot()["agents"] == [], "agents are ignored while resting"

service.find.set()
assert until(lambda: radio.scans == 20 and not service.running.is_set()), "asking starts ten new tries"
radio.devices = radio.devices | {"mine": ("/dev_22_22_22_22_22_22", "BJ_LED")}
service.find.set()
assert until(service.linked.is_set) and radio.joined == ["/dev_22_22_22_22_22_22"]
radio.devices = {}
service.dropped.set()
assert until(lambda: not service.linked.is_set() and not service.running.is_set()), "a drop retries, then rests"


# A desktop without lock or sleep-block services must not break anything else.
class BareDesktop:
    def get_object(self, *_, **__):
        return self

    def __getattr__(self, name):
        def missing(*_, **__):
            raise ledd.dbus.DBusException("no such service")
        return missing


assert ledd.screen_locked(BareDesktop(), True) is True and ledd.screen_locked(BareDesktop(), False) is False
service = Service()
service.live["agents"] = live(("working", 1))["agents"]
ledd.plugged_in = lambda: True
ledd.dbus.Interface = lambda bus, name: bus
assert service.keep_awake(BareDesktop(), None) is None


# Agent hooks: added once, other hooks untouched, removed cleanly.
mine = {"model": "x", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}
for agent, events in agent_hooks.AGENTS.items():
    once = agent_hooks.wire(mine, agent, events)
    assert agent_hooks.wire(once, agent, events) == once
    assert len(once["hooks"]["Stop"]) == 2 and set(once["hooks"]) == {event for event, _, _ in events}
    assert agent_hooks.wire(once, agent, ()) == mine
print("ledd checks passed")
