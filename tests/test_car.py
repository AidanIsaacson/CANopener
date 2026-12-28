"""The car side: code book, VIN decode, module addressing, KWP2000 on CAN, OBD on UDS, the
tool-watch decoder, and the car scan against the simulated car (directly and through the
simulated Bluetooth OBD adapter)."""

import pytest

from canopener import uds
from canopener.core import carscan, connection, vehicles
from canopener.core.obd import ObdClient
from canopener.core.uds import UdsClient, probe, probe_many
from canopener.obd import codebook, onuds, vin
from canopener.sim.obd import SimModule
from canopener.uds import kwp, target
from canopener.uds.target import Target
from canopener.uds.watch import ToolWatch

HONDA_VIN = "1HGCM82633A004352"     # the simulators' VIN (a valid Honda VIN, check digit 3)


# --- code book (OBDex) -------------------------------------------------------------------------
def test_code_book_titles_and_help():
    assert codebook.title("P0420") == "Catalyst System Efficiency Below Threshold Bank 1"
    assert codebook.title("p0420 ") == codebook.title("P0420")
    assert codebook.title("P1ZZZ") == ""
    h = codebook.help_for("P0420")
    assert h is not None and h.description and h.causes and h.symptoms
    assert all(likely in ("likely", "possible", "less likely") for _cause, likely in h.causes)
    assert "Catalyst" in "\n".join(h.lines())
    assert "mil" in codebook.flags("P0420")
    assert codebook.help_for("P1ZZZ") is None
    assert "CC0" in codebook.SOURCE


# --- VIN (NHTSA vPIC) --------------------------------------------------------------------------
def test_vin_decode():
    v = vin.decode(HONDA_VIN)
    assert v.valid and v.check_ok and v.make == "Honda" and v.year == 2003
    assert v.country == "United States" and v.wmi == "1HG"
    assert "2003 Honda" in v.summary()
    bad = vin.decode(HONDA_VIN[:8] + "9" + HONDA_VIN[9:])
    assert bad.valid and not bad.check_ok
    assert any("check digit" in n.lower() for n in bad.notes())
    assert not vin.decode("not a vin").valid
    assert vin.clean(" 1hgcm82633a004352\n") == HONDA_VIN
    made_up = "1FDXX5GT0KD000001"                          # a made-up Ford chassis-cab VIN (WMI 1FD)
    made_up = made_up[:8] + vin.check_digit(made_up) + made_up[9:]
    cab = vin.decode(made_up)
    assert cab.check_ok and cab.vehicle_type.lower() == "incomplete vehicle"
    assert any("chassis cab" in n for n in cab.notes()) and not any("chassis cab" in n for n in v.notes())


def test_vin_model_year_cycle():
    # position 10 'E' is 1984 or 2014; a letter at position 7 (North American VINs) means 2010 on
    assert sorted(vin.model_years("JF1GPAA6XE8000000"))[:2] == [1984, 2014]
    assert vin.model_year("1F1GPAAH0E8000000") == 2014
    assert vin.model_year("1F1GPA6H0E8000000") == 1984
    assert vin.check_digit(HONDA_VIN) == "3"


# --- addressing --------------------------------------------------------------------------------
def test_target_parse_and_labels():
    t = target.parse("7B0")
    assert (t.request_id, t.response_id, t.extended) == (0x7B0, 0x7B8, False) and t.label() == "7B0"
    assert target.parse("241:641").response_id == 0x641
    f = target.parse("18DA28F1")
    assert f.extended and f.response_id == 0x18DAF128 and f.label() == "18DA28F1"
    assert target.fixed29(0x28) == f
    e = target.parse("750.0F")
    assert e.address == 0x0F and e.room == 6 and e.label() == "750.0F"
    assert Target(0x7E0, 0x7E8).room == 7
    with pytest.raises(ValueError):
        target.parse("zz")


# --- KWP2000 -----------------------------------------------------------------------------------
def test_kwp_codes_and_names():
    assert kwp.read_dtcs_by_status() == bytes([0x18, 0x02, 0xFF, 0x00])
    codes = kwp.parse_dtcs(bytes([0x58, 0x02, 0x92, 0x34, 0x60, 0x01, 0x33, 0x20]))
    assert [(c, kwp.state(s)) for c, s, _w in codes] == [("B1234", "Active"), ("P0133", "Stored")]
    assert kwp.status_words(0xE0)[-1] == "warning light on"
    assert kwp.option_name(0x8A) == "System supplier (KWP 0x8A)"
    assert kwp.option_name(0x45) == "Identification 0x45"
    with pytest.raises(ValueError):
        kwp.parse_dtcs(bytes([0x7F, 0x18, 0x11]))


# --- UDS code words, snapshots -----------------------------------------------------------------
def test_uds_code_words_and_snapshot_lines():
    assert uds.describe_code("C0035-13") == "Right Front Wheel Speed Sensor Supply: open circuit"
    assert uds.state(0x09) == "Active" and uds.state(0x08) == "Stored" and uds.state(0x04) == "Pending"
    snap = {"records": [{"record": 1, "values": [(0xF40D, b"\x30"), (0xF442, b"\x30\xd4"), (0x1234, b"\x01")],
                         "rest": b""}]}
    lines = uds.snapshot_lines(snap, {0x1234: {"name": "Pump", "mul": 2, "unit": "bar"}})
    assert lines == ["Snapshot record 1:", "  Vehicle speed: 48 km/h", "  Control module voltage: 12.5 V",
                     "  Pump: 2 bar"]
    assert uds.snapshot_lines({"records": []}) == ["No snapshot stored for this code."]


