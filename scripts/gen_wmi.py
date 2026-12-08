#!/usr/bin/env python3
"""Build CANopener's VIN maker table from NHTSA's vPIC database.

vPIC (Product Information Catalog and Vehicle Listing, https://vpic.nhtsa.dot.gov) is the US
National Highway Traffic Safety Administration's VIN-decoding database: US-government open data,
free for public use. Its standalone download (https://vpic.nhtsa.dot.gov/downloads, the
PostgreSQL "plain" file) holds every World Manufacturer Identifier (a VIN's first three
characters, or first three plus 12-14 for small makers) with the make, manufacturer, vehicle type
and country.

Writes ``canopener/obd/data/wmi.json.gz`` so the app can name a vehicle's maker with no internet::

    python scripts/gen_wmi.py vPICList_lite_2026_11.plain.zip     # or the unzipped .sql
"""

import datetime
import gzip
import io
import json
import os
import sys
import zipfile

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "canopener", "obd", "data", "wmi.json.gz")
TABLES = {
    "vpic.country": ("id", "name"),
    "vpic.make": ("id", "name"),
    "vpic.manufacturer": ("id", "name"),
    "vpic.vehicletype": ("id", "name"),
    "vpic.wmi": ("id", "wmi", "manufacturerid", "makeid", "vehicletypeid", "countryid"),
    "vpic.wmi_make": ("wmiid", "makeid"),
}


def _lines(path: str):
    if path.endswith(".zip"):
        with zipfile.ZipFile(path) as z:
            name = next(n for n in z.namelist() if n.endswith(".sql"))
            with z.open(name) as f:
                yield from io.TextIOWrapper(f, encoding="utf-8", errors="replace")
    else:
        with open(path, encoding="utf-8", errors="replace") as f:
            yield from f


def read(path: str) -> dict[str, list[dict]]:
    """The COPY blocks of the tables we need, as rows of named columns."""
    out: dict[str, list[dict]] = {t: [] for t in TABLES}
    table = cols = None
    for line in _lines(path):
        if table is None:
            if line.startswith("COPY "):
                name = line.split()[1]
                if name in TABLES:
                    table = name
                    cols = [c.strip().strip('"') for c in line[line.index("(") + 1:line.index(")")].split(",")]
            continue
        if line.startswith("\\."):
            table = None
            continue
        vals = line.rstrip("\n").split("\t")
        row = dict(zip(cols, vals))
        out[table].append({k: (None if row.get(k) == "\\N" else row.get(k)) for k in TABLES[table]})
    return out


def build(t: dict[str, list[dict]]) -> dict:
    names = {k: {r["id"]: r["name"] for r in t[f"vpic.{k}"]} for k in ("country", "make", "manufacturer",
                                                                         "vehicletype")}
    makes_of: dict[str, list[str]] = {}
    for r in t["vpic.wmi_make"]:
        m = names["make"].get(r["makeid"])
        if m:
            makes_of.setdefault(r["wmiid"], []).append(m)
    strings: list[str] = []
    index: dict[str, int] = {}

    def s(v: str) -> int:
        if v not in index:
            index[v] = len(strings)
            strings.append(v)
        return index[v]

    wmis = {}
    for r in t["vpic.wmi"]:
        code = (r["wmi"] or "").strip().upper()
        if not code:
            continue
        makes = makes_of.get(r["id"]) or ([names["make"][r["makeid"]]] if r["makeid"] in names["make"] else [])
        wmis[code] = [s(" / ".join(sorted(set(makes)))), s(names["manufacturer"].get(r["manufacturerid"]) or ""),
                      s(names["vehicletype"].get(r["vehicletypeid"]) or ""),
                      s(names["country"].get(r["countryid"]) or "")]
    return {"source": "NHTSA vPIC standalone database (https://vpic.nhtsa.dot.gov/downloads), US-government open data",
            "built": datetime.date.today().isoformat(), "fields": ["make", "manufacturer", "type", "country"],
            "strings": strings, "wmi": dict(sorted(wmis.items()))}


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    doc = build(read(argv[0]))
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with gzip.GzipFile(OUT, "wb", mtime=0) as f:
        f.write(json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    print(f"{len(doc['wmi'])} WMIs -> {OUT} ({os.path.getsize(OUT) // 1024} KiB)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
