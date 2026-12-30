"""System settings: everything that isn't tied to one mode. Stored in ``core.settings``
(``~/.config/canopener/settings.json``), shared with every front-end.

Left / right on the d-pad changes the focused value; Select opens a list to pick from.
"""

import glob
import os
import subprocess
import time

from ... import __version__
from ...core import config, hardware, meters, pack_voltage, sound, storage, system, themes, units, updates
from ...core.connection import SIM_CARS
from ..input import ACTION_NAMES
from . import calibrate, diagnostics
from .base import InfoDialog, Row, RowList, Screen, SoftKey, choose, confirm, cycle, label_of, show_messages
from .wifi import WifiScreen
from .wifi import summary as wifi_summary


def status(ctx) -> str:
    return f"Units: {units.describe(ctx.units)}"


ROTATIONS = [("0° (as mounted)", 0), ("90°", 90), ("180° (upside down)", 180), ("270°", 270)]
DIAGONALS = [(f'{d:g}"', d) for d in (5.0, 7.0, 8.0, 10.1, 13.3)]
HOMES = [("Equal tiles", "grid"), ("CAN and Car big", "big")]
EDGES = [("Top", "top"), ("Bottom", "bottom")]
BUTTONS = [("4", 4), ("5", 5)]
BUTTON5 = [("Back", "back"), ("Soft key 5 (use with a dedicated Back button)", "soft"), ("Start / stop log", "log"),
           ("Timestamp", "tag"), ("Hold", "hold")]
UNITS = [("Metric (kPa, °C, km/h)", units.METRIC), ("Imperial (psi, °F, mph)", units.IMPERIAL)]
LONG_PRESS = [(f"{s:g} s", s) for s in (0.5, 0.7, 1.0, 1.5)]
WINDOWS = [(s, s) for s in ("800x480", "1024x600", "1280x720", "1280x800")]
VOLUMES = [("Off", 0)] + [(f"{v}%", v) for v in range(10, 101, 10)]
TONE_OPTIONS = [("Off", sound.OFF)] + [(sound.TONE_LABELS.get(t, t), t) for t in sound.TONES]
RATIOS = [("1 (straight to the ADC)", 1.0), ("6 (50k / 10k divider)", 6.0), ("11 (100k / 10k)", 11.0),
          ("21.04 (1M / 49.9k)", 21.04)]


def _home(path: str) -> str:
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path.startswith(home + os.sep) else path


def serial_ports() -> list[str]:
    return sorted(glob.glob("/dev/ttyACM*") + glob.glob("/dev/ttyUSB*") + glob.glob("/dev/serial/by-id/*"))


UNLOCK_OPENS, UNLOCK_GAP_S = 7, 10.0

# System's groups: page title -> the method building its rows (SettingsScreen._page_<name>)
SECTIONS = {"Display": "display", "Controls": "controls", "Sound": "sound", "Meters": "meters",
            "Simulators": "simulators", "Installed options": "installed", "Storage": "storage",
            "Software": "software", "Remote help": "remote"}