# --- OBD on UDS (SAE J1979-2) ------------------------------------------------------------------
def test_obd_on_uds_translation():
    assert onuds.request(0x01, 0x0C) == bytes([0x22, 0xF4, 0x0C])
    assert onuds.request(0x09, 0x02) == bytes([0x22, 0xF8, 0x02])
    assert onuds.request(0x03, None) == bytes([0x19, 0x42, 0x33, 0x08, 0xFF])
    assert onuds.request(0x04, None) == bytes([0x14, 0xFF, 0xFF, 0x33])
    assert onuds.request(0x02, 0x0C) is None                   # freeze frames have no translation
    assert onuds.response(0x01, 0x0C, bytes([0x62, 0xF4, 0x0C, 0x1A, 0xF8])) == bytes([0x41, 0x0C, 0x1A, 0xF8])
    assert onuds.response(0x09, 0x02, bytes([0x62, 0xF8, 0x02]) + b"VIN") == bytes([0x49, 0x02, 0x01]) + b"VIN"
    wwh = bytes([0x59, 0x42, 0x33, 0xFF, 0xFF, 0x04, 0x20, 0x04, 0x20, 0x00, 0x08])
    assert onuds.parse_codes(wwh) == [("P0420-00", 0x08)]
    assert onuds.response(0x03, None, wwh) == bytes([0x43, 0x01, 0x04, 0x20])
    assert onuds.response(0x01, 0x0C, bytes([0x7F, 0x22, 0x31])) == bytes([0x7F, 0x01, 0x31])


# --- watching a scan tool ----------------------------------------------------------------------
def test_tool_watch_pairs_and_marks():
    w = ToolWatch()
    w.feed(0x7B0, bytes([0x02, 0x10, 0x03, 0, 0, 0, 0, 0]), t=1.0)
    w.feed(0x7B8, bytes([0x06, 0x50, 0x03, 0x00, 0x32, 0x01, 0xF4, 0]), t=1.05)
    w.feed(0x7B0, bytes([0x04, 0x14, 0xFF, 0xFF, 0xFF, 0, 0, 0]), t=2.0)
    w.feed(0x7B8, bytes([0x03, 0x7F, 0x14, 0x78, 0, 0, 0, 0]), t=2.05)
    w.feed(0x7B8, bytes([0x01, 0x54, 0, 0, 0, 0, 0, 0]), t=2.5)
    assert w.pairs == {0x7B8: 0x7B0}
    assert len(w.exchanges) == 2
    clear = w.exchanges[1]
    assert clear.changes and clear.ok and clear.pending == 1
    lines = w.lines()
    assert len(lines) == 2 and " ! " in lines[1] and "lear" in lines[1]


# --- vehicle library (opendbc) -----------------------------------------------------------------
def test_vehicle_library():
    makers = vehicles.load()
    honda = vehicles.for_make("Honda", makers)
    assert honda is not None and "opendbc" in honda.source
    kinds = {h.kind for h in honda.hints}
    assert {"abs", "airbag"} <= kinds
    assert all(not h.sure for h in honda.hints)            # addresses seen on some models: a guess
    assert vehicles.for_make("Lexus / Toyota", makers) is not None
    assert vehicles.for_make("Nobody Motors", makers) is None


# --- the car scan against the simulator --------------------------------------------------------
@pytest.fixture
def car():
    conn = connection.open_connection(connection.OBD_SIM)
    yield conn
    conn.close()


def _by_name(report, name):
    return next(m for m in report.modules if m.name == name)


def test_quick_scan_finds_and_names_modules(car):
    steps = []
    sc = carscan.CarScan(car.session, on_step=steps.append)
    rep = sc.run()
    assert rep.vin == HONDA_VIN and rep.maker.startswith("Honda") and rep.obd.startswith("classic")
    assert {m.where() for m in rep.modules} == {"7E0", "7E1", "18DA28F1", "18DA53F1", "18DA30F1"}
    vsa = _by_name(rep, "VSA")
    assert vsa.kind == "abs" and vsa.kind_sure and vsa.protocol == "uds"
    assert {(c.code, c.state) for c in vsa.codes} == {("C0035-13", "Active"), ("C0040-00", "Stored")}
    srs = _by_name(rep, "SRS")
    assert [c.code for c in srs.codes] == ["B0001-13"] and srs.title() == "Airbags (SRS)"
    assert _by_name(rep, "EPS").codes == []
    engine = next(m for m in rep.modules if m.where() == "7E0")
    assert {"P0420", "P0133"} <= {c.code for c in engine.codes}
    assert any("permanent" in c.words for c in engine.codes)       # said of the same fault, not a second one
    assert len({c.base for c in engine.codes}) == len(engine.codes)
    assert rep.gaps and "quick scan" in rep.gaps[0]
    assert steps and all(s.line() for s in steps)
    text = "\n".join(rep.lines())
    assert "C0035-13" in text and "Every step" in text


