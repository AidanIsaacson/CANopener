"""System > Wi-Fi: what the unit is connected to and its address, the networks in reach, joining,
switching and forgetting. The work is ``core.wifi`` through ``DeviceContext.wifi_*`` (worker-thread jobs)."""

import getpass

from ...core import wifi
from .base import InfoDialog, Row, RowList, Screen, SoftKey, choose, confirm
from .keyboard import KeyboardScreen


def summary(ctx) -> str:
    """Beside the Wi-Fi row in System."""
    s = ctx.wifi
    if s is None:
        return ""
    if s.problem:
        return "not available"
    return (s.ssid or "not connected") if s.on else "off"


class WifiScreen(Screen):
    title = "Wi-Fi"

    def __init__(self, app):
        super().__init__(app)
        self.rows = RowList(self._rows)
        self._look = True               # check again at the next quiet moment

    def on_enter(self):
        self._look = True               # not at once: a dialog that just closed may have something to do first

    def _rows(self):
        ctx, s = self.ctx, self.ctx.wifi
        rows = [Row("This unit", kind="header")]
        if ctx.busy:
            rows.append(Row(f"{ctx.busy}…", kind="info", level=lambda: "wait"))
        if s is None:
            return rows + [Row("Checking…", kind="info")]
        if s.problem:
            return rows + [Row("Wi-Fi can't be set here", kind="info", level=lambda: "bad", hint=s.problem)]
        rows.append(Row("Wi-Fi", select=lambda: self._power(not s.on), check=lambda: s.on))
        if s.on:
            rows.append(Row(f"Connected to {s.ssid}" if s.ssid else "Not connected", kind="info",
                            level=lambda: "ok" if s.ssid else "idle",
                            hint="" if s.ssid else "pick a network below"))
        for label, address in (("Address", s.address), ("Address (network cable)", s.wired)):
            if address:
                rows.append(Row(label, address, kind="info",
                                hint=f"from a computer on the same network: ssh {getpass.getuser()}@{address}"))
        if not s.on:
            return rows
        near = [n for n in s.networks if n.near or n.in_use]
        away = [n for n in s.networks if not (n.near or n.in_use)]
        rows.append(Row("Networks in reach" + (": still listening…" if ctx.wifi_looking else ""), kind="header"))
        for n in near:
            rows.append(Row(n.ssid, "connected" if n.in_use else f"{n.signal}%", select=lambda n=n: self._menu(n),
                            hint=", ".join(x for x in ("saved" if n.uuid else "", n.security or "open: no password")
                                           if x)))
        if not near and not ctx.wifi_looking:
            rows.append(Row("None heard: press Scan", kind="info"))
        if away:
            rows.append(Row("Saved, not in reach", kind="header"))
            rows += [Row(n.ssid, select=lambda n=n: self._menu(n)) for n in away]
        return rows

    # --- actions ---
    def _links(self) -> str:
        """What a change cuts off, if somebody is helping from elsewhere."""
        ctx = self.ctx
        on = [name for name, x in (("the SSH tunnel", ctx.tunnel), ("remote help", ctx.remote))
              if x is not None and x.running]
        return f"\n\nThis cuts off {' and '.join(on)}: start it again afterwards (System > Remote help)." if on else ""

    def _changing(self, title: str, text: str, label: str, go):
        """Ask first only when it costs something: the network in use, or somebody's connection."""
        links = self._links()
        if links or text:
            confirm(self.app, title, (text + links).strip(), label, go, danger=False)
        else:
            go()

    def _power(self, on: bool):
        if on:
            self.ctx.wifi_power(True)
        else:
            self._changing("Turn Wi-Fi off?", "The unit goes offline until you turn it on again.", "Turn off",
                           lambda: self.ctx.wifi_power(False))

    def _menu(self, n: wifi.Network):
        if not n.uuid:
            self._join(n)
            return
        opts = [] if n.in_use or not n.near else [("Connect", "use")]
        if not n.open:
            opts.append(("Type its password again", "password"))
        opts.append(("Forget this network", "forget"))

        def pick(what):
            if what == "use":
                self._changing(f"Switch to {n.ssid}?", "", "Switch", lambda: self.ctx.wifi_switch(n))
            elif what == "password":
                self._join(n)
            else:
                confirm(self.app, f"Forget {n.ssid}?", "Its password is erased from this unit."
                        + (" The unit goes offline, or to another saved network." + self._links() if n.in_use
                           else ""), "Forget", lambda: self.ctx.wifi_forget(n))
        choose(self.app, n.ssid, opts, None, pick)

    def _join(self, n: wifi.Network):
        why = n.cant_join()
        if why:
            self.app.push(InfoDialog(self.app, n.ssid, [why]))
            return

        def go(password=""):
            self._changing(f"Join {n.ssid}?", "It's open: others nearby can see what isn't encrypted."
                           if n.open else "", "Join", lambda: self.ctx.wifi_join(n, password))
        if n.open:
            go()
        else:
            self.app.push(KeyboardScreen(self.app, f"Password for {n.ssid}", go, secret=True,
                                         hint="8 characters or more. Capitals matter.", check=wifi.password_problem))

    def softkeys(self):
        s, busy = self.ctx.wifi, bool(self.ctx.busy)
        return [SoftKey("Scan", self.ctx.wifi_refresh,
                        enabled=not busy and not self.ctx.wifi_looking and s is not None and s.on)]

    def on_action(self, action, n=1):
        return self.rows.on_action(action, n)

    def draw(self, ui, rect):
        if self._look and not self.ctx.busy and self.app.top is self:
            self._look = False
            self.ctx.wifi_refresh()
        self.rows.draw(ui, rect)
