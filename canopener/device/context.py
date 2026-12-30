"""Everything the handheld's screens share, with no Pygame in it: settings, the CAN connection,
the live-data models, the meters, the capture (data log), background jobs and status messages.

Screens call methods here and read attributes each frame; nothing here draws. Slow work (scans,
connecting, saving a capture) runs on a worker thread and its result comes back through
``tick()``, which the app calls once per frame on the UI thread, the same polling model as the
desktop GUI (docs/ARCHITECTURE.md, "Threading model"). Tests drive this class directly.
"""

import dataclasses
import json
import os
import queue
import threading
import time
import traceback
from collections import deque

from .. import __version__, canopen
from ..can import pythoncan
from ..core import (
    autoconnect,
    config,
    identity,
    interfaces,
    link,
    machine_profiles,
    meters,
    observed,
    pack_voltage,
    profile_match,
    profiles,
    roster,
    scan,
    sound,
    units,
    upload,
    wifi,
)
from ..core import battery as batt
from ..core import bluetooth as bt
from ..core import capture as cap
from ..core.calibration import Calibration
from ..core.capture import Capture
from ..core.connection import (
    CANOPEN_SIM,
    ELM,
    ELM_SIM,
    OBD_SIM,
    PROFILE_SIM,
    SIMULATOR,
    SOCKETCAN,
    open_connection,
)
from ..core.fieldwatch import FieldWatch
from ..core.hardware import Hardware
from ..core.live import LiveData, ObdLiveData
from ..core.measure import MeasurementHub, MeasurementLiveData
from ..core.settings import Settings
from ..core.sync import PpsReader, PulseClock
from ..j1939.signals import id_signals

SOURCES = [(SOCKETCAN, "CAN adapter"), (ELM, "Bluetooth OBD"), (SIMULATOR, "Simulator (J1939 machine)"),
           (OBD_SIM, "Simulator (OBD-II car)"), (ELM_SIM, "Simulator (Bluetooth OBD car)"),
           (CANOPEN_SIM, "Simulator (CANopen truck)"), (PROFILE_SIM, "Simulate the profile")]
SIMULATORS = (SIMULATOR, OBD_SIM, ELM_SIM, CANOPEN_SIM, PROFILE_SIM)    # listed only with System > Simulators
BLUETOOTH_WARNING = ("Slower than a wired CAN adapter: live data updates a few times a second, and bus "
                     "monitoring and Transmit aren't available.")
PINS = ["1234", "0000", "6789", "1111"]     # what adapters ask for, most common first
BITRATES = [0] + interfaces.BITRATES        # 0 = auto (signal finder)
SAMPLE_EVERY = 0.2                          # live models: 5 samples a second, like the desktop
TRAFFIC_CHECK_SECS = 5.0    # how long into a connection the one-off "little traffic" check waits
LINK_CHECK_SECS = 1.0
TOAST_SECS = 3.5
MESSAGES_KEPT = 200     # toasts and job results kept for System > Messages (a toast clears in seconds)
AUTO_GIVE_UP = 15.0         # Auto-Connect listens this long (and a round of every bitrate) before saying why not
IDENTIFY_SECS = 2.0         # how long into a connection before saying what kind of machine it is
IDENTIFY_UNTIL = 8.0        # ... and how long to keep looking when nothing recognisable is heard
VERDICT_NO_ANSWER = "no_answer"     # ctx.verdict: asked the vehicle (OBD-II) and nothing answered


def bitrate_label(b: int) -> str:
    if not b:
        return "Auto (find signal)"
    return f"{b / 1e6:g}M" if b >= 1000000 else f"{b // 1000}k"


def source_label(kind: str) -> str:
    return dict(SOURCES).get(kind, kind)


BUSIER_LISTEN = 1.5         # seconds each port is listened to when picking the busier one


def busier(main_frames: int, other_frames: int) -> bool:
    """Should the other port be the main bus? Only when it's clearly busier (a near tie keeps the
    port that was chosen)."""
    return other_frames >= 3 and other_frames > main_frames * 1.2


def measure_port(iface: str, bitrate: int, secs: float = BUSIER_LISTEN) -> tuple[int, int, str]:
    """(frames heard, bitrate, why nothing) on one port, listen-only: never a frame sent, so
    listening at a wrong bitrate can't disturb the machine. Auto (0) finds the bitrate first."""
    from ..can.backends import SocketCanBackend
    why = ""
    if not bitrate:
        bitrate, log = interfaces.detect_bitrate(iface)
        if not bitrate:
            return 0, 0, (log[-1] if log else "no traffic")
    ok, msg = interfaces.bring_up(iface, bitrate, True)
    if not ok:
        return 0, bitrate, msg.split("\n")[0]
    b = SocketCanBackend(iface)
    try:
        b.open()
        good, _errors = interfaces.count_traffic(b, secs)
    except OSError as e:
        return 0, bitrate, str(e)
    finally:
        b.close()
    return good, bitrate, why


