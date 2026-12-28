# CANopener: notes for Claude Code

J1939 / CANopen / OBD-II / CAN diagnostics. Python 3.10+. Every doc is listed in docs/README.md;
start with docs/ARCHITECTURE.md (software structure, open work) and docs/DEVELOPING.md (dev setup,
profile format, plugins).

## What CANopener is for

**Automatic, but never a black box.** A scan tool for trained technicians, forklifts and similar
industrial equipment first. Plug it into a CAN bus and it works out enough of the bus by itself to
show error codes and sensor data in plain words, without a profile written for that machine
first. Judge every change by whether it serves that.

* **It works machines out itself, locally.** It identifies what's on the bus from what the devices
  say about themselves (CANopen identity and PDO mapping, J1939 addresses and DMs) and from device
  knowledge built in from public maker documents. No internet or AI when it runs: Claude is a
  development aid only. Check what the app can already ask a machine before inferring by hand.
* **Never a black box.** Every automatic decision is shown, with the reason, and can be overridden:
  bitrate, interface, listen-only, which node is which, what a value means. Manual controls stay
  one step away. A failure says what happened and what to try next. Everything sent, received and
  concluded goes in a log the user can read and keep. Streamlined means fewer steps for the common
  job, never hidden workings.
* **Plain words, with guesses marked.** The user sees codes and named values, not raw frames. A
  value nothing identifies is shown as a best guess, marked as a guess, and the raw traffic is
  logged. A way for users to label them is still to come.
* **Where the user can read codes, they can clear them too**: with the device's documented method,
  else the standard one (CiA 301 0x1003, J1939 DM11). Only when the user asks, behind the
  confirmation in "Rules": nothing clears codes on its own.
* **The user always knows what's happening:** whether it's listening, asking or waiting, whether
  anything was sent, and whether a result is complete. Nothing useful only flashes up in a
  pop-up: keep it on screen, or in a history the user can scroll back through.
* **Priorities.** The handheld is the main product. The desktop app stays fully supported and gets
  every feature it can use (it's what testers run). Linux only for now (a Pi, laptop or desktop
  with a CAN HAT, USB or Bluetooth adapter); Windows much later. Cars (OBD-II and other automotive
  diagnostics) come second, under their own tile on the handheld. Profiles, team access and
  uploads support the core: repeat machines, gaps discovery can't close, and OEM knowledge that
  belongs in the private plugin. Serial lines and meters are confirmed features that wait until
  the core is dialed-in on confirmed hardware: don't grow them unasked.

## Commands

```bash
pip install -e ".[gui,dev]"      # PySide6 + pytest + ruff
pip install -e ".[device]"       # Pygame, for the handheld UI
pytest -n 4                      # full suite on 4 workers (~2.5 min; ~8 without -n), incl. headless GUI tests
pytest -m checks                 # seconds: doc links, repo hygiene; run before every commit
pytest -m "car or handheld"      # the batches for what changed (docs/DEVELOPING.md#tests); -m "not slow": ~1 min
ruff check .                     # lint (config in pyproject.toml)
canopener --sim                  # GUI against the simulator
canopener-cli scan --sim --full  # CLI against the simulator
canopener-cli canopen --sim --info --errors   # CANopen CLI against the CANopen simulator
canopener-device --sim           # the handheld UI (Pygame) against the simulator + a simulated meter
canopener-cli serial analyze CAPTURE   # a recorded serial line: message kinds, checksums, exchanges
```

Headless or minimal Linux needs `libegl1 libxkbcommon0 libfontconfig1 libdbus-1-3 libxcb-cursor0` for Qt.

## Docs: where things go

User docs are for mechanics: plain words, menu paths in **bold**, no internals. Say each fact in
one place and link to it. `tests/test_docs_links.py` checks every relative link and `#anchor`, so
renaming a heading means fixing its links.

* `README.md`: the front page. Keep it short (what, why, install, connect, links). New features
  don't go here: what and why in `docs/FEATURES.md`, how in `docs/USAGE.md` (screens, Log tool,
  what it sends, CLI, file locations).
* `docs/INSTALL.md`: picking a setup, updating, plugins. Step by step per platform in
  `docs/install/`; folder reference in `deploy/*/README.md`.
* The handheld: `docs/DEVICE.md` (UI), `docs/DESIGN.md` and `docs/ELECTRONICS.md` (the owner's
  hardware notes; edit only what a change makes stale), `hardware/`, `firmware/`.
* Code: `docs/DEVELOPING.md`, `docs/ARCHITECTURE.md` (move an item out of "Open work" when it lands).
* Serial console ports: `docs/SERIAL-SNIFFING.md` (tapping, recording, analysis, provenance); the Zapi
  console mode and its findings table (the evidence for every protocol fact): `docs/ZAPI-CONSOLE.md`.
