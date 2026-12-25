# CANopener

**A free, open-source scan tool for forklifts, equipment, and cars**

**No $1000 cables, no subscriptions, no BS.**

OEMs like to pretend their machines are special, that only *their*
cable with *their* software will do. Cummins didn't invent the wheel, and Kohler doesn't have 11 secret herbs and spices.
Most CANBUSs are different, but not *that* different; it's almost all the same data, live on the bus, just waiting to
be read. CANopener is built to quickly and intuitively connect to nearly any machine's CANBUS and give you the 
data you need to get the job done.

Made by a tech, for techs.

*(But mostly myself, because I was tired of driving out service calls I didn't have the stupid f****ing cable for, just to check codes)*


![Fault Codes after a full scan: warning lamps per module, active and stored codes, and the details of the selected code](docs/images/j1939-fault-codes.png)

## A look around

**On a laptop**

| | |
|---|---|
| ![Desktop: Auto on a CANopen truck, every node identified, its values in Live Data](docs/images/auto-canopen.png) **Auto** works out what's on the bus | ![Vehicle Scan: the modules on a car, the ABS module's codes, what they mean and their likely causes](docs/images/vehicle-scan.png) **The whole car**, not just the engine |
| ![Live Data: the fuel trims and air flow for a lean code, charting](docs/images/code-to-live-data.png) **From a code to its sensors**, already charting | ![Recording a job: tagged timestamps drawn on the live chart](docs/images/log-timestamps.png) **Data logs** with your timestamps on the chart |
| ![DPF and regeneration: soot load, and that it's inhibited because the engine isn't warmed up](docs/images/dpf.png) **Why it won't regenerate**, in words | ![Bus Monitor: one row per ID, the changing bytes highlighted](docs/images/bus-monitor.png) **The raw bus**, changing bytes highlighted |

