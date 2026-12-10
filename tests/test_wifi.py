"""System > Wi-Fi: reading nmcli, joining and going back, and the password never leaving stdin."""

import subprocess

import pytest

from canopener.core import wifi

HOME, PHONE = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
NEW = "33333333-3333-3333-3333-333333333333"


class Nmcli:
    """Enough of nmcli: two saved networks, on the phone's; ``works``: passwords that connect."""

    def __init__(self, works=("right password", "a b:c\\d\"'$x #9!")):
        self.saved = {HOME: ["Home: net", "home pass"], PHONE: ["Phone", "phone pass"]}
        self.active, self.works, self.calls, self.auto = PHONE, works, [], {HOME, PHONE}

    def __call__(self, args, stdin=None, timeout=0):
        self.calls.append((args, stdin))
        out, code, err = "", 0, ""
        a = " ".join(args)
        if a == "-t -f DEVICE,TYPE,STATE device":
            out = "can0:can:unmanaged\nwlan0:wifi:connected\neth0:ethernet:unavailable"
        elif a == "-t -f WIFI general":
            out = "enabled"
        elif a == "-t -f UUID,TYPE connection show":
            out = "\n".join(f"{u}:802-11-wireless" for u in self.saved) + "\nabc:loopback"
        elif a == "-t -f UUID,DEVICE connection show --active":
            out = f"abc:lo\n{self.active}:wlan0"
        elif "-e no -g 802-11-wireless.ssid" in a:
            out = self.saved[args[-1]][0] + "\n"
        elif "IP4.ADDRESS" in a:
            out = "IP4.ADDRESS[1]:192.168.0.12/24\nIP4.ADDRESS[2]:10.0.0.1/8\nIP4.GATEWAY:192.168.0.1"
        elif "wifi list" in a:
            out = "\n".join([" :40:WPA2:Home\\: net", " :71:WPA2:Home\\: net", "*:60:WPA2:Phone", " :90::Cafe",
                             " :80:WPA2 802.1X:Office", " :99:WPA2:", " :99:WPA2:evil\x1b[2J"])
        elif args[:2] == ["connection", "add"]:
            self.saved[NEW] = [args[args.index("ssid") + 1], ""]
            out = f"Connection '({HOME}) x' ({NEW}) successfully added."
        elif args[:2] == ["connection", "edit"]:
            self.saved[args[3]][1] = stdin.splitlines()[0].split(" ", 2)[2]
            out = stdin                                         # it echoes what's typed
        elif "-s" in args:
            out = self.saved[args[-1]][1] + "\n"
        elif "up" in args:
            u = args[-1]
            if u in (HOME, PHONE) or self.saved[u][1] in self.works:
                self.active = u
            else:
                self.active, code = "", 4
                err = "Error: Connection activation failed: Secrets were required, but not provided."
        elif args[:2] == ["connection", "delete"]:
            del self.saved[args[-1]]
        elif args[:2] == ["connection", "modify"]:
            self.auto.add(args[3])
        return subprocess.CompletedProcess(args, code, out, err)


def test_state_lists_networks_once_with_the_one_in_use_first():
    s = wifi.Wifi(Nmcli()).state(scan=True)
    assert s.present and s.on and not s.problem
    assert (s.device, s.ssid, s.address) == ("wlan0", "Phone", "192.168.0.12")
    assert [(n.ssid, n.signal, n.in_use, bool(n.uuid)) for n in s.networks] == [
        ("Phone", 60, True, True), ("Home: net", 71, False, True), ("Cafe", 90, False, False),
        ("Office", 80, False, False)]
    assert s.networks[2].open and "802.1X" in s.networks[3].cant_join()     # and no nameless or hostile names


def test_join_keeps_the_password_off_the_command_line():
    n = Nmcli()
    wifi.Wifi(n).join(wifi.Network("New", 50, "WPA2", near=True), "right password", "wlan0")
    assert n.active == NEW and n.saved[NEW] == ["New", "right password"] and NEW in n.auto
    assert not any("right password" in x for args, _ in n.calls for x in args)


def test_a_password_with_every_kind_of_sign():
    n = Nmcli()
    wifi.Wifi(n).join(wifi.Network("New", 50, "WPA2", near=True), "a b:c\\d\"'$x #9!", "wlan0")
    assert n.active == NEW


def test_a_wrong_password_goes_back_and_leaves_nothing():
    n = Nmcli()
    with pytest.raises(wifi.WifiError) as e:
        wifi.Wifi(n).join(wifi.Network("New", 50, "WPA2", near=True), "wrong password", "wlan0")
    assert "password is probably wrong" in str(e.value) and "Back on the network" in str(e.value)
    assert "wrong password" not in str(e.value)
    assert n.active == PHONE and NEW not in n.saved


def test_a_changed_password_replaces_the_old_one_only_when_it_works():
    n = Nmcli()
    home = wifi.Network("Home: net", 70, "WPA2", HOME, near=True)
    with pytest.raises(wifi.WifiError):
        wifi.Wifi(n).join(home, "wrong password", "wlan0")
    assert HOME in n.saved
    wifi.Wifi(n).join(home, "right password", "wlan0")
    assert HOME not in n.saved and n.active == NEW


def test_passwords_and_names_are_checked_first():
    assert wifi.password_problem("1234567") and not wifi.password_problem("12345678")
    assert wifi.password_problem("x" * 64) and not wifi.password_problem("a1" * 32)
    assert wifi.password_problem("good pass\nset connection.id x")      # nothing that could be another command
    n = Nmcli()
    with pytest.raises(wifi.WifiError):
        wifi.Wifi(n).join(wifi.Network("a\nb", 50, "WPA2"), "right password", "wlan0")
    assert not any("add" in args for args, _ in n.calls)
    assert wifi.fields(r"a\:b:c\\d:") == ["a:b", "c\\d", ""]


def test_no_network_manager_is_said():
    def missing(*_a, **_k):
        raise FileNotFoundError
    assert "NetworkManager" in wifi.Wifi(missing).state().problem