class DeviceContext:
    def __init__(self, settings: Settings | None = None, *, start_meters: bool = True):
        self.settings = settings or Settings()
        config.set_data_dir(self.settings.get("data_dir") or None)
        units.set_custom(self.settings.get("units.custom") or {})
        self.connection = None
        self.session = None
        self.j1939_live = LiveData()
        self.second_live = LiveData()       # the watched second bus's values (listen-only), shown beside
        self.pack = pack_voltage.PackWatch()        # an electric truck's battery: too low while it's being read
        self._pack_session, self._pack_t = None, 0.0
        self.pack_on_screen = False         # Live is showing the low value itself: no notice over it
        self.fieldwatch = FieldWatch()      # every field on the bus, live (the builder and the bus explorer)
        self.share_failed: set = set()      # profiles (ids) whose last share failed: offered again
        self.profile_matches: list = []     # known profiles this bus looks like (core.profile_match)
        self._matches_checked = False
        self.suggestion = None              # what Auto-Connect found to offer (core.autoconnect), shown by the app
        self._auto_pending = False          # Auto-Connect asked: offer what fits once connected
        self.auto = None                    # the Auto scan running now (core.auto.AutoScan), or None
        self.auto_lines: list[str] = []     # its steps so far, as they happened (a screen shows this list live)
        self.auto_step = None               # the latest core.auto.Step
        self.auto_result = None             # the last finished scan's core.auto.Machine
        self.auto_report = ""               # where its report was saved
        self._auto_wanted = False           # run Auto once the protocol is known (the Auto button was used)
        self._auto_suggest = False
        self.roster: roster.Roster | None = None    # the missing-module check, about once a second
        self.module_alerts = roster.Alerts()
        self._roster_t = 0.0
        self.obd_live = ObdLiveData()
        self.meter_live = MeasurementLiveData()
        self.calibration = Calibration(self.settings)  # per-channel zero + gain (System > Meters > Calibration)
        self.hub = MeasurementHub(calibration=self.calibration)
        self.hardware = Hardware(self.settings)     # installed options: what this unit has fitted
        self.pulse_clock = PulseClock()
        self.pps: PpsReader | None = None
        self.result = None                  # last J1939 ScanResult
        self.tunnel = None                  # core.tunnel.Tunnel while the SSH tunnel is (or was) open
        self.remote = None                  # core.remote.RemoteLink while remote help is (or was) on
        self.remote_app = None              # the app (for a screenshot) and how to ask a question on it:
        self.remote_show_ask = None         # show(text, on_yes); both set by the front-end
        self._ui_calls: queue.Queue = queue.Queue()
        self.obd_thin: list = []            # modules that list no live data at all (core.obd.THIN_NOTE)
        self.obd_codes: dict | None = None  # last OBD-II read: module -> {stored/pending/permanent: [codes]}
        self.obd_client = None
        self.obd_streamer = None
        self.sdo_streamer = None            # CANopen values that are only given when asked (core.sdo_stream)
        self.car = None                     # core.carscan.CarScan: the Car tile's last (or running) scan
        self.car_report = None              # its CarReport once done
        self.car_steps: list = []           # its steps as they happen
        self.capture = Capture(plan=list(self.settings.get("log.plan") or []))
        self.dpf_history: list[str] = []      # DPF requests and what the engine did (core.dpf)
        self.last_saved: str | None = None
        self.uploads = upload.UploadQueue(self.settings)     # started by the app (start_uploads)
        self.busy: str | None = None        # what a running job is doing, for a spinner
        self.toasts: deque = deque(maxlen=4)
        self.messages: deque = deque(maxlen=MESSAGES_KEPT)     # (time, text): what it said, to read again
        self.finder = None
        self.finder_log: deque = deque(maxlen=8)
        self.adapter = link.Status(link.OFF, "Adapter")
        self.bus = link.Status(link.OFF, "Bus: not connected")
        self.second = None                  # a second bus watched listen-only (a Connection), or None
        self.serial = None                  # serial lines a mode is listening to (a serialline Sniffer, e.g. the
        #                                     Zapi console's taps): the data log records them too
        self.second_port = None             # its hardware.CanPort
        self.second_bitrate = 0
        self.bus2 = link.Status(link.OFF, "Bus: not connected")
        self.traffic_hint = ""              # what to try when this bus has little traffic
        self._rate, self._rate2 = link.RateMeter(), link.RateMeter()
        self._traffic_checked = False
        self.focus_code = None              # a fault code (core.code_live.Code) whose values Live Data shows
        self.focus_pids: list[int] = []     # the OBD-II equivalent
        self.obd_offered: list | None = None    # (module, PID) of every live value the car offers (None: not asked yet)
        self.obd_none_listed = False            # the car listed no live values: Live offers Try anyway
        self.live_picks_first = False       # Live shows only the picked values: ask for those most often
        self.live_open: set | None = None   # the car's values in Live's open sections, when some are folded
        self.meter_screen_open = False      # the Meter screen is showing (the battery voltage reads fast)
        self.python_can_found: list[str] = []
        self.bt_state: bt.ControllerState | None = None     # Bluetooth OBD adapters (core.bluetooth)
        self.bt_paired: list[bt.Device] = []
        self.bt_found: list[bt.Device] = []
        self.wifi: wifi.State | None = None     # System > Wi-Fi (core.wifi); None: not looked at yet
        self.wifi_link = wifi.Wifi()
        self.wifi_looking = False               # a look around is running (not a job: nothing waits for it)
        self._wifi_turn = 0                     # goes up with every change: an older look is thrown away
        self.bt_scanned = False
        self.speaker = None                 # (tone, volume 0-1) -> bool: the UI's own player (Pygame's mixer)
        self._jobs: queue.Queue = queue.Queue()
        self._last_sample = 0.0
        self._car_remembered_t = 0.0                    # when what the car taught was last kept (core.car_memory)
        self.held = False                   # Hold: live values frozen on the screen (the bus and log go on)
        self.triggers = None                # timestamps the bus sets while recording (core.capture_triggers)
        self.battery_monitor = batt.BatteryMonitor()    # the pack, when the button ADC reads it
        self._link_checked = 0.0
        self._bus_level = link.OFF
        self._bus_was_ok = False
        # Auto-Connect, said plainly on the Connect page (the screens read these)
        self.verdict: tuple[str, str] | None = None     # why it stopped without connecting: (link.NO_ADAPTER /
        #                                                 SILENT / ERRORS_ONLY / PATCHY / VERDICT_NO_ANSWER, text)
        self.finder_tried: dict[int, str] = {}          # bitrate -> "nothing" / "errors" / "some" (the ladder)
        self.finder_now: int | None = None              # the bitrate it's listening at now
        self.finder_started, self.finder_endless = 0.0, False
        self.identity = autoconnect.Identity(None, "")  # what kind of machine the bus says this is
        self._identify_done = False
        self._auto_read_done = False                    # the codes are read once per connection, by themselves
        self._codes_again = False       # Auto found modules after the codes were read: read them once more
        self.codes_read_at = 0.0                        # when the last code read finished
        self.bitrate = 0                                # what the connection runs at (0: not known / not CAN)
        self._connect_bitrate = 0
        self.busy_since = 0.0                           # the running job: when it started, how long it
        self.busy_expect = 0.0                          # usually takes (0: can't say), and its step now
        self.progress = ""
        self.bus_listener = None        # core.obd_stream.BusListener while the builder hears a car through an adapter
        self._stream_wanted = False                     # OBD-II: stream while the Live page is open
        self.apply_profile(self.settings.get("profile"))
        if start_meters:
            self.apply_meters()

    # ------------------------------------------------------------------
    # settings-derived state
    # ------------------------------------------------------------------
    @property
    def units(self) -> str:
        return self.settings.get("units")

    @property
    def protocol(self) -> str:
        return profiles.protocol()

    @property
    def live(self) -> bool:
        return self.session is not None and not self.session.offline

    @property
    def can_transmit(self) -> bool:
        return self.live and not self.session.listen_only

    @property
    def can_model(self) -> LiveData:
        return self.obd_live if self.protocol == profiles.OBD2 else self.j1939_live

    def apply_profile(self, pid: str | None):
        p = profiles.find(pid) if pid else None
        profiles.apply(p)
        self.settings.set("profile", p.id if p else "")
        self.j1939_live.clear()
        self.second_live.clear()
        self._hear_between()

    def profile_name(self) -> str:
        p = profiles.active()
        return p.name if p else "No profile"

    # --- installed options -> the Pi's boot settings (core.bootconfig) ---
    def boot_plan(self):
        from ..core import bootconfig
        return bootconfig.plan(self.hardware)

    def apply_boot(self, plan, then=None) -> bool:
        """Write the boot settings for ``plan`` and load what can be loaded now (a job: it runs the
        root helper). ``then(result)`` on the UI thread."""
        from ..core import bootconfig
        settings = self.settings

        def done(result):
            self.hardware._cache.clear()
            self.apply_meters()
            if then:
                then(result)
        return self.run_job("Changing boot settings", lambda: bootconfig.apply(plan, settings), done)

    def boot_restart_needed(self) -> bool:
        from ..core import bootconfig
        return bootconfig.restart_needed(self.settings)

    def apply_meters(self):
        """(Re)start the measurement sources: installed options plus those switched on in settings."""
        for src in self.hub.sources():
            self.hub.remove_source(src.id)
        self._stop_pps()
        if self.hardware.available("sync"):
            self.pps = PpsReader(self.pulse_clock)
            self.pps.start()
        for src in meters.sources_from_settings(self.settings, self.hardware, self.pulse_clock):
            self.hub.add_source(src)
        self.hub.set_off(self.settings.get("meters.off") or [])
        self.meter_live.clear()

    def set_meter_channel(self, channel_id: str, on: bool):
        """Switch one meter input on or off: an input that's off isn't shown, charted or recorded."""
        off = [c for c in (self.settings.get("meters.off") or []) if c != channel_id]
        if not on:
            off.append(channel_id)
        self.settings.set("meters.off", off)
        self.hub.set_off(off)
        if not on:
            self.meter_live.drop([channel_id])

    # --- the unit's own CAN ports (a two-channel HAT, or stacks A / B) ---
    def can_ports(self):
        return self.hardware.can_ports()

    def can_port_on(self, port_id: str) -> bool:
        return port_id not in (self.settings.get("can.ports_off") or [])

    def set_can_port(self, port_id: str, on: bool):
        """A port that's off is left out of the interface list. If it was the one in use, the
        connection setting moves to a port that's still on."""
        off = [p for p in (self.settings.get("can.ports_off") or []) if p != port_id]
        if not on:
            off.append(port_id)
        self.settings.set("can.ports_off", off)
        ports = self.can_ports()
        hidden = {p.iface for p in ports if p.id in off and p.iface}
        if self.settings.get("can.iface") in hidden:
            other = next((p.iface for p in ports if p.id not in off and p.iface), None)
            if other:
                self.settings.set("can.iface", other)

    def second_rate(self) -> float:
        return self._rate2.rate or 0.0

    def second_speaks(self) -> str:
        """What's been heard on the second bus, in words."""
        s2 = self.second.session
        heard = [n for n, yes in (("J1939", s2.has_j1939), ("CANopen", s2.has_canopen)) if yes]
        return " and ".join(heard) + " heard" if heard else "nothing recognised yet"

    def other_port(self, iface: str | None = None):
        """The on-board port that isn't the one in use (and isn't switched off), or None."""
        iface = iface or self.settings.get("can.iface")
        ports = self.can_ports()
        if not any(p.iface == iface for p in ports):
            return None
        return next((p for p in ports if p.iface and p.iface != iface and self.can_port_on(p.id)), None)

    def second_to_watch(self, iface: str | None = None):
        """The port to watch as a second bus on the next connect (``can.second`` = "watch"), or None."""
        return self.other_port(iface) if self.settings.get("can.second") == "watch" else None

    def port_label(self, iface: str | None = None) -> str:
        iface = iface or self.settings.get("can.iface")
        return next((p.label for p in self.can_ports() if p.iface == iface), "CAN")

    def swap_ports(self):
        """Make the other port the main bus (and this one the second): the two swap bitrates too."""
        other = self.other_port()
        if other is None:
            self.toast("No other CAN port to switch to")
            return
        s = self.settings
        was_connected = self.connection is not None
        if was_connected:
            self.disconnect()
        main_br, second_br = int(s.get("can.bitrate") or 0), int(s.get("can.second.bitrate") or 0)
        s.set("can.iface", other.iface)
        s.set("can.bitrate", second_br)
        s.set("can.second.bitrate", main_br)
        s.set("can.main_auto", False)       # chosen by hand: Connect doesn't pick the busier one any more
        self.toast(f"{other.label} is now the main bus (set by hand)")
        if was_connected:
            self.connect()

    def _find_busier(self, name: str, other):
        """Listen to both ports (listen-only, each at its bitrate, or Auto finds it) and make the
        busier one the main bus, then connect. The ports keep their own bitrate settings."""
        s = self.settings
        br_main, br_other = int(s.get("can.bitrate") or 0), int(s.get("can.second.bitrate") or 0)
        here = self.port_label(name)

        def work():
            return measure_port(name, br_main), measure_port(other.iface, br_other)

        def done(found):
            (got_a, rate_a, why_a), (got_b, rate_b, why_b) = found
            swap = busier(got_a, got_b)
            fps = lambda n: f"{n / BUSIER_LISTEN:.0f}"  # noqa: E731
            if swap:
                s.set("can.iface", other.iface)
                s.set("can.bitrate", br_other)
                s.set("can.second.bitrate", br_main)
                self.toast(f"{other.label} is the busier bus ({fps(got_b)} frames a second, {here} {fps(got_a)}): "
                           f"it's the main bus. CAN > Connect > Main bus sets it by hand")
            elif got_a or got_b:
                self.toast(f"{here} is the busier bus ({fps(got_a)} frames a second, {other.label} {fps(got_b)})")
            else:
                self.toast(f"No traffic on either port ({why_a or why_b or 'nothing heard'}). Key on?")
            self.connect(SOCKETCAN, _found=(rate_b, rate_a) if swap else (rate_a, rate_b))
        self.run_job(f"Listening to {here} and {other.label} for the busier bus", work, done)

    def can_iface_choices(self, names: list[str]) -> list[tuple[str, str]]:
        """(label, interface) for the interface list: on-board ports by their connector name,
        ports switched off left out."""
        ports = self.can_ports()
        off = set(self.settings.get("can.ports_off") or [])
        hidden = {p.iface for p in ports if p.id in off and p.iface}
        label = {p.iface: f"{p.label} ({p.iface})" for p in ports if p.iface}
        return [(label.get(n, n), n) for n in dict.fromkeys(names) if n and n not in hidden]

    def iio_ratio_changed(self):
        """The Pi ADC's divider setting changed: its old calibration no longer fits."""
        if self.calibration.reset_source("iio"):
            self.toast("ADC divider changed: calibrate its channels again (System > Meters > Calibration)")
        self.apply_meters()

    def _stop_pps(self):
        if self.pps is not None:
            self.pps.stop()
            self.pps = None

    def toast(self, text: str):
        self.toasts.append((text, time.time() + TOAST_SECS))
        self.note(text)

    def note(self, text: str):
        """Keep a line in the message history (System > Messages, or a tap on a toast) without a toast.
        The same text again within 2 s is one line."""
        now = time.time()
        if self.messages and self.messages[-1][1] == text and now - self.messages[-1][0] < 2.0:
            return
        self.messages.append((now, text))

    def current_toast(self) -> str | None:
        now = time.time()
        while self.toasts and self.toasts[0][1] < now:
            self.toasts.popleft()
        return self.toasts[-1][0] if self.toasts else None

    # ------------------------------------------------------------------
    # background jobs
    # ------------------------------------------------------------------
    def run_job(self, label: str, fn, done=None, expect: float = 0.0) -> bool:
        """Run ``fn()`` on a worker thread; ``done(result)`` runs on the UI thread in ``tick``.
        One job at a time (the screens show ``busy`` and refuse a second). ``expect``: about how
        many seconds it takes, for a progress bar (0: a spinner only)."""
        if self.busy:
            self.toast(f"Busy: {self.busy}")
            return False
        self.busy = label
        self.busy_since, self.busy_expect, self.progress = time.time(), expect, ""
        self.note(f"{label}...")

        def work():
            try:
                self._jobs.put(("ok", done, fn()))
            except Exception as e:      # shown to the user; the app keeps going
                traceback.print_exc()
                self._jobs.put(("error", None, f"{label} failed: {e}"))

        threading.Thread(target=work, name="device-job", daemon=True).start()
        return True

    # ------------------------------------------------------------------
    # remote help (core.remote, device.remote_actions)
    # ------------------------------------------------------------------
    def post(self, fn):
        """Run ``fn()`` on the UI thread at the next tick (for worker threads)."""
        self._ui_calls.put(fn)

    def remote_start(self, minutes: float = 30.0) -> str:
        """Open a remote-help session. Returns '' or why it can't."""
        from ..core import remote, upload
        from . import remote_actions
        if self.remote is not None and self.remote.running:
            return ""
        if not upload.HttpUploader().configured(self.settings):
            return "No upload server is set up on this unit (it carries remote help too)."
        remote_actions.register_all()
        show = self.remote_show_ask
        ask = remote_actions.Asker(self.post, show) if show else None
        machine = self.capture.machine_summary() if self.capture.machine else ""
        self.remote = remote.RemoteLink(self.settings, label=machine or self.describe_connection(), minutes=minutes,
                                        confirm=ask, info=lambda: {"front_end": "device",
                                                                   "connection": self.describe_connection()},
                                        context={"ctx": self, "app": self.remote_app})
        self.remote.start()
        return ""

    def remote_stop(self):
        if self.remote is not None:
            self.remote.stop()
        self.tunnel_stop()

    def tunnel_start(self) -> str:
        """Open the SSH tunnel for hands-on help (``core.tunnel``). '' or why it can't."""
        from ..core import tunnel
        if not upload.HttpUploader().configured(self.settings):
            return "No upload server is set up on this unit (the tunnel goes to it)."
        if self.tunnel is None or not (self.tunnel.running or self.tunnel.state == "connecting"):
            self.tunnel = tunnel.Tunnel(self.settings)
            self.tunnel.start()
        return ""

    def tunnel_stop(self):
        if self.tunnel is not None:
            self.tunnel.stop()

    def _drain_jobs(self):
        while True:
            try:
                fn = self._ui_calls.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:           # a remote question must not take the instrument down
                traceback.print_exc()
        while True:
            try:
                kind, done, payload = self._jobs.get_nowait()
            except queue.Empty:
                return
            if kind == "ok" and self.busy:
                self.note(f"{self.busy}: done ({time.time() - self.busy_since:.1f} s)")
            if kind in ("ok", "error"):
                self.busy = None
                self.progress = ""
            if kind == "error":
                self.toast(payload)
                self.cue("error")
            elif kind == "finder":
                self._finder_event(payload)
            elif done is not None:
                done(payload)

    def wait_idle(self, timeout: float = 10.0) -> bool:
        """For tests: tick until the running job finishes."""
        end = time.time() + timeout
        while time.time() < end:
            self.tick()
            if not self.busy:
                return True
            time.sleep(0.02)
        return False

    # ------------------------------------------------------------------
    # connection
    # ------------------------------------------------------------------
    def connect(self, kind: str | None = None, _found: tuple | None = None):
        """Connect with the settings. With two on-board ports in use and the main bus on Auto
        (``can.main_auto``), both are listened to first and the busier one becomes the main bus
        (``_find_busier``, which comes back here with the bitrates it found)."""
        if self.busy:
            return
        self.verdict = None
        kind = kind or self.settings.get("can.source")
        name = self.settings.get("can.iface") or "can0"
        bitrate = int(self.settings.get("can.bitrate") or 0)
        listen_only = bool(self.settings.get("can.listen_only"))
        python_can = kind == SOCKETCAN and pythoncan.is_spec(name)
        if python_can and not bitrate:
            self.toast("Pick a bitrate for a python-can adapter (Auto works with can0-style interfaces)")
            return
        if kind == SOCKETCAN and _found is None and not python_can and self.settings.get("can.main_auto") \
                and not name.startswith("vcan"):
            other = self.other_port(name)
            if other is not None and other.iface:
                self._find_busier(name, other)
                return
        if _found is not None and not bitrate:
            bitrate = _found[0]                 # what the listening found (the setting stays Auto)
        if kind == SOCKETCAN and not bitrate and not name.startswith("vcan"):
            # Auto: always listen first (the finder is listen-only). An interface already up may be
            # at another machine's bitrate, and connecting to it in normal mode makes bus errors.
            self.start_finder(connect_after=True)
            return
        elm_j1939 = (self.settings.get("elm.protocol") or "0").upper() == "A"
        elm_addr = self.settings.get("elm.adapter") if kind == ELM else (
            "sim:j1939" if elm_j1939 else f"sim:{self.settings.get('elm.sim_vehicle') or '11'}")
        if kind == ELM and not elm_addr:
            self.toast("Pick a Bluetooth OBD adapter first: Bluetooth adapters, on this page")
            return
        self.disconnect(quiet=False)               # (connecting again: it's set up below)
        if (kind == OBD_SIM or (kind in (ELM, ELM_SIM) and not elm_j1939)) and self.protocol != profiles.OBD2:
            self.apply_profile("obd2")
        elif kind in (ELM, ELM_SIM) and elm_j1939 and not profiles.speaks_j1939():
            self.apply_profile("generic")
        elif (kind == SIMULATOR and not profiles.speaks_j1939()) or \
                (kind == PROFILE_SIM and self.protocol == profiles.OBD2):
            self.apply_profile("generic")
        elif kind == CANOPEN_SIM and not profiles.speaks_canopen():
            self.apply_profile("sim-canopen")

        self._connect_bitrate = bitrate if kind == SOCKETCAN else 0
        watch = self.second_to_watch(name) if kind == SOCKETCAN else None
        br2 = int(self.settings.get("can.second.bitrate") or 0) or (_found[1] if _found else 0)

        def open_second(conn):
            """The other port, listen-only at its own bitrate. A failure here never costs the main bus."""
            try:
                rate = br2
                if not rate:
                    rate, log = interfaces.detect_bitrate(watch.iface)
                    if not rate:
                        raise OSError("no traffic at any bitrate" + (f" ({log[-1]})" if log else ""))
                else:
                    ok, msg = interfaces.bring_up(watch.iface, rate, True)
                    if not ok:
                        raise OSError(msg)
                conn.second = (open_connection(SOCKETCAN, watch.iface, listen_only=True, bitrate=rate), watch, rate)
            except Exception as e:          # noqa: BLE001 - reported, and the main connection carries on
                conn.second_error = f"{watch.label} not watched: {e}"
            return conn

        def work():
            conn = work_main()
            return open_second(conn) if watch is not None else conn

        def work_main():
            if kind in (ELM, ELM_SIM):
                return open_connection(kind, elm_addr, elm_protocol=self.settings.get("elm.protocol") or "0",
                                       listen_only=listen_only,
                                       elm_bus=(self.settings.get("elm.bus") or "") if kind == ELM else "")
            if kind == SOCKETCAN and bitrate and not name.startswith("vcan") and not python_can:
                info = next((i for i in interfaces.list_interfaces() if i.name == name), None)
                if info is None:
                    raise OSError(interfaces.no_adapter_hint().split("\n")[0])
                fd = int(self.settings.get("can.data_bitrate") or 0)         # CAN FD, only when picked
                if interfaces.needs_setup(info, bitrate, listen_only, fd):   # down, or left set differently
                    ok, msg = interfaces.bring_up(name, bitrate, listen_only, data_bitrate=fd)
                    if not ok:
                        raise OSError(f"couldn't bring {name} up: {msg}")
            return open_connection(kind, name, listen_only=listen_only, profile=profiles.active(), bitrate=bitrate)

        self.run_job(f"Connecting to {self.bt_label()}" if kind == ELM else "Connecting", work, self._connected,
                     expect=6.0 if kind == ELM else 2.0)

    def _connected(self, conn):
        self.connection = conn
        self.session = conn.session
        self.result = None
        self.obd_codes = None
        self.car, self.car_report, self.car_steps = None, None, []
        self.obd_live.use_obdb(None)
        self.obd_live.use_bus(None)
        self.obd_live.titles = {}
        self.obd_live.place = getattr(conn.session.backend, "module_label", None)
        self.j1939_live.clear()
        self.obd_live.clear()
        self.obd_offered, self.focus_pids, self.live_picks_first = None, [], False
        self.obd_none_listed = False
        self._bus_level, self._bus_was_ok = link.OFF, False
        self._traffic_checked, self.traffic_hint = False, ""
        self.fieldwatch.clear()
        conn.session.add_listener(self.fieldwatch.feed)
        if self.recording and self.capture.attach(conn.session, self.capture_meta()):
            self.toast("The log takes in this bus from now on: it was started before connecting")
        self.profile_matches, self._matches_checked = [], False
        self._auto_suggest, self._auto_pending = self._auto_pending, False
        self._auto_wanted = self._auto_suggest
        self.auto_lines, self.auto_step, self.auto_result, self.auto_report = [], None, None, ""
        self.roster, self.module_alerts = None, roster.Alerts()
        self.bitrate, self.verdict = self._connect_bitrate, None
        self._auto_read_done, self.codes_read_at, self._stream_wanted = False, 0.0, False
        # a Bluetooth adapter or the car simulator is a car by definition; a CAN adapter waits for the traffic
        car = conn.kind in (ELM, ELM_SIM, OBD_SIM) and self.protocol == profiles.OBD2
        self.identity = autoconnect.Identity(profiles.OBD2, "OBD-II vehicle") if car else autoconnect.Identity(None, "")
        self._identify_done = car
        got = getattr(conn, "second", None)
        if got is not None:
            self.second, self.second_port, self.second_bitrate = got
            self._label_ports()
        elif getattr(conn, "second_error", ""):
            self.toast(conn.second_error)
        self._setup_protocol()
        if conn.kind in (ELM, ELM_SIM):             # the battery voltage at the OBD port, as a meter channel
            self.hub.add_source(meters.ObdVoltageSource(conn.session.backend))

    def _setup_protocol(self):
        """The OBD-II client and streamer exist exactly when the profile in use speaks OBD-II."""
        if self.protocol == profiles.OBD2 and self.obd_client is None and self.session is not None:
            from ..core.obd import ObdClient
            from ..core.obd_stream import ObdStreamer
            self.obd_client = ObdClient(self.session)
            self.obd_streamer = ObdStreamer(self.obd_client)
        elif self.protocol != profiles.OBD2 and self.obd_client is not None:
            if self.obd_streamer is not None:
                self.obd_streamer.stop()
            self.obd_client.close()
            self.obd_client = self.obd_streamer = None

    def _switch_protocol(self, pid: str, identity):
        """Mid-connection: use the profile ``pid`` (what the bus turned out to be) and start over on
        what depends on it (codes read, live values)."""
        self.apply_profile(pid)
        self._setup_protocol()
        self.identity = identity
        self.result, self.obd_codes, self._auto_read_done = None, None, False
        self.j1939_live.clear()
        self.obd_live.clear()
        self.obd_offered, self.obd_none_listed = None, False

    def disconnect(self, quiet: bool = True):
        """Close the connection. ``quiet``: also take a real CAN interface down (where that needs
        no password), so the unit can't disturb the next machine it's plugged into."""
        iface = str(getattr(self.connection.session.backend, "channel", "") or "") \
            if self.connection is not None and self.connection.kind == SOCKETCAN else ""
        if self.capture.state == cap.RECORDING and self.connection is not None:
            self.stop_log()                 # the log can't keep a bus that's gone
        if self.obd_streamer is not None:
            self.car_remember()
            self.obd_streamer.stop()
            self.obd_streamer = None
        if self.obd_client is not None:
            self.obd_client.close()
            self.obd_client = None
        self.hub.remove_source(meters.ObdVoltageSource.id)
        if self.second is not None:
            self.second.close()
        self.second, self.second_port = None, None
        self.second_live.clear()
        self.j1939_live.port = ""
        self.bus2 = link.Status(link.OFF, "Bus: not connected")
        self.traffic_hint = ""
        self.hear_bus(False)
        self._stop_asking()
        if self.connection is not None:
            self.connection.session.remove_listener(self.fieldwatch.feed)
            self.connection.close()
            self.toast("Disconnected")
        if self.auto is not None:
            self.auto.stop()                # it notices within one question; what it found is kept
        self.connection = None
        self.session = None
        self.identity, self._identify_done, self.bitrate = autoconnect.Identity(None, ""), False, 0
        self._stream_wanted, self.suggestion = False, None      # an offer was for that machine only
        if quiet and iface and not iface.startswith("vcan") and not pythoncan.is_spec(iface):
            threading.Thread(target=interfaces.go_quiet, args=(iface,), name="can-quiet", daemon=True).start()

    def sources(self) -> list[tuple[str, str]]:
        """(kind, label) choices for Source: the simulators only when they're switched on."""
        show = self.settings.get("show_simulators")
        return [(k, lb) for k, lb in SOURCES if show or k not in SIMULATORS]

    def set_show_simulators(self, on: bool):
        self.settings.set("show_simulators", on)
        if not on and self.settings.get("can.source") in SIMULATORS:
            self.settings.set("can.source", SOCKETCAN)     # (an open connection stays as it is)

    def find_python_can(self):
        """Look for adapters python-can can open; they join the Interface choices."""
        if not pythoncan.available():
            self.toast(pythoncan.INSTALL_HINT)
            return

        def done(found):
            self.python_can_found = found
            self.toast(("Found " + ", ".join(found)) if found else "python-can found no adapters")
        self.run_job("Looking for adapters", pythoncan.detect, done)

    # --- Bluetooth OBD adapters ---
    def bt_label(self, address: str | None = None) -> str:
        addr = (address if address is not None else self.settings.get("elm.adapter")) or ""
        paired = next((d.name for d in self.bt_paired if d.address == addr.upper()), "")
        return bt.label(self.settings, addr, paired) if addr else "none picked"

    def bt_choices(self) -> list[tuple[str, str]]:
        """(address, label) for the Adapter picker."""
        return bt.adapter_choices(self.settings, self.bt_paired)

    def bt_refresh(self, then=None):
        def load():
            state = bt.controller()
            return state, (bt.paired_devices() if state.powered else [])

        def done(result):
            self.bt_state, self.bt_paired = result
            if then:
                then()
        self.run_job("Checking Bluetooth", load, done)

    def bt_power_on(self):
        self.run_job("Turning Bluetooth on", bt.power_on, lambda ok: self.bt_refresh())

    # --- Wi-Fi (core.wifi) ---
    def _wifi_job(self, label: str, change, said: str = "", expect: float = 2.0) -> bool:
        """Make a change, then look again. What went wrong is said, never just logged."""
        link = self.wifi_link

        def work():
            why = ""
            try:
                change()
            except wifi.WifiError as e:
                why = str(e)
            return why, link.state()

        def done(result):
            self._wifi_turn += 1
            why, self.wifi = result
            if why or said:
                self.toast(why or said)
        if not self.run_job(label, work, done, expect=expect):
            return False
        self._wifi_turn += 1
        return True

    def wifi_refresh(self):
        """What's known now, at once; then what a scan hears, some seconds later."""
        if self.wifi_looking:
            return
        self.wifi_looking, link, turn = True, self.wifi_link, self._wifi_turn

        def seen(state):
            if turn == self._wifi_turn:
                self.wifi = state

        def work():
            try:
                state = link.state()
                self.post(lambda: seen(state))
                if state.on:
                    heard = link.state(scan=True)
                    self.post(lambda: seen(heard))
            finally:
                self.post(lambda: setattr(self, "wifi_looking", False))
        threading.Thread(target=work, name="wifi-look", daemon=True).start()

    def wifi_power(self, on: bool) -> bool:
        return self._wifi_job(f"Turning Wi-Fi {'on' if on else 'off'}", lambda: self.wifi_link.power(on))

    def wifi_switch(self, net) -> bool:
        device = self.wifi.device
        return self._wifi_job(f"Connecting to {net.ssid}", lambda: self.wifi_link.switch(net.uuid, device),
                              f"Connected to {net.ssid}", expect=10.0)

    def wifi_join(self, net, password: str) -> bool:
        device = self.wifi.device
        return self._wifi_job(f"Connecting to {net.ssid}", lambda: self.wifi_link.join(net, password, device),
                              f"Connected to {net.ssid}", expect=10.0)

    def wifi_forget(self, net) -> bool:
        return self._wifi_job(f"Forgetting {net.ssid}", lambda: self.wifi_link.forget(net.uuid),
                              f"{net.ssid} is forgotten")

    def bt_scan(self):
        def done(found):
            paired = {d.address for d in self.bt_paired}
            self.bt_found = [d for d in found if d.address not in paired]
            self.bt_scanned = True
            self.toast(f"Found {len(self.bt_found)} device(s)" if self.bt_found
                       else "Nothing found. Adapter plugged in, key on?")
        self.run_job(f"Scanning ({bt.SCAN_SECONDS} s)", bt.scan, done)

    def bt_use(self, address: str, name: str = ""):
        if address.upper() not in bt.names(self.settings):
            bt.set_name(self.settings, address, name or self.bt_label(address))
        self.settings.set("elm.adapter", address.upper())
        self.settings.set("can.source", ELM)

    def bt_pair(self, address: str, pin: str):
        name = next((d.name for d in self.bt_found if d.address == address), "") or address

        def done(msg):
            self.bt_found = [d for d in self.bt_found if d.address != address]
            self.bt_use(address, name)
            self.toast(f"{msg}: using {self.bt_label(address)}")
            self.bt_refresh()
        self.run_job(f"Pairing with {name}", lambda: bt.pair(address, pin), done)

    def bt_rename(self, address: str, name: str):
        bt.set_name(self.settings, address, name)

    def bt_forget(self, address: str):
        def done(_):
            bt.forget_name(self.settings, address)
            self.toast("Forgotten")
            self.bt_refresh()
        self.run_job("Forgetting", lambda: bt.remove(address), done)

    def bt_test(self, address: str, then):
        """Connect, ask the adapter what it can do (``can.elm_probe``, the quick part), disconnect.
        ``then(lines)`` on the UI thread."""
        if self.connection is not None and self.connection.kind == ELM and \
                self.connection.session.backend.channel.upper() == address.upper():
            self.toast("Disconnect first: it's connected now")
            return

        def test():
            from ..can import elm_probe
            from ..can.elm327 import ElmBackend
            b = ElmBackend(address, protocol=self.settings.get("elm.protocol") or "0")
            b.open()
            try:
                return [f"{it.name}: {it.status}" for it in elm_probe.probe(b)]
            finally:
                b.close()
        self.run_job(f"Testing {self.bt_label(address)}", test, then)

    def describe_connection(self) -> str:
        if self.connection is None:
            return "Not connected"
        return self.connection.describe() + ("  [listen-only]" if self.session.listen_only else "")

    # --- signal finder ---
    @property
    def finding(self) -> bool:
        return self.finder is not None

    def start_finder(self, connect_after: bool = True, endless: bool = False) -> bool:
        """Listen (listen-only) for the bitrate. Connecting gives up after ``AUTO_GIVE_UP`` with a
        plain reason (``verdict``); ``endless`` (Find signal, while probes are moved) keeps going."""
        if self.finder is not None:
            return True
        name = self.settings.get("can.iface") or "can0"
        if pythoncan.is_spec(name):
            self.toast("Find signal works with can0-style interfaces. For a python-can adapter, pick the "
                       "bitrate and Connect.")
            return False
        if not interfaces.valid_name(name):
            self.toast(f"Bad interface name {name!r}")
            return False
        self.disconnect(quiet=False)               # the finder takes the interface over itself
        choice = int(self.settings.get("can.bitrate") or 0)
        last = int(self.settings.get("can.last_bitrate", 0) or 0) or None
        order = link.bitrate_order(last or interfaces.BITRATES[0]) if not choice else [choice]
        self.finder_log.clear()
        self.finder_tried, self.finder_now, self.verdict = {}, order[0], None
        self.finder_started, self.finder_endless = time.time(), endless
        self._connect_after_find = connect_after
        self.finder = link.SignalFinder(name, order, lambda ev: self._jobs.put(("finder", None, ev)),
                                        listen_only=bool(self.settings.get("can.listen_only")),
                                        hint=lambda: interfaces.no_adapter_hint(handheld=True).split("\n")[0],
                                        give_up_after=None if endless else AUTO_GIVE_UP)
        self.finder.start()
        self.finder_log.append("Listening, listen-only: move the probes until it chimes" if endless else
                               "Listening for the machine (listen-only: nothing is sent)")
        return True

    def stop_finder(self):
        f, self.finder = self.finder, None
        if f is not None:
            f.stop()

    def _finder_event(self, ev):
        if self.finder is None:
            return
        if not self.finder_log or self.finder_log[-1] != ev.text:      # the same line again says nothing new
            self.finder_log.append(ev.text)
        if ev.bitrate and ev.state in ("searching", "heard"):
            if ev.state == "searching":
                self.finder_tried[ev.bitrate] = "nothing" if not ev.good and not ev.errors else \
                    "errors" if not ev.good else "some"
            self.finder_now = ev.bitrate
        if ev.state == "locked":
            self.finder.stop()
            self.finder = None
            if ev.bitrate:
                self.settings.set("can.last_bitrate", ev.bitrate)
            self.cue("found")
            if self._connect_after_find:
                self.settings.set("can.source", SOCKETCAN)
                # the finder left the interface up at the bitrate it found: connect at that (the
                # setting stays Auto), rather than listening all over again
                self.connect(SOCKETCAN, _found=(ev.bitrate or 0, 0))
        elif ev.state == "gave_up":
            self.finder.stop()
            self.finder = None
            self._auto_pending = False
            self.verdict = (ev.verdict, ev.text)
            self.cue("error")
        elif ev.state == "failed":
            self.finder.stop()
            self.finder = None
            self._auto_pending = False
            self.toast(ev.text)

    def cue(self, event: str, link_status: bool = False) -> bool:
        """Play the tone System > Sound picked for ``event`` (core.sound.EVENTS), on the speaker
        (``self.speaker`` if the UI has a quicker way than a player command) and the buzzer."""
        s = self.settings
        if link_status and not s.get("sound.link_cues"):
            return False
        if event == "touch" and not s.get("sound.touch"):
            return False
        tone = sound.tone_for(event, s.get("sound.tones"))
        return False if tone is None else self.play_tone(tone)

    def play_tone(self, tone: str) -> bool:
        """One tone at the set volume, whatever the events are set to (System > Sound previews)."""
        s = self.settings
        if tone not in sound.TONES:
            return False
        try:
            volume = max(0, min(100, int(s.get("sound.volume")))) / 100
        except (TypeError, ValueError):
            volume = 0.8
        started = False
        if s.get("sound.speaker") and volume > 0:
            started = self.speaker(tone, volume) if self.speaker is not None else sound.play_speaker(tone, volume)
        return sound.play_buzzer(tone, str(s.get("sound.buzzer") or sound.AUTO)) or started

    # ------------------------------------------------------------------
    # reads
    # ------------------------------------------------------------------
    def read_codes(self, preset: str = "active") -> bool:
        if not self.live:
            self.toast("Connect first")
            return False
        if self.protocol == profiles.OBD2:
            if self.obd_client is None or not self.obd_client.available:
                self.toast("Reading codes needs a connection that can transmit (not listen-only)")
                return False
            client = self.obd_client

            def read():
                by_ecu = client.read_dtcs_by_ecu()
                return by_ecu, (client.thin_ecus() if by_ecu else [])
            return self.run_job("Reading codes", read, self._obd_codes_read, expect=5.0)
        session = self.session
        return self.run_job("Reading codes" if preset == "full" else scan.PRESETS[preset][0],
                            lambda: scan.run_preset(session, preset), self._scanned,
                            expect=scan.PRESETS[preset][2] + 2.5)

    def _scanned(self, result):
        """The codes page and the summary show the result; a toast only when it went wrong."""
        self.result = result
        self.codes_read_at = time.time()
        if result.tx_error and not result.code_count:
            self.toast(f"Couldn't send the requests: {result.tx_error}")
            return
        if result.code_count:
            self.cue("codes")

    def _obd_codes_read(self, value):
        from ..core.obd import THIN_SHORT
        by_ecu, self.obd_thin = value
        self.obd_codes = by_ecu
        self.codes_read_at = time.time()
        n = sum(len(c) for kinds in by_ecu.values() for c in kinds.values())
        if not by_ecu:
            self.toast("No module answered the code read" + (f": {self.session.health.tx_error}"
                                                             if self.session.health.tx_error else ""))
        elif self.obd_thin and not n:
            self.toast(f"{len(by_ecu)} module(s) answered, no codes. {THIN_SHORT} (More...)")
        if n:
            self.cue("codes")
        self.car_extended_from_vin()

    def car_extended_from_vin(self) -> bool:
        """After connecting to a car, before any scan: its VIN picks the OBDb signalset, so the
        maker's own values are in Live straight away (they only came with a Scan before). Reads the
        VIN only (one Mode 09 request)."""
        from ..core import car_bus, car_memory, carscan
        if self.car is not None or self.obd_client is None or not self.obd_client.available \
                or self.protocol != profiles.OBD2 or self.settings.get("car.extended") == "-":
            return False
        client, session = self.obd_client, self.session

        def work():
            vin = client.read_vin()
            if not vin or len(carscan.vinlib.clean(vin)) < 11:
                return None
            car_memory.route(carscan.vinlib.clean(vin), session.backend)     # modules on a second bus
            scan = carscan.CarScan(session, obd_client=client,
                                   extended_choice=self.settings.get("car.extended") or "",
                                   extended_unconfirmed=bool(self.settings.get("car.extended_unconfirmed")))
            scan.report.vin = carscan.vinlib.clean(vin)
            scan.report.vin_info = carscan.vinlib.decode(scan.report.vin)
            scan.use_extended(scan.extended_choice)
            return scan

        def done(scan):
            if scan is None or self.car is not None:
                return
            if not scan.obdb_commands and car_bus.pick(scan.report.vin_info) is None:
                return
            self.car = scan
            self._car_extended()
            what = [scan.report.extended] if scan.obdb_commands else []
            what += [f"{self.obd_live.bus.name} bus values"] if self.obd_live.bus is not None else []
            self.toast(f"Extended live data: {', '.join(what)} (from the VIN)")
        return self.run_job("Reading the VIN", work, done)

    # --- clearing codes (changes the vehicle: screens confirm first, default No) ---
    def clear_j1939(self, which: str, da: int, then=None) -> bool:
        """DM11 / DM3 (``core.j1939_clear``), then read the codes back. ``then(lines, ok)`` gets
        the outcome on the UI thread."""
        from ..core import j1939_clear
        if not self.can_transmit:
            self.toast("Clearing codes has to transmit: connect without listen-only")
            return False
        session = self.session
        pgns = {j1939_clear.ACTIVE: scan.ACTIVE, j1939_clear.STORED: scan.STORED}.get(which,
                                                                                     scan.ACTIVE + scan.STORED)

        def work():
            result = j1939_clear.clear_codes(session, which, da)
            time.sleep(1.2)                 # the next DM1 broadcast shows what's still active
            return result, scan.run_scan(session, pgns, title="Codes after clearing")

        def done(value):
            result, after = value
            self.result = after
            if then:
                then(result.lines(), result.ok)
        return self.run_job("Clearing codes", work, done)

    # --- DPF regeneration (core.dpf: standard CM1; the screen confirms first, default No) ---
    def dpf_request(self, action: str, then=None) -> bool:
        """Hold the CM1 regeneration force (or inhibit) switch, then watch what the engine does.
        Each step goes in ``dpf_history`` (kept for the session); ``then(result)`` on the UI thread."""
        from ..core import dpf
        if not self.can_transmit:
            self.toast("Asking for a regeneration has to transmit: connect without listen-only")
            return False
        session, history = self.session, self.dpf_history
        word = "Start" if action == dpf.FORCE else "Stop"
        history.append(f"{time.strftime('%H:%M:%S')}  {word} regeneration: asked, sending CM1")
        dpf.mark(self.capture, f"{word} regeneration (CM1 sent)")

        def work():
            return dpf.request(session, action,
                               on_line=lambda t: history.append(f"{time.strftime('%H:%M:%S')}  {t}"))

        def done(result):
            dpf.mark(self.capture, f"DPF: {result.outcome or 'not sent'}")
            if then:
                then(result)
        return self.run_job("Asking for a regeneration" if action == dpf.FORCE else "Stopping the regeneration",
                            work, done, expect=dpf.HOLD + 4)

    def clear_canopen(self, nodes: list, then=None) -> bool:
        """Clear each node's CANopen error history (``CanopenClient.clear_error_history``: the
        device's documented clear, else 0x1003 sub 0 = 0), then read the stored codes back. The
        screen confirms first."""
        from ..core.canopen import CanopenClient, SdoError
        if not self.can_transmit:
            self.toast("Clearing codes has to transmit: connect without listen-only")
            return False
        session = self.session

        def work():
            client, lines, ok = CanopenClient(session), [], True
            try:
                for n in nodes:
                    try:
                        lines.append(f"Node {n:02X}: {client.clear_error_history(n)}")
                    except SdoError as e:
                        ok = False
                        lines.append(f"Node {n:02X}: {e}")
            finally:
                client.close()
            return lines, ok, scan.run_preset(session, "stored")

        def done(value):
            lines, ok, after = value
            self.result = after
            if then:
                then(lines, ok)
        return self.run_job("Clearing the error history", work, done)

    def clear_obd(self, then=None) -> bool:
        """OBD-II Mode 04 on every module, then read the codes back."""
        client = self.obd_client
        if client is None or not client.available:
            self.toast("Clearing codes has to transmit: connect to the car without listen-only")
            return False

        def work():
            result = client.clear_dtcs()
            time.sleep(0.5)                 # let the modules settle before reading back
            return result, client.read_dtcs_by_ecu()

        def done(value):
            result, by_ecu = value
            self.obd_codes = by_ecu
            lines = [f"{client.ecu_label(ecu)}: {msg}" for ecu, (_, msg) in result.items()]
            if then:
                then(lines or ["No module answered the clear request."], any(ok for ok, _ in result.values()))
        return self.run_job("Clearing codes", work, done)

    def kline_probe_refusal(self) -> str:
        """'' if the K-line deep probe can run on this connection, else why not."""
        from ..can import kline_probe
        if not self.live or self.session is None:
            return "Connect first"
        if not self.can_transmit:
            return "The deep probe has to ask questions: connect without listen-only"
        return kline_probe.can_probe(self.session.backend)

    def kline_probe(self, then=None, full: bool = False) -> bool:
        """The K-line deep probe (``can.kline_probe``: read-only), recorded into a log so it can be
        uploaded: a log is started for it if none is running, then stopped and saved.
        ``then(title, lines)`` gets the summary on the UI thread."""
        from ..can import kline_probe

        def work(backend, folder, progress):
            report = kline_probe.run(backend, progress, full=full)
            if folder:
                with open(os.path.join(folder, kline_probe.REPORT_FILE), "a") as f:
                    f.write("\n".join(report.lines()) + "\n\n")      # a second run in one log is added below
                data = report.to_dict()
                if data["plan"] or not os.path.exists(os.path.join(folder, kline_probe.REPORT_JSON)):
                    with open(os.path.join(folder, kline_probe.REPORT_JSON), "w") as f:
                        json.dump(data, f, indent=1)
            return report.summary()
        return self._kline_job("Deep probe", work, then)

    def kline_plan(self):
        """What the newest saved deep probe with a full scan found to read (``kline_probe.Plan``), or None."""
        from ..can import kline_probe
        root = config.logs_dir()
        try:
            names = sorted(os.listdir(root), reverse=True)
        except OSError:
            return None
        for name in names:
            plan = None
            try:
                with open(os.path.join(root, name, kline_probe.REPORT_JSON)) as f:
                    plan = kline_probe.plan_from_dict(json.load(f))
            except (OSError, ValueError, KeyError, TypeError):
                pass
            try:
                if plan is None:
                    with open(os.path.join(root, name, kline_probe.REPORT_FILE)) as f:
                        plan = kline_probe.plan_from_report(f.read())
            except OSError:
                continue
            if plan is not None:
                return plan
        return None

    def kline_values(self, then=None) -> bool:
        """Read again what the last full scan found, twice over, into ``kline_values.csv`` in a log."""
        from ..can import kline_probe
        plan = self.kline_plan()
        if plan is None:
            self.toast("No saved deep probe with a full scan on this unit yet")
            return False

        def work(backend, folder, progress):
            rows, summary = kline_probe.record_values(backend, plan, progress=progress)
            if folder:
                path = os.path.join(folder, kline_probe.VALUES_FILE)
                new = not os.path.exists(path)
                with open(path, "a") as f:
                    f.write("".join(line + "\n" for line in ([kline_probe.VALUES_HEADER] if new else []) + rows))
            return summary
        return self._kline_job("Reading values", work, then)

    def _kline_job(self, label: str, work, then=None) -> bool:
        """Run ``work(backend, capture folder, progress) -> summary lines`` holding the adapter, inside
        a log (started, stopped and saved for it if none is recording)."""
        why = self.kline_probe_refusal()
        if why:
            self.toast(why)
            return False
        if self.busy:
            self.toast(f"Busy: {self.busy}")
            return False
        own_log = not self.recording
        if own_log and not (self.start_log(stream=False) and self.recording):
            self.toast("The last log is being saved first: try again in a moment")
            return False
        if self.obd_streamer is not None and self.obd_streamer.running:
            self.obd_streamer.stop()            # the job holds the adapter: live data would only queue up
        backend, capture = self.session.backend, self.capture

        def progress(text):
            self.busy = f"{label}: {text}"

        def done(lines):
            lines = list(lines)
            if own_log and self.capture is capture and self.recording:
                self.capture.stop()
                lines += ["", "Saved as a log: upload it from the Log page."]
                self.save_log()
            if then:
                then(label, lines)
        return self.run_job(label, lambda: work(backend, capture.folder, progress), done)

    # ------------------------------------------------------------------
    # the car scan (Car tile: core.carscan)
    # ------------------------------------------------------------------
    def car_scan(self, full: bool = False) -> bool:
        """Every module on the car, what each is, its codes. Reads only."""
        from ..core import carscan
        if not self.live:
            self.toast("Connect first")
            return False
        if not self.can_transmit:
            self.toast("A car scan has to ask the modules: connect without listen-only")
            return False
        if self.obd_streamer is not None and self.obd_streamer.running:
            self.obd_streamer.stop()

        def on_step(step):
            def show():
                self.car_steps.append(step)
                self.progress = step.text
            self.post(show)

        scan = carscan.CarScan(self.session, full=full, obd_client=self.obd_client, on_step=on_step,
                               extended_choice=self.settings.get("car.extended") or "",
                               extended_unconfirmed=bool(self.settings.get("car.extended_unconfirmed")))
        self.car, self.car_report, self.car_steps = scan, None, []
        expect = (180.0 if full else 20.0) if scan.slow else (6.0 if full else 3.0)
        return self.run_job("Full scan" if full else "Scanning the car", scan.run, self._car_scanned, expect=expect)

    def _car_scanned(self, report):
        self.car_report = report
        self._car_extended()
        if report.code_count():
            self.cue("codes")

    def car_extended_options(self) -> list[tuple[str, str]]:
        """The extended live data choices: (label, choice) for 'by the car's make', each installed
        OBDb signalset, and off."""
        from ..core import obdb
        return [("By the car's make", "")] + [(n.replace("-", " "), n) for n in obdb.installed()] + [("Off", "-")]

    def car_set_extended(self, choice: str):
        """Pick the OBDb signalset for extended live data (kept in settings); a finished scan uses
        it straight away and says what it picked, and why."""
        self.settings.set("car.extended", choice)
        if self.car is not None and self.car_report is not None:
            self.car.use_extended(choice)
            self._car_extended()
            r = self.car_report
            self.toast(f"Extended live data: {r.extended or 'none'}")

    def car_set_unconfirmed(self, on: bool):
        """Also show the OBDb values still being checked for the car's year (marked ?), or not."""
        self.settings.set("car.extended_unconfirmed", bool(on))
        if self.car is not None and self.car_report is not None:
            self.car.use_extended(self.settings.get("car.extended") or "", bool(on))
            self._car_extended()
            self.toast(self.car_report.extended_why.split("; ")[1] if "; " in self.car_report.extended_why
                       else self.car_report.extended_why)

    def car_set_listen(self, on: bool):
        """Show the values a known model broadcasts in Live (``core.car_bus``), or not."""
        self.settings.set("car.listen", bool(on))
        if self.car is not None:
            self._car_extended()

    def _car_extended(self):
        """An installed OBDb signalset's values: decoded in Live, asked for while streaming."""
        cmds = list(self.car.obdb_commands) if self.car is not None else []
        self.obd_live.use_obdb(self.car.obdb_decoder() if cmds else None)
        from ..core import car_bus, carscan
        listen = self.car is not None and self.settings.get("car.listen")
        bus = car_bus.pick(self.car.report.vin_info) if listen else None
        self.obd_live.use_bus(bus)
        self.obd_live.titles = self.car.titles() if self.car is not None else {}
        if self.obd_streamer is not None:
            self._hear_between()
        if bus is not None:
            self.car_steps.append(carscan.Step(time.time(), carscan.NOTE, f"Live data also shows what this car "
                                               f"broadcasts: {bus.name}, {len(bus.values)} values",
                                               "listened to between questions, nothing sent for it"))
        if self.obd_streamer is not None:
            self.obd_streamer.extra = cmds
            mem = self._car_memory()
            if cmds and mem:
                from ..core import car_memory, carscan
                self.obd_streamer.recall(mem)
                self.car_steps.append(carscan.Step(time.time(), carscan.NOTE,
                                                   "Extended live data: " + car_memory.summary(mem),
                                                   "not asked again; Scan > More > Forget ... to ask them all"))

    def _hear_between(self):
        """Have the streaming listen between its questions when something it hears has a name: from the model's
        list, or from the profile in use (what the Profile builder found). A CAN adapter hears it all anyway."""
        if self.obd_streamer is not None and self.session is not None:
            named = self.settings.get("car.listen") and bool(id_signals())
            self.obd_streamer.listen = getattr(self.session.backend, "listen", None) \
                if self.obd_live.bus is not None or named else None

    def hear_bus(self, on: bool):
        """Keep hearing the bus while a page needs all of it (the Profile builder, the explorer). Only an OBD
        adapter needs telling: it asks or it listens, so the questions stop meanwhile."""
        if self.bus_listener is not None and not on:
            self.bus_listener.stop()
            self.bus_listener = None
        hear = getattr(self.session.backend, "listen", None) if on and self.session is not None else None
        if hear is None or self.bus_listener is not None or not self.live or self.protocol != profiles.OBD2:
            return
        if self.obd_streamer is not None and self.obd_streamer.running:
            self.obd_streamer.stop()
        self._stream_wanted = False
        from ..core.obd_stream import BusListener
        self.bus_listener = BusListener(hear)
        self.bus_listener.start()

    def _car_memory(self) -> dict:
        r = self.car_report if self.car_report is not None else (self.car.report if self.car is not None else None)
        if r is None or not r.vin or not r.extended:
            return {}
        from ..core import car_memory
        return car_memory.recall(r.vin, r.extended)

    def car_remember(self) -> bool:
        """Keep what the car taught about its extended live data (``core.car_memory``), by VIN."""
        r, st = self.car_report if self.car_report is not None else (
            self.car.report if self.car is not None else None), self.obd_streamer
        if r is None or not r.vin or not r.extended or st is None or not st.extra:
            return False
        from ..core import car_memory
        year = r.vin_info.year if r.vin_info is not None else None
        try:
            return car_memory.remember(r.vin, r.extended, year, st)
        except OSError:
            return False

    def car_forget(self):
        """Forget what this car refused: every extended value is asked again."""
        from ..core import car_memory
        r = self.car_report
        gone = car_memory.forget(r.vin) if r is not None and r.vin else False
        if self.obd_streamer is not None:
            self.obd_streamer.forget()
        self.toast("Forgot what this car refused: asking for every value again" if gone or self.obd_streamer
                   else "Nothing remembered for this car")

    def car_stop(self):
        if self.car is not None:
            self.car.stop()

    def car_snapshot(self, module, code: str, then=None) -> bool:
        if self.car is None:
            return False
        scan = self.car
        return self.run_job(f"Reading the snapshot of {code}",
                            lambda: scan.read_snapshot(module, code, self.units), then)

    def obd_snapshot(self, ecu: int, code: str, then) -> bool:
        """The freeze frame of the module a code is from, in words: ``then(lines)``. A read."""
        from ..core.obd import freeze_frame_lines
        client = self.obd_client
        if client is None or not client.available:
            self.toast("Reading the snapshot needs a connection that can transmit (not listen-only)")
            return False
        return self.run_job(f"Reading the snapshot of {code}",
                            lambda: freeze_frame_lines(client.read_freeze_frame().get(ecu), code, self.units), then,
                            expect=4.0)

    def car_clear(self, module, then=None) -> bool:
        """One module's codes; the screen has asked first (``carscan.CLEAR_WARNING``)."""
        if self.car is None or not self.can_transmit:
            self.toast("Clearing codes has to transmit: connect to the car without listen-only")
            return False
        scan = self.car

        def work():
            res = scan.clear(module)
            scan.reread(module)
            return res
        return self.run_job(f"Clearing {module.title()}", work, then)

    def car_clear_all(self, then=None) -> bool:
        if self.car is None or not self.can_transmit:
            self.toast("Clearing codes has to transmit: connect to the car without listen-only")
            return False
        return self.run_job("Clearing every module", self.car.clear_all, then)

    def car_save(self) -> str:
        """The report as text in the data folder; '' (and a toast) if it couldn't be written."""
        from ..core import carscan
        if self.car_report is None:
            return ""
        try:
            path = carscan.save_report(self.car_report)
        except OSError as e:
            self.toast(f"Couldn't save the report: {e}")
            return ""
        self.toast(f"Report saved: {os.path.basename(path)}")
        return path

    def obd_label(self, ecu: int) -> str:
        if self.obd_client is not None:
            return self.obd_client.ecu_label(ecu)
        return self.obd_live.source_label(ecu)

    # --- CANopen: the values its modules only give when asked (the profile's "reads") ---
    @property
    def can_ask(self) -> bool:
        """This machine has values to ask for, and we may."""
        return bool(canopen.READS) and self.live and self.protocol != profiles.OBD2 and self.can_transmit

    @property
    def asking(self) -> bool:
        return self.sdo_streamer is not None and self.sdo_streamer.running

    def toggle_asking(self):
        if self.asking:
            self._stop_asking()
            self._stream_wanted = False         # stopped by hand: the Live page doesn't start it again
        elif self.can_ask:
            self._stream_wanted = True
        else:
            self.toast("Nothing to ask for: run Auto on a CANopen machine, connected without listen-only")

    def _stop_asking(self):
        if self.sdo_streamer is not None:
            self.sdo_streamer.stop()
            self.sdo_streamer = None

    def _keep_asking(self):
        """Every tick: ask while the Live page wants it, the picked values first. Not while
        Auto or a codes read has questions of its own."""
        from ..core.sdo_stream import SdoStreamer, wanted
        if self.asking and (self.sdo_streamer.session is not self.session or not self.can_ask
                            or self.auto_running or self.busy):
            self._stop_asking()
        if self._stream_wanted and not self.asking and self.can_ask and not self.auto_running and not self.busy:
            self.sdo_streamer = SdoStreamer(self.session, self.bitrate)
            self.sdo_streamer.start(wanted(self.j1939_live, canopen.READS, self.live_picks_first))
        elif self.asking:
            self.sdo_streamer.todo = wanted(self.j1939_live, canopen.READS, self.live_picks_first)

    def toggle_obd_stream(self):
        st = self.obd_streamer
        if st is None or not self.obd_client.available:
            self.toast("Streaming needs an OBD-II connection that can transmit")
            return
        if st.running:
            st.stop()
            self._stream_wanted = False         # stopped by hand: the Live page doesn't start it again
            return
        if self.obd_offered is not None:
            self._obd_plan()
            st.start()
            return

        # What the car offers is asked once per connection. The rows on screen can't stand in for it:
        # they're only what has been asked for so far (a code's own values, say).
        def found(pids):
            if self.obd_streamer is not st:
                return                          # disconnected meanwhile
            if not pids and not st.extra:
                self._stream_wanted = False     # don't ask again every tick: Stream does
                self.obd_none_listed = True
                self.toast("The car listed no live values. Key on? Press Stream to ask again, "
                           "or Try anyway for the common ones")
                return
            self.obd_none_listed = False
            self.obd_offered = pids or None
            self._obd_plan()
            st.start()
        self.run_job("Finding live values", self.obd_client.live_pids, found, expect=4.0)

    def try_obd_anyway(self):
        """The car listed no live values: ask for the common ones anyway (``ObdClient.try_unlisted``)
        and stream whichever answered. Reads only."""
        st, client = self.obd_streamer, self.obd_client
        if st is None or client is None or not client.available:
            self.toast("Try anyway needs an OBD-II connection that can transmit")
            return

        def done(found):
            if self.obd_streamer is not st:
                return                          # disconnected meanwhile
            if not found:
                self.toast("Nothing answered: this vehicle doesn't give live values over OBD-II")
                return
            self.obd_none_listed = False
            self.obd_offered = found
            self.toast(f"{len(found)} value(s) answered though the car doesn't list them: streaming them")
            self._obd_plan()
            st.start()
        self.run_job("Asking for the common values anyway", client.try_unlisted, done)

    def _battery_rate(self):
        """The OBD port's battery voltage is read once a second only while someone watches it
        (picked or enlarged in Live, or the Meter screen open); otherwise every 15 s."""
        src = next((x for x in self.hub.sources() if isinstance(x, meters.ObdVoltageSource)), None)
        if src is None:
            return
        ch = meters.ObdVoltageSource.CHANNEL.id
        zoom = (self.settings.get("device.live_view") or {}).get("zoom") or []
        watched = self.meter_screen_open or ch in zoom or \
            any(ch in (str(part) for part in key) for key in self.meter_live.selected)
        src.want_fast(watched)

    def _obd_plan(self):
        """What the streamer asks for: everything the car offers, always. The values a code's Live
        data button asked for and the picked ones come first, and most often while they're all
        that's on screen."""
        from ..core.obd_stream import LOG_CODES_EVERY, plan
        m, offered = self.obd_live, self.obd_offered or []
        first = [x for pid in self.focus_pids for x in offered if x[1] == pid]
        first += [(m.rows[k].sa, m.rows[k].sig.pid) for k in m.selected
                  if k in m.rows and m.rows[k].sig.pid is not None]
        picked_obdb = {m.rows[k].sig.sdef.id for k in m.selected
                       if k in m.rows and getattr(m.rows[k].sig, "sdef", None) is not None}
        only = self.live_picks_first
        if not only and self.live_open is not None:     # folded sections: their values in the background
            shown = [k for k in self.live_open if k in m.rows]
            first += [(m.rows[k].sa, m.rows[k].sig.pid) for k in shown if m.rows[k].sig.pid is not None]
            picked_obdb |= {m.rows[k].sig.sdef.id for k in shown if getattr(m.rows[k].sig, "sdef", None) is not None}
            only = True
        if only and picked_obdb and not first:     # only OBDb values wanted first
            self.obd_streamer.todo, self.obd_streamer.background = [], list(dict.fromkeys(offered))
        else:
            self.obd_streamer.todo, self.obd_streamer.background = plan(offered, first, only)
        self.obd_streamer.extra_first = picked_obdb
        self.obd_streamer.extra_only_first = only and bool(first or picked_obdb)
        self.obd_streamer.codes_every = LOG_CODES_EVERY if self.recording else 0.0

    # ------------------------------------------------------------------
    # the data log
    # ------------------------------------------------------------------
    @property
    def recording(self) -> bool:
        return self.capture.state == cap.RECORDING

    def capture_meta(self) -> dict:
        meta = {"source": self.connection.describe() if self.connection else "meters only",
                "profile": self.settings.get("profile") or "none", "units": self.units,
                "front_end": f"device {__version__}"}
        if self.connection is not None and self.connection.kind in (ELM, ELM_SIM):
            b = self.connection.session.backend
            meta.update(adapter=b.channel, adapter_chip=b.stn or b.version, vehicle_protocol=b.protocol_name,
                        timestamps="taken on this unit when each answer arrived over Bluetooth")
        if self.connection is not None and self.connection.kind == SOCKETCAN:
            iface, bitrate = self.settings.get("can.iface"), int(self.settings.get("can.bitrate") or 0)
            if not bitrate:                             # Auto: say what it found, not 0
                found = interfaces.current_bitrate(iface)
                meta["bitrate_auto"] = True
                bitrate = found or 0
            meta.update(interface=iface, bitrate=bitrate)
            if self.can_ports():
                meta["port"] = self.port_label()
        if self.second is not None:
            meta["second"] = {"port": self.second_port.label, "interface": self.second_port.iface,
                              "bitrate": self.second_bitrate, "listen_only": True}
        jobs = self.auto_result.roles_meta() if self.auto_result is not None else []
        if jobs:
            meta["roles"] = jobs            # which controller does which job, so the log's states can say
        if self.session is not None:
            meta["listen_only"] = self.session.listen_only
        cal = self.calibration.snapshot()
        if cal:
            meta["calibration"] = cal       # the correction the readings were taken with
        return meta

    def toggle_log(self):
        self.stop_log() if self.recording else self.start_log()

    def start_log(self, stream: bool = True) -> bool:
        """Start recording. ``stream=False`` doesn't start OBD-II live data with it (the caller is
        about to hold the adapter itself)."""
        if self.recording:
            return True
        has_meters = bool(self.hub.sources())
        if not self.live and not has_meters and self.serial is None:
            self.toast("Nothing to record: connect to a bus or switch on a meter")
            return False
        c = self.capture
        if c.state == cap.STOPPED:          # the last one isn't saved yet: keep it, don't ask mid-job
            self.save_log(then_start=True)
            return True
        if c.state == cap.SAVED:
            self.capture = c = c.fresh_copy()
        try:
            c.start(self.session if self.live else None, config.logs_dir(), self.capture_meta(),
                    measurements=self.hub if has_meters else None,
                    second=self.second.session if self.second is not None and self.live else None,
                    serial=self.serial)
        except (OSError, ValueError) as e:
            self.toast(f"Can't start the log: {e}")
            return False
        self.settings.set("log.plan", c.plan_labels())
        self._start_triggers()
        if stream and self.protocol == profiles.OBD2 and self.obd_streamer is not None \
                and not self.obd_streamer.running:
            self.toggle_obd_stream()        # a car only talks when asked: keep it talking while logging
        what = "meters only" if has_meters else "serial lines only"
        self.toast("Recording" if self.live else f"Recording {what}: not connected to a bus, so no CAN data")
        self.cue("rec_start")
        return True

    @property
    def battery(self) -> "batt.Battery | None":
        """The handheld's pack (button ADC input A0), or None when nothing reads it."""
        return self.battery_monitor.battery

    def battery_reading(self, adc_v: float | None, now: float | None = None) -> str | None:
        """One reading of the battery input, in ADC volts (from the UI's button thread). Warns once
        per step down; returns the event ("low", "very low", "empty") so the UI can power off at
        "empty"."""
        m, s = self.battery_monitor, self.settings
        m.divider = float(s.get("battery.divider") or m.divider)
        m.cells = int(s.get("battery.cells") or m.cells)
        m.power_off = bool(s.get("battery.power_off"))
        ev = m.update(adc_v, time.monotonic() if now is None else now)
        if ev:
            self.toast(m.message(ev))
            self.cue("battery")
        return ev

    def toggle_hold(self):
        """Freeze the live values on the screen (Live, the grid's traces), or let them go again.
        Only the screen stops: the bus, the meters and a running log carry on."""
        self.held = not self.held
        self.toast("Hold: values frozen on the screen (still recording)" if self.held and self.recording
                   else "Hold: values frozen on the screen" if self.held else "Hold off: live again")

    def _start_triggers(self):
        """Timestamps the bus sets while recording (core.capture_triggers), if any are set up."""
        from ..core import capture_triggers
        self._stop_triggers()
        triggers = capture_triggers.load(self.settings)
        if not triggers or self.session is None:
            return
        w = self.triggers = capture_triggers.Watch(triggers)
        self.session.add_listener(w.feed)
        if w.missing:
            self.toast("Not on this profile, so no timestamps from: " + ", ".join(t.signal for t in w.missing))

    def _stop_triggers(self):
        w, self.triggers = getattr(self, "triggers", None), None
        if w is not None and self.session is not None:
            self.session.remove_listener(w.feed)

    def _drain_triggers(self):
        from ..core import capture_triggers
        w = getattr(self, "triggers", None)
        if w is None:
            return
        events = w.take()
        if events and self.recording:
            for i in capture_triggers.apply(self.capture, events):
                self.toast(f"Timestamp set by the bus: {self.capture.markers[i].label}")
            self.cue("tag")

    def stop_log(self):
        if not self.recording:
            return
        self._drain_triggers()
        self._stop_triggers()
        self.capture.stop()
        self.toast("Stopped: Save keeps it, or tag / rename first")
        self.cue("rec_stop")

    def tag(self):
        c = self.capture
        if not self.recording:
            if c.state == cap.IDLE:
                c.add_planned()
                self.settings.set("log.plan", c.plan_labels())
                self.toast(f"Planned {c.title(len(c.markers) - 1)}")
            else:
                self.toast("Not recording")
            return
        i = c.tag_next()
        self.cue("tag")
        self.toast(f"Tagged {c.title(i)} at {cap.fmt_elapsed(c.markers[i].t - c.started)}")

    def undo_tag(self):
        if self.recording and self.capture.undo_last() is not None:
            self.toast("Last timestamp taken back")

    def set_plan(self, labels: list[str]):
        if self.capture.state != cap.IDLE:
            self.capture = Capture(plan=labels)
        else:
            self.capture.markers = [cap.Marker(lb) for lb in labels]
        self.settings.set("log.plan", labels)

    def save_log(self, then_start: bool = False):
        c = self.capture
        if c.state not in (cap.STOPPED, cap.SAVED):
            return
        system = self.units

        def done(folder):
            self.last_saved = folder
            cap.remember_machine(c.machine)
            queued = upload.after_save(self.uploads, self.settings, folder)
            self.toast(f"Saved {os.path.basename(folder)}" + (", queued for upload" if queued else ""))
            if then_start:
                self.start_log()
        self.run_job("Saving the log", lambda: c.save(system=system), done)

    # --- machine details and uploads ---
    def machine_options(self) -> list[tuple[str, tuple[str, dict]]]:
        """For the Machine picker: what the bus says (merged in), recent machines (replace), clear."""
        opts = [(f"From the bus: {c.label}", ("merge", c.fields))
                for c in identity.candidates(self.session, self.obd_live.sniffer.info)]
        opts += [(f"Recent: {cap.machine_summary(m)}", ("replace", m)) for m in cap.recent_machines()[:12]]
        if self.capture.machine:
            opts.append(("No machine details", ("replace", {})))
        return opts

    def set_machine(self, choice: tuple[str, dict]):
        how, fields = choice
        c = self.capture
        c.set_machine({**c.machine, **fields} if how == "merge" else fields)
        if c.machine:
            cap.remember_machine(c.machine)
        self.toast(f"Machine: {c.machine_summary() or 'none'}")

    def github_repos(self, done):
        """List the repositories the GitHub sign-in can reach (a job: it asks GitHub), then
        ``done(names)``. False when not signed in."""
        from ..core import github
        acct = github.load_account()
        if acct is None:
            return False
        return self.run_job("Asking GitHub for your repositories", lambda: github.repositories(acct.token), done)

    def upload_to_github(self, repo: str):
        """Send uploads to this private repository from now on, and upload the saved log."""
        self.settings.update({"upload.target": "github", "upload.github_repo": repo})
        self.toast(f"Uploads go to {repo}")
        if self.capture.state == cap.SAVED:
            self.upload_log()

    def start_uploads(self):
        self.uploads.start()

    def upload_status(self) -> upload.Status:
        """The saved log's upload state (re-read at most twice a second: screens ask every frame)."""
        c = self.capture
        if c.state != cap.SAVED:
            return upload.Status()
        now = time.monotonic()
        cached = getattr(self, "_upload_cache", None)
        if cached and cached[0] == c.folder and now - cached[1] < 0.5:
            return cached[2]
        st = self.uploads.status(c.folder)
        self._upload_cache = (c.folder, now, st)
        return st

    def upload_log(self):
        c = self.capture
        if c.state != cap.SAVED or not c.folder:
            self.toast("Save the log first")
            return
        if upload.target(self.settings) is None:
            self.toast("Nowhere to upload to yet: sign in to GitHub (System > Software > Plugins) and pick a "
                       "private repository, or set up an upload server (canopener-cli upload --setup)")
            return
        try:
            self.uploads.enqueue(c.folder)
        except upload.UploadError as e:
            self.toast(str(e))
            return
        self._upload_cache = None
        self.uploads.retry_now()
        self.toast("Queued for upload: it goes when there's a connection")

    def share_profile(self, path: str) -> bool:
        """Send a profile made on this unit to the upload server, when one is set up and profile
        sharing is on (``upload.profiles``, on by default). Runs on its own thread, not as a job:
        saving the log at the same moment (the builder does both) must not crowd it out. Says how
        it went either way. Quiet if there's nowhere to send it."""
        if not self.settings.get("upload.profiles") or not upload.HttpUploader().configured(self.settings):
            return False
        settings = self.settings
        name = os.path.splitext(os.path.basename(path))[0]

        def work():
            try:
                got = upload.upload_profile(settings, path)
                text = ("Profile shared with the upload server"
                        + ("" if got.get("unchanged") else f" (revision {got.get('revision')})"))
            except Exception as e:      # noqa: BLE001 - said on screen; the profile is saved here anyway
                traceback.print_exc()
                text = f"Profile saved here but not shared: {e}"
                self.share_failed.add(name)
            else:
                self.share_failed.discard(name)
            self.post(lambda: self.toast(text))
        threading.Thread(target=work, name="share-profile", daemon=True).start()
        return True

    def find_changes(self, then) -> bool:
        """Compare what the bus said between the saved log's timestamps (``core.changes``).
        ``then(report)`` on the UI thread. A log without timestamps is cut into four equal parts."""
        from ..core import changes
        c = self.capture
        if c.state != cap.SAVED or not c.folder:
            self.toast("Save the log first")
            return False
        folder, parts = c.folder, 0 if c.tagged() else 4
        return self.run_job("Comparing the timestamps", lambda: changes.analyze_capture(folder, parts=parts), then)

    def discard_log(self):
        c = self.capture
        if c.state in (cap.STOPPED, cap.RECORDING):
            plan = c.fresh_copy()
            c.discard()
            self.capture = plan
            self.toast("Log discarded")

    # ------------------------------------------------------------------
    # per frame
    # ------------------------------------------------------------------
    def tick(self, now: float | None = None):
        now = time.time() if now is None else now
        if self.capture.state == cap.RECORDING and self.capture.watch_clock():
            self.toast("The clock was just set (network time): the log's times are corrected")
        self._battery_rate()
        self._drain_jobs()
        self._drain_triggers()
        if now - self._last_sample >= SAMPLE_EVERY and not self.held:
            self._last_sample = now
            s = self.session
            if s is not None:
                if self.protocol == profiles.OBD2:
                    self.obd_live.sample(s)
                    if self.obd_streamer is not None and self.obd_streamer.running:
                        self._obd_plan()
                        if now - self._car_remembered_t >= 60.0:
                            self._car_remembered_t = now
                            self.car_remember()
                else:
                    self.j1939_live.sample(s)
            self._sample_second()
            self.meter_live.sample(self.hub)
        self._watch_pack(now)
        self._update_link(now)
        self._keep_asking()
        st = self.obd_streamer
        if self._stream_wanted and st is not None and not st.running and not self.busy and self.live \
                and self.obd_client is not None and self.obd_client.available:
            self.toggle_obd_stream()

    def _watch_pack(self, now: float):
        """An electric truck's battery voltage, on any page and with Hold on (``core.pack_voltage``)."""
        s = self.session
        if s is not self._pack_session:
            self._pack_session = s
            self.pack.reset()
        if now - self._pack_t < SAMPLE_EVERY:
            return
        self._pack_t = now
        live = self.live and self.protocol != profiles.OBD2
        setting = self.settings.get(pack_voltage.SETTING)
        if self.pack.update(pack_voltage.readings(s) if live else {}, now, setting):
            self.cue("truck_volts")
            self.note(". ".join(self.pack.text(setting)))
        self.j1939_live.alarm = self.pack.low | self.pack.marked

    def second_codes(self) -> tuple[list, list]:
        """The codes the watched bus is sending by itself right now (J1939 DM1 broadcasts, CANopen
        EMCY), heard, never asked for: (J1939 rows, CANopen codes). Worked out at most once a second."""
        sec = self.second
        if sec is None:
            return [], []
        now = time.time()
        got = getattr(self, "_second_codes", None)
        if got is not None and now - got[0] < 1.0 and got[1] is sec:
            return got[2]
        from ..core import scan
        from ..j1939.constants import DM1
        r = scan.collect(sec.session, [DM1], now - 5.0, title="Heard on the second bus")
        out = (r.rows, r.canopen)
        self._second_codes = (now, sec, out)
        return out

    def _label_ports(self):
        """While a second bus is watched, each Live source is tagged with its port (the main bus's
        too, so the two can't be confused). Set once a connection opens: reading the ports looks
        in sysfs."""
        if self.second is None:
            self.j1939_live.port = self.second_live.port = ""
            return
        self.second_live.port = self.second_port.label if self.second_port is not None else "CAN 2"
        self.j1939_live.port = self.port_label()

    def _sample_second(self):
        """The watched bus's values, decoded with the same profile."""
        sec = self.second
        if sec is None:
            if self.j1939_live.port:
                self._label_ports()
            return
        if not self.second_live.port:
            self._label_ports()
        self.second_live.sample(sec.session)

    def _update_link(self, now: float):
        kind = self.connection.kind if self.connection is not None else self.settings.get("can.source")
        if now - self._link_checked >= LINK_CHECK_SECS:
            self._link_checked = now
            try:
                if kind == ELM:
                    conn = self.connection
                    backend = conn.session.backend if conn is not None and conn.kind == ELM else None
                    label = self.bt_label() if self.settings.get("elm.adapter") or backend else ""
                    self.adapter = link.adapter_status(kind, label, backend=backend)
                else:
                    self.adapter = link.adapter_status(kind, self.settings.get("can.iface") or "can0")
            except OSError:
                self.adapter = link.Status(link.OFF, "Adapter")
        s = self.session
        if self.finder is not None:
            self.bus = link.Status(link.WAIT, "Finding signal", "The signal finder is listening.")
            return
        if self.protocol == profiles.OBD2 and self.live:
            st = self.obd_streamer
            self.bus = link.bus_status(s, now, last_answer=self.obd_live.sniffer.last_answer_t,
                                       polling=bool(st and st.running))
        else:
            self.bus = link.bus_status(s, now, rate=self._rate.update(s, now))
        if self.second is not None:
            s2 = self.second.session
            self.bus2 = link.bus_status(s2, now, rate=self._rate2.update(s2, now))
        if not self.live:
            return
        self._traffic_check(now)
        self._identify_check(now)
        self._match_check(now)
        self._module_check(now)
        # for the chimes, a bus with little traffic is still a bus that's there
        level = link.OK if self.bus.level == link.LOW else self.bus.level
        if level != link.OK and now - s.started_at < link.QUIET_SECS:
            return
        was, self._bus_level = self._bus_level, level
        if level == link.IDLE or was == link.IDLE:
            pass
        elif was == link.OK and level != link.OK:
            self.cue("lost", link_status=True)
        elif was in (link.WAIT, link.BAD) and level == link.OK:
            self.cue("back" if self._bus_was_ok else "found", link_status=True)
        if level == link.OK:
            self._bus_was_ok = True

    def _traffic_check(self, now: float):
        """Once, a few seconds into a connection: say so if this bus has little or no traffic, and
        what to try (the other port, when the unit has two)."""
        s = self.session
        if self._traffic_checked or self.protocol == profiles.OBD2 or now - s.started_at < TRAFFIC_CHECK_SECS:
            return
        self._traffic_checked = True
        if self.bus.level == link.LOW:
            what = f"little traffic (about {self._rate.rate or 0:.0f} frames a second)"
        elif self.bus.level == link.WAIT:
            what = "no traffic"
        else:
            return
        wired = self.connection.kind == SOCKETCAN
        iface = getattr(s.backend, "channel", None)
        here, other = (self.port_label(iface) if wired else "CAN"), (self.other_port(iface) if wired else None)
        if other is None:
            self.traffic_hint = "Key on? The right connector?"
        elif self.second is not None and self.bus2.level == link.OK:
            self.traffic_hint = (f"{other.label} has the traffic (about {self._rate2.rate or 0:.0f} frames a "
                                 f"second): CAN > Connect > Make {other.label} the main bus")
        else:
            self.traffic_hint = f"Key on? Or try the other port: CAN > Connect > Make {other.label} the main bus"
        self.toast(f"{here}: {what}. {self.traffic_hint}")

    def _module_check(self, now: float):
        """About once a second: the missing-module check (``core.roster``) for the Bus and Codes pages,
        and a toast (with the 'module' sound) when a module drops out, is missing or comes back."""
        if now - self._roster_t < 1.0:
            return
        self._roster_t = now
        if self.protocol == profiles.OBD2:
            self.roster = None
            return
        self.roster = roster.check(self.session, now=now)
        said, bad = self.module_alerts.update(self.roster)
        if said:
            self.toast("; ".join(said))
            if bad:
                self.cue("module")

    def remember_modules(self) -> str:
        """Save the modules heard as this machine's (``roster.remember``) and use that profile.
        Returns what to tell the technician."""
        pid, found = roster.remember(self.session, profiles.active())
        self.apply_profile(pid)
        return f"Saved {len(found)} module(s) as this machine's ({self.profile_name()})"

    def _match_check(self, now: float):
        """Once, a few seconds into a connection: which known profiles this bus looks like. Said out
        loud when one fits clearly better than the profile in use. After Auto-Connect, it's offered
        (``suggestion``), with the values other profiles know."""
        s = self.session
        if self._matches_checked or now - s.started_at < TRAFFIC_CHECK_SECS + 2 or not self._identify_done:
            return
        self._matches_checked = True
        if self._auto_suggest:
            from ..core import autoconnect
            self._auto_suggest = False
            found = self._candidates()
            self.fieldwatch.refresh()
            sug = autoconnect.suggest_for(s, self.fieldwatch, found, profiles.active())
            self.check_profiles()
            if not sug.empty:
                self.suggestion = sug           # offered on CAN > Connect (nothing fitting better: nothing said)
            return
        best = self.check_profiles()
        if best is not None and best.share >= profile_match.GOOD_SHARE:
            self.toast(f"This looks like {best.profile.name} ({best.matched} of {best.total} of its messages here): "
                       "Profile builder > Load it")

    def _identify_check(self, now: float):
        """A couple of seconds into a connection: what kind of machine is this? A generic profile
        for another kind is swapped for the right generic one (said in a toast). Plain 11-bit traffic
        nothing recognises gets the standard OBD-II question (a read), in case it's a car."""
        s = self.session
        if self._identify_done or now - s.started_at < IDENTIFY_SECS:
            return
        ident = autoconnect.identify(s)
        age = now - s.started_at
        if ident.protocol is None and not ident.std_only and age < IDENTIFY_UNTIL:
            return                              # nothing recognisable yet: keep listening a while
        if ident.std_only and age < IDENTIFY_SECS + 1.5:
            return                              # CANopen heartbeats come about once a second: wait for one
        self._identify_done = True
        self.identity = ident
        if self._auto_wanted and ident.protocol is not None:
            self._profile_for(ident)
        pid = autoconnect.generic_for(ident, profiles.active())
        if pid:
            self._switch_protocol(pid, ident)
            self.toast(f"{ident.text}: using {self.profile_name()}")
        if self._auto_wanted:
            self.start_auto()           # (on plain 11-bit traffic it only listens, and says why)
        elif ident.std_only and self.protocol != profiles.OBD2 and self.can_transmit and \
                self.connection.kind not in (ELM, ELM_SIM):
            self._try_obd()

    @property
    def profile_auto(self) -> bool:
        """The profile is picked for each machine (the default), not pinned to one."""
        return bool(self.settings.get("profile.auto"))

    def profile_label(self) -> str:
        """The profile in use, for a button: "Auto" before a machine is there to pick one for."""
        if not self.profile_auto:
            return self.profile_name()
        p = profiles.active()
        waiting = self.connection is None or p is None or p.id in profiles.GENERIC.values()
        return "Auto" if waiting else self.profile_name() if p.by_auto else f"Auto: {self.profile_name()}"

    def set_profile_auto(self, on: bool):
        """Pick the profile for each machine again, starting with this one; or keep the one in use."""
        self.settings.set("profile.auto", bool(on))
        if not on or self.protocol == profiles.OBD2:
            return
        if self.live and self.identity.protocol is not None:
            self._profile_for(self.identity)
        elif self.connection is None:
            self.apply_profile(profiles.GENERIC[profiles.J1939_CANOPEN])

    def _profile_for(self, ident):
        """The profile for the machine this bus is (``machine_profiles.choose``)."""
        got = machine_profiles.choose(ident.protocol, self._candidates(), profiles.present_pgns(self.session),
                                      profiles.active(), self.profile_auto)
        if got.pid is not None:
            self.apply_profile(got.pid)
        if got.text:
            self.toast(got.text)

    def remove_profile(self, p) -> bool:
        """Delete one of your own; if it was in use, the profile goes back to Auto."""
        in_use = self.settings.get("profile") == p.id
        if not machine_profiles.remove(p):
            self.toast(machine_profiles.why_not_removed(p))
            return False
        if in_use:
            self.apply_profile(profiles.GENERIC.get(self.protocol, profiles.GENERIC[profiles.J1939_CANOPEN]))
            self.set_profile_auto(True)
        self.toast(f"{p.name} deleted (its file is in the profile folder's 'older')")
        return True

    def _try_obd(self):
        """Ask Mode 01 PID 00 on the bus we're on: does a car answer? (A standard OBD-II read.)"""
        from ..core.obd import ObdClient
        session = self.session

        def work():
            client = ObdClient(session)
            try:
                return client.detect_addressing()
            finally:
                client.close()

        def done(addr):
            if addr is None or self.session is not session:
                return
            car = autoconnect.Identity(profiles.OBD2, "OBD-II vehicle")
            self._switch_protocol(profiles.GENERIC[profiles.OBD2], car)
            if self.obd_client is not None:
                self.obd_client.addressing = addr
            self.toast(f"OBD-II vehicle: using {self.profile_name()}")
        self.run_job("Checking for OBD-II", work, done, expect=3.0)

    def ask_vehicle(self) -> bool:
        """After a silent Auto-Connect (``verdict`` SILENT), with the user's yes: the standard OBD-II
        question at 500k, then 250k (``core.autoconnect.ask_vehicle``). It transmits."""
        if self.busy or self.finding:
            return False
        name = self.settings.get("can.iface") or "can0"
        if pythoncan.is_spec(name):
            self.toast("Asking the vehicle works with can0-style interfaces")
            return False
        self.disconnect(quiet=False)
        self.verdict = None

        def work():
            return autoconnect.ask_vehicle(name, progress=lambda t: self.post(lambda: setattr(self, "progress", t)))

        def done(got):
            if got.connection is None:
                self.verdict = (VERDICT_NO_ANSWER, got.why)
                self.cue("error")
                return
            self.settings.set("can.last_bitrate", got.bitrate)
            self.settings.set("can.source", SOCKETCAN)
            if self.protocol != profiles.OBD2:
                self.apply_profile(profiles.GENERIC[profiles.OBD2])
            self._connect_bitrate = got.bitrate
            self._connected(got.connection)
            if self.obd_client is not None:
                self.obd_client.addressing = got.addressing
            self.identity, self._identify_done = autoconnect.Identity(profiles.OBD2, "OBD-II vehicle"), True
        return self.run_job("Asking the vehicle", work, done, expect=8.0)

    # --- what the screens show about the connection ---
    def maybe_auto_read(self) -> bool:
        """Read the codes by themselves, once per connection, as soon as it's clear what the machine
        speaks (the Codes page and the summary call this every frame). Reads only."""
        if self._auto_read_done or not self.live or self.busy or self.finding or not self._identify_done \
                or self.auto is not None:       # one set of questions at a time: Auto's first
            return False
        self._auto_read_done = True
        again, self._codes_again = self._codes_again, False
        if self.code_count() is not None and not again:
            return False                        # already read by hand on this connection
        if self.protocol == profiles.OBD2 and (self.obd_client is None or not self.obd_client.available):
            return False                        # a car only answers questions, and listen-only can't ask
        return self.read_codes("active" if self.protocol == profiles.OBD2 else "full")

    @property
    def identifying(self) -> bool:
        return self.live and not self._identify_done

    def live_opened(self):
        """The Live page is showing: values that only come when asked (a car's, and what CANopen modules
        don't broadcast) are asked for while it is."""
        self._stream_wanted = self.protocol == profiles.OBD2 or profiles.speaks_canopen()

    def live_closed(self):
        """Left the Live page: stop the streaming it started (not while a log is recording)."""
        st = self.obd_streamer
        if self._stream_wanted and st is not None and st.running and not self.recording:
            st.stop()
        if not self.recording:
            self._stop_asking()
        self._stream_wanted = False

    def code_count(self) -> int | None:
        """Codes found by the last read on this connection (None: not read yet)."""
        if self.protocol == profiles.OBD2:
            if self.obd_codes is None:
                return None
            from ..core.obd import fold_codes
            return len(fold_codes(self.obd_codes))
        return None if self.result is None else self.result.code_count

    @property
    def codes_unsure(self) -> str:
        """Why "no codes" can't be said although nothing was found, in words ("" when it can)."""
        if self.protocol == profiles.OBD2:
            return "" if self.obd_codes or self.obd_codes is None else "No module answered when asked for its codes."
        return "" if self.result is None else self.result.unsure

    def module_count(self) -> int:
        if self.session is None:
            return 0
        if self.protocol == profiles.OBD2:
            known = set(self.obd_client.known_ecus) if self.obd_client is not None else set()
            return len(known | set(self.obd_live.sniffer.modules()))
        if self.roster is not None and self.roster.modules:
            return sum(1 for m in self.roster.modules if m.frames)
        return len(self.session.ecus) + len(self.session.canopen_nodes())

    def machine_text(self) -> str:
        """What this is, in a few words: "J1939 machine", "OBD-II vehicle", "Identifying..."."""
        if self.connection is None:
            return ""
        if self.identity.protocol is None:          # the traffic alone doesn't say ("11-bit CAN traffic"):
            p = profiles.active()                   # the profile someone picked for it does
            if p is not None and not p.replaceable:
                return p.name
        if self.identity.text:
            return self.identity.text
        if self.protocol == profiles.OBD2:
            return "OBD-II vehicle"
        return "Identifying..." if self.identifying else "Machine"

    def chain(self) -> list[tuple[str, str, str]]:
        """The connection as three links, for the lamps: (name, level, what it means).
        Adapter (plugged in?), Bus (traffic?), Machine (recognised, answering?)."""
        a = self.adapter
        if self.connection is not None and a.level in (link.OFF, link.WAIT):
            a = link.Status(link.OK, a.text, a.detail)          # connected through it, so it's there
        b = self.bus
        if self.connection is None:
            m = (link.OFF, "Not connected")
        elif self.identifying:
            m = (link.WAIT, "Working out what this machine is")
        elif self.identity.protocol or self.module_count():
            m = (link.OK, self.machine_text())
        else:
            m = (link.WAIT, "Nothing recognised on this bus yet")
        return [("Adapter", a.level, a.detail or a.text), ("Bus", b.level, b.detail or b.text),
                ("Machine", m[0], m[1])]

    # --- Auto-Connect (core.autoconnect) ---
    def manual_settings(self) -> list[str]:
        """What's been set by hand. Which way the unit is connected (cable, Bluetooth, simulator) is
        picked on the Connect page itself, so it isn't one of them."""
        return [m for m in autoconnect.manual(self.settings, self.other_port() is not None)
                if m != "not the CAN adapter"]

    def auto_connect(self):
        """The Connect page's big button: listen first (the finder, listen-only), connect at what it
        found (the busier port with two), then offer the profile that fits and the values other
        profiles know. With something set by hand, it connects with that instead."""
        if self.connection is not None or self.finding or self.busy:
            return
        self._auto_pending = True
        self.verdict = None
        self.connect()

    def for_machines(self):
        """The CAN tile is open with nothing connected: if the Car tile left its OBD-II profile, put back what
        was in use before (a machine's), or the profile that suits any machine."""
        if self.connection is not None or self.busy or self.finding or self.protocol != profiles.OBD2:
            return
        before = "" if self.profile_auto else self.settings.get("can.profile_before_car")
        if not before or profiles.find(before) is None:
            before = profiles.GENERIC[profiles.J1939_CANOPEN]
        self.apply_profile(before)

    def for_cars(self) -> bool:
        """The Car tile is open with nothing connected: the OBD-II profile. True when that's a change."""
        if self.connection is not None or self.protocol == profiles.OBD2:
            return False
        self.settings.set("can.profile_before_car", self.settings.get("profile") or "")
        self.apply_profile(profiles.GENERIC[profiles.OBD2])
        return True

    def start_over(self):
        """Leave 'couldn't connect' behind: back to the Connect page's first screen."""
        self.verdict = None
        self._auto_pending = False

    # --- Auto (core.auto): work out the machine, every step on screen ---
    @property
    def auto_running(self) -> bool:
        return self.auto is not None

    def start_auto(self, ask_anyway: bool = False) -> bool:
        """Run Auto on this connection (the Auto button does it by itself once the protocol is
        known; the Connect page can run it again). Reads only; in listen-only it only listens."""
        from ..core import auto
        session = self.session
        if session is None or self.auto is not None or self.protocol == profiles.OBD2:
            return False
        self._auto_wanted = False
        self.auto_lines, self.auto_step, self.auto_result, self.auto_report = [], None, None, ""
        scan = auto.AutoScan(session, bitrate=self.bitrate, ask_anyway=ask_anyway,
                             on_step=lambda st: self.post(lambda: self._auto_stepped(st)))
        self.auto = scan

        def work():
            machine = scan.run()
            self.post(lambda: self._auto_done(scan, session, machine))
        threading.Thread(target=work, name="auto", daemon=True).start()
        return True

    def stop_auto(self):
        if self.auto is not None:
            self.auto.stop()

    def _auto_stepped(self, st):
        self.auto_step = st
        self.auto_lines.append(st.line())

    def _auto_done(self, scan, session, machine):
        from ..core import auto
        if self.auto is scan:
            self.auto = None
        self.auto_result = machine
        if self.session is session and machine.protocol == profiles.CANOPEN and machine.modules:
            # every module it found, not just the ones that had spoken up before it asked
            self.identity = dataclasses.replace(self.identity, text=machine.protocol_text)
        try:
            self.auto_report = auto.save_report(machine)
            self.auto_lines.append(f"   Report saved: {self.auto_report}")
        except OSError as e:
            self.auto_lines.append(f"!! Couldn't save the report: {e}")
        if self.session is not session:
            return
        doc = machine.profile_doc()
        active = profiles.active()
        path = None
        if doc is not None:
            try:
                path = machine_profiles.save(machine)       # one per machine: this run brings it up to date
            except (OSError, profiles.ProfileError) as e:
                self.auto_lines.append(f"!! The PDO layout couldn't be saved as a profile: {e}")
        if doc is not None and (active is None or active.replaceable):
            if path is not None:
                self.apply_profile(os.path.splitext(os.path.basename(path))[0])
                self.auto_lines.append(f"OK Using the nodes' own PDO layout: {self.profile_name()}")
        elif doc is not None:
            if path is not None and active.extends == os.path.splitext(os.path.basename(path))[0]:
                self.apply_profile(active.id)               # yours is built on it: take in what's new
            self.auto_lines.append(f"   Kept {self.profile_name()} (picked for this machine); "
                                   "the nodes' PDO layout is in the report")
        auto.keep_devices(machine)
        if self.result is not None and any(m.answered for m in machine.modules):
            # the codes were read before Auto knew these modules: read them again, now they can be asked
            self._auto_read_done, self._codes_again = False, True

    def connect_by_hand(self):
        self._auto_pending = False
        self.connect()

    def auto_reset(self):
        source = self.settings.get("can.source")
        autoconnect.reset(self.settings)
        self.settings.set("can.source", source)        # cable / Bluetooth / simulator stays as picked
        self.toast("Back to Auto-Connect: it listens first, then finds the bitrate and the bus")

    @staticmethod
    def can_name(sig) -> bool:
        """A value from the bus a profile can hold (a J1939 or 11-bit signal, or a value asked for
        over SDO, a profile's "reads"): not a car's OBD-II value (those have the standard's names)."""
        from ..j1939.signals import Signal
        return isinstance(sig, Signal)

    def name_value(self, sig, name: str) -> str | None:
        """Give a value on the bus a name (Live > More... > Name): saved into the profile in use, or a
        profile on top of it (``observed.save_entries``: the same place replaces what was there), so
        Live, logs and reports use it from now on. The path written, or None (said why)."""
        from ..core import suggest
        name = " ".join(name.split())
        if not name:
            self.toast("No name given: nothing saved")
            return None
        if not self.can_name(sig):
            self.toast("Only values heard on the bus can be named here")
            return None
        entry = {**(suggest.read_doc(sig) if sig.read else suggest.signal_doc(sig)), "name": name}
        path = self._save_signal(entry, "the name")
        if path:
            self.toast(f"'{sig.name}' is now '{name}', in profile '{self.profile_name()}'")
        return path

    @classmethod
    def can_scale(cls, sig) -> bool:
        """A value whose unit and scale can be set here: a nameable number (not text, an on/off
        bit or a list of states)."""
        return cls.can_name(sig) and not sig.is_text and not sig.enum and sig.bits != 1

    def scale_value(self, sig, unit: str, scale: float, offset: float = 0.0) -> str | None:
        """Give a value on the bus its unit and scale (Live > Group > Unit and scale): reads as
        raw x scale + offset from now on, saved like ``name_value``. The path written, or None."""
        if not self.can_scale(sig):
            self.toast("Only a number heard on the bus can be scaled here")
            return None
        from ..core import labeling, suggest
        unit = " ".join(unit.split())
        entry = {**(suggest.read_doc(sig) if sig.read else suggest.signal_doc(sig)), "unit": unit, "scale": scale,
                 "offset": offset, "decimals": labeling.decimals_for(scale)}
        for k in ("low", "high"):            # a normal range in the old units means nothing now
            entry.pop(k, None)
        if not unit:
            entry.pop("unit", None)
        path = self._save_signal(entry, "the scale")
        if path:
            self.toast(f"'{sig.name}' now reads raw x {labeling.scale_text(scale, offset)} {unit}".rstrip()
                       + f", in profile '{self.profile_name()}'")
        return path

    def state_value(self, sig, state: str, above: float = 0.0) -> str | None:
        """What the machine is doing while this value reads above ``above`` (Live > Group): a
        saved log's states come from it (``core.capture_states``); an empty state takes it away."""
        if not self.can_scale(sig):
            self.toast("Only a number heard on the bus can say what the machine is doing")
            return None
        from ..core import suggest
        entry = suggest.read_doc(sig) if sig.read else suggest.signal_doc(sig)
        entry.pop("state", None)
        entry.pop("state_above", None)
        state = " ".join(state.split())
        if state:
            entry["state"] = state
            if above:
                entry["state_above"] = above
        path = self._save_signal(entry, "the state")
        if path:
            self.toast(f"A log now counts '{state}' while '{sig.name}' is above {above:g}" if state
                       else f"'{sig.name}' no longer marks a state")
        return path

    def _save_signal(self, entry: dict, what: str) -> str | None:
        """A signal entry, or a "reads" one (it has a node), into the profile in use or one on top."""
        entry.pop("observed", None)
        proto = self.protocol if self.protocol in profiles.GENERIC else profiles.J1939
        read = "node" in entry
        try:
            path = observed.save_entries([] if read else [entry], profiles.active(), protocol=proto,
                                         source="named on the handheld", reads=[entry] if read else None)
        except (OSError, profiles.ProfileError) as e:
            self.toast(f"Couldn't save {what}: {e}")
            return None
        self.apply_profile(os.path.splitext(os.path.basename(path))[0])
        return path

    def label_bytes(self, can_id: int, extended: bool, start: int, length: int, big_endian: bool,
                    name: str, bit: int | None = None) -> str | None:
        """Name bytes nothing decodes yet (Bus > CAN IDs > Select): a new value in the profile in
        use, or one on top, so Live shows it; its unit and scale are set there (Group > Unit and
        scale). The path written, or None (said why)."""
        from ..j1939.ids import parse_id
        name = " ".join(name.split())
        if not name:
            self.toast("No name given: nothing saved")
            return None
        entry: dict = {"name": name, "start": start, "length": length, "group": "My labels", "decimals": 0}
        if bit is not None:                 # one bit: a switch, Off / On
            entry = {"name": name, "start": start, "bit": bit, "bits": 1, "enum": {"0": "Off", "1": "On"},
                     "group": "My labels"}
        if extended:
            jid = parse_id(can_id)
            entry.update(pgn=f"0x{jid.pgn:04X}", sa=f"0x{jid.sa:02X}")
        else:
            entry.update(id=f"0x{can_id:03X}", na_check=False)
        if length > 1 and big_endian:
            entry["order"] = "big"
        path = self._save_signal(entry, "the value")
        if path:
            self.toast(f"'{name}' is in Live now (Group > Unit and scale sets its unit), in profile "
                       f"'{self.profile_name()}'")
        return path

    @staticmethod
    def can_name_module(src) -> bool:
        """A module a profile can name: a J1939 address or a CANopen node (not a plain 11-bit ID)."""
        from ..core import canopen as cop
        return isinstance(src, int) and (0 <= src <= 0xFD or cop.is_node(src))

    def name_module(self, src: int, name: str) -> str | None:
        """Name a module (Live > Group > Name module, grouped by controller): saved in the profile in
        use or one on top of it, so every screen, log and report calls it that. An empty name gives
        it back the name it had. The path written, or None (said why)."""
        from ..core import canopen as cop
        if not self.can_name_module(src):
            self.toast("Only a J1939 address or a CANopen node can be named")
            return None
        old = cop.source_name(src)
        proto = self.protocol if self.protocol in profiles.GENERIC else profiles.J1939
        try:
            path = observed.save_module_name(src, name, profiles.active(), protocol=proto)
        except (OSError, ValueError, profiles.ProfileError) as e:
            self.toast(f"Couldn't save the name: {e}")
            return None
        self.apply_profile(os.path.splitext(os.path.basename(path))[0])
        self.toast(f"'{old}' is now '{cop.source_name(src)}', in profile '{self.profile_name()}'")
        return path

    def add_borrowed(self, entries: list, froms: list) -> str | None:
        """Add values other profiles know to the profile in use (or a profile on top of it). The
        path written, or None (said why)."""
        proto = self.protocol if self.protocol in profiles.GENERIC else profiles.J1939
        try:
            path = observed.save_entries(entries, profiles.active(), protocol=proto,
                                         source="borrowed from " + ", ".join(froms))
        except (OSError, profiles.ProfileError) as e:
            self.toast(f"Couldn't save the profile: {e}")
            return None
        self.apply_profile(os.path.splitext(os.path.basename(path))[0])
        self.toast(f"Added {len(entries)} value(s) to '{self.profile_name()}': Live shows them now")
        return path

    def _candidates(self) -> list:
        """The profiles on the unit worth comparing with this bus: the same kind of machine, and the
        simulator's only with the simulator."""
        found = profiles.arrange(profiles.available_profiles()[0])
        if self.connection is None or self.connection.kind not in SIMULATORS:
            found = [p for p in found if not p.id.startswith("sim-")]
        kind = self.identity.protocol or (profiles.OBD2 if self.protocol == profiles.OBD2 else None)
        return autoconnect.same_kind(found, kind)

    def check_profiles(self):
        """Rank the known profiles against the bus now (``profile_matches``); the best one that
        fits better than the profile in use, or None."""
        if self.session is None:
            return None
        found = self._candidates()
        self.profile_matches = profile_match.similar(found, profiles.present_pgns(self.session))
        return profile_match.better_than_active(self.profile_matches, profiles.active())

    def frames_per_second(self) -> float:
        s = self.session
        if s is None:
            return 0.0
        now = time.time()
        prev = getattr(self, "_fps_mark", None)
        if prev is None or now - prev[0] >= 1.0:
            if prev is not None:
                self._fps = (s.rx_count - prev[1]) / (now - prev[0])
            self._fps_mark = (now, s.rx_count)
        return getattr(self, "_fps", 0.0)

    @property
    def fps_known(self) -> bool:
        """``frames_per_second`` has counted a whole second yet (before that it says 0)."""
        return hasattr(self, "_fps")

    @property
    def unsaved(self) -> bool:
        """A log is recording or stopped but not saved (closing will save it)."""
        return self.capture.state in (cap.RECORDING, cap.STOPPED)

    def shutdown(self, save: bool = True):
        """Leave things tidy: stop the finder, stop a recording and save it (so switching UIs or
        powering off never leaves an unsaved log behind), close the bus. If saving fails the log
        stays a pending capture, which either UI offers to recover on its next start."""
        self.stop_finder()
        self.remote_stop()
        if self.recording:
            self.capture.stop()
        if save and self.capture.state == cap.STOPPED:
            try:
                self.last_saved = self.capture.save(system=self.units)
            except Exception:
                traceback.print_exc()
        conn = self.connection
        iface = str(getattr(conn.session.backend, "channel", "") or "") \
            if conn is not None and conn.kind == SOCKETCAN else ""
        self.disconnect(quiet=False)
        if iface and not pythoncan.is_spec(iface):
            interfaces.go_quiet(iface)      # before exiting (a background thread could be cut off)
        self.hub.stop()
        self.uploads.stop()
        self._stop_pps()

    def pending_captures(self) -> list[str]:
        return cap.pending_captures()