class SettingsScreen(Screen):
    """System: a short menu (one row per group, a few things done straight from it); each group
    opens as its own page (``section``)."""

    title = "System"

    def __init__(self, app, section: str | None = None):
        super().__init__(app)
        self.section = section if section in SECTIONS else None
        if self.section:
            self.title = self.section
        self.rows = RowList(self._rows)
        self._about_opens: list[float] = []     # Games unlock: About, seven times in a row

    def _set(self, key, value, then=None):
        self.ctx.settings.set(key, value)
        if then:
            then()

    def _row(self, label, key, options, then=None, hint=""):
        s = self.ctx.settings
        return Row(label, lambda: label_of(options, s.get(key)),
                   select=lambda: choose(self.app, label, options, s.get(key), lambda v: self._set(key, v, then)),
                   adjust=lambda d: self._set(key, cycle(options, s.get(key), d), then), hint=hint)

    def _toggle(self, label, key, then=None, hint=""):
        s = self.ctx.settings
        return Row(label, select=lambda: self._set(key, not s.get(key), then), check=lambda: s.get(key), hint=hint)

    def _open(self, section: str):
        self.app.push(SettingsScreen(self.app, section))

    def _rows(self):
        if self.section:
            return getattr(self, "_page_" + SECTIONS[self.section])()
        return self._menu()

    # --- remote help (core.remote) ---
    def _remote_summary(self) -> str:
        r = self.ctx.remote
        if r is None or not r.running:
            return "off"
        return f"on, {int(r.ends_in // 60) + 1} min left" if r.state == "open" else r.state

    def _page_remote(self):
        ctx, r = self.ctx, self.ctx.remote
        on = r is not None and r.running
        rows = [Row("Remote help", kind="header"),
                Row("Calls out to the upload server so a helper with its remote key can look at this unit: "
                    "its screen, logs and profiles, the connection, and read-only questions to the vehicle.",
                    kind="info", hint="Anything that could change the vehicle asks you here first. It works "
                                      "from a phone hotspot. Nothing can connect unless you start it.")]
        if on:
            rows.append(Row({"open": "On", "connecting": "Connecting..."}.get(r.state, r.state), kind="info",
                            level=lambda: "ok" if r.state == "open" else "wait",
                            hint=f"{int(r.ends_in // 60) + 1} min left" if r.state == "open" else ""))
            rows.append(Row("Stop remote help", kind="action", select=ctx.remote_stop))
        else:
            if r is not None and r.state.startswith("ended"):
                rows.append(Row(r.state.capitalize(), kind="info", level=lambda: "idle"))
            for minutes, label in ((30, "30 minutes"), (120, "2 hours"), (240, "4 hours")):
                rows.append(Row(f"Start for {label}", kind="action", select=lambda m=minutes: self._remote_start(m)))
        rows.append(Row("Full access (SSH tunnel)", kind="header"))
        t = ctx.tunnel
        if t is not None and (t.running or t.state == "connecting"):
            rows.append(Row("Tunnel " + t.state, kind="info", level=lambda: "ok" if t.state == "open" else "wait",
                            hint=t.where()))
            rows.append(Row("Close the tunnel", kind="action", select=ctx.tunnel_stop))
        else:
            if t is not None and t.state.startswith("ended"):
                rows.append(Row("Tunnel " + t.state, kind="info", level=lambda: "idle"))
            rows.append(Row("Open an SSH tunnel", kind="action", select=self._tunnel_start,
                            hint="for hands-on work: a helper who can log in to this unit gets a full login"))
        if r is not None and r.log:
            rows.append(Row("What it has done", kind="header"))
            for e in reversed(r.log[-12:]):
                rows.append(Row(e.action, time.strftime("%H:%M:%S", time.localtime(e.t)), kind="info", hint=e.text,
                                level=lambda e=e: "ok" if e.ok else "bad"))
        return rows

    def _tunnel_start(self):
        def go():
            why = self.ctx.tunnel_start()
            if why:
                self.ctx.toast(why)
        confirm(self.app, "Open an SSH tunnel?",
                "This lets a helper log in to this unit over the internet, through your upload server, with "
                "everything that login can do: far more than remote help. Only someone whose key or password "
                "this unit already accepts gets in. It stays open until you close it here, stop remote help, "
                "or the unit is switched off.", "Open", go)

    def _remote_start(self, minutes):
        why = self.ctx.remote_start(minutes)
        if why:
            self.ctx.toast(why)

    # --- the top level ---
    def _menu(self):
        ctx, s = self.ctx, self.ctx.settings

        def group(name, summary, hint=""):
            return Row(name, summary, select=lambda: self._open(name), kind="menu", hint=hint)
        n_buttons = int(s.get("device.buttons") or 5)
        meters_on = len(ctx.hub.sources())
        sims = [n for n, on in (("machine", s.get("show_simulators")), ("meter", s.get("meters.sim"))) if on]
        rows = [
            group("Display", lambda: label_of(themes.available(), s.get("device.theme")),
                  "theme, brightness, screen size, rotation"),
            group("Controls", lambda: f"{n_buttons} buttons, {s.get('device.softkeys_edge')}",
                  "where the buttons are, what button 5 does, key map"),
            self._row("Units", "units", UNITS),
            group("Sound", lambda: "off" if not s.get("sound.speaker") else f"{s.get('sound.volume')}%",
                  "volume, chirps, tones for events, buzzer"),
            group("Meters", lambda: f"{meters_on} on" if meters_on else "none on",
                  "USB / serial meter, the Pi's ADC, calibration"),
            group("Simulators", lambda: ", ".join(sims) if sims else "off",
                  "a pretend machine, car and meter, to try things"),
            group("Installed options", "", "what this unit has fitted"),
            group("Storage", self._free_text, "logs folder, copy logs to USB, upload server"),
            group("Software", __version__, "updates, plugins, desktop app"),
            Row("Wi-Fi", lambda: wifi_summary(ctx), select=lambda: self.app.push(WifiScreen(self.app)), kind="menu",
                hint="which network it's on, its address, join another"),
            group("Remote help", self._remote_summary, "let someone you trust look at this unit from elsewhere"),
            Row("Messages", lambda: str(len(ctx.messages)) if ctx.messages else "none",
                select=lambda: show_messages(self.app),
                hint="what popped up lately, newest first (a tap on a message does the same)"),
            Row("About this device", select=self._about, hint="temperature, network, screen"),
            Row("Power", kind="header"),
            *([Row("Battery", self._battery_text, select=self._battery_off,
                   hint="power off by itself when the pack is flat: select to turn on or off")]
              if ctx.hardware.available("button_adc") else []),
            # Exits cleanly, so the Pi's service (Restart=on-failure) leaves the desktop showing.
            Row("Exit to desktop", select=lambda: confirm(
                self.app, "Exit to the desktop?",
                "CANopener closes and the Pi's desktop shows. Open it again from the menu (CANopener) or by "
                "restarting. A recording in progress is stopped and saved.", "Exit",
                lambda: setattr(self.app, "running", False)), hint="close CANopener"),
            Row("Restart", select=lambda: self._power("Restart", system.REBOOT)),
            Row("Power off", select=lambda: self._power("Power off", system.POWER_OFF)),
        ]
        return rows

    def _battery_text(self) -> str:
        b, s = self.ctx.battery, self.ctx.settings
        off = "" if s.get("battery.power_off") else ", stays on when flat"
        if b is None:
            return "not read yet" + off
        if b.state == "absent":
            return f"no pack read yet ({b.volts:.1f} V){off}"
        return f"{b.percent}%, {b.volts:.1f} V{off}"

    def _battery_off(self):
        s = self.ctx.settings
        on = not s.get("battery.power_off")
        s.set("battery.power_off", on)
        self.ctx.toast("Powers off by itself when the pack is flat" if on else
                       "Stays on when the pack is flat: only warns. Over-draining a pack can ruin it.")

    # --- the groups ---
    def _page_display(self):
        s = self.ctx.settings
        rows = [Row("Look", kind="header"),
                Row("Theme", lambda: label_of(themes.available(), s.get("device.theme")),
                    select=lambda: choose(self.app, "Theme", themes.available(), s.get("device.theme"),
                                          lambda v: self._set("device.theme", v)),
                    adjust=lambda d: self._set("device.theme", cycle(themes.available(), s.get("device.theme"), d)),
                    hint=f"add your own in {_home(themes.themes_dir())} (see the manual)"),
                self._row("Accent colour", "device.accent", themes.ACCENTS),
                self._row("Home screen", "device.home", HOMES, hint="big: they say what's going on, and tiles "
                          "past the main ones move into Other"),
                Row("Screen", kind="header")]
        level = system.brightness()
        if level is not None:
            rows.append(Row("Brightness", f"{round(level * 100)}%", adjust=self._brightness,
                            select=lambda: self._brightness(1)))
        rows += [
            self._row("Screen size", "device.diagonal_in", DIAGONALS, hint="sizes touch targets to 10 mm"),
            self._row("Rotate picture", "device.rotate", ROTATIONS, hint="takes effect at the next start"),
            self._row("Window size (not full screen)", "device.window", WINDOWS, hint="trying it on a laptop; "
                      "takes effect at the next start"),
        ]
        return rows

    def _page_controls(self):
        return [
            Row("Buttons", kind="header"),
            self._row("Hardware buttons on the", "device.softkeys_edge", EDGES, hint="soft-key labels sit by them"),
            self._row("Number of buttons", "device.buttons", BUTTONS),
            self._row("Button 5 does", "device.button5", BUTTON5),
            self._row("Hold Select for Back", "device.long_press_s", LONG_PRESS),
            Row("Key map", select=self._keymap, hint="which key / button does what"),
            Row("Control mapping", select=lambda: self.app.open_mode("controls"), kind="menu",
                hint="test every button and the encoder live, and fix what each does"),
        ]

    def _page_sound(self):
        ctx, s = self.ctx, self.ctx.settings
        return [
            Row("Speaker", kind="header"),
            self._row("Volume", "sound.volume", VOLUMES, lambda: ctx.play_tone("test"),
                      hint="the speaker (a buzzer has one loudness)"),
            self._toggle("Speaker", "sound.speaker"),
            Row("Test sound", select=lambda: ctx.play_tone("test")),
            Row("When", kind="header"),
            self._toggle("Chirp on taps and buttons", "sound.touch", lambda: ctx.cue("touch"),
                         hint="a short tick each time a press registers"),
            self._toggle("Chime when CAN traffic drops / returns", "sound.link_cues"),
            self._row("Truck battery low alarm", pack_voltage.SETTING, pack_voltage.CHOICES,
                      hint="electric trucks: Auto tells 24, 36 or 48 V from what it reads when connected"),
            Row("Tones for events", select=lambda: self.app.push(TonesScreen(self.app)),
                hint="pick a sound (or none) for each: log started, codes found, ..."),
            Row("Buzzer", kind="header"),
            Row("Buzzer", lambda: s.get("sound.buzzer"), select=self._buzzer, hint="auto, off, or pwm:CHIP:CHANNEL"),
        ]

    def _page_meters(self):
        ctx, s = self.ctx, self.ctx.settings
        rows = [
            Row("Sources", kind="header"),
            Row("USB / serial meter", lambda: s.get("meters.serial") or "Off", select=self._serial,
                hint="Pico / ESP32 bridge, JSON lines"),
            Row("ADC on the Pi", lambda: s.get("meters.iio") or "Off", select=self._iio, hint="kernel IIO driver"),
            self._row("ADC input divider", "meters.iio_ratio", RATIOS, ctx.iio_ratio_changed),
            self._toggle("Simulated meter", "meters.sim", ctx.apply_meters, hint="four probes on a pretend sensor"),
            Row("Accuracy", kind="header"),
            Row("Calibration", lambda: calibrate.summary(ctx), select=lambda: self.app.push(
                calibrate.CalibrationScreen(self.app)), kind="menu",
                hint="zero and gain per channel, against a known voltage"),
        ]
        srcs = ctx.hub.sources()
        if srcs:
            rows.append(Row("Status", kind="header"))
        for src in srcs:
            rows.append(Row(src.name, src.status.text, kind="info", level=lambda src=src: src.status.level,
                            hint=src.status.detail))
        return rows

    def _page_simulators(self):
        ctx, s = self.ctx, self.ctx.settings
        return [
            Row("Try it without hardware", kind="header"),
            Row("Show simulators", select=lambda: ctx.set_show_simulators(not s.get("show_simulators")),
                check=lambda: s.get("show_simulators"), hint="a pretend machine and car under CAN > Connect"),
            self._toggle("Simulated meter", "meters.sim", ctx.apply_meters, hint="four probes on a pretend sensor"),
            self._row("Bluetooth OBD simulator plays", "elm.sim_vehicle", SIM_CARS,
                      hint="which kind of car: CAN, or an older J1850 / K-line one"),
        ]

    def _page_installed(self):
        return self._hardware_rows()

    def _free_text(self) -> str:
        free = system.disk_free(config.data_dir() if os.path.isdir(config.data_dir()) else os.path.expanduser("~"))
        return f"{system.fmt_bytes(free[0])} free" if free else ""

    def _page_storage(self):
        free = system.disk_free(config.data_dir() if os.path.isdir(config.data_dir()) else os.path.expanduser("~"))
        return [
            Row("Logs", kind="header"),
            Row("Logs folder", config.data_dir(), kind="info",
                hint=f"{system.fmt_bytes(free[0])} free of {system.fmt_bytes(free[1])}" if free else ""),
            Row("Copy all logs to a USB stick", select=self._export_all),
            Row("Uploads", kind="header"),
            Row("Upload server", lambda: self.ctx.settings.get("upload.url") or "none", select=self._type_server,
                hint="where Data log > Upload sends a saved log (and remote help calls out to)"),
            Row("Upload token", self._token_text, select=self._type_token,
                hint="the server's upload key: kept on this unit only, readable by it alone"),
        ]

    def _token_text(self) -> str:
        from ...core import upload
        return "set" if upload.load_token() else "none"

    def _type_server(self):
        from ...core import upload
        from .keyboard import KeyboardScreen
        s = self.ctx.settings

        def done(text):
            url = upload.normalize_url(text)
            s.set("upload.url", url)
            self.ctx.toast(f"Upload server: {url or 'none'}")

        def check(text):
            return "" if "." in text and " " not in text.strip() else "An address like logs.example.com"
        self.app.push(KeyboardScreen(self.app, "Upload server address", done, initial=s.get("upload.url") or "",
                                     check=check, hint="https:// is added if left out"))

    def _type_token(self):
        from ...core import upload
        from .keyboard import KeyboardScreen

        def done(text):
            upload.save_token(text)
            self.ctx.toast("Upload token saved" if text.strip() else "Upload token removed")
        self.app.push(KeyboardScreen(self.app, "Upload token", done, secret=True,
                                     hint="as given by whoever runs the server; shown as dots"))

    def _page_software(self):
        s = self.ctx.settings
        rows = [
            Row("CANopener", kind="header"),
            Row("Check for updates", __version__, select=self._check_updates,
                hint="download the newest CANopener from GitHub (needs internet)"),
            Row("Plugins", self._plugins_summary, select=self._plugins,
                hint="sign in to GitHub; install and update plugins (private ones too)"),
            Row("Team access", self._team_summary, select=self._team,
                hint="the team plugin from your upload server, once this unit is approved"),
            Row("Desktop app instead", select=self._to_desktop, hint="switch to the laptop window (Qt)"),
        ]
        if s.get("device.games"):
            rows.append(Row("Show games", select=lambda: s.set("device.games", False), check=lambda: True,
                            hint="hide them again (System > About brings them back)"))
        return rows

    def _hardware_rows(self):
        """Installed options: what this unit has fitted. Not installed = never touched. Setting one
        also sets up the Pi for it (its boot-config lines and driver, core.bootconfig), after asking."""
        from ...core import bootconfig
        hw, ctx = self.ctx.hardware, self.ctx
        stages = [(f"Stage {st}", st) for st in hardware.STAGES]
        rows = [Row("Installed options", kind="header"),
                Row("Set all from build stage", select=lambda: choose(
                    self.app, "Built up to stage", stages, None,
                    lambda st: (hw.set_stage(st), self._boot_changes())),
                    hint="then change single parts below"),
                Row("Diagnostics", select=lambda: self.app.push(diagnostics.DiagnosticsScreen(self.app)),
                    kind="menu", hint="run the checks for a part, read and save the output")]
        pending = ctx.boot_plan()
        if not pending.empty:
            rows.append(Row("Set up the Pi for these parts", kind="action", select=self._boot_changes,
                            level=lambda: "wait", hint=f"{len(pending.add) + len(pending.remove)} change(s) to its "
                                                       "boot settings waiting"))
        elif ctx.boot_restart_needed():
            rows.append(Row("Restart to finish setting up", kind="action", level=lambda: "wait",
                            select=lambda: self._power("Restart", system.REBOOT),
                            hint="boot settings were changed since the last start"))

        def setter(oid):
            return lambda v: (hw.set_state(oid, v), self._boot_changes())
        for opt in hardware.OPTIONS:
            st = hw.status(opt.id)
            rows.append(Row(f"{opt.name} (stage {opt.stage})" if opt.stage in hardware.STAGES else opt.name,
                            lambda opt=opt: label_of(hardware.STATES, hw.state(opt.id)),
                            select=lambda opt=opt: choose(self.app, opt.name, hardware.STATES, hw.state(opt.id),
                                                          setter(opt.id)),
                            adjust=lambda d, opt=opt: setter(opt.id)(cycle(hardware.STATES, hw.state(opt.id), d)),
                            level=lambda opt=opt: hw.status(opt.id).level,
                            hint=f"{st.text}: {st.detail}" if st.detail else st.text))
            if opt.id in bootconfig.CAN and hw.state(opt.id) != hardware.NO:
                for label, key, options in (("crystal", "oscillator", bootconfig.OSCILLATORS),
                                            ("SPI speed", "spi_hz", bootconfig.SPI_SPEEDS)):
                    rows.append(self._row(f"    {opt.name} {label}", f"hardware.{opt.id}.{key}", options,
                                          then=self._boot_changes))
        return rows

    def softkeys(self):
        if self.section != "Installed options":
            return []
        return [SoftKey("Diagnose", self._diagnose_focused),
                SoftKey("Run all", lambda: diagnostics.DiagnosticsScreen(self.app).run_fitted())]

    def _diagnose_focused(self):
        """Soft key 1 on Installed options: the checks for the part the focus is on."""
        row = self.rows.focused()
        label = row.label if row is not None else ""
        opt = next((o for o in hardware.OPTIONS if label == o.name or label.startswith(o.name + " (")), None)
        if opt is None:
            self.app.push(diagnostics.DiagnosticsScreen(self.app))
        else:
            diagnostics.run(self.app, [opt.id], opt.name)

    def _boot_changes(self):
        """After a change on Installed options: show what the Pi's boot settings need, and do it
        when the person says yes."""
        from ...core import bootconfig
        ctx = self.ctx
        ctx.apply_meters()
        plan = ctx.boot_plan()
        if plan.empty:
            return
        if not bootconfig.helper_installed():
            self.app.push(InfoDialog(self.app, "One-time setup needed", [
                "To set the Pi up for these parts, CANopener needs permission to change its boot settings. "
                "That takes one command, run once over SSH or with a keyboard:", "", f"  {bootconfig.SETUP}", "",
                "Then come back here and pick Set up the Pi for these parts.", "",
                "What it would change:"] + plan.describe(bootconfig.is_pi5())))
            return

        def done(result):
            if not result.ok:
                self.app.push(InfoDialog(self.app, "Couldn't set it up", [result.message]))
            elif result.restart:
                confirm(self.app, "Restart now?", result.message + " Restarting closes CANopener for a minute; "
                        "a recording in progress is saved.", "Restart", lambda: self._power_now(system.REBOOT),
                        danger=False)
            else:
                ctx.toast(result.message)
        confirm(self.app, "Set up the Pi for this?", "\n".join(
            ["Changes the Pi's boot settings (config.txt, its own marked block only):"] + plan.describe(
                bootconfig.is_pi5())), "Set up", lambda: ctx.apply_boot(plan, done), danger=False)

    def _power_now(self, argv):
        """Restart / power off without asking again (the caller already did)."""
        if self.ctx.unsaved:
            self.app.show_saving()
        self.ctx.shutdown()
        try:
            subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            self.ctx.toast(f"Restart failed: {e}")

    # --- actions ---
    def _brightness(self, d):
        level = system.brightness() or 1.0
        ok, msg = system.set_brightness(round(level * 10 + d) / 10)
        if not ok:
            self.ctx.toast(msg)

    def _keymap(self):
        km = self.app.keymap
        lines = [f"{k.upper():<10} {ACTION_NAMES.get(a, a)}" for k, a in sorted(km.keys.items())]
        lines += ["", f"Button 5 (F5): {ACTION_NAMES.get(km.button5, km.button5)}",
                  "Rotary encoder: move; push: select; hold: back.",
                  "Change keys in settings.json (device.keys), e.g. {\"f6\": \"log\"}."]
        self.app.push(InfoDialog(self.app, "Key map", lines))

    def _buzzer(self):
        opts = [("Auto (find a beeper)", sound.AUTO), ("Off", "off")]
        opts += [(f"PWM {os.path.basename(p)} channel 0", f"pwm:{os.path.basename(p)[7:]}:0")
                 for p in sorted(glob.glob("/sys/class/pwm/pwmchip*"))]
        choose(self.app, "Buzzer", opts, self.ctx.settings.get("sound.buzzer"),
               lambda v: self._set("sound.buzzer", v))

    def _serial(self):
        opts = [("Off", "")] + [(p, p) for p in serial_ports()]
        choose(self.app, "USB / serial meter", opts, self.ctx.settings.get("meters.serial"),
               lambda v: self._set("meters.serial", v, self.ctx.apply_meters))

    def _iio(self):
        opts = [("Off", "")] + [(f"{name} ({os.path.basename(d)})", name) for d, name in meters.iio_devices()]
        choose(self.app, "ADC on the Pi", opts, self.ctx.settings.get("meters.iio"),
               lambda v: self._set("meters.iio", v, self.ctx.apply_meters))

    def _export_all(self):
        from ...core.capture import saved_captures
        items = saved_captures()
        drives = storage.removable_drives()
        if not items:
            self.ctx.toast("No saved logs yet")
            return
        if not drives:
            self.ctx.toast("No USB stick found. Plug one in and try again.")
            return
        ctx = self.ctx

        def copy(path):
            ctx.run_job("Copying to USB", lambda: storage.export_items(items, path),
                        lambda r: ctx.toast(f"Copied {r[1]} file(s) to {r[0]}"))
        choose(self.app, f"Copy {len(items)} log(s) to", [(d.describe(), d.path) for d in drives], None, copy)

    def _about(self):
        temp = system.cpu_temp()
        ips = system.ip_addresses()
        lines = [f"CANopener {__version__}", "",
                 f"CPU temperature: {temp:.0f} °C" if temp is not None else "CPU temperature: n/a",
                 f"Up for {system.fmt_duration(system.uptime())}",
                 "Network: " + (", ".join(f"{a} ({i})" for i, a in ips) if ips else "not connected"),
                 f"Screen: {self.app.size[0]}x{self.app.size[1]}, {self.app.theme.px_per_mm:.1f} px/mm",
                 f"Settings: {self.ctx.settings.file}", f"Logs: {config.logs_dir()}"]
        if self.app.encoder is not None:
            lines.append(f"Encoder: {self.app.encoder.path or self.app.encoder.error or 'looking'}")
        self.app.push(InfoDialog(self.app, "About", lines, corner=(self._games_label, self._toggle_games)))
        self._count_about()

    def _games_label(self) -> str:
        return "Hide games menu" if self.ctx.settings.get("device.games") else "Show games menu"

    def _toggle_games(self):
        on = not self.ctx.settings.get("device.games")
        self.ctx.settings.set("device.games", on)
        self.ctx.toast("Games: on the home screen" if on else "Games hidden")
        if on:
            self._offer_doom()

    def _offer_doom(self):
        from .games import offer_doom
        offer_doom(self.app)                # asked once: Doom is an optional download

    def _count_about(self):
        """Open About seven times in a row (each within 10 s of the last) and Games appears."""
        s = self.ctx.settings
        if s.get("device.games"):
            return
        now = time.monotonic()
        if self._about_opens and now - self._about_opens[-1] > UNLOCK_GAP_S:
            self._about_opens = []
        self._about_opens.append(now)
        left = UNLOCK_OPENS - len(self._about_opens)
        if left <= 0:
            self._about_opens = []
            s.set("device.games", True)
            self.ctx.toast("Games unlocked: they're on the home screen")
            self._offer_doom()
        elif left <= 3:
            self.ctx.toast(f"{left} more...")

    def _plugins(self):
        from .plugins import PluginsScreen
        self.app.push(PluginsScreen(self.app))

    @staticmethod
    def _plugins_summary():
        from ... import plugins
        n = len(plugins.loaded())
        return f"{n} loaded" if n else "none"

    # --- team access (core.team: the same as the desktop app's Help > Team access) ---
    @staticmethod
    def _team_summary():
        from ...core import install, team
        st = team.describe()
        return {team.APPROVED: f"approved{' ' + st.version if st.version else ''}", team.PENDING: "waiting",
                team.WITHDRAWN: "withdrawn"}.get(st.state, install.serial())

    def _team_server(self) -> str:
        from ...core import team, upload
        return (team.load_state().get("server") or self.ctx.settings.get("upload.url")
                or upload.default_server()[0] or "")

    def _team(self, st=None):
        """Show where this unit stands, with what can be done next: ask this unit's upload server for
        access, or type an invite's code (or the whole link) on the keyboard."""
        from ...core import install, team
        st = st or team.describe()
        lines = [f"This unit: {install.serial()}", "", st.message]
        if st.server:
            lines += ["", f"Server: {st.server}"] + ([f"Called: {st.name}"] if st.name else [])
        keys = []
        if st.state in (team.NONE, team.WITHDRAWN):
            server = self._team_server()
            if server:
                lines += ["", f"Ask asks {server} for access; then read out the serial above to whoever "
                              "looks after it."]
                keys.append(SoftKey("Ask", lambda: self._team_run("Asking for access",
                                                                  lambda: team.request(server, team.default_name()))))
            else:
                lines += ["", "No upload server is set on this unit to ask."]
            lines += ["", "Invite types the code you were sent (XXXX-XXXX-XXXX), or the whole link: "
                          "approved at once."]
            keys.append(SoftKey("Invite", lambda: self._team_invite(server)))
        else:
            keys.append(SoftKey("Check", lambda: self._team_run("Checking team access",
                                                                lambda: team.check(install_updates=False))))
            if st.update:
                keys.append(SoftKey("Install", lambda: self._team_run("Installing the team plugin",
                                                                      team.install_update)))
            keys.append(SoftKey("Leave", self._team_leave))
        if self.app.top.title == "Team access":
            self.app.pop()
        self.app.push(InfoDialog(self.app, "Team access", lines, keys=keys))

    def _team_invite(self, server: str):
        from ...core import team
        from .keyboard import KeyboardScreen

        def check(text):
            try:
                team.invite_link(text, server)
            except team.TeamError as e:
                return str(e)
            return ""

        def go(text):
            link = team.invite_link(text, server)
            self._team_run("Joining the team", lambda: team.join(link, team.default_name()))
        hint = (f"The code from the invite, used with {server}; or the whole link" if server
                else "The whole invite link (no upload server is set to use a code with)")
        self.app.push(KeyboardScreen(self.app, "Invite code", go, hint=hint, check=check))

    def _team_run(self, label, fn):
        from ...core import team

        def safe():
            try:
                return fn()
            except team.TeamError as e:
                st = team.describe()
                st.message, st.ok = str(e), False
                return st
        self.ctx.run_job(label, safe, self._team_done)

    def _team_done(self, st):
        self._team(st)
        if st.changed:
            def restart():
                self.app.restart = True
                self.app.running = False
            confirm(self.app, "Restart now?", st.message + "\n\nA recording in progress is stopped and saved first.",
                    "Restart", restart, danger=False)

    def _team_leave(self):
        from ...core import team
        confirm(self.app, "Leave team access?", "The team plugin is removed from this unit, and joining again "
                "needs a new approval.", "Leave", lambda: self._team_run("Leaving team access", team.leave))

    # --- updates (core.updates: the same as the desktop app's Help > Check for updates) ---
    def _check_updates(self):
        self.ctx.run_job("Checking for updates", updates.check, self._update_checked)

    def _update_checked(self, st: updates.UpdateStatus):
        lines = [st.message]
        if st.commits:
            lines += ["", "What's new:"] + [f"- {c}" for c in st.commits[:15]]
            if len(st.commits) > 15:
                lines.append(f"  ... and {len(st.commits) - 15} more")
        if st.dirty:
            lines += ["", "Changed on this device (left alone): " + ", ".join(st.dirty[:6])]
        keys = [SoftKey("Install", self._install)] if st.available and not st.ahead else []
        self.app.push(InfoDialog(self.app, "Updates", lines, keys=keys))

    def _install(self):
        self.app.pop()                          # the Updates dialog
        confirm(self.app, "Install the update?",
                "CANopener downloads the new version and then asks to restart. Reading the bus carries on "
                "while it downloads.", "Install", self._run_install, danger=False)

    def _run_install(self):
        self.ctx.run_job("Installing the update", updates.apply, self._installed)

    def _installed(self, result):
        ok, msg = result
        if not ok:
            self.app.push(InfoDialog(self.app, "Update failed", msg.splitlines()))
            return

        def restart():
            self.app.restart = True
            self.app.running = False
        confirm(self.app, "Restart now?", msg + "\n\nA recording in progress is stopped and saved first.",
                "Restart", restart, danger=False)

    def _to_desktop(self):
        from ... import frontends
        ok, why = frontends.available(frontends.DESKTOP)
        if not ok:
            self.ctx.toast(why)
            return

        def go():
            self.ctx.settings.set("ui", frontends.DESKTOP)
            self.app.switch_to = frontends.DESKTOP
            self.app.running = False
        confirm(self.app, "Switch to the desktop app?",
                "CANopener closes and reopens as the desktop window, and opens that way from now on. "
                "Settings > Handheld (Pi) screen there switches back. A recording in progress is stopped and saved.",
                "Switch", go, danger=False)

    def _power(self, what, argv):
        def go():
            if self.ctx.unsaved:
                self.app.show_saving()
            self.ctx.shutdown()
            try:
                subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError as e:
                self.ctx.toast(f"{what} failed: {e}")
        confirm(self.app, f"{what}?", "A recording in progress is stopped and saved, and the bus disconnected.",
                what, go)

    def on_action(self, action, n=1):
        return self.rows.on_action(action, n)

    def draw(self, ui, rect):
        self.rows.draw(ui, rect)


