"""SAE J1979 Mode 01 (current data) / Mode 02 (freeze frame) PIDs and their decode formulas.

Each ``Pid`` decodes the data bytes that follow the mode+PID echo in a response. A PID gives one
value (``decode``), several (``fields``: the O2 sensor PIDs carry a voltage *and* a trim, the
exhaust-temperature PID four sensors ...), or a text (``text``: fuel-system status, OBD standard,
fuel type ...). ``Pid.values(data)`` returns all of them as (name, value, unit) rows.

Units use the same names as ``core.units`` (kPa, °C, km/h, %, rpm, V, g/s, L/h, s) so the rest of
the app converts them (psi / °F ...) exactly like J1939 signals. Formulas are the public SAE J1979
ones, cross-checked against python-OBD (GPL-2.0-or-later) for PIDs 0x00-0x5F; the diesel and
aftertreatment PIDs above that (EGR, turbo, DPF, NOx, DEF) follow the published J1979 layouts and
are worth checking against a real vehicle. Standard PIDs only;
monitor status (0x01 / 0x41) is decoded in full by ``readiness``.
"""

from collections.abc import Callable
from dataclasses import dataclass

from .dtc import decode_dtc
from .readiness import decode_monitor_status

SUPPORT_PIDS = (0x00, 0x20, 0x40, 0x60, 0x80, 0xA0, 0xC0, 0xE0)


@dataclass(frozen=True)
class Pid:
    pid: int
    name: str
    nbytes: int
    unit: str = ""
    decode: Callable[[bytes], float] | None = None
    fields: tuple = ()                      # (label, unit, fn(data) -> float | None) per value
    text: Callable[[bytes], str | None] | None = None

    def values(self, data: bytes) -> list[tuple[str, object, str]]:
        """Every value in this PID's data as (name, value, unit); value is a float or a str."""
        data = _need(data, self.nbytes)
        if self.decode is not None:
            return [(self.name, round(self.decode(data), 4), self.unit)]
        if self.text is not None:
            t = self.text(data)
            return [(self.name, t, "raw" if self.unit == "raw" else "")] if t else []
        out = []
        for label, unit, fn in self.fields:
            v = fn(data)
            if v is not None:
                out.append((f"{self.name}: {label}", v if isinstance(v, str) else round(v, 4), unit))
        return out


def _need(data: bytes, n: int) -> bytes:
    return data if len(data) >= n else data + b"\x00" * (n - len(data))


def _u16(d: bytes, i: int = 0) -> int:
    d = _need(d, i + 2)
    return (d[i] << 8) + d[i + 1]


def _s16(d: bytes, i: int = 0) -> int:
    v = _u16(d, i)
    return v - 0x10000 if v & 0x8000 else v


def _pct(d):
    return d[0] * 100 / 255


def _trim(i: int = 0):
    return lambda d: (d[i] - 128) * 100 / 128


def _temp(i: int = 0):
    return lambda d: d[i] - 40.0


def _bit(i: int, n: int, fn):
    """Field present only when support bit ``n`` of byte ``i`` is set (multi-sensor PIDs)."""
    return lambda d: fn(d) if d[i] & (1 << n) else None


# Text tables from SAE J1979 (also in python-OBD's codes.py).
FUEL_STATUS = {1: "Open loop: engine not warm yet", 2: "Closed loop (O2 sensor feedback)",
               4: "Open loop: engine load or decel fuel cut", 8: "Open loop: system fault",
               16: "Closed loop, with a fault in the feedback system"}
AIR_STATUS = {1: "Upstream", 2: "Downstream of catalytic converter",
              4: "From the outside atmosphere or off", 8: "Pump commanded on for diagnostics"}
OBD_STANDARDS = ["Undefined", "OBD-II as defined by the CARB", "OBD as defined by the EPA", "OBD and OBD-II",
                 "OBD-I", "Not OBD compliant", "EOBD (Europe)", "EOBD and OBD-II", "EOBD and OBD",
                 "EOBD, OBD and OBD II", "JOBD (Japan)", "JOBD and OBD II", "JOBD and EOBD",
                 "JOBD, EOBD, and OBD II", "Reserved", "Reserved", "Reserved",
                 "Engine Manufacturer Diagnostics (EMD)", "Engine Manufacturer Diagnostics Enhanced (EMD+)",
                 "Heavy Duty On-Board Diagnostics (Child/Partial) (HD OBD-C)",
                 "Heavy Duty On-Board Diagnostics (HD OBD)", "World Wide Harmonized OBD (WWH OBD)", "Reserved",
                 "Heavy Duty Euro OBD Stage I without NOx control (HD EOBD-I)",
                 "Heavy Duty Euro OBD Stage I with NOx control (HD EOBD-I N)",
                 "Heavy Duty Euro OBD Stage II without NOx control (HD EOBD-II)",
                 "Heavy Duty Euro OBD Stage II with NOx control (HD EOBD-II N)", "Reserved",
                 "Brazil OBD Phase 1 (OBDBr-1)", "Brazil OBD Phase 2 (OBDBr-2)", "Korean OBD (KOBD)",
                 "India OBD I (IOBD I)", "India OBD II (IOBD II)", "Heavy Duty Euro OBD Stage VI (HD EOBD-IV)"]
