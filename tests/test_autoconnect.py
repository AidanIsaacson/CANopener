"""core.autoconnect: what's set by hand, back to Auto, and what to offer once connected."""

from canopener.core import autoconnect, profiles, suggest
from canopener.core.settings import Settings


def test_manual_settings_and_back_to_auto(tmp_path):
    s = Settings(str(tmp_path / "settings.json"))
    autoconnect.reset(s)
    assert autoconnect.manual(s, two_ports=True) == []
    s.set("can.bitrate", 125000)
    s.set("can.listen_only", True)
    s.set("can.main_auto", False)
    assert autoconnect.manual(s, two_ports=True) == ["125k", "listen-only", "main bus picked by hand"]
    assert autoconnect.manual(s, two_ports=False) == ["125k", "listen-only"]
    s.set("can.source", "sim")
    assert autoconnect.manual(s)[0] == "not the CAN adapter"
    autoconnect.reset(s)
    assert autoconnect.manual(s, two_ports=True) == [] and s.get("can.source") == "socketcan"


def test_a_suggestion_says_what_it_found():
    p = profiles.parse_profile({"name": "Truck A", "protocol": "canopen", "signals": [
        {"name": "Lift input", "id": "0x1A2", "start": 3, "length": 1, "signed": True}]}, "truck-a")
    b = suggest.suggest({("11-bit", 0x1A2, None): [bytes([0, 0, 0, v, 0, 0, 0, 0]) for v in range(0, 200, 10)]}, [p])
    sug = autoconnect.Suggestion(None, b)
    assert not sug.empty and sug.values == 1 and sug.sources() == ["Truck A"]
    assert sug.summary() == "1 more value(s) are known from Truck A"
    assert sug.entries()[0]["observed"]["from"] == "Truck A"
    assert autoconnect.Suggestion().empty


def _session(frames):
    from canopener.core.session import Session
    s = Session(None)
    for f in frames:
        s.feed(f)
    return s


def test_identify_tells_j1939_canopen_and_plain_11_bit_apart():
    from canopener.can.frame import CanFrame
    j1939 = [CanFrame(0x0CF00400 + (i % 2) * 0x100, bytes(8)) for i in range(30)]
    s = _session(j1939)
    assert autoconnect.identify(s).protocol == profiles.J1939
    heartbeats = [CanFrame(0x705, b"\x05", extended=False) for _ in range(3)]
    s = _session(heartbeats)
    ident = autoconnect.identify(s)
    assert ident.protocol == profiles.CANOPEN and "1 node" in ident.text
    assert autoconnect.identify(_session(j1939 + heartbeats)).protocol == profiles.J1939_CANOPEN
    car = autoconnect.identify(_session([CanFrame(0x1A0, bytes(8), extended=False) for _ in range(20)]))
    assert car.protocol is None and car.std_only
    assert autoconnect.identify(_session([])).text == ""


def test_generic_for_switches_only_away_from_generic_profiles():
    ident = autoconnect.Identity(profiles.CANOPEN, "CANopen machine")
    generic = profiles.load_builtin("generic") if hasattr(profiles, "load_builtin") else None
    found = {p.id: p for p in profiles.available_profiles()[0]}
    assert autoconnect.generic_for(ident, found["generic"]) == profiles.GENERIC[profiles.CANOPEN]
    assert autoconnect.generic_for(ident, None) == profiles.GENERIC[profiles.CANOPEN]
    assert autoconnect.generic_for(ident, found[profiles.GENERIC[profiles.CANOPEN]]) is None
    mine = profiles.parse_profile({"name": "My loader", "protocol": "j1939"}, "my-loader")
    assert autoconnect.generic_for(ident, mine) is None          # picked for a machine: left alone
    assert autoconnect.generic_for(autoconnect.Identity(None, ""), found["generic"]) is None
    del generic


def test_ask_vehicle_finds_a_car_that_only_answers_when_asked():
    from canopener.core.connection import OBD_SIM, open_connection
    ups, opened = [], []

    def bring_up(name, br, listen_only):
        ups.append((name, br, listen_only))
        return True, "ok"

    def opener(name, br):
        if br != 250000:                     # the car is at 250k: nothing answers at 500k
            from canopener.core.connection import SIMULATOR
            conn = open_connection(SIMULATOR)
            conn.simulator.stop()
        else:
            conn = open_connection(OBD_SIM)
        opened.append(conn)
        return conn

    said = []
    got = autoconnect.ask_vehicle("can0", bring_up=bring_up, opener=opener, progress=said.append)
    try:
        assert got.connection is opened[-1] and got.bitrate == 250000 and got.addressing is not None
        assert ups == [("can0", 500000, False), ("can0", 250000, False)]     # normal mode: it asks
        assert said == ["Asking the vehicle at 500k", "Asking the vehicle at 250k"]
        assert not opened[0].session.running                     # the one that didn't answer was closed
    finally:
        got.connection.close()

    nothing = autoconnect.ask_vehicle("can0", bitrates=(500000,), bring_up=lambda *a: (False, "busy"))
    assert nothing.connection is None and "couldn't set the adapter" in nothing.why
