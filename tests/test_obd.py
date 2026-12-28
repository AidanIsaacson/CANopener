"""OBD-II (J1979) protocol layer: ISO-TP reassembly, PID decode, DTC decode, VIN."""

from canopener import obd
from canopener.obd.isotp import IsoTpReassembler, flow_control_frame, request_frame


def test_request_frame_single():
    # Mode 01 PID 0x0C (engine RPM): len=2, 01 0C, padded with 0x55.
    assert request_frame(0x01, 0x0C) == bytes.fromhex("02010C5555555555")
    # Mode 03 (stored DTCs) takes no PID.
    assert request_frame(0x03) == bytes.fromhex("0103555555555555")


def test_single_frame_pid_decode():
    r = IsoTpReassembler()
    # 0x7E8: SF len 4, 41 0C 1A F8  -> RPM = (0x1AF8)/4 = 1726
    done = r.feed(0x7E8, bytes.fromhex("0441 0C 1A F8".replace(" ", "")))
    assert done == (0x7E8, bytes.fromhex("410C1AF8"))
    resp = obd.decode(done[1])
    assert resp.mode == obd.MODE_CURRENT_DATA and resp.pid == 0x0C
    assert resp.name == "Engine speed" and resp.unit == "rpm" and resp.value == 1726.0


def test_pid_temperature_and_speed():
    assert obd.decode(bytes.fromhex("41055B")).value == 51      # coolant 0x5B-40 = 51 °C
    assert obd.decode(bytes.fromhex("410D46")).value == 70      # speed 0x46 = 70 km/h


def test_multiframe_reassembly_and_flow_control():
    r = IsoTpReassembler()
    # First frame: total length 0x014 = 20 bytes, first 6 payload bytes.
    assert r.feed(0x7E8, bytes.fromhex("1014 49 02 01 31 32 33")) is None
    assert 0x7E8 in r.needs_flow_control                        # tester must now clear-to-send
    assert flow_control_frame()[:3] == bytes.fromhex("300000")
    # Consecutive frames carry the rest (seq 1, then 2).
    assert r.feed(0x7E8, bytes.fromhex("21 34 35 36 37 38 39 41")) is None
    done = r.feed(0x7E8, bytes.fromhex("22 42 43 44 45 46 47 00"))
    assert done is not None
    resp = obd.decode(done[1])
    assert resp.mode == obd.MODE_VEHICLE_INFO and resp.name == "VIN"
    assert resp.text == "123456789ABCDEFG"                      # 16 ASCII bytes after the count


def test_consecutive_out_of_order_is_dropped():
    r = IsoTpReassembler()
    r.feed(0x7E8, bytes.fromhex("1014 49 02 01 31 32 33"))
    assert r.feed(0x7E8, bytes.fromhex("22 34 35 36 37 38 39 41")) is None   # wrong seq (want 1)
    assert 0x7E8 not in r.pending


def test_dtc_round_trip_and_list():
    assert obd.decode_dtc(0x01, 0x33) == "P0133"
    assert obd.decode_dtc(0xC1, 0x23) == "U0123"
    assert obd.encode_dtc("P0133") == bytes([0x01, 0x33])
    # Mode 03 response: count=2, then P0133 and P0420 (exact ISO-TP payload, no padding).
    resp = obd.decode(bytes.fromhex("430201330420"))
    assert resp.mode == obd.MODE_STORED_DTCS and resp.dtcs == ["P0133", "P0420"]


def test_negative_response():
    resp = obd.decode(bytes.fromhex("7F 01 12"))
    assert not resp.ok and "sub-function" in resp.error


def test_supported_pids_bitmask():
    # PID 0x00 response with only the top bit set -> PID 0x01 supported.
    resp = obd.decode(bytes.fromhex("4100 80000000"))
    assert resp.supported == [0x01]


def test_obd_layering_is_pure():
    # Mirror of the j1939/can purity rule: obd/ must not import app layers.
    import pathlib
    root = pathlib.Path(obd.__file__).parent
    src = "\n".join(p.read_text() for p in root.glob("*.py"))
    for banned in ("import canopener.core", "from ..core", "from ..gui", "from ..sim",
                   "import canopener.gui"):
        assert banned not in src, f"obd/ should not reference app layers: {banned}"