def test_snapshot_clear_and_reread(car):
    sc = carscan.CarScan(car.session)
    rep = sc.run()
    snap = sc.read_snapshot(_by_name(rep, "VSA"), "C0035-13")
    assert "  Vehicle speed: 48 km/h" in snap["lines"]
    srs = _by_name(rep, "SRS")
    assert sc.clear(srs) == (True, "cleared")
    sc.reread(srs)
    assert srs.codes == [] and car.simulator.module("SRS").dtcs == []
    results = sc.clear_all()
    assert all(ok for ok, _msg in results.values())
    assert car.simulator.cleared and car.simulator.module("VSA").dtcs == []


def test_full_scan_finds_kwp_body_module_and_only_reads(car):
    """The full scan's sweep finds the KWP body module, and it sends reads and TesterPresent only:
    nothing that changes a module."""
    sent = []
    car.session.add_listener(lambda fr: fr.tx and sent.append(bytes(fr.data)))
    real_send = car.session.backend.send

    def spy(frame):
        sent.append(bytes(frame.data))
        return real_send(frame)

    car.session.backend.send = spy
    rep = carscan.CarScan(car.session, full=True).run()
    body = next(m for m in rep.modules if m.where() == "740")
    assert body.protocol == "kwp" and body.found_by == "sweep" and body.name == "BODY CONTROL"
    assert body.kind == "body" and body.kind_sure
    assert [(c.code, c.state) for c in body.codes] == [("B1234", "Active")]
    assert rep.asked > 400 and len(rep.modules) == 6
    services = set()
    for data in sent:
        if data[0] >> 4 == 0:
            services.add(data[1])
        elif data[0] >> 4 == 1:
            services.add(data[2])
    assert services and not services & {0x14, 0x04, 0x11, 0x2E, 0x2F, 0x31, 0x27, 0x10}
    assert car.simulator.module("SRS").dtcs and not car.simulator.cleared


def test_a_quick_scan_asks_the_modules_an_earlier_full_scan_found(car):
    """A full scan keeps what only its sweep found, by VIN (core.car_memory "modules"); the next
    quick scan of the same car asks them too, and says why."""
    from canopener.core import car_memory
    quick = carscan.CarScan(car.session).run()
    assert quick.vin and not any(m.where() == "740" for m in quick.modules)
    full = carscan.CarScan(car.session, full=True).run()
    assert any(s.text.startswith("Kept 1 module(s) only a full scan found") for s in full.steps)
    kept = car_memory.modules(full.vin)
    assert [(m["request"], m["response"], m["extended"]) for m in kept] == [(0x740, 0x748, False)]
    assert kept[0]["title"].startswith("Body")
    again = carscan.CarScan(car.session).run()
    body = next(m for m in again.modules if m.where() == "740")
    assert body.found_by.startswith("found by an earlier full scan of this car") and body.codes
    assert not car_memory.remember_modules(full.vin, kept)          # nothing new: not written again


def test_probe_many_matches_one_by_one(car):
    targets = [target.fixed29(a) for a in (0x28, 0x29, 0x53)] + [Target(0x740, 0x748), Target(0x741, 0x749)]
    got = probe_many(car.session, targets)
    assert set(got) == {0, 2, 3}
    assert got[0] == bytes([0x7E, 0x00])
    assert probe(car.session, targets[3]) == bytes([0x7E, 0x00])
    assert probe(car.session, targets[4], 0.1) == b""


def test_kwp_module_refuses_uds_reads(car):
    c = UdsClient(car.session, target=Target(0x740, 0x748), timeout=0.5)
    try:
        with pytest.raises(uds.UdsError):
            c.read_dtcs()
        assert [code for code, _s, _w in c.kwp_read_dtcs()] == ["B1234"]
    finally:
        c.close()


def test_obd_on_uds_car():
    conn = connection.open_connection(connection.OBD_SIM, "uds")
    try:
        rep = carscan.CarScan(conn.session).run()
        assert "J1979-2" in rep.obd and rep.vin == HONDA_VIN
        engine = next(m for m in rep.modules if m.where() == "7E0")
        assert {"P0420", "P0133", "P0171"} <= {c.code for c in engine.codes}
    finally:
        conn.close()


# --- through the simulated Bluetooth OBD adapter -----------------------------------------------
def test_scan_through_obd_adapter_switches_width():
    conn = connection.open_connection(connection.ELM_SIM, "sim")
    try:
        rep = carscan.CarScan(conn.session).run()
        assert {"18DA28F1", "18DA53F1", "7E0"} <= {m.where() for m in rep.modules}
        assert [c.code for c in _by_name(rep, "SRS").codes] == ["B0001-13"]
        # and back on 11-bit for OBD-II afterwards
        client = ObdClient(conn.session)
        assert client.read_vin() == HONDA_VIN
        assert conn.session.backend.home_protocol == "6"
    finally:
        conn.close()


def test_obd_adapter_finds_obd_on_uds_car():
    conn = connection.open_connection(connection.ELM_SIM, "sim:uds")
    try:
        rep = carscan.CarScan(conn.session).run()
        assert "J1979-2" in rep.obd and rep.vin == HONDA_VIN
    finally:
        conn.close()