* Screenshots: `docs/images/`, retaken by `scripts/readme_screenshots.py` (which runs
  `scripts/device_screenshots.py` for the handheld's), in the Element Zero theme.

## Rules

* **Reads are free; anything that changes a vehicle asks first.** The J1939 receive/scan code only
  transmits standard J1939 Requests (PGN 0xEA00) and TP flow control. Standard, **publicly
  documented** commands are welcome in this repo: OBD-II Mode 04 (clear codes) and Mode 08
  (on-board tests) in `core/obd.py`, J1939 DM11 / DM3 code clears in `core/j1939_clear.py` (shared
  warning text: `j1939_clear.warning()`), UDS ClearDiagnosticInformation / ECUReset in `core/uds.py`,
  CANopen NMT commands and the error-history clear (a device's documented `"clear_by"`, else 0x1003 sub 0 = 0) in `core/canopen.py`
  (warning text: `warning_nmt` / `warning_clear`), the J1939 DPF regeneration switches (CM1) in
  `core/dpf.py` (warning text: `dpf.warning()`), and the composable frames in `core/transmit.py`. Every front-end confirms with the user before
  sending one (state what it changes, default No), and nothing transmits in listen-only. The
  Transmit window (`gui/transmit_dialog.py`) stays off by default and confirms each frame.
  **OEM/proprietary** commands are welcome here too when **we worked them out ourselves** (see
  "Provenance" below), behind the same confirmation. Ones from dealer tools (routines, I/O
  controls, DIDs taken from their data) belong in the separately installed plugin, which registers
  them via `register_action` / `PluginApi.register_transmit_action`.
* **Provenance: everything protocol-specific must be defensible.** What's in this repo has to hold
  up if someone asks where it came from. Fine: our own captures of our own machines and tools
  (CAN or serial, e.g. sniffing a console talking to its controller), a maker's freely published
  documents (cite them by name), and public standards worded by us. Never: decompiled,
  disassembled or extracted dealer/PC software or firmware, licensed or NDA manuals, leaked
  documents, however reworded. A finding records its evidence where it lands: the capture folder,
  machine and action (a mode's findings table, e.g. `docs/ZAPI-CONSOLE.md#findings`, or a
  profile's `"description"`), and stays marked unconfirmed (`?`) until a recording confirms it.
  `docs/SERIAL-SNIFFING.md` ("Keeping it clean") is the long version.
* **This repo is public: no OEM dealer-tool data** (extracted fault tables, PID dictionaries,
  node maps, OEM text). It lives in the private plugin repo or `~/.config/canopener/profiles/`.
  What we observed ourselves is not dealer-tool data (see "Provenance").
  `tests/test_repo_hygiene.py` enforces file names and markers; keep its lists current.
* **Layering.** `j1939/`, `canopen/`, `can/` and `serialline/` must not import `core/`, `gui/` or
  `sim/` (tests check `canopen/` and `serialline/`). `core/` must not import
  Qt or Pygame. Front-ends: the desktop GUI (`gui/`, Qt), the CLI, and the handheld UI (`device/`,
  Pygame; docs/DEVICE.md). In `device/`, only `app.py`, `ui.py` and `screens/` import Pygame:
  `context.py` and `input.py` stay Pygame-free (a test checks). Logic both UIs need goes in `core/`.
  `frontends.py` switches between the two graphical UIs (the shared `ui` setting).
* **No new dependencies without a compelling reason**, and only mature ones that rarely need
  patching: every library is one more to keep compatible. Below `gui/` / `device/` that means the
  standard library unless a library does the job clearly better, and then as an optional extra
  imported only where it's used, so it stays light on a Pi. Pygame is the `device` extra, like
  PySide6 is the `gui` extra. python-can is the `adapters` extra: `can/pythoncan.py` imports it only
  when an `interface:channel` adapter is opened, and Linux interfaces (can0) always use the
  built-in `SocketCanBackend`. pyserial is the `serial` extra, imported only in
  `serialline/port.py` when a port is listed or opened. The installers (`deploy/linux/install.sh`,
  `deploy/raspberry-pi/install.sh`) and `core/updates.py` install every extra; keep them in step.
* **Settings both UIs share** (connection, units, profile, sound, meters, the handheld's controls)
  live in `core/settings.py` (`settings.json`); the desktop GUI still keeps its own in `QSettings`.
* **Installed options** (`core/hardware.py`): a feature that needs on-deck hardware checks
  `Hardware.available(id)` first, and a part that's "not installed" is never opened or polled.
  Detection only looks (sysfs, `/dev`), never opens a device. Hardware I/O stays on its own thread.
  Electronics decisions and pinouts are `docs/ELECTRONICS.md` (keep its pin tables, section 19,
  `deploy/raspberry-pi/config-hardware.txt` and `firmware/meter-pico/config.py` in step).
  `firmware/` is never imported by `canopener/`; `hardware/` will hold the KiCad board.
* **Measurements** (meters, probes, anything read besides CAN) go through `core/measure.py`
  (`MeasurementHub`, wall-clock timestamps like `CanFrame`); sources are in `core/meters.py`.
  A capture records them to `measurements.csv` and the report merges them with the CAN data.
* **Colours come from the theme** (`core/themes.py`): the handheld names them by role
  (`ui.color("dim")`, `ui.panel` / `ui.card`), the desktop uses the palette or `gui/themes.tint()`
  / `fill_style()`. Don't hard-code a colour a theme can't reach. Element Zero is the handheld's
  default; the desktop's is Standard (the system look).
* GUI code must work with both PySide6 and PyQt6: import from `canopener.gui.qt` and use fully
  scoped enums (`Qt.AlignmentFlag.AlignLeft`).
* **Codes and names: write them by hand, from public sources; never invent or copy them.** Short
  descriptions in our own plain words are the preferred way to cover a code, rather than leaving it
  out:
  * **SAE standard** names go in the built-in tables (`j1939/spn.py`, `addresses.py`, ...). Those
    tables are SAE-standard only. Word the names yourself: the J1939 Digital Annex can't be
    redistributed.
  * **Manufacturer-specific** codes go in a profile for that maker or machine, never in the
    built-in tables. That means J1939 SPNs 516096-524287, proprietary PGNs, and OBD-II
    P1xxx / B, C, U1xxx and the like: the same number means different things per maker. Use the
    profile's `"spns"`, `"pgns"` or `"emcy"`. Base them on a **public** source (the maker's
    published manual, fault-code list or bulletin) or on our own bus captures. Name the source in
    the profile's `"description"`.
  * **Never** from dealer-tool data, paid or licensed manuals, or anything under NDA, however it's
    reworded: those stay in the private plugin. Never copy text word for word, and if a code's
    meaning isn't confirmed, mark it unconfirmed (`?`) instead of guessing.
  * **Device knowledge** (what a controller is once it has said so: names, objects, EMCY format,
    clear method) goes in the device library, `canopener/devices/*.json` (`core/devices.py`), one
    file per maker, its `"source"` naming the public manual or our capture behind every fact.
    Dealer-tool files (e.g. Curtis CIT `.cdev`) never; those devices go in
    `~/.config/canopener/devices/` or the private plugin. Auto (`core/auto.py`) uses it.
  * Generic OBD-II code text is the obdex code book (`obd/data/`, CC0): regenerate it with
    `scripts/gen_obdex.py`, don't hand-edit it; likewise the VIN makers (`scripts/gen_wmi.py`,
    NHTSA vPIC). Car module addresses live in the vehicle library, `canopener/vehicles/*.json`
    (`scripts/gen_vehicles.py` drafts them from opendbc; hand-added entries name their source and
    stay `"sure": false` until a capture confirms them). OBDb signalsets are CC BY-SA 4.0: they
    may ship, but only as OBDb's own files, unchanged, kept apart from our data with their licence
    and credit (a separate work alongside the GPL code). Never edit them or merge them into our
    tables (that would be an adaptation, which has to be CC BY-SA or GPLv3); what we add or correct
    goes in files of our own, in OBDb's format, so it can also be offered upstream:
    `canopener/obdb_ours/<signalset name>.json` (`core/obdb.py`, `apply_ours`), each command with
    the years it's for and its `source` (our capture). What a car broadcasts unasked goes in
    `canopener/car_bus/*.json` (`core/car_bus.py`), each value with the `evidence` from our own capture. The sim profile is explicitly marked as simulated.
* **License: GPL-2.0-or-later.** Anything copied in must be GPL-2.0-compatible; keep attribution
  (README "License" and the copied file's header).
* The simulators' fault codes (J1939 `sim/machine.py`, CANopen `sim/canopen.py`, the car's modules
  `sim/obd.py`) are asserted by tests. Change both together.
* Protocols are per profile (`j1939`, `canopen`, `j1939+canopen`, `obd2`; generic profile for each in
  `profiles.GENERIC`). CANopen and J1939 share tabs but each shows only when the profile says so:
  check `profiles.speaks_j1939()` / `speaks_canopen()`, never "is it on the bus". Row sources are
  `core.canopen.source_name` ints (J1939 address, `node_src`, `id_src`). EMCY text is the CiA 301 class; OEM text only via a
  profile's `"emcy"`.
* Anything that runs as root goes through `core.interfaces.run_privileged` as explicit argv
  lists (never `sh -c` with user input). Keep `deploy/raspberry-pi/canopener.sudoers` matching
  the commands `setup_steps()` and `device/doom.install_steps()` produce (a test checks the latter).
* Doom (`device/doom.py`) is an optional download the user is asked about, never part of the
  install: no engine code, WADs or other game data in this repo or in `install.sh`.
* The handheld's button wiring is `deploy/raspberry-pi/config-controls.txt`: keep its key codes
  matching `device/input.DEFAULT_KEYS` (a test checks) and its pins out of the reserved buses.
* Pi-only work can happen on a Pi branch; bring `main` into it with `scripts/sync-from-main.sh` (a
  merge, never a rebase). Keep handheld changes to shared files small so those merges stay clean.
* First-plug-in adapter support lives in `deploy/linux/` (`install.sh` installs and updates;
  `adapter-setup.sh` adds drivers + the CANable udev rule / slcand unit). Keep the USB IDs in
  `70-canopener.rules` matching `interfaces.USB_SLCAN` (a test checks), and keep
  `docs/install/` in step with the installers.
* Plugins installed from GitHub (`core/plugin_repos.py`, sign-in `core/github.py`): standard library
  only, no root, git pull --ff-only, and the token goes to git only through `github.git_env` (never argv
  or `.git/config`). Never name a private repository in this public repo.
* **Bundled plugins** (`canopener/addons/`, listed in `plugins.BUNDLED`) are off until switched on
  (`plugins.bundled`) and use only the public plugin hooks, so each could move to its own repo.
  Logic in Qt/Pygame-free modules; `gui.py` / `device.py` imported only from their hooks. The Zapi
  console (`addons/zapi_console/`): a decoder in `protocol.py` lands together with its row in
  `docs/ZAPI-CONSOLE.md#findings`.
* **Serial lines** (`serialline/`, docs/SERIAL-SNIFFING.md): taps are listen-only unless opened with
  `allow_write=True`, and a front-end confirms each send like any other transmit. Chunks carry
  `time.time()` like `CanFrame`; a capture records them to `serial.log`, and the analysis lives in
  `core/serial_analysis.py`. Test protocols in `tests/` are made up and say so.
* Capture logic (tagging rules, saving, summaries) lives in `core/capture*.py` so the future
  on-device UI shares it; `gui/log_panel.py` is only the screen. Captures must stay recoverable:
  write `capture.json` / `markers.csv` on every change while recording.
* **Team access** (`core/team.py`, the server's `Team` / `/api/team`): standard library only.
  An install's key lives in `team.json` (mode 600) and reaches the server only in headers; the
  server keeps hashes of keys and invite codes. Withdrawal removes the plugin without asking;
  updates (team plugin, app, GitHub plugins: `core/startup_check.py`) install only after a yes.
  The serial (`core/install.serial`) and the server's `serial()` must agree (a test checks).
* Uploads (`core/upload.py`): standard library only; the server's token lives in
  `upload-token.json` (mode 600) or `CANOPENER_UPLOAD_TOKEN`, never in `settings.json`, argv or a
  URL. The GitHub uploader (`core/upload_github.py`) uses the `core.github` sign-in in API headers
  only and refuses public repositories. `deploy/upload-server/server.py` stays one standard-library file; keep its README's API
  table, `HttpUploader` and `tests/test_upload.py` in step. A capture's `README.md`
  (`core/capture_readme.py`) is rendered from `capture.json` alone, so it's rewritten on every change.

## Checking the app on a real vehicle

* **Reads only.** Nothing slow on a module (a full scan, a deep probe) while the vehicle moves, and
  nothing that changes it (clears, tests) unless its owner asks. The vehicle is test data for the
  app: findings about the vehicle itself get a line, not a chase.
* **CLI first for PIDs and codes**: text, timed, nothing to mis-navigate. `canopener-cli obd --elm
  --all` (codes, readiness, freeze frame, Mode 06), `obd --elm --watch 60`, `obd --elm --bench 10`,
  `car --elm --extended --obdb-unconfirmed --watch 60`, `car --elm --full` (parked, engine off).
  Only one program can hold a Bluetooth adapter: disconnect the app first. Set
  `CANOPENER_ELM_TRACE=FILE` to keep the adapter's raw text, and read it with
  `scripts/elm_trace.py` (`timing`, `pids`, `refresh`, `obdb`): anything raw, unnamed, implausible or
  slow is a lead. A capture made through an adapter has the same trace (`adapter_trace.txt`).
* **The handheld UI** for UI behaviour only (a page, a dialog, how Live refreshes); its keys are
  `device/input.DEFAULT_KEYS`.
* **The device has no battery-backed clock:** it boots at the last time it knew and the network
  corrects it later. Logs cope (`Capture.watch_clock`); keep it in mind reading times.
