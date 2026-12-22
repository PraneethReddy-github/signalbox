#!/usr/bin/env python3
"""Background service that keeps the LED strip connected and decides what it shows.

  ledd.py        run the service (systemd does this)
  ledd.py open   open the control panel
"""

from bisect import bisect_right
from colorsys import hsv_to_rgb, rgb_to_hsv
from contextlib import suppress
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from math import cos, pi, sin
import os
from pathlib import Path
import re
from shutil import which
import signal
import subprocess
import sys
from threading import Event, Lock, Thread
from time import monotonic, sleep
from urllib.parse import urlencode
from urllib.request import urlopen

import dbus
from dbus.mainloop.glib import DBusGMainLoop, threads_init
from gi.repository import GLib

from bojiable import DEVICE, BojiaBluetooth, EFFECTS, colour_packet, effect_packet, power_packet


HERE = Path(__file__).resolve().parent
PORT = 7853
SETTINGS_FILE = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "led" / "settings.json"
DEFAULTS = {"power": True, "colour": "#ff991f", "brightness": 70, "effect": "Sunset", "speed": 3,
            "agents": True, "media": True, "media_scene": "Cinema", "media_brightness": 35,
            "away": False, "awake": True, "city": "", "strip": ""}

# Saturated colours only: the strip shows pastels, browns and greys as washed-out blue.
SCENES = {
    "Sunset": ("#ff5a00", "#ff1e00", "#ff0040", "#c000ff", "#ff0040", "#ff1e00"),
    "Fireplace": ("#ff3c00", "#ff1400", "#ff5a00", "#ff2800", "#ff7800"),
    "Ocean": ("#0020ff", "#0090ff", "#00ffd0", "#0060ff"),
    "Aurora": ("#00ff30", "#00ffa0", "#0080ff", "#8000ff", "#0080ff", "#00ffa0"),
    "Forest": ("#00ff10", "#60ff00", "#ffa000", "#60ff00", "#00ff60"),
    "Neon": ("#ff0080", "#a000ff", "#0040ff", "#a000ff"),
    "Cinema": ("#ff2800", "#ff0030", "#b000ff", "#ff0030"),  # warm, so it never reads as "agent working"
    "Midnight": ("#0000ff", "#3000ff", "#7000ff", "#3000ff"),
    "Cyberpunk": ("#ff0090", "#00e0ff", "#b000ff", "#00e0ff"),
    "Tropical": ("#00ffb0", "#ffb000", "#ff0060", "#00a0ff"),
    "Lava": ("#ff0000", "#ff3000", "#ff0020", "#ff5000"),
    "Rose": ("#ff0050", "#ff0020", "#ff0090", "#ff0040"),
    "Christmas": ("#ff0000", "#ff0000", "#00ff00", "#00ff00"),
    "Full spectrum": ("#ff0000", "#ffb000", "#00ff00", "#00ffff", "#0000ff", "#ff00ff"),
}

# Scenes driven by something other than their colour list; the colours here are only for the panel.
LIVE_SCENES = {
    "Weather": ("#0000a0", "#0050ff", "#ffffff", "#ff7000", "#a000ff", "#ff0000"),
    "Day cycle": ("#ff2800", "#ff6400", "#ffc878", "#ff6400", "#ff2800"),
    "Candle": ("#ff5000", "#ff3800", "#ff5000"),
}
WEATHER = {  # colour and brightness share
    "very cold": ((0, 0, 255), 0.45), "rain": ((0, 80, 255), 1), "snow": ((0, 80, 255), 1),
    "storm": ((0, 80, 255), 1), "clear": ((255, 255, 255), 0.8), "sunny": ((255, 100, 0), 1),
    "cloudy": ((160, 0, 255), 1), "hot": ((255, 0, 0), 1),
}
DAY = ((0, (255, 40, 0), 0.35), (6, (255, 70, 0), 0.5), (9, (255, 170, 80), 0.9), (13, (255, 200, 120), 1),
       (17, (255, 130, 30), 0.9), (20, (255, 70, 0), 0.7), (23, (255, 40, 0), 0.4), (24, (255, 40, 0), 0.35))

