# Changelog

What changed in each version, newest first. Versions are git tags (`v0.3.3`): to put a unit back
on an older one, `git checkout v0.3.2` in its checkout.

## 0.6.4 (2026-12-30)

From going back over our recordings of a Yale walkie pallet truck (Zapi COMBIACX):

- **Its fault codes show.** This controller sends no standard error message and keeps its fault log where nothing looked, so
  the app said *No errors reported* on a truck with a flat battery and alarm 66 standing. Now the alarm it has at the
  moment is **Active**, its log is **Stored**, both with Zapi's names, what to check and how they clear, and *No Can
  Msg.* says which module it's missing (*about Node 60*).
- **A module that keeps no list of errors** no longer counts as one that has none.
- **The desktop reads the codes by itself** once Auto has worked the machine out, and opens the first one.
- **A jammed bus is called that.** When something keeps ordering every module to stop, Fault Codes and Auto say so, and
  how to get out of it. It happened on this truck after its codes were cleared with its telematics box plugged in.
- **Clearing CANopen codes warns** when something else on the machine, such as a telematics box, is asking the same
  controller, and says to unplug it first. Our own questions wait for its answers, and its answers are no longer
  taken for ours.
- A plugin can bring its own device files (`device_dirs()`), building on the built-in ones.

**An alarm for a truck's battery voltage**, on the handheld and the desktop:

- The first readings say which battery it is (36 to 40 V: a 36 V truck). When it then drops under about 1.7 V a cell, which is
  **20, 30 or 40 V** for a 24, 36 or 48 V truck, there's a short warble, the value's whole row turns red on Live, and on
  any other page a red notice comes up in the corner. It stays at least six seconds, with the lowest reading.
- **View** opens the voltage readings on Live, **Yeah, ok** just closes it (on the handheld also with the two buttons above it).
  After either it stays away for five minutes, even if the voltage dips again, and makes no more sound on that connection.
- It watches any battery, keyswitch or supply voltage being read at the time: what the truck broadcasts, on any page, and what
  it only gives when asked, while Live is open. Nothing extra is sent.
- **System > Sound > Truck battery low alarm** (desktop: **Settings > Truck battery alarm**) sets the battery by hand or
  turns it off. Machines with an engine are left alone.
- Checked on our recording of a 36 V rider whose battery fell to 27.1 V raising the mast, and of a healthy 24 V stacker
  (23.5 V at its hardest: no alarm).

The handheld's **Meter** shows four probes two by two, so a reading has room; more than fit scroll.

Fixed: values a profile names on a car's bus could stop the desktop's and the handheld's car Live list (since 0.6.3).

## 0.6.3 (2026-12-29)

From an hour's drive in our 2019 Ford F-550, with a vLinker MC+ on the handheld:

- **Modules on the connector's second CAN bus.** Ford puts the cluster, ABS, gateway, airbags and front
  controls on pins 3 and 11 of the OBD connector, where a scan never looked: our truck showed four
  modules and now shows twenty. With an adapter that can switch to those pins (an STN chip: vLinker MC+,
  OBDLink MX+), a car scan listens there first, sending nothing, and asks only once it has heard
  traffic and knows its speed. Codes, identity and the maker's live values then work there as
  anywhere, and the car is remembered, so later connections need no scan.
- **Ford modules named by their part number.** Each says its own (*JC3T-14B531-BA*), and the middle of it
  is what the part is, so a scan names the door, steering column, trailer brake, GPS, audio and other
  modules on any Ford that gives one, whatever the address, and lists the number.
- **What the car says by itself.** The modules tell each other far more than OBD-II asks for. On a
  2017-2019 Ford Super Duty, Live has a new heading, **Heard on the bus**: 41 values (engine and road
  speed, gear, four wheel speeds, oil, coolant and transmission temperatures, boost, battery, DEF,
  odometer, whether the DPF is regenerating, and the gear lever, parking brake, lights, turn signals,
  doors, seat belt and wipers as you work them), heard in a quarter-second pause between questions.
  Nothing is sent for them. Each was checked against the truck's own answers; the ones nothing could
  confirm are marked *?*. **Scan > More > What this car broadcasts by itself** leaves them out.
- **More diesel PIDs decoded:** EGR temperatures on the wide range (6B, blank before on this truck),
  boost and turbo vane control as open or closed loop (70, 71), DEF concentration and temperature (9B)
  and how much was used this drive (A5), the PM sensor's state (8F) and the SCR counters (88).
  **DPF regeneration** (8B) is confirmed: we watched one start.
- **40 of Ford's own values confirmed** for the 2019 F-350 / F-550, so they show without *?*, and
  three that read a constant wrong number corrected (EGR and exhaust temperatures, regeneration).
- **A dash cam or tracker on the same bus.** Its answers could take the place of ours now and then
  (about 1 in 100 on our truck); the app notices and asks again.
- **Reconnecting to a Bluetooth adapter** straight after disconnecting no longer fails with
  *Connection reset by peer*: it waits a moment and tries once more.
- **A home screen with CAN and Car big.** On the handheld, **System > Display > Home screen** can give
  the **CAN** and **Car** tiles most of the screen, with **Meter**, **Data log**, **Other** and
  **Settings** in a row under them; every other tile moves into **Other**. The big tiles say what's
  going on: the worst code, lamps, modules, the values ticked on Live (or engine speed, coolant and
  voltage), the battery and VIN on a car, and the adapter and last car when nothing is connected.
  Equal tiles stay the default. Either way the version is now in the status strip (*CANopener
  0.6.3*) instead of on a line of its own, so the tiles are taller.

From a Hyster-Yale electric rider (2026-12-29), a truck that sends no heartbeats:

- **"No codes" is only said when a module said so.** When none was asked, or none answered, the Codes page, the
  Connect and home tiles, the desktop and the report now say **Codes not known**, and why. Before, they showed a
  green tick on a truck with 19 stored codes.
- **A fault code is never lost.** An emergency message from a module nothing had confirmed yet waited in line with its
  other traffic and was pushed out. It's now kept apart, and a log's summary lists CANopen codes too: ours said
  *none* with the same code in it eight times.
- **Auto asks a truck without heartbeats by itself.** Modules reading each other's objects show it's CANopen as well as
  a heartbeat does, so there's no **Ask anyway** to press. A lost answer is asked for once more, *identified* counts only
  modules it can name, and the codes are read again once Auto has found the modules.
- **Values found by comparing.** Auto looks for what a controller answers (temperatures, voltage ...) in what the
  controllers send all the time, and names what agrees in all of them, with the chance of a coincidence. Each
  keeps its **?** until it's found again on another day. A layout known from another truck that contradicts the
  controller's own answer isn't used.
- **Went quiet, or just resting?** A motor controller that stops sending while the main contactor is open is *resting*, not
  a warning, and a module that only speaks when asked no longer *goes quiet*.
