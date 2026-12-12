"""What a car taught us about its extended live data, kept per car (by VIN), so the next time it's
connected the app doesn't spend the first minute asking again what it already refused.

``~/.config/canopener/cars/<VIN>.json`` holds, for the OBDb signalset in use (``core.obdb``), the
commands the car refused as not supported (by command ID, with the module's reason), the modules
that answered nothing at all, and the commands it did answer. Written while live data streams
(``remember``), read when the car is scanned again (``recall``). It only steers what is asked first:
a remembered refusal is still shown, with when it was learned, and **Forget** starts over.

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
    if mem == {**old, "updated": mem["updated"]}:
        return False
    os.makedirs(folder(), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(mem, f, indent=1)
    os.replace(tmp, p)
    return True


def forget(vin: str) -> bool:
    p = path(vin)
    if p and os.path.exists(p):
        os.remove(p)
        return True
    return False


def summary(mem: dict) -> str:
    """'remembered from 2026-12-12: 72 refused, 1 module silent' (or '')."""
    if not mem:
        return ""
    parts = [f"{len(mem.get('refused') or {})} refused"] if mem.get("refused") else []
    if mem.get("silent_modules"):
        n = len(mem["silent_modules"])
        parts.append(f"{n} module{'s' if n != 1 else ''} silent ({', '.join(mem['silent_modules'])})")
    return f"remembered from {mem.get('updated', '?')}: " + ", ".join(parts) if parts else ""
