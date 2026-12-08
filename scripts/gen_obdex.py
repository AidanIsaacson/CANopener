#!/usr/bin/env python3
"""Build CANopener's generic trouble-code book from obdex (https://github.com/foerbsnavi/obdex).

obdex is an open database of every generic SAE J2012 code (P0, P2, P3, B0, C0, U0, U3), each
entry rewritten in its own words from public regulations, manufacturer bulletins and service
documents, with the sources listed. Its data is CC0-1.0 (public domain dedication), so it can
ship inside CANopener (GPL-2.0-or-later); the credit is in README "License" and in the file.

Writes two files in ``canopener/obd/data/``: ``obdex-titles.json.gz`` (each code's English title and
flags, small, read whenever a code is shown) and ``obdex.json.gz`` (the description, common
causes with how likely each is, symptoms, related codes and up to three sources, read only when a
code's help is opened). Run it
again to update::

    python scripts/gen_obdex.py                 # fetch the YAML from GitHub
    python scripts/gen_obdex.py --from DIR      # or read B0xxx_enriched.yaml ... from DIR

Needs PyYAML at build time only (``pip install pyyaml``); CANopener reads the result with the
standard library.
"""

import argparse
import datetime
import gzip
import json
import os
import sys
import urllib.request

FAMILIES = ("P0", "P2", "P3", "B0", "C0", "U0", "U3")
RAW = "https://raw.githubusercontent.com/foerbsnavi/obdex/main/data/generic/{}xxx_enriched.yaml"
DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "canopener", "obd", "data")
LIKELY = {"high": 3, "medium": 2, "low": 1}
FLAGS = ("mil", "emissions_relevant", "drive_cycle_required", "limp_mode_possible")


def _en(v) -> str:
    if isinstance(v, dict):
        return (v.get("en") or "").strip()
    return (v or "").strip() if isinstance(v, str) else ""


def _load(family: str, src: str | None) -> list[dict]:
    import yaml
    if src:
        with open(os.path.join(src, f"{family}xxx_enriched.yaml"), encoding="utf-8") as f:
            return yaml.safe_load(f)
    with urllib.request.urlopen(RAW.format(family), timeout=120) as r:
        return yaml.safe_load(r.read().decode("utf-8"))


def entry(e: dict) -> list:
    """One code, compact: [title, description, [[cause, likelihood 1-3]...], [symptom...],
    flag bits, [related...], [source...], reviewed]."""
    causes = [[_en(c.get("label")), LIKELY.get(c.get("likelihood"), 0)] for c in e.get("common_causes") or []]
    flags = e.get("flags") or {}
    bits = sum(1 << i for i, k in enumerate(FLAGS) if flags.get(k))
    return [_en(e.get("title")), _en(e.get("description")), [c for c in causes if c[0]],
            [s for s in (_en(x) for x in e.get("symptoms") or []) if s], bits,
            list(e.get("related_codes") or [])[:8], list(e.get("sources") or [])[:3], str(e.get("reviewed") or "")]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--from", dest="src", help="a folder holding obdex's <family>xxx_enriched.yaml files")
    args = ap.parse_args(argv)
    codes = {}
    for fam in FAMILIES:
        for e in _load(fam, args.src):
            if e.get("code"):
                codes[e["code"].upper()] = entry(e)
    head = {"source": "obdex, https://github.com/foerbsnavi/obdex (data CC0-1.0)",
            "built": datetime.date.today().isoformat(), "flags": list(FLAGS)}
    codes = dict(sorted(codes.items()))
    titles = {**head, "fields": ["title", "flags"], "codes": {k: [v[0], v[4]] for k, v in codes.items()}}
    details = {**head, "fields": ["description", "causes", "symptoms", "related", "sources", "reviewed"],
               "codes": {k: [v[1], v[2], v[3], v[5], v[6], v[7]] for k, v in codes.items()}}
    os.makedirs(DATA, exist_ok=True)
    for name, doc in (("obdex-titles.json.gz", titles), ("obdex.json.gz", details)):
        path = os.path.join(DATA, name)
        raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        with gzip.GzipFile(path, "wb", mtime=0) as f:     # mtime 0: the same input gives the same bytes
            f.write(raw)
        print(f"{len(codes)} codes -> {path} ({os.path.getsize(path) // 1024} KiB)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