def test_generic_dtc_descriptions():
    assert obd.describe_dtc("P0133") == "O2 Sensor Circuit Slow Response Bank 1 Sensor 1"
    assert obd.describe_dtc("P0300") == "Random/Multiple Cylinder Misfire Detected"
    assert obd.describe_dtc("U0101") == "Lost Communication With TCM"
    assert obd.describe_dtc("P0430").endswith("Bank 2") and obd.describe_dtc("P0420").endswith("Bank 1")
    assert obd.describe_dtc("P0162").endswith("Bank 2 Sensor 3")
    assert len(obd.codebook.titles()) > 9000
    assert obd.describe_dtc("C0035") and obd.describe_dtc("B0001") and obd.describe_dtc("U3000")
    assert obd.is_generic("P3400") and not obd.is_generic("P3000")
    # Unknown generic code falls back to the standardized subsystem from its structure.
    assert obd.describe_dtc("P034D") == "Powertrain: Ignition system or misfire"
    # Manufacturer-specific code is flagged, not invented.
    assert obd.is_generic("P0133") and not obd.is_generic("P1234")
    assert "manufacturer-specific" in obd.describe_dtc("P1234")


def test_mode09_infotypes():
    assert obd.decode(bytes.fromhex("4904") + b"\x01" + b"CAL123").text == "CAL123"
    cvn = obd.decode(bytes.fromhex("4906") + b"\x01" + bytes.fromhex("12345678"))
    assert cvn.name == "Calibration verification (CVN)" and cvn.text == "12345678"


def test_new_pid_formulas():
    assert obd.decode(bytes.fromhex("4106 80")).value == 0          # fuel trim 0x80 -> 0%
    assert round(obd.decode(bytes.fromhex("4106 00")).value, 1) == -100.0   # full lean
    assert obd.decode(bytes.fromhex("412C 7F")).name == "Commanded EGR"
    assert obd.decode(bytes.fromhex("415C 64")).value == 60         # oil temp 0x64-40


