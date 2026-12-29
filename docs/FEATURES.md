# Features

What CANopener does and why it's built the way it is. How to use each part is in
[USAGE.md](USAGE.md); installing is in [INSTALL.md](INSTALL.md).

* [Plug in, and it works the machine out](#plug-in-and-it-works-the-machine-out)
* [It tells you when your probes land](#it-tells-you-when-your-probes-land)
* [From a code straight to its sensor](#from-a-code-straight-to-its-sensor)
* [Data logs built for the fault that only happens sometimes](#data-logs-built-for-the-fault-that-only-happens-sometimes)
* [Naming what CANopener doesn't know](#naming-what-canopener-doesnt-know)
* [It opens in about a second](#it-opens-in-about-a-second)
* [Your team's plugin, on the computers you choose](#your-teams-plugin-on-the-computers-you-choose)
* [The whole car, not just the engine](#the-whole-car-not-just-the-engine)
* [What it reads](#what-it-reads)
* [Where it's heading: the handheld](#where-its-heading-the-handheld)

## Plug in, and it works the machine out

Press **Auto** and CANopener finds the bus speed by listening, works out what the machine speaks
(J1939, CANopen, OBD-II), then asks the modules themselves what they are. A CANopen truck's nodes
say who they are and what they send, byte by byte (their PDO maps), so their values come up in
**Live Data** with names and units, with no profile written for that truck first. A J1939 machine's
modules give their address claim, component ID and software ID; engines are named by maker. A
controller CANopener knows from its maker's published manual (Curtis, Zapi so far) gets its plain
name and its codes in words.

**It finds values by comparing.** A controller it knows gives its temperatures, voltage or speed when asked.
Auto looks for the same numbers in what the controllers send all the time, and names the ones that agree at
the same place in every one of them, with the chance that it's a coincidence. They keep a **?** until another
day finds them again.

Nothing is hidden: every step shows as it happens and stays there, **Details** lists what each
module said, and the report is saved. What nothing names is shown as a best guess, marked **?**.
Auto only reads. How: [Connecting](USAGE.md#connecting), and on the handheld
[Connecting](DEVICE.md#connecting).

![Desktop: Auto on a CANopen truck, every node identified in the Connection panel's Auto box, and Live Data laid out from the nodes' own PDO maps](images/auto-canopen.png)

<img src="images/device-auto.png" alt="The handheld after Auto on a CANopen truck: 3/3 nodes identified, 15 values mapped, with Details and Again" width="640">

## It tells you when your probes land

<img src="images/signal-finder.png" width="300" align="right" alt="The Connection panel: the signal finder locked on at 250k, with its attempts listed">

Back-probing connectors is iffy at best, and CAN needs a solid connection. That usually means
jiggling a probe, walking back to the laptop, squinting at the screen, realizing it wasn't at the
right angle, and walking back again.

Here you press **Find signal** in the **🔌 Connection** panel (or **F4**) and go do the probing.
It listens the whole time, without sending a thing, and **chimes** as soon as it hears steady
traffic, usually within 5 seconds of a good probe position. Then it locks in the bitrate and
connects.

Once connected, a falling tone tells you the traffic dropped out (a probe slipped) and a rising
one that it's back, so you can keep your head in the machine. Turn the laptop volume up, or wire a
buzzer to a Pi.

<br clear="right">

## From a code straight to its sensor

**My favorite!** When a code points at a specific sensor, ***there's a button that pulls that
sensor up in Live Data***, already ticked and charting, along with the values that help you judge
it. No hunting through a list of fifty values for the right ones.

* **J1939:** an oil pressure code brings up oil pressure, oil temperature and level, coolant
  temperature and engine speed; a DPF soot code the DPF pressure, temperatures and regeneration
  state; a voltage fault the battery and keyswitch voltages too. Values the machine doesn't
  broadcast are listed, so you know they weren't missed.
* **CANopen:** a temperature error shows the temperatures that controller sends, a voltage error
  its voltages, a current error its currents. That's worked out from the kind of error, so it's
  marked as a best guess; a known controller's entry, or your profile, can name exactly which.
* **Cars:** the code's sensors (P0171: the fuel trims and air flow), and if the car stored a freeze
  frame for that code, **Show freeze frame** takes you to the snapshot from the moment it was set.

![Trouble Codes on a car: codes from the engine and transmission, the check-engine light, and the Show in Live Data button for the selected code](images/obd-trouble-codes.png)
*Pick a code (here P0171, system too lean)...*

![Live Data after Show in Live Data: the fuel trims and air flow for that code, ticked and charting](images/code-to-live-data.png)
*...press **Show in Live Data**, and its sensors are already ticked and charting.*

## Why won't it regenerate?

Press the regen switch, nothing happens, and the dash doesn't say why. **Diagnostics → DPF and
regeneration** (handheld: **Codes > More... > DPF and regeneration**) shows what the engine says
about its diesel particulate filter, in words, kept up to date: the soot and ash load, how badly
it needs cleaning, whether it's regenerating, and, the useful part, **why it won't**. *"Inhibited
because the engine isn't warmed up and the accelerator isn't at idle."* Every engine refuses a
regeneration while one of those is set, even from its maker's service tool, so this tells you what
to change before you blame the switch. Reading it sends nothing.

**Start regen...** asks for one the standard J1939 way (the regeneration switch message, CM1), as a
dash switch would, after a warning about the heat (default No). Then it watches and tells you what
happened: it started, it's inhibited and why, or the engine didn't take it. Not every engine takes
a forced regeneration from a scan tool: some only listen to their own dash or controller (and
CANopener says when another module already sends that message), some only to their maker's
service tool. **Stop regen...** sends the inhibit switch. Everything sent and the engine's answer
stays in a history on screen, and in the log if one is recording. Command line:
`canopener-cli dpf`, `--regen`, `--stop`.

![DPF and regeneration on the desktop: soot and ash load, how badly it needs cleaning, and that it's inhibited because the accelerator isn't at idle and the engine isn't warmed up](images/dpf.png)

<img src="images/device-dpf.png" alt="The same page on the handheld, with Start regen and Stop regen on the soft keys" width="640">

## Data logs built for the fault that only happens sometimes

Customer states: *"It runs about ten minutes, shuts down, then you have to wait 30 seconds and
cycle the key twice before it'll start again."* A data log means that when you finally reproduce
that fault after an hour of driving in circles, you have the data you need, and can pick it apart
afterwards. The Log tool is built around exactly that job.

Before you start, list the moments you expect:

1. Key on, start: **slap the spacebar** (timestamp 1)
2. Drive it around
3. It shuts down: **spacebar** (timestamp 2)
4. Wait 30 seconds, key on: **spacebar** (timestamp 3), and so on

Each press tags the next moment on your list, and you can name them, so when more than one thing
happens you can tell them apart. Unplanned moments get a press too.

The log records **everything on the bus for the whole run**. Afterwards, tick just the readings
you care about and they're charted with **your timestamps drawn as lines on the graph**, so you
can see exactly what oil pressure, voltage or engine speed were doing at the moment it quit. The
saved capture also has a plain-text timeline of codes coming and going against those same
timestamps, ready to send to someone, and how long the machine spent idling, cruising, speeding
up or slowing down (or idling and working, or with its motors stopped or turning), with every
reading's range in each: a coolant temperature that's fine at cruise but climbs at idle stands out
without a chart.

![Recording a job: three tagged timestamps drawn as lines on the live chart, with the Log panel listing them](images/log-timestamps.png)
*Three timestamps tagged with the spacebar, drawn on the chart of the readings you ticked.*

Did you *actually* have to drive the machine around for an hour first? Logs record for as long as
you have disk space, and when you save, it offers to trim the log to just the stretch around your
timestamps. Captures survive a crash, and one button copies them to a USB stick.

How to use it: [Recording a job](USAGE.md#recording-a-job-the-log-tool).

### From the machine to someone who can read it, in two presses

A log is only half the job when the data doesn't make sense and the person who can make sense of
it isn't standing next to the machine. So each capture says what it is: the make, model and serial
(filled in from what the machine reports about itself), the concern, and a line on **what to look
at**. A `README.md` in the folder spells all of that out, along with how it was connected and every
message nothing decoded, the usual place "the data doesn't parse" starts.

Then **Upload** sends it to your own server (one small program in a container; it can sit behind a
Cloudflare tunnel on a home server). It goes in pieces, so a bad signal only costs the piece in
flight, and it waits for a connection if there isn't one. Back at a desk, you, a colleague or an
AI assistant with a read-only key can find it by machine or serial and start from its README:
*"I just uploaded a log from the LiftMaster, serial AB123: the data doesn't parse, take a look."*

How to use it: [Machine details and uploading captures](USAGE.md#machine-details-and-uploading-captures).

## Which module went quiet

A lot of controllers only say **"communication error"**. When a CAN control handle goes dark, two
or three other modules complain, and none of them says it was the handle. CANopener knows which
modules the machine should have (from its profile, or a list you save on a truck that works) and
***names the one that isn't talking***: never heard since you connected, or heard and then gone
quiet. Messages the master keeps sending *to* a dead module don't fool it; only what the module
sends itself counts. If one drops out while you're wiggling a connector, it says so at once, and
says so again when it's back.

How: [Which module is missing](USAGE.md#which-module-is-missing).

## Naming what CANopener doesn't know

Most forklift and equipment traffic is the maker's own, and nobody publishes what it means. So
you can work it out and keep it:

* **Name a module** ("Traction controller"), and the name shows everywhere that module does.
* **Find the data that moves:** hold the pedal one way and mark it, the other way and mark it
  again. The bytes that changed are listed, likeliest first.
* **Label it:** set the scale, offset and unit while you work the control and watch the live
  number. Save, and it's in Live Data straight away.

Your labels go in a machine profile of your own, which you can export to a USB stick and share.
CANopener recognises the machine next time and offers its profile.

How to use it: [Naming things](USAGE.md#naming-things-canopener-doesnt-know).

On the handheld you don't need a laptop for any of it. The **Profile builder** (on the desktop too) walks you through
the machine one control at a time and asks for each twice: only what moved when you did, and went back
when you let go, both times, is offered. **Explore the bus** shows every value at
once, moving ones on top: work a control, see what lights up, name it from a list. Both leave out
what changes by itself, say what's already named, and save on top of the profile you were using,
so nothing it knew is lost. Any value on Live can also be given a name of your own, typed on the
on-screen keyboard. The builder knows stand-up reach and counterbalance trucks, makes one
signal of a control's two directions, and expects the "release the control" interlock warnings a
machine raises when its controls are worked with nobody aboard: it names them and waits them out.
And it checks what every other profile on the unit knows against the bus, so a sister machine's
profile fills in what it can before you start. How: [Working out a machine from what its bus does](USAGE.md#working-out-a-machine-from-what-its-bus-does).

## It opens in about a second

Unlike *some other* diagnostic programs. On my laptop it's open in about a second, so it's
quicker to check something than to talk yourself out of checking it.

## Your team's plugin, on the computers you choose

A team's own profiles and tools often can't be published. **Team access** hands them out from your
own server instead, no GitHub account needed: every install has a serial, you send a colleague an
invite link (or approve the serial they read out), and the plugin installs itself on that
computer. You see who has which version and when each last checked in. Updates arrive at startup,
asking first, and withdrawing a computer's access removes the plugin from it the next time it
starts online. How: [Team access](USAGE.md#team-access); the server side is in its
[README](../deploy/upload-server/README.md#team-access).

## The whole car, not just the engine

A generic code reader only talks to the engine and transmission. **Scan vehicle** asks the whole
car: ABS, airbags, steering, body and anything else that answers. ***Each module says what it is***
(its own name, part and software numbers), and its codes come up in words, with ***what the code
means, its usual causes (most likely first) and what you may notice***, the way a good consumer
scan tool's code help reads. **Read snapshot** shows what was happening when a code was set, and
each module's codes can be cleared on their own, after asking.

It reads the VIN and names the make, year and country with no internet, then tries the addresses
where that make's modules were seen first. **Full scan** asks every diagnostic address, for modules
no list knows about: a few seconds on a CAN adapter. Cars from about 2027 that speak OBD on UDS are
found too.

As everywhere in CANopener, nothing is a black box: every address it asked and every answer is on
the page and in the saved report, and a module name that's a guess (from where it sits, or from
what its codes are about) is marked as one, with the reason. Install a model's
[OBDb](https://github.com/OBDb) file and **Live Data** adds the maker's own values (tyre
pressures, transmission temperature ...). And if you own a dealer-level scan tool, record a
session with it: the capture report decodes what the tool asked each module and what came back.

![Vehicle Scan on the desktop: the modules found on a simulated car, the ABS module selected with its wheel speed sensor code, what it means, its likely causes and the snapshot from when it was set](images/vehicle-scan.png)

<img src="images/device-car-scan.png" alt="The handheld's Car tile: the modules found, each with how many codes it holds" width="400">

*The same scan on the desktop and on the handheld's **Car** tile.*

How: [The vehicle scan](USAGE.md#the-vehicle-scan).

Before an inspection, **Ready for an emissions test?** gives one answer for the whole vehicle, with
what isn't finished, and **Test Results** shows each self-test's last value against its limits.

<img src="images/device-car-readiness.png" alt="Ready for an emissions test? on the handheld: not ready, the check-engine light is on and the evaporative system test isn't finished" width="640">

![Test Results on the desktop: each self-test's last value and its limits, the failed catalyst test in red](images/test-results.png)

## What it reads

**Equipment and trucks (J1939):** active, stored and pending / emissions codes with descriptions,
occurrence counts and warning lamps; ~35 live engine and chassis values with min / max and charts;
every module on the bus and what it sends; component and software IDs, VIN, engine hours, fuel
used; a text report of the scan; which modules the machine should have that aren't talking. Clears
active or stored codes (after asking).

**Battery trucks and controllers (CANopen):** every node and its state (operational,
pre-operational, stopped), heartbeats and restarts; errors as they happen and each controller's
stored error history; the controller's name, versions, product and serial number; which controllers aren't
talking (a dead tiller head, say). Clears the error history the way the controller's maker
documents it where CANopener knows the controller (a Curtis AC F4-A's own clear command), else the
standard way, and says which worked; starts / stops / resets nodes (after asking).

**Cars and light trucks (OBD-II):** codes from every module (stored, pending, permanent) and the
check-engine light; every live value the car offers, diesel ones too (DPF regeneration status
and trigger, rail pressure, turbo vanes, NOx); freeze frame; inspection readiness with a
READY / NOT READY verdict; on-board tests such as the EVAP leak test; each monitor's last test
result against its limits; VIN (decoded to make, year and country) and calibration IDs. Clears
codes (after asking).

**Every other module (UDS and KWP2000):** ABS, airbags, steering, body ...: finds them, names
them, reads their codes with descriptions, causes and symptoms, and the snapshot stored with each,
and can clear them or reset the module (after asking) ([above](#the-whole-car-not-just-the-engine)).

**Or with a Bluetooth OBD dongle:** a cheap ELM327-style adapter (vLinker, OBDLink ...) in the
car's OBD port does the OBD-II and UDS reads with no wires to the laptop or the handheld, on
newer CAN cars and on 1996-2007 ones that predate CAN, and listens to J1939 trucks too. It logs the
battery voltage alongside. Slower than a wired adapter, so live data updates a few times a second,
and it can miss frames on a busy bus, but it lives in the glovebox and is there when the CAN
adapter isn't ([how](USAGE.md#bluetooth-obd-adapters)).

**Any CAN bus:** a bus monitor with every raw frame, or one row per ID with the changing bytes
highlighted, for figuring out proprietary data.

![Bus Monitor on the desktop: one row per ID with its name, sender, count and period, the changing bytes highlighted](images/bus-monitor.png)

**Serial console ports:** controllers that talk to their service console over a serial line
(RS-232, logic level or current loop) can be recorded too, both directions on the same clock as the
CAN bus, and CANopener works out what it can: the message shapes, the checksum, which message
answers which, and any menu text ([how](USAGE.md#serial-lines)).

All of it also works from the [command line](USAGE.md#command-line), over SSH if you like.

**Colour themes:** Element Zero (amber on black), Graphite and Daylight on both the handheld and
the desktop app, so a dark cab or a sunny yard each get a screen that suits them; the handheld
takes your own themes too ([USAGE.md](USAGE.md#colour-themes), [DEVICE.md](DEVICE.md#themes)).

<img src="images/device-live-graphite.png" alt="Live Data on the handheld in the Graphite theme" width="400"> <img src="images/device-live-daylight.png" alt="Live Data on the handheld in the Daylight theme" width="400">

## Where it's heading: the handheld

The same app runs on a Raspberry Pi, and the plan is a rugged handheld that replaces the laptop,
the multimeter and the logic analyzer in one:

* A 4-channel meter, recorded alongside the CAN data on one timeline, and calibrated on the handheld against a known voltage
* Runs from a power-tool battery pack, showing its charge and switching itself off before the pack runs flat
* Small wireless meter modules
* A logic analyzer
* LIN and OBD-I
* Any other way of gathering data you can imagine

Try its screen on a laptop: **Settings → Handheld (Pi) screen** (and **System → Software → Desktop app
instead** to come back). The handheld UI: [DEVICE.md](DEVICE.md). The design:
[DESIGN.md](DESIGN.md).
