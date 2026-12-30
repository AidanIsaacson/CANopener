"""Settings every front-end can share, in ``~/.config/canopener/settings.json``.

The desktop GUI still keeps its own values in Qt's ``QSettings`` (window geometry and the like
belong there); this store is for things that aren't tied to one toolkit: the CAN connection,
units, the active profile, sound cues, the handheld's controls and screen, and which measurement
sources (meters) are switched on. The on-device Pygame UI reads and writes only this file.

Keys are flat, dotted strings (``"can.bitrate"``). ``get`` falls back to ``DEFAULTS``, so a key
added later needs no migration. Every ``set`` writes the file straight away (atomically), so a
handheld that loses power keeps its settings.

More than one program can have the file open (the handheld UI running while ``canopener-cli``
changes something): a save writes only the keys this program changed on top of what's in the file
now, and ``get`` notices a file another program changed (checked about once a second).
"""

import json
import os
import threading
import time

from . import config

FILE_NAME = "settings.json"

DEFAULTS: dict = {
    # shared by every front-end
    "ui": "",                           # "device": `canopener` starts the handheld UI (canopener.frontends)
    "units": "metric",
    "units.custom": {},
    "profile": "generic",
    "data_dir": "",
    "can.source": "socketcan",          # core.connection kinds: socketcan / elm / sim / obd-sim / profile-sim ...
    "can.iface": "can0",
    "can.bitrate": 0,                   # 0 = auto: listen first (the signal finder picks it). Auto-Connect
    "can.listen_only": False,
    "can.data_bitrate": 0,              # CAN FD: the data phase's bitrate (0 = classic CAN; FD is never guessed)
    "can.connect_on_start": False,
    "can.second": "off",                # the other on-board port: "off", or "watch" (listen-only, recorded too)
    "can.second.bitrate": 0,            # its own bitrate (0 = auto): buses on one machine often differ
    "can.main_auto": True,              # two ports in use: the busier one is the main bus (off once one is picked)
    "can.ports_off": [],                # on-board CAN ports not in use ("can2"): left out of the interface list
    "hardware.can_a.oscillator": 20000000,      # CAN stack crystals and SPI speeds (core.bootconfig): 20 MHz on
    "hardware.can_a.spi_hz": 0,                  # the prototype module, 40 MHz on the custom board; SPI 0 = full speed
    "hardware.can_b.oscillator": 20000000,
    "hardware.can_b.spi_hz": 0,
    "hardware.restart_after": 0,                 # when boot settings were last changed (a restart finishes them)
    "upload.profiles": True,            # send profiles made on this unit to the upload server too (core.upload)
    "elm.adapter": "",                  # Bluetooth OBD: the adapter's address (core.bluetooth, can.elm327)
    "car.extended_unconfirmed": False,  # also OBDb's values still being checked for the car's year, marked ?
    "car.extended": "",                 # OBDb signalset for extended live data: "" by make, "-" off (core.obdb)
    "elm.protocol": "0",                # its ATSP protocol: "0" searches, "6" = CAN 11-bit 500k, "A" = J1939 ...
    "profile.auto": True,               # pick protocol and profile for each machine (False: "profile" is pinned)
    "can.profile_before_car": "",       # what the CAN tile used before the Car tile picked the OBD-II profile
    "car.listen": True,                 # hear what a known model broadcasts between questions (core.car_bus)
    "elm.bus": "",                      # a plugin's bus setup id (core.adapter_buses), "" = none
    "bluetooth.names": {},              # address -> the name you gave the adapter
    "elm.sim_vehicle": "11",            # which car the Bluetooth OBD simulator plays: 11 / 29 / pwm / vpw /
    #                                     iso9141 / kwp-slow / kwp (sim.elm.VEHICLES; J1939 follows elm.protocol)
    "show_simulators": False,           # list the simulators as sources (off: a shorter, adapter-only list)
    "sound.speaker": True,
    "sound.buzzer": "auto",
    "sound.link_cues": True,            # chime when traffic drops out / comes back
    "sound.volume": 80,                 # speaker volume, 0-100 (core.sound.amplitude)
    "sound.touch": False,               # chirp on every tap / button press (the handheld)
    "sound.tones": {},                  # event -> tone name or "off" (core.sound.EVENTS / TONES)
    "battery.truck": "auto",            # the truck's battery for the low-voltage alarm: auto / 24 / 36 / 48 / 0 = off
    "log.plan": [],
    "log.triggers": [],                 # timestamps the bus sets while recording (core.capture_triggers)
    # measurement sources (core.meters)
    "meters.sim": False,                # a simulated meter, for trying the logger without hardware
    "meters.serial": "",                # serial port of a JSON-lines meter (Pico / ESP32 bridge)
    "meters.iio": "",                   # IIO ADC device name (e.g. ads1115) read as probe voltages
    "meters.iio_ratio": 1.0,            # input divider: volts at the probe per volt at the ADC
    "meters.off": [],                   # channel ids switched off (an input with nothing on it): not shown or recorded
    "meters.cal": {},                   # channel id -> {offset, gain, ref, when} (core.calibration)
    "meters.cal_ref": 12.0,             # the supply voltage last typed in for a Quick calibration
    # installed options (core.hardware): which on-deck parts this unit has fitted
    "hardware": {},                     # option id -> "yes" / "no" / "auto"; missing = "no"
    "hardware.meter_pico.port": "",     # serial port, if not found by its USB name
    "hardware.logic_pico.port": "",
    "hardware.esp32.port": "",          # "" = /dev/ttyAMA0 (the GPIO14/15 UART)
    # the handheld (canopener.device)
    "device.window": "800x480",         # window size when not full screen (trying it on a laptop)
    "device.diagonal_in": 7.0,          # screen size: sizes touch targets in millimetres
    "device.rotate": 0,                 # 0 / 90 / 180 / 270: rotate the picture (and touch) in software
    "device.softkeys_edge": "top",      # where the hardware buttons are: their labels sit on that edge
    "device.buttons": 5,                # hardware buttons along that edge (4 or 5)
    "device.button5": "back",           # what a 5th button does: back / soft / log / tag
    "device.long_press_s": 0.7,         # holding Select this long = Back
    "device.fps": 30,
    "device.theme": "element-zero",     # the handheld's look: core/themes.py (built-in or a themes/*.json)
    "device.accent": "",                # "#rrggbb" in place of the theme's accent colour ("" = the theme's)
    "device.keys": {},                  # key name -> action, on top of device.input.DEFAULT_KEYS
    "device.encoder": "auto",           # evdev device for the rotary encoder: auto / none / /dev/input/eventN
    # volts per button on the button ADC's stacks (10 k pull-up; 0, 2.2 k, 5.6 k, 12 k, 27 k to ground),
    # in each stack's order: top row F1-F5 / up, down, left, right, push / Back, Hold, Record, Timestamp
    "device.button_levels": [0.0, 0.60, 1.18, 1.80, 2.41],
    "device.button_map": {},            # Control mapping: stack position ("2.3" = A2 button 3) -> action ("" = ignore)
    "device.button_tuning": {},         # Control mapping: volts taken for a position, instead of button_levels
    "device.stacks_off": [],            # Control mapping: stacks switched off (not wired yet): 1, 2, 3
    "device.encoder_reverse": False,    # Control mapping: the encoder turns the other way (A and B swapped)
    "battery.divider": 115 / 15,        # pack volts per volt on the button ADC's A0 (100 k over 15 k)
    "battery.cells": 5,                 # Li-ion cells in series (a 20V MAX pack: 5)
    "battery.power_off": True,          # power off when the pack is flat (packs don't all cut off themselves)
    "device.games": False,              # Games on the home screen (System > About, seven times)
    "device.home": "grid",              # home screen: "grid" (equal tiles) or "big" (CAN and Car big, home.py)
    "device.tile_order": [],            # home tiles as dragged into place (mode ids; device/modes.py)
    "device.live_view": {},             # CAN > Live: picks, grid, the enlarged value (device/screens/live.py)
    "device.live_group": "",            # CAN > Live's Group row: none / source / group headings (core.live.sections)
    #                                     "" = not chosen: by controller on a CANopen machine that's asked
    "device.meter_zoom": None,          # Meter: the enlarged channel's row key
    "games.harness_best": 0,
    "games.cargo_best": 0,
    "games.loom_level": 1,              # Loom: the highest level opened so far
    "games.arbitration_best": 0,
    "games.hold": "anticlockwise",      # Harness / Cargo: the handheld turned this way (Games > Configure controls)
    "games.push": "swap",               # Harness / Cargo: the encoder push swaps, or "drop"
    "games.encoder_reverse": False,     # games: a click the other way
    "games.doom_turn": 40,              # Doom from CAN: mouse counts per step of the turn binding (- reverses)
    "games.doom_asked": False,          # the "Install Doom?" question has been put (device/doom.py)
    "games.controls": {},               # profile id -> signal bindings (device/game_controls.py)
    # sending captures off the unit (core/upload.py); the server's token is kept apart, not here
    "upload.target": "server",          # which uploader: "server" (deploy/upload-server) or a plugin's id
    "upload.url": "",                   # the upload server, e.g. https://logs.example.com
    "upload.on_save": False,            # queue every capture for upload when it's saved
    "upload.part_mb": 8,                # upload in parts this big (a Cloudflare tunnel takes up to 100 MB)
    "upload.allow_http": False,         # allow a plain http:// server (only on a network you trust)
    "upload.github_repo": "",           # "github" target: owner/name of a private repository (core/upload_github.py)
    "upload.github_branch": "captures",  # the branch captures go on (made with no history of its own)
    "plugins.sources": [],              # GitHub repos to install plugins from (core.plugin_repos)
    "github.client_id": "",             # GitHub App for sign-in ("" = core.github.DEFAULT_CLIENT_ID)
    "plugins.bundled": [],              # bundled plugins switched on (plugins.BUNDLED: "zapi_console", ...)
    "zapi.console_port": "",            # Zapi console mode: the tap on the console's transmit wire
    "zapi.controller_port": "",         # ... and on the controller's
    "zapi.framing": "9600 8N1",         # a starting guess until a logic capture measures it
}


