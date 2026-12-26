"""Vehicle Identification Numbers (VINs): what a 17-character VIN says by itself.

The structure is public (ISO 3779 / 3780; in the US, 49 CFR Part 565): the first three characters
are the World Manufacturer Identifier (WMI), the 9th is a check digit (required in North
America), the 10th the model year and the 11th the plant. The maker behind each WMI comes from
NHTSA's vPIC database (US-government open data), built into ``obd/data/wmi.json.gz`` by
``scripts/gen_wmi.py``. Model and engine need the maker's own VIN patterns; the scan tool reads
those from the vehicle instead (Mode 09, module identification).
"""

import datetime
import gzip
import json
import os
import threading
from dataclasses import dataclass

WMI_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "wmi.json.gz")
SOURCE = "NHTSA vPIC (vpic.nhtsa.dot.gov)"
ALLOWED = set("0123456789ABCDEFGHJKLMNPRSTUVWXYZ")             # no I, O or Q
_VALUE = {**{str(d): d for d in range(10)}, **dict(zip("ABCDEFGH", range(1, 9))), **dict(zip("JKLMN", range(1, 6))),
          "P": 7, "R": 9, **dict(zip("STUVWXYZ", range(2, 10)))}
_WEIGHT = (8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2)
_YEARS = "ABCDEFGHJKLMNPRSTVWXY123456789"                   # 1980 + index, repeating every 30 years

_lock = threading.Lock()
_table: dict | None = None


def _wmi_table() -> dict:
    global _table
    if _table is None:
        with _lock:
            if _table is None:
                try:
                    with gzip.open(WMI_FILE, "rb") as f:
                        _table = json.loads(f.read().decode("utf-8"))
                except (OSError, ValueError):
                    _table = {"strings": [], "wmi": {}}
    return _table


def clean(text: str) -> str:
    return "".join(ch for ch in (text or "").upper() if ch.isalnum())


def check_digit(vin: str) -> str:
    """The 9th character the other sixteen call for ('X' stands for 10)."""
    total = sum(_VALUE.get(ch, 0) * w for ch, w in zip(vin, _WEIGHT))
    r = total % 11
    return "X" if r == 10 else str(r)


def model_years(vin: str) -> list[int]:
    """Model years the 10th character can mean, newest first (it repeats every 30 years)."""
    if len(vin) < 10 or vin[9] not in _YEARS:
        return []
    first = 1980 + _YEARS.index(vin[9])
    return [y for y in (first + 60, first + 30, first) if y <= datetime.date.today().year + 1]


def model_year(vin: str) -> int | None:
    """The model year. North American cars, light trucks and vans since 2010 mark the 30-year
    cycle in the 7th character (a letter from 2010, a digit before); elsewhere it's the most
    recent year the code can mean."""
    years = model_years(vin)
    if not years:
        return None
    if len(vin) >= 7 and vin[0] in "12345":
        newer = vin[6].isalpha()
        pick = [y for y in years if (y >= 2010) == newer]
        if pick:
            return pick[0]
    return years[0]


@dataclass
class Vin:
    vin: str
    valid: bool                     # 17 characters, none of I / O / Q
    wmi: str = ""
    make: str = ""
    manufacturer: str = ""
    vehicle_type: str = ""
    country: str = ""
    year: int | None = None
    check_ok: bool | None = None    # None: no check digit to judge (not 17 characters)
    plant: str = ""
    serial: str = ""

    def summary(self) -> str:
        """'2014 Subaru · Passenger Car · Japan', as much as is known."""
        bits = [" ".join(str(b) for b in (self.year, self.make or self.manufacturer) if b)]
        bits += [b for b in (self.vehicle_type, self.country) if b]
        return " · ".join(b for b in bits if b)

    def notes(self) -> list[str]:
        """What a technician should know about the decode."""
        out = []
        if not self.valid:
            out.append("Not a 17-character VIN (or it holds I, O or Q): only what it can say is shown.")
        elif self.check_ok is False:
            out.append("The check digit (9th character) doesn't match. Normal outside North America; "
                       "in North America, check the VIN was read correctly.")
        if self.valid and not self.make and not self.manufacturer:
            out.append("The maker code (first three characters) isn't in NHTSA's list.")
        if self.vehicle_type.lower() == "incomplete vehicle":
            out.append("'Incomplete vehicle' is NHTSA's class for a chassis cab or cutaway that another "
                       "company finishes with a body (a work truck, an ambulance): the model isn't in its "
                       "maker code. The body builder's label on the door frame names the final vehicle.")
        return out


def _primary(makes: str, manufacturer: str) -> str:
    """vPIC lists every make a WMI was used for ('Lexus / Toyota'); the one in the manufacturer's
    name is the likely one."""
    names = [m for m in makes.split(" / ") if m]
    for m in names:
        if m.upper() in manufacturer.upper():
            return m
    return names[0] if len(names) == 1 else makes


def lookup_wmi(vin: str) -> tuple[str, list[str]]:
    """(the WMI used, [make, manufacturer, type, country]) from the vPIC table."""
    t = _wmi_table()
    s, table = t.get("strings") or [], t.get("wmi") or {}
    keys = []
    if len(vin) >= 14 and vin[2] == "9":                     # a small maker: WMI + characters 12-14
        keys.append(vin[:3] + vin[11:14])
    keys.append(vin[:3])
    for k in keys:
        if k in table:
            return k, [s[i] if i < len(s) else "" for i in table[k]]
    return vin[:3], ["", "", "", ""]


def decode(text: str) -> Vin:
    v = clean(text)
    valid = len(v) == 17 and set(v) <= ALLOWED
    out = Vin(v, valid)
    if len(v) < 3:
        return out
    out.wmi, (makes, out.manufacturer, vtype, country) = lookup_wmi(v)
    # vPIC writes these in capitals ('UNITED STATES (USA)'): shown as words ('United States')
    out.vehicle_type = vtype.title() if vtype.isupper() else vtype
    country = country.split(" (")[0]
    out.country = country.title() if country.isupper() else country
    out.make = _primary(makes, out.manufacturer)
    if len(v) == 17:
        out.check_ok = check_digit(v) == v[8]
        out.year = model_year(v)
        out.plant, out.serial = v[10], v[11:]
    return out
