"""Wi-Fi on the handheld, through NetworkManager's ``nmcli``: what it's connected to, the networks in
reach, joining, switching and forgetting. Standard library only; no root: NetworkManager lets the
person at the unit do this.

* A password goes to ``nmcli`` on its standard input, never as an argument (anyone on the unit could
  read it in the process list), and what ``nmcli`` prints back is never logged or shown.
* A network's name comes from whoever runs it, so it's only ever passed as one argument, and names
  with control characters are left out.
* Joining that fails puts the unit back on the network it was on, and forgets the failed attempt.
"""

import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field

JOIN_SECS = 45
TIMEOUT = 15.0


class WifiError(Exception):
    """In words for the screen. Never holds a password."""


@dataclass
class Network:
    ssid: str
    signal: int = 0             # percent; 0 when it's only known from being saved
    security: str = ""          # as NetworkManager says it: "WPA2", "WPA2 WPA3", "" (open)
    uuid: str = ""              # its saved profile, '' when it isn't saved
    in_use: bool = False
    near: bool = False          # heard in the last scan

    @property
    def open(self) -> bool:
        return not self.security

    def cant_join(self) -> str:
        """'' or why a new one can't be joined from here."""
        if "802.1X" in self.security:
            return "This network asks for a user name as well (802.1X). Set it up on the Pi's desktop."
        if self.security and "WPA" not in self.security:
            return f"This network uses {self.security}, which CANopener can't set up. Use the Pi's desktop."
        return ""


@dataclass
class State:
    present: bool = False       # there's a Wi-Fi device NetworkManager looks after
    on: bool = False            # the radio
    device: str = ""
    ssid: str = ""              # '' when it isn't connected
    address: str = ""           # "192.168.0.12"
    gateway: str = ""
    wired: str = ""             # the address on a network cable, if there is one
    networks: list[Network] = field(default_factory=list)      # in use, then in reach, then saved
    problem: str = ""


def _run(args: list[str], stdin: str | None = None, timeout: float = TIMEOUT) -> subprocess.CompletedProcess:
    return subprocess.run(["nmcli", *args], input=stdin, stdin=subprocess.DEVNULL if stdin is None else None,
                          capture_output=True, text=True, timeout=timeout, env={**os.environ, "LC_ALL": "C"})


def available() -> bool:
    return shutil.which("nmcli") is not None


def fields(line: str) -> list[str]:
    """One line of ``nmcli -t``: split at ':' , with ``\\:`` and ``\\\\`` unescaped."""
    out, cur, esc = [], "", False
    for ch in line:
        if esc:
            cur, esc = cur + ch, False
        elif ch == "\\":
            esc = True
        elif ch == ":":
            out.append(cur)
            cur = ""
        else:
            cur += ch
    return out + [cur]


def password_problem(password: str) -> str:
    """'' or what's wrong with a WPA password, before trying it."""
    if any(not " " <= ch <= "~" for ch in password):
        return "A Wi-Fi password only has plain letters, digits and signs."
    if len(password) == 64:
        return "" if re.fullmatch("[0-9a-fA-F]{64}", password) else "A Wi-Fi password has 8 to 63 characters."
    return "" if 8 <= len(password) <= 63 else "A Wi-Fi password has 8 to 63 characters."


