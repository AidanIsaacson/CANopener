#!/usr/bin/env python3
"""Draft device-library entries (canopener/devices/*.json) from a controller manual's text.

For a person to review, never to run blind: it reads ``pdftotext -layout`` output of a maker's
manual and prints JSON for the device file's ``objects`` (name, unit, scale, signed: from the
manual's variable tables, where each value is listed with its CANopen index and both its display
and raw ranges) and ``faults`` (code -> name, what the controller does, how it clears). The
"does" and "clears" texts are composed here from the manual's fault-action keywords and clear
conditions, in our own words, rather than copied.

    pdftotext -layout manual.pdf manual.txt
    scripts/devices_from_manual.py curtis manual.txt > draft.json

Layouts understood: Curtis manuals with "0xNNNN 0xSS" index lines (1232E-38E OS30, F series),
Curtis troubleshooting charts (decimal codes, or flash code + 0xNN hex code), and Zapi alarm
tables ("CODE  ALARM NAME" rows). Anything it can't parse is simply left out.
"""

import json
import re
import sys

NUM = r"[–\-−]?\d[\d,]*(?:\.\d+)?"
DASH = r"\s*[–\-−]\s*"
INDEX = re.compile(r"^\s*0x([0-9A-Fa-f]{4})\s+0x([0-9A-Fa-f]{2})\b")
DISPLAY = re.compile(rf"^\s*(?P<name>[A-Za-z][^\t]*?)\s{{2,}}(?P<lo>{NUM}){DASH}(?P<hi>{NUM})\s*"
                     r"(?P<unit>[A-Za-z%°µ/]+(?:\s?[A-Za-z]+)?)?")
RAW = re.compile(rf"^\s*(?P<var>[A-Za-z][A-Za-z0-9_]+)\s+(?P<lo>{NUM}){DASH}(?P<hi>{NUM})")
ONOFF = re.compile(r"^\s*(?P<name>[A-Za-z][^\t]*?)\s{2,}On\s*/\s*Off")
UNITS = {"amps": "A", "amp": "A", "a": "A", "volts": "V", "volt": "V", "v": "V", "deg": "°", "degrees": "°",
         "°c": "°C", "c": "°C", "sec": "s", "s": "s", "seconds": "s", "msec": "ms", "ms": "ms", "hours": "h",
         "hrs": "h", "h": "h", "rpm": "rpm", "%": "%", "hz": "Hz", "khz": "kHz", "km/h": "km/h", "mph": "mph",
         "ma": "mA", "mv": "mV", "ohms": "ohm", "w": "W", "kw": "kW", "nm": "Nm", "mm": "mm", "kph": "km/h"}

EFFECTS = [  # (keyword in the manual's fault-action column, what it means, in our words)
    ("ShutdownVehicle", ""),
    ("ShutdownMotor", "stops the motor"), ("ShutdownMainContactor", "opens the main contactor"),
    ("ShutdownEMBrake", "applies the brake"), ("ShutdownThrottle", "ignores the throttle"),
    ("ShutdownInterlock", "drops the interlock"), ("ShutdownPump", "stops the pump"),
    ("ShutdownLift", "stops lifting"), ("ShutdownLower", "stops lowering"), ("FullBrake", "brakes hard"),
    ("ShutdownDriver", "switches off the drivers"), ("ReducedDriveTorque", "cuts drive power"),
]


NOT_NAMES = {"Reduced", "Full", "FullBrake", "Warning", "Stop", "Stop.", "None", "Shutdown", "Shutdown.", "No", "Set",
             "Clear", "See", "Bring", "Cycle"}


def _num(s: str) -> float:
    return float(s.replace("–", "-").replace("−", "-").replace(",", ""))


def _nice(x: float) -> float:
    return float(f"{x:.6g}")


def sentence(name: str) -> str:
    """'Controller Severe Undertemp' -> 'Controller severe undertemp' (acronyms kept)."""
    words = name.strip().split()
    out = [w if (i == 0 or (w.isupper() and len(w) > 1) or any(c.isdigit() for c in w)) else w.lower()
           for i, w in enumerate(words)]
    return " ".join(out).replace("_", " ")