def test_obd_adapter_flow_control_for_own_answer_id():
    """A GM-style module answering 0x400 above its request ID: a long answer needs the adapter's
    flow control sent to the request ID (ATFCSH), not to the answer ID - 8."""
    conn = connection.open_connection(connection.ELM_SIM, "sim")
    try:
        conn.simulator.car.modules.append(SimModule(
            "GM", "uds", 0x241, 0x641, False, dtcs=[], ident={0xF187: b"12345678-LONG-PART-NUMBER"}))
        c = UdsClient(conn.session, target=Target(0x241, 0x641), timeout=1.0)
        try:
            assert c.read_data_by_identifier(0xF187) == b"12345678-LONG-PART-NUMBER"
        finally:
            c.close()
        assert any(cmd.replace(" ", "").upper() == "ATFCSH241" for cmd in conn.simulator.adapter.commands)

        # an OBDb command with 'fcm1' gets the same, even where the answer ID is the usual + 8
        from canopener.core import obdb
        conn.simulator.car.modules.append(SimModule(
            "BODY2", "uds", 0x752, 0x75A, False, dtcs=[], ident={0x1022: b"\x01\x02\x03\x04\x05\x06\x07\x08"}))
        s = obdb.parse({"commands": [{"hdr": "752", "fcm1": True, "tmo": "64", "cmd": {"22": "1022"}, "freq": 1,
                                      "signals": [{"id": "X", "name": "X", "fmt": {"bix": 56, "len": 8, "max": 255,
                                                                                    "unit": "scalar"}}]}]})
        before = len(conn.simulator.adapter.commands)
        (cmd, values), = obdb.read_once(conn.session, s.commands)
        assert values[0][1] == 8.0
        assert any(c.replace(" ", "").upper() == "ATFCSH752" for c in conn.simulator.adapter.commands[before:])
    finally:
        conn.close()


# --- OBDb signalsets (extended live data) -------------------------------------------------------
# A made-up signalset in OBDb's format, for the simulator's made-up wheel-speed identifier 0x4001.
MADE_UP_SIGNALSET = {
    "commands": [
        {"hdr": "DA28", "rax": "28", "cmd": {"22": "4001"}, "freq": 1,
         "signals": [{"id": "SIM_WS_FL", "path": "Wheels", "name": "Front left wheel speed",
                      "fmt": {"len": 8, "unit": "kilometersPerHour", "max": 255}},
                     {"id": "SIM_WS_RR", "path": "Wheels", "name": "Rear right wheel speed",
                      "fmt": {"bix": 24, "len": 8, "unit": "kilometersPerHour", "max": 255}}]},
        {"hdr": "7E0", "dbg": True, "cmd": {"22": "4002"}, "freq": 1,
         "signals": [{"id": "SIM_DBG", "fmt": {"len": 8}}]},
        {"hdr": "7E0", "cmd": {"2E": "4002"}, "freq": 1, "signals": [{"id": "SIM_WRITE", "fmt": {"len": 8}}]},
    ],
    "synthetics": [{"id": "SIM_WS_RATIO", "name": "Front left / rear right", "path": "Wheels", "max": 2,
                    "unit": "scalar", "formula": {"op": "ratio", "a": "SIM_WS_FL", "b": "SIM_WS_RR"}}]}


def test_obdb_signalset_import_pick_and_read(car, tmp_path, monkeypatch):
    import json

    from canopener.core import config, obdb
    from canopener.core.live import ObdLiveData
    from canopener.core.obd_stream import ObdStreamer
    monkeypatch.setattr(config, "config_dir", lambda: str(tmp_path))
    src = tmp_path / "Honda-Simcar.json"
    src.write_text(json.dumps(MADE_UP_SIGNALSET))
    dest, s = obdb.import_file(str(src))
    assert obdb.installed() == ["Honda-Simcar"] and s.count() == 2 and s.count(debug=True) == 3
    assert all(c.request[0] != 0x2E for c in s.commands) and "isn't a read" in s.skipped[0][1]
    assert s.commands[0].target.request_id == 0x18DA28F1 and s.commands[0].target.response_id == 0x18DAF128
    with pytest.raises(ValueError):
        obdb.import_file(str(src), "../evil")

    sc = carscan.CarScan(car.session)
    rep = sc.run()
    assert rep.extended == "Honda-Simcar" and "only Honda" in rep.extended_why
    got = obdb.read_once(car.session, sc.obdb_commands)
    values = {sdef.id: (v, sdef.unit) for _c, vals in got for sdef, v in vals}
    assert values == {"SIM_WS_FL": (48.0, "km/h"), "SIM_WS_RR": (48.0, "km/h")}
    assert carscan.CarScan(car.session).use_extended("-") == ""

    # streamed: the answers land in the Live model, decoded passively
    live = ObdLiveData()
    live.use_obdb(sc.obdb_decoder())
    st = ObdStreamer(ObdClient(car.session))
    st.extra = sc.obdb_commands
    st.start([])
    try:
        import time
        end = time.time() + 5
        while time.time() < end and len(live.order) < 3:
            live.sample(car.session)
            time.sleep(0.1)
    finally:
        st.stop()
    rows = [live.rows[k] for k in live.order]
    assert {r.sig.name for r in rows} == {"Front left wheel speed", "Rear right wheel speed", "Front left / rear right"}
    assert live.ids(rows[0]) == ("OBDb", "18DAF128") and rows[0].value == 48.0


