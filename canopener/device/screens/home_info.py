"""What the big CAN and Car tiles say (``home.HomeScreen``, the "big" layout): rows of (label, value,
colour role), the most useful first, so a small screen drops the last ones.

Nothing here asks the machine anything: it's what the app already knows (the last codes read, the
modules heard, values arriving), and a value that has stopped arriving isn't shown.
"""

import time

from ...core import canopen, car_memory, link, profiles
from ...obd import vin as vinlib
from ..context import bitrate_label
from . import can, car
from .connect import LAMPS, lamp_status, worst_code
from .live import RAW, fmt_value

FRESH_S = 5.0               # a value older than this has stopped arriving: left out
KEY_SPNS = (190, 110, 168, 247)         # engine speed, coolant, battery, engine hours: when none are ticked
KEY_PIDS = (0x0C, 0x05, 0x0D, 0x42)     # the same for a car: rpm, coolant, road speed, module voltage
MAX_VALUES = 4


def owner(ctx) -> str:
    """Whose connection it is: "car", "can", or "" when there is none."""
    if ctx.connection is None:
        return ""
    return "car" if ctx.protocol == profiles.OBD2 else "can"


def info(ctx, mode_id: str) -> tuple[str, list[tuple[str, str, str]], tuple | None]:
    """(status line, rows, corner badge) for the CAN or Car tile."""
    who = owner(ctx)
    if mode_id == "can":
        if who == "can":
            return can.status(ctx), _can_rows(ctx), can.badge(ctx)
        return ("In use on a car" if who else can.status(ctx)), _can_idle(ctx), None
    if who == "car":
        return car.status(ctx), _car_rows(ctx), car.badge(ctx)
    return car.status(ctx), _car_idle(ctx), None


# --- connected ----------------------------------------------------------------------------------
def _codes_row(ctx) -> tuple[str, str, str]:
    n = ctx.code_count()
    if n is None:
        return ("Codes", "reading..." if ctx.busy and "code" in ctx.busy.lower() else "not read yet", "dim")
    if ctx.codes_unsure:
        return ("Codes", "not known: nothing answered", "warn")
    if not n:
        when = time.strftime("%H:%M", time.localtime(ctx.codes_read_at)) if ctx.codes_read_at else ""
        return ("Codes", f"none at {when}" if when else "none", "ok")
    return ("Codes", worst_code(ctx) + (f"  +{n - 1}" if n > 1 else ""), "bad")


def values(ctx, model, key_of, wanted) -> list[tuple[str, str, str]]:
    """Live values: the ones ticked on the Live page, else the usual ones that are there."""
    now = time.time()
    rows = [model.rows[k] for k in list(model.selected) if k in model.rows]
    if not rows:
        found = {}
        for row in list(model.rows.values()):
            found.setdefault(key_of(row.sig), row)
        rows = [found[w] for w in wanted if w in found]
    out = []
    for row in rows:
        if row.value is None or now - row.t > FRESH_S:
            continue
        value, unit, _, bad = fmt_value(model, row, ctx.units)
        out.append((row.sig.name, value if unit in ("", RAW) else f"{value} {unit}", "bad" if bad else "text"))
    return out[:MAX_VALUES]


def _can_rows(ctx) -> list:
    rows = [_codes_row(ctx)]
    lit = [label for key, label, _ in LAMPS if lamp_status(ctx)[key]]
    if lit:
        rows.append(("Lamps on", ", ".join(lit), "warn"))
    r = ctx.roster
    problems = len(r.problems) if r is not None else 0
    n = ctx.module_count()
    concern = next((c for c in map(canopen.node_concern, ctx.session.canopen_nodes()) if c), "") \
        if ctx.session is not None and profiles.speaks_canopen() else ""
    rows.append(("Modules", f"{n}, {problems} missing or quiet" if problems else f"{n}, one to look at" if concern
                 else str(n), "bad" if problems else "warn" if concern else "text"))
    shown = values(ctx, ctx.j1939_live, lambda sig: sig.spn, KEY_SPNS)
    rows += shown or [("Live values", str(len(ctx.j1939_live.rows)) if ctx.j1939_live.rows else "none yet", "dim")]
    if ctx.second is not None:
        heard = sum(len(x) for x in ctx.second_codes())
        rows.append((ctx.second_port.label if ctx.second_port is not None else "CAN 2",
                     ctx.second_speaks() + (f", {heard} code{'s' * (heard != 1)}" if heard else ""),
                     "warn" if heard else "dim"))
    return rows


def _car_rows(ctx) -> list:
    r = ctx.car_report
    active = [c for m in r.modules for c in m.active_codes()] if r is not None else []
    if active:                          # the scan covers every module, the OBD-II codes only the emissions ones
        first = active[0]
        rows = [("Codes", (first.text or first.code) + (f"  +{len(active) - 1}" if len(active) > 1 else ""), "bad")]
    else:
        rows = [_codes_row(ctx)]
    if r is None or not r.modules:
        rows.append(("Modules", f"{ctx.module_count()} answered", "text"))
    volts = next((row for row in list(ctx.meter_live.rows.values()) if row.sig.name == "Battery (OBD port)"), None)
    if volts is not None and volts.value is not None:       # (read every 15 s while nobody watches it)
        value, unit, _, bad = fmt_value(ctx.meter_live, volts, ctx.units)
        rows.append(("Battery", f"{value} {unit}", "bad" if bad else "text"))
    rows += values(ctx, ctx.obd_live, lambda sig: getattr(sig, "pid", None), KEY_PIDS)
    if r is not None and r.vin:
        rows.append(("VIN", r.vin, "dim"))
    return rows


# --- not connected ------------------------------------------------------------------------------
_LEVELS = {link.OK: "ok", link.SIM: "text", link.WAIT: "warn", link.BAD: "bad"}


def _can_idle(ctx) -> list:
    s = ctx.settings
    rows = []
    if s.get("can.source") != "elm":
        rows.append(("Adapter", ctx.adapter.text.removeprefix("Adapter "), _LEVELS.get(ctx.adapter.level, "dim")))
    rows.append(("Bitrate", bitrate_label(int(s.get("can.bitrate") or 0)), "text"))
    if not owner(ctx):                  # (on a car it's the car's)
        rows.append(("Profile", ctx.profile_label(), "text"))
    if s.get("can.listen_only"):
        rows.append(("Listen-only", "on: never transmits", "warn"))
    if s.get("can.second") == "watch" and ctx.other_port() is not None:
        rows.append((ctx.other_port().label, "watched too", "text"))
    return rows


_last_car: dict = {}        # {"at": when it was looked up, "row": ...}


def _car_idle(ctx) -> list:
    rows = [("Bluetooth adapter", ctx.bt_label(), "text" if ctx.settings.get("elm.adapter") else "dim")]
    now = time.monotonic()
    if not _last_car or now - _last_car["at"] > 30.0:       # (a look at the disk: not every frame)
        got = car_memory.latest()
        row = None
        if got is not None:
            v = vinlib.decode(got[0])
            name = " ".join(str(b) for b in (v.year, v.make or v.manufacturer) if b) or got[0]
            row = ("Last car", f"{name}, {time.strftime('%b %d', time.localtime(got[1])).replace(' 0', ' ')}", "text")
        _last_car.update(at=now, row=row)
    if _last_car["row"]:
        rows.append(_last_car["row"])
    return rows