**On the handheld** ([in progress](#the-handheld-in-progress))

| | | |
|---|---|---|
| ![Handheld home screen: CAN, Car, Meter, Data log, System and more](docs/images/device-home.png) Home | ![Handheld after Auto on a CANopen truck: 3 of 3 nodes identified](docs/images/device-auto.png) Auto on a battery truck | ![Handheld fault codes in plain words](docs/images/device-codes.png) Codes in plain words |
| ![Handheld live data: torque, engine speed and pedal position, big, with traces](docs/images/device-live-grid.png) Live data | ![Handheld car scan: each module and its codes](docs/images/device-car-scan.png) A car, module by module | ![Handheld meter: four probes](docs/images/device-meter.png) 4-channel meter |

*All taken from the app running on its built-in simulators.*

## What it talks to

| Protocol | Machines | What you get |
|---|---|---|
| **J1939** | Forklifts, telehandlers, loaders, generators, on-highway trucks | Active and stored codes with warning lamps, ~35 live engine and chassis values, every module on the bus |
| **CANopen** | Battery trucks: traction, pump and battery controllers (Curtis, ZAPI and others) | Every node and its state, errors as they happen and the stored error history, the controller's name, versions and serial number |
| **OBD-II** | Cars and light trucks | Codes from every module, live data, freeze frame, inspection readiness, clearing codes |

## Why it's different

* **Opens in about a second.** Looking at you, Ins*te...
* **Automatic, not a black box.** It works out what's on the bus by itself, then shows you what
  it found, what it decided and why, and which values are only a guess. Anything it got wrong,
  you can change.
* **It tells you when your probes land.** Press **Find signal**, go back-probe the connector, and
  it chimes as soon as it hears the bus.
* **From a code straight to its sensor.** One button takes a fault code to its sensor in Live
  Data, already ticked and charting.
* **Logs built for the intermittent fault.** Sometimes you need to drive around for half an hour before the fault pops.
  Hit record, drive around. Hit the spacebar to tag "it just shut down", and your tags are drawn on the chart. Easily trim the log to just the interesting part, save, replay,
  export to a USB stick.

More, with screenshots: **[Features](docs/FEATURES.md)**.

## Install

**Linux handles CAN better than Windows, so it's on Linux.**

*Windows sucks, but I'll port it over when it's actually done.*


On a **Linux laptop** (Mint, Ubuntu, Debian), open a terminal and paste:

```bash
sudo apt update && sudo apt install -y git
git clone https://github.com/AidanIsaacson/CANopener.git ~/CANopener
~/CANopener/deploy/linux/install.sh
```

A few minutes later CANopener is in the app menu and on the desktop, with the drivers for USB CAN
adapters. Updating is **Help → Check for updates…**.

Step by step, Raspberry Pi, updating and plugins: **[Install & update](docs/INSTALL.md)**.

**No machine handy?** Tick **Connection → Show simulators**, open **🔌 Connection**, pick
**Simulator** (a telehandler) or **OBD-II simulator (car)**, and press **Connect**.

## Connect to a machine

1. Plug the adapter into the laptop and connect it to CAN-H and CAN-L (the diagnostic port, or
   back-probe any CAN pair). Key on.
2. Open **🔌 Connection** (top left, or **F3**). Pick **SocketCAN adapter** and the bitrate:
   **250k** for most equipment and trucks, **500k** for cars, or **Auto** to find it. Press
   **Connect**.
3. The two lamps at the bottom tell you where you stand. **Adapter**: is it plugged in and
   working? **Bus**: green = traffic, amber = silent (key on? probes on CAN-H / CAN-L?), red =
   errors only (wrong bitrate, or the wires swapped).

Any adapter Linux sees as a CAN interface works: CANable / candleLight, PEAK, Kvaser, 8devices, or
a CAN HAT on a Pi. Developed on a CANable 2.0 Pro.

Reading codes, live data, the Log tool, labeling, the command line: **[Usage](docs/USAGE.md)**.

## Safe by default

Reading sends only standard requests, and **Listen-only** sends nothing at all. Anything that
changes a vehicle (clearing codes, on-board tests, module resets, CANopen start / stop) says what
it changes and waits for a **Yes**. Details: [What it sends](docs/USAGE.md#what-it-sends).

## The handheld (in progress)

The same app is heading for a Raspberry Pi handheld: CAN plus a 4-channel meter, a logic analyzer
and wireless probes, all recorded on one timeline. Try its screen on your laptop with
**Settings → Handheld (Pi) screen**. For builders: [docs/DEVICE.md](docs/DEVICE.md).

## All the docs

[docs/README.md](docs/README.md) lists everything: using it, building the handheld, and working
on the code.

## License

GPL-2.0-or-later (see [LICENSE](LICENSE)): you may use, modify and redistribute CANopener, and
anything you distribute that includes it must be offered under the same license, with source.

Data from other projects, with thanks:

* The car trouble-code book (`canopener/obd/data/obdex*.json.gz`): [obdex](https://github.com/foerbsnavi/obdex)
  (CC0-1.0).
* The VIN maker table (`canopener/obd/data/wmi.json.gz`): NHTSA's
  [vPIC](https://vpic.nhtsa.dot.gov) database (US-government open data).
* The car module addresses in `canopener/vehicles/` marked `"source": "opendbc ..."`:
  [opendbc](https://github.com/commaai/opendbc) (MIT, © comma.ai).
* The Mode 06 unit/scaling table, and a cross-check of the standard PIDs:
  [python-OBD](https://github.com/brendan-w/python-OBD) (GPL-2.0-or-later, © Donour Sizemore,
  Secons Ltd., Peter J. Creath, Brendan Whitfield).

Not included: [OBDb](https://github.com/OBDb) signal sets (CC BY-SA 4.0) for extended live data
are imported by the user from their own download, and credited on screen when used.

Installed alongside, not part of CANopener: [python-can](https://github.com/hardbyte/python-can)
(LGPL-3.0) for adapters beyond SocketCAN, and Pygame for the handheld UI.
