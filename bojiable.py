"""Bluetooth control for Bojia's BJ_LED family using Linux BlueZ."""

from contextlib import suppress
from time import monotonic, sleep

import dbus


BLUEZ = "org.bluez"
ADAPTER = f"{BLUEZ}.Adapter1"
DEVICE = f"{BLUEZ}.Device1"
CHARACTERISTIC = f"{BLUEZ}.GattCharacteristic1"
WRITE_UUIDS = {
    "0000ee01-0000-1000-8000-00805f9b34fb": "01",
    "0000ee02-0000-1000-8000-00805f9b34fb": "02",
    "0000ee02-0000-1000-2000-00805f9b34fb": "02",
}

# Command layout and effect IDs from https://github.com/8none1/bj_led.
EFFECTS = (
    "Colour cycle", "Red fade", "Green fade", "Blue fade", "Yellow fade",
    "Cyan fade", "Magenta fade", "White fade", "Red / green fade",
    "Red / blue fade", "Green / blue fade", "Rainbow fade", "Colour strobe",
    "Red strobe", "Green strobe", "Blue strobe", "Yellow strobe", "Cyan strobe",
    "Magenta strobe", "White strobe", "Colour jump", "RGB jump",
)


def power_packet(on):
    return bytes.fromhex("69 96 02 01") + bytes((int(on),))


def scaled_rgb(colour, brightness):
    rgb = bytes.fromhex(colour.removeprefix("#"))
    return bytes(round(value * brightness / 100) for value in rgb)


def colour_packet(colour, brightness):
    # Bojia's full colour frame includes a level byte after the RGB channels.
    level = round(255 * brightness / 100)
    return bytes.fromhex("69 96 05 02") + scaled_rgb(colour, brightness) + bytes((level,))


def effect_packet(effect, speed):
    return bytes.fromhex("69 96 03 03") + bytes((EFFECTS.index(effect), 11 - speed))


class BojiaBluetooth:
    def __init__(self):
        self.bus = None
        self.connected_device = None
        self.characteristic = None
        self.owns_connection = False

    def interface(self, path, name):
        if self.bus is None:
            self.bus = dbus.SystemBus(private=True)
        return dbus.Interface(self.bus.get_object(BLUEZ, path, introspect=False), name)

    def objects(self):
        return self.interface("/", "org.freedesktop.DBus.ObjectManager").GetManagedObjects(timeout=4)

    def scan(self):
        adapter_path = next((path for path, obj in self.objects().items()
                             if obj.get(ADAPTER, {}).get("Powered")), None)
        if adapter_path is None:
            raise RuntimeError("Turn on Bluetooth in your laptop’s settings, then scan again.")
        adapter = self.interface(adapter_path, ADAPTER)
        adapter.SetDiscoveryFilter({"Transport": "le"}, signature="a{sv}", timeout=4)
        adapter.StartDiscovery(timeout=4)
        try:
            sleep(5)
            devices = {}
            for path, interfaces in self.objects().items():
                info = interfaces.get(DEVICE, {})
                name = str(info.get("Name", ""))
                if info.get("Adapter") == adapter_path and name.upper().startswith(("BJ_LED", "BJ-5VRGB")):
                    devices[f"{name}  ·  {info['Address']}"] = (path, name)
            return dict(sorted(devices.items()))
        finally:
            with suppress(dbus.DBusException):
                adapter.StopDiscovery(timeout=4)

    def connect(self, path, name):
        properties = self.interface(path, "org.freedesktop.DBus.Properties")
        device = self.interface(path, DEVICE)
        self.owns_connection = not properties.Get(DEVICE, "Connected", signature="ss", timeout=4)
        self.connected_device = device
        try:
            if self.owns_connection:
                device.Connect(timeout=12)
            deadline = monotonic() + 8
            while monotonic() < deadline:
                if properties.Get(DEVICE, "ServicesResolved", signature="ss", timeout=4):
                    break
                sleep(0.2)
            else:
                raise RuntimeError("Bluetooth connected, but the strip’s controls did not load. Try again.")

            channels = {}
            for char_path, interfaces in self.objects().items():
                char = interfaces.get(CHARACTERISTIC, {})
                channel = WRITE_UUIDS.get(str(char.get("UUID", "")).lower())
                flags = char.get("Flags", ())
                if channel and str(char_path).startswith(f"{path}/"):
                    if "write-without-response" in flags:
                        channels[channel] = (char_path, "command")
                    elif "write" in flags:
                        channels.setdefault(channel, (char_path, "request"))
            preferred = "02" if name.upper().startswith("BJ_LED_M") else "01"
            for channel in (preferred, "01" if preferred == "02" else "02"):
                if channel in channels:
                    char_path, self.write_type = channels[channel]
                    self.characteristic = self.interface(char_path, CHARACTERISTIC)
                    return f"EE{channel}"
            raise RuntimeError("Connected, but this controller has no supported EE01 or EE02 write channel.")
        except Exception:
            with suppress(dbus.DBusException):
                self.disconnect()
            raise

    def send(self, packet):
        if self.characteristic is None:
            raise RuntimeError("Connect to the strip first.")
        try:
            self.characteristic.WriteValue(dbus.ByteArray(packet), {"type": self.write_type},
                                           signature="aya{sv}", timeout=5)
        except dbus.DBusException:
            with suppress(dbus.DBusException):
                self.disconnect()
            raise

    def disconnect(self):
        device, owns_connection = self.connected_device, self.owns_connection
        self.connected_device = self.characteristic = None
        self.owns_connection = False
        if device is not None and owns_connection:
            try:
                device.Disconnect(timeout=4)
            except dbus.DBusException as error:
                if error.get_dbus_name() != "org.bluez.Error.NotConnected":
                    raise
