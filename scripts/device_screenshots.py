"""Retake the handheld screenshots in docs/images/ (device-*.png) from the real Pygame app,
headless, against the simulators:

    python scripts/device_screenshots.py                    # Element Zero, 1280x720 -> docs/images
    python scripts/device_screenshots.py OUT --theme graphite --size 800x480

scripts/readme_screenshots.py runs this too.
"""
import argparse
import os
import sys
import tempfile
import time

# A throwaway, headless environment *before* importing Pygame / the app (hence the E402s).
os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"
os.environ["HOME"] = tempfile.mkdtemp()
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp()

import pygame  # noqa: E402

from canopener.core.settings import Settings  # noqa: E402
from canopener.device.app import DeviceApp  # noqa: E402
from canopener.device.context import DeviceContext  # noqa: E402
from canopener.device.screens.can import DpfPage  # noqa: E402
from canopener.device.screens.explore import ExploreScreen  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("out", nargs="?", default=os.path.join(os.path.dirname(__file__), "..", "docs", "images"))
ap.add_argument("--theme", default="element-zero")
ap.add_argument("--size", default="1280x720")
ap.add_argument("--prefix", default="device-")
a = ap.parse_args()
size = tuple(int(v) for v in a.size.lower().split("x"))

pygame.display.init()
pygame.font.init()
s = Settings()
s.set("device.theme", a.theme)
s.set("meters.sim", True)
s.set("show_simulators", True)
ctx = DeviceContext(s)
app = DeviceApp(ctx, size, encoder=False)


def run(seconds: float):
    end = time.time() + seconds
    while time.time() < end:
        app.step([])
        time.sleep(0.03)


def save(name: str):
    app.step([])
    path = os.path.join(a.out, a.prefix + name)
    app.screenshot(path)
    print("saved", path)


def page(title: str):
    can = app.top
    for i, p in enumerate(can.pages):
        if p.title == title:
            can._go(i)


def no_toast():
    """Let the last message fade (they'd cover the bottom of the shot)."""
    end = time.time() + 8
    while ctx.current_toast() and time.time() < end:
        run(0.2)


def wait_auto():
    """Until Auto has started and finished (it starts by itself, a moment after connecting)."""
    end = time.time() + 60
    while time.time() < end and (ctx.auto_running or ctx.auto_result is None):
        run(0.1)


s.set("can.source", "sim")
app.open_mode("can")
page("Connect")
ctx.auto_connect()                          # the big Auto button: it works out the machine, reads the codes
wait_auto()
ctx.wait_idle(15)
run(0.5)
ctx.suggestion = None                       # (the profile it would offer: the lamps show instead)
no_toast()
save("connect.png")

app.home()                                  # the CAN tile: what it's connected to, and the code count
run(0.3)
no_toast()
save("home.png")
app.open_mode("can")

page("Codes")
ctx.wait_idle(10)
run(0.3)
no_toast()
app.top.page.view.focus = 0
save("codes.png")

app.push(DpfPage(app))                       # Codes > More... > DPF and regeneration
run(0.5)
save("dpf.png")
app.pop()

page("Live")
run(4)                                       # let the traces fill
live = app.top.page
for i in range(3):                          # engine speed, torque, pedal: picked, shown big
    live.view.focus = i
    app.action("select")
live.big = True
run(8)
save("live-grid.png")
for theme in ("graphite", "daylight"):      # the same page in the other themes
    s.set("device.theme", theme)
    run(0.3)
    save(f"live-{theme}.png")
s.set("device.theme", a.theme)
run(0.3)

app.push(ExploreScreen(app))                # Profile builder > Explore the bus: every value, live
run(12)
save("explore.png")
app.pop()

app.open_mode("meter")
run(4)
save("meter.png")

app.open_mode("log")
ctx.start_log()
run(3)
ctx.tag()
run(2)
ctx.tag()
run(2)
no_toast()
save("log.png")
ctx.stop_log()
ctx.wait_idle()
ctx.discard_log()
no_toast()

app.open_mode("settings")
run(0.3)
save("system.png")

ctx.disconnect()                            # Auto on a CANopen truck: each node found and identified
ctx.wait_idle()
from canopener.core.connection import CANOPEN_SIM  # noqa: E402

ctx.apply_profile("generic-canopen")
ctx.settings.set("can.source", CANOPEN_SIM)
app.open_mode("can")
page("Connect")
ctx.auto_result = None                      # (the first machine's)
ctx.auto_connect()
wait_auto()
run(1)
no_toast()
save("auto.png")
app.top.page.auto_details()                 # what Auto found, node by node
run(0.3)
save("auto-details.png")
app.pop()

ctx.disconnect()                            # the Car tile: a whole-car scan of the simulated car
ctx.wait_idle()
app.open_mode("car")
ctx.connect("obd-sim")
ctx.wait_idle()
app.home()
app.open_mode("car")
ctx.car_scan(True)
ctx.wait_idle(30)
run(0.3)
no_toast()
save("car-scan.png")

page("Tests")                               # ready for an emissions test?
app.top.page.readiness()
ctx.wait_idle()
run(0.5)
no_toast()
save("car-readiness.png")
app.pop()

page("Live")                                # the car's live values, by module
app.top.page.clear_picks()                  # (the machine's picks, and its grid)
app.top.page.big = False
run(8)
no_toast()
save("car-live.png")

ctx.shutdown()
pygame.quit()
sys.exit(0)