TICK = 1 / 12
WAITS = (5, 10, 20, 40, 60, 60, 60, 60, 60)  # seconds between the ten tries; after that, only on request
ALERT = 8            # seconds an agent signal interrupts everything else
WORKING_LIMIT = 900  # a cancelled turn sends no signal, so silence this long means it stopped
HOLD = {"waiting": 3600, "failed": 3600, "done": 300}  # seconds shown, counted from when you were there to see it
FORGET = 12 * 3600   # seconds a seen result stays listed in the panel
GLOW_AFTER = 600     # seconds at full light for an empty room, then a faint glow until you return
AGENT_RGB = {"working": (40, 90, 255), "waiting": (255, 120, 0), "failed": (255, 0, 0), "done": (0, 255, 60)}


def valid_settings(changes):
    """Keep only well-formed settings, so a bad file or request cannot reach the strip."""
    checks = {
        "colour": lambda v: isinstance(v, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", v),
        "brightness": lambda v: type(v) is int and 1 <= v <= 100,
        "effect": lambda v: v is None or v in SCENES or v in LIVE_SCENES or v in EFFECTS,
        "media_scene": lambda v: v in SCENES or v in LIVE_SCENES,
        "media_brightness": lambda v: type(v) is int and 1 <= v <= 100,
        "strip": lambda v: isinstance(v, str) and re.fullmatch(r"([0-9A-F]{2}(:[0-9A-F]{2}){5})?", v),
        "city": lambda v: isinstance(v, str) and len(v) <= 80,
        "speed": lambda v: type(v) is int and 1 <= v <= 10,
    }
    return {key: value for key, value in changes.items()
            if key in DEFAULTS and not isinstance(value, (list, dict)) and checks.get(key, lambda v: type(v) is bool)(value)}


def scene_rgb(name, phase):
    """Colour at a point in a scene. Blending by hue keeps every step vivid, with no muddy middle."""
    colours = SCENES[name]
    step = int(phase)
    a, b = (rgb_to_hsv(*(c / 255 for c in bytes.fromhex(colours[i % len(colours)][1:]))) for i in (step, step + 1))
    ease = 0.5 - 0.5 * cos(pi * (phase - step))
    turn = (b[0] - a[0] + 0.5) % 1 - 0.5
    return tuple(255 * c for c in hsv_to_rgb((a[0] + turn * ease) % 1, a[1] + (b[1] - a[1]) * ease, 1))


def seconds_per_colour(speed):
    return 60 * (2 / 60) ** ((speed - 1) / 9)


def weather_kind(celsius, code, is_day):
    """Our colour key for a WMO weather code. Falling weather wins, then extremes, then the sky."""
    if code >= 95:
        return "storm"
    if code in (71, 73, 75, 77, 85, 86):
        return "snow"
    if code >= 51:
        return "rain"
    if celsius >= 27:
        return "hot"
    if celsius <= 0:
        return "very cold"
    if code <= 1:
        return "sunny" if is_day else "clear"
    return "cloudy"


def scene_light(name, live, now):
    """Colour and brightness share of any scene at this moment."""
    if name == "Weather" and live["weather"]:
        kind = live["weather"]["kind"]
        if kind == "storm" and now % 11 < 0.25:
            return (255, 255, 255), 1
        rgb, share = WEATHER[kind]
        return rgb, share * (0.88 + 0.12 * cos(2 * pi * now / 9))
    if name == "Day cycle":
        after = bisect_right(DAY, live["hour"], key=lambda stop: stop[0])
        (h0, a, x), (h1, b, y) = DAY[after - 1], DAY[after]
        t = (live["hour"] - h0) / (h1 - h0)
        return tuple(p + (q - p) * t for p, q in zip(a, b)), x + (y - x) * t
    if name == "Candle":
        # Unrelated periods never line up, so the flicker does not look looped.
        flicker = sin(now * 2.3) + sin(now * 5.1 + 1) * 0.6 + sin(now * 11.7 + 2) * 0.4
        return (255, 72 + 8 * flicker, 0), 0.75 + 0.12 * flicker
    return scene_rgb(name if name in SCENES else "Sunset", live["phase"]), 1


def agent_signal(agents, now):
    """The most important state across every agent, how long it has been showing, and whether you have seen it."""
    def showing(wanted, fresh=False):
        for a in agents.values():
            if a["state"] != wanted:
                continue
            age = now - (a["seen"] or a["at"])
            limit = WORKING_LIMIT if wanted == "working" else ALERT if fresh else HOLD[wanted] if a["seen"] else FORGET
            if age < limit:
                yield age, a["seen"] is not None

    # A fresh finish flashes over "working", but never over a problem.
    for state, fresh in (("waiting", False), ("failed", False), ("done", True), ("working", False), ("done", False)):
        if found := list(showing(state, fresh)):
            return state, *min(found)
    return None, 0, True


def mark_seen(agents, locked, was_locked, now):
    """Results you were not there for wait, unseen, until you unlock the screen."""
    marked = {}
    for key, a in agents.items():
        if a["state"] != "working":
            if not locked and a["seen"] is None:
                a = a | {"seen": now}
            elif locked and not was_locked and a["seen"] and now - a["seen"] < 900:
                # The screen locks itself after idling, so you may have left before this arrived.
                a = a | {"seen": None}
        marked[key] = a
    return marked


def compose(settings, live, now):
    """Decide the light: (source, packet kind, values). Active agents, then a movie, then the ambient light."""
    if not settings["power"]:
        return "off", "power", (False,)
    ceiling = settings["brightness"]
    state, age, seen = agent_signal(live["agents"], now) if settings["agents"] else (None, 0, True)
    watching = settings["media"] and live["playing"] and not live["locked"]

    if state and not (watching and state == "done" and age >= ALERT):
        share = 1
        if state == "working":
            share = (0.6 - 0.3 * cos(2 * pi * now / 4)) * (0.3 if live["locked"] else 1)
        elif not seen and age >= GLOW_AFTER:
            share = 0.12
        elif age < ALERT:
            share = 0.55 - 0.45 * cos(2 * pi * age / (0.8 if state == "failed" else 1.6))
        return f"agent-{state}", "rgb", (AGENT_RGB[state], ceiling * share)
    if watching:
        rgb, share = scene_light(settings["media_scene"], live, now)
        return "media", "rgb", (rgb, settings["media_brightness"] * share)
    if settings["away"] and live["locked"]:
        return "away", "power", (False,)
    effect = settings["effect"]
    if effect in EFFECTS:
        return "ambient", "effect", (effect, settings["speed"])
    if effect:
        rgb, share = scene_light(effect, live, now)
        return "ambient", "rgb", (rgb, ceiling * share)
    return "ambient", "rgb", (tuple(bytes.fromhex(settings["colour"][1:])), ceiling)


class Service:
    def __init__(self):
        self.lock = Lock()
        self.settings = dict(DEFAULTS)
        with suppress(OSError, ValueError, AttributeError):
            self.settings |= valid_settings(json.loads(SETTINGS_FILE.read_text()))
        self.live = {"agents": {}, "phase": 0.0, "hour": 12.0, "playing": "", "locked": False, "weather": None}
        self.link = "Starting"
        self.source = "ambient"
        self.shown = [0, 0, 0]
        self.find = Event()
        self.moved = Event()
        self.dropped = Event()
        self.linked = Event()   # set while connected
        self.running = Event()  # set while connected or still trying; everything else rests when clear
        self.tries = 0
        self.device = None
        self.bluetooth = BojiaBluetooth()

    def update(self, changes):
        with self.lock:
            self.settings |= valid_settings(changes)
            if changes.keys() & {"city", "effect", "media_scene"}:
                self.moved.set()
            SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
            draft = SETTINGS_FILE.with_suffix(".tmp")
            draft.write_text(json.dumps(self.settings, indent=1))
            draft.replace(SETTINGS_FILE)

    def agent(self, name, session, state, folder=""):
        if not self.running.is_set():
            return
        with self.lock:
            now = monotonic()
            agents = dict(self.live["agents"])
            known = agents.get((name, session))
            if state == "clear":
                # A closed session must not take its result with it before you have seen it.
                if known and known["state"] in ("working", "waiting"):
                    del agents[name, session]
            elif known and known["state"] == state != "working":
                pass  # a repeated signal must not flash again
            else:
                agents[name, session] = {
                    "state": state, "at": now, "clock": datetime.now().strftime("%H:%M"),
                    "seen": None if self.live["locked"] or state == "working" else now,
                    "folder": folder or (known["folder"] if known else "")}
            self.live["agents"] = agents

    def dismiss(self):
        """The user has seen it: problems and finishes stop showing, running work stays."""
        with self.lock:
            self.live["agents"] = {k: a for k, a in self.live["agents"].items() if a["state"] == "working"}

    def presence(self, locked):
        with self.lock:
            now = monotonic()
            agents = mark_seen(self.live["agents"], locked, self.live["locked"], now)
            self.live["agents"] = {
                k: a for k, a in agents.items()
                if (now - a["at"] < WORKING_LIMIT if a["state"] == "working"
                    else a["seen"] is None or now - a["seen"] < FORGET)}
            self.live["locked"] = locked

    def snapshot(self):
        now = monotonic()
        agents = [{"name": name, "age": int(now - a["at"])} | {k: a[k] for k in ("folder", "state", "clock")}
                  for (name, _), a in self.live["agents"].items()]
        agents.sort(key=lambda a: (("waiting", "failed", "working", "done").index(a["state"]), a["age"]))
        return {"settings": self.settings, "connected": self.linked.is_set(), "link": self.link,
                "searching": self.running.is_set(), "tries": self.tries,
                "source": self.source, "shown": self.shown, "scenes": SCENES | LIVE_SCENES, "effects": EFFECTS,
                "playing": self.live["playing"], "weather": self.live["weather"], "agents": agents}

    def run_desktop(self):
        bus, cookie = None, None
        while True:
            if not self.running.is_set():
                if bus:
                    bus.close()  # also releases the sleep block
                bus, cookie = None, None
                self.running.wait()
            clock = datetime.now()
            self.live["hour"] = clock.hour + clock.minute / 60
            try:
                bus = bus or dbus.SessionBus(private=True)
                self.live["playing"] = now_playing(bus)
                self.presence(screen_locked(bus, self.live["locked"]))
                cookie = self.keep_awake(bus, cookie)
            except dbus.DBusException as error:
                # Closing the bus connection also releases the sleep block.
                if bus:
                    bus.close()
                self.live["playing"], bus, cookie = "", None, None
                print(f"desktop: {error}", flush=True)
                sleep(10)
            sleep(1)

    def keep_awake(self, bus, cookie):
        """Block idle sleep while an agent works on mains power. Closing the lid still sleeps."""
        working = any(a["state"] == "working" for a in self.live["agents"].values())
        wanted = self.settings["awake"] and working and plugged_in()
        if wanted == (cookie is not None):
            return cookie
        power = dbus.Interface(bus.get_object("org.freedesktop.PowerManagement",
                                              "/org/freedesktop/PowerManagement/Inhibit", introspect=False),
                               "org.freedesktop.PowerManagement.Inhibit")
        if wanted:
            with suppress(dbus.DBusException):  # not every desktop offers this
                return power.Inhibit("LED Panel", "An agent is working", signature="ss", timeout=2)
            return None
        power.UnInhibit(cookie, signature="u", timeout=2)
        return None

    def run_weather(self):
        place, due = None, 0
        while True:
            self.linked.wait()
            wanted = "Weather" in (self.settings["effect"], self.settings["media_scene"])
            city = self.settings["city"] or timezone_city()
            if wanted and (city != place or monotonic() >= due):
                if city != place:
                    self.live["weather"] = None
                place, wait = city, 900
                try:
                    self.live["weather"], fetched = fetch_weather(city), monotonic()
                except LookupError as error:
                    print(f"weather: {error}", flush=True)
                except (OSError, ValueError) as error:
                    wait = 120
                    if self.live["weather"] and monotonic() - fetched > 7200:
                        self.live["weather"] = None
                    print(f"weather: {error}", flush=True)
                due = monotonic() + wait
            self.moved.wait(max(1, due - monotonic()) if wanted else None)
            self.moved.clear()

    def run_signals(self):
        """Bluetooth announces a lost connection, so nothing has to keep asking."""
        def changed(_, properties, __, path=None):
            if path == self.device and properties.get("Connected") == False:  # noqa: E712, a dbus.Boolean
                self.dropped.set()

        bus = dbus.SystemBus(private=True, mainloop=DBusGMainLoop())
        bus.add_signal_receiver(changed, "PropertiesChanged", "org.freedesktop.DBus.Properties",
                                arg0=DEVICE, path_keyword="path")
        bus.watch_name_owner("org.bluez", lambda owner: owner or self.dropped.set())
        GLib.MainLoop().run()

    def run_strip(self):
        while True:
            self.running.set()
            self.find.clear()
            self.tries += 1
            since = None
            try:
                self.link = f"Looking for the strip, try {self.tries} of {len(WAITS) + 1}"
                self.connect()
                self.link, since = "Connected", monotonic()
                self.linked.set()
                self.drive()
            except Exception as error:
                self.link = "Lost the strip, trying again" if isinstance(error, dbus.DBusException) else str(error)
                print(f"strip: {error}", flush=True)
            self.linked.clear()
            with suppress(Exception):
                self.bluetooth.disconnect()
            if since:
                self.find.clear()
                # A link that keeps failing at once still counts, or it would retry forever.
                if monotonic() - since > 60:
                    self.tries = 0
            if self.tries > len(WAITS):
                self.rest()
                self.find.wait()
                self.tries = 0
            elif self.find.wait(WAITS[max(self.tries - 1, 0)]):
                self.tries = 0

    def connect(self):
        """Connect to your strip only. The first one ever found becomes yours."""
        mine = self.settings["strip"]
        found = [(path, name) for path, name in self.bluetooth.scan().values()
                 if not mine or path.endswith(mine.replace(":", "_"))]
        if not found:
            raise RuntimeError("Strip not found")
        path, name = found[0]
        for attempt in range(4):
            self.device = path
            self.dropped.clear()
            try:
                self.bluetooth.connect(path, name)
                break
            except dbus.DBusException:  # BlueZ often aborts the first attempts after a drop
                if attempt == 3:
                    raise
                sleep(1.5)
        if not mine:
            self.update({"strip": path.rsplit("dev_", 1)[1].replace("_", ":")})

    def rest(self):
        self.running.clear()
        self.link = "Not connected"
        print("strip: stopped trying until asked", flush=True)
        with self.lock:
            self.live |= {"agents": {}, "playing": ""}

    def drive(self):
        last, powered = None, None
        colour, level = (0, 0, 0), 0
        while True:
            started = monotonic()
            # Advance by elapsed time, so moving the speed slider never makes the colour jump.
            self.live["phase"] += TICK / seconds_per_colour(self.settings["speed"])
            self.source, kind, values = compose(self.settings, self.live, started)
            if kind == "power":
                packet, self.shown, powered = power_packet(False), [0, 0, 0], False
            else:
                if not powered:
                    self.bluetooth.send(power_packet(True))
                    sleep(0.15)
                    powered, last = True, None
                if kind == "effect":
                    packet, self.shown = effect_packet(*values), None
                else:
                    target, wanted = values
                    colour = tuple(c + (t - c) * 0.3 for c, t in zip(colour, target))
                    level += (wanted - level) * 0.3
                    rgb = bytes(int(round(c)) for c in colour)
                    packet = colour_packet(rgb.hex(), level)
                    self.shown = [round(c * level / 100) for c in rgb]
            if packet != last:
                self.bluetooth.send(packet)
                last = packet
            if self.dropped.is_set():
                raise RuntimeError("The strip disconnected")
            sleep(max(0, TICK - (monotonic() - started)))


def plugged_in():
    supplies = [Path(p) for p in Path("/sys/class/power_supply").iterdir()]
    mains = [s for s in supplies if (s / "type").read_text().strip() == "Mains"]
    return not mains or any((s / "online").read_text().strip() == "1" for s in mains)


def now_playing(bus):
    """Title of whatever a media player on this computer is playing, or an empty string."""
    for name in bus.list_names():
        # KDE Connect mirrors what the phone plays.
        if not name.startswith("org.mpris.MediaPlayer2.") or "kdeconnect" in name:
            continue
        with suppress(dbus.DBusException):  # players can quit or hang between the two calls
            player = bus.get_object(name, "/org/mpris/MediaPlayer2", introspect=False)
            found = player.GetAll("org.mpris.MediaPlayer2.Player", signature="s", timeout=2,
                                  dbus_interface="org.freedesktop.DBus.Properties")
            if found.get("PlaybackStatus") == "Playing":
                return str(found.get("Metadata", {}).get("xesam:title") or name.split(".")[3].title())
    return ""


def screen_locked(bus, otherwise):
    """Whether the screen is locked, or the last known answer on a desktop that cannot say."""
    for name in ("org.freedesktop.ScreenSaver", "org.gnome.ScreenSaver"):
        with suppress(dbus.DBusException):
            saver = bus.get_object(name, "/" + name.replace(".", "/"), introspect=False)
            return bool(saver.GetActive(dbus_interface=name, timeout=2))
    return otherwise


def timezone_city():
    return os.path.realpath("/etc/localtime").rsplit("/", 1)[-1].replace("_", " ")


def fetch_weather(city):
    def get(host, **query):
        with urlopen(f"https://{host}?{urlencode(query)}", timeout=10) as response:
            return json.load(response)

    places = get("geocoding-api.open-meteo.com/v1/search", name=city, count=1).get("results")
    if not places:
        raise LookupError(f"no place called {city}")
    # One decimal, about 10 km, is enough for weather and gives away less.
    now = get("api.open-meteo.com/v1/forecast", latitude=round(places[0]["latitude"], 1),
              longitude=round(places[0]["longitude"], 1), current="temperature_2m,weather_code,is_day")["current"]
    return {"city": places[0]["name"], "celsius": round(now["temperature_2m"]),
            "kind": weather_kind(now["temperature_2m"], now["weather_code"], now["is_day"])}


class Panel(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def reply(self, status, content=b"", content_type="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(content)

    def local(self):
        # A website that points its own name at 127.0.0.1 still sends its own Host.
        return self.headers.get("Host") in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")

    def do_GET(self):
        font = re.fullmatch(r"/fonts/([\w-]+\.woff2)", self.path)
        if not self.local():
            self.reply(403)
        elif self.path == "/":
            self.server.service.find.set()  # opening the panel starts a new search if the strip is missing
            self.reply(200, (HERE / "panel.html").read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/state":
            self.reply(200, json.dumps(self.server.service.snapshot()).encode())
        elif font and (HERE / "fonts" / font[1]).is_file():
            self.reply(200, (HERE / "fonts" / font[1]).read_bytes(), "font/woff2")
        else:
            self.reply(404)

    def do_POST(self):
        # Requiring JSON forces a CORS preflight, which is refused, so other sites cannot post here.
        if not self.local() or self.headers.get("Content-Type") != "application/json":
            self.reply(403)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 <= length <= 8_000_000:
                raise ValueError
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            self.reply(400)
            return
        service = self.server.service
        agent = re.fullmatch(r"/agent/([a-z0-9-]{1,24})/(working|waiting|failed|done|clear)", self.path)
        if agent:
            # A subagent finishing is not the turn finishing, but its approval still waits on the user.
            if not body.get("agent_id") or agent[2] == "waiting":
                session = str(body.get("session_id") or body.get("conversationId") or "")
                service.agent(agent[1], session, agent[2], Path(str(body.get("cwd") or "")).name)
        elif self.path == "/settings":
            service.update(body)
        elif self.path == "/dismiss":
            service.dismiss()
        elif self.path == "/find":
            service.find.set()
        else:
            self.reply(404)
            return
        self.reply(200, b"{}")

    def log_message(self, *_):
        pass


def open_panel():
    url = f"http://127.0.0.1:{PORT}/"
    browser = which("brave-browser") or which("google-chrome") or which("chromium")
    command = (browser, f"--app={url}") if browser else ("xdg-open", url)
    subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def main():
    service = Service()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Panel)
    server.service = service
    threads_init()
    for loop in (service.run_signals, service.run_strip, service.run_desktop, service.run_weather):
        Thread(target=loop, daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    server.serve_forever()


if __name__ == "__main__":
    open_panel() if sys.argv[1:] == ["open"] else main()