def test_obdb_format_follows_the_schema_and_reference_decoder(tmp_path):
    """Each rule of OBDb's format as its schema and reference decoder define it (made-up values)."""
    import json
    import os

    from canopener.core import obdb
    sd = obdb._signal
    # scale, then hold to min (default 0) .. max, then 'no value' at nullmin / nullmax
    assert sd({"fmt": {"len": 8, "add": -40, "max": 215, "unit": "celsius"}}).decode(b"\x10") == 0.0
    assert sd({"fmt": {"len": 8, "add": -40, "min": -40, "max": 215, "unit": "celsius"}}).decode(b"\x10") == -24.0
    assert sd({"fmt": {"len": 8, "max": 255, "nullmax": 255, "unit": "scalar"}}).decode(b"\xff") is None
    assert sd({"fmt": {"len": 16, "max": 65535, "unit": "rpm", "div": 4}}).decode(b"\x10\x00") == 1024.0
    assert sd({"fmt": {"len": 16, "blsb": True, "max": 65535, "unit": "rpm"}}).decode(b"\x00\x10") == 4096.0
    assert sd({"fmt": {"len": 8, "sign": True, "min": -128, "max": 127, "unit": "degrees"}}).decode(b"\xfe") == -2.0
    # a map gives the value (synthetics use it) and shows the description; unmapped: nothing
    m = sd({"fmt": {"len": 8, "map": {"1": {"value": "KM", "description": "Kilometers"}, "2": "MI"}}})
    assert m.decode(b"\x01") == "KM" and m.shown("KM") == "Kilometers" and m.decode(b"\x02") == "MI"
    assert m.decode(b"\x07") is None
    assert sd({"fmt": {"len": 1, "max": 1, "unit": "offon"}}).shown(1) == "On"
    assert sd({"fmt": {"len": 1, "max": 1, "unit": "noyes"}}).shown(0) == "No"
    assert sd({"fmt": {"len": 24, "max": 1, "unit": "ascii"}}).decode(b"ABC") == "ABC"

    # model years: inclusive, 'from' after 'to' means outside the range, or'd with the years
    f = obdb.Filter.from_json
    assert f({"from": 2012, "to": 2016}).matches(2014) and not f({"from": 2012, "to": 2016}).matches(2018)
    assert f({"from": 2021, "to": 2010}).matches(2022) and not f({"from": 2021, "to": 2010}).matches(2015)
    assert f({"to": 2010, "years": [2014]}).matches(2014)

    doc = {"commands": [
        {"hdr": "7A2", "tmo": "64", "fcm1": True, "cmd": {"22": "1135"}, "freq": 5,
         "dbgfilter": {"to": 2010, "from": 2026},
         "signals": [{"id": "RAW", "name": "Odometer raw", "hidden": True,
                      "fmt": {"len": 16, "max": 65535, "unit": "unknown"}},
                     {"id": "UNIT", "name": "Odometer unit", "fmt": {"bix": 16, "len": 8, "map": {
                         "1": {"value": "KM", "description": "Kilometers"},
                         "2": {"value": "MI", "description": "Miles"}}}}]},
        {"hdr": "DA30", "rax": "30", "pri": "18", "cmd": {"22": "0101"}, "freq": 1, "din": "03", "dout": "01",
         "filter": {"from": 2015},
         "signals": [{"id": "A", "name": "A", "fmt": {"len": 8, "max": 255, "unit": "volts"}}]},
        {"hdr": "DA31", "rax": "18DBF131", "cmd": {"22": "0102"}, "freq": 1,
         "signals": [{"id": "B", "name": "B", "fmt": {"len": 8, "max": 255, "unit": "volts"}}]},
        {"hdr": "7E0", "cmd": {"22": "0103"}, "freq": 1, "din": "02",
         "signals": [{"id": "C", "name": "C", "fmt": {"len": 8, "max": 255, "unit": "volts"}}]},
        {"hdr": "7E0", "proto": "14230", "cmd": {"21": "01"}, "freq": 1,
         "signals": [{"id": "D", "name": "D", "fmt": {"len": 8, "max": 255, "unit": "volts"}}]}],
        "synthetics": [{"id": "ODO", "name": "Odometer", "path": "Trips", "max": 999999, "unit": "kilometers",
                        "formula": {"op": "unit", "value": "RAW", "key": "UNIT",
                                    "units": {"KM": "kilometers", "MI": "miles"}}}],
        "ecu": [{"hdr": "7A2", "type": "body"}]}
    s = obdb.parse(doc, "Madeup-Car")
    odo, a, b = s.commands
    assert odo.timeout == 0.4 and odo.flow_control and odo.freq == 5 and odo.id == "7A2.221135"
    assert odo.is_debug(2008) and not odo.is_debug(2014) and not odo.is_debug(None)
    assert (a.target.request_id, a.target.response_id) == (0x18DA30F1, 0x18DAF130)
    assert (a.session_in, a.session_out) == (3, 1)
    assert b.target.response_id == 0x18DBF131
    assert sorted(why for _w, why in s.skipped) == ["a K-line command: not asked yet",
                                                     "needs diagnostic session 02, which a read doesn't enter"]
    assert s.for_year(2008) == [b] and s.for_year(2014) == [odo, b] and s.for_year(2016) == [odo, a, b]
    assert s.count(2016) == 3 and s.module_kind(odo) == "body"

    # values OBDb is still checking for a year: left out unless asked for, then marked ?
    assert s.pick_commands(2008) == [b]
    assert s.pick_commands(2008, unconfirmed=True) == [odo, b]
    assert all(sig.unconfirmed for sig in odo.signals) and not b.signals[0].unconfirmed
    assert s.synthetics[0].unconfirmed
    from canopener.core.live import ObdbSignal
    assert ObdbSignal(odo.signals[1], []).name.endswith(" ?")
    assert s.pick_commands(2014, unconfirmed=True) == [odo, b] and not odo.signals[0].unconfirmed
    assert not s.synthetics[0].unconfirmed

    dec = obdb.Decoder(s.commands, s.synthetics_for(s.commands))
    got = dec.feed(0x7AA, False, bytes([0x06, 0x62, 0x11, 0x35, 0x03, 0xE8, 0x02]))
    shown = {d.id: (v, d.unit) for _e, d, v in got}
    assert shown == {"UNIT": ("Miles", ""), "ODO": (1000.0, "mi")}           # the raw count is hidden

    # a model's year files: the narrowest range holding the year wins whole, else default.json
    src = tmp_path / "Madeup-Car" / "signalsets" / "v3"
    src.mkdir(parents=True)
    (src / "default.json").write_text(json.dumps(doc))
    (src / "2015-2030.json").write_text(json.dumps({"commands": doc["commands"][1:3]}))
    (src / "2016-2018.json").write_text(json.dumps({"commands": doc["commands"][2:3]}))
    (tmp_path / "Madeup-Car" / "LICENSE").write_text("CC BY-SA 4.0")
    dest, _s = obdb.import_file(str(tmp_path / "Madeup-Car"), folder=str(tmp_path / "installed"))
    assert sorted(os.listdir(dest)) == ["2015-2030.json", "2016-2018.json", "LICENSE", "default.json"]
    assert obdb.installed(str(tmp_path / "installed")) == ["Madeup-Car"]
    assert [os.path.basename(obdb.load(dest, y).path) for y in (2010, 2015, 2017, None)] == \
        ["default.json", "2015-2030.json", "2016-2018.json", "default.json"]
    for name in os.listdir(src):                # installed unchanged
        assert (src / name).read_bytes() == open(os.path.join(dest, name), "rb").read()

    # each command at its own interval
    assert obdb.due(s.commands, {id(odo): 100.0}, now=102.0) == [a, b]


