"""The SocketCAN backend's receive times: the kernel's stamp (SO_TIMESTAMPNS) when it gives one."""

import socket
import struct
import time

import pytest

from canopener.can import backends
from canopener.can.backends import FRAME_FMT, SocketCanBackend, kernel_time


def test_kernel_time_reads_a_real_sockets_receive_stamp():
    """SO_TIMESTAMPNS is a socket-level option: a UDP socket on loopback gives the same ancillary
    data a CAN_RAW socket does, so the parsing is checked against the real kernel."""
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        rx.setsockopt(socket.SOL_SOCKET, backends.SO_TIMESTAMPNS, 1)
        rx.bind(("127.0.0.1", 0))
        before = time.time()
        tx.sendto(b"x", rx.getsockname())
        rx.settimeout(2)
        time.sleep(0.05)                    # the stamp is when it arrived, not when it's read
        _data, anc, _flags, _addr = rx.recvmsg(16, socket.CMSG_SPACE(16))
        after = time.time()
        t = kernel_time(anc)
        assert t is not None and before - 0.01 <= t <= after - 0.04
    finally:
        rx.close()
        tx.close()


def test_kernel_time_layouts_and_nothing():
    lvl, kind = socket.SOL_SOCKET, backends.SO_TIMESTAMPNS
    assert kernel_time([(lvl, kind, struct.pack("=qq", 1_800_000_000, 250_000_000))]) == 1_800_000_000.25
    assert kernel_time([(lvl, kind, struct.pack("=ii", 1_800_000_000, 500_000_000))]) == 1_800_000_000.5
    assert kernel_time([(lvl, kind, struct.pack("=qq", 0, 0))]) is None       # no stamp from the driver
    assert kernel_time([(lvl, kind + 1, b"\0" * 16)]) is None and kernel_time([]) is None


class _FakeCanSocket:
    """recvmsg like a CAN_RAW socket with SO_TIMESTAMPNS on."""

    def __init__(self, stamp):
        self.stamp = stamp

    def recvmsg(self, size, ancsize):
        raw = struct.pack(FRAME_FMT, 0x18FEF100 | backends.CAN_EFF_FLAG, 3, b"\x01\x02\x03".ljust(8, b"\0"))
        sec, ns = int(self.stamp), round((self.stamp % 1) * 1e9)
        return raw, [(socket.SOL_SOCKET, backends.SO_TIMESTAMPNS, struct.pack("=qq", sec, ns))], 0, None

    def recv(self, size):
        return self.recvmsg(size, 0)[0]


@pytest.mark.parametrize("offset, kernel", [(-0.0123, True), (-3600.0, False)])
def test_a_frame_takes_the_kernels_time_unless_it_is_far_off(offset, kernel):
    b = SocketCanBackend("can0")
    stamp = time.time() + offset
    b.sock, b.kernel_stamps = _FakeCanSocket(stamp), True
    f = b.recv()
    assert (f.can_id, f.data, f.extended) == (0x18FEF100, b"\x01\x02\x03", True)
    if kernel:
        assert abs(f.timestamp - stamp) < 1e-6
    else:                                   # an hour off: not trusted, the time it was read instead
        assert abs(f.timestamp - time.time()) < 1.0
    b.kernel_stamps = False
    assert abs(b.recv().timestamp - time.time()) < 1.0