def path() -> str:
    return os.path.join(config.config_dir(), FILE_NAME)


class Settings:
    """A small JSON key/value store. Thread-safe; ``get`` never raises for a missing key."""

    RECHECK = 1.0       # seconds between looks at the file for another program's changes

    def __init__(self, file: str | None = None):
        self.file = file or path()
        self._lock = threading.RLock()
        self._values: dict = {}
        self._listeners: list = []
        self._stamp = None              # the file's (inode, mtime_ns, size) when last read or written
        self._checked = 0.0
        self.load()

    def _file_stamp(self):
        try:
            st = os.stat(self.file)
            # Every save is a new file (os.replace), so the inode tells two saves apart even when they
            # land in the same clock tick with the same size ("github" -> "server").
            return st.st_ino, st.st_mtime_ns, st.st_size
        except OSError:
            return None

    def _read(self) -> dict | None:
        try:
            with open(self.file) as f:
                data = json.load(f)
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def load(self):
        with self._lock:
            self._stamp = self._file_stamp()
            self._checked = time.monotonic()
            self._values = self._read() or {}

    def _refresh(self):
        """Pick up another program's changes, at most every ``RECHECK`` seconds. Listeners
        aren't called: they'd run on whichever thread happened to read a setting."""
        now = time.monotonic()
        if now - self._checked < self.RECHECK:
            return
        self._checked = now
        if self._file_stamp() != self._stamp:
            self.load()

    def get(self, key: str, default=None):
        with self._lock:
            self._refresh()
            if key in self._values:
                return self._values[key]
        return DEFAULTS.get(key) if default is None else default

    def __getitem__(self, key: str):
        return self.get(key)

    def set(self, key: str, value):
        with self._lock:
            self._refresh()
            if self._values.get(key, object()) == value:
                return
            self.save({key: value})
        for fn in list(self._listeners):
            fn(key, value)

    def update(self, values: dict):
        with self._lock:
            self.save(dict(values))
        for key, value in values.items():
            for fn in list(self._listeners):
                fn(key, value)

    def reset(self, key: str):
        with self._lock:
            self._refresh()
            if key in self._values:
                self.save(removed=[key])

    def save(self, changes: dict | None = None, removed=()):
        """Write the file: what's in it now (another program may have changed it since we read
        it), with ``changes`` set and ``removed`` taken out. With neither, our whole copy."""
        with self._lock:
            if changes is not None or removed:
                if self._file_stamp() != self._stamp:
                    self._values = self._read() or self._values
                self._values.update(changes or {})
                for key in removed:
                    self._values.pop(key, None)
            config.ensure_dir(os.path.dirname(self.file))
            tmp = self.file + ".tmp"
            with open(tmp, "w") as f:
                json.dump(self._values, f, indent=2, sort_keys=True)
            os.replace(tmp, self.file)
            self._stamp = self._file_stamp()
            self._checked = time.monotonic()

    def on_change(self, fn):
        """Call ``fn(key, value)`` after each change (on the caller's thread)."""
        self._listeners.append(fn)

    def as_dict(self) -> dict:
        with self._lock:
            return {**DEFAULTS, **self._values}