- **Hyster's own code numbers.** The supervisor's codes show as the truck shows them (*Hyster 9004*, not *EMCY 232C*). More
  Zapi controllers are recognised (ones that spell their maker *Zapi*, and the ACE2's *AE2M* and *AEP2*).
- **Profile: Auto.** The first choice in the profile list, and the default: the protocol and the profile are picked for each
  machine. One of your own that was made for this machine is found and used; one made for another machine doesn't stay
  in use, with its names on the wrong values. Picking a profile pins it, for every machine, until you pick Auto again.
- **One profile per machine.** Auto saved a new one, named by the minute, every time it ran. Now a machine has one, which
  each run brings up to date. The profile list shows the one in use, the ones that fit this bus, your own and the
  built-in ones; what Auto made is behind one line, with **Tidy up** to put the older copies away (into the profile
  folder's *older*: nothing is deleted).
- **Rename, reorder, hide and delete profiles on the handheld:** **Edit this list** at the end of the profile list. A
  deleted profile's file is kept in the profile folder's *older*. One that others are built on, or that came with the
  app, can't be deleted. A name you give one of Auto's profiles stays when Auto runs again.
- **A way out of "couldn't connect".** **Start over** and **Back** lead to the first screen, and it isn't still there when you
  come back. On the CAN tile the question for a car (OBD-II) comes last, and the Car tile no longer leaves CAN on
  the OBD-II profile.
- **A log started before connecting** takes the bus in once you connect. It used to stay empty, with *REC* on the screen.
- **Codes** counts active and stored apart, and marks a code from a module that doesn't answer any more as read
  earlier. Values from the simulator's profiles are no longer suggested for a real machine.

The **Profile builder**:

- **Asks for each control twice.** Only what moved when you did and went back when you let go, both times, is
  offered, the likeliest ticked. One hold told little: on our parked truck about 27 bits change in any few
  seconds with nobody near it, next to none of them twice on cue.
- **Switches with several positions** (gear lever, turn signal, wipers) are asked for one position at a time and saved with
  the positions' names.
- **Cars and trucks** have a script of their own, it listens through a Bluetooth OBD adapter, and what you keep shows on
  Live. On a car it no longer skips IDs that mean something else on CANopen.
- **One pedal for both ways (Monotrol)** is asked about, and its two halves are taken as the direction switches, then,
  seated, as one travel request that goes both ways.
- **A pedal or lever has to be a number.** When only on / off signals follow one, nothing is ticked and it says why. Values
  Auto only has an object number for (*5005:01*) are offered, no longer passed over as already named.
- **Numbers that don't fill their bytes** (13 bits of engine speed, 7 bits beside a flag) are found, shown and saved as one
  value. A profile signal can be a bit field with the high byte first (`"order": "big"` with `"bit"` / `"bits"`).

On the **desktop app**, the same:

- **Auto** beside the **Profile** box picks the profile for each machine, one of your own first; choosing from the list
  unticks it. What Auto made is at the end of the list, one per machine.
- **Profiles > Manage profiles** renames, deletes and tidies up as well as ordering and hiding.
- **Profiles > Profile builder (guided)** is the handheld's walk-through in a window: the same questions, each control
  asked for twice, a log recorded meanwhile, and the same choices for saving. Tried on simulated traffic only so far.
- **Fault Codes** says **codes not known** when no module answered, and marks codes read earlier from a module that
  doesn't answer now.

## 0.6.2 (2026-12-27)

- **Clearing a controller's error history its maker's way.** Where the device library knows how a
  controller clears its history (the Curtis AC F4-A: its *Fault_History_Clear_Command*, object
  20F0 sub 1, set from 0 to 1, as its manual describes), **Clear...** on the handheld, **Clear
  CANopen error history...** on the desktop and `canopener-cli canopen --clear-errors` use that
  first, check the history really emptied, and only then fall back to the standard CANopen clear
  (0 to object 1003 sub 0), which some controllers refuse or ignore. The confirmation says which
  it will send, and the answer says which worked (*cleared (Fault_History_Clear_Command, object
  20F0 sub 1)*, or what was refused). Device files take it as `"clear_by"`. Not tried on a real
  F4-A yet.
- **A profile can warn about a value.** A signal can carry a `"note"` ("reads double on the older
  boom sensor") and a `"verified"` (what it was checked against, and when). The note shows under the
  value in the handheld's Live list, beside its name on the desktop (with both in the tooltip), and
  in a capture's summary and the scan report, so a scaling worked out on one machine isn't taken on
  trust on the next. Suggested signals borrowed from another profile keep them. A whole profile can
  name the software it was checked on (`"checked_on"`): Auto says when the machine's controllers
  report other software, and the handheld's Auto card turns amber with *profile checked on other
  software*.
- **What the machine was doing, in a log's summary.** A saved data log with an engine speed now says
  how long it spent with the engine off, idling, speeding up, cruising and slowing down (from the
  engine and road speed; equipment with no road speed: idling or working, against its own idle
  speed; a battery truck with motor speeds: motors stopped or turning), and a new `states.csv` gives
  every reading's lowest, average and highest in each. Checked
  against our 2019 F-550's recordings: 4 min of warm-up idle at about 605 rpm, the drive's 17 s of
  speeding up at 75 % load on average. Time when nothing said how fast it was going is given as
  *Not known*, not guessed.
- **Messages to read again.** A message at the bottom of the handheld's screen clears in a few
  seconds; **System > Messages** (or a tap on the message) now lists everything it said lately, with
  each job it ran (*Clearing the error history... done (2.1 s)*) and the start of each result
  (what each module answered to a clear, readiness, test results, what a scan did), newest first. On the desktop, **Messages** on the status bar does the same for its status
  messages, and says when each scan or task finished and how long it took.
- **Name a value on the handheld.** On Live, put the cursor on a value, press **Group** and pick
  **Name '...'**: type the name on the on-screen keyboard and it's saved in the profile in use (a
  built-in one gets a profile of your own on top), so Live, logs and reports use it at once. Made
  for the values Auto finds but nothing names yet (*2001:01 (no name yet)*).
- **Type a log's details on the handheld.** **Data log > Machine** now takes the job name, the
  customer's concern, a question for whoever reads the log and each machine detail (make, model,
  unit number ...) on the on-screen keyboard, as well as picking from the bus or a recent machine;
  Select on a timestamp, when not recording, renames it. **System > Storage** takes the upload
  server's address and token the same way (the token shown as dots, kept on the unit only).
- **"Incomplete vehicle" explained.** A chassis cab's VIN (our F-550) decodes as NHTSA's
  *Incomplete vehicle*; the VIN notes now say what that means and that the body builder's label
  names the final vehicle.
- **A value's unit and scale, and a module's name, on the handheld.** Live > **Group** now also
  offers **Unit and scale of '...'**: type the unit, then the scale (*0.125*, */8*, *1/8 -40* for an
  offset), with what the value would read shown as you type, and it's saved in the profile like a
  name. **Name module '...'** names the controller a value comes from (or the one under a heading,
  grouped by controller), so every screen, log and report calls it that. Values a CANopen machine
  only gives when asked can now be named and scaled too, and on **Bus > CAN IDs**, **Select** on an
  ID names bytes nothing decodes yet (the byte it starts at, how long, each with what it reads now),
  or one bit of a byte as a switch (Off / On).
- **A CANopen node's state on the handheld.** **Bus > Modules** now says each node's state, heartbeat,
  restarts and active errors, and marks one that isn't operational (it sends no process data, so
  the machine may not run) or that restarted while listening (a power dip, a watchdog or a reset).
  Auto says so too, as a warning step, and its card on the handheld turns amber (*1 node to look
  at*); the desktop's **Network** tab tints the node's row, with the reason in its tooltip, and its
  Auto panel lists every such caution (and a profile checked on other software) under the summary.
- **A machine's own operating states in a log.** A profile can mark a value with the state it
  means (`"state": "Lifting"`, above an optional `"state_above"`): a log's summary and `states.csv`
  then split the time into *At rest*, *Travelling*, *Lifting*, *Travelling + Lifting* and so on,
  for equipment where what was asked of it says more than a motor speed (on the handheld, Live >
  **Group** > **What '...' means for the machine**; on the desktop, the Label dialog's **Machine
  is ... while above**). Tried on our stacker's
  recording: 62 s at rest, 3.5 s travelling in three goes. Without a profile's states, a battery
  truck's log goes by the job Auto found for each motor controller: *Travelling*, *Pump running*,
  both, or *At rest* (a job Auto only guessed marked *?*), instead of only *Motor turning*.
- **The watched CAN port's values in Live.** With **Watch CAN 2 too** on, the handheld's Live lists
  that bus's values beside the main bus's, every controller named after its port
  (*CAN 2 · 00 Engine #1*), grouped, picked and shown big like any other, and Codes lists the codes
  it sends by itself (*CAN 2 (heard)*): nothing is asked or cleared on the watched port. **Bus >
  Modules** lists the modules heard on it after the main bus's, and a saved log's summary has a
  section for it: what it carried, the codes it sent and its modules.
- **Join the team from the handheld with an invite.** **System > Software > Team access > Invite**
  takes the invite's code (*XXXX-XXXX-XXXX*, used with the unit's upload server) or the whole link
  on the on-screen keyboard: approved at once, no request to wait on.
