"""Transport tests with a fake USB device. They need no scope (invariant I-03)."""

import struct

import pytest

from fake_usb import finder_for, scope_device, usb_error
from hantek6254.usb import (
    DeviceAccessError,
    DeviceNotFound,
    LinkSpeedError,
    Transport,
    TransportError,
)

BACKEND = object()
BEGIN = ("ctrl_out", 0xB3, 0, 0, bytes([0x0F, 3, 3, 3, 0, 0, 0, 0, 0, 0]))
PING = ("ctrl_in", 0xB2, 0, 0, 10)


def framed(command: bytes):
    return [BEGIN, PING, ("write", 0x02, command)]


def spi(chip, register, value):
    return struct.pack("<BBBHBBB", 8, 0, 0, value, register, chip, 0)


# Start-up order from .llm/references/hantek6254bd-mac.md section 30, steps 1 to 9.
EXPECTED_STARTUP = (
    [("claim", 0),
     ("ctrl_out", 0xEA, 0, 0, bytes(10))]
    + framed(b"\x0c\x00") * 3
    + [PING,
       ("read", 0x86, 512),
       ("ctrl_in", 0xA2, 0x1580, 0, 71),
       BEGIN, PING,
       ("ctrl_in", 0xA2, 0x15E0, 0, 8)]
    + framed(spi(4, 0x12, 0x4777))
    + framed(spi(4, 0x33, 0x0003))
    + framed(spi(2, 0x30, 0x0065))
    + framed(spi(2, 0x0F, 0xF128))
    + framed(spi(2, 0x01, 0x3812))
)


def make(dev):
    sleeps = []
    t = Transport(backend=BACKEND, finder=finder_for(dev), sleep=sleeps.append)
    return t, sleeps


def test_startup_order_matches_reference():
    dev = scope_device()
    t, sleeps = make(dev)
    t.open()
    assert dev.log == EXPECTED_STARTUP
    assert sleeps == [0.002, 0.002, 0.002, 0.015]
    assert t.is_open


def test_open_finds_by_vid_pid_with_given_backend():
    dev = scope_device()
    finder = finder_for(dev)
    Transport(backend=BACKEND, finder=finder, sleep=lambda s: None).open()
    assert finder.calls == [{"idVendor": 0x04B5, "idProduct": 0x6CDE, "backend": BACKEND}]


def test_startup_keeps_replies():
    t, _ = make(scope_device())
    t.open()
    assert t.id_string[:3] == b"DSO"
    assert len(t.id_string) == 71
    assert t.unknown_info == bytes.fromhex("0000A503FFFFABAB")
    assert t.fpga_version == 0x1234


def test_set_configuration_only_when_not_one():
    dev = scope_device()
    dev.active_configuration = 2
    t, _ = make(dev)
    t.open()
    assert dev.log[0] == ("set_configuration", 1)
    dev2 = scope_device()
    make(dev2)[0].open()
    assert not any(e[0] == "set_configuration" for e in dev2.log)


def test_vendor_wake_accepted_without_stall():
    dev = scope_device()
    del dev.errors[("ctrl_out", 0xEA, 0)]
    t, _ = make(dev)
    t.open()
    assert dev.log == EXPECTED_STARTUP


def test_context_manager_closes():
    dev = scope_device()
    t, _ = make(dev)
    with t:
        assert t.is_open
    assert not t.is_open
    assert dev.log[-1] == ("dispose",)


def test_read_calibration_asks_for_1154_bytes():
    dev = scope_device()
    t, _ = make(dev)
    t.open()
    data = t.read_calibration()
    assert dev.log[-1] == ("ctrl_in", 0xA2, 0x1600, 0, 1154)
    assert data == dev.ctrl_replies[(0xA2, 0x1600)]
    assert len(data) == 1154
    assert struct.unpack("<577H", data)[-1] == 0xFBCF


def test_read_calibration_short_reply_raises():
    dev = scope_device()
    t, _ = make(dev)
    t.open()
    dev.ctrl_replies[(0xA2, 0x1600)] = bytes(1000)
    with pytest.raises(TransportError, match="1000 of 1154"):
        t.read_calibration()


def test_missing_device_raises_device_not_found():
    t = Transport(backend=BACKEND, finder=finder_for(None))
    with pytest.raises(DeviceNotFound, match="Zadig"):
        t.open()
    assert not t.is_open


@pytest.mark.parametrize("error", [usb_error(-3, text="Access denied"),
                                   usb_error(-6, text="Resource busy"),
                                   NotImplementedError("Operation not supported")])
def test_claim_failure_raises_device_access_error(error):
    dev = scope_device()
    dev.claim_error = error
    t, _ = make(dev)
    with pytest.raises(DeviceAccessError, match="Zadig"):
        t.open()
    assert not t.is_open
    assert dev.log == [("dispose",)]


@pytest.mark.parametrize("code", [-3, -6, -12])
def test_transfer_access_codes_raise_device_access_error(code):
    dev = scope_device()
    dev.errors[("write", 0x02)] = usb_error(code)
    t, _ = make(dev)
    with pytest.raises(DeviceAccessError):
        t.open()
    assert not t.is_open
    assert dev.log[-1] == ("dispose",)


def test_disconnect_raises_device_not_found():
    dev = scope_device()
    t, _ = make(dev)
    t.open()
    dev.errors[("ctrl_in", 0xA2, 0x1600)] = usb_error(-4, text="No such device")
    with pytest.raises(DeviceNotFound):
        t.read_calibration()


def test_other_usb_error_raises_transport_error():
    dev = scope_device()
    dev.errors[("read", 0x86)] = usb_error(-7, text="Operation timed out")
    t, _ = make(dev)
    with pytest.raises(TransportError) as info:
        t.open()
    assert type(info.value) is TransportError
    assert not t.is_open


@pytest.mark.parametrize("reply", [b"\x00", b""])
def test_slow_link_raises_link_speed_error(reply):
    dev = scope_device()
    dev.ctrl_replies[(0xB2, 0)] = reply
    t, _ = make(dev)
    with pytest.raises(LinkSpeedError):
        t.open()
    assert not t.is_open


def test_short_bulk_write_raises():
    dev = scope_device()
    dev.write = lambda endpoint, data, timeout=None: len(data) - 1
    t, _ = make(dev)
    with pytest.raises(TransportError, match="Incomplete bulk write"):
        t.open()


def test_transfer_on_closed_transport_raises():
    with pytest.raises(TransportError, match="not open"):
        Transport(backend=BACKEND).ping()