class Wifi:
    """``run`` is ``_run`` or a stand-in for tests. Every method blocks: call them from a worker."""

    def __init__(self, run=_run):
        self.run = run

    def _ask(self, *args, timeout: float = TIMEOUT) -> str:
        try:
            r = self.run(list(args), None, timeout)
        except FileNotFoundError:
            raise WifiError("This computer doesn't use NetworkManager, so its Wi-Fi can't be set here.") from None
        except subprocess.TimeoutExpired:
            raise WifiError("NetworkManager didn't answer. Try again in a moment.") from None
        if r.returncode:
            raise WifiError((r.stderr or r.stdout).strip().splitlines()[-1] if (r.stderr or r.stdout).strip()
                            else "NetworkManager refused that.")
        return r.stdout

    def _lines(self, *args, timeout: float = TIMEOUT) -> list[list[str]]:
        return [fields(x) for x in self._ask(*args, timeout=timeout).splitlines() if x]

    def _value(self, uuid: str, key: str) -> str:
        """One setting of a saved profile, exactly as it is (nmcli's other forms escape it, or don't)."""
        return self._ask("-s", "-e", "no", "-g", key, "connection", "show", "uuid", uuid).removesuffix("\n")

    # --- looking ---
    def _address(self, device: str) -> tuple[str, str]:
        got = {f[0].split("[")[0]: f[1] for f in reversed(self._lines(
            "-t", "-f", "IP4.ADDRESS,IP4.GATEWAY", "device", "show", device)) if len(f) > 1}
        return got.get("IP4.ADDRESS", "").split("/")[0], got.get("IP4.GATEWAY", "")

    def saved(self) -> dict[str, str]:
        """uuid -> network name, for every saved Wi-Fi network."""
        out = {}
        for f in self._lines("-t", "-f", "UUID,TYPE", "connection", "show"):
            if len(f) > 1 and f[1] == "802-11-wireless":
                ssid = self._value(f[0], "802-11-wireless.ssid")
                if ssid and ssid.isprintable():
                    out[f[0]] = ssid
        return out

    def _active(self, device: str) -> str:
        """The uuid of the profile in use on ``device``, or ''."""
        return next((f[0] for f in self._lines("-t", "-f", "UUID,DEVICE", "connection", "show", "--active")
                     if len(f) > 1 and f[1] == device), "")

    def state(self, scan: bool = False) -> State:
        """Everything the page shows. ``scan``: listen for networks afresh (up to 10
        seconds); without it this is quick and lists what was heard last."""
        s = State()
        try:
            for f in self._lines("-t", "-f", "DEVICE,TYPE,STATE", "device"):
                if len(f) > 2 and f[1] == "wifi" and not s.device and f[2] != "unmanaged":
                    s.device, s.present = f[0], True
                elif len(f) > 2 and f[1] == "ethernet" and f[2] == "connected" and not s.wired:
                    s.wired = self._address(f[0])[0]
            if not s.present:
                s.problem = "No Wi-Fi here that NetworkManager looks after."
                return s
            s.on = self._lines("-t", "-f", "WIFI", "general")[0][0] == "enabled"
            saved = self.saved()
            active = self._active(s.device) if s.on else ""
            found: dict[str, Network] = {}
            if s.on:
                for f in self._lines("-t", "-f", "IN-USE,SIGNAL,SECURITY,SSID", "device", "wifi", "list",
                                     "--rescan", "yes" if scan else "no", timeout=30.0):
                    ssid = f[3] if len(f) > 3 else ""
                    if not ssid or not ssid.isprintable():      # a hidden one, or a name made to cause trouble
                        continue
                    sig = int(f[1]) if f[1].isdigit() else 0
                    n = found.get(ssid)
                    if n is None or sig > n.signal:
                        found[ssid] = Network(ssid, sig, f[2].strip(), near=True)
                s.ssid = saved.get(active, "")
                s.address, s.gateway = self._address(s.device)
            for uuid, ssid in saved.items():
                n = found.setdefault(ssid, Network(ssid))
                if not n.uuid or uuid == active:
                    n.uuid = uuid
                n.in_use = n.in_use or (bool(active) and uuid == active)
            s.networks = sorted(found.values(), key=lambda n: (not n.in_use, not n.near, not n.uuid, -n.signal,
                                                               n.ssid.lower()))
        except WifiError as e:
            s.problem = str(e)
        return s

    # --- changing ---
    def power(self, on: bool):
        self._lines("radio", "wifi", "on" if on else "off")

    def forget(self, uuid: str):
        self._lines("connection", "delete", "uuid", uuid)

    def _up(self, uuid: str):
        try:
            r = self.run(["--wait", str(JOIN_SECS), "connection", "up", "uuid", uuid], None, JOIN_SECS + 10)
        except subprocess.TimeoutExpired:
            raise WifiError("It didn't connect in time.") from None
        if r.returncode:
            raise WifiError(reason(r.stderr or r.stdout))

    def _back_to(self, uuid: str) -> str:
        """After a failed join: the network it was on before. What to add to the message."""
        if not uuid:
            return ""
        try:
            self._up(uuid)
            return " Back on the network it was on."
        except WifiError:
            return " It couldn't go back to the network it was on either: pick one from the list."

    def switch(self, uuid: str, device: str):
        """Connect to a saved network; on failure, back to the one it was on."""
        before = self._active(device)
        try:
            self._up(uuid)
        except WifiError as e:
            raise WifiError(str(e) + self._back_to(before if before != uuid else "")) from None

    def join(self, net: Network, password: str, device: str):
        """Connect to a new network and keep it (or a saved one whose password changed: the old
        profile goes only once the new password works)."""
        why = net.cant_join() or ("" if net.open else password_problem(password))
        if not net.ssid or not net.ssid.isprintable():
            why = "This network's name can't be used."
        if why:
            raise WifiError(why)
        before, old = self._active(device), [u for u, ssid in self.saved().items() if ssid == net.ssid]
        args = ["connection", "add", "type", "wifi", "ifname", device, "con-name", net.ssid,
                "autoconnect", "no", "ssid", net.ssid]
        if not net.open:
            args += ["wifi-sec.key-mgmt", "sae" if net.security.split() == ["WPA3"] else "wpa-psk"]
        try:
            made = self.run(args, None, TIMEOUT)
        except subprocess.TimeoutExpired:
            raise WifiError("NetworkManager didn't answer. Try again in a moment.") from None
        uuids = re.findall(r"\(([0-9a-f-]{36})\)", made.stdout)
        if made.returncode or not uuids:
            raise WifiError("NetworkManager couldn't save this network.")
        uuid = uuids[-1]                # (the name is printed first, and could hold something like one)
        try:
            if not net.open:
                self._set_password(uuid, password)
            self._up(uuid)
            self._lines("connection", "modify", "uuid", uuid, "connection.autoconnect", "yes")
        except (WifiError, subprocess.TimeoutExpired) as e:
            try:
                self.forget(uuid)
            except WifiError:
                pass
            text = str(e) if isinstance(e, WifiError) else "NetworkManager didn't answer."
            raise WifiError(text + self._back_to(before)) from None
        for u in old:
            try:
                self.forget(u)
            except WifiError:
                pass

    def _set_password(self, uuid: str, password: str):
        """Typed into nmcli's editor, then read back: its editor isn't made for every character."""
        key = "802-11-wireless-security.psk"
        self.run(["connection", "edit", "uuid", uuid], f"set {key} {password}\nsave\nquit\n", TIMEOUT)
        if self._value(uuid, key) != password:
            raise WifiError("NetworkManager didn't take that password as typed.")


def reason(text: str) -> str:
    """Why a connection failed, in plain words, from nmcli's message."""
    t = text.lower()
    if "secrets were required" in t or "no secrets" in t or "802-11-wireless-security" in t:
        return "It didn't connect: the password is probably wrong."
    if "could not be found" in t or "no suitable device" in t or "not available" in t:
        return "That network isn't in reach right now."
    if "ip configuration" in t or "ip-config" in t:
        return "It joined, but the network gave it no address."
    if "timeout" in t:
        return "It didn't connect in time."
    lines = [x for x in text.strip().splitlines() if x.strip()]
    return "It didn't connect" + (f": {lines[-1].removeprefix('Error: ')}" if lines else ".")