def objects(lines: list[str]) -> dict:
    out = {}
    for i, line in enumerate(lines):
        m = INDEX.match(line)
        if not m or i < 2:
            continue
        key = f"0x{m.group(1).upper()}:{int(m.group(2), 16)}"
        raw, disp = RAW.match(lines[i - 1]), DISPLAY.match(lines[i - 2])
        onoff = ONOFF.match(lines[i - 2])
        if onoff:
            out[key] = {"name": onoff["name"].strip(), "enum": {"0": "Off", "1": "On"}}
            continue
        if not disp:
            continue
        entry = {"name": disp["name"].strip()}
        unit = UNITS.get((disp["unit"] or "").strip().split(" ")[0].lower(), "")
        if unit:
            entry["unit"] = unit
        entry["name"] = entry["name"].replace("_", " ")
        if raw:
            rlo, rhi, dlo, dhi = _num(raw["lo"]), _num(raw["hi"]), _num(disp["lo"]), _num(disp["hi"])
            if rhi != rlo and (dhi - dlo) != 0:
                scale = _nice((dhi - dlo) / (rhi - rlo))
                if abs(scale - 1) > 1e-9:
                    entry["scale"] = scale
            if rlo < 0:
                entry["signed"] = True
        out[key] = entry
    return out


def _effects(block: str) -> str:
    if "ShutdownAll" in block:
        return "shuts everything down"
    did = [text for word, text in EFFECTS if word in block and text]
    if not did and re.search(r"\bShutdown\.", block):
        did = ["shuts down"]
    if not did and re.search(r"\bNone\b|Warning|no action", block, re.I):
        return "warns only"
    return ", ".join(dict.fromkeys(did))


def _clears(block: str) -> str:
    """The clear condition, read down its own column (charts wrap each cell over a few lines)."""
    lines = block.splitlines()
    text = ""
    for i, line in enumerate(lines):
        col = line.find("Clear:")
        if col < 0:
            continue
        cell = [line[col + 6:col + 6 + 38]] + [x[max(0, col - 2):col + 40] for x in lines[i + 1:i + 3]]
        text = " ".join(c.strip() for c in cell).lower()
        break
    if not text and lines:      # charts with an unlabelled condition column ("Cycle KSI.")
        first = " ".join(lines[:3]).lower()
        text = "ksi" if "cycle ksi" in first else ("bring" if "bring" in first else "")
    if "interlock" in text and ("reset" in text or "ksi" in text):
        return "cycle the interlock, or turn the key off and on"
    if "interlock" in text:
        return "cycle the interlock"
    if "ksi" in text or "reset" in text or "power" in text:
        return "turn the key off and on"
    if "throttle" in text:
        return "release the throttle"
    if text:
        return "goes away by itself when the condition clears"
    return ""


def curtis_faults(lines: list[str]) -> dict:
    """Curtis charts: '12 Controller Overcurrent ...' rows, or 'flash 1-2' then '0x12 Name'."""
    text = "\n".join(lines)
    out = {}
    # F series: the summary list ("1-2   0x12   Controller Overcurrent   0x2510")
    for m in re.finditer(r"^\s+(\d{1,2}-\d{1,2})\s+0x([0-9A-Fa-f]{2})\s+([A-Z][A-Za-z0-9 /&+\-'().]+?)\s{2,}"
                         r"0x[0-9A-Fa-f]{4}", text, re.M):
        name = re.sub(r"\s+thru\s+.*$", "", m.group(3), flags=re.I)        # "User 1 Fault thru User 32 Fault"
        out[m.group(2).upper()] = {"name": sentence(name), "flash": m.group(1)}
    rows = []
    if out:   # its detailed chart: a block from each '0xNN Name_Active' line to the next
        for m in re.finditer(r"^\s+0x([0-9A-Fa-f]{2})\s+[A-Z][A-Za-z0-9_]+", text, re.M):
            rows.append((m.group(1).upper(), m.start()))
    else:     # decimal codes: '12 Controller Overcurrent  1. ...'
        for m in re.finditer(r"^\s{0,4}(\d{2,3})\s{1,6}([A-Z][A-Za-z0-9 /&+\-'.]+?)(?:\s{2,}|\t| \d\. )", text, re.M):
            code = m.group(1)
            if code in out or not 10 <= int(code) <= 255:
                continue
            name = m.group(2)
            # a name wrapped onto the next line(s): each next line's first word, unless it's the effect column
            for follow in text[m.end():].split("\n")[1:3]:
                word = re.match(r"^\s+([A-Z][A-Za-z0-9/+]*(?: [A-Za-z][A-Za-z0-9/+]*){0,3}?)(?=\s{2,}|\t|$|\s+\d\.)",
                                follow)
                if not word or word.group(1).split()[0] in NOT_NAMES or word.group(1).startswith("Shutdown"):
                    break
                name += " " + word.group(1)
            out[code] = {"name": sentence(name)}
            rows.append((code, m.start()))
    rows.sort(key=lambda r: r[1])
    for n, (code, start) in enumerate(rows):
        end = rows[n + 1][1] if n + 1 < len(rows) else min(len(text), start + 1500)
        block = text[start:end]
        if code in out:
            does, clears = _effects(block), _clears(block)
            if does:
                out[code]["does"] = does
            if clears:
                out[code]["clears"] = clears
    return out


