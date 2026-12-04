"""A fake pyusb device. It records every transfer and plays back scripted replies."""

from __future__ import annotations

from collections import deque
from types import SimpleNamespace

import usb.core


def usb_error(code: int, errno: int | None = None, text: str = "fake error") -> usb.core.USBError:
    return usb.core.USBError(text, error_code=code, errno=errno)


class _FakeContext:
    """Stands in for the pyusb device context that usb.util uses."""

    def __init__(self, device: "FakeDevice"):
        self.device = device

    def managed_claim_interface(self, dev, interface):
        if self.device.claim_error is not None:
            raise self.device.claim_error
        self.device.log.append(("claim", interface))

    def dispose(self, dev, close_handle=True):
        self.device.log.append(("dispose",))


class FakeDevice:
    """Records transfers in `log`. Control IN replies come from `ctrl_replies`, keyed by
    (bRequest, wValue). Bulk IN replies come from the `bulk_replies` queue. An entry in
    `errors`, keyed by the same key as the log entry, makes that transfer raise.

    With `strict=True` a control IN with no scripted reply, or a bulk read with an empty
    queue, raises AssertionError. With `strict=False` it gives zeros (stage 230)."""

    def __init__(self, active_configuration: int = 1, strict: bool = False):
        self.strict = strict
        self.log: list[tuple] = []
        self.active_configuration = active_configuration
        self.ctrl_replies: dict[tuple[int, int], bytes] = {}
        self.bulk_replies: deque[bytes] = deque()
        self.errors: dict[tuple, Exception] = {}
        self.claim_error: Exception | None = None
        self._ctx = _FakeContext(self)

    def get_active_configuration(self):
        return SimpleNamespace(bConfigurationValue=self.active_configuration)

    def set_configuration(self, value=None):
        self.log.append(("set_configuration", value))
        self.active_configuration = value

    def ctrl_transfer(self, bmRequestType, bRequest, wValue=0, wIndex=0,
                      data_or_wLength=None, timeout=None):
        if bmRequestType & 0x80:
            key = ("ctrl_in", bRequest, wValue)
            self.log.append(("ctrl_in", bRequest, wValue, wIndex, data_or_wLength))
            self._raise_if_scripted(key)
            if self.strict and (bRequest, wValue) not in self.ctrl_replies:
                raise AssertionError(f"FakeDevice: no reply for control IN "
                                     f"0x{bRequest:02X} 0x{wValue:04X}")
            reply = self.ctrl_replies.get((bRequest, wValue), bytes(data_or_wLength))
            return bytearray(reply[:data_or_wLength])
        key = ("ctrl_out", bRequest, wValue)
        self.log.append(("ctrl_out", bRequest, wValue, wIndex, bytes(data_or_wLength or b"")))
        self._raise_if_scripted(key)
        return len(data_or_wLength or b"")

    def write(self, endpoint, data, timeout=None):
        self.log.append(("write", endpoint, bytes(data)))
        self._raise_if_scripted(("write", endpoint))
        return len(data)

    def read(self, endpoint, size, timeout=None):
        self.log.append(("read", endpoint, size))
        self._raise_if_scripted(("read", endpoint))
        if self.strict and not self.bulk_replies:
            raise AssertionError(f"FakeDevice: no bulk reply for a read of {size} bytes")
        reply = self.bulk_replies.popleft() if self.bulk_replies else bytes(size)
        return bytearray(reply[:size])

    def _raise_if_scripted(self, key):
        if key in self.errors:
            raise self.errors[key]


def scope_device(strict: bool = True) -> FakeDevice:
    """A fake device that answers like the scope in stage 030 (1-byte ping, STALL on 0xEA).
    Strict by default (stage 230): a test must script every reply that it reads."""
    dev = FakeDevice(strict=strict)
    dev.ctrl_replies[(0xB2, 0)] = b"\x01"
    dev.ctrl_replies[(0xA2, 0x1580)] = b"DSO\xff\xff\xff6000\xff\xff\xff\xffV1.00\xff" + bytes(51)
    dev.ctrl_replies[(0xA2, 0x15E0)] = bytes.fromhex("0000A503FFFFABAB")
    dev.ctrl_replies[(0xA2, 0x1600)] = bytes(range(256)) * 4 + bytes(128) + b"\xcf\xfb"
    dev.ctrl_replies[(0xA2, 0x1B00)] = bytes(578)   # blank amplitude table: no signature, x1
    dev.errors[("ctrl_out", 0xEA, 0)] = usb_error(-9, errno=32, text="Pipe error")
    dev.bulk_replies.append(b"\x34\x12" + bytes(510))
    return dev


def finder_for(device):
    """Return a usb.core.find replacement that gives `device` (or None)."""
    calls = []

    def find(**kwargs):
        calls.append(kwargs)
        return device

    find.calls = calls
    return find
