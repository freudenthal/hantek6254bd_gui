"""USB transport and start-up sequence for the Hantek 6254BD.

Adapted from usb_transport.py of hantek6254bd-mac (MIT, Michael Rong), which is adapted from
libhantek6xx4 (BSD-2-Clause, Phil Vachon). See THIRD_PARTY_NOTICES.md.

The transport opens the scope through WinUSB and libusb (from libusb-package), runs the
start-up sequence, and reads the raw factory calibration table. It does not set channels,
timebase, or trigger.
"""

from __future__ import annotations

import struct
import time
from typing import Callable

import usb.core
import usb.util

VID = 0x04B5
PID = 0x6CDE
EP_OUT = 0x02
EP_IN = 0x86
CONFIGURATION = 1
INTERFACE = 0
TIMEOUT_MS = 1000

REQ_VENDOR_WAKE = 0xEA
REQ_BEGIN_COMMAND = 0xB3
REQ_PING = 0xB2
REQ_INFO = 0xA2
INFO_ID_STRING = 0x1580
INFO_UNKNOWN = 0x15E0
INFO_CALIBRATION = 0x1600
INFO_AMPLITUDE = 0x1B00

ID_STRING_LENGTH = 71
UNKNOWN_INFO_LENGTH = 8
CALIBRATION_LENGTH = 1154
AMPLITUDE_LENGTH = 578
REPLY_LENGTH = 512

BEGIN_COMMAND = bytes([0x0F, 0x03, 0x03, 0x03, 0, 0, 0, 0, 0, 0])
CMD_RESET = bytes([0x0C, 0x00])
CMD_SPI = 0x08

CHIP_FRONTEND = 1
CHIP_PLL = 2
CHIP_ADC = 4

# SPI writes after the reset: (chip, register, value, delay in seconds), in board order.
# ASSUMPTION: values and delays from hantek6254bd-mac. Stage 040 verified only that the scope
# accepts the writes, not that the PLL locks or the ADC interface is correct.
WAKE_WRITES = (
    (CHIP_ADC, 0x12, 0x4777, 0.002),  # HMCAD1511 LVDS termination
    (CHIP_ADC, 0x33, 0x0003, 0.002),  # HMCAD1511 gain control
    (CHIP_PLL, 0x30, 0x0065, 0.002),  # ADF4360 R counter latch
    (CHIP_PLL, 0x0F, 0xF128, 0.015),  # ADF4360 control latch
    (CHIP_PLL, 0x01, 0x3812, 0.0),    # ADF4360 N counter latch
)

LIBUSB_ERROR_ACCESS = -3
LIBUSB_ERROR_NO_DEVICE = -4
LIBUSB_ERROR_BUSY = -6
LIBUSB_ERROR_PIPE = -9
LIBUSB_ERROR_NOT_SUPPORTED = -12
ERRNO_EPIPE = 32

ZADIG_HINT = ("Bind the Microsoft WinUSB driver to the scope (USB ID 04B5 6CDE) with Zadig, "
              "as administrator.")


class TransportError(Exception):
    """A USB transfer to the scope failed."""


class DeviceNotFound(TransportError):
    """libusb cannot find the scope."""


class DeviceAccessError(TransportError):
    """libusb finds the scope but cannot open it: the driver is not WinUSB, or it is busy."""


class LinkSpeedError(TransportError):
    """The scope is not on a USB 2.0 high-speed link."""


def default_backend():
    """Return the pyusb backend for the libusb-1.0 DLL in libusb-package."""
    import libusb_package

    backend = libusb_package.get_libusb1_backend()
    if backend is None:
        raise TransportError("libusb-1.0 from libusb-package did not load.")
    return backend


def spi_packet(chip: int, register: int, value: int) -> bytes:
    """Return the 8-byte bulk command that writes one SPI register."""
    return struct.pack("<BBBHBBB", CMD_SPI, 0, 0, value, register, chip, 0)