def test_obdb_stream_drops_refused_backs_off_silent_and_shares_time(monkeypatch):
    """A signalset covers many engines and years: what this car refuses isn't asked again, what
    it never answers is asked now and then, and the standard values keep their pace."""
    from types import SimpleNamespace

    from canopener import uds
    from canopener.core import obd_stream, obdb
    from canopener.uds.target import Target

    def cmd(did):
        return obdb.Command(Target(0x7E0, 0x7E8), bytes([0x22, 0x20, did]), [SimpleNamespace(hidden=False)])
    good, refused, silent, busy = cmd(1), cmd(2), cmd(3), cmd(4)
    answers = {1: b"\x62\x20\x01\x10", 2: b"\x7f\x22\x31", 4: b"\x7f\x22\x22"}

    def ask(_client, c, _timeout):
        a = answers.get(c.request[2])
        if a is None:
            raise uds.UdsError("no answer from module 7E0")
        return a
    monkeypatch.setattr(obdb, "ask", ask)
    monkeypatch.setattr(obdb, "client_for", lambda *a: None)
    st = obd_stream.ObdStreamer(SimpleNamespace(session=None, available=True))
    st.extra = [good, refused, silent, busy]
    t = 1000.0
    for _ in range(obd_stream.SILENT_AFTER):
        for c in st._due_extra(t):
            st._ask(c)
            st._last[id(c)] = t
        t += 2.0
    due = st._due_extra(t)
    assert good in due and busy in due             # 'conditions not correct' may pass: keep asking
    assert refused not in due and silent not in due
    assert st._due_extra(t + obd_stream.SILENT_EVERY).count(silent) == 1
    why = dict((id(c), w) for c, w in st.not_asked())
    assert why[id(refused)] == "refused: request out of range" and why[id(silent)].startswith("no answer")
    assert st.not_asked_lines() == ["OBDb: 1 value from 7E0 asked less (no answer, asked every 60 s)",
                                    "OBDb: 1 value from 7E0 not asked again (refused: request out of range)"]
    # longest-waiting first, so a time share can't starve the tail of a long list
    st._last[id(good)], st._last[id(busy)] = t + 5, t + 1
    assert st._due_extra(t + 10)[:2] == [busy, good]


