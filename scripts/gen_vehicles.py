#!/usr/bin/env python3
"""Draft CANopener's vehicle library (``canopener/vehicles/<maker>.json``) from opendbc.

opendbc (https://github.com/commaai/opendbc, MIT licence, (c) comma.ai) is openpilot's car
library. For each maker it lists the diagnostic modules openpilot asks for their firmware version
on the cars it supports (``<maker>/fingerprints.py``: module kind, request ID, sub-address, per
model) and a few more it knows of (``values.py``: ``extra_ecus``, answer-ID offsets, notes). Those
addresses were seen answering on real cars by openpilot's contributors.

This turns them into one entry per module address per maker, with the models it was seen on, as
*hints*: the car scan tries these addresses first and still confirms each one on the car. Every
entry names its source and stays ``"sure": false`` until a capture of ours confirms it.

    python scripts/gen_vehicles.py                  # fetch opendbc's files from GitHub
    python scripts/gen_vehicles.py --from DIR       # or read DIR/<maker>/{fingerprints,values}.py

Entries we add by hand (``"source"`` not opendbc) are kept when it runs again.
"""

import argparse
import ast
import io
import json
import os
import re
import sys
import tokenize
import urllib.request

RAW = "https://raw.githubusercontent.com/commaai/opendbc/master/opendbc/car/{}/{}"
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "canopener", "vehicles")
SOURCE = "opendbc (github.com/commaai/opendbc, MIT, (c) comma.ai)"
# opendbc's folders and the makes (as NHTSA's vPIC names them) each one covers.
BRANDS = {
    "toyota": ("Toyota", ["Toyota", "Lexus", "Scion"]),
    "honda": ("Honda", ["Honda", "Acura"]),
    "hyundai": ("Hyundai", ["Hyundai", "Kia", "Genesis"]),
    "subaru": ("Subaru", ["Subaru"]),
    "gm": ("GM", ["Chevrolet", "GMC", "Cadillac", "Buick", "Pontiac", "Saturn", "Hummer"]),
    "ford": ("Ford", ["Ford", "Lincoln", "Mercury"]),
    "volkswagen": ("Volkswagen", ["Volkswagen", "Audi", "Skoda", "SEAT", "Cupra"]),
    "nissan": ("Nissan", ["Nissan", "Infiniti"]),
    "mazda": ("Mazda", ["Mazda"]),
    "chrysler": ("Chrysler", ["Chrysler", "Dodge", "Jeep", "Ram", "Fiat"]),
    "tesla": ("Tesla", ["Tesla"]),
    "rivian": ("Rivian", ["Rivian"]),
}
# opendbc's module kinds -> ours (core.carscan.KINDS gives the plain names).
KINDS = {"engine": "engine", "transmission": "transmission", "abs": "abs", "vsa": "abs", "eps": "steering",
         "srs": "airbag", "fwdRadar": "radar", "fwdCamera": "camera", "hvac": "climate", "hybrid": "hybrid",
         "gateway": "gateway", "combinationMeter": "cluster", "dsu": "cruise", "electricBrakeBooster": "brakes",
         "shiftByWire": "shifter", "programmedFuelInjection": "engine", "hud": "display", "adas": "adas",
         "parkingAdas": "parking", "cornerRadar": "radar", "telematics": "telematics", "body": "body",
         "debug": "", "unknown": ""}
# The Toyota note in values.py lists modules openpilot doesn't query: "- Name (0x7c0)".
_NOTE = re.compile(r"#\s*-\s*(?P<name>[^(]+?)\s*\((?P<addrs>.+)\)\s*$")
_RESP = re.compile(r"#\s*Responds to (?P<proto>UDS|KWP)")
NOTE_KINDS = {"combination meter": "cluster", "hv battery": "hybrid", "motor generator": "hybrid",
              "brake": "abs", "parking brake": "brakes", "telematics": "telematics", "steering angle": "steering",
              "eps": "steering", "srs": "airbag", "airbag": "airbag", "gateway": "gateway", "body control": "body"}


