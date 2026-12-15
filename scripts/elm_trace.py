"""Read a Bluetooth OBD adapter's trace (``adapter_trace.txt`` in a capture, or the file
``CANOPENER_ELM_TRACE`` names) for live-vehicle sessions:

    python3 scripts/elm_trace.py timing TRACE           # requests a minute, round trips, NO DATA
    python3 scripts/elm_trace.py pids TRACE [PID ...]    # raw Mode 01 answers per PID, with how often
    python3 scripts/elm_trace.py refresh TRACE           # how often each PID / DID was asked
    python3 scripts/elm_trace.py obdb TRACE SIGNALSET.json [YEAR]   # Mode 22 answers decoded by OBDb

The trace has times of day without dates; a trace that runs past midnight reads oddly. Multi-frame
answers are put back together (the adapter prints each frame on its own line, headers on).
Standard library only, plus ``canopener.core.obdb`` for ``obdb``.
"""
import collections
import re
import statistics
import sys

LINE = re.compile(r"(\d\d:\d\d:\d\d\.\d+) ([<>]) (.*)$")


def seconds(stamp: str) -> float:
    h, m, s = stamp.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def events(path: str):
    """(time, '>' or '<', text) per line the adapter trace holds."""
    with open(path, errors="replace") as f:
        for line in f:
            m = LINE.match(line.strip())
            if m:
                yield seconds(m.group(1)), m.group(2), m.group(3).strip()


def exchanges(path: str):
    """(time, command, [reply lines], seconds until the next command) per command sent."""
    ev = list(events(path))
    out = []
    for i, (t, d, text) in enumerate(ev):
        if d != ">":
            continue
        j, replies = i + 1, []
        while j < len(ev) and ev[j][1] == "<":
            replies.append(ev[j][2])
            j += 1
        out.append((t, text, replies, (ev[j][0] if j < len(ev) else t) - t))
    return out


def answers(path: str):
    """(time, answer CAN ID, message bytes) per answer, multi-frame ones reassembled (11-bit headers)."""
    pending: dict[str, list] = {}
    for t, d, text in events(path):
        m = re.match(r"([0-9A-F]{3})([0-9A-F]+)$", text.replace(" ", ""))
        if d != "<" or not m or len(m.group(2)) % 2:
            continue
        rid, data = m.group(1), bytes.fromhex(m.group(2))
        kind = data[0] >> 4
        if kind == 0:
            yield t, int(rid, 16), data[1:1 + (data[0] & 0x0F)]
        elif kind == 1 and len(data) >= 2:
            pending[rid] = [((data[0] & 0x0F) << 8) | data[1], bytearray(data[2:]), t]
        elif kind == 2 and rid in pending:
            p = pending[rid]
            p[1] += data[1:]
            if len(p[1]) >= p[0]:
                yield p[2], int(rid, 16), bytes(p[1][:p[0]])
                del pending[rid]


def cmd_timing(path: str):
    ex = exchanges(path)
    if not ex:
        print("no commands in the trace")
        return
    t0 = ex[0][0]
    per = collections.defaultdict(list)
    for t, cmd, replies, dt in ex:
        per[int((t - t0) // 60)].append((cmd, replies, dt))
    print("minute  commands  AT  NO DATA  median ms  slowest ms")
    for k in sorted(per):
        rows = per[k]
        req = [dt for cmd, _r, dt in rows if not cmd.startswith("AT")]
        print(f"{k:6}  {len(rows):8}  {sum(c.startswith('AT') for c, _r, _d in rows):3}  "
              f"{sum(any('NO DATA' in r for r in rs) for _c, rs, _d in rows):7}  "
              f"{statistics.median(req) * 1000 if req else 0:9.0f}  {max(req, default=0) * 1000:10.0f}")


def cmd_pids(path: str, wanted: list[int]):
    series = collections.defaultdict(list)
    for t, rid, msg in answers(path):
        if len(msg) >= 2 and msg[0] == 0x41 and (not wanted or msg[1] in wanted):
            series[(rid, msg[1])].append((t, msg[2:]))
    for (rid, pid), v in sorted(series.items()):
        distinct = collections.Counter(d.hex(" ") for _t, d in v)
        span = v[-1][0] - v[0][0]
        every = f", every {span / (len(v) - 1):.1f} s" if len(v) > 1 else ""
        print(f"{rid:03X} PID {pid:02X}: {len(v)} answers{every}, {len(distinct)} distinct")
        for raw, n in distinct.most_common(5):
            print(f"    {n:4} x  {raw}")


def cmd_refresh(path: str):
    asked = collections.defaultdict(list)
    for t, cmd, _r, _dt in exchanges(path):
        if re.fullmatch(r"01[0-9A-F]{2}[0-9A-F]?", cmd):
            asked["01 " + cmd[2:4]].append(t)
        elif re.fullmatch(r"22[0-9A-F]{4}", cmd):
            asked["22 " + cmd[2:]].append(t)
    rows = sorted(((v[-1] - v[0]) / (len(v) - 1), k, len(v)) for k, v in asked.items() if len(v) > 2)
    for every, k, n in rows:
        print(f"{k}: asked {n} times, every {every:.1f} s")


def cmd_obdb(path: str, signalset: str, year: int | None):
    from canopener.core import obdb
    s = obdb.load(signalset, year)
    by = {(c.target.response_id, c.echo.hex().upper()): c for c in s.pick_commands(year, True)}
    last = {}
    for t, rid, msg in answers(path):
        for (r, echo), c in by.items():
            if r == rid and msg.hex().upper().startswith(echo):
                for sig, value in c.values(msg):
                    last[(rid, sig.name)] = (t, value, sig.unit)
    for (rid, name), (_t, value, unit) in sorted(last.items()):
        print(f"{rid:03X} {name}: {value} {unit}".rstrip())


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[0] not in ("timing", "pids", "refresh", "obdb"):
        print(__doc__)
        return 2
    what, path = argv[0], argv[1]
    if what == "timing":
        cmd_timing(path)
    elif what == "pids":
        cmd_pids(path, [int(x, 16) for x in argv[2:]])
    elif what == "refresh":
        cmd_refresh(path)
    else:
        cmd_obdb(path, argv[2], int(argv[3]) if len(argv) > 3 else None)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