def test_obdb_ours_corrects_drops_and_confirms_for_its_years(tmp_path, monkeypatch):
    """Our own file sits over OBDb's unchanged one: for the years it names it replaces a command,
    leaves one out, or marks OBDb's as confirmed; other years see OBDb's file as it is (made-up)."""
    import json

    from canopener.core import config, obdb
    monkeypatch.setattr(config, "config_dir", lambda: str(tmp_path))
    theirs = {"commands": [
        {"hdr": "7E2", "rax": "7EA", "cmd": {"22": "1942"}, "freq": 1, "dbg": True,
         "signals": [{"id": "T_OSS", "name": "Output", "fmt": {"len": 8, "div": 4, "max": 63.75, "unit": "rpm"}}]},
        {"hdr": "7E0", "rax": "7E8", "cmd": {"22": "20E3"}, "freq": 1, "dbg": True,
         "signals": [{"id": "T_BOOST", "name": "Boost", "fmt": {"len": 16, "div": 100, "unit": "kilopascal"}}]},
        {"hdr": "7E0", "rax": "7E8", "cmd": {"22": "000D"}, "freq": 1, "dbg": True,
         "signals": [{"id": "T_VSS", "name": "Speed", "fmt": {"len": 8, "unit": "kilometersPerHour", "max": 255}}]}]}
    (tmp_path / "obdb").mkdir()
    (tmp_path / "obdb" / "Honda-Simcar.json").write_text(json.dumps(theirs))
    year = {"years": [2013]}
    ours = {"commands": [
        {"hdr": "7E2", "cmd": {"22": "1942"}, "filter": year, "source": "made-up capture",
         "signals": [{"id": "O_OSS", "name": "Output shaft",
                      "fmt": {"len": 16, "div": 8, "max": 8191, "unit": "rpm"}}]},
        {"hdr": "7E0", "cmd": {"22": "20E3"}, "filter": year, "source": "stays 0 under boost", "signals": []}],
        "confirmed": [{"hdr": "7E0", "cmd": {"22": "000D"}, "filter": year, "source": "same as 01 0D"}]}
    (tmp_path / "obdb-ours").mkdir()
    (tmp_path / "obdb-ours" / "Honda-Simcar.json").write_text(json.dumps(ours))
    path = obdb.path_of("Honda-Simcar")

    s = obdb.load(path, 2013)
    by_id = {c.signals[0].id: c for c in s.commands}
    assert set(by_id) == {"O_OSS", "T_VSS"}                     # boost left out, output shaft ours
    assert by_id["O_OSS"].signals[0].decode(bytes.fromhex("4808")) == 2305.0
    assert by_id["O_OSS"].signals[0].source == "made-up capture"
    assert [c.signals[0].id for c in s.pick_commands(2013)] == ["T_VSS", "O_OSS"]   # both confirmed for 2013
    assert [how.split(":")[0] for _w, how in s.ours] == \
        ["corrected for 2013", "not on 2013", "confirmed for 2013"]
    other = obdb.load(path, 2015)                                # another year: OBDb's own, all unconfirmed
    assert {c.signals[0].id for c in other.commands} == {"T_OSS", "T_BOOST", "T_VSS"}
    assert other.pick_commands(2015) == [] and other.ours == []
    assert obdb.load(path).ours == []                            # no year known: nothing of ours applied


def test_shipped_obdb_ours_files_are_readable_and_say_where_from():
    import glob
    import json
    import os

    from canopener.core import obdb
    files = glob.glob(os.path.join(obdb.ours_dirs()[1], "*.json"))
    assert files
    for f in files:
        doc = json.load(open(f))
        assert doc.get("notice")
        for c in doc.get("commands", []) + doc.get("confirmed", []):
            assert c.get("source") and c.get("filter"), (f, c)  # evidence, and the years it's for
            obdb._wire(c)                                        # a command we can send


