# Signalbox

**Your LED strip shows what your coding agents are doing.** Amber when Claude Code or Codex needs you, green when it finishes, red when it fails. The rest of the time it is a good ambient light.

Signalbox is a small Linux service for cheap Bluetooth LED strips of the `BJ_LED` family. It keeps the strip connected, decides what it should show, and gives you a control panel in the browser. No phone app, no account and no cloud control.

![The panel while an agent is waiting for you](screenshots/agent-needs-you.png)

## What the strip shows

The first of these that applies wins:

| Priority | When | Light |
| --- | --- | --- |
| 1 | An agent needs your answer or approval | Amber |
| 2 | An agent stopped with an error | Red |
| 3 | An agent just finished | Green flash |
| 4 | An agent is working | Slow blue pulse |
| 5 | A film, video or music is playing | Your chosen scene, at its own brightness |
| 6 | Nothing else is going on | Your ambient scene or colour |

A finished agent stays green for five minutes, but gives way to a film after the first flash. If it finishes while your screen is locked, the strip drops to a faint green glow after ten minutes and lights up fully again when you unlock.

## Features

- **17 scenes**, including Sunset, Aurora, Cyberpunk and Candle, plus the 22 effects built into the strip.
- **Live scenes**: Weather follows the sky in your city, and Day cycle goes from warm mornings to deep red nights.
- **Several agents at once**, listed by project folder.
- **Keeps the laptop awake** while an agent works, only when plugged in.
- **Reconnects by itself** after a drop. After ten failed tries it rests until you press Connect.
- **Light and dark panel**, following your system.

| Preview a scene before using it | Watching a film |
| --- | --- |
| ![Scene menu with a colour preview](screenshots/scenes.png) | ![Panel in light mode while a film plays](screenshots/watching-light.png) |

## What you need

- A strip whose Bluetooth name starts with `BJ_LED` or `BJ-5VRGB`. Check with `bluetoothctl scan le`.
- Linux with systemd, BlueZ and Python 3.10 or newer.

It is developed on KDE Plasma. On other desktops the strip, panel, scenes and agents do not depend on KDE. Screen lock detection and keeping the laptop awake need the matching desktop services, and are skipped where those are missing.

## Install

On Debian or Ubuntu:

```sh
sudo apt install python3-dbus python3-gi bluez curl git
git clone https://github.com/PraneethReddy-github/signalbox.git
cd signalbox
./install.sh
```

On other distributions, install the same packages under their local names. Keep the folder where it is, because the service runs from it. If you move it, run `./install.sh` again.

## Use

1. Power the strip, and close the phone app if it is connected.
2. Open **LED Panel** from your app menu, or go to <http://127.0.0.1:7853/>.
3. Pick a scene or a colour. The first strip found is remembered as yours.

### Connect your agents

```sh
python3 agent_hooks.py install
```

This adds hooks to `~/.claude/settings.json` and `~/.codex/hooks.json`, whichever tools you have. Your other hooks stay, and the old file is saved next to it with `.before-led` added to its name. Restart running sessions afterwards. In Codex, open `/hooks` once and trust the new hooks.

Any other tool or script can report its state too:

```sh
curl -H 'Content-Type: application/json' -d '{"session_id": "1", "cwd": "/path/to/project"}' \
  http://127.0.0.1:7853/agent/my-script/working
```

The states are `working`, `waiting`, `failed`, `done` and `clear`.

## If something is wrong

| Problem | Try |
| --- | --- |
| Strip not found | Turn on Bluetooth, disconnect the phone app, then press Connect |
| You bought a new strip | Stop the service, set `"strip": ""` in `~/.config/led/settings.json`, start it again |
| Panel does not open | `systemctl --user status led` |
| Anything else | `journalctl --user -u led -f` shows what the service is doing |

## Privacy

The panel only listens on your own computer. The one outside request is for the Weather scene: it sends your city name and rough coordinates to [Open-Meteo](https://open-meteo.com/), and only while that scene is selected. The city is guessed from your time zone unless you type one.

## Remove

```sh
python3 agent_hooks.py remove
./install.sh remove
```

Your settings stay in `~/.config/led`.

## Code

| File | Purpose |
| --- | --- |
| `ledd.py` | The service: priorities, scenes, panel server |
| `bojiable.py` | Bluetooth driver for the strip |
| `panel.html` | The control panel |
| `agent_hooks.py` | Adds and removes the agent hooks |
| `test_ledd.py` | Checks, no strip needed: `python3 test_ledd.py` |

## Credits

The strip's command format and effect list come from [8none1/bj_led](https://github.com/8none1/bj_led). Fonts are [B612](https://github.com/polarsys/b612) and [Big Shoulders](https://github.com/xotypeco/big_shoulders), under the SIL Open Font License in `fonts/`.

Signalbox is released under the [MIT License](LICENSE).