FUEL_TYPES = ["Not available", "Gasoline", "Methanol", "Ethanol", "Diesel", "LPG", "CNG", "Propane", "Electric",
              "Bifuel running Gasoline", "Bifuel running Methanol", "Bifuel running Ethanol", "Bifuel running LPG",
              "Bifuel running CNG", "Bifuel running Propane", "Bifuel running Electricity",
              "Bifuel running electric and combustion engine", "Hybrid gasoline", "Hybrid Ethanol",
              "Hybrid Diesel", "Hybrid Electric", "Hybrid running electric and combustion engine",
              "Hybrid Regenerative", "Bifuel running diesel"]


def _status_text(d):
    s = decode_monitor_status(d)
    return f"MIL {'ON' if s.mil else 'off'}, {s.dtc_count} confirmed code(s), " + \
        ("compression" if s.compression else "spark") + " ignition"


def _fuel_status(d):
    parts = [f"system {i + 1}: {FUEL_STATUS.get(d[i], f'0x{d[i]:02X}')}" for i in (0, 1) if d[i]]
    return "; ".join(parts) or None


def _o2_present(d):
    on = [f"B{1 + (i // 4)}S{1 + i % 4}" for i in range(8) if d[0] & (1 << i)]
    return ", ".join(on) or "none"


def _o2_present_alt(d):
    on = [f"B{1 + (i // 2)}S{1 + i % 2}" for i in range(8) if d[0] & (1 << i)]
    return ", ".join(on) or "none"


def _o2(n: int) -> Pid:
    bank, sensor = 1 + n // 4, 1 + n % 4
    return Pid(0x14 + n, f"O2 B{bank}S{sensor}", 2, fields=(
        ("voltage", "V", lambda d: d[0] / 200),
        ("short-term trim", "%", lambda d: None if d[1] == 0xFF else (d[1] - 128) * 100 / 128)))


def _wide_v(n: int) -> Pid:
    return Pid(0x24 + n, f"O2 sensor {n + 1} (wide range)", 4, fields=(
        ("equivalence ratio", "", lambda d: _u16(d) * 2 / 65536),
        ("voltage", "V", lambda d: _u16(d, 2) * 8 / 65536)))


def _wide_i(n: int) -> Pid:
    return Pid(0x34 + n, f"O2 sensor {n + 1} (wide range)", 4, fields=(
        ("equivalence ratio", "", lambda d: _u16(d) * 2 / 65536),
        ("current", "mA", lambda d: _u16(d, 2) / 256 - 128)))


def _cat_temp(pid: int, label: str) -> Pid:
    return Pid(pid, f"Catalyst temp {label}", 2, "°C", lambda d: _u16(d) / 10 - 40)


def _each(pid: int, name: str, labels, unit: str, fn, nbytes: int | None = None, bits=None) -> Pid:
    """A multi-sensor PID: support bits in byte A, then one value per sensor. ``fn(d, n)`` reads
    sensor ``n`` (0-based); ``bits`` are the support bits when they aren't simply 0, 1, 2 ..."""
    bits = bits or range(len(labels))
    return Pid(pid, name, nbytes or 1 + len(labels), fields=tuple(
        (label, unit, _bit(0, bit, lambda d, n=n: fn(d, n))) for n, (label, bit) in enumerate(zip(labels, bits))))


def _dpf(pid: int, bank: int) -> Pid:
    return Pid(pid, f"DPF bank {bank}", 7, fields=(
        ("differential pressure", "kPa", _bit(0, 0, lambda d: _s16(d, 1) / 100)),
        ("inlet pressure", "kPa", _bit(0, 1, lambda d: _u16(d, 3) / 100)),
        ("outlet pressure", "kPa", _bit(0, 2, lambda d: _u16(d, 5) / 100))))


_B1B2 = ("bank 1 sensor 1", "bank 1 sensor 2", "bank 2 sensor 1", "bank 2 sensor 2")


def _egt(pid: int, bank: int) -> Pid:
    return Pid(pid, f"Exhaust gas temp bank {bank}", 9, fields=tuple(
        (f"sensor {s + 1}", "°C", _bit(0, s, lambda d, s=s: _u16(d, 1 + 2 * s) / 10 - 40)) for s in range(4)))


def _loop(status: int) -> str:
    """A boost / vane control status (2 bits): whether the engine is steering by its sensor."""
    return {1: "open loop", 2: "closed loop", 3: "fault"}.get(status & 3, "off")