def fetch(brand: str, name: str, src: str | None) -> str:
    if src:
        path = os.path.join(src, brand, name)
        if not os.path.exists(path):
            path = os.path.join(src, f"{brand}_{name}")
        if not os.path.exists(path):
            return ""
        with open(path, encoding="utf-8") as f:
            return f.read()
    try:
        with urllib.request.urlopen(RAW.format(brand, name), timeout=60) as r:
            return r.read().decode("utf-8")
    except OSError:
        return ""


def _value(node, consts: dict):
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return consts.get(node.id)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        v = _value(node.operand, consts)
        return -v if isinstance(v, int) else None
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def fingerprints(text: str) -> dict[tuple, set[str]]:
    """(kind, address, sub-address) -> the models it was seen on."""
    out: dict[tuple, set[str]] = {}
    if not text:
        return out
    for node in ast.walk(ast.parse(text)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) \
            else []
        if any(isinstance(t, ast.Name) and t.id == "FW_VERSIONS" for t in targets) and isinstance(node.value, ast.Dict):
            for car_key, ecus in zip(node.value.keys, node.value.values):
                car = car_key.attr if isinstance(car_key, ast.Attribute) else None
                if not car or not isinstance(ecus, ast.Dict):
                    continue
                for k in ecus.keys:
                    if isinstance(k, ast.Tuple) and len(k.elts) == 3:
                        kind, addr, sub = (_value(e, {}) for e in k.elts)
                        if isinstance(addr, int):
                            out.setdefault((kind, addr, sub), set()).add(car)
    return out


def values(text: str) -> tuple[set[int], list[tuple], list[tuple]]:
    """(answer-ID offsets, extra modules [(kind, addr, sub, comment)], noted modules
    [(name, addr, sub, protocol)])."""
    if not text:
        return {8}, [], []
    tree = ast.parse(text)
    consts = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            v = _value(node.value, consts)
            if isinstance(v, int):
                consts[node.targets[0].id] = v
    offsets = {8}
    extras = []
    comments = {}
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.COMMENT:
            comments[tok.start[0]] = tok.string.lstrip("# ").strip()
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "rx_offset":
            v = _value(node.value, consts)
            if isinstance(v, int):
                offsets.add(v)
        if isinstance(node, ast.keyword) and node.arg == "extra_ecus" and isinstance(node.value, ast.List):
            for e in node.value.elts:
                if isinstance(e, ast.Tuple) and len(e.elts) == 3:
                    kind, addr, sub = (_value(x, consts) for x in e.elts)
                    if isinstance(addr, int):
                        extras.append((kind, addr, sub, comments.get(e.lineno, "")))
    noted, proto = [], ""
    for line in text.splitlines():
        m = _RESP.search(line)
        if m:
            proto = m.group("proto").lower()
            continue
        m = _NOTE.search(line)
        if m and proto:
            pairs = r"\(\s*(0x[0-9a-fA-F]+)\s*,\s*(0x[0-9a-fA-F]+)\s*\)|(0x[0-9a-fA-F]+)"
            for a in re.findall(pairs, m.group("addrs")):
                addr, sub = (int(a[0], 16), int(a[1], 16)) if a[0] else (int(a[2], 16), None)
                noted.append((m.group("name").replace('"', "").strip(), addr, sub, proto))
        elif not line.strip().startswith("#"):
            proto = ""
    return offsets, extras, noted


def _model(car: str, brand: str) -> str:
    """'HONDA_CIVIC_2022' -> 'Civic 2022' (opendbc's platform names, readable)."""
    words = car.split("_")
    if words and words[0].lower() in (brand, BRANDS[brand][0].lower()) and len(words) > 1:
        words = words[1:]
    return " ".join(w if w.isdigit() or len(w) <= 3 and w.isupper() and not w.isalpha() else w.title()
                    for w in words)


