# Architecture

How CANopener's software is built: the layers and the rules that keep them apart, how sending is
gated, the threading model, and how each part maps onto the handheld ([DESIGN.md](DESIGN.md)).
Dev setup and the profile format are in [DEVELOPING.md](DEVELOPING.md).

## Layers

```
┌──────────────────────────────────────────────────────────────────────────┐
│ Front-ends                                                               │
│   gui/  desktop (Qt)     cli.py  terminal / SSH     device/  handheld    │
│                                                              (Pygame)    │
└───────────────▲──────────────────────────▲───────────────────────────────┘
                │ reads state, calls scans │
┌───────────────┴──────────────────────────┴───────────────────────────────┐
│ core/   Session (rx thread, state, recording) · scans · OBD/UDS/CANopen  │
│         clients · live data · capture · profiles · settings · transmit   │
│         · interfaces · link status · measurements · installed options    │
│         · uploads                                                        │
└───────────────▲──────────────────────────────────────────────────────────┘
                │ CanFrame in / out
┌───────────────┴──────────────────┐   ┌───────────────────────────────────┐
│ can/  backends: SocketCAN,       │   │ pure protocol libraries:          │
│       python-can (opt.), virtual,│   │ j1939/  obd/  uds/  canopen/      │
│       replay, ELM327 (Bluetooth  │   │ (IDs, codes, transport, signals)  │
│       OBD); candump read/write   │   │                                   │
└──────────────────────────────────┘   └───────────────────────────────────┘
  serialline/  serial ports (pyserial, opt.), reader threads, serial.log: a console port's bytes
                ▲
          sim/  simulated machine, car and battery truck (another user of the same bus)
```

Rules that keep it reusable:

* **`j1939/`, `obd/`, `uds/`, `canopen/`, `can/` and `serialline/` never import from `core/`, `gui/` or `sim/`.** They are
  plain protocol libraries with no state beyond lookup tables (`obd/` = OBD-II J1979 + ISO-TP,
  `uds/` = UDS ISO 14229; both reuse the ISO-TP reassembler and carry no OEM identifiers). Their
  live clients (`core/obd.py`, `core/uds.py`, `core/canopen.py`) drive a `Session` the same way
  `scan.py` does.
* **`core/` never imports a UI toolkit.** Everything a screen needs (fault-code rows, lamp status,
  latest values, per-ECU stats, raw frames since sequence N) is a thread-safe method on `Session`
  or a dataclass from `scan`.
* **Front-ends hold no protocol logic.** The Qt app and the Pygame handheld call the same
  `scan.run_preset()`, `session.current_lamps()`, `session.latest_for(pgn)`, `core/live.py` and
  `core/capture.py`, so a fix in core reaches all three front-ends.
* **Few dependencies, and optional ones loaded late.** Below `gui/` and `device/` it's the standard
  library, plus two optional extras imported only when used: python-can (`can/pythoncan.py`, an
  adapter Linux can't show as can0) and pyserial (`serialline/port.py`, a serial line). A new one
  needs a compelling reason and a library that rarely needs patching. That keeps the Pi image
  small and boot fast.

## Plugins

`canopener/plugins.py` loads packages registered under the `canopener.plugins` entry point.
They can add GUI tabs / menus (`register_gui(api)`, see `PluginApi` in `gui/main_window.py`),
CLI commands (`register_cli`) and profile folders (`profile_dirs`). Two `Session` hooks exist for
them: `add_listener(fn)` (every received frame, on the receive thread) and `send_frame(frame)`
(any 11/29-bit frame; refused in listen-only). This is how OEM-specific and bidirectional tools
live in separate, private packages while this repository stays generic. On the handheld,
`register_device(api)` adds a mode (a home-screen tile and its screens; `device/modes.py`). Keep a
plugin's logic in Qt- and Pygame-free modules with a thin view per front-end, so both can share it.
A plugin can also add somewhere for saved captures to go: `core.upload.register_uploader`
(or `PluginApi.register_uploader`), next to the built-in HTTPS uploader.

**Bundled plugins** (`canopener/addons/`, `plugins.BUNDLED`) ship in this repository but load only
when switched on (`plugins.bundled`). The Zapi console mode (`addons/zapi_console/`) is the first:
`console.Console` (listening, message joining, analysis; no UI toolkit) under a handheld mode and
a desktop tab. While it listens it sets the context's `serial` to its `Sniffer`, which both Log
tools pass to `Capture.start(serial=...)`.

### Captures leaving the unit

`core/capture.py` keeps the machine details (`machine`, `question`) in `capture.json`, and
`core/capture_readme.py` rewrites `README.md` with it from the capture's state alone, so it's cheap
on every change. At save, `capture_report` adds what it can only learn from the log:
`traffic.csv` and `meta["bus"]` (identity heard, senders, undecoded streams, from `core/identity.py`,
which also suggests machine details from a live `Session`).

`core/upload.py` zips a saved folder, keeps per-capture state in its `upload.json` and the queue in
`~/.config/canopener/upload-queue.json`, and sends one capture at a time on its own thread with a
growing back-off. `core/upload_github.py` commits a capture to a private GitHub repository with
the device's GitHub sign-in (Git Data API: blobs, tree, commit, ref). The built-in `HttpUploader` speaks the small chunked API of
`deploy/upload-server/server.py` (standard library, one file; API and setup in its README). Parts
are resumable: creating the same upload again returns the parts the server already has. Both UIs
poll `UploadQueue.status()`; the desktop starts the thread in `MainWindow`, the handheld in
`device/app.py` (`DeviceContext.start_uploads`).

### Install identity, team access, the startup check

`core/install.py` owns the install's ID (`device-id`, random, made once) and its readable serial
(`CO-XXXX-XXXX`, Crockford base 32 of the first 40 bits; the upload server's `serial()` works it
out the same way: keep the two alike). Beside the ID is a salted fingerprint of `/etc/machine-id`;
when it no longer matches (the config folder was copied to another computer) a new ID is made.
`upload.device_id()` is the same ID.

`core/team.py` is team access, the app's side of the server's `/api/team` (its `Team` class):
joining with an invite link or a request, checking in, and installing the team plugin from the
server's zip (unpacked to `~/.local/share/canopener/team-plugin`, `pip install -e`, like
`plugin_repos`). The install's key is made here and only its hash reaches the server; requests
carry `X-Install` / `X-Machine` beside it. State is `team.json` (mode 600), valid only for the
install ID it names, so a copied folder carries nothing. A check that finds the install revoked,
unknown or on another computer removes the plugin without asking (and retries a failed `pip
uninstall` at the next one); a newer build is only reported, except the first install. `Admin`
and `make_bundle` are the owner's side (`canopener-cli team-admin`). The server also serves the owner's
side as a web page, `GET /admin` (`ADMIN_PAGE` / `ADMIN_JS` / `ADMIN_CSS` in `server.py`, strict CSP,
the admin token in `sessionStorage` sent as a Bearer header to the same `/api/team` calls).