def _map_usb_error(exc: usb.core.USBError, action: str) -> TransportError:
    code = exc.backend_error_code
    if code == LIBUSB_ERROR_NO_DEVICE:
        return DeviceNotFound(f"The scope is disconnected ({action}: {exc}).")
    if code in (LIBUSB_ERROR_ACCESS, LIBUSB_ERROR_BUSY, LIBUSB_ERROR_NOT_SUPPORTED):
        return DeviceAccessError(
            f"Cannot open the scope ({action}: {exc}). Close other programs that use it. "
            + ZADIG_HINT)
    return TransportError(f"USB {action} failed: {exc}")


class Transport:
    """One open connection to a Hantek 6254BD.

    Use it as a context manager, or call open() and close().
    """

    def __init__(self, backend=None, finder: Callable | None = None,
                 sleep: Callable[[float], None] = time.sleep, timeout_ms: int = TIMEOUT_MS):
        self._backend = backend
        self._finder = finder or usb.core.find
        self._sleep = sleep
        self.timeout_ms = timeout_ms
        self.dev = None
        self.id_string: bytes = b""
        self.reset_reply: bytes = b""
        self.unknown_info: bytes = b""

    # Life cycle

    def __enter__(self) -> "Transport":
        self.open()
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    @property
    def is_open(self) -> bool:
        return self.dev is not None

    def open(self) -> None:
        """Find the scope, claim interface 0, and run the start-up sequence."""
        if self.dev is not None:
            return
        backend = self._backend if self._backend is not None else default_backend()
        dev = self._finder(idVendor=VID, idProduct=PID, backend=backend)
        if dev is None:
            raise DeviceNotFound(
                "No Hantek 6254BD found (USB ID 04B5 6CDE). Connect the scope. If Device Manager "
                "shows it, libusb cannot see it until WinUSB is bound. " + ZADIG_HINT)
        try:
            self._claim(dev)
        except (usb.core.USBError, NotImplementedError) as exc:
            usb.util.dispose_resources(dev)
            raise DeviceAccessError(f"Cannot open the scope ({exc}). " + ZADIG_HINT) from exc
        self.dev = dev
        try:
            self.startup()
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        if self.dev is not None:
            dev, self.dev = self.dev, None
            usb.util.dispose_resources(dev)

    def _claim(self, dev) -> None:
        # WinUSB cannot set a configuration, so set it only if it is not already 1.
        if dev.get_active_configuration().bConfigurationValue != CONFIGURATION:
            dev.set_configuration(CONFIGURATION)
        usb.util.claim_interface(dev, INTERFACE)

    def _require_open(self):
        if self.dev is None:
            raise TransportError("The transport is not open.")
        return self.dev

    # Raw transfers

    def ctrl_out(self, request: int, value: int = 0, index: int = 0, data: bytes = b"") -> None:
        dev = self._require_open()
        try:
            dev.ctrl_transfer(0x40, request, value, index, bytes(data), self.timeout_ms)
        except usb.core.USBError as exc:
            raise _map_usb_error(exc, f"control OUT 0x{request:02X}") from exc

    def ctrl_in(self, request: int, value: int = 0, index: int = 0, length: int = 0) -> bytes:
        dev = self._require_open()
        try:
            return bytes(dev.ctrl_transfer(0xC0, request, value, index, length, self.timeout_ms))
        except usb.core.USBError as exc:
            raise _map_usb_error(exc, f"control IN 0x{request:02X}/0x{value:04X}") from exc

    def bulk_write(self, command: bytes) -> None:
        """Send one framed command: begin command, ping, then the bulk write."""
        self.begin_command()
        dev = self._require_open()
        try:
            written = dev.write(EP_OUT, bytes(command), self.timeout_ms)
        except usb.core.USBError as exc:
            raise _map_usb_error(exc, "bulk write") from exc
        if written != len(command):
            raise TransportError(f"Incomplete bulk write: {written} of {len(command)} bytes.")

    def bulk_read(self, size: int = REPLY_LENGTH) -> bytes:
        dev = self._require_open()
        try:
            return bytes(dev.read(EP_IN, size, self.timeout_ms))
        except usb.core.USBError as exc:
            raise _map_usb_error(exc, "bulk read") from exc

    # Protocol steps

    def vendor_wake(self) -> None:
        """Control OUT 0xEA. The scope STALLs it (verified in stage 030). A STALL is accepted."""
        dev = self._require_open()
        try:
            dev.ctrl_transfer(0x40, REQ_VENDOR_WAKE, 0, 0, bytes(10), self.timeout_ms)
        except usb.core.USBError as exc:
            if exc.errno == ERRNO_EPIPE or exc.backend_error_code == LIBUSB_ERROR_PIPE:
                return
            raise _map_usb_error(exc, "vendor wake") from exc

    def ping(self) -> bytes:
        """Control IN 0xB2. Byte 0 = 1 on a high-speed link. WinUSB returns 1 byte."""
        reply = self.ctrl_in(REQ_PING, 0, 0, 10)
        if not reply or reply[0] != 1:
            raise LinkSpeedError(
                "The scope needs a USB 2.0 high-speed link. Connect it to a USB port on the PC, "
                "not through a USB 1.1 hub.")
        return reply

    def begin_command(self) -> None:
        self.ctrl_out(REQ_BEGIN_COMMAND, 0, 0, BEGIN_COMMAND)
        self.ping()

    def spi_write(self, chip: int, register: int, value: int) -> None:
        self.bulk_write(spi_packet(chip, register, value))

    def wake(self) -> None:
        """Program the ADC interface and the reference-clock PLL (SPI writes)."""
        for chip, register, value, delay in WAKE_WRITES:
            self.spi_write(chip, register, value)
            if delay:
                self._sleep(delay)

    def startup(self) -> None:
        """Run the start-up sequence of hantek6254bd-mac (references §30, steps 2 to 9)."""
        self.vendor_wake()
        # ASSUMPTION: three resets, as hantek6254bd-mac does. libhantek6xx4 sends one.
        for _ in range(3):
            self.bulk_write(CMD_RESET)
        self.ping()
        # libhantek6xx4 reads the FPGA version from bytes 0-1 (little endian) of this reply.
        self.reset_reply = self.bulk_read(REPLY_LENGTH)
        self.id_string = self.ctrl_in(REQ_INFO, INFO_ID_STRING, 0, ID_STRING_LENGTH)
        self.begin_command()
        # Signal generator (DDS) calibration: the vendor SDK reads it in dsoGetDDSCali (stage
        # 105). hantek6254bd-mac reads it here, so the scope can expect it.
        self.unknown_info = self.ctrl_in(REQ_INFO, INFO_UNKNOWN, 0, UNKNOWN_INFO_LENGTH)
        self.wake()

    def read_calibration(self) -> bytes:
        """Return the raw factory calibration table: 1154 bytes, 577 LE uint16 words."""
        data = self.ctrl_in(REQ_INFO, INFO_CALIBRATION, 0, CALIBRATION_LENGTH)
        if len(data) != CALIBRATION_LENGTH:
            raise TransportError(
                f"Incomplete calibration table: {len(data)} of {CALIBRATION_LENGTH} bytes.")
        return data

    def read_amplitude_table(self) -> bytes:
        """Return the raw amplitude table: 578 bytes, 289 LE uint16 words (stage 105)."""
        data = self.ctrl_in(REQ_INFO, INFO_AMPLITUDE, 0, AMPLITUDE_LENGTH)
        if len(data) != AMPLITUDE_LENGTH:
            raise TransportError(
                f"Incomplete amplitude table: {len(data)} of {AMPLITUDE_LENGTH} bytes.")
        return data

    @property
    def fpga_version(self) -> int | None:
        """FPGA version from the reset reply (libhantek6xx4). None before start-up."""
        if len(self.reset_reply) < 2:
            return None
        return self.reset_reply[0] | self.reset_reply[1] << 8