- **CAN FD frames.** Frames of up to 64 bytes are received, sent and kept in logs (candump's
  `ID##1...`), on Linux CAN and python-can adapters. **Connection settings > CAN FD data rate** on
  the handheld, **CAN FD data** in the desktop's connection panel and `canopener-cli setup --fd
  2000000` bring a port up as CAN FD (off by default: classic CAN). Decoding J1939-22 is still to
  come, and none of it has been tried on the unit's own CAN chip yet.
- **Frames stamped when they arrived.** On a Linux CAN interface each frame now carries the kernel's
  receive time instead of the moment the app got round to reading it, so CAN lines up with other
  recordings to within the driver's own timing.
- **A car's quick scan remembers what a full scan found.** The modules only a full scan's sweep
  found (our F-550's body module at 726, with its codes) are kept for that car, by VIN, and every
  quick scan of it asks them too (*found by an earlier full scan of this car*). Forgetting what the
  car refused keeps them.
- **An O2 sensor check in a car's log.** A saved log with the upstream O2 sensors' voltages and the
  engine warm at idle says how often each crossed 0.45 V (a working sensor in closed loop goes back
  and forth about once a second or more), marks a slow one *?*, and says when one stayed rich or lean
  the whole time. When the sensor was only read every few seconds (as over K-line on our 1999
  Sienna) it says that's too seldom to count, rather than giving a rate.
- **Where our car corrections came from, in Live.** A value from our own additions to an OBDb
  signalset shows its evidence under it on the handheld (*ours: our capture, 2013 Chevrolet
  Silverado HD ...*) and in the desktop's tooltip, so it's told apart from OBDb's own.
- **Calibration IDs.** Auto now lists each J1939 module's DM19 calibration IDs with its other
  IDs, and a profile's `"checked_on"` software can name one (an engine's calibration says more
  than its software ID).
- **The desktop's pop-ups in Messages.** Every message box (an error, a result, a question) goes
  into **Messages** on the status bar as it opens, with its first lines, and the button pressed
  when it asked something (*Clear codes: answered No*).

## 0.6.1 (2026-12-15)

- **Handheld buttons that stay put** (from a walk through every screen): Home's soft keys now open
  the **CAN**, **Car** and **Meter** tiles (and **Data log**) instead of always going to CAN pages,
  even with a car connected. **Start log** is the same button on every CAN, Car and Meter page
  (button 5 with five soft keys), and both Codes pages have **More...** and **Clear...** on the same
  buttons. The connected Connect page's keys no longer repeat its cards: **Details** (the connection,
  before only a tap on the lamps) and **Scan** / **Bus** instead. On/off keys keep their label and
  light up while on (**Grid**, **Picked only**, **Ask**). The Car tile's Codes page drops a **More...**
  that only pointed to its Tests page.
- **Handheld screens with less dead space:** pop-ups are only as tall as what they say; Live's
  units sit beside their values, a value's lowest - highest shows once it has moved, the grid's
  numbers are bigger, and a value of a reading with several (the AECD timers) shows its own name,
  with the reading's under it. Bytes nothing decodes yet are drawn small, marked *raw*, so they
  don't pass for a reading. Five meter channels (or tiles) sit 3 + 2 instead of 4 + 1. **Ready for
  an emissions test?** gives one answer for the whole vehicle first, with what isn't finished in red,
  and **Test results** shows a failed self-test in red.
  The Meter lamp in the status strip goes when every channel is switched off.
- **Handheld readouts that say more:** the Car tile's Codes page says when the scan found codes it
  doesn't list (ABS, airbags ...) and that they're on the Scan page; the Connect page's Codes card
  names the code to look at first; the Car tile reads *5 modules · 2003 Honda*; the Scan page gives
  each module's address both ways (*7E0/7E8*), as Codes and Live name it by its answer. A machine
  whose traffic isn't recognised is called by the profile picked for it, not *11-bit CAN traffic*,
  and Auto says *nodes not asked (no heartbeat)* rather than *1 not found out*. A CANopen value that
  nothing names yet says so (*2001:01 (no name yet)*, and Auto's line *15 values mapped, none
  named*), with its node named once. **About the vehicle** puts *In-use performance* over its
  counters once instead of in front of each.
- **OBD-II PID 71 (variable geometry turbo) decoded** from our 2019 F-550's recordings: the
  commanded vane position (82 % at idle, 41-49 % above 1500 rpm), and the position, marked **?**
  because it never moved there.
- **Diesel trucks, checked on a 2019 Ford F-550 (6.7 diesel) through a Bluetooth adapter:**
  - Live data that needs more than one CAN frame (exhaust temperatures, DPF pressure, the turbo, the
    regeneration status) came through cut off after its first frame on some adapters; it's whole now.
  - **Ready for an emissions test?** and the codes, asked of every module, only heard the
    transmission once a maker's value had been asked of all modules (*ready, light off* while the
    engine had a code and its light on). Fixed.
  - New readings: fuel rail pressure control (PID 6D), the DPF regeneration status, its trigger and
    the average time and distance between regenerations (8B), PTO / transmission / glow plug states
    (65), the not-to-exceed areas (7D, 7E), the emission control devices' run-time counters (81, 82,
    89, 8A, in hours, marked **?**), corrected NOx (A1), wide-range O2 (8C, a best guess marked **?**),
    the ABS switch (A9), particulate control counters (C6) and distance since a reflash (C7). The
    other standard PIDs without a public layout are shown by name with their bytes, marked *raw*.
  - **Tests** on the Car tile's rail: readiness, **Test results** (Mode 06, failures first) and the
    deep probes (greyed out on a CAN car, with the reason). Test results read with an unlisted signed
    scaling are no longer shown as failures they aren't.
  - **About the vehicle** reads each module's calibration IDs, CVNs, name and in-use counters.
  - The quick scan also asks the modules the car's OBDb signalset reads (the F-550's body module, with
    its codes, was only found by a full scan), and after connecting the VIN picks the signalset right
    away, without a scan. A full scan through a Bluetooth adapter takes about 3 minutes instead of 7.5:
    it moves on as soon as the adapter says nothing answered.
  - Live with groups folded asks the open groups' values every round and the folded ones in between
    (an open group's values refreshed about every second instead of every 12 s). The battery voltage
    at the OBD port is read every 15 s unless it's picked, enlarged or the Meter screen is open.
- **A log started before the clock was set** (the handheld has no battery-backed clock, so it starts
  at the last time it knew until the network corrects it) ran *43 hours* with an empty gap. The jump is
  noticed now, and the times recorded before it are moved onto the corrected clock when it's saved.
- `scripts/elm_trace.py` reads a Bluetooth adapter's raw trace: timing, raw answers per PID, how often
  each value was asked, Mode 22 answers decoded by an OBDb signalset (CLAUDE.md: *Checking the app on
  a real vehicle*).
- **Extended live data (OBDb) that keeps up** (checked on a 2013 Chevrolet Silverado HD diesel):
  a signalset covers a model's whole run of years and engines, and that truck refused most of it,
  so one pass took over a minute and the standard values slowed to one every 9 s. Now what a module
  refuses isn't asked again, what never answers is asked once a minute, and a module that answers
  nothing (another year's address) gets one try a minute. Picked values come first, OBDb ones too:
  one picked value now refreshes about every 1.6 s instead of every 15 s or so. The handheld lists
  what isn't asked, and why, under **Scan > More... > Every step the scan took**.
- **Each car is remembered by its VIN**: what it refused isn't asked again the next time it's
  connected, so its live data is quick from the start. **Forget what this car refused** starts over
  (desktop: **Vehicle Scan**; handheld: **Scan > More...**).
- **Desktop Live Data, like the handheld's:** ticked values come first, the maker's own (OBDb) too,
  and with **Hide unticked** the others still come, one at a time, instead of not at all. The
  extended values are asked module by module, so a Bluetooth adapter spends less time switching.
- **The SSH tunnel for remote help notices a dropped connection sooner** (about 45 s instead of 90
  on the unit, 2 minutes on the server), so it can be opened again quickly after a change of network.
- **Our own corrections to OBDb's files**, for the model years we checked on our own cars, in OBDb's
  format so they can be offered upstream (`canopener/obdb_ours/`). First: the 2013 Silverado 2500
  (transmission output shaft speed and its engine-speed reading corrected, actual boost and oil
  temperature left out, eight values confirmed). The scan's steps list each one and its evidence.

- **Diagnostics for a part that isn't found (System > Installed options):** Diagnose (soft key 1)
  runs read-only checks for the focused part (its config.txt lines, the kernel's messages, `/sys` and
  `/dev`, `ip link` / `lsusb` / `i2cdetect`), each with what to look for; Run all checks everything
  fitted. Save keeps the report in `~/canopener/diagnostics/`, Copy to USB copies it. Covers the
  Waveshare HAT and the buttons and battery ADC. Over SSH: `canopener-cli hardware --diagnose`.
- **Wi-Fi settings on the handheld (System > Wi-Fi):** the network it's on and its address (to log in from
  a computer on the same network), the networks in reach, joining one with an on-screen keyboard,
  switching, forgetting, and Wi-Fi on or off. If joining fails, the unit goes back to the network it
  was on. It says so first when a change would cut off remote help or the SSH tunnel.
- **Live data on a car shows every value it offers, always** (handheld). After a code's **Live
  data** button, or with values ticked, only those were asked for and the rest never appeared. Now
  the car is asked once what it offers, and all of it keeps coming: the code's and the ticked
  values first, and most often while **Grid** or **Picked** shows only them. A value that goes with
  the code but that the car doesn't have is named instead of waited for, and a car that lists
  nothing says so.
- **Cars from before CAN (K-line, J1850):** live data about a third faster with one computer on the
  line (a real ISO 9141-2 van: about 190 ms a value, from 250-280). The scan says which line the car
  uses and that ABS, airbags and the like can't be asked there, shows the module's own address, and
  no longer tries CAN addresses that can't answer.
- **Snapshot on the handheld for every OBD-II code:** what the engine was doing when a code was set
  (the freeze frame), from a code's details on **Codes** and in the car scan. It says so when the
  snapshot is from another code, or when there's none yet. Checked on a real K-line van.
- **The handheld's Codes page on a car** says what a code means, its usual causes and what you may
  notice, as the car scan does, and lists a fault once when the module reports it as stored, pending
  and permanent (it counted as two or three codes).
- **A log recorded on a car has its codes:** stored and pending codes, the check-engine light and the
  self-tests are read when a log starts and every 30 seconds, so a code that sets on a drive is on
  the timeline with its time. Before, a handheld log never asked, and its summary said "none" and
  "no ECUs heard". When nothing asked, it now says so. On a car from before CAN, the summary and
  `live_data.csv` name the real module (*engine (0x10)*), not the stand-in `7E8`.
- **The handheld's Live grid is square:** two side by side, 2 x 2, then up to 3 x 3 (it was one row
  of tall tiles first). More than nine scroll, by dragging or with the encoder, instead of getting
  smaller.
- **Big values on the handheld shrink to fit their tile:** an O2 sensor's voltage was cut off to
  "0.1…" with three tiles side by side.
- **A module that doesn't answer the code read** is shown as not read in the car scan. It showed
  as "OK, no codes" before.
- **Ready for an emissions test?** on the handheld (now on the Car tile's **Tests** page): the check-engine
  light and each self-test, finished or not, in plain words.
- **Auto works out which controller is traction and which is hydraulics.** The same AC motor
  controller can do either job, so Auto puts several clues together: what the controller calls itself,
  how its motor turns (two drive motors turn together; a pump turns while the truck stands still),
  Zapi's node numbers, and which controller Zapi's steering listens to. The reason is shown with the
  answer, and a **?** when the clues aren't enough: drive a little, lift a little, and run Auto again.
  Right on all three trucks we have recordings of (a Hyster R30XM3, checked by unplugging each
  controller, a Yale NR045 and a Chinese AC truck).
- **Live data asks CANopen modules for their values, like OBD-II on a car.** Voltages, temperatures and
  motor current mostly aren't broadcast. Auto asks each known controller once what it has; while Live
  data is open, the app keeps asking for all of them, the picked ones first, under a heading per module.
  On the truck it was built on that adds key and capacitor voltage, temperatures, motor speed and current for traction, hydraulics and steering. Reads only, at most 3 % of the bus, slower on a busy bus
  and not at all on a full one, and the machine's own questions go first. **Ask** / **Stop asking**
  (handheld) or **Ask the modules** (desktop) switches it. Zapi ACE and EPS, Curtis F4-A and
  1232E-38E so far. On a Hyster R30XM3 order picker also its lift, lower, brake, gate, lift
  limit, slack chain and horn switches and both controls, marked **?** until a recording shows them change.
- **Auto tells Zapi models apart:** ACE0, ACE2, ACE3, EPS steering, CAN I/O and display, instead of all
  being "2uC / ACE3 family". They say which they are in their hardware version, which some trucks keep
  at sub-index 1: Auto now asks there when sub-index 0 is refused.
- **Auto's result starts with what's on the machine:** a line per module with its job, its name, what's
  wrong with it and the latest alarm in its own log. Values nobody has named yet are grouped apart in Live
  data, and a second processor's copy of the same values is left out. Battery charge and motor
  frequencies are read from Zapi's usual message as guesses (**?**).
- **A new Auto run replaces an old Auto result** instead of keeping it as if you had picked it. Once you
  name values in it, it's yours and is kept.
- **Zapi alarms by Zapi's own number, for each controller** (*Zapi 31 Vmn High*, *Zapi 248 No Can Msg. ·
  3x*): read from the controller's own log, with how often it happened, what it means and what to
  check, from Zapi's manuals in our words. ACE, EPS-AC0 and EPS-ACW controllers each use their own
  list, because numbers above 99 change with the controller; below 100 they mean the same everywhere.
  The same alarm stored over and over is one row.
- **The truck's own log, kept by its display, is shown apart** and after the controllers' alarms, as the
  truck maker's fault number, where it came from and how often (*Fault 60 in the machine maker's own
  list · 35x from 30*). An active fault in those numbers also shows the latest alarm in that
  controller's own log.
- **Auto says when half of a module is missing:** Zapi's CAN I/O, ACE3 and some steering controllers have
  two processors on the bus; if only one answers, it's named as a gap.
- **Auto's report:** a node only heard answering a read is no longer said to have a heartbeat, and
  empty slots in an error history aren't counted as stored errors.
- **Why won't it regenerate?** **Diagnostics → DPF and regeneration** (handheld: **Codes > More...**,
  CLI: `canopener-cli dpf`) shows the DPF's soot and ash load, whether it's regenerating, and the
  reasons the engine gives for refusing one (cold engine, accelerator off idle, parking brake off
  ...), in words, kept up to date. **Start regen...** asks for one with the standard J1939
  regeneration switch (CM1) after a warning, then says whether the engine took it, and why not;
  **Stop regen...** sends the inhibit switch. It warns when another module already sends CM1 (the
  engine may only listen to that one). The 17 standard DPFC1 inhibit and forced-status values are
  in Live Data too, and the simulator regenerates when asked and nothing inhibits it.
- **A code's Live data button brings up the values that go with it** (J1939 and CANopen, desktop
  and handheld). An oil pressure code shows oil pressure, oil temperature and level, coolant
  temperature and engine speed; a DPF soot code the DPF pressure, temperatures and regeneration
  state; a voltage fault the battery and keyswitch voltages too; values the machine doesn't
  broadcast are listed. A CANopen error shows that controller's temperatures, voltages or currents
  by the kind of error, marked as a guess. A profile's `"watch"` (or a device file's fault entry)
  names exactly which values go with a maker's own codes.
- **Cars: the whole car, not just the engine.** A new **Vehicle Scan** page on the desktop, a
  **Car** tile on the handheld and `canopener-cli car`: **Scan vehicle** finds every module the car
  answers from (engine, transmission, ABS, airbags, steering, body ...), each says what it is (its
  own name, part and software numbers), and its codes come up in words. Speaks UDS and KWP2000,
  11- and 29-bit, and finds cars on OBD on UDS (SAE J1979-2). **Full scan** asks every diagnostic
  address: a few seconds on a CAN adapter (the questions go out together). Every address asked
  and every answer is listed; a module name that's a guess says so, and why
  ([USAGE.md](docs/USAGE.md#the-vehicle-scan)).
- **Code help like a good consumer scan tool's:** every generic code (9,500+) with what it means,
  its usual causes (most likely first) and what you may notice, from the open
  [obdex](https://github.com/foerbsnavi/obdex) code book (public domain; replaces the short
  python-OBD descriptions). **Read snapshot** shows what was happening when a module's code was
  set. Each module's codes can be cleared on their own, after asking.
- **The VIN, decoded with no internet:** make, year, country and maker from NHTSA's vPIC list,
  built in. The make picks where to look first: the new vehicle library (`canopener/vehicles/`)
  lists where each maker's modules were seen answering, drafted from comma.ai's opendbc (MIT) and
  marked unconfirmed until a capture of ours confirms it.
- **Extended live data from OBDb:** install a model's signalset from OBDb (CC BY-SA, so not built
  in: **Install...** on Vehicle Scan, or `canopener-cli car obdb import FILE`) and **Live Data** adds the maker's own values (tyre
  pressures, transmission temperature ...); **Stream** asks for them too.
- **OBDb, read the way OBDb means it:** CANopener reads OBDb's files unchanged and follows its whole
  format: 29-bit modules, model-year files and filters, values OBDb is still checking left out for
  that year (or shown, marked **?**, if you ask for them), computed values (an odometer in the unit the car reports), named states (*On* / *Off*),
  each value asked as often as OBDb says, and the session and wait some modules need. Checked
  against OBDb's own recorded answers: every one of the 7,491 values for the Toyota Sienna,
  Subaru Impreza and Chevrolet Silverado 2500 decodes as OBDb's tests expect. Install a whole downloaded model (year files and
  licence too), pick one on the handheld (**Car > Scan > More... > Extended live data...**), or let
  a plugin bring a folder of them.
- **What a scan tool asked, in words:** a capture's `summary.txt` lists every diagnostic request
  and answer (CANopener's, or a dealer-level tool you recorded at work), with anything that changes
  the car marked **!**.
- **Bluetooth OBD adapters** switch between 11- and 29-bit IDs for the vehicle scan, and set the
  flow-control header for modules that answer on their own ID (GM style). Not yet checked on a
  real adapter ([BLUETOOTH-OBD.md](docs/BLUETOOTH-OBD.md#gaps-to-fill)).
- The car simulator gained ABS, airbag, steering and a KWP2000 body module with codes and a
  snapshot, and an OBD-on-UDS mode (`car --sim uds`, Bluetooth `sim:uds`).
- **On-board test results (Mode 06) on cars from before CAN** (J1850, ISO 9141-2, KWP2000): read and
  shown as raw numbers against their limits, by the maker's test and part numbers (checked on a 2000
  BMW 328i). A module at 0x10-0x17 is named the engine and 0x18-0x1F the transmission, as the
  standard says (that BMW's engine answers from 0x12).
- **Try anyway** when a car lists no live values (desktop and handheld Live data): asks for the common
  ones regardless, since some older computers answer values they don't list, and streams whichever
  answer. A handheld log through a Bluetooth OBD adapter now also records the adapter and its chip.
- **A setting changed by another program could be missed** (the handheld and `canopener-cli` share
  `settings.json`): when the new value was as long as the old one and written within the same
  instant, the other program kept the old one.
- **Tests in batches** for what you changed (`pytest -m car`, `-m "not slow"` for everything but the
  slowest, about a minute): [DEVELOPING.md](docs/DEVELOPING.md#tests).

## 0.6.0 (2026-12-08)

- **Handheld: Auto works out the machine by itself.** The big button on **CAN > Connect** is now
  **Auto**: it finds the speed (listen-only), the protocol, and then asks the modules themselves:
  every CANopen node number (finding the quiet ones), each node's identity, its PDO maps (what it
  sends and receives, byte by byte) and its stored errors; every J1939 module's address claim,
  component ID and software ID. Each step shows as it happens and stays readable afterwards
  (**Steps**, **Details**, and a report saved in `~/canopener/auto/`). The values the PDO maps
  describe become a profile Live data uses straight away. Reads only; nothing in listen-only
  ([DEVICE.md](docs/DEVICE.md#connecting)).
- **A built-in device library** (`canopener/devices/`): a controller that says what it is gets its
  plain name, its codes in words (on the Codes screen too: *Coil supply fault* instead of *FFA9
  Device specific*), and its mapped values their names, units and scales. Curtis F4-A, 1232E-38E,
  1234-38, 1220E and the 3140 display; Zapi's 2uC / ACE3 alarm list. From the makers' manuals and our
  own captures. A known display's messages are decoded from its manual: the stacker's 3140 reads
  *076* and *km 09*, as on the truck.
- **Desktop: Auto too.** The Connection panel's big button is **Auto**; after connecting, its steps
  fill the **Auto** box as they happen, and the result stays there with **Details** (copyable),
  **Run again** / **Run Auto** and **Ask anyway**. It uses the nodes' PDO layout as the profile in
  place of a generic one ([USAGE.md](docs/USAGE.md#connecting)).
- **Auto guesses what nothing names, and says it's a guess:** a lithium BMS from its data (on the
  Chinese AC truck: 16 cell voltages, the pack voltage and temperatures, found with nothing sent);
  handles, displays, batteries and chargers from a node's device type or name; telematics and add-on
  boxes on J1939; copied or rebadged controllers that answer like a known one. **Ask anyway** (after
  a yes) asks a bus with no heartbeats. A bus full of error frames is said.
- **Auto on J1939 (engines, IC trucks):** asks for every module's address claim, component ID,
  software ID, ECU ID, VIN and engine hours, then asks quiet modules directly; names engines by maker
  (*Engine #1 (DEUTZ)*), lists modules that only answer when asked (listening alone misses them), and
  says what each sends (values Live data reads, the maker's own messages). A module at an unusual
  address sending mostly the maker's own messages is guessed as an add-on (telematics, access control).
- **Text signals: `"charset": "hex-digits"`** for segment displays sent the digits 0-F as the byte
  values 0-15 (a Curtis 3140), so a display's digits read as on the machine.

- **Handheld: connecting is one button, and it says what it found.** **CAN > Connect** (or
  **Connect** on Home) listens, works out what kind of machine it is from its traffic (J1939,
  CANopen, OBD-II) and reads the codes by itself, then shows a summary: what it is, the speed, how
  many modules answered, the dashboard lamps, and big tiles for **Codes**, **Live data** and the
  **Data log**. A generic profile for another kind of machine is swapped for the right one, and the
  profile that fits better is offered on the summary instead of a pop-up ([DEVICE.md](docs/DEVICE.md#connecting)).
- **Handheld: Connect gives up with a reason.** Listening used to go on for ever. After about 15
  seconds (and every speed tried) it says why: no adapter, only errors on the wires, a signal that
  comes and goes, or nothing at all. On a silent port (most newer cars only answer when asked) it
  offers **Ask the vehicle**: the standard OBD-II question at 500k and 250k, after a yes, since it
  transmits. While listening, it shows the speeds being tried and what was heard at each.
- **Fixed: Auto-Connect listened again instead of connecting.** After the signal finder locked on
  a bitrate, Auto-Connect (bitrate left on Auto) started listening all over again rather than
  connecting at that bitrate.
- **Handheld: plainer codes.** Each code leads with what it means (*DPF soot load*), then *Above
  normal (moderately severe) · Active · Engine #1 · 3 times*, with *SPN 3719 FMI 16* (or *P0420*) at
  the side; the lamps are four labelled lights instead of `MIL:off Stop:off Warn:ON`; the page says
  when the codes were read and what was found. **Read again**, **More...** (active only, history
  only) and **Clear...** are the soft keys.
- **Handheld: a car's live data starts by itself** while the Live page is open, and stops when you
  leave it (unless a log is recording).
- **Handheld: see what it's doing.** The status strip's connection lamp is three dots (adapter, bus,
  machine) with a few words and **TX** / **RX** lights that blink with the traffic, and **LISTEN**
  when the connection is listen-only. Running jobs show a spinner, the step and a progress bar on
  the page; empty pages say why and offer the one thing to do (**Connect**, **Read codes**); the CAN
  tile on Home shows the code count. The Connect page's other settings moved to **Connection
  settings**.

## 0.5.3 (2026-11-25)

- **Team access from a browser.** The upload server has an admin page at `/admin`: paste the
  admin token, then approve the computers that asked, revoke, rename or forget any of them, make
  invite links (with a **Copy** button) and cancel them, and publish a new build of the team
  plugin from a zip. It works on a phone and follows light/dark mode. The token stays in that
  browser tab only, and the page loads nothing from anywhere else ([upload server
  README](deploy/upload-server/README.md#team-access)). The server's version is now 4.
- **Upload server: changes without logging in to it.** `deploy/upload-server/auto-deploy.sh` keeps
  a server in step with `main` (checks every 10 minutes, rebuilds only when that folder changed,
  rolls back if the health check fails, takes a few fixed requests from a folder), and
  `deploy/upload-server/claude-remote/` runs Claude Code with Remote Control beside it, in a full
  or a narrow (no Docker socket) mode ([How changes reach the
  server](deploy/upload-server/README.md#how-changes-reach-the-server)).
- **Profile builder: electric stand-ups.** A new kind of machine, **Electric stand-up**, asks
  **Reach truck** or **Counterbalance**. Its controls are mapped with your feet off the operator
  pedal (the truck can't drive or lift): the operator presence pedal and the brake pedal (or the
  one pedal, when that's all it has), the gate bar if fitted, travel both ways, lift and lower,
  reach out and in (reach trucks), tilt, side shift, the function button and the horn. Then on the pedal: lift,
  lower, reach, tilt, side shift, mast height, the steering angle, drive motor speed (a
  counterbalance asks for the left and right motors separately) and battery current.
- **Profile builder: a control's two directions make one signal.** Lift and lower, tilt back and
  forward, travel both ways and the like are still asked for one at a time, but when the second
  moves the value kept for the first, it's offered ticked and the two become one signal, signed
  when it swings either side of rest (*Lift/lower input (+ lower / - lift)*). Before, the second
  direction found nothing, because that value was already taken.
- **Profile builder: interlock warnings are expected.** Each part of the walk-through says what
  to expect before it starts, including the "release the control" warnings most machines raise
  when a control is worked with nobody aboard. A warning (CANopen EMCY, J1939 DM1) raised while a
  step is held is reported with that step and named after it in the saved profile, and the next
  step waits ("Let go of everything") until it clears. Protocol housekeeping (EMCY, SDO,
  heartbeats, requests) is never offered as a step's value.
- **Profile builder: a better record.** Each step leaves three timestamps in the log (*get
  ready*, the step, *let go*), so **What changed between the timestamps?** compares the exact
  windows, and the log's README gets a **Profile builder** table: what each step offered, what
  was kept and the warnings it raised (also in `capture.json`). A port set to Auto now records the
  bitrate it found instead of 0.
- **Handheld: CANopen codes show on the Codes page.** It listed J1939 codes only, so a CANopen
  machine's stored and active errors were read (and counted) but never shown. They're listed now,
  with the node and the maker's extra bytes; history slots that read 0 are left out (desktop too);
  and **Clear...** on a CANopen machine offers the standard error-history clear, after asking.
- **Connecting: CAN-H and CAN-L first.** Some machines throw bus errors when the adapter's CAN
  GND is connected too; the docs now say to start without it.
- **Values other profiles know.** The **Profile builder** page checks every profile on the unit
  (built-in, plugins, your own) against the messages nothing decodes here, and lists the values
  that fit what the bus is sending (the same message on a sister machine); **Add all** adds them
  to the profile in use, each marked where it came from. The guided builder offers those values
  first, ticked, with the profile's name. From a computer: `canopener-cli suggest CAPTURE`
  ([USAGE.md](docs/USAGE.md#working-out-a-machine-from-what-its-bus-does)).

- **No more bus faults from an idle handheld.** The Pi launcher used to bring `can0` up at 250k in
  normal mode before the app even opened. On a machine at another bitrate the CAN chip then answers
  every frame with error frames, and the machine logs CAN faults (a Yale reach truck did, until
  **Find signal** set the right bitrate). Now `can0` stays down until you connect (or comes up
  listen-only, if `CANOPENER_BITRATE` is set), **Auto** always listens first instead of trusting an
  interface that's already up (desktop too), and **Disconnect** takes the interface down where
  that needs no password, so the unit can't disturb the next machine it's plugged into.
  `canopener-cli setup --down` does it by hand.
- **Auto-Connect.** The Connection panel and the handheld's **CAN > Connect** start with one big
  **Auto-Connect** button: it listens (listen-only) until it hears steady traffic, connects at that
  bitrate (the busier port, with two), and a few seconds later offers the known profile that fits
  the bus and the values other profiles know (**Use it**, **Add them**, or keep what's in use). The
  settings moved under **Manual settings**; with anything set there the button says *Connect
  (250k, listen-only)* and **Back to Auto-Connect** undoes it.
- **Timestamps the bus sets.** While recording, a timestamp can set itself, named after what set
  it: when a fault code appears (CANopen EMCY, or a new J1939 DM1 code), or when a button or switch
  you pick from the profile turns on (map a spare button, drive, press it when the fault happens).
  Desktop: **Log > Auto timestamps…**; handheld: **Data log > Plan > Automatic timestamps**.

## 0.5.2 (2026-11-25)

- **Team access on the handheld:** **System > Software > Team access** shows the unit's serial,
  asks the unit's upload server for access, and checks, installs and leaves once it's approved
  ([DEVICE.md](docs/DEVICE.md#team-access)).
- **Desktop: the Connection panel fits a narrow window.** It used to open a sliver wide and cut
  its contents off until dragged to a third of the screen. Now its text wraps and it never gets
  narrower than its contents need. The Bus Monitor's toolbar and the OBD-II tab's notes wrap too,
  so the window still fits a 1366-pixel laptop screen with both side panels open.

## 0.5.1 (2026-11-25)

- **Team access.** Your team's plugin, handed out by your own upload server to the computers you
  approve, with no GitHub account needed. Every install now has a serial (`CO-7F3K-9QXA`, in
  **Help → Team access** and **Help → About**). Send a colleague an invite link
  (`canopener-cli team-admin invite "Dave's laptop"`), or approve the serial they read out after
  **Ask for access**. They paste the link into **Help → Team access → Join** and the plugin installs
  itself. `team-admin publish` sends a new build of the plugin, and `team-admin list` shows every
  install, its version and when it last checked in. **Revoking** an install removes the plugin
  from it the next time it starts online, without asking. Offline, what's installed keeps working.
  The install's key is made on the computer and only its hash is kept on the server, and a copied
  settings folder doesn't carry access to another computer. How: [Team access](docs/USAGE.md#team-access);
  the server side: [its README](deploy/upload-server/README.md#team-access).
- **Updates are checked at startup by default**, now for the app, plugins installed from GitHub
  and the team plugin together. When there's something new it lists it and asks (**Install now** /
  **Later**); nothing installs without a yes, and offline it says nothing. Untick **Help → Check
  for updates at startup** to stop it.

## 0.5.0 (2026-11-23)

- **Live Data groups by controller.** **By source** on the desktop's Live Data (and the OBD-II
  tab's) puts each value under a heading for the controller that sends it; **By group** uses the
  profile's groups. Click a heading to fold it away, or **Collapse all**. On the handheld,
  **Group** (button 5 on the Live list, in place of Back) picks the same and folds or opens every
  heading, and Select or a tap on a heading folds it. The grouping and which headings are folded
  are remembered.
- **Serial console ports.** Controllers that talk to their service console over a serial line
  (RS-232, logic level, or a current loop through an optocoupler tap) can be recorded:
  `canopener-cli serial sniff` records one adapter per direction into an ordinary capture, with
  timestamps, as `serial.log` on the same clock as the CAN log. `canopener-cli serial analyze`
  (also `serial_analysis.txt` in the capture) rebuilds the messages and reports their kinds, what
  each byte does, the checksum that fits (sums, XORs, CRC-8 / CRC-16), which message answers which,
  any text, and what changed at each timestamp. `canopener-cli serial baud` measures the baud
  rate from a logic capture of the line. How to tap a line without breaking it, and how we keep
  what we learn publishable: [docs/SERIAL-SNIFFING.md](docs/SERIAL-SNIFFING.md).
- **Zapi console mode (groundwork).** A built-in plugin, off until switched on (**System >
  Software > Plugins > Built in** on the handheld, **Settings > Built-in plugins** on the desktop):
  a home tile and a desktop tab that listen to a Zapi console talking to its controller, show each
  message, record it with the data log (beside the CAN bus) and run the analysis. Nothing is sent.
  The findings, and the recording each one came from, go in [docs/ZAPI-CONSOLE.md](docs/ZAPI-CONSOLE.md).
- **Built-in plugins.** Plugins can ship inside CANopener (`canopener/addons/`) and be switched on
  or off (`canopener-cli plugins enable / disable ID` too); they use the same hooks as installed ones.
- **pyserial** is a new optional extra (`serial`), which the installers include; the laptop
  installer also adds you to the `dialout` group so USB-serial adapters open without root.
- **Which module is missing.** When a machine only says "communication error", the **Network** tab
  names the module that isn't talking: one the profile lists that was never heard, or one that was
  talking and went quiet (a CAN control handle going dark, say). **Remember these modules…** (or
  **Recognise this machine**) saves the modules of a machine that works; next time, any that's
  missing is named. The **Fault Codes** tab shows the same line when something's wrong, and a module
  dropping out or coming back shows in the status bar. On the handheld: **CAN → Bus → Modules**
  (with **Remember**), a line on the Codes page, and a message with a new sound. Only what a module
  sends itself counts, so a master still sending to a dead one doesn't hide it. Listens only.
  `canopener-cli modules` does the same (`--watch`, `--remember`, `--log`). Profiles can list the
  modules to check in `"expect"` when it should differ from `"detect"`
  ([USAGE.md](docs/USAGE.md#which-module-is-missing)).
- **New built-in profile: Generic ZAPI/Chinese AC Truck** (unconfirmed). Chinese-built AC
  forklifts on ZAPI controllers: battery (pack voltage and current, remaining Ah, all 16 cell
  voltages and 12 temperatures from the lithium BMS), seat, pedals, direction, park brake, both
  drive motors, travel speed, lift / tilt and the pump, controller temperatures, hour meters and
  the active error code (79 Incorrect start confirmed on the truck). The alarm bytes and EMCY
  codes are named from ZAPI's ACE2 2uC alarm table, in our own words. Worked out from timestamped
  captures of one truck, most of it found by the Profile builder.
- **Soft key 5 does something on every page.** With **Button 5 does** set to **Soft key 5** (Back on
  a button of its own), the fifth button gets a job of the page's own: Codes is **Full scan /
  Active / Stored / Clear... / Live data**, Live and Bus start or stop the log, Connect jumps to
  Codes once connected, the Meter marks a timestamp while recording (otherwise goes to CAN), Home
  opens the Meter, a recording log gets Hold, and any other page gets **Home**. The full list is
  in DEVICE.md.
- **Buttons on the button ADC answer at once.** They took half a second to a second: the Pi's
  firmware cuts config.txt lines at 98 characters, so the ADS1115 line lost its last input's
  settings, leaving A3 at 8 samples a second, and every pass over the stacks waited for it. The
  boot lines are short now (and rewritten on the next **Set up**), the base settings come before the
  overlays, `install.sh --device` adds a rule that runs every ADC input at 860 a second whatever the
  boot lines say, and **Control mapping** shows how often the stacks are read.
- **The battery only counts once it reads like a real pack**, so an input with no divider on it
  yet (floating) can't pass for a flat pack and power the handheld off.
- **Control mapping.** A new home tile: every button (grouped by the button ADC's input, or by
  GPIO) and the encoder, live, with the voltage each stack reads and what each button does. While
  **Testing** is on, presses only light up there, so a miswired button can't run through the
  screens. Select a button to give it another job (F1 and F3 wired the wrong way round), ignore
  it, or take its voltage as its level; switch a stack that isn't wired yet off; reverse the
  encoder. Also from **System > Controls**.
- **Presses nobody made are ignored.** A button stack whose input floats (no pull-up, or not wired)
  reads as press after press. The handheld now spots that, says so, and ignores that stack until
  it reads steady again.
- **Buttons and battery on a second ADC.** With the Waveshare HAT taking GPIO18-21 and 24, every
  button moves to resistor stacks on a second ADS1115 at 0x49 (**System > Installed options >
  Buttons and battery ADC**): the top row on A1, the d-pad and encoder push on A2, the side buttons
  (Back, Hold, Record, Timestamp) on A3. Buttons on different stacks can be held together, and
  holding the push is still Back. Only the encoder stays on GPIO, on 17 / 27, which leaves twelve
  pins free. The probe ADC keeps all four inputs. Run the Pi installer once more first, so the
  boot-settings helper knows the new layout. Wiring in DEVICE.md and the prototype guide; the
  wiring diagram shows it.
- **Battery charge.** The same ADC reads the pack (a DeWalt 20V MAX on the prototype) on A0 through
  a 100k / 15k divider: the charge at the right of the status strip and in **System > Power >
  Battery**, warnings at 20% and 8% with a tone (**Battery low**), and a power-off, saving any log,
  once the pack has sat at 3.0 V a cell for 30 s (packs don't all cut off by themselves; it can be
  turned off).
- **Doom with the buttons on the ADC:** their presses reach it as keys.

- **Two buses: the busier one is the main bus.** With both of the handheld's CAN ports in use (two
  buses on the machine's 9-pin connector), Connect listens to both first, listen-only, and makes
  the busier one the main bus, saying which and how busy each was. Picking a port by hand (the
  interface, or **Make CAN 2 the main bus**) turns this off; **CAN > Connect > Main bus: the
  busier port (Auto)** turns it back on.
- **Hold, and keys for side buttons.** A Hold action freezes the live values on the screen (on
  the Meter page it's the page's own Hold) while the bus, meters and log carry on; HOLD shows in
  the status strip. Dedicated buttons sending Esc (Back), Pause (Hold), F9 (start / stop log) and
  F10 (timestamp) work with no setting. Button 5 can now be Hold, and with a dedicated Back
  button it can be soft key 5.

- **Profile builder: pick what moved, live.** After each step it shows up to eight values with
  their live readings and a dot that lights when one changes. Work the control a few more times:
  the one that follows lights up and counts up, and a clear winner is ticked for you. Nothing is
  ticked on one sighting any more. The list puts the most-moved first but holds still for a few
  seconds after any key press. Kept values that moved with the control are saved as "checked".
- **Profile builder: far less noise offered.** Values that change while nobody touches the machine
  (in the hands-off stretch or any "Get ready") are left out, and so are the low digits of a
  reading (a battery voltage or temperature wobbling between neighbouring numbers), judged over
  the last two minutes rather than a few seconds. Bits of a value a decoder already names count
  as named. On the first real run, 5 of the 7 values kept were the battery voltage's low byte or
  the ambient temperature's low bit; replayed now, none of them is offered.
- **Profile builder: says what's already named.** A step whose control the profile in use
  already decodes (an accelerator pedal, the engine speed) lists those values live under
  **Already named, moved too**, instead of offering the next-best field. A pedal pressed and let
  go within the step, or revs on the way up, now count as moved (also in **What changed**).
- **Profile builder: saves on top of the profile in use.** **Add to** the profile in use (a
  built-in or plugin profile gets a profile of its own on top of it, so it keeps everything and
  still gets updates) or a new profile built on it. Before, the new profile was built on the
  generic one and switched on, which hid everything the old profile decoded.
- **Profile builder: sharing works, and says so.** Sharing a saved profile with the upload server
  was refused while the log was being saved (one job at a time); it now runs on its own and says
  whether it worked. A profile not shared is marked on the Profile builder page, with **Share
  it** to try again.
- **Which profile fits this bus.** A few seconds after connecting, the handheld says so when a
  known profile fits the bus clearly better than the one in use (most of that profile's own
  messages are on the bus). The Profile builder page lists the ones that fit, with **Load**, and
  the builder offers the best before it starts.
- **Explore the bus.** **Profile builder > Explore the bus**: every value on the bus, live, named
  or not, moving ones first. Select one to see its last minute, then **Name it** from the list
  (with **Not sure (?)**); it's saved at once into the profile in use or a new one, and Live shows
  it.
- **The Waveshare HAT's "can't connect" now points at the cable.** When the HAT's CAN chip can't
  join the bus (it never hears the bus go quiet), the message says to check the wiring and try
  with the cable unplugged, not to unplug a USB adapter.
- **Recording with no bus connected says so.** Starting a data log while not connected (with a
  meter on) now says "Recording meters only: not connected to a bus, so no CAN data".
- `canopener-cli profiles --upload all` sends only your own profiles, not a plugin's.
- The engine starter mode (EEC1) is a standard live value now (a raw number), so the builder no
  longer offers its bits as "Forward selected". The builder's glow plug step is gone: it needed the
  key off mid-run, and the wait-to-start lamp is decoded already.

## 0.4.2 (2026-11-16)

- **Profile builder: says when the bus is too quiet.** After the hands-off stretch it warns if
  the bus carries under about 10 frames a second (key off, the wrong connector, or controllers
  that only answer a service tool that asks), instead of quietly finding nothing. Each step is
  also written to the log as a timestamp when it starts, so leaving without Save keeps them.

- **Waveshare 2-CH CAN FD HAT.** A new entry under **System > Installed options** sets the Pi up
  for the HAT as it ships: two CAN channels (`can0`, `can1`), so two buses can be watched at once.
  Its second channel uses the pins planned for the encoder, the sync input and the buzzer, so the
  buttons and sync are left out while it's switched on. Run the Pi installer once more first: it
  updates the helper that writes the boot settings.

- **Meter inputs can be switched off.** **Meter > Inputs** lists every input; one that's off
  isn't shown on the Meter screen, in live data or charts, and isn't recorded. Meter setup is on
  the same page.
- **CAN ports by name, and a port can be switched off.** With two CAN ports on the unit (the
  Waveshare HAT, or CAN stacks A and B), **CAN > Connect** lists them as **CAN 1** / **CAN 2**
  wherever Linux put them, and a port you aren't using can be switched off so it leaves the list.
- **A second bus, watched alongside.** With two ports, **CAN > Connect > Watch CAN 2 too** opens
  the other port at the same time: listen-only, at its own bitrate (or Auto), with its own lamp
  in the status strip. The data log records it to `capture-can2.log` on the same clock. Codes
  and live data still come from the main bus; **Make CAN 2 the main bus** swaps the two ports,
  bitrates included.
- **"Little traffic" warning.** The bus lamp turns amber and says **little traffic** under about
  10 frames a second, and a few seconds after connecting the handheld says so once, with what to
  try: key on, the other connector, or the other port (it names the port when that's where the
  traffic is). Some buses really are that quiet, so it's a warning, not a fault.
- **More standard J1939 messages decode.** Found by going through every capture on the upload
  server for standard messages the built-in tables had no name for. 46 now have names, and these
  also show live values: the speed / torque another controller asks the engine for (TSC1), throttle
  actuator command, gaseous fuel used (LPG / CNG engines), DEF temperature and concentration, DOC
  and SCR temperatures, turbo intake temperature and pressure, the vehicle speed limit, requested
  fan speed and the regeneration switches, instrument lighting level, auxiliary temperatures and
  pressures, retarder oil temperature, and the requested gear.
- **Fixed: Engine Temperature 2 was filed under the wrong message number**, so ECU temperature and
  the EGR values never showed. They do now.

## 0.4.1 (2026-11-16)

- **Games, reworked and two more.** Harness and Cargo play better: pieces come from a shuffled
  bag, a landed piece can still be slid or turned for a moment, pieces glide, clears spark and
  score floats up, and each has a How to play page. Harness's landing outline says whether the
  segment would join live wire or close a circuit; Cargo adds streak and clean-sweep bonuses.
  New: **Loom**, a no-clock wiring puzzle with growing levels and stars, and **Arbitration**,
  pick the frame that wins the bus by CAN's real rules, until too many mistakes put you bus-off.
- **Doom, as an optional download.** Turning the games menu on asks once whether to fetch the
  Chocolate Doom engine and the free Freedoom levels from the system's package archive (the Doom
  row asks again any time). It plays full screen with keys set for the handheld, and the
  machine's CAN signals can play it too (walk, fire, use, steer), through a virtual keyboard and
  mouse that `install.sh --device` allows.
- **Games > Configure controls**, one menu for how the games are played: hold the handheld
  turned either way for Harness and Cargo, the encoder push to swap or drop, reverse the encoder,
  Doom's turn speed and keys, and the machine's signals as controls, showing each one's value now.
  Picking a signal there no longer fails while connected.
- **Arrange the home screen**: press and hold a tile, then drag it. The order is kept.
- **CAN > Live and the Meter remember the enlarged value.** What's ticked, the grid and the
  double-tapped value stay put through other screens and restarts, and come back as soon as
  those values are on the bus again.

- **Installed options now set the Pi up.** On the handheld, setting a part on the Pi's own pins
  (CAN stack A or B, the ADC, the sync input, the buttons, the ESP32) to Installed shows the lines
  it adds to the Pi's boot settings, asks, writes them into one marked block of `config.txt` and
  loads the driver straight away where it can; the buttons and the ESP32, and taking a part out,
  need a restart, which it offers. Each CAN stack also gets its crystal and SPI speed (1 MHz for
  breadboard wiring). `canopener-cli hardware --apply` does it over SSH. The root helper behind
  it, `canopener-boot-config`, only ever writes its own fixed lines into its own block.
- **The Pi installer now always sets up the passwordless CAN rule and that helper** (they were the
  `--sudoers` option; leave them out with `--no-sudoers`). A Pi installed before this needs the
  installer run once more, since an in-app update can't install anything as root; that also
  installs the rules Doom needs (its download and, with `--device`, CAN signals as its controls).

## 0.4.0 (2026-11-13)

Working out an unfamiliar machine from what its bus does, and getting help while you do. Built
around one idea: most CAN buses aren't a black box; the same messages repeat with each value in
the same bytes, so changing one thing on the machine shows which bytes follow.

- **What changed?** `canopener-cli changes CAPTURE` compares what the bus said between a
  capture's timestamps ("key on", "idling", "lifting" ...) with no decoder: it splits every
  message into values, switches, counters and noise, ranks the bytes and bits that differ from one
  state to the next, lists messages that started or stopped, and names the scale of an unknown
  value that moves with a known one ("follows Engine speed: rpm = 1 x this"). `--parts N` cuts a
  capture without timestamps into slices; `--json` writes every field per phase
  (`core/changes.py`).
- **Name what changed and keep it: observed profiles.** Handheld: **Data log > More > What
  changed between the timestamps?** lists what followed each timestamp; pick a line, take the
  suggested name (when it follows a value CANopener knows) or one from a short list by part of
  the machine, and **Save** makes a profile and switches it on, so Live shows the new values at
  once. Each value keeps how it was found and how sure it is (`core/observed.py`).
- **Guided Profile Builder.** Handheld: the **Profile builder** tile on the home screen (also
  under Data log > Plan). It asks
  what the machine is (IC forklift, electric forklift, telehandler, golf cart, pallet jack,
  something else), what an engine runs on (LP, petrol, diesel, dual fuel) and whether a diesel has
  aftertreatment, how the hydraulics are controlled (electronic levers or joystick, or manual),
  whether the mast reports its height (switch, encoder, both) and whether side shift is fitted,
  and builds the list from the answers. Control inputs come first, with the key on and nothing
  running (each lever both ways when the hydraulics are electronic), then the engine, then the
  working functions and the mast height. It walks you through the list
  of things to do, one at a time: "Get ready", then "do it and hold", then "let go". It tags the
  log by itself, learns first what changes when nobody touches anything, and after each step shows
  what followed and names it after the step ("Lift", "Seat switch"). Nothing followed? Try again
  or skip; the same answer twice is marked "seen again". Save makes the profile, switches it on
  and shares it. It only listens (`core/guide.py`).
- **SSH tunnel for hands-on help.** **System > Remote help > Open an SSH tunnel** (it warns
  first) makes a reverse tunnel to the upload server's optional `canopener-tunnel` container, so a
  helper who can already log in to the server, and to the unit, gets a full login to it from
  anywhere. On the server the unit's key can do nothing but hold that tunnel (`core/tunnel.py`).
- **Remote help.** Handheld: **System > Remote help > Start** calls out to the upload server (so it
  works from a phone hotspot) and lets someone holding one of the server's remote tokens look at
  the unit: its state, a screenshot, logs and profiles, fault codes, adapter commands, and requests
  to the vehicle. Reads run straight away and are listed on the page; anything that could change
  the vehicle waits for a Yes on the unit (default No). `canopener-cli remote` is the helper's
  end. The server only relays (`deploy/upload-server`, `REMOTE_TOKENS`); `core/remote.py`.
- **Profiles go to the upload server too.** A profile saved on the handheld is sent along
  (`upload.profiles`, on by default; `canopener-cli profiles --upload ID`), every change kept as a
  new revision, readable with a read token (`/api/profiles`).
- **The deep probe's result as data:** `kline_probe.json` beside the text report, with the plan
  the value recorder reads again (it parsed the text before).

## 0.3.8 (2026-11-13)

What a day on a real K-line machine taught us, turned into the app.

- **Health watch.** While the deep probe or the value recorder runs, the battery voltage is read
  every 20 requests and whenever a request goes unanswered. If the engine was running and the
  voltage shows it has stopped, everything stops at once and the report names the last request.
  The report also gives the voltage at the start, the lowest and the end.
- **A frame the adapter couldn't send is not logged as traffic.** Through a Bluetooth OBD adapter,
  `CAN ERROR` / `BUS ERROR` / `BUS BUSY` / `FB ERROR` with no answer now fails the send with the
  reason in plain words ("nothing on the bus acknowledged it: wrong bus speed, or no CAN on this
  connector?"), and a scan stops after its first request fails instead of sending the rest.
- **Captures say when nothing answered.** The summary and the README open with "Nothing
  answered: all N frames in this log are this tool's own requests" when that's the case, a module
  that answered with no codes is listed as such, and the ECU list says "none heard" instead of
  staying blank.
- **"No codes" from a module that lists no live data comes with a warning** (handheld toast and
  Codes > More..., `canopener-cli obd`, the capture summary): some engine computers answer
  OBD-II only as a formality and keep their codes elsewhere.
- **A simulated thin K-line computer** (`sim:thin-kline`, "K-line computer that says almost
  nothing" in the simulator list), modelled on the real one: an empty OBD-II shell, a KWP2000
  session that only wakes for one tester address and one request shape, an answer that comes 256
  times, and an identifier page that stops the engine if swept.
- **`can/kwp.py`**: a KWP2000 session addressed to one module (see 0.3.7's notes below).
- Tests leave installed plugins out (`CANOPENER_NO_INSTALLED_PLUGINS`), so they pass on a machine
  with a private plugin installed.

## 0.3.7 (2026-11-13)

- **Deep probe: tries other request shapes, and is quick again.** A module that refuses every
  block or identifier number the same way may want more bytes after the number, so the probe
  tries a few numbers with the endings the standard allows and reports any answer that differs.
  The scans of every number are now a separate menu entry (**Deep probe with the full scan**,
  `--scan` on the command line) and use the shape that answered; the plain deep probe is back to
  about two minutes.
- **Safety: the full scan is engine-off only, and sweeps fewer pages.** On the first real machine
  a full scan with the engine running ended with the engine computer going silent partway through
  an identifier page nobody has described (page 14), and the engine stopped. The full scan now
  refuses to run when the engine looks to be running, says so plainly before it starts (default
  No), and only ever sweeps pages 11-13; other pages that answer are reported, not swept.
- **`can/kwp.py`: a KWP2000 session addressed to one module** through a Bluetooth OBD adapter
  (wake-up, one request at a time, keep-alive, hand the adapter back to OBD-II). Only the
  transport: what a maker's module understands belongs in a profile or a plugin.
- **Read the values the last full scan found** (handheld: Codes > More...): wakes the module the
  way the saved report says and reads each data block and identifier that answered, twice over,
  into `kline_values.csv` in a log. Run it engine off, idling and revving, and the values that
  differ show which is which. Only requests that already answered are sent (pages 11-13).
- The shape that works on the first real machine is number + `04 01`; the bare `04` ending is no
  longer tried (it made the module repeat its answer 256 times).

## 0.3.6 (2026-11-13)

- **Deep probe: scans common identifiers too.** Where the module has the two-byte
  common-identifier read (service `22`), the probe samples every page (`22 xx 00` / `22 xx 01`),
  then scans in full each page that answered and pages 11-15. A run on such a machine now takes
  up to ten minutes. Still read-only.
- A second deep probe in the same log is added to `kline_probe.txt` below the first (it replaced
  it before).

## 0.3.5 (2026-11-13)

- **Deep probe: lists a K-line computer's data blocks.** Where the module has the KWP2000
  data-block read (service `21`), the probe now tries every block number (`21 00` - `21 FF`) and
  every identification option (`1A 80` - `1A 9F`), and checks whether three more read services
  exist. Still read-only. The transcript lists what answered and counts the refusals; the run
  takes two to four minutes.
- First result from a real machine (docs/BLUETOOTH-OBD.md, "Thin K-line computers").

## 0.3.4 (2026-11-13)

For older K-line machines whose generic OBD-II answers are thin (no live data listed, no codes
shown while the lamp is on).

- **Deep probe (read-only).** On the handheld: **Codes > More... > Deep probe**; on a computer:
  `canopener-cli bluetooth kline --out probe.txt`. Through a Bluetooth OBD adapter it asks the
  generic OBD-II reads whether or not the computer lists them, tries each K-line wake-up (ISO
  9141-2, KWP2000 slow and fast), and tries the standard KWP2000 reads (identification, codes by
  status, a data block) addressed to the module itself. It never clears, writes or runs a test.
  Every reply is kept as the adapter printed it, in `kline_probe.txt` inside a log the handheld
  records and saves for it, so it uploads like any capture. Takes about two minutes.
- **Adapter trace:** each command is stamped when it was sent and its reply when it was complete
  (they shared one time before), so the trace shows how long the vehicle took to answer.
- First real non-CAN vehicle checked (docs/BLUETOOTH-OBD.md, gaps 3 and 4).

## 0.3.3 (2026-11-12)

The protocol libraries, filled out. Layouts are the published standard ones, written in our own
words; the ones not cross-checked against a real machine yet are worth a look on one.

- **J1939 live data: 149 standard values across 47 messages** (was 39 across 17). New: torque
  mode and demand, cruise / brake / clutch / parking-brake switches, PTO, fan drive, turbo speed,
  fuel economy and totals, trip and total distance, transmission oil temperature and pressure,
  lockup and range, ABS / ASR status, retarder, hydraulic pressure, NOx before and after the SCR,
  DPF regeneration status and lamps, DPF and exhaust temperatures, GPS position, and more.
  Switches and states read as words ("Pressed", "Regeneration needed").
- **J1939 codes:** all-pending (DM27) and permanent (DM28) codes are read in the emissions and
  full scans. Machine info adds calibration IDs with their verification numbers (DM19) and the
  distance / time with the MIL on (DM21). Decoders for DM29 (code counts) and DM31 (which lamp
  each code lights). 318 SPN names (was 285) and labels for about 40 more messages.
- **OBD-II: 21 more live PIDs**, mostly diesel and aftertreatment: EGR, intake and throttle
  actuators, boost, turbo speed and inlet pressure, exhaust pressure, charge-air temperature, DPF
  pressures and temperatures, NOx sensors, DEF level and dosing, transmission gear.
- **UDS:** `canopener-cli uds --info` reads a module's standard identification (VIN, part and
  serial numbers, hardware and software versions, dates) with each item named; `--supported`
  lists every code the module can set. Codes show what kind of fault their last byte means
  ("short to ground").
- **CANopen: process data without a hand-written profile.** `canopener-cli canopen --pdo-map`
  asks each node what's in its PDOs; `--save-profile NAME` saves a profile that splits them into
  values. `canopener-cli import device.eds --node 05` does the same from the maker's EDS / DCF
  file, with every value named.
- **DBC import:** `canopener-cli import machine.dbc` makes a profile from a DBC file (J1939 and
  11-bit messages, scale, offset, units, value tables).
- **Logs:** Vector `.asc` and PEAK `.trc` files open, replay and decode like candump logs.

## 0.3.2 (2026-11-12)

- **Settings shared by two programs are no longer lost.** The handheld UI and `canopener-cli`
  can both change `settings.json`: a save now writes only what that program changed, and a
  running app notices the other's changes within about a second. Before, a running app wrote its
  old copy back over anything the command line had changed (`canopener-cli upload --setup`).
- **Upload server (version 2):**
  - a connection that goes quiet is dropped after `REQUEST_TIMEOUT` (120 s) instead of holding
    a thread for ever;
  - unfinished uploads are cleaned up every hour, not only when the server starts;
  - `DELETE /api/captures/<key>` with a token from the new `ADMIN_TOKENS`, and `KEEP_DAYS` to
    expire old captures (both off by default);
  - a token with unusual characters gets a 401 instead of a server error;
  - a revision left half unpacked by a crash no longer mixes into the next upload;
  - the log shows the caller's address from `X-Forwarded-For`;
  - the README covers running behind a proxy you already have (Nginx Proxy Manager and the
    like) and the data folder's owner.
- **Handheld meter: Hold freezes the graphs too**, not just the numbers and min / max (the meter
  and the data log keep running underneath).
- **Handheld: double-tap a reading to enlarge it** (a meter channel, or a value in Live's grid).
  It takes most of the screen and the others stack beside it; double-tap it again or press Back
  to return to the grid.
- **Plugins can provide the upload server.** `core.upload.set_default_server` lets a private
  plugin hand every unit the server's address and upload token; a unit's own still win.
- `canopener-cli upload` shows small captures in kB and no longer leaves its progress line stuck
  to the result (or in a log file).
- CI also tests Python 3.13, which the Raspberry Pi runs.
- Removed `legacy/` (the first Tkinter scripts). They're in the git history before this version.