ZAPI_EFFECTS = [  # (words in the manual's effect column, what it means, in our words)
    (r"MC (is )?open", "opens the main contactor"), (r"EB (is )?applied", "applies the brake"),
    (r"traction (is )?stop|traction sopped|traction stopped", "stops traction"), (r"pump (is )?stop", "stops the pump"),
    (r"valves? (are |is )?stop", "stops the valves"), (r"speed (is )?reduced|reduced speed|cutback", "cuts speed"),
    (r"lift(ing)? (is )?(stop|inhibit)", "stops lifting"), (r"steering (is )?(stop|disabled)", "stops steering"),
    (r"MC is not closed", "keeps the main contactor open"), (r"default parameters", "runs on default settings"),
]
ROW = re.compile(r"^\s*([A-Z][A-Z0-9 .,+/\-#]{2,30}?[A-Z0-9.#])\s{2,}.*?\s(\d{1,3})\s+([0-9A-F]{4})\s+(\d{1,3})\s*$")
# the ACE3 layout: '... Key re-cycle   0x6010   8   8   8' (CANopen code, LED, Zapi number, LED)
ROW2 = re.compile(r"^\s*([A-Z][A-Z0-9 .,+/\-#]{2,30}?[A-Z0-9.#])\s{2,}.*?\s0[xX]([0-9A-Fa-f]{4})"
                  r"\s+(\d{1,3})\s+(\d{1,3})\s+\d{1,3}\s*$")


def zapi_alarms(lines: list[str]) -> dict:
    """Zapi alarm tables with a CANopen column: 'NAME  effect  condition  restart  LED  6010  8'. Keyed
    by the CANopen EMCY error code (what a node sends), with Zapi's own number and the LED code."""
    rows = []
    for i, line in enumerate(lines):
        if m := ROW.match(line):
            rows.append((i, (m.group(1), m.group(2), m.group(3).upper(), m.group(4))))
        elif m := ROW2.match(line):
            rows.append((i, (m.group(1), m.group(3), m.group(2).upper(), m.group(4))))
    out = {}
    for n, (i, m) in enumerate(rows):
        lo = (rows[n - 1][0] + i) // 2 + 1 if n else max(0, i - 3)
        hi = (i + rows[n + 1][0]) // 2 if n + 1 < len(rows) else min(len(lines), i + 4)
        block = " ".join(lines[lo:hi + 1])
        name, led, can, zapi = m[0].strip(), m[1], m[2], m[3]
        entry = {"name": name, "zapi": int(zapi), "led": int(led)}
        does = [text for pat, text in ZAPI_EFFECTS if re.search(pat, block, re.I)]
        if not does and re.search(r"no effect|warning", block, re.I):
            does = ["warns only"]
        if does:
            entry["does"] = ", ".join(dict.fromkeys(does))
        if re.search(r"key\s*(re-?\s*cycle|off)", block, re.I):
            entry["clears"] = "turn the key off and on"
        elif re.search(r"(traction|pump)[/ a-z]*request", block, re.I):
            entry["clears"] = "let go of the traction or pump request"
        elif re.search(r"install the correct software", block, re.I):
            entry["clears"] = "needs the right software loaded, then a key cycle"
        out.setdefault(f"0x{can}", entry)
    return out


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if len(argv) != 2 or argv[0] not in ("curtis", "zapi"):
        print(__doc__.split("\n\n")[2], file=sys.stderr)
        return 2
    with open(argv[1], encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()
    if argv[0] == "curtis":
        doc = {"objects": objects(lines), "faults": curtis_faults(lines)}
    else:
        doc = {"faults": zapi_alarms(lines)}
    json.dump(doc, sys.stdout, indent=1, ensure_ascii=False)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