def test_car_memory_keeps_refusals_per_vin_and_the_next_connection_skips_them(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from canopener import uds
    from canopener.core import car_memory, config, obd_stream, obdb
    from canopener.uds.target import Target
    monkeypatch.setattr(config, "config_dir", lambda: str(tmp_path))

    def cmd(tx, did):
        c = obdb.Command(Target(tx, tx + 8), bytes([0x22, 0x20, did]), [SimpleNamespace(hidden=False, id=f"S{did}")])
        c.id = f"{tx:03X}.2220{did:02X}"
        return c

    def streamer(answers):
        def ask(_client, c, _timeout):
            a = answers.get(c.id)
            if a is None:
                raise uds.UdsError("no answer")
            return a
        monkeypatch.setattr(obdb, "ask", ask)
        monkeypatch.setattr(obdb, "client_for", lambda *a: None)
        st = obd_stream.ObdStreamer(SimpleNamespace(session=None, available=True))
        st.extra = [cmd(0x7E0, 1), cmd(0x7E0, 2), cmd(0x7E4, 3)]
        return st
    vin = "1GCTEST0000000001"
    st = streamer({"7E0.222001": b"\x62\x20\x01\x10", "7E0.222002": b"\x7f\x22\x31"})
    for _ in range(obd_stream.SILENT_AFTER):
        for c in list(st.extra):
            st._ask(c)
    assert car_memory.remember(vin, "Chevrolet-Simcar", 2013, st)
    mem = car_memory.recall(vin, "Chevrolet-Simcar")
    assert mem["refused"] == {"7E0.222002": "refused: request out of range"}
    assert mem["silent_modules"] == ["7E4"] and mem["answered"] == ["7E0.222001"]
    assert car_memory.recall(vin, "Other-Signalset") == {} and car_memory.recall("not a vin") == {}
    assert "1 refused" in car_memory.summary(mem) and "7E4" in car_memory.summary(mem)

    st2 = streamer({})                                            # the next connection
    st2.recall(mem)
    due = st2._due_extra()
    assert [c.id for c in due] == ["7E0.222001"]                  # refused and silent ones not asked
    assert any("remembered from" in why for _c, why in st2.not_asked())
    st2.forget()
    assert len(st2._due_extra()) == 3
    assert car_memory.forget(vin) and car_memory.recall(vin) == {}


def test_obdb_stream_groups_a_round_by_module():
    """Each switch between modules costs an ELM adapter several setup commands: a round's OBDb
    commands go module by module, the one waiting longest first."""
    from types import SimpleNamespace

    from canopener.core import obd_stream, obdb
    from canopener.uds.target import Target

    def cmd(tx, did):
        c = obdb.Command(Target(tx, tx + 8), bytes([0x22, 0x20, did]), [SimpleNamespace(hidden=False, id=f"S{did}")])
        c.id = f"{tx:03X}.2220{did:02X}"
        return c
    st = obd_stream.ObdStreamer(SimpleNamespace(session=None, available=True))
    st.extra = [cmd(0x7E0, 1), cmd(0x7E2, 2), cmd(0x7E0, 3), cmd(0x7E2, 4), cmd(0x7E0, 5)]
    st._last = {id(st.extra[1]): 1.0}                  # 7E2's 2 has waited since t=1, the rest since 0
    due = st._due_extra(now=100.0)
    assert [c.id[:3] for c in due] == ["7E0"] * 3 + ["7E2"] * 2
    assert [c.id for c in due][3:] == ["7E2.222004", "7E2.222002"]      # within a module: longest-waiting first


def test_a_quick_scan_asks_the_modules_the_obdb_signalset_reads(car, tmp_path, monkeypatch):
    # 2019 F-550, 2026-12-14: the Ford signalset reads the body module at 726, which isn't in the
    # vehicle library, so only a full scan found it (with 4 codes). Now the quick scan asks it too.
    import json

    from canopener.core import config
    monkeypatch.setattr(config, "config_dir", lambda: str(tmp_path))
    theirs = {"commands": [
        {"hdr": "7A0", "cmd": {"22": "4001"}, "freq": 1, "signals": [{"id": "SIM_A", "fmt": {"len": 8}}]},
        {"hdr": "7DF", "rax": "7E9", "cmd": {"22": "4003"}, "freq": 1,
         "signals": [{"id": "SIM_B", "fmt": {"len": 8}}]}]}
    (tmp_path / "obdb").mkdir()
    (tmp_path / "obdb" / "Honda-Simcar.json").write_text(json.dumps(theirs))
    sc = carscan.CarScan(car.session)
    sc.run()
    plan = {(t.request_id, why) for t, why, _h in sc._plan()}
    assert (0x7A0, "OBDb signalset") in plan                       # asked, though nothing answers there
    assert not any(rid == 0x7DF for rid, _why in plan)             # never the functional address
    off = carscan.CarScan(car.session, extended_choice="-")
    off.run()
    assert not any(why == "OBDb signalset" for _t, why, _h in off._plan())


def test_an_obdb_value_of_ours_carries_its_evidence_to_live_data():
    """Our own OBDb additions (obdb_ours "source") say where they came from: ``ours`` on the
    handheld's Live row, ``verified`` in the desktop's tooltip; OBDb's own values say nothing."""
    from types import SimpleNamespace

    from canopener.core.live import ObdbSignal
    mine = ObdbSignal(SimpleNamespace(source="our capture, 2013 Silverado HD", name="Engine speed", unit="rpm",
                                      path="Transmission", lo=None, hi=None), [])
    theirs = ObdbSignal(SimpleNamespace(source="", name="Gear", unit="", path="", lo=None, hi=None), [])
    assert mine.ours == "our capture, 2013 Silverado HD"
    assert mine.verified == "our own recording (our capture, 2013 Silverado HD)"
    assert theirs.ours == "" and theirs.verified == ""


def test_what_live_data_teaches_keeps_the_modules_a_full_scan_found():
    from types import SimpleNamespace

    from canopener.core import car_memory
    vin = "1FDUF5HT0KDA00001"
    m = {"request": 0x726, "response": 0x72E, "extended": False, "address": None, "title": "Body", "found": ""}
    assert car_memory.remember_modules(vin, [m])
    learned = {"refused": {"22F190": "not supported"}, "silent_modules": [], "answered": ["22DD01"],
               "heard_modules": []}
    assert car_memory.remember(vin, "Ford-F-550", 2019, SimpleNamespace(learned=lambda: learned))
    assert [x["request"] for x in car_memory.modules(vin)] == [0x726]
    assert car_memory.recall(vin, "Ford-F-550")["answered"] == ["22DD01"]
    assert car_memory.forget(vin)                       # what it refused goes; the modules found stay
    assert not car_memory.recall(vin, "Ford-F-550") and [x["request"] for x in car_memory.modules(vin)] == [0x726]


def test_a_ford_module_is_named_by_the_part_number_it_gives():
    """2019 F-550, 2026-12-28: 22 F113 answers 'JC3T-14B531-BA', a driver's door module, at any address."""
    from types import SimpleNamespace

    from canopener.core import vehicles
    ford = vehicles.for_make("Ford")
    assert ford.part_did == 0xF113 and ford.part("JC3T-14B531-BA")["name"] == "Driver's Door Module"
    assert ford.part("KC3C-2C219-AA")["kind"] == "abs"
    assert ford.part("KC3T-99999-AA") == ford.part("") == ford.part("14B531") == {}
    scan = carscan.CarScan(None)
    scan.maker = ford
    say = {}
    client = SimpleNamespace(read_identification=lambda dids: [],
                             read_data_by_identifier=lambda did: say[did].ljust(24, b"\0"))
    for number, title in ((b"JC3T-14B531-BA", "Driver's Door Module"), (b"KC3C-2C219-AA", "ABS / stability control"),
                          (b"HC3T-14D628-BB", "Module 7B0")):
        say[0xF113] = number
        m = carscan.Module(Target(0x7B0, 0x7B8), "uds")
        scan._identify(m, client)
        scan._guess_kind(m)
        assert m.title() == title and ("Ford part number", number.decode()) in m.identity
