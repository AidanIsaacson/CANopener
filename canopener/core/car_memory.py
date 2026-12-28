"""What a car taught us about its extended live data, kept per car (by VIN), so the next time it's
connected the app doesn't spend the first minute asking again what it already refused.

``~/.config/canopener/cars/<VIN>.json`` holds, for the OBDb signalset in use (``core.obdb``), the
commands the car refused as not supported (by command ID, with the module's reason), the modules
that answered nothing at all, and the commands it did answer; and, whatever the signalset, the
modules a full scan found (``"modules"``: a quick scan asks them too next time, ``core.carscan``).
Written while live data streams (``remember``), read when the car is scanned again (``recall``). It
only steers what is asked first: a remembered refusal is still shown, with when it was learned, and
**Forget** starts over on those (the modules found are kept).

Local to this unit, never uploaded with a capture. Standard library only; no Qt, no Pygame.
"""

import json
import os
import re
import time

from . import config

VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{11,17}$")


def folder() -> str:
    return os.path.join(config.config_dir(), "cars")


def path(vin: str) -> str | None:
    v = (vin or "").strip().upper()
    return os.path.join(folder(), v + ".json") if VIN_RE.match(v) else None


def recall(vin: str, signalset: str = "") -> dict:
    """What was learned about this car ({} if nothing, or for another signalset)."""
    p = path(vin)
    if not p:
        return {}
    try:
        with open(p, encoding="utf-8") as f:
            mem = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(mem, dict) or (signalset and mem.get("signalset") != signalset):
        return {}
    return mem


def remember(vin: str, signalset: str, year, streamer) -> bool:
    """Keep what ``streamer`` (``core.obd_stream.ObdStreamer``) has learned about this car's OBDb
    commands. Merges with what was known: an answer clears an older refusal."""
    p = path(vin)
    if not p or not signalset:
        return False
    learned = streamer.learned()
    if not (learned["refused"] or learned["silent_modules"] or learned["answered"]):
        return False
    old = recall(vin, signalset)
    refused = {k: v for k, v in (old.get("refused") or {}).items() if k not in learned["answered"]}
    refused.update(learned["refused"])
    answered = sorted(set(old.get("answered") or []) - set(learned["refused"]) | set(learned["answered"]))
    silent = set(learned["silent_modules"]) | (set(old.get("silent_modules") or []) - set(learned["heard_modules"]))
    silent = sorted(silent)
    mem = {"vin": vin.strip().upper(), "signalset": signalset, "year": year, "updated": time.strftime("%Y-%m-%d"),
           "refused": refused, "silent_modules": silent, "answered": answered}
    if mem == {k: v for k, v in {**old, "updated": mem["updated"]}.items() if k != "modules"}:
        return False
    found = _raw(p).get("modules")
    if found:
        mem["modules"] = found              # (kept whatever the signalset: they're the car's)
    _write(p, mem)
    return True


def _raw(p: str) -> dict:
    try:
        with open(p, encoding="utf-8") as f:
            mem = json.load(f)
    except (OSError, ValueError):
        return {}
    return mem if isinstance(mem, dict) else {}


def _write(p: str, mem: dict):
    os.makedirs(folder(), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(mem, f, indent=1)
    os.replace(tmp, p)


def modules(vin: str) -> list[dict]:
    """The modules earlier full scans of this car found: [{"request", "response", "extended",
    "address", "title", "found"}] (IDs as ints)."""
    p = path(vin)
    got = _raw(p).get("modules") if p else None
    out = []
    for m in got if isinstance(got, list) else []:
        try:
            out.append({"request": int(m["request"]), "response": int(m["response"]),
                        "extended": bool(m.get("extended")),
                        "address": None if m.get("address") is None else int(m["address"]),
                        "title": str(m.get("title") or ""), "found": str(m.get("found") or ""),
                        "second_bus": int(m.get("second_bus") or 0)})
        except (KeyError, TypeError, ValueError):
            continue
    return out


def route(vin: str, backend) -> int:
    """Tell a Bluetooth adapter which of this car's modules are on the connector's second CAN bus, as an
    earlier scan found: how many. It listens there first and asks only if the bus is still alive."""
    ids = {m["request"] for m in modules(vin) if m["second_bus"]}
    find = getattr(backend, "find_second_bus", None)
    if not ids or find is None or not find():
        return 0
    backend.second_ids |= ids
    return len(ids)


def remember_modules(vin: str, found: list[dict]) -> bool:
    """Keep the modules a full scan found (``modules``' shape), merged with those known, by their IDs."""
    p = path(vin)
    if not p or not found:
        return False
    key = lambda m: (m["request"], m["extended"], m["address"])     # noqa: E731
    known = {key(m): m for m in modules(vin)}
    before = dict(known)
    for m in found:
        known[key(m)] = {**known.get(key(m), {}), **m}
    if known == before:
        return False
    mem = _raw(p) or {"vin": vin.strip().upper()}
    mem["modules"] = sorted(known.values(), key=lambda m: (m["extended"], m["request"], m["address"] or 0))
    _write(p, mem)
    return True


def latest() -> tuple[str, float] | None:
    """(VIN, when) of the car remembered last, or None."""
    try:
        with os.scandir(folder()) as it:
            cars = [(e.stat().st_mtime, e.name[:-5]) for e in it if e.name.endswith(".json")]
    except OSError:
        return None
    cars = [(t, vin) for t, vin in cars if VIN_RE.match(vin)]
    return (max(cars)[1], max(cars)[0]) if cars else None


def forget(vin: str) -> bool:
    """Forget what the car's live data taught (its refusals, silent modules, answers): everything is
    asked again. The modules a full scan found are kept: they're still there."""
    p = path(vin)
    if not p or not os.path.exists(p):
        return False
    found = _raw(p).get("modules")
    if found:
        _write(p, {"vin": vin.strip().upper(), "modules": found})
    else:
        os.remove(p)
    return True


def summary(mem: dict) -> str:
    """'remembered from 2026-12-12: 72 refused, 1 module silent' (or '')."""
    if not mem:
        return ""
    parts = [f"{len(mem.get('refused') or {})} refused"] if mem.get("refused") else []
    if mem.get("silent_modules"):
        n = len(mem["silent_modules"])
        parts.append(f"{n} module{'s' if n != 1 else ''} silent ({', '.join(mem['silent_modules'])})")
    return f"remembered from {mem.get('updated', '?')}: " + ", ".join(parts) if parts else ""
