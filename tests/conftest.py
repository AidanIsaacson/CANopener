import os

import pytest

# --- Batches: run the tests for what you changed (docs/DEVELOPING.md#tests). Every test file is in
# one batch (test_batches.py checks), so `pytest -m car` etc. are complete for their part.
BATCHES = {
    "checks": ("cross-file checks: doc links, repo hygiene, every test in a batch",
               "docs_links repo_hygiene batches"),
    "forklift": ("J1939, CANopen, Auto and the scan engine against the simulators",
                 "auto canopen classify code_live dpf j1939 j1939_clear learn live pack_voltage "
                 "pallet_truck quiet_truck roles roster sdo_stream session_sim transport"),
    "profiles": ("profiles, signals, the Profile Builder, captures and what changed in them",
                 "capture capture_states capture_triggers changes fieldwatch guide importers labeling "
                 "machine_profiles places profile_features profile_sim profile_zapi profile_zapi_ac "
                 "signals_standard suggest text_signals units_profiles"),
    "car": ("OBD-II, UDS, KWP, K-line, the car scan, Bluetooth OBD adapters",
            "bluetooth car car_bus elm327 kline_probe kwp obd obd_client obd_protocol obd_sniffer system_stream uds"),
    "connection": ("CAN interfaces, the bitrate finder, adapters, transmit, log files",
                   "autoconnect honest_results interfaces_storage link logfile pythoncan socketcan transmit"),
    "handheld": ("the handheld UI (Pygame): its screens against the simulators, Wi-Fi", "device wifi"),
    "hardware": ("the handheld's installed options: buttons, battery, boot config, meters and calibration",
                 "bootconfig calibration diagnostics hardware measure"),
    "games": ("the handheld's hidden games and their CAN controls", "games"),
    "desktop": ("the desktop app (Qt) and its menu entry", "desktop gui"),
    "sharing": ("settings shared between programs, uploads, team access, remote help, plugins, updates",
                "plugin_repos remote settings_shared team updates upload upload_frontends upload_github"),
    "serial": ("serial lines and the Zapi console", "serial zapi_console"),
    "cli": ("canopener-cli", "cli"),
}
BATCH_OF = {f"test_{name}.py": batch for batch, (_, names) in BATCHES.items() for name in names.split()}
# Tests that take a second or more (mostly waiting on a simulator). `pytest -m "not slow"` runs the
# rest in about a minute; `pytest --record-slow` rewrites the list from that run's timings.
SLOW_FILE = os.path.join(os.path.dirname(__file__), "slow_tests.txt")
SLOW_S = 1.0


def _read_slow() -> set[str]:
    try:
        with open(SLOW_FILE) as f:
            return {line.strip() for line in f if line.strip() and not line.startswith("#")}
    except OSError:
        return set()


_times: dict | None = None         # nodeid -> seconds, while --record-slow


def pytest_addoption(parser):
    parser.addoption("--record-slow", action="store_true",
                     help=f"rewrite tests/slow_tests.txt from this run: the tests that took {SLOW_S:g} s or more")


def pytest_configure(config):
    global _times
    for name, (desc, _) in BATCHES.items():
        config.addinivalue_line("markers", f"{name}: {desc}")
    config.addinivalue_line("markers", f"slow: takes {SLOW_S:g} s or more (tests/slow_tests.txt)")
    _times = {} if config.getoption("--record-slow") else None


def pytest_collection_modifyitems(config, items):
    slow = _read_slow()
    for item in items:
        batch = BATCH_OF.get(item.path.name)
        if batch:
            item.add_marker(batch)
        if item.nodeid.split("[")[0] in slow:
            item.add_marker("slow")


def pytest_runtest_logreport(report):
    if _times is not None:                          # setup + call + teardown
        test = report.nodeid.split("[")[0]
        _times[test] = _times.get(test, 0.0) + report.duration


def pytest_sessionfinish(session, exitstatus):
    if not _times:
        return
    opt = session.config.option
    whole = not (opt.markexpr or opt.keyword or session.config.args_source == pytest.Config.ArgsSource.ARGS)
    # A part of the suite only knows its own tests' times: the rest of the list stays as it was.
    keep = set() if whole else {t for t in _read_slow() if t not in _times}
    slow = sorted(keep | {t for t, s in _times.items() if s >= SLOW_S})
    with open(SLOW_FILE, "w") as f:
        f.write(f"# Tests that took {SLOW_S:g} s or more, marked 'slow'. Rewritten by `pytest --record-slow`.\n")
        f.writelines(t + "\n" for t in slow)


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# An installed plugin (a private one adds a handheld tile, an upload server ...) must not change what
# these tests see. Tests that want a plugin name it in CANOPENER_PLUGINS.
os.environ.setdefault("CANOPENER_NO_INSTALLED_PLUGINS", "1")


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    """Keep tests away from the user's real ~/.config/canopener and reset profile overrides."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))     # ~/canopener (captures, logs) too
    try:
        # The GUI's QSettings("CANopener", "CANopener") is NativeFormat, which only follows
        # setPath for NativeFormat (XDG_CONFIG_HOME is read once per process). Point it here too.
        from canopener.gui.qt import QtCore
        QtCore.QSettings.setPath(QtCore.QSettings.Format.NativeFormat, QtCore.QSettings.Scope.UserScope,
                                 str(tmp_path / "qsettings"))
    except ImportError:             # no Qt: GUI tests are skipped anyway
        pass
    from canopener.core import profiles, sound
    monkeypatch.setattr(sound, "player", lambda: None)     # no beeping from the speaker while testing
    profiles.apply(None)
    yield
    profiles.apply(None)


@pytest.fixture
def sim_session():
    """A live Session connected to the simulator over an in-process virtual bus."""
    from canopener.core.connection import SIMULATOR, open_connection
    conn = open_connection(SIMULATOR, sim_seed=1)
    yield conn.session, conn.simulator
    conn.close()


@pytest.fixture
def fake_bt(tmp_path, monkeypatch):
    """core.bluetooth talking to tests/fake_bluetoothctl.py instead of BlueZ. Returns a function
    giving the stand-in's state (powered, paired, pin) as a dict, and one to change it."""
    import json
    import sys

    from canopener.core import bluetooth
    state = tmp_path / "bt_state.json"
    state.write_text(json.dumps({"powered": True, "paired": [], "pin": "1234"}))
    script = tmp_path / "bluetoothctl"
    fake = os.path.join(os.path.dirname(__file__), "fake_bluetoothctl.py")
    script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake}" "$@"\n')
    script.chmod(0o755)
    monkeypatch.setenv("FAKE_BT_STATE", str(state))
    monkeypatch.setattr(bluetooth, "BLUETOOTHCTL", str(script))

    class Fake:
        @staticmethod
        def state() -> dict:
            return json.loads(state.read_text())

        @staticmethod
        def set(**kw):
            st = json.loads(state.read_text())
            st.update(kw)
            state.write_text(json.dumps(st))
    return Fake
