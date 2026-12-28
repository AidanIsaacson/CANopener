# Bluetooth OBD adapters: testing notes and gaps

How the Bluetooth OBD adapter support was built, what has and hasn't been checked against real
hardware, and how to test each piece yourself. **[Gaps to fill](#gaps-to-fill)** is the list to work
through as data comes in; **[Adapters tried](#adapters-tried)** records what each adapter does.

Using it (pairing, connecting, what works): [USAGE.md](USAGE.md#bluetooth-obd-adapters). How the
code fits together: [ARCHITECTURE.md](ARCHITECTURE.md#bluetooth-obd-adapters-elm327).

## Gaps to fill

Everything below was built from the ELM327 data sheet and SAE J1979 as we read them, and tested
against CANopener's own simulated adapter (`sim/elm.py`), **not** against a real adapter or
vehicle yet. When you check one, update its row: what you found, the date, and the adapter /
vehicle. Fix the code (and the simulator, so the tests keep it fixed) when it's wrong.

| # | Gap | How to check / fill it | Status |
|---|---|---|---|
| 1 | **A real adapter's replies** match what the backend expects: headers on show the PCI byte on CAN (`7E8 06 41 00 ...`), multi-frame answers come as raw frames, `ATAR` / `ATCRA` / `ATCP` are accepted | `canopener-cli bluetooth probe` and `canopener-cli obd --elm` on any CAN car. Paste the probe into [Adapters tried](#adapters-tried). | **checked, 2026-12-14** (vLinker MC-IOS, STN firmware, 2019 Ford F-550, CAN 11-bit 500k): headers with the PCI byte, multi-frame answers as raw frames (first + consecutive), `ATCRA` / `ATAR` / `ATCP` / `ATFCSH` accepted. Found there: the response-count digit counts **frames** on this adapter, so long single-PID answers need it set to their frame count (fixed); a receive filter set for one value asked of 0x7DF narrowed later OBD-II requests (fixed) |
| 2 | **Timing** on a real adapter (round trip, values per second) | `canopener-cli obd --elm --bench 10` on the F-550 and a car. Record it in Adapters tried. | **checked**: 2026-11-28 (vLinker MC+, BMW 328i on ISO 9141-2) about 0.3 s per request, so 3 values a second; 2026-12-09 (vLinker MC-IOS, ISO 9141-2 van) 184-199 ms a value with the response-count digit (`010C1`), 249-281 without; 2026-12-14 (vLinker MC-IOS, 2019 F-550 on CAN) about 14 requests a second while streaming, median round trip 40 ms, NO DATA from a silent address after about 0.24 s. `--bench` itself not run yet |
| 3 | **Response pending** (7F xx 78) after clearing codes: does the adapter keep listening (we raise its timeout with `ATSTFF` for clears / tests / resets)? | Clear codes on a car that's OK to clear, with the Log tool recording; check the clear result says *cleared* for each module. | **checked**: 2026-11-13 (vLinker MC+, ISO 9141-2 forklift) and 2026-11-28 (2000 BMW 328i): Mode 04 answered `44` straight away. 2026-12-14 (vLinker MC-IOS, 2019 F-550 on CAN): engine and transmission answered `7F 04 78` (response pending) first, then `44`; the adapter kept listening, codes cleared |
| 4 | **Non-CAN cars** (J1850 PWM / VPW, ISO 9141-2, KWP2000): the reply shapes in `obd/noncan.py` (header + check byte shown with headers on; 3 codes per message; VIN in 5 numbered messages; the sequence byte on Mode 09 PID 00) | A 1996-2007 non-CAN car: `CANOPENER_ELM_TRACE=~/elm-trace.txt canopener-cli obd --elm --all` keeps the adapter's raw text (see [below](#raw-adapter-trace)). Compare VIN, codes and live data with another scan tool, and the raw lines with `obd/noncan.py`'s docstring. | **mostly checked, 2026-11-13 and 2026-11-28** (vLinker MC+, STN1151 v4.3.2): the forklift as before, and a 2000 BMW 328i on ISO 9141-2 (key bytes `08 08`), whose engine answers from **0x12**, not 0x10 (now named by the standard's engine range 0x10-0x17). Header + check byte, Mode 01 (21 PIDs), Mode 03 three codes per message, Mode 04 `44`, Mode 09 numbered messages (`0900` lists 03-06; `0904` two calibration IDs in 8 messages; no VIN, normal for 2000) all as expected. **2026-12-09** (vLinker MC-IOS, ISO 9141-2 van, engine at 0x10, capture `20261209_124901_capture`): live data as expected, all 18 PIDs the support mask lists decode to sensible values, and so do Mode 07 (a pending code) and PID 01; Mode 0A and 09 get `NO DATA`. J1850 and KWP still unchecked |
| 5 | **Mode 06 on non-CAN cars** uses an older layout: `46 TID CID value(2) limit(2)`, one test per message; bit 7 of the component ID says the limit is a minimum; the support answers (`06 00`, `06 20` ...) carry a placeholder byte before the 4-byte mask | Decoded raw (`obd.monitors.decode_legacy`, read by `ElmBackend.legacy_test_results`): the test and component numbers are the maker's, so no names or units. | **done, 2026-11-28**: shape from the BMW 328i (`0600` -> `46 00 FF EC 00 00 01` = tests 01, 02, 03, 05, 06 and more from 20; exactly those answered, 1-8 messages each). Unchecked on J1850 / KWP |
| 6 | **Freeze frame, Mode 08 (EVAP test) on non-CAN cars**: passed through unchanged | A non-CAN car with a stored code. | **freeze frame checked, 2026-11-28** (BMW 328i, stored P0412): `02 00 00` answers `42 00 00` + mask, `02 02 00` the code that stored it, each PID `42 pid 00 value`: the CAN shape with the frame byte, as expected. The same on the ISO 9141-2 van (2026-12-09, P0135 stored): `486B104202000135`, then 10 values that fit the drive (101 km/h, 2,268 rpm, 80 °C). Mode 08 not checked (it changes things) |
| 7 | **J1939 through the adapter** (protocol A): monitoring with `ATMA` keeps up or reports BUFFER FULL; `ATJHF0` / `ATCSM1` accepted; requests sent raw (`ATCAF0`) reach the modules and their answers arrive | A truck or machine with a 16-to-9-pin Deutsch cable: `canopener-cli bluetooth probe --listen 5 --j1939`, then `canopener-cli scan --elm --listen-only` and `canopener-cli scan --elm --full`. Watch `monitor_restarts` (frames lost to BUFFER FULL). | not checked |
| 8 | **J1939 multi-packet answers to us** (RTS/CTS): our CTS goes out between monitoring sessions; may be too slow on a real adapter | A Full Scan through the adapter; compare Component ID / VIN with a wired scan of the same machine. | not checked |
| 9 | **User protocols B / C** (`ATPB`): the backend assumes the data sheet defaults (11-bit, 125k / 50k), whatever ATPB sets | Only matters for plugin bus setups (Ford MS-CAN). Check with the adapter's own `ATDP` after switching. | not needed for Ford: an STN chip reaches that bus with its own commands ([below](#the-connectors-second-can-bus)) |
| 10 | **Battery voltage accuracy** (`ATRV`): adapters are often +/- 0.1-0.2 V | Compare with a meter at the battery, key on and engine running. | not checked |
| 11 | **Python's Bluetooth sockets on the Pi** (`socket.AF_BLUETOOTH`): Pi OS's python3 should have them; the fallback is `/dev/rfcomm0` | `python3 -c "import socket; print(socket.AF_BLUETOOTH)"` in the Pi's venv. | not checked |
| 12 | **Pairing through `bluetoothctl`** on a real Pi 5 and laptop (the PIN prompt, a dual-mode adapter listed twice) | Pair / Manage Adapters → Scan → Pair. | not checked |
| 13 | **The vLinker MC+'s own commands** (Ford MS-CAN switching, the STN commands its manual mentions) | Private plugin: its `docs/ford-ms-can.md`, "Gaps to fill". | **mostly done, 2026-12-28:** the public STN commands do it ([below](#the-connectors-second-can-bus)). `VTI` and `VTVERS` give the vLinker's own version; `VTP1` is refused |
| 14 | **Multi-PID requests** (up to 6 values per request on CAN) would roughly quadruple live data over an adapter, and help wired too | Needs `obd.decode` and the passive decoder to take multi-PID answers. Decide after gap 2's numbers. | not done |
| 15 | **Switching between 11- and 29-bit** for the vehicle scan: the backend moves to the partner protocol (`ATSP` 6<->7, 8<->9) when a module needs the other ID width, and back | A vehicle scan through the adapter on a car with 29-bit modules (GM, or the Duramax's), with `CANOPENER_ELM_TRACE` set: the trace should show the `ATSP` switch and answers on both widths. | not checked |
| 16 | **Flow control for modules that answer on their own ID** (not request + 8, e.g. GM's 0x241 -> 0x641): the backend sets `ATFCSH` / `ATFCSD300000` / `ATFCSM1` so multi-frame answers (module names, code lists) arrive | A vehicle scan on the Duramax; compare each module's name and codes with a wired scan. If the adapter refuses `ATFCSH` (older clones), note which. | not checked |
| 17 | **OBD on UDS (SAE J1979-2)** through the adapter: the automatic search connects when the car doesn't answer `0100` | Needs a 2027-or-later car. | not checked |

## Thin K-line computers: the deep probe

Some engine computers on ISO 9141-2 / KWP2000 (off-road and industrial engines especially) answer
generic OBD-II only as far as they had to. The first real one we met (2026-11-13, an LPG forklift)
answers `0100` with all zeros (no live data), `03` with no codes **while its lamp was on with a
code its own blink-out reported**, nothing to `07` / `0A` / `09`, and accepts `04` (which did put
the lamp out). So "no stored codes" from such a machine doesn't mean there are none. When a car
lists no live values, **Try anyway** on the Live page asks for the common ones regardless and
streams whichever answer (on any protocol, CAN too).

The **deep probe** finds out what else the computer answers, without changing anything
(`can/kline_probe.py`; handheld **Car > Tests > Deep probe** (**Codes > More...** on the CAN tile), or
`canopener-cli bluetooth kline --out probe.txt`):

1. the generic OBD-II reads, asked whether or not they're listed as supported;
2. each K-line wake-up (ISO 9141-2, KWP2000 5-baud, KWP2000 fast) with the standard request;
3. KWP2000 (ISO 14230-3) reads addressed to the module itself, from tester addresses 0xF1 and
   0xFC: tester present (`3E`), identification (`1A 80 / 90 / 91 / 94`), codes by status
   (`18 00 FF 00`, `18 02 FF 00`, `18 02 FF FF`), the older code read (`13`), data blocks
   (`21 01`, `21 00`). If a read is refused, it starts the default diagnostic session (`10 81`)
   and asks once more.

4. where step 3 shows the data-block read exists (it answered, or refused only the block
   number): every block number (`21 00` - `21 FF`) and identification option (`1A 80` - `1A 9F`),
   and whether `12`, `17` and `22` exist.

**First result (2026-11-13, the same forklift, vLinker MC+):** generic OBD-II stays empty however
it's asked (`0120`, `0200`, `0900` answer with zeros; everything else NO DATA). KWP2000 with the
OBD header doesn't wake it (5-baud or fast). **KWP2000 fast init to module 0x10 from tester 0xFC
does** (key bytes `5D 8F`), and not from 0xF1. In that session: `3E` answers, `1A 80` answers
`5A 00 00`, service `21` exists (blocks 00 and 01 refused as numbers, `7F 21 12`), while `10`,
`13`, `18` and the OBD modes are "service not supported". 5-baud init at address 0x10 gets nothing.

**Second result (2026-11-13, 0.3.5):** all 256 data-block numbers are refused the same way
(`7F 21 12`), so service `21` wants something else or has nothing in this session. Services `12`
and `22` exist (`7F 12 12`, `7F 22 12`); `17` does not. Identification: `1A 81` and `1A 82` give
short ASCII strings, `1A 83` four bytes after about 5 s of "response pending" with the key on and
engine off, and a refusal (`7F 1A 94`) with the engine running. Replies don't echo the option byte.

5. where service `22` exists: every two-byte page sampled (`22 xx 00` / `22 xx 01`), then a full
   scan of pages 11-13 only (see the fifth result below for why no others).

**Third result (2026-11-13, 0.3.6):** no common identifier answers in the plain shape either:
all 512 samples and all of pages 11-15 are refused `7F 22 12`. From 0.3.7 the probe first tries
a few numbers with extra bytes after them (`01`, `04`, `04 01`, `01 01`), and the full scans are
optional (handheld: the second menu entry; `--scan`).

**Fourth result (2026-11-13, 0.3.7): the shape is number + `04 01`.** `21 01 04 01` answers
`61 01 00 18 00 00`, and `22 11 01 04 01`, `22 12 01 04 01`, `22 13 01 04 01` answer with one or two
data bytes; an unknown identifier in that shape is refused `7F 22 10`. A bare `04` ending also
works but makes service `21` send its answer 256 times, so the probe no longer tries it.

**Fifth result (2026-11-13): a full scan stopped the engine.** With the engine running, the
sweep in the `04 01` shape listed 6 data blocks (`21 00`-`05`), 95 identifiers on page 11, 71 on
page 12 and 23 on page 13 without trouble. It then swept page 14, which the sample had found:
nearly every number from `22 14 00` on answered (unlike the sparse pages before it), and after
`22 14 43` the module stopped answering altogether; the engine had stopped. It answered again
about 20 s later and the engine restarted normally. We can't tell whether `22 14 44` itself or
the run of page-14 reads did it. Since then: only pages 11-13 are ever swept, other pages that
answer their sample are just reported, and the full scan refuses to run with the engine running
(battery at or above 13.2 V) and warns first. **Don't sweep unknown identifier pages on a machine
that's running or that can't safely lose power.**

**Reading the found values again** (`kline_probe.record_values`; handheld **Car > Tests >
Read the values the last full scan found**): the plan (session, request shape, the blocks and
page 11-13 identifiers that answered) is parsed from the newest saved `kline_probe.txt`, and each
request is asked twice over into `kline_values.csv` (time, pass, request, data bytes). Comparing
runs with the engine off, idling and revving is how the values get identified.

**Using what the probe found:** `can/kwp.py` (`KwpSession`) is the generic piece: it opens a
session addressed to one module and sends requests one at a time. The requests themselves and
what the answers mean are maker-specific and live in a plugin or a profile, not here.

**The health watch (0.3.8).** The probe and the value recorder read the battery voltage every 20
requests and whenever a request gets no reply. If the engine was running at the start (13.2 V or
more) and the voltage has since fallen by a volt to below that, they stop at once and name the
last request. The report gives the voltage at the start, the lowest and at the end.

**Practising without a machine:** the simulator's `thin-kline` vehicle (`canopener-cli bluetooth
kline sim:thin-kline --scan`, or "K-line computer that says almost nothing" in the simulator
list) behaves like the forklift did, down to the page that stops the engine
(`sim/thin_kline.py`; its identifier numbers and values are made up).

It leaves 5.5 s of silence before each new wake-up (a module ignores one until its last session
has timed out), so it takes two to four minutes, then sets the adapter up again from scratch. The
transcript (`kline_probe.txt`) has every command, how long it took, and each reply line as the
adapter printed it, 'BUS INIT' lines included. What a maker's identification, codes or data blocks
mean is not in this repository: that goes in a profile or the plugin, from our own captures.

## The connector's second CAN bus

An OBD connector can carry a second CAN pair on pins 3 and 11. Ford uses it: older cars have the
"MS-CAN" there at 125k, and our 2019 F-550 (2026-12-28) a full 500k bus with the cluster (`720`), ABS
(`760`), gateway (`716`), airbags (`737`) and front controls (`7A5`), none of which answer on pins 6
and 14. Broadcasts there are mostly copies of the first bus's.

An STN chip (vLinker MC+ / MC-IOS, OBDLink MX+) switches with documented commands: `STP 51` is the pair
raw, `STP 53` with ISO 15765 framing, and `STPBR` sets the bitrate (both start at 125k).
`ElmBackend.find_second_bus()` listens at 500k, then 125k, with the adapter silent (`ATCSM1`,
`STCMM 0`), and only a speed it hears whole frames at is used: a request at the wrong speed would
disturb a live bus. `second_ids` lists the modules to ask there; a car scan fills it
(`CarScan._find_second_bus`), and `core.car_memory` keeps it by VIN.

`ElmBackend.listen()` hears the first bus for a moment between questions (`ATCAF0`, `ATMA`): about
2,000 frames a second came through Bluetooth without a loss. `core/car_bus.py` decodes them.

## Adapters tried

Paste `canopener-cli bluetooth probe --protocols` output (or **Test** in Pair / Manage Adapters,
which has a Copy button) and the bench numbers here, one section per adapter.

| Adapter | Firmware (ATI) | Probe date | Notes |
|---|---|---|---|
| (simulated) | ELM327 v2.1 | | `sim/elm.py`: everything answers; not a real reference |
| vLinker MC+ | ELM327 v2.2 (STN1151 v4.3.2) | 2026-11-28 | 2000 BMW 328i, ISO 9141-2: about 0.3 s per request (3 a second). Accepts `ATIB96` (9600 baud on the K-line) and `ATBI` (no wake-up). Also answers Mode 05 (oxygen sensor tests, `05 TID sensor`; `05 00 01` gives the supported mask) |
| vLinker MC-IOS | ELM327 v2.2 (STN1151 v4.3.2; `STDI` says *vLinker MC r2*) | 2026-12-14, 2026-12-28 | 2019 Ford F-550 (6.7 diesel), CAN 11-bit 500k: about 14 requests a second streaming, median 40 ms; the response-count digit counts frames; full scan of every address about 7.5 min (about 3 now that NO DATA ends the wait). ISO 9141-2 van 2026-12-09: 184-199 ms a value. |

## Testing it yourself

**Without an adapter** (the simulated adapter speaks the real text protocol, so this runs the
real backend code):

```bash
canopener-cli obd --elm sim --all                 # a CAN car
canopener-cli obd --elm sim:vpw --all             # an older GM (J1850 VPW); also sim:pwm, sim:iso9141,
                                                  #   sim:kwp, sim:kwp-slow, sim:29
canopener-cli scan --elm sim --full               # a J1939 machine through the adapter
canopener-cli bluetooth probe sim --protocols --listen 2
canopener-cli bluetooth console sim               # type AT commands; 'quit' leaves
canopener-cli uds --elm sim --find                # module finder
```

In the desktop app: **Connection → Show simulators**, **Source: Bluetooth OBD simulator (car)**,
and pick the car type under **Connection → Bluetooth OBD simulator plays** (handheld: **System →
Simulators**). **Vehicle: Truck or equipment (J1939)** makes it a J1939 machine instead.

**With the vLinker**, in this order:

1. Pair: **Connection → Pair / manage Bluetooth OBD adapters…**, or `canopener-cli bluetooth scan`
   then `canopener-cli bluetooth pair ADDRESS --name "vLinker (truck)"`.
2. `canopener-cli bluetooth probe --protocols` with the key on, then paste it into
   [Adapters tried](#adapters-tried).
3. `canopener-cli obd --elm --bench 10` (gap 2), then `canopener-cli obd --elm --all` (gap 1).
4. The desktop app: **Source: Bluetooth OBD**, Connect, check codes, stream live data, record a
   short drive with the Log tool (the battery voltage goes into the capture as a meter channel).
5. A non-CAN car if you can borrow one (gaps 4-6), a truck for J1939 (gaps 7-8).

### Raw adapter trace

Set `CANOPENER_ELM_TRACE` to a file and every command CANopener sends the adapter, and every line it
answers, goes into it with a timestamp (desktop app, handheld or CLI):

```bash
CANOPENER_ELM_TRACE=~/elm-trace.txt canopener-cli obd --elm --all
CANOPENER_ELM_TRACE=~/elm-trace.txt canopener          # the desktop app
```

A capture recorded through an adapter keeps the same trace for its own stretch as
`adapter_trace.txt` in the capture folder, with no setting needed, so a log from a non-CAN vehicle
carries the raw replies the frames in `capture.log` were rebuilt from.

That's the evidence for most of the gaps above: attach the relevant part when you update a row.
J1939 monitoring (`ATMA`) isn't traced line by line (it would be huge); the commands around it are.

### The console

`canopener-cli bluetooth console` only sends adapter commands (AT, ST): requests to the vehicle
go through `obd` / `uds`, which ask before anything that changes it, and it refuses commands that
rewrite the adapter's stored settings or serial speed (`ATPP`, `ATBRD` ...) or transmit frames
(`STPX`).