def _nte(pid: int, what: str) -> Pid:
    # One status byte: bit 0 inside the not-to-exceed control area, bit 1 outside it. On a 2019 F-550
    # (2026-12-14): 01 at higher load (median 51 %, highway), 02 everywhere else, idle included.
    return Pid(pid, f"{what} not-to-exceed area", 1, text=lambda d: "inside" if d[0] & 1 else
               "outside" if d[0] & 2 else f"0x{d[0]:02X}")


def _u32_or_none(d: bytes, i: int) -> float | None:
    raw = _need(d, i + 4)[i:i + 4]
    return None if raw == b"\xff\xff\xff\xff" else int.from_bytes(raw, "big") / 3600


def _aecd(pid: int, first: int) -> Pid:
    # Support bits for five emission control devices (AECDs), then two 4-byte run-time counters
    # each (41 bytes). The F-550's support bits match exactly the slots holding data, and the
    # counters only rise, by up to 0.8 a second: seconds, most likely (marked ?), shown in hours.
    return Pid(pid, f"Emission control device run time (AECD {first}-{first + 4})", 41, fields=tuple(
        (f"AECD {first + n} timer {t + 1} ?", "h", _bit(0, n, lambda d, i=1 + n * 8 + t * 4: _u32_or_none(d, i)))
        for n in range(5) for t in range(2)))


def _named(pid: int, name: str) -> Pid:
    """A standard PID we can name but not decode yet (the layout isn't public in a form we can use):
    shown with the bytes the car sent, unit "raw" like an unknown PID's. docs/ARCHITECTURE.md "Open work" lists them."""
    return Pid(pid, name, 1, "raw", text=lambda d: d.hex(" ").upper())


# Named from the public PID list (Wikipedia "OBD-II PIDs"), worded by us; decode each when a
# recording confirms its layout.
_NAMED = {
    0x5F: "Emission standard the vehicle is built to", 0x65: "Auxiliary inputs / outputs",
    0x6E: "Injection pressure control", 0x72: "Wastegate control",
    0x75: "Turbocharger A temperatures", 0x76: "Turbocharger B temperatures",
    0x7D: "NOx not-to-exceed area status", 0x7E: "PM not-to-exceed area status",
    0x81: "Emission control device run time (AECD 1-5)", 0x82: "Emission control device run time (AECD 6-10)",
    0x86: "Particulate matter sensor",
    0x89: "Emission control device run time (AECD 11-15)", 0x8A: "Emission control device run time (AECD 16-20)",
    0x8C: "Wide-range O2 sensors", 0x90: "WWH-OBD system information",
    0x91: "WWH-OBD system information (2)", 0x92: "Fuel system control", 0x93: "WWH-OBD counters supported",
    0x94: "NOx warning and inducement system", 0x98: "Exhaust gas temp sensors bank 1 (more)",
    0x99: "Exhaust gas temp sensors bank 2 (more)", 0x9A: "Hybrid / EV battery voltage", 0x9C: "O2 sensor data",
    0x9F: "Fuel system use", 0xA1: "NOx sensor (corrected)", 0xA3: "Evap system vapor pressure",
    0xA7: "NOx sensors 3 and 4", 0xA8: "NOx sensors 3 and 4 (corrected)", 0xC3: "Fuel level inputs A / B",
    0xC4: "Particulate control diagnostic time / count", 0xC5: "Fuel pressure A and B",
    0xC8: "NOx / particulate control warning lamps",
}