`core/startup_check.py` is what a front-end runs in the background at start: team access always,
then (when the user's startup update check is on, the default) `updates.check()` and
`plugin_repos.check()` per GitHub source. `Found` says what's newer; `apply()` installs it only
after the user says yes (`gui/update_dialog.FoundDialog`). The desktop also re-runs the team part
hourly when `team.due()`; the handheld runs only the team part at start (`device/app._team_check`),
and **System > Software > Team access** (`device/screens/settings.py`) asks, checks, installs and leaves.

### Transmitting (confirm-first)

`core/transmit.py` is the place to send arbitrary frames on purpose. A `Transmitter` wraps a
`Session` with a gate (off by default, never sends in listen-only) and a log of every attempt; the
UI (`gui/transmit_dialog.py`) shows the exact CAN ID, bytes and destination and asks before each
send. Sendable actions are `TransmitAction`s in a registry: the repo ships generic, publicly
documented ones (a J1939 Request, a raw frame, a UDS request). A plugin adds its own — including
OEM commands that change a machine — with `register_action` (or
`PluginApi.register_transmit_action` from `register_gui`); they then appear in the same
confirm-first window.

The standard commands have their own paths: OBD-II Mode 04 (clear codes) and Mode 08 (on-board
tests) are `ObdClient.clear_dtcs` / `run_control_test` in `core/obd.py`; UDS
ClearDiagnosticInformation / ECUReset are `UdsClient.clear_dtcs` / `ecu_reset` in `core/uds.py`.
J1939 code clears (DM11 active, DM3 stored: a Request for that PGN, to every module or one, which
answers with an ACK / NACK) are `core/j1939_clear.py`. The DPF regeneration request (CM1's
regeneration force / inhibit switch, SPNs 3696 / 3695, held a few seconds from the tool's address,
then DPFC1 watched for the answer) is `core/dpf.py`, with the plain-words DPF status. Front-ends
confirm before calling any of them (the warning texts are `core.obd.CLEAR_WARNING`,
`j1939_clear.warning()` and `dpf.warning()`, shared by every front-end), and the simulator answers
DM11 / DM3 like a real ECU and regenerates on CM1 when nothing inhibits it.

### OBD-II

`obd/` is the protocol: ISO-TP (11- and 29-bit `Addressing`, segmenting and reassembly), every
public Mode 01/02 PID (`pids.py`, with multi-value and text PIDs, and Live Data groups), readiness
monitor decode (`readiness.py`), Mode 06 test results with the unit/scaling table (`monitors.py`),
Mode 09 info, DTC text (`dtc.py` over the obdex code book, `codebook.py`), VIN decode (`vin.py`,
NHTSA's maker table), OBD on UDS (`onuds.py`, SAE J1979-2) and code -> sensor PID links
(`dtc_pids.py`, the OBD-II counterpart of `core/code_live.py`'s J1939 and CANopen groups).

`obd/sniffer.py` decodes OBD-II *passively* from frames, the way `Session.feed` does J1939: it
follows any tester's requests and the ECUs' answers and keeps the latest values, codes, readiness,
freeze frame, info, test results and an event timeline. That one decode path serves the live view
(`core.live.ObdLiveData`, rows shaped like J1939 signals so `gui/tab_live.py` shows either), a
decoded log file, and the capture report. Polling only puts requests on the bus; whatever answers
(to this app or another scan tool) is decoded the same way. `core/obd.py`'s `ObdClient` sends
functional requests and keeps every ECU's answer (keyed by response ID), detects the addressing,
and polls live data with physical requests. `sim/obd.py` is a car (ECM + TCM, plus ABS, airbag,
steering and a KWP2000 body module) that answers all of it, on 11- or 29-bit IDs, or on OBD on
UDS (`obd-sim` channel `uds`, Bluetooth `sim:uds`).

### The whole-car scan

`core/carscan.py`'s `CarScan.run()` (a worker thread; both front-ends and `canopener-cli car`)
asks the emissions modules the standard way (classic J1979, else J1979-2), decodes the VIN
offline, then asks "are you there" (UDS TesterPresent) at the addresses the **vehicle library**
lists for the make (`core/vehicles.py`, `canopener/vehicles/*.json`: drafted from opendbc by
`scripts/gen_vehicles.py`, every entry with its source and `"sure"`) plus the standard engine and
transmission addresses; `full` asks every 11-bit and 29-bit normal-fixed address too. On a CAN
adapter the probes go out as a burst (`core.uds.probe_many`, a few ms apart; the backend hears
every answer), re-asking one by one only where two targets share an answer ID; on an ELM adapter
they go one at a time. Each module that answers is asked what it is (UDS F18x/F19x, KWP2000
ReadEcuIdentification) and for its codes (UDS 19 02, else KWP2000 18), and its kind is named:
sure only when the module said it, otherwise a guess with the reason (`Module.kind_why`). Every
step is a `Step` the screens list as it happens; `CarReport.lines()` is the saved report
(`~/canopener/car/`). `read_snapshot` (UDS 19 04), `clear` (UDS 14 FF FF FF, KWP2000 14 FF 00) and
`clear_all` run only when a front-end has confirmed.

The protocol pieces are in `uds/` (no `core/` imports): `target.py` (`Target`: request / answer
IDs, 11-bit, 29-bit normal-fixed 18DA, extended address), `kwp.py` (KWP2000 on CAN: services,
ECU identification options), `dtc.py` (UDS DTC status words, snapshot records and their DIDs in
words) and `watch.py` (`ToolWatch`: a passive decoder of any tester's requests and answers, which
the capture report uses to say what a recorded scan tool asked). `obd/codebook.py` serves the obdex
titles (loaded on first use) and the full help (loaded only when asked).

**Extended live data** (`core/obdb.py`): OBDb signalsets read in OBDb's own format, unchanged
(the schema is `signals.json` in github.com/OBDb/.schemas; the module's docstring says how each
field is used, and where it follows our reading because OBDb's files don't say). They come from the
user's folder (`~/.config/canopener/obdb/`: single files, or a model's `signalsets/v3` folder with
its year files and LICENSE) or a plugin's (`obdb_dirs()`). Not shipped in this repo today
(CC BY-SA: OBDb's files may ship unchanged and kept apart, never edited or merged into our data;
CLAUDE.md has the rule). `pick()` chooses one for the scanned make (or the user's `car.extended`
choice) and `load(path, year)` the year's file; `for_year()` drops OBDb's still-checked commands
(`dbg`, `dbgfilter`) and K-line ones. The commands (OBDb's format only has reads: services 01, 21,
22) are polled by `core/obd_stream.py`, each at its own `freq`, through `obdb.ask()` (its
`din` / `dout` session, a longer `tmo` wait, `fcm1` flow control on an ELM adapter), and decoded
passively by `obdb.Decoder` with the synthetics, feeding `ObdLiveData.use_obdb` rows keyed
`OBDB:<id>`. `scripts/obdb_conformance.py` decodes an OBDb model repository's own test cases
(`tests/test_cases/<year>/commands/*.yaml`) with this code and compares: all 7,491 values for the
Toyota Sienna, Subaru Impreza and Chevrolet Silverado 2500 match (2026-12-09).

**Our own corrections** (`apply_ours()`, run by `load(path, year)` once the year is known): a file
of ours with the signalset's name, in OBDb's format, from `ours_dirs()` (the user's
`~/.config/canopener/obdb-ours/` over the shipped `canopener/obdb_ours/`). Every command in it has a
`filter` (the years it's for) and a `source` (our capture and what showed it). With signals it
replaces OBDb's command for those years (matched by what goes on the wire: module, answer ID,
request); with `"signals": []` OBDb's is left out for those years; `"confirmed"` entries mark OBDb
commands our captures checked, so `is_debug()` is false for those years (`Command.confirmed_years`).
`Signalset.ours` lists what changed, and the car scan reports it as a step. Our signals carry
`source`. These are our findings (our captures, worded by us), not OBDb data, so they ship in this
repo; being in OBDb's format, they can be offered upstream as they are.

**What a car broadcasts** (`core/car_bus.py`, `canopener/car_bus/*.json`): values on the car's CAN bus
that nobody has to ask for, for models we've worked out ourselves; the VIN picks the file, and each
value names what it was checked against. `ObdLiveData.use_bus` shows them under *Heard on the bus*; an
OBD adapter hears them in short slots between questions (`ObdStreamer.listen`, `ElmBackend.listen`),
a CAN adapter hears them anyway. To add a model: record its bus beside its own OBD-II answers, and
keep only what agrees.

**Streaming them** (`core/obd_stream.py`): a signalset covers a model's whole run of years and
engines, so most cars refuse much of it. A command refused as not supported (7F 11 / 12 / 31) is
dropped; one unanswered three times running is asked once a minute; a module that answers nothing
(another year's address) gets one probe a minute. OBDb commands get as long each round as the
standard PIDs took, longest-waiting first; picked values come first, and with only picks on screen
the rest are asked one a round. `not_asked()` says which and why (the handheld lists it under the
scan's steps, the desktop beside the readings a second). **Per car** (`core/car_memory.py`): what a
car refused, its silent modules and the commands it answered are kept by VIN
(`~/.config/canopener/cars/`), recalled when it's scanned again (`ObdStreamer.recall`: refusals not
asked, silent modules probed, known answers first) and forgotten on request (handheld: **Scan >
More...**; desktop: **Vehicle Scan**). A round's OBDb commands go module by module
(`_by_module`): each switch costs an ELM adapter a header, flow-control and sometimes protocol
change, which on the 2013 Silverado outnumbered the requests.

The ELM backend switches between 11- and 29-bit IDs by moving to the partner protocol (ATSP 6<->7,
8<->9), and where a module answers on an ID other than request + 8 (GM's 0x241 -> 0x641, say) it
sets the flow-control header (ATFCSH / ATFCSD / ATFCSM1) so multi-frame answers still arrive.

### Bluetooth OBD adapters (ELM327)

An ELM327 is a scan tool spoken to in text, not a CAN interface. `can/elm327.py`'s `ElmBackend`
makes one look like a bus anyway, so `ObdClient`, `UdsClient`, live data, captures and the Log tool
run unchanged: `send()` takes the single-frame ISO-TP requests the clients build, sets the
adapter's header (`ATSH`, `ATCP`) and receive filter (`ATCRA` / `ATAR`), and sends the payload as
hex; every reply line (headers on) becomes a received `CanFrame`. Flow control frames from the
clients are dropped (the adapter does its own); multi-frame requests, non-ISO-TP frames and
anything on the wrong ID width raise `ElmError` (an `OSError`, so `Session.send_frame` reports it
in `health.tx_error`). `answers_only = True` tells `core.link` to word the lamps for it, and
`ObdClient.detect_addressing` to use the protocol the adapter found. Speed: a single-PID request
to one module ends with the response-count digit (`010C1`) so the adapter returns at the first
answer; clear / test / reset requests raise the adapter timeout (`ATSTFF`) for 'response pending'.
Timestamps are host-side. Streams: `AF_BLUETOOTH` RFCOMM (Classic SPP), TCP (Wi-Fi dongles) or a
serial device, all standard library. `sim/elm.py` speaks the adapter's text protocol over a
socket pair in front of `sim/obd.py` (or `sim/machine.py` for J1939), so tests and `--sim`
exercise the real backend.

* **Non-CAN cars** (J1850 PWM / VPW, ISO 9141-2, KWP2000, ATDPN 1-5): `obd/noncan.py` turns each
  request's messages (3-byte header, check byte, codes three per message with no count, Mode 09 in
  numbered 4-byte pieces) into the answer a CAN module would give, and the backend delivers it as
  ISO-TP frames on stand-in IDs (the engine range 0x10-0x17 on 0x7E8, transmissions 0x18-0x1F
  on 0x7E9; `module_label()` names the real address for `ObdClient.ecu_label`). UDS is refused
  there. Mode 06 comes in an older layout (one test per message, the maker's test numbers):
  `legacy_test_results()` reads it outside the frame path and `obd.monitors.decode_legacy` decodes
  it raw, so `ObdClient.read_test_results` works the same on both.
* **J1939** (protocol A, chosen explicitly, never by the automatic search): a thread runs `ATMA`
  and feeds every frame to the session like a wired bus (`answers_only` is off); any command
  pauses it (`_paused`), so J1939 Requests and TP flow control go out raw (`ATCAF0`) in between.
  Other frames are refused. Listen-only is honoured.
* **Probe and console** (`can/elm_probe.py`, `console_refusal`): what an adapter can do, and
  adapter-only commands typed by hand (nothing that reaches the vehicle, rewrites the adapter's
  stored settings or serial speed).
* **What changed, and observed profiles** (`core/changes.py`, `core/observed.py`): `changes.analyze`
  cuts a capture into phases (its timestamps) and each stream into fields (a 16-bit value where two
  bytes carry into each other, bytes, and single bits of bytes that hold few values), classes each
  (constant / counter / noise / switch / value), ranks what differs between two phases
  (`Report.changes`) and finds unnamed values that move with a named one (`Report.relations`, a
  straight-line fit over half-second slots, which also gives the scale). `observed` turns picked
  fields into profile `signals` entries with an `"observed"` note each (evidence, how sure) and
  saves an ordinary profile; the loader ignores the extra keys. Screens: `device/screens/discover.py`;
  CLI `changes`. Housekeeping traffic (`changes.is_housekeeping`) is never listed.
* **Live fields** (`core/fieldwatch.py`): `FieldWatch`, fed every frame by a session listener the
  handheld adds on connect (`ctx.fieldwatch`). It keeps two minutes of payloads per stream (every
  change, else 20 a second), the change times of every byte and bit (cheap `last_change` /
  `recent_changes` for "moving now"), and `refresh` re-judges every field over the whole window
  with `changes._stream` (on its own thread via `refresh_soon`). `plausible` says a field could be
  a control's own signal: not a bit of a byte that moves like a number, half of a 16-bit number,
  a counter or noise.
* **Where a value sits** (`core/places.py`): the short text for a field's place (`b3`, `w2le`, `b3.5`, `b4.1:7`,
  `m3.4:13`), reading it, its words and its profile keys, in one place. `numbers` finds the numbers whole bytes
  miss: a number's lowest bit flips most and the higher ones less and less, and where the upper part steps by
  one the lower part has to wrap round (`_wraps`), which tells one number from two side by side. On the F-550
  (capture f550-20261228) it reads 22 of the 24 confirmed values that moved. `changes._stream` uses it.
* **What follows a control** (`core/follow.py`): `judge` takes payloads and `Cue` windows (told to act, told to let go)
  and gives the bits, and numbers, that were one thing in every rest and another in every hold. Chance is the
  enemy: on a parked F-550 with nobody touching anything about 27 bits differ between any 3 s and the next 4;
  0.01 follow two cued rounds that include letting go. `positions` does it for a switch with several.
* **Guided Profile Builder** (`core/guide.py`, `device/screens/guide.py`, `gui/guide_dialog.py`): a state machine over a
  script of `Step`s (waiting / quiet / rest / do / letgo / look / result), fed frames by a session
  listener and time by the screen. A control is asked for `ROUNDS` times (`ROUNDS_MOST` while that still narrows it
  down); after each let-go `follow.judge` runs over the `FieldWatch`'s samples (`_round_over`), and `_followers`
  offers what is left: the kind the step expects first, then what hardly ever moved outside the step
  (`FieldWatch.ever_moved`; `RESTLESS` drops a switch), then the first to move. The top one is ticked. A let-go lasts until a
  warning the control raised clears. Steps marked `once`, and steps where nothing followed, go through
  `changes.analyze` instead (`_loose`: fields `FieldWatch.plausible` allows that didn't change in a hands-off
  stretch), and there the live pick counts changes and ticks a clear winner. The screen records an ordinary log and
  turns the steps into its timestamps, and writes `Guide.summary()` (each attempt: offered, kept, warnings) into
  `capture.json` as `meta["guide"]`, which the capture README renders. Steps with the same `axis` are one control's
  two directions: a value kept for one is offered again (`Offer.mirror`) for the other, and keeping it merges them
  (`_merge_axis`: signed when the held raw values sit either side of half way from a rest at 0). On a car through an
  OBD adapter `DeviceContext.hear_bus` keeps it listening (`obd_stream.BusListener`), and CANopen's fixed IDs mean
  nothing there (`changes.is_housekeeping`, `maybe_canopen`).
  `feed` also tracks the machine's warnings (CANopen EMCY per node, single-frame J1939 DM1 per
  address): those raised while a step is held are reported with it, CANopen ones become
  `emcy_names()` for the profile, and `begin` waits in `SETTLE` until they clear (at most
  `SETTLE_MAX`). Housekeeping streams (NMT, SYNC / EMCY, SDO, heartbeat; J1939 requests, TP, DM1)
  are never offered. `STAGE_NOTES` say what each stage expects (interlocks included).
* **Auto-Connect** (`core/autoconnect.py`): `manual(settings)` says what's set by hand (then the
  big button connects with that); otherwise the front-end runs the listen-only signal finder,
  connects at what it found, and a few seconds in `suggest_for` offers the profile that fits better
  than the one in use (`core.profile_match`) and the borrowed values beyond it. Interfaces stay
  quiet when not connected: Auto never trusts an interface already up (it listens first), and
  disconnecting runs `interfaces.go_quiet` (down, only where that needs no password); the Pi
  launcher leaves `can0` down unless `CANOPENER_BITRATE` is set, and then brings it up listen-only.
* **Auto** (`core/auto.py`): after Auto-Connect has connected and the protocol is known, `AutoScan`
  asks the machine itself, on a worker thread: CANopen nodes (heartbeats, then an SDO sweep of
  1-127 once the bus is known to be CANopen: a heartbeat, or `CanopenSniffer.proof`, its modules reading each
  other's objects on whatever IDs), each node's identity, TPDO and RPDO maps
  (`CanopenClient.read_pdos`) and 0x1003 history; J1939 Address Claim / Component ID / Software ID
  Requests. Every action is a `Step` (`on_step`), the result a `Machine`: modules, who sends and
  consumes each 11-bit ID (`IdInfo.sure` False = a best guess), the PDO maps as profile signal
  entries (`profile_doc`) and `report_lines` (saved by `save_report` to `~/canopener/auto/`).
  Device knowledge comes from `core/devices.py` (`canopener/devices/*.json`, then
  `~/.config/canopener/devices/`): fault text (`Device.fault`, put on the Codes screen per node
  through `canopen.NODE_FAULTS` by `devices.assign` or a profile's `"devices"`), object names and
  scales, matching by vendor ID, product code, hardware version (0x1009: which Zapi it is; texts are
  also tried at sub-index 1, `CanopenClient.read_identity`) or device name, how a 0x1003 entry is laid out
  (`Device.history`: Zapi's alarm number and a count, or a display keeping the machine's log) and `receives` / `sends` layouts (a display's PDO1_RX, from its manual) that Auto places on
  the ID carrying that PDO. `scripts/devices_from_manual.py` drafts entries from a manual's text.
  `core/roles.py` decides which job each motor controller does (traction, hydraulics) from weighted
  clues that don't depend on each other, each with its reason (`Clue`, `decide`): the library's `"role"`,
  how the motor speeds move together or apart over the session (`compare`), Zapi's node numbers.
  `"live"` names a device's measurements: Auto asks for each once, the ones that answer become the
  profile's `"reads"` (`Signal.read`, `canopen.READS`), and `core/sdo_stream.py` asks for them in turn
  while Live data is open, inside a share of the bitrate and around the machine's own SDO questions
  (`allowed`, `Manners`). `LiveData` decodes the answers from the frames, so a log replays them.
  `core/learn.py` compares those answers with the nodes' own broadcasts of the same moment (`match`) and names the
  place where they agree in every controller of the maker, with `luck`: how often made-up answers of the same size
  match as well, measured on the same traffic each time. `fits` drops a library `"sends"` layout that contradicts the
  node's own answer. Finds are kept per vendor, hardware and software (`~/.config/canopener/learned/layouts.json`) and lose
  their `?` on a second day. Checked on two recorded trucks (a Hyster-Yale rider and a Yale NR045).
  `core/classify.py` guesses a module's kind (`Kind`, never `sure` unless a CiA device type said it):
  from identity (device type, names), J1939 address / function, and the data's shape
  (`from_traffic`: BMS cell voltages, pack voltage, temperatures); Auto groups the IDs it claims
  into a `"traffic"` module and adds their values as guessed signals (`"guess": true`). `sim/replay.py` replays a capture and answers SDO reads with what
  the real nodes answered in it; `scripts/auto_replay.py CAPTURE...` runs Auto on recorded machines.
  The handheld gives the finder a time limit (`SignalFinder(give_up_after=...)`: after that and a
  round of every bitrate it emits `gave_up` with a `verdict`: no adapter, silent, errors only,
  patchy) and shows the reason; a silent port can then be asked (`ask_vehicle`: OBD-II Mode 01
  PID 00 at 500k, then 250k, the ISO 15765-4 start; it transmits, so the front-end asks first).
  Once connected, `identify(session)` says what kind of machine the traffic is (J1939, CANopen,
  both, or plain 11-bit) and `generic_for` the generic profile to switch to when the one in use is
  a generic one for another kind; `same_kind` keeps profile matching to profiles of that kind (no
  telehandler offered for a car). The handheld's context (`DeviceContext`) then reads the codes once
  per connection by itself (`maybe_auto_read`), streams a car's values while Live is open, and
  sums it up for the screens (`chain()`, `machine_text()`, `code_count()`, `module_count()`).
* **Values other profiles know** (`core/suggest.py`): for each stream nothing decodes (not the
  profile in use or what it extends, not the SAE tables), every other profile's signals on that
  ID / PGN are judged against up to 400 payloads (`judge`: fits the frame, enum covers the raw
  values, mostly within `low` / `high`; moving and sane counts more than constant; a bad value
  costs twice a good one). A stream is offered from the profile that fits the most of this bus
  (then nodes matched, then score). `from_watch` (handheld: the Profile builder page's **Add
  all**, and `Guide.hints` for the offers) and `from_frames` (`canopener-cli suggest`).
* **Saving observed values** (`core/observed.py`): `save_entries` adds to the profile in use
  (`in_use_target`: a user profile directly; a built-in or plugin one through
  `observed-<id>-additions.json`, which `extends` it) or saves a new profile that `extends` the
  profile in use. Profiles keep the streams heard (`"observed": {"bus": [...]}`), for matching.
* **Which module is missing** (`core/roster.py`): `check(session, profile)` puts the modules a
  profile expects (`expect`, else `detect`) beside every module heard: on the bus, went quiet
  (silent for `quiet_after` its usual gap, at least 2 s; only what it sends by itself has a gap, not answers),
  resting (the same, for a motor controller: normal with the main contactor open), not heard (after `SETTLE` s of traffic;
  *waiting* before), or the whole bus quiet. A CANopen node counts only from frames it sends
  (heartbeat, TPDO, EMCY, SDO answer), never RPDOs / SDO requests to it, and an unlisted node only
  once the sniffer has confirmed it. `Alerts` turns successive checks into one-off messages (the
  handheld's toast and `module` sound, the desktop's status bar); `remember` saves the modules
  heard as the profile's `detect` list. Screens: the desktop's Network tab (banner, rows) and Codes
  tab (banner when something's wrong, `gui/module_check.py`), the handheld's Bus and Codes pages
  (`DeviceContext.roster`, checked once a second); CLI `modules`.
* **The truck's battery** (`core/pack_voltage.py`): `readings` picks the battery voltages out of the session by name, `PackWatch`
  decides which battery it is, when it's too low and when it's over. `DeviceContext._watch_pack` and `gui/pack_notice.py` feed
  it on every tick; `LiveData.alarm` is the rows to draw in red.
* **Asking without getting in the way** (`core/manners.py`): one `Manners` per session hears who else asks the CANopen
  nodes (a display, a telematics box). `CanopenClient` and `SdoStreamer` wait for its answers, `others_asking` puts it in
  the clear's warning. `canopen.jam` tells a bus flooded with NMT orders from a machine that's merely quiet.
* **Auto's own profiles** (`core/machine_profiles.py`): `save` writes one per machine, told by its modules
  (`fingerprint`: node, vendor, product, hardware; `SAME` of them), and merges a run that got fewer answers into what was
  known. `older_copies` / `tidy` put away the ones from when every run added one; `picker` is what a profile list shows. The
  profile is picked per machine unless one is pinned (`profile.auto`): `choose` decides, for the handheld
  (`DeviceContext._profile_for`) and the desktop (`MainWindow._auto_finished`). `rename`, `move`, `hide` and `remove` (to
  `older/`, never deleted; `why_not_removed`) are behind `device/screens/profiles.py` and `gui/profiles_dialog.py`.
* **Which profile fits** (`core/profile_match.py`): `similar` ranks profiles by how many of their
  own proprietary messages (J1939 0xFF00-0xFFFF and Proprietary A, 11-bit IDs) and recorded
  streams are on the bus; the handheld checks once a few seconds into a connection
  (`ctx.check_profiles`), the builder offers the best before it starts, and its page lists them.
* **Bus explorer** (`device/screens/explore.py`): every `FieldWatch` field as a live row, moving
  first (held still for a moment after a key press); a field page with its last minute and Name
  it, which saves through `observed.save_entries` and switches the profile on.
* **SSH tunnel** (`core/tunnel.py`, `deploy/upload-server/tunnel/`): `ssh -N -R` from the unit to a
  locked-down sshd container beside the upload server; the unit's key is enrolled over the
  upload API and can only listen on its own loopback port there.
* **Remote help** (`core/remote.py`, `device/remote_actions.py`, `deploy/upload-server` `/api/remote`):
  the unit opens a session on the upload server and long-polls it for commands (`RemoteLink`, a
  thread); the helper's end is `Operator` / `canopener-cli remote`. An action is a registered
  function with a flag (or a function of its arguments) saying whether it only reads; one that
  doesn't calls `confirm`, which on the handheld posts a default-No dialog to the UI thread
  (`remote_actions.Asker`, `DeviceContext.post`) and waits up to a minute. The server relays and
  stores nothing. Profile uploads (`upload.upload_profile`) use the same server.
* **Installed options set the Pi up** (`core/bootconfig.py`, `deploy/raspberry-pi/canopener-boot-config`):
  `plan(hw)` turns the options for parts on the Pi's pins (`PARTS`) into helper tokens and compares
  them with the marked block in `config.txt` (readable without root); `apply` runs the helper's
  `set` (rewrites only that block, backing the file up first) and `live` (dtparam / dtoverlay now,
  for `LIVE` parts) through `run_privileged`, and records when a restart is still needed. The
  helper is root-owned, standard library only, imports nothing of ours, and checks every token
  against its own table; `tests/test_bootconfig.py` keeps that table, `LINES` here,
  `config-hardware.txt` and `config-controls.txt` equal. Screens: the handheld's Installed options
  page; CLI `hardware --apply`.
* **Honest sends** (`ElmBackend._raise_if_not_sent`): when the adapter says a frame never reached
  the bus (`TX_FAILED`) and nothing answered, `send` raises, so `Session.send_frame` reports it
  (`health.tx_error`) and doesn't log the frame; `scan.run_scan` gives up after a first request
  that couldn't be sent. `capture_report.own_request` tells a tool's own requests from what the
  vehicle said, for the "nothing answered" lines in the summary and README.
* **Thin modules** (`ObdClient.thin_ecus`, `core.obd.THIN_NOTE`): a module that lists no live
  values at all gets a warning beside its empty code list. `sim/thin_kline.py` plays one.
* **K-line deep probe** (`can/kline_probe.py`): read-only discovery for a K-line computer whose
  generic answers are thin: generic OBD-II asked anyway, each wake-up, then the standard KWP2000
  reads addressed to the module. It talks to the adapter directly (`command(..., keep_progress=True)`
  keeps the 'BUS INIT' lines) while holding the backend's lock, then runs `_init()` again. The
  handheld (`DeviceContext.kline_probe`) records a log around it and writes `kline_probe.txt` into
  that capture, so it uploads. docs/BLUETOOTH-OBD.md, "Thin K-line computers".
* **KWP2000 session** (`can/kwp.py`): once the probe has shown a module keeps more behind a
  session addressed to it alone, `KwpSession` opens it (header, wake-up, tester-present
  keep-alive), sends one request at a time and gives the positive answer or raises
  (`KwpNegative` / `KwpError`), and `close()` sets the adapter up again for OBD-II. Transport
  only: a plugin supplies the requests and their meaning (and confirms any that change the vehicle).
* **Battery voltage**: `core.meters.ObdVoltageSource` (ATRV, ~1 Hz) joins the measurement hub on
  both front-ends while an adapter is connected (the desktop now has a hub for it), so captures
  record it in `measurements.csv`.
* **Other buses** (`core/adapter_buses.py`): the Vehicle picker is the built-in car / J1939
  choices plus plugins' `adapter_buses()` (`BusSetup`: adapter commands, protocol, undo). Shared
  settings `elm.protocol` / `elm.bus` hold the choice.

What has and hasn't been checked on real hardware: [BLUETOOTH-OBD.md](BLUETOOTH-OBD.md#gaps-to-fill).

Pairing is `core/bluetooth.py`: BlueZ's `bluetoothctl` (scan, `info` to tell a dual-mode adapter's
Classic serial side from its BLE side, an interactive `pair` answering the PIN prompt, `remove`),
no root and no extra packages. Adapter names live in the shared settings (`bluetooth.names`,
`elm.adapter`, `elm.protocol`). The desktop's Pair / Manage dialog (`gui/bluetooth_dialog.py`)
and the handheld's Bluetooth screen (`device/screens/bluetooth.py`, PIN and names picked from
lists) are only screens over it.

## Threading model

* `Session` owns one receive thread that calls `backend.recv()` and `Session.feed()`. Transport
  protocol CTS/ACK replies are sent from that thread so they're on time.
* Scans (`scan.run_scan`) block for a few seconds and run in a worker thread. The GUI gets the
  `ScanResult` through a Qt signal.
* Uploads (`core/upload.UploadQueue`) run on their own thread and write only the capture's
  `upload.json` and the queue file; the UIs read the state when they refresh.
* Front-ends **poll**: the Qt app refreshes the visible tab every 200 ms. This is deliberate. It
  maps directly onto a Pygame frame loop, and nothing on the rx thread ever waits on the UI.

## Mapping onto the CANopener device

| Device concept (design notes) | Where it lives now |
|---|---|
| MCP2518FD on SPI → `can0` | `can.backends.SocketCanBackend` (no code changes needed) |
| `can_logger.py` foundation | `Session.start_recording()` → `can.logfile.LogWriter` (candump format) |
| Source-address filtering, dropout detection | `Session.stats` / `ecus` (first/last seen, rate per PGN); `core/roster.py` names modules that are missing or went quiet |
| CAN Node & PID Label Profiles | `core/profiles.py` + `canopener/profiles/*.json` |
| Paged screens: Live Data, Fault Codes, Capture Log ... | Desktop GUI tabs, and the handheld UI's pages in `device/screens/` over the same core calls. Live Data's model (values, min/max, history, picked signals) is `core/live.py` |
| DMM probes, Pico analog channels, wireless satellites on the capture timeline | `core/measure.py` (hub, channels, clock mapping) + `core/meters.py` (sources); recorded to `measurements.csv` by `core/capture.py` |
| Tiered build: which parts are fitted | `core/hardware.py` (installed options: not installed / installed / use if found, by build stage); System > Installed options, `canopener-cli hardware` |
| Periodic SYNC pulse (meter Pico → Pi GPIO21 + logic Pico D2) | `core/sync.py` (`PulseClock`, `PpsReader`, `fit_edges`); firmware in `firmware/meter-pico/` |
| Logic analyzer (logic Pico, stock sigrok-pico) | `core/logic.py` (sigrok-cli command, channel names, SYNC edges from `.sr`) |
| Pico / ESP32 firmware | `firmware/` (meter Pico in MicroPython, ESP32 bridge in Arduino); all speak the meter line protocol |
| Header chrome, soft keys, encoder / d-pad navigation | `device/app.py` + `device/input.py`; wiring in `deploy/raspberry-pi/config-controls.txt` |
| Fault code → live values (use-case step 2) | `core/code_live.py` (J1939 SPN groups, CANopen by EMCY class, profile / device `"watch"`), `obd/dtc_pids.py` for cars; "Show in Live Data" / handheld *Live data* |
| DPF state and regeneration request | `core/dpf.py` (DPFC1 / AT1S in words, inhibit reasons, CM1 request + outcome); `gui/dpf_dialog.py`, handheld Codes > More..., `canopener-cli dpf` |
| CAN status pill / "is the adapter hearing the machine" | `core/link.py`: `adapter_status`, `bus_status` (GUI: Adapter / Bus lamps) |
| Placing probes: wait for good traffic, chime, lock bitrate | `core/link.SignalFinder` (listen-only, never stops on errors) + `core/sound.py` (speaker WAV, or piezo via sysfs PWM / kernel beeper). GUI: `gui/connection_panel.py`; CLI: `canopener-cli find` |
| Subsystem fault management ("CAN interface" state) | `Session.health` (link error, tx error, error frames incl. bus-off / no-ACK), plus `interfaces.usb_adapters()` / `no_adapter_hint()`, which say *why* there's no interface (adapter missing, slcan not attached, DFU mode, no driver) |
| Memory on a 2 GB board | The session's raw-frame buffer (250,000 frames) is about 46 MB; Live Data history is 600 s per signal |
| Shared timebase with Pico captures | Every `CanFrame` carries a wall-clock `timestamp`. A capture start (T+0) can be recorded alongside and subtracted |
| Install, update, USB adapter drivers | `deploy/linux/` (`install.sh`, CANable udev rule + slcand unit); used by the Pi installer too |
| Boot to app on the Pi | `deploy/raspberry-pi/` (launcher, systemd user service, sudoers); Qt's `eglfs` / `linuxfb` back-ends need no desktop |
| Start/stop log and timestamp keys | `core/capture.py` (plan, tag, save, recover) + `core/capture_report.py` (summary, live-data CSV) + `core/capture_triggers.py` (timestamps the bus sets: a fault code appearing, a picked switch turning on; `Watch.feed` on the receive thread, `take` / `apply` on the UI thread, settings `log.triggers`). The GUI's Log tool and remappable keys are in `gui/log_panel.py` / `gui/hotkeys.py`; hardware buttons send the same keys via `gpio-key` |
| Log export in the field | `core/storage.py`: copy logs + reports to a USB stick, CSV export |
| Frame replay / command injection | Transmit path in `core/transmit.py` + `gui/transmit_dialog.py`: explicit off-by-default transmit mode, per-frame confirmation, never in listen-only. Generic actions built in; OEM/active ones come from plugins |

### The Pygame instrument UI (`canopener/device/`)

Usage, wiring and status are in [DEVICE.md](DEVICE.md).

* `device/context.py` (no Pygame) holds the state every screen shares: settings, connection,
  live models, the meter hub, the capture, and worker-thread jobs drained once per frame. Tests
  drive it directly, like `gui/context.py` but without Qt.
* `device/input.py` (no Pygame) turns keys (the `gpio-key` buttons), the rotary encoder (evdev
  `REL_X`) and the button ADC's resistor stacks (`ButtonAdc`: a second ADS1115 at 0x49, read on its
  own thread, which also reads the battery for `core/battery.py`) into actions: up / down / left /
  right, select (hold = back), back, home, soft keys 1-5, rotate, log, tag, hold. While Doom runs,
  `doom_controls.ButtonKeys` passes the stacks on as a uinput keyboard. `ButtonAdc` ignores a stack that sends presses on its
  own (a floating input: `flooding`), and takes the Control mapping page's changes
  (`stack_actions`, `stack_levels`, muted stacks); `screens/controls.py` is that page, which takes
  the hardware's input for itself while it tests (`DeviceApp._testing`).
* `device/app.py` draws the chrome (soft keys on the buttons' edge, status strip opposite) and
  stacks screens; `device/ui.py` is the drawing kit (sizes in millimetres from the panel's pixel
  density, lists with drag scrolling, procedural icons); `device/screens/` are the pages.
* `core/themes.py` is the look (the desktop app's colour themes, `gui/themes.py`, use its palettes): built-in themes and the user's
  `~/.config/canopener/themes/*.json`, resolved to a palette, style switches and font files
  (found by name with `fc-match`). Screens name colours by role (`ui.color("dim")`) and draw
  surfaces with `ui.panel` / `ui.card`, so a theme reaches every page; icons are drawn at 3x and
  scaled down smooth, once per size and colour.
* Modes (home-screen tiles) register in `device/modes.py`: CAN, Meter, Data log, System today;
  a logic analyzer or scope later, and plugins through `register_device(api)`.
* `frontends.py` switches between the desktop GUI and the handheld UI (shared `ui` setting).

### Serial lines

`serialline/` is the transport for controllers whose service console talks over a serial line
(RS-232, logic level, or a current loop through an optocoupler tap: [SERIAL-SNIFFING.md](SERIAL-SNIFFING.md)).
`framing.Framing` is the baud rate and framing; `port.Tap` reads one port on a thread and stamps
each chunk with `time.time()`, like `CanFrame`; `port.Sniffer` is one tap per direction of a link.
A capture records a sniffer to `serial.log` (`serialline/log.py`, `Capture.start(serial=...)`),
and `core/serial_analysis.py` rebuilds messages from the chunks and reports message kinds, byte
roles (`changes._byte_kind`), checksums that fit, exchanges, text and what moved at each
timestamp (`serial_analysis.txt` at save, `canopener-cli serial analyze`). Writing to a line is
off unless a tap is opened with `allow_write=True`; the front-end confirms each send first. The
Zapi console mode ([ZAPI-CONSOLE.md](ZAPI-CONSOLE.md)) is the first user.

### Measurements on the CAN timeline

`core/measure.py` (channels, samples, `MeasurementHub`, `ClockMapper`, `MeasurementLiveData`) and
`core/meters.py` (simulated, serial JSON-lines and Linux IIO sources) are the groundwork for the
DMM, the Pico's analog channels and wireless satellites. `core/hardware.py` decides which sources
start (the installed options, [ELECTRONICS.md](ELECTRONICS.md) section 19): a part that isn't fitted
gets no source, one that's fitted but missing gets a source that reports it and retries on its own
thread. Detection only looks at sysfs and `/dev`, so it can't block. `core/sync.py` pairs the meter
Pico's SYNC pulses with the kernel's pps stamps of the same edges and maps Pico time to wall time
between them; sources without SYNC keep `ClockMapper`. Samples carry wall-clock time like
`CanFrame`; a capture records them to `measurements.csv`, and `capture_report` merges them into
`live_data.csv` and the summary timeline.

`core/calibration.py` holds a zero offset and gain per channel (`meters.cal` in `settings.json`).
The hub applies them as samples arrive, so live views and captures see corrected values; raw
listeners (`hub.add_listener(fn, raw=True)`) get the uncorrected ones. `CalSession` is the
Full / Quick flow as a single-threaded state machine; the handheld's screen
(`device/screens/calibrate.py`) feeds it readings and keys, and a desktop screen could do the same.

## Open work

What's still to do, grouped by the priorities in CLAUDE.md ("What CANopener is for") and roughly
in order within each group. Other docs refer to these by name.

### The core: a scan tool that works machines out itself

* **Discovery on connect.** *Mostly done:* Auto (`core/auto.py`) on the handheld's Connect page and
  the desktop's Connection panel (`gui/auto_panel.py`) does the reads below, decodes codes with the
  device library, guesses what nothing names (`core/classify.py`) and uses the PDO maps for Live data.
  Values modules only give when asked are polled while Live data is open (`core/sdo_stream.py`).
  Still to do: checking Auto on more real machines
  (replays of our captures can't answer PDO-map reads). The plan it started from:
  CANopen nodes describe themselves, and the app can already ask them,
  but only from the CLI (`canopener-cli canopen --pdo-map`, `CanopenClient.read_tpdos`,
  `core/importers.py`). Auto-Connect, the desktop app and the handheld should do it on every
  connection, after the bitrate is found (listen-only first, as now): find the nodes, identify
  each one (0x1000, 0x1008, 0x1009 / 0x100A, 0x1018: `node_info`), match it against a built-in
  device library, and read its PDO configuration, transmit (0x1800 / 0x1A00) *and* receive
  (0x1400 / 0x1600, not read today), for exact byte layouts and who sends and consumes each ID.
  Every step shows on screen as it happens, with what it sent and found, and can be overridden.
  What nothing identifies is shown as a best guess, marked as one. Still to decide: the handheld
  screens, and whether polling documented values (SDO, so it transmits) during a capture is on
  by default.
* **A built-in device library.** *Started:* `core/devices.py`, `canopener/devices/` (Curtis F4-A,
  1220E, 3140; Zapi's vendor ID). Still to do: fault-code text, more devices, more objects. Per device (vendor ID and device name or product code): its
  fault codes in our own plain words, its object dictionary entries (name, unit, scale), its EMCY
  format and its documented clear method. Written by hand from the maker's freely published
  documents, each cited (CLAUDE.md "Provenance"), never from dealer-tool files. Format and
  location still to decide. First devices: Curtis F4-A, 1220E and 3140.
* **Codes per device, and a clear wherever they can be read.** *Mostly done:* EMCY and the 0x1003
  history are decoded with the library, and every front-end's CANopen clear uses the device's
  documented method where its file has one as writes (`"clear_by"`, the Curtis F4-A's 0x20F0 sub 1;
  `CanopenClient.clear_error_history`), reads 0x1003 back and falls back to the CiA 301 0x1003
  write. Still to do: try it on a real F4-A; methods for more devices (Zapi's alarm log clears only
  from its console or display, as far as its manuals say). Only when the user asks, behind the usual confirmation; nothing
  clears on its own.
* **Feedback that stays on screen.** The user always sees what the tool is doing (listening,
  asking, waiting), whether it sent anything, and whether a result is complete. *Mostly done:*
  the handheld keeps every toast and each job's start and finish (`DeviceContext.messages`,
  **System > Messages**, or a tap on the toast); the desktop keeps every status bar message
  (**Messages** on the status bar), with each task's finish and how long it took. A handheld
  dialog made with `InfoDialog(..., keep=True)` goes in too, its first lines and a count (clear
  results, readiness, Test results, what a car scan did). The desktop's message boxes go in as
  they open, with the answer to one that asks (`gui.main_window.MessageBoxWatch`, an application
  event filter, so no call site has to remember).
* **Labeling what discovery couldn't name,** on the handheld as well as the desktop's Label
  dialog. *Partly done:* Live > **Group** > **Name '...'** types a new name on the keyboard
  (`DeviceContext.name_value`, saved with `observed.save_entries`), **Unit and scale** its unit,
  scale and offset (`scale_value`, `labeling.parse_scale`), and **Name module** a J1939 address or
  CANopen node (`name_module`, `observed.save_module_name`); values asked for over SDO go back as
  `"reads"` entries (`suggest.read_doc`, `save_entries(reads=...)`); bytes nothing decodes are
  named from Bus > CAN IDs (`label_bytes`: start, length and byte order picked from what they read
  now; or one bit, Off / On). Still to do on the handheld: bit fields wider than one bit, and a live
  preview while working the control (the desktop's Label dialog has both).
* **Caveats on profile signals.** *Mostly done:* a profile signal (or read) can carry a `"note"`,
  shown beside the value on both front-ends and in the capture summary and scan report, and a
  `"verified"` (what it was checked against, and when; docs/DEVELOPING.md), and a profile its
  `"checked_on": {"software": [...]}`, which Auto compares with the CANopen 0x100A, J1939
  software IDs and DM19 calibration IDs it reads (`profiles.software_check`: a warning step and `Machine.cautions`, which
  the handheld's Auto card shows in amber; never a refusal). Still to do: UDS F188 (a car's software
  number), once a car profile names its software.
* **Operating-state summaries in the capture report.** *Done:* `core/capture_states.py` splits a
  capture's rows by engine and vehicle speed (J1939 SPN 190 / 84, OBD-II 0C / 0D) into engine off,
  idle, accelerating, cruise and slowing (equipment without a road speed: idle and working against
  its own idle speed; a battery truck: motors stopped or a motor turning, from any value in rpm, or
  Travelling / Pump running when Auto's roles went with the log, `Machine.roles_meta` ->
  `meta["roles"]`, a guessed job marked *?*); a profile's own state signals (`"state"`,
  `"state_above"`: a stacker's travel request and lift command) come first, combined when several
  are active. The summary gets the time in each, `states.csv` each value's range and average per
  state. For OBD-II, the upstream O2 sensors' switching across 0.45 V at warm idle is a
  closed-loop check (`capture_states.o2_checks`: a rate only when the readings came often enough,
  else how seldom they came; stuck rich or lean).
* **Handheld screens still to come:** transmit and CANopen NMT commands (confirm-first, default
  No, never in listen-only), the logic analyzer (`core/logic.py` has the command and channel
  names, no UI yet) and Component Test (ELECTRONICS.md 6.7). *Done:* CANopen EMCY and each node's
  error history on Codes, with **Clear...**; J1939, OBD-II and car-module clears; each node's NMT
  state, heartbeat and restarts on Bus > Modules.
* **Handheld text entry.** *Done:* the on-screen keyboard (`device/screens/keyboard.py`)
  types Wi-Fi passwords, a value's name (Live), and a log's job name, concern, question, machine
  details and timestamp names (Data log > **Machine**, Select on a timestamp), and the upload
  server's address and token (System > Storage).
* **Cars.** *Done:* the Car tile on the handheld, the desktop's Vehicle Scan page and
  `canopener-cli car` (the whole-car scan above). Still to do: check the scan on real cars (a
  2016 Duramax, a 2014 Impreza; the 1999 Sienna only has the K-line path), and the ELM width
  switch and flow-control header on a real adapter; confirm vehicle-library addresses from our
  captures (`"sure": true`); a maker's own codes and DIDs from public sources; OBDb's K-line
  commands and extended addressing (`eax`) through an ELM adapter; OBDb's generic signalset (the
  standard PIDs its tests also cover); KWP2000 snapshots; UDS on the K-line for non-CAN cars.
  For OBDb (*done:* a value of ours shows its `source` beside it in Live Data, `ObdbSignal.ours`): a way to send our
  corrections upstream as OBDb test cases (`tests/test_cases/<year>/commands/*.yaml`, drafted from
  a capture's answers); measure the module grouping's saving on a real car.
* **Bi-directional tests (cars).** *Planned.* Commanding a part to test it (cycle the cooling fan,
  pulse an injector, run the ABS pump, a DPF regeneration, a TPMS relearn). OBDb has none of this
  (its commands are reads only: services 01, 21, 22), so the definitions are ours. The design:
  * **Wire:** standard UDS, in `core/uds.py`: InputOutputControlByIdentifier (0x2F: take control
    with a value, then *ReturnControlToECU*, 00) and RoutineControl (0x31: start, stop, results),
    inside an extended session (0x10 03) held open by TesterPresent (0x3E 80), so a module drops
    the test by itself if the tool goes quiet; KWP2000 equivalents (0x30, 0x31) for older cars.
    SecurityAccess (0x27) only where the key method is public or worked out by us.
  * **Definitions:** a file per model of our own, in OBDb's shape (header, request, and a `"tests"`
    list: name, kind `io` / `routine`, DID or routine ID, the control bytes, how long it may run,
    preconditions, what to watch), so it can sit next to an OBDb signalset and be offered upstream.
    Each one names its evidence (our capture of our own scan tool doing the test, or a maker's
    public document) and stays unconfirmed until we've run it ourselves. `uds/watch.py` already
    marks the requests that change a vehicle in a capture, so a recording of a scan tool running
    a test can draft the entry. Dealer-tool data stays in the private plugin, as for any command.
  * **Safety:** each test states what it does and its preconditions (engine off / running, in
    park, speed 0: checked live from the car's own values before and during the test, and the test
    stops if one fails); confirm every run (default No); a visible countdown with **Stop** that
    sends *ReturnControlToECU* / routine stop and leaves the session; never in listen-only; every
    request and answer in the log.
  * **Front-ends:** a **Tests...** list per module on Vehicle Scan and the handheld's module page,
    showing the live values the test names while it runs (fan speed, rail pressure ...), so the
    result is seen, not assumed.
* **Shared settings.** *Partly done:* `core/settings.py` (`~/.config/canopener/settings.json`)
  holds what both UIs share and the handheld uses it. The desktop GUI still keeps interface,
  bitrate, units, profile and so on in `QSettings`; moving them over (reading the old values once
  to migrate) is the remaining step.
* **The rest of SAE J1979.** *Partly done:* `obd/pids.py` decodes most Mode 01 PIDs, several
  worked out from a 2019 F-550's own answers (65, 6B's wide range, 70 / 71's control state, 7D, 7E, 88,
  8F, 9B, A5, the AECD counters, A1; 8C as a marked guess). 23 more (`_NAMED` without a decoder:
  wastegate, turbo temperatures, WWH-OBD ...) are named from the public PID list but shown raw, because their layouts
  aren't public in a form we can use. Decode each one when a recording confirms its layout (a car's
  answer with the dash or a gauge to compare) and test it with those bytes; a decoder in `PIDS`
  takes over from the name. PIDs B0-BF and C1-C2 aren't in the public list at all yet; Mode 06's
  monitor B2 has no name (a 2019 F-550 reports it).

### Supporting the core

* **Two CAN channels.** *Partly done.* The unit's own CAN connectors are **ports**, named by where
  they are (**CAN 1**, **CAN 2**: `Hardware.can_ports()`, from the SPI device, so the names hold
  whatever Linux called the interfaces). Each can be switched off (`can.ports_off`). One port is
  the **main bus**: every screen (codes, live data, bus, transmit) works on its session, as before.
  The other can be **watched** (`can.second` = `watch`, `can.second.bitrate`): a second, always
  listen-only `Session` opened with the main one (`DeviceContext.second`), with its own lamp
  (`bus2`) and its own file in a capture (`capture-can2.log`, `meta["second"]`). A watched bus
  that won't open never costs the main connection. `swap_ports()` makes the other port main and
  swaps the bitrates. Handheld only so far. What's left:
  * **Show too:** *done on the handheld:* Live lists the watched bus's values as a
    model of their own (`DeviceContext.second_live`, sampled from the second session), each source
    after its port (`LiveData.port`: *CAN 2 · 00 Engine #1*, and the main bus's *CAN 1 · ...*
    while both show); Codes lists the codes it broadcasts by itself, J1939 DM1 and CANopen EMCY
    (`DeviceContext.second_codes`, marked with the port, never asked for or cleared there), and
    Bus > Modules the modules heard on it (`roster.check` on the second session, none counted
    missing: the profile's list is the main bus's).
  * **A profile per port**, for a machine with J1939 on one bus and CANopen on the other. Today
    the profile applies to the main bus; the watched bus only says which protocols it has heard.
  * **The capture's outputs:** *the summary done:* a section of its own for the second log
    (`capture_report.second_bus_lines`: what it carried, the codes it broadcast, its modules).
    `traffic.csv`, `live_data.csv` and the report still read the main bus only.
  * **Open question:** whether codes should ever be read on the watched bus (that means
    transmitting there). Swapping ports does it today.
* **Kernel receive timestamps.** *Done, to check on the unit:* `SocketCanBackend` turns on
  `SO_TIMESTAMPNS` and stamps each frame with the kernel's receive time from `recvmsg()`
  (`backends.kernel_time`), free of Python's scheduler jitter, for lining CAN up with Pico captures.
  It falls back to `time.time()` when the socket gives no stamp or one more than 5 s off. The stamp
  is still wall-clock: a jump when a Pi with no RTC gets NTP time is `Capture.watch_clock`'s job.
  Tested against a loopback socket's real stamps; still to see on `vcan0` and the MCP2518FD.
* **Transmit:** more actions on the confirm-first path (saved frame replay). Machine-changing OEM
  commands we worked out ourselves can live here (with their evidence, CLAUDE.md "Provenance");
  ones from dealer tools stay in private plugins.
* **Team access, the rest.** The handheld joins by request or with an invite's code typed on the
  keyboard (`team.invite_link`: the code is used with the unit's upload server). Possible next steps: per-install
  upload credentials issued at join (replacing the shared `UPLOAD_TOKENS`). *Done:* the admin
  page on the server (`/admin`) for approving from a phone.
* **CAN FD.** *Frames done:* `SocketCanBackend` turns on `CAN_RAW_FD_FRAMES` and reads and sends
  72-byte frames (`backends.pack_frame` / `unpack_frame`, padded to an FD length), python-can
  carries `is_fd` / `bitrate_switch`, `CanFrame.fd` / `.brs`, and logs use candump's `ID##F...`.
  The handheld brings a port up as FD when **CAN FD data rate** is set (`can.data_bitrate`:
  `setup_steps` adds `dbitrate N fd on`, under the same sudoers rule; never guessed). `canopener-cli setup --fd N` and the desktop's **CAN FD data** box do the same. Still to do:
  decoding J1939-22's multi-PG frames, and trying it on the
  MCP2518FD and a CANable 2.0.

### Confirmed, but waiting until the core is dialed-in

* **Serial lines on the screens.** Recording and analysis are CLI-only so far, plus the Zapi
  console mode: the Log tool on both front-ends should offer serial lines next to the meters, and
  `Hardware` could list a USB-serial adapter as an installed option. A live version of the
  analysis (kinds and checksums as you record) would help at the machine.
* **Bluetooth OBD adapters:** check everything against a real adapter and vehicles, then
  multi-PID requests: [BLUETOOTH-OBD.md](BLUETOOTH-OBD.md#gaps-to-fill).
* **Ideas from the first thin K-line machine (2026-11-13), not done yet.** That day's work is in
  [BLUETOOTH-OBD.md](BLUETOOTH-OBD.md#thin-k-line-computers-the-deep-probe); the health watch,
  honest captures, the thin-answer warning and the simulated thin computer came out of it. Still open:
  * **One risk ladder for everything that transmits.** "It's a read" turned out not to mean safe.
    Three tiers, used by every front-end and scan: standard reads (free), reads of undescribed
    ranges (engine off, warned, default No), writes (confirmed). The UDS identifier scans and the
    module finder on CAN vehicles should sit on it too. Beyond the confirm box, an action should be
    able to declare **preconditions** checked against live data (engine speed 0, key on, not in
    listen-only) and refuse when they don't hold, and anything that has to be held (a routine or
    output that needs re-sending, TesterPresent) should promise its **stop on exit**: the stop
    command is sent on cancel, disconnect, window close or Ctrl+C, not only on the Stop button.
  * **The health watch beyond the K-line probe:** the UDS module finder, CANopen scans and any
    plugin reader, with engine speed as well as voltage where one is known. It needs a home in
    `core/` (the probe's lives in `can/kline_probe.py` because `can/` can't import `core/`).
  * **Generalise the probe ladder** (ask anyway, try request shapes, sample, sweep only described
    ranges) to UDS over CAN and to CANopen object dictionaries.
  * *Done:* the "what changed between these markers" report (`core/changes.py`) and structured
    probe results (`kline_probe.json`). Next for them: the same screen on the desktop app, a live
    version that compares as you tag (no saved log needed), the K-line value recorder's CSV as an
    input, and scale suggestions from a meter channel (battery voltage, a pressure gauge).
  * *Done:* remote help through the upload server, and the SSH tunnel beside it. Still open: the
    deep probe and the value recorder as remote actions, and the same page on the desktop app.
  * *Done:* the guided Profile Builder (handheld and desktop), with questions that build the script
    (`guide.QUESTIONS`, `build_script`); after its first real run (an H80UT, 2026-11-17: five of
    seven kept values were noise) the live pick, the hands-off filtering, saving on top of the
    profile in use, profile matching and the bus explorer. After the second (a Yale NR045 reach
    truck, 2026-11-25): electric stand-ups (reach and counterbalance), a control's two directions
    as one signal, interlock warnings expected, named and waited out, three timestamps per step
    and the record in the capture, and values borrowed from other profiles (`core/suggest.py`).
    Next: more kinds of machine (generator, scissor lift, order picker), the explorer, the live
    pick and borrowing on the desktop app, borrowing across node IDs (the same device at another
    CANopen node, matched by its identity strings), the team's shared profiles from the upload
    server as a source, reading a node's PDO map over SDO (asked first) to get field positions
    without guessing, steps that expect three states (forward / neutral / reverse), merging bits that
    always change together into one multi-bit value, a "press when you move it" key matched
    against the changes, and the standard ETC5 switches (transmission forward / neutral /
    reverse, PGN 65219) in `j1939/signals.py` once their bit positions are checked against a
    public source (the starter mode in EEC1 is in, as a raw number).
  * **Upload one result without a whole log**, and ask for the machine on the handheld before an
    upload (every capture that day went up with no machine and no concern).
  * **Finish the "not checked" rows** of BLUETOOTH-OBD.md's gaps on real vehicles (CAN OBD timing,
    J1939 through the adapter, response pending, the vLinker's own commands).
  * **Smaller defects seen that day:** `capture.log`'s first answer can be written before its
    request and a request can be missing (non-CAN vehicles); the adapter trace header says
    "protocol not found yet" and gives the ELM version rather than the STN chip; the probe's
    "(n bytes)" counts are off by one for answers that don't echo their option byte.

### Much later

* **Windows** (macOS after it). The protocol code and the Qt desktop app are portable, and
  python-can adapters already work there. What's Linux-only: finding adapters and setting the
  bitrate (`core/interfaces.py` reads `/sys` and runs `ip link`), the installers and updates, and
  file locations and permissions.

## Adding things

* **A new live parameter:** add a `Signal(...)` to `j1939/signals.py` (or a profile `signals` entry
  for machine-specific ones). It appears in Live Data, reports and the CLI automatically.
* **A new DM / request:** add the PGN to `j1939/constants.py`, a decoder to `j1939/dtc.py` or
  `info.py`, include it in a preset in `core/scan.py`, and render it in `core/report.py`.
* **A new bus type** (CAN FD, a second channel, a serial gateway on the ESP32): implement
  `can.backends.CanBackend` (`open`, `close`, `send`, `recv`) and add it to `core/connection.py`.
  An ELM327 reached through the ESP32 later only needs a new `can.elm327.Stream` (the backend
  above it stays the same).
  First check whether python-can already covers it: `can/pythoncan.py` opens any adapter python-can
  supports (optional `adapters` extra), named `interface:channel` in the same Interface box as can0.
* **CANopen** is a profile protocol like OBD-II: `"canopen"` turns the J1939 tabs into CANopen
  ones (Fault Codes = EMCY + error history, Network = nodes + NMT, no lamps, no J1939 sent),
  `"j1939+canopen"` shows both, and `"j1939"` shows none of it. Front-ends and the core
  (scans, reports, captures) ask `profiles.speaks_j1939()` / `speaks_canopen()`; the main
  window offers the matching `profiles.GENERIC` profile when the bus speaks something else. `canopen/` is the pure
  protocol (COB-IDs, NMT, EMCY, SDO, objects, `CanopenSniffer`); `Session.feed` keeps every 11-bit
  ID's latest payload (`latest_std`) and feeds the sniffer, so nodes, states, EMCY and anything read
  over SDO (by us or another tool) are followed passively. `core/canopen.py` has the client (SDO
  reads, node discovery, and the confirm-first NMT command and error-history clear), the
  fault-code rows (`codes`) and `source_name`, which front-ends use for any row source: a J1939
  address (0-255), a node (`node_src`) or an 11-bit ID (`id_src`). Scans read CANopen too and skip
  J1939 requests on a bus with CANopen nodes and no 29-bit traffic. Signals with an `id` (11-bit)
  decode from `latest_std`, so Live Data, reports, captures and labeling cover both.
* **Labels made in the app:** `core/labeling.py` edits user profile JSON (atomic writes, unknown
  keys kept, `extends` the profile in use); front-ends then reload profiles, so labels apply live
  with no reconnect. `core/analyze.py` ("Find what changed") ranks the bytes / bits / 16-bit
  values that differ between two time windows of any `CanFrame` list (live buffer, log, capture
  tags), skipping rolling counters. Both are UI-free so the handheld can share them.
* **Simulator behaviour:** `sim/machine.py`. Tests rely on its codes, so update `tests/` with it.