class TonesScreen(Screen):
    """System > Sound > Tones for events: which tone (or none) each event plays. Changing one
    plays it, so you hear what you picked."""

    title = "Tones"

    def __init__(self, app):
        super().__init__(app)
        self.rows = RowList(self._rows)

    def _tones(self) -> dict:
        return dict(self.ctx.settings.get("sound.tones") or {})

    def _current(self, event: str) -> str:
        return self._tones().get(event, sound.DEFAULT_TONES[event])

    def _set(self, event: str, tone: str):
        tones = self._tones()
        if tone == sound.DEFAULT_TONES[event]:
            tones.pop(event, None)
        else:
            tones[event] = tone
        self.ctx.settings.set("sound.tones", tones)
        self.ctx.play_tone(tone)

    def _rows(self):
        rows = [Row("Each event's sound", kind="header")]
        for event, label, _ in sound.EVENTS:
            hint = "only with Chirp on taps and buttons on" if event == "touch" else ""
            rows.append(Row(label, lambda e=event: label_of(TONE_OPTIONS, self._current(e)),
                            select=lambda e=event, lb=label: choose(self.app, lb, TONE_OPTIONS, self._current(e),
                                                                    lambda v, e=e: self._set(e, v)),
                            adjust=lambda d, e=event: self._set(e, cycle(TONE_OPTIONS, self._current(e), d)),
                            hint=hint))
        rows.append(Row("Back to the standard sounds", kind="action", select=self._reset))
        return rows

    def _reset(self):
        self.ctx.settings.set("sound.tones", {})
        self.ctx.toast("Standard sounds back")

    def softkeys(self):
        return [SoftKey("Play", self._play_focused), SoftKey("Standard", self._reset)]

    def _play_focused(self):
        row = self.rows.focused()
        event = next((e for e, label, _ in sound.EVENTS if row is not None and row.label == label), None)
        if event:
            self.ctx.play_tone(self._current(event))

    def on_action(self, action, n=1):
        return self.rows.on_action(action, n)

    def draw(self, ui, rect):
        self.rows.draw(ui, rect)