PIDS: dict[int, Pid] = {p.pid: p for p in [
    Pid(0x01, "Monitor status since codes cleared", 4, text=_status_text),
    Pid(0x02, "Freeze frame trouble code", 2, text=lambda d: decode_dtc(d[0], d[1]) if d[0] or d[1] else None),
    Pid(0x03, "Fuel system status", 2, text=_fuel_status),
    Pid(0x04, "Calculated engine load", 1, "%", _pct),
    Pid(0x05, "Engine coolant temp", 1, "°C", _temp()),
    Pid(0x06, "Short-term fuel trim B1", 1, "%", _trim()),
    Pid(0x07, "Long-term fuel trim B1", 1, "%", _trim()),
    Pid(0x08, "Short-term fuel trim B2", 1, "%", _trim()),
    Pid(0x09, "Long-term fuel trim B2", 1, "%", _trim()),
    Pid(0x0A, "Fuel pressure (gauge)", 1, "kPa", lambda d: d[0] * 3.0),
    Pid(0x0B, "Intake manifold pressure", 1, "kPa", lambda d: float(d[0])),
    Pid(0x0C, "Engine speed", 2, "rpm", lambda d: _u16(d) / 4),
    Pid(0x0D, "Vehicle speed", 1, "km/h", lambda d: float(d[0])),
    Pid(0x0E, "Timing advance", 1, "°", lambda d: d[0] / 2 - 64),
    Pid(0x0F, "Intake air temp", 1, "°C", _temp()),
    Pid(0x10, "MAF air flow", 2, "g/s", lambda d: _u16(d) / 100),
    Pid(0x11, "Throttle position", 1, "%", _pct),
    Pid(0x12, "Commanded secondary air status", 1, text=lambda d: AIR_STATUS.get(d[0], f"0x{d[0]:02X}")),
    Pid(0x13, "O2 sensors present", 1, text=_o2_present),
    *[_o2(n) for n in range(8)],
    Pid(0x1C, "OBD standard", 1, text=lambda d: OBD_STANDARDS[d[0]] if d[0] < len(OBD_STANDARDS) else f"0x{d[0]:02X}"),
    Pid(0x1D, "O2 sensors present (4 banks)", 1, text=_o2_present_alt),
    Pid(0x1E, "Power take-off (PTO)", 1, text=lambda d: "active" if d[0] & 1 else "inactive"),
    Pid(0x1F, "Run time since start", 2, "s", lambda d: float(_u16(d))),
    Pid(0x21, "Distance with MIL on", 2, "km", lambda d: float(_u16(d))),
    Pid(0x22, "Fuel rail pressure (vs. manifold)", 2, "kPa", lambda d: _u16(d) * 0.079),
    Pid(0x23, "Fuel rail gauge pressure", 2, "kPa", lambda d: _u16(d) * 10.0),
    *[_wide_v(n) for n in range(8)],
    Pid(0x2C, "Commanded EGR", 1, "%", _pct),
    Pid(0x2D, "EGR error", 1, "%", _trim()),
    Pid(0x2E, "Commanded evap purge", 1, "%", _pct),
    Pid(0x2F, "Fuel tank level", 1, "%", _pct),
    Pid(0x30, "Warm-ups since codes cleared", 1, "", lambda d: float(d[0])),
    Pid(0x31, "Distance since codes cleared", 2, "km", lambda d: float(_u16(d))),
    Pid(0x32, "Evap system vapor pressure", 2, "Pa", lambda d: _s16(d) / 4),
    Pid(0x33, "Barometric pressure", 1, "kPa", lambda d: float(d[0])),
    *[_wide_i(n) for n in range(8)],
    _cat_temp(0x3C, "B1S1"), _cat_temp(0x3D, "B2S1"), _cat_temp(0x3E, "B1S2"), _cat_temp(0x3F, "B2S2"),
    Pid(0x41, "Monitor status this drive cycle", 4, text=_status_text),
    Pid(0x42, "Control module voltage", 2, "V", lambda d: _u16(d) / 1000),
    Pid(0x43, "Absolute load value", 2, "%", lambda d: _u16(d) * 100 / 255),
    Pid(0x44, "Commanded equivalence ratio", 2, "", lambda d: _u16(d) * 2 / 65536),
    Pid(0x45, "Relative throttle position", 1, "%", _pct),
    Pid(0x46, "Ambient air temp", 1, "°C", _temp()),
    Pid(0x47, "Absolute throttle position B", 1, "%", _pct),
    Pid(0x48, "Absolute throttle position C", 1, "%", _pct),
    Pid(0x49, "Accelerator pedal position D", 1, "%", _pct),
    Pid(0x4A, "Accelerator pedal position E", 1, "%", _pct),
    Pid(0x4B, "Accelerator pedal position F", 1, "%", _pct),
    Pid(0x4C, "Commanded throttle actuator", 1, "%", _pct),
    Pid(0x4D, "Run time with MIL on", 2, "min", lambda d: float(_u16(d))),
    Pid(0x4E, "Time since codes cleared", 2, "min", lambda d: float(_u16(d))),
    Pid(0x4F, "Maximum values", 4, fields=(
        ("equivalence ratio", "", lambda d: float(d[0])), ("O2 sensor voltage", "V", lambda d: float(d[1])),
        ("O2 sensor current", "mA", lambda d: float(d[2])),
        ("intake manifold pressure", "kPa", lambda d: d[3] * 10.0))),
    Pid(0x50, "Maximum MAF air flow", 4, "g/s", lambda d: d[0] * 10.0),
    Pid(0x51, "Fuel type", 1, text=lambda d: FUEL_TYPES[d[0]] if d[0] < len(FUEL_TYPES) else f"0x{d[0]:02X}"),
    Pid(0x52, "Ethanol fuel", 1, "%", _pct),
    Pid(0x53, "Absolute evap system vapor pressure", 2, "kPa", lambda d: _u16(d) / 200),
    Pid(0x54, "Evap system vapor pressure (wide)", 2, "Pa", lambda d: float(_u16(d) - 32767)),
    Pid(0x55, "Short-term secondary O2 trim", 2, fields=(("bank 1", "%", _trim(0)), ("bank 3", "%", _trim(1)))),
    Pid(0x56, "Long-term secondary O2 trim", 2, fields=(("bank 1", "%", _trim(0)), ("bank 3", "%", _trim(1)))),
    Pid(0x57, "Short-term secondary O2 trim", 2, fields=(("bank 2", "%", _trim(0)), ("bank 4", "%", _trim(1)))),
    Pid(0x58, "Long-term secondary O2 trim", 2, fields=(("bank 2", "%", _trim(0)), ("bank 4", "%", _trim(1)))),
    Pid(0x59, "Fuel rail absolute pressure", 2, "kPa", lambda d: _u16(d) * 10.0),
    Pid(0x5A, "Relative accelerator pedal position", 1, "%", _pct),
    Pid(0x5B, "Hybrid battery pack remaining life", 1, "%", _pct),
    Pid(0x5C, "Engine oil temp", 1, "°C", _temp()),
    Pid(0x5D, "Fuel injection timing", 2, "°", lambda d: (_u16(d) - 26880) / 128),
    Pid(0x5E, "Engine fuel rate", 2, "L/h", lambda d: _u16(d) / 20),
    Pid(0x61, "Driver's demand engine torque", 1, "%", lambda d: d[0] - 125.0),
    Pid(0x62, "Actual engine torque", 1, "%", lambda d: d[0] - 125.0),
    Pid(0x63, "Engine reference torque", 2, "N·m", lambda d: float(_u16(d))),
    Pid(0x64, "Engine percent torque", 5, fields=tuple(
        (label, "%", lambda d, i=i: d[i] - 125.0)
        for i, label in enumerate(("idle", "point 1", "point 2", "point 3", "point 4")))),
    Pid(0x66, "MAF sensor", 5, fields=(
        ("A", "g/s", _bit(0, 0, lambda d: _u16(d, 1) / 32)), ("B", "g/s", _bit(0, 1, lambda d: _u16(d, 3) / 32)))),
    Pid(0x67, "Engine coolant temp", 3, fields=(
        ("sensor 1", "°C", _bit(0, 0, _temp(1))), ("sensor 2", "°C", _bit(0, 1, _temp(2))))),
    Pid(0x68, "Intake air temp", 3, fields=(
        ("bank 1 sensor 1", "°C", _bit(0, 0, _temp(1))), ("bank 1 sensor 2", "°C", _bit(0, 1, _temp(2))))),
    Pid(0x69, "EGR", 7, fields=(
        ("commanded A", "%", _bit(0, 0, lambda d: d[1] * 100 / 255)),
        ("actual A", "%", _bit(0, 1, lambda d: d[2] * 100 / 255)),
        ("error A", "%", _bit(0, 2, _trim(3))),
        ("commanded B", "%", _bit(0, 3, lambda d: d[4] * 100 / 255)),
        ("actual B", "%", _bit(0, 4, lambda d: d[5] * 100 / 255)),
        ("error B", "%", _bit(0, 5, _trim(6))))),
    _each(0x6A, "Diesel intake air flow control", ("commanded A", "position A", "commanded B", "position B"), "%",
          lambda d, n: d[1 + n] * 100 / 255),
    # Support bits 0-3: the four sensors at 1 °C a step; 4-7: the same four on a wide range, 4 °C a step (our
    # 2019 F-550, 30 xx xx, 2026-12-28: x4 - 40 follows its EGR cooler inlet and outlet sensors, Ford's
    # 22 0569 and 22 055D, within a few °C from 100 to 400 °C).
    Pid(0x6B, "EGR temp", 5, fields=tuple(
        (label, "°C", lambda d, n=n: d[1 + n] * 4 - 40.0 if d[0] & (0x10 << n) else
         d[1 + n] - 40.0 if d[0] & (1 << n) else None) for n, label in enumerate(_B1B2))),
    _each(0x6C, "Throttle actuator control", ("commanded A", "position A", "commanded B", "position B"), "%",
          lambda d, n: d[1 + n] * 100 / 255),
    Pid(0x6D, "Fuel pressure control", 11, fields=(
        ("commanded rail pressure A", "kPa", _bit(0, 0, lambda d: _u16(d, 1) * 10.0)),
        ("rail pressure A", "kPa", _bit(0, 1, lambda d: _u16(d, 3) * 10.0)),
        ("rail temp A", "°C", _bit(0, 2, _temp(5))),
        ("commanded rail pressure B", "kPa", _bit(0, 3, lambda d: _u16(d, 6) * 10.0)),
        ("rail pressure B", "kPa", _bit(0, 4, lambda d: _u16(d, 8) * 10.0)),
        ("rail temp B", "°C", _bit(0, 5, _temp(10))))),
    _each(0x6F, "Turbocharger compressor inlet pressure", ("sensor A", "sensor B"), "kPa",
          lambda d, n: float(d[1 + n])),
    Pid(0x70, "Boost pressure", 10, fields=(
        ("commanded A", "kPa", _bit(0, 0, lambda d: _u16(d, 1) / 32)),
        ("sensor A", "kPa", _bit(0, 1, lambda d: _u16(d, 3) / 32)),
        ("control A ?", "", _bit(0, 2, lambda d: _loop(d[9]))),
        ("commanded B", "kPa", _bit(0, 3, lambda d: _u16(d, 5) / 32)),
        ("sensor B", "kPa", _bit(0, 4, lambda d: _u16(d, 7) / 32)),
        ("control B ?", "", _bit(0, 5, lambda d: _loop(d[9] >> 2))))),
    # VGT: support bits in A, then commanded and actual vane position for turbo A and B (the J1979 layout,
    # like 0x69 / 0x6C). Our 2019 F-550 6.7 diesel's recordings (2026-12-14, 286 answers, all 07 xx 06 00 00 02):
    # commanded A averages 82 % at idle and 41-49 % above 1500 rpm, as a VGT's vanes do; position A never moved
    # off 2.4 %, so it's marked ?, and turbo B (not supported there) too. The status byte (F), like boost's (70),
    # was 1 at idle and with the pedal up, 2 under load (2026-12-28, 28 rounds, the two always alike but once).
    Pid(0x71, "Variable geometry turbo", 6, fields=(
        ("commanded A", "%", _bit(0, 0, lambda d: d[1] * 100 / 255)),
        ("position A ?", "%", _bit(0, 1, lambda d: d[2] * 100 / 255)),
        ("control A ?", "", _bit(0, 2, lambda d: _loop(d[5]))),
        ("commanded B ?", "%", _bit(0, 3, lambda d: d[3] * 100 / 255)),
        ("position B ?", "%", _bit(0, 4, lambda d: d[4] * 100 / 255)))),
    _each(0x73, "Exhaust pressure", ("bank 1", "bank 2"), "kPa", lambda d, n: _u16(d, 1 + 2 * n) / 100, nbytes=5),
    _each(0x74, "Turbocharger speed", ("A", "B"), "rpm", lambda d, n: _u16(d, 1 + 2 * n) * 10.0, nbytes=5),
    _each(0x77, "Charge air cooler temp", _B1B2, "°C", lambda d, n: d[1 + n] - 40.0),
    _egt(0x78, 1), _egt(0x79, 2),
    _dpf(0x7A, 1), _dpf(0x7B, 2),
    _each(0x7C, "DPF temp", ("bank 1 inlet", "bank 1 outlet", "bank 2 inlet", "bank 2 outlet"), "°C",
          lambda d, n: _u16(d, 1 + 2 * n) / 10 - 40, nbytes=9),
    _each(0x83, "NOx sensor", _B1B2, "ppm", lambda d, n: float(_u16(d, 1 + 2 * n)), nbytes=9),
    Pid(0x84, "Manifold surface temp", 1, "°C", _temp()),
    Pid(0x85, "NOx reagent (DEF) system", 10, fields=(
        ("tank level", "%", _bit(0, 2, lambda d: d[5] * 100 / 255)),)),
    _each(0x87, "Intake manifold absolute pressure", ("sensor A", "sensor B"), "kPa",
          lambda d, n: _u16(d, 1 + 2 * n) / 32, nbytes=5),
    Pid(0x8B, "Diesel aftertreatment", 7, fields=(
        ("DPF regeneration", "", _bit(0, 0, lambda d: "running" if d[1] & 1 else "not running")),
        ("DPF regeneration type", "", _bit(0, 1, lambda d: "active" if d[1] & 2 else "passive")),
        ("NOx adsorber regeneration", "", _bit(0, 2, lambda d: "running" if d[1] & 4 else "not running")),
        ("NOx adsorber desulfurization", "", _bit(0, 3, lambda d: "running" if d[1] & 8 else "not running")),
        ("DPF regeneration trigger", "%", _bit(0, 4, lambda d: d[2] * 100 / 255)),
        ("average time between DPF regenerations", "min", _bit(0, 5, lambda d: float(_u16(d, 3)))),
        ("average distance between DPF regenerations", "km", _bit(0, 6, lambda d: float(_u16(d, 5)))))),
    Pid(0x8D, "Throttle position G", 1, "%", _pct),
    Pid(0x7F, "Engine run time", 13, fields=(
        ("total", "s", _bit(0, 0, lambda d: float(int.from_bytes(d[1:5], "big")))),
        ("idle", "s", _bit(0, 1, lambda d: float(int.from_bytes(d[5:9], "big")))),
        ("with PTO", "s", _bit(0, 2, lambda d: float(int.from_bytes(d[9:13], "big")))))),
    Pid(0x8E, "Engine friction torque", 1, "%", lambda d: d[0] - 125.0),
    Pid(0x9D, "Fuel rate (mass)", 4, fields=(
        ("engine", "g/s", lambda d: _u16(d) / 50), ("vehicle", "g/s", lambda d: _u16(d, 2) / 50))),
    Pid(0x9E, "Engine exhaust flow rate", 2, "kg/h", lambda d: _u16(d) / 5),
    # Support bits, concentration, temperature, level. F-550 (2026-12-28): 3F 7F 34 FF and 3F 80 34 FF: 31.75 -
    # 32 % at 0.25 a step (DEF is 32.5 % urea) and 12 °C with 11-12 °C outside; both marked ? until seen to move.
    Pid(0x9B, "DEF sensor", 4, fields=(
        ("concentration ?", "%", lambda d: d[1] / 4 if d[0] & 0x3F == 0x3F else None),
        ("temperature ?", "°C", lambda d: d[2] - 40.0 if d[0] & 0x3F == 0x3F else None),
        ("tank level", "%", lambda d: d[3] * 100 / 255))),
    # Bytes F-G tick once a kilometre with the odometer (F-550, 2026-12-28: 2001 -> 2012 as it went
    # 262042 -> 262053): the distance into the present 10,000 km block. The rest of the block counters
    # are shown when they aren't 0; the state byte raw.
    Pid(0x88, "SCR inducement", 13, fields=(
        ("state ?", "", lambda d: "off" if d[0] == 0 else f"0x{d[0]:02X}"),
        ("distance in this 10,000 km block", "km", lambda d: float(_u16(d, 5))),
        *((f"counter {n} ?", "km", lambda d, i=i: float(_u16(d, i)) or None)
          for n, i in ((1, 1), (2, 3), (4, 7), (5, 9), (6, 11))))),
    # Support bits, then per bank a status byte and a sensor reading (0.01 % a step). F-550: status 1 most of
    # the time, 2 now and then for a while (the sensor burning itself clean, most likely), reading 0.
    Pid(0x8F, "PM sensor", 7, fields=tuple(
        f for b in (1, 2) for f in (
            (f"bank {b} ?", "", _bit(0, 2 * b - 2, lambda d, i=3 * b - 2: ("measuring" if d[i] & 1 else
                                                                             "regenerating" if d[i] & 2 else "off"))),
            (f"bank {b} output ?", "%", _bit(0, 2 * b - 1, lambda d, i=3 * b - 1: _s16(d, i) / 100))))),
    Pid(0xA2, "Cylinder fuel rate", 2, "mg/stroke", lambda d: _u16(d) / 32),
    Pid(0xA4, "Transmission gear", 4, fields=(
        ("actual gear", "", _bit(0, 0, lambda d: float(d[1] >> 4))),
        ("gear ratio", "", _bit(0, 1, lambda d: _u16(d, 2) / 1000)))),
    # The second value only climbs, with the dosing, and starts over with each drive (F-550, 2026-12-28): the DEF
    # used so far. At 0.5 mL a step it came to 1.4 % of the fuel burnt meanwhile, about right: marked ?.
    Pid(0xA5, "DEF dosing", 4, fields=(
        ("commanded", "%", _bit(0, 0, lambda d: d[1] / 2)),
        ("used this drive ?", "mL", _bit(0, 1, lambda d: _u16(d, 2) / 2)))),
    Pid(0xA6, "Odometer", 4, "km", lambda d: int.from_bytes(d[:4], "big") / 10),
    # Support bits, then PTO / automatic transmission / manual transmission / glow plug lamp states.
    # F-550 (2026-12-14): 0F 00 only standing at idle, 0F 02 whenever moving: bit 1 = in drive.
    Pid(0x65, "Auxiliary inputs / outputs", 2, fields=(
        ("PTO", "", _bit(0, 0, lambda d: "active" if d[1] & 1 else "off")),
        ("automatic transmission", "", _bit(0, 1, lambda d: "drive" if d[1] & 2 else "neutral / park")),
        ("manual transmission", "", _bit(0, 2, lambda d: "in gear" if d[1] & 4 else "neutral")),
        ("glow plug lamp", "", _bit(0, 3, lambda d: "on" if d[1] & 8 else "off")))),
    _nte(0x7D, "NOx"), _nte(0x7E, "PM"),
    _aecd(0x81, 1), _aecd(0x82, 6), _aecd(0x89, 11), _aecd(0x8A, 16),
    # Best guess, marked ?: support bits (sensors 1-4 for each value), four O2 concentrations,
    # then four lambdas, 2 bytes each, FFFF = not available (fuel cut). On a 2019 F-550 (2026-12-14)
    # the two track each other (r 0.92); lambda / 8192 came out 1.3-2.65 against 1.3-2.6 worked
    # out from its MAF and fuel rate, O2 5-13 %. Confirm against a wideband gauge.
    Pid(0x8C, "Wide-range O2 sensors", 17, fields=tuple(
        (f"sensor {n + 1} O2 ?", "%", _bit(0, n, lambda d, i=1 + 2 * n: None if _u16(d, i) == 0xFFFF
                                             else _u16(d, i) * 100 / 65536)) for n in range(4)) + tuple(
        (f"sensor {n + 1} lambda ?", "", _bit(0, 4 + n, lambda d, i=9 + 2 * n: None if _u16(d, i) == 0xFFFF
                                              else _u16(d, i) / 8192)) for n in range(4))),
    # Same layout as 83 (support bits, then ppm per sensor); the F-550's values track 83's.
    _each(0xA1, "NOx sensor (corrected)", _B1B2, "ppm", lambda d, n: float(_u16(d, 1 + 2 * n)), nbytes=9),
    Pid(0xA9, "ABS disable switch", 4, fields=(
        ("state", "", _bit(0, 0, lambda d: "on" if d[1] & 1 else "off")),)),
    Pid(0xC6, "Particulate control counters", 7, fields=(
        ("aftertreatment removed or blocked", "h", lambda d: float(_u16(d, 1))),
        ("reagent injection failure", "h", lambda d: float(_u16(d, 3))),
        ("monitoring system malfunction", "h", lambda d: float(_u16(d, 5))))),
    Pid(0xC7, "Distance since reflash or module replacement", 2, "km", lambda d: float(_u16(d))),
]}
PIDS.update({pid: _named(pid, name) for pid, name in _NAMED.items() if pid not in PIDS})    # decoded ones win


