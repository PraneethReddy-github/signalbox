#!/bin/sh
# Install the LED service for this user. Run ./install.sh remove to undo it.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"

if [ "${1:-}" = remove ]; then
    systemctl --user disable --now led.service || true
    rm -f "$units/led.service" "$apps/led-panel.desktop"
    systemctl --user daemon-reload
    echo "Removed. Agent hooks, if you added them: python3 agent_hooks.py remove"
    exit 0
fi

if ! /usr/bin/python3 -c 'import sys, dbus, gi; assert sys.version_info >= (3, 10)'; then
    echo "Needs Python 3.10+ with dbus and gi. On Debian or Ubuntu: sudo apt install python3-dbus python3-gi bluez curl" >&2
    exit 1
fi

mkdir -p "$units" "$apps"
cat > "$units/led.service" <<UNIT
[Unit]
Description=LED strip service
PartOf=graphical-session.target
After=graphical-session.target

[Service]
ExecStart=/usr/bin/python3 -u "$here/ledd.py"
Restart=always
RestartSec=5

[Install]
WantedBy=graphical-session.target
UNIT

cat > "$apps/led-panel.desktop" <<ENTRY
[Desktop Entry]
Type=Application
Name=LED Panel
Comment=Control the LED strip
Exec=/usr/bin/python3 "$here/ledd.py" open
Icon=preferences-desktop-color
Categories=Utility;
Keywords=led;light;strip;
Actions=dismiss;

[Desktop Action dismiss]
Name=Clear agent light
Exec=curl -s -o /dev/null -H "Content-Type: application/json" -d {} http://127.0.0.1:7853/dismiss
ENTRY

systemctl --user daemon-reload
systemctl --user enable led.service
systemctl --user restart led.service
echo "Running. Open LED Panel from your app menu, or visit http://127.0.0.1:7853/"