def test_diesel_and_aftertreatment_pids():
    from canopener.obd.pids import PIDS
    def vals(pid, data):
        return {n.split(": ", 1)[1]: v for n, v, _u in PIDS[pid].values(bytes(data))}
    assert vals(0x69, [0b111, 128, 51, 64, 0, 0, 0]) == {"commanded A": 50.1961, "actual A": 20.0, "error A": -50.0}
    assert vals(0x6B, [0b0001, 140, 0, 0, 0]) == {"bank 1 sensor 1": 100.0}
    assert vals(0x70, [0b00011, 0x19, 0x00, 0x0C, 0x80, 0, 0, 0, 0, 0]) == {"commanded A": 200.0, "sensor A": 100.0}
    assert vals(0x74, [0b01, 0x27, 0x10, 0, 0]) == {"A": 100000.0}
    assert vals(0x7A, [0b111, 0xFF, 0x38, 0x27, 0x10, 0x00, 0x64]) == {
        "differential pressure": -2.0, "inlet pressure": 100.0, "outlet pressure": 1.0}
    assert vals(0x7C, [0b0011, 0x11, 0x94, 0x0B, 0x54, 0, 0, 0, 0]) == {"bank 1 inlet": 410.0, "bank 1 outlet": 250.0}
    assert vals(0x83, [0b0001, 0x01, 0x2C]) == {"bank 1 sensor 1": 300.0}
    assert vals(0xA4, [0b11, 0x30, 0x03, 0xE8]) == {"actual gear": 3.0, "gear ratio": 1.0}
    assert vals(0xA5, [0b1, 100, 0, 0]) == {"commanded": 50.0}
    assert vals(0x6B, [0, 140, 0, 0, 0]) == {}             # nothing fitted: nothing shown
    # Recorded on a 2019 F-550 6.7 diesel (2026-12-14): freeze frame of P24A2 during a regen, then Live
    assert vals(0x8B, bytes.fromhex("73039E00370027")) == {
        "DPF regeneration": "running", "DPF regeneration type": "active", "DPF regeneration trigger": 61.9608,
        "average time between DPF regenerations": 55.0, "average distance between DPF regenerations": 39.0}
    assert vals(0x8B, bytes.fromhex("7302E4003D002A"))["DPF regeneration"] == "not running"
    assert vals(0x6D, bytes.fromhex("073B703BE64D0000000000")) == {
        "commanded rail pressure A": 152160.0, "rail pressure A": 153340.0, "rail temp A": 37.0}
    assert PIDS[0x8D].values(b"\xff") == [("Throttle position G", 100.0, "%")]
    assert len(PIDS) >= 165
    # the F-550's VGT answers (2026-12-14): commanded A at idle and higher up, position A that never moved (?)
    assert vals(0x71, bytes.fromhex("07D806000002")) == {"commanded A": 84.7059, "position A ?": 2.3529,
                                                          "control A ?": "closed loop"}
    assert vals(0x71, bytes.fromhex("077406000002"))["commanded A"] == 45.4902
    # ... and from its drive of 2026-12-28, each checked against something else on the truck (pids.py says what)
    assert vals(0x6B, bytes.fromhex("3087250000")) == {"bank 1 sensor 1": 500.0, "bank 1 sensor 2": 108.0}
    boost = vals(0x70, bytes.fromhex("070c900d19000000000100"))
    assert boost["commanded A"] == 100.5 and boost["control A ?"] == "open loop"
    assert vals(0x9B, bytes.fromhex("3f7f34ff")) == {
        "concentration ?": 31.75, "temperature ?": 12.0, "tank level": 100.0}
    assert vals(0x9B, bytes.fromhex("08000080")) == {"tank level": 50.1961}
    assert vals(0x88, bytes.fromhex("000000000007d40000000000dc0000000000")) == {
        "state ?": "off", "distance in this 10,000 km block": 2004.0, "counter 6 ?": 220.0}
    assert vals(0x8F, bytes.fromhex("0301000000000000000000")) == {"bank 1 ?": "measuring", "bank 1 output ?": 0.0}
    assert vals(0x8F, bytes.fromhex("0302000000"))["bank 1 ?"] == "regenerating"
    assert vals(0xA5, bytes.fromhex("0303002f")) == {"commanded": 1.5, "used this drive ?": 23.5}
    # named but not decoded: the car's own bytes, said to be raw
    assert PIDS[0x72].values(bytes.fromhex("0102")) == [("Wastegate control", "01 02", "raw")]
    assert vals(0xA9, [1, 1, 0, 0]) == {"state": "on"} and vals(0xA9, [0, 1, 0, 0]) == {}
    assert PIDS[0xC7].values(bytes([0x01, 0x2C])) == [("Distance since reflash or module replacement", 300.0, "km")]
    assert vals(0xC6, [0, 0, 5, 0, 0, 0, 1]) == {
        "aftertreatment removed or blocked": 5.0, "reagent injection failure": 0.0,
        "monitoring system malfunction": 1.0}
    # Worked out from the F-550's own answers (2026-12-14, /work captures): see pids.py comments
    assert vals(0x65, bytes.fromhex("0F02")) == {"PTO": "off", "automatic transmission": "drive",
                                                 "manual transmission": "neutral", "glow plug lamp": "off"}
    assert vals(0x65, bytes.fromhex("0F00"))["automatic transmission"] == "neutral / park"
    assert PIDS[0x7D].values(b"\x01") == [("NOx not-to-exceed area", "inside", "")]
    assert PIDS[0x7E].values(b"\x02") == [("PM not-to-exceed area", "outside", "")]
    aecd = vals(0x81, bytes.fromhex("15" + "000802260000ec27" + "00" * 8 + "0000125000000000" + "00" * 8
                                    + "000335b4000069b3"))
    assert aecd == {"AECD 1 timer 1 ?": 145.7883, "AECD 1 timer 2 ?": 16.7931, "AECD 3 timer 1 ?": 1.3022,
                    "AECD 3 timer 2 ?": 0.0, "AECD 5 timer 1 ?": 58.4322, "AECD 5 timer 2 ?": 7.5164}
    assert "AECD 6 timer 2 ?" not in vals(0x82, bytes.fromhex("1f" + "00000000ffffffff" + "00" * 32))
    o2 = vals(0x8C, bytes.fromhex("3322fd26d40000000068e1690000000000"))     # the F-550 at cruise
    assert o2 == {"sensor 1 O2 ?": 13.6673, "sensor 2 O2 ?": 15.1672, "sensor 1 lambda ?": 3.2775,
                  "sensor 2 lambda ?": 3.2812}
    assert "sensor 1 lambda ?" not in vals(0x8C, bytes.fromhex("334f2c35c100000000ffffffff00000000"))  # fuel cut
    assert vals(0xA1, bytes.fromhex("0300dd000d00000000")) == {"bank 1 sensor 1": 221.0, "bank 1 sensor 2": 13.0}
    from canopener.obd.pids import pid_group
    assert all(pid_group(p) != "Other" for p in PIDS if p not in (0x01, 0x02, 0x41))


def test_an_unknown_signed_test_scaling_is_read_signed():
    # 2019 F-550, 2026-12-14: MID 81 TID 9C, UASID FB, value -69 against -32768..2500 showed as a FAIL.
    from canopener.obd.monitors import scale
    assert scale(0xFB, 0xFFBB)[0] == -69 and scale(0xFB, 0x8000)[0] == -32768 and scale(0xFB, 2500)[0] == 2500
    assert scale(0x7E, 0xFFBB)[0] == 0xFFBB                # an unknown unsigned one stays unsigned