def supported_pids(base: int, data: bytes) -> list[int]:
    """Decode a 'supported PIDs' bitmask response (PID 0x00/0x20/0x40/...). ``base`` is that
    PID number; the 32 bits cover ``base+1``..``base+0x20``, MSB first."""
    bits = int.from_bytes(_need(data, 4)[:4], "big")
    return [base + 1 + i for i in range(32) if bits & (1 << (31 - i))]


def pid_name(pid: int) -> str:
    p = PIDS.get(pid)
    return p.name if p else f"PID 0x{pid:02X}"


# Live Data groups (for the group filter), by PID.
_GROUPS = [
    ("Engine", (0x04, 0x0C, 0x0E, 0x1F, 0x43, 0x4D, 0x4E, 0x5D, 0x61, 0x62, 0x63, 0x64, 0x7F, 0x8E)),
    ("Temperatures", (0x05, 0x0F, 0x3C, 0x3D, 0x3E, 0x3F, 0x46, 0x5C, 0x67, 0x68, 0x6B, 0x77, 0x78, 0x79, 0x84,
                      0x98, 0x99)),
    ("Fuel", (0x03, 0x06, 0x07, 0x08, 0x09, 0x0A, 0x22, 0x23, 0x2F, 0x44, 0x51, 0x52, 0x59, 0x5E, 0x6D, 0x6E,
              0x92, 0x9D, 0x9F, 0xA2, 0xC3, 0xC5)),
    ("Air & throttle", (0x0B, 0x10, 0x11, 0x33, 0x45, 0x47, 0x48, 0x49, 0x4A, 0x4B, 0x4C, 0x4F, 0x50, 0x5A, 0x66,
                        0x6A, 0x6C, 0x6F, 0x70, 0x71, 0x72, 0x74, 0x75, 0x76, 0x87, 0x8D)),
    ("Oxygen sensors", tuple(range(0x13, 0x1C)) + (0x1D,) + tuple(range(0x24, 0x2C)) + tuple(range(0x34, 0x3C))
     + (0x55, 0x56, 0x57, 0x58, 0x8C, 0x9C)),
    ("Emissions", (0x12, 0x2C, 0x2D, 0x2E, 0x30, 0x31, 0x32, 0x53, 0x54, 0x69, 0x73, 0x7A, 0x7B, 0x7C, 0x83, 0x85,
                   0x7D, 0x7E, 0x81, 0x82, 0x86, 0x88, 0x89, 0x8A, 0x8B, 0x8F, 0x94, 0x9B, 0x9E, 0xA1, 0xA3, 0xA5,
                   0xA7, 0xA8, 0xC4, 0xC6, 0xC8)),
    ("Vehicle", (0x0D, 0x1C, 0x1E, 0x21, 0x42, 0x5B, 0x5F, 0x65, 0x90, 0x91, 0x93, 0x9A, 0xA4, 0xA6, 0xA9,
                 0xC7)),
]
PID_GROUPS = {pid: name for name, pids in _GROUPS for pid in pids}


def pid_group(pid: int) -> str:
    return PID_GROUPS.get(pid, "Other")