def _note_kind(name: str) -> str:
    low = name.lower()
    return next((k for key, k in NOTE_KINDS.items() if key in low), "")


def target(addr: int, sub, offset: int) -> dict:
    if addr > 0x7FF:
        tester, mod = addr & 0xFF, (addr >> 8) & 0xFF
        d = {"tx": f"{addr:08X}", "rx": f"{0x18DA0000 | (tester << 8) | mod:08X}"}
    else:
        d = {"tx": f"{addr:03X}", "rx": f"{(addr + offset) & 0x7FF:03X}"}
    if sub is not None:
        d["ext"] = f"{sub:02X}"
    return d


def build(brand: str, src: str | None) -> dict:
    title, makes = BRANDS[brand]
    fp = fingerprints(fetch(brand, "fingerprints.py", src))
    offsets, extras, noted = values(fetch(brand, "values.py", src))
    modules: dict[tuple, dict] = {}

    def add(kind, addr, sub, models=(), name="", protocol="", where="fingerprints.py", ours=None):
        ours = ours if ours is not None else (KINDS.get(kind, "") if kind else "")
        for off in sorted(offsets, key=lambda o: (o != 8, o)) if addr <= 0x7FF else [None]:
            t = target(addr, sub, off if off is not None else 8)
            key = (t["tx"], t["rx"], t.get("ext"))
            e = modules.setdefault(key, {**t, "kind": ours, "name": name, "models": [], "source": f"{SOURCE}, "
                                                                                                  f"{brand}/{where}",
                                         "sure": False})
            if protocol and not e.get("protocol"):
                e["protocol"] = protocol
            if name and not e["name"]:
                e["name"] = name
            if ours and not e["kind"]:
                e["kind"] = ours
            e["models"] = sorted(set(e["models"]) | {_model(m, brand) for m in models})

    for (kind, addr, sub), cars in sorted(fp.items(), key=lambda kv: (kv[0][1], kv[0][2] or 0)):
        add(kind, addr, sub, cars)
    for kind, addr, sub, comment in extras:
        add(kind, addr, sub, name=comment.split(",")[0].split("NOTE")[0].strip(), where="values.py (extra_ecus)")
    for name, addr, sub, proto in noted:
        add(None, addr, sub, name=name, protocol=proto, where="values.py (notes)", ours=_note_kind(name))
    out = sorted(modules.values(), key=lambda e: (len(e["tx"]), e["tx"], e.get("ext", ""), e["rx"]))
    for e in out:
        if not e["models"]:
            del e["models"]
        if not e["name"]:
            del e["name"]
    return {"make": title, "makes": makes, "source": SOURCE,
            "note": "Module addresses openpilot's contributors saw answering on real cars: hints the car scan tries "
                    "first, each confirmed on the car itself. Answer IDs other than request + 8 come from opendbc's "
                    "answer offsets for this maker.",
            "modules": out}


def merge(path: str, doc: dict) -> dict:
    """Keep the entries we added by hand (their source isn't opendbc) and the hand-written keys."""
    if not os.path.exists(path):
        return doc
    with open(path, encoding="utf-8") as f:
        old = json.load(f)
    mine = [m for m in old.get("modules", []) if not str(m.get("source", "")).startswith("opendbc")]
    keys = {k: v for k, v in old.items() if k not in doc}
    return {**doc, **keys, "modules": doc["modules"] + mine}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--from", dest="src", help="a folder of opendbc's files (<maker>/fingerprints.py, values.py)")
    args = ap.parse_args(argv)
    os.makedirs(OUT, exist_ok=True)
    for brand in BRANDS:
        doc = build(brand, args.src)
        if not doc["modules"]:
            print(f"{brand}: nothing found", file=sys.stderr)
            continue
        path = os.path.join(OUT, f"{brand}.json")
        doc = merge(path, doc)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=1, ensure_ascii=False)
            f.write("\n")
        print(f"{brand}: {len(doc['modules'])} modules -> {path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
