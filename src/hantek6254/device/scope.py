"""Device control of the Hantek 6254BD: front-end set-up, settings, trigger, and raw capture.

Adapted from bench_driver.py of hantek6254bd-mac (MIT, Michael Rong), which uses register
knowledge from libhantek6xx4 (BSD-2-Clause, Phil Vachon). See THIRD_PARTY_NOTICES.md.

A frame holds raw unsigned 8-bit ADC codes. Code 128 is the centre of the screen and one
division is 25 codes. Conversion to volts is not done here.
"""

from __future__ import annotations

import math
import struct
import time
from dataclasses import dataclass, field
from typing import Callable

from ..usb.transport import CHIP_ADC, Transport, TransportError
from .calibration import (
    AMPLITUDE_UNITY,
    AmplitudeTable,
    Calibration,
    CalibrationError,
    ZeroTrim,
    gain_packet,
    stream_channels,
)
from .timing import (
    CLOCK,
    GAINS,
    MEMORY,
    RANGES,
    capture_window,
    depths_for,
    lane_count,
    sampling_clock,
)

CMD_STATUS = bytes([0x06, 0x00])
CMD_ADDRESSES = bytes([0x0D, 0x00])

STATUS_TRIGGERED = 0x01
STATUS_READY = 0x02

ADC_DELAY = 0.003
RELAY_DELAY = 0.004
RELAY_SETTLE = 0.05

# ASSUMPTION: front-end relay bits from hantek6254bd-mac: bit 1 on, bit 2 DC coupling, bit 3
# range <= 0.1 V/div, bit 4 range > 0.1 V/div, bit 5 range <= 1 V/div, bit 6 range > 1 V/div.
RELAY_ON = 0x02
RELAY_DC = 0x04
RELAY_KEEP_MASK = 0x86

FULL_MEMORY_OVERRUN = 8
"""Bytes that the scope writes after the reported end address. Measured in stage 090 (1 and 4
lanes, 3.2 to 125 MSa/s): with a full-memory record these bytes overwrite the oldest bytes, so
the record starts 8 bytes after the end address. hantek6254bd-mac does not do this."""

TRIGGER_DELAY_TICKS = (27, 28)
"""Trigger pipeline delay in 125 MHz clock ticks, for a rising and a falling edge. Measured on
this scope in stage 100: 1, 2, and 4 lanes, 1.6 MSa/s to 1 GSa/s, trigger levels from 0.7 to
1.5 divisions. hantek6254bd-mac uses 142 ns from the trigger address."""

# Power-on offsets that initialize_frontend() sends before the calibration midpoints.
DEFAULT_OFFSETS = ((0, 0x6201), (1, 0x7064), (2, 0x6980), (4, 0x72D9))
OFFSET_COMMAND = (0, 1, 2, 4)
"""Command ID of the offset DAC for channels 1 to 4."""

ZERO_PLAN = (
    (1, 1e6, ((0, 1, 2, 3),)),
    (2, 250e6, ((0, 1, 2, 3),)),
    (4, 500e6, ((0, 1), (2, 3))),
    (8, 1e9, ((0,), (1,), (2,), (3,))),
)
"""Zero calibration: (clock multiplier, sample rate, channel sets). The zero level changes with
the ADC clock, not only with the ADC input count (stage 105)."""
ZERO_TOLERANCE = 0.25
"""Codes. The zero calibration stops for a channel and range when the error is this or less."""
ZERO_PASSES = 5
ZERO_OPEN_LIMIT = 60
"""Codes. A larger zero error means that the input is not open."""


class SettingsError(ValueError):
    """The requested settings are not possible on the scope."""


class CaptureError(TransportError):
    """The scope did not give a valid frame."""


@dataclass(frozen=True)
class Settings:
    ranges: tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0)
    coupling: tuple[str, str, str, str] = ("DC", "DC", "DC", "DC")
    rate: float = 1_000_000
    depth: int = 4096
    channels: tuple[int, ...] = (0, 1, 2, 3)


@dataclass(frozen=True)
class Trigger:
    source: int = 0
    falling: bool = False
    level: float = 128
    """Trigger level as an ADC code, 0 to 255."""
    auto: bool = True


@dataclass(frozen=True)
class Frame:
    data: tuple[bytes, ...]
    """Raw codes, one bytes object for each enabled channel, in channel order."""
    channels: tuple[int, ...]
    rate: float
    depth: int
    triggered: bool
    trigger_index: int | None
    start_address: int
    settings: Settings = field(repr=False, default=None)


def relay_bits(volts_per_div: float, coupling: str) -> int:
    bits = RELAY_ON | (RELAY_DC if coupling == "DC" else 0)
    bits |= 0x20 if volts_per_div <= 1 else 0x40
    bits |= 0x08 if volts_per_div <= 0.1 else 0x10
    return bits


def adc_mux(adc_inputs: int, order: tuple[int, ...]) -> tuple[int, int]:
    """Return the HMCAD1511 input select values for registers 0x3A and 0x3B."""
    # On the 6254BD PCB the BNC inputs select ADC mux bits 4, 3, 2, 1.
    mux = [16 >> ch for ch in order[:adc_inputs] for _ in range(4 // adc_inputs)]
    return mux[0] | mux[1] << 8, mux[2] | mux[3] << 8


def gain_register(ranges, order, adc_inputs: int) -> tuple[int, int]:
    """Return (register, value) of the HMCAD1511 coarse gain for the lane order."""
    gain = sum(GAINS[RANGES.index(ranges[ch])] << (4 * lane) for lane, ch in enumerate(order))
    if adc_inputs == 4:
        return 0x2A, gain
    if adc_inputs == 2:
        return 0x2B, (gain & 0xFF) | ((gain & 0x0F) << 8)
    return 0x2B, (gain & 0x0F) * 0x111


def start_address(trigger_addr: int, end_addr: int, length: int, triggered: bool) -> int:
    if length == MEMORY:
        return (end_addr + FULL_MEMORY_OVERRUN) & 0xFFFF
    if not triggered:
        return (end_addr - length) & 0xFFFF
    return (trigger_addr - length // 2) & 0xFFFF


def trigger_index(trigger_addr: int, end_addr: int, start: int, phase: int, lanes: int,
                  rate: float, after_ticks: int, falling: bool = False,
                  multiplier: int = 1) -> int:
    """Return the index of the first sample at or after the trigger edge.

    The end address is the trigger point plus the post-trigger window (cmd 0x10 ``after``). The
    trigger address alone is one sample group early or late in some captures (stage 100). The
    phase byte gives the place in the group of 8 // lanes samples. With 2 lanes and multiplier
    2 (250 MSa/s), phase bit 0 gives the sample in the clock, and bit 3 of end - trigger address
    gives the clock in the group (stage 100)."""
    post = round(after_ticks * rate / CLOCK)
    end = ((end_addr - start) & 0xFFFF) // lanes
    if lanes == 2 and multiplier == 2:
        extra = ((end_addr - trigger_addr) & 0xFFFF) - post * lanes
        offset = (1 - phase % 2) + (2 if extra // 8 % 2 == 0 else 0)
    else:
        offset = (7 - phase) % (8 // lanes)
    delay = TRIGGER_DELAY_TICKS[bool(falling)] * rate / CLOCK
    return math.ceil(end - post + offset - delay - 1e-9)


class Scope:
    """A Hantek 6254BD. Use it as a context manager, or call open() and close()."""

    def __init__(self, transport: Transport | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic, zero_trim_path=None):
        self.transport = transport if transport is not None else Transport()
        self._sleep = sleep
        self._clock = clock
        self.zero_trim_path = zero_trim_path
        """File of the zero trim (see calibrate_zero()). None: no trim."""
        self.calibration: Calibration | None = None
        self.amplitude = AmplitudeTable.unity()
        self.zero_trim = ZeroTrim()
        self.device_id = ""
        self._reset_state()

    def _reset_state(self):
        self.settings: Settings | None = None
        self.channels: tuple[int, ...] = ()
        self.lanes = 0
        self.adc_inputs = 0
        self.multiplier = 1
        self.rate = 0.0
        self.depth = 0
        self._trigger_config = None
        self._armed: Trigger | None = None
        self._gains = (AMPLITUDE_UNITY,) * 4
        self._dacs: list[int | None] = [None] * 4

    # Life cycle

    def __enter__(self) -> "Scope":
        self.open()
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def open(self) -> None:
        self.transport.open()
        try:
            try:
                self.calibration = Calibration.from_bytes(self.transport.read_calibration())
            except CalibrationError as exc:
                raise CaptureError(str(exc)) from exc
            self.amplitude = AmplitudeTable.from_bytes(self.transport.read_amplitude_table())
            raw_id = bytes(getattr(self.transport, "id_string", b"") or b"")
            self.device_id = " ".join("".join(chr(b) if 32 <= b < 127 else " "
                                              for b in raw_id).split())
            self.zero_trim = ZeroTrim(device=self.device_id)
            if self.zero_trim_path is not None:
                try:
                    self.zero_trim = ZeroTrim.load(self.zero_trim_path, self.device_id)
                except CalibrationError as exc:
                    raise CaptureError(str(exc)) from exc
            self._reset_state()
            self.initialize_frontend()
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self.transport.close()
        self._reset_state()

    # Low-level helpers

    def _cmd(self, data) -> None:
        self.transport.bulk_write(bytes(data))

    def adc(self, register: int, value: int) -> None:
        self.transport.spi_write(CHIP_ADC, register, value)
        self._sleep(ADC_DELAY)

    def _route_default(self) -> None:
        for register, value in ((0x3A, 0x0810), (0x3B, 0x0204), (0x0F, 0),
                                (0x31, 0x0204), (0x2A, 0x5550)):
            self.adc(register, value)

    def _route(self, adc_inputs: int, order: tuple[int, ...]) -> None:
        low, high = adc_mux(adc_inputs, order)
        fullscale, clock = {4: (63, 0x0204), 2: (48, 0x0102), 1: (25, 0x0001)}[adc_inputs]
        self.adc(0x55, fullscale)
        self.adc(0x3A, low)
        self.adc(0x3B, high)
        self.adc(0x0F, 0)
        self.adc(0x31, clock)

    # Set-up

    def initialize_frontend(self) -> None:
        """Power-on FPGA and front-end defaults (references section 46)."""
        # Purpose of cmd 0x0B is unknown. hantek6254bd-mac sends it.
        self._cmd(struct.pack("<HIH", 0x0B, CLOCK * 4 // 5, 3))
        self.adc(0x55, 63)
        window = struct.pack("<BBIHIH", 0x10, 0, 214828, 0, 205600, 0)
        self._cmd(window)
        self._route_default()
        self._cmd(struct.pack("<HI", 0x0F, 99))
        self._cmd(window)
        self._cmd(bytes([8, 0, 54, 54, 54, 54, 1, 0]))
        self._sleep(RELAY_DELAY)
        self._cmd(bytes([8, 0, 6, 6, 6, 6, 1, 1]))
        self._sleep(RELAY_SETTLE)
        self._route_default()
        source = bytes([0x12, 0, 0x3D, 0, 0, 0])
        self._cmd(source)
        self._cmd(source)
        for command, offset in DEFAULT_OFFSETS:
            self._cmd(struct.pack("<HH", command, offset))
        # Gain of the 4 FPGA data streams, all x1 (stage 105, references hantek-sdk.md).
        self._cmd(gain_packet(self._gains))
        self._cmd(bytes([7, 0] + [132, 132, 124, 124] * 4 + [128] * 8))
        self._cmd(struct.pack("<HHH", 0x11, 0, 0))

    @staticmethod
    def validate(settings: Settings) -> tuple[int, float, int, int]:
        """Check the settings. Return (lanes, actual rate, divider, multiplier)."""
        channels = tuple(settings.channels)
        if (not channels or channels != tuple(sorted(set(channels)))
                or any(ch not in range(4) for ch in channels)):
            raise SettingsError(f"Invalid channels {channels!r}. Use 1 to 4 of 0, 1, 2, 3.")
        if len(settings.ranges) != 4 or any(v not in RANGES for v in settings.ranges):
            raise SettingsError(f"Invalid ranges {settings.ranges!r}. Use values of {RANGES}.")
        if len(settings.coupling) != 4 or any(c not in ("AC", "DC") for c in settings.coupling):
            raise SettingsError(f"Invalid coupling {settings.coupling!r}. Use 'AC' or 'DC'.")
        lanes = lane_count(channels)
        if settings.depth not in depths_for(lanes):
            raise SettingsError(
                f"Depth {settings.depth} does not fit memory with {lanes} lanes. "
                f"Use one of {depths_for(lanes)}.")
        try:
            rate, divider, multiplier = sampling_clock(settings.rate, lanes)
        except ValueError as exc:
            raise SettingsError(str(exc)) from exc
        return lanes, rate, divider, multiplier

    def apply(self, settings: Settings) -> float:
        """Send the settings to the scope. Return the actual sample rate in Hz."""
        lanes, rate, divider, multiplier = self.validate(settings)
        channels = tuple(settings.channels)
        settings = Settings(tuple(settings.ranges), tuple(settings.coupling), rate,
                            settings.depth, channels)
        if self.settings == settings:
            return rate
        adc_inputs = min(4, 8 // multiplier)
        # Three channels use four lanes. The unused lane repeats the last enabled channel and
        # the frame leaves it out.
        order = channels + tuple(ch for ch in range(4) if ch not in channels)
        if len(channels) == 3:
            order = channels + (channels[-1],)
        old = self.settings
        route_changed = old is None or self.adc_inputs != adc_inputs or self.channels != channels
        if route_changed:
            self._route(adc_inputs, order)
        self.channels = channels
        self.adc_inputs = adc_inputs
        self._trigger_config = None
        range_changed = (route_changed
                         or (old.ranges, old.coupling) != (settings.ranges, settings.coupling))
        if range_changed:
            bits = [relay_bits(v, c) for v, c in zip(settings.ranges, settings.coupling)]
            self._cmd(bytes([8, 0, *bits, 1, 0]))
            self._sleep(RELAY_DELAY)
            self._cmd(bytes([8, 0, *(b & RELAY_KEEP_MASK for b in bits), 1, 1]))
            self._sleep(RELAY_SETTLE)
            self.adc(*gain_register(settings.ranges, order, adc_inputs))
        self._send_offsets(settings.ranges, adc_inputs, multiplier, force=range_changed)
        gains = tuple(self.amplitude.gain(ch, settings.ranges[ch], adc_inputs)
                      for ch in stream_channels(adc_inputs, order))
        if gains != self._gains:
            self._cmd(gain_packet(gains))
            self._gains = gains
        self.lanes, self.depth = lanes, settings.depth
        self.rate, self.multiplier = rate, multiplier
        self._cmd(struct.pack("<BBI", 0x0F, 0, divider - 1))
        before, after = capture_window(settings.depth, lanes, rate)
        self._cmd(struct.pack("<BBIHIH", 0x10, 0, before, 0, after, 0))
        self.settings = settings
        self._armed = None
        return rate

    def dac_offset(self, channel: int, volts_per_div: float, adc_inputs: int,
                   multiplier: int) -> int:
        """Offset DAC value: the calibration midpoint plus the zero trim."""
        dac = (self.calibration.midpoint(channel, volts_per_div, adc_inputs)
               + self.zero_trim.get(channel, volts_per_div, multiplier))
        return min(0xFFFF, max(0, dac))

    def _send_offsets(self, ranges, adc_inputs: int, multiplier: int, force: bool) -> None:
        for ch, volts in enumerate(ranges):
            dac = self.dac_offset(ch, volts, adc_inputs, multiplier)
            if force or dac != self._dacs[ch]:
                self._cmd(struct.pack("<BBH", OFFSET_COMMAND[ch], 0, dac))
                self._dacs[ch] = dac

    # Zero calibration

    def calibrate_zero(self, progress: Callable[[str], None] | None = None,
                       channels=(0, 1, 2, 3)) -> ZeroTrim:
        """Measure the zero trim with the inputs of `channels` open. Return it and use it.

        For each clock multiplier, channel, and range, change the offset DAC until the mean
        code is 128 within ZERO_TOLERANCE, or ZERO_PASSES passes are done. The trim keeps the
        last error of each point in `residual` (not saved). Save it with ZeroTrim.save().
        Raise CaptureError if an input is not open.
        """
        report = progress or (lambda text: None)
        trim = ZeroTrim(device=self.device_id)
        old_trim, self.zero_trim = self.zero_trim, trim
        try:
            for multiplier, rate, groups in ZERO_PLAN:
                for chans in groups:
                    chans = tuple(ch for ch in chans if ch in channels)
                    if not chans:
                        continue
                    for volts in RANGES:
                        self._zero_point(trim, multiplier, rate, chans, volts)
                    worst = [max(abs(trim.residual[(ch, r, multiplier)]) for ch in chans)
                             for r in range(len(RANGES))]
                    report(f"{rate / 1e6:g} MSa/s, CH "
                           + ", ".join(str(ch + 1) for ch in chans)
                           + ": largest error in codes, 2 mV to 10 V/div: "
                           + " ".join(f"{e:.2f}" for e in worst))
        except BaseException:
            self.zero_trim = old_trim
            self.settings = None
            raise
        self.settings = None
        return trim

    def _zero_point(self, trim: ZeroTrim, multiplier: int, rate: float, chans, volts) -> None:
        settings = Settings((volts,) * 4, ("DC",) * 4, rate, 4096, chans)
        self.apply(settings)
        if self.multiplier != multiplier:
            raise CaptureError(f"Rate {rate:g} gives multiplier {self.multiplier}, "
                               f"not {multiplier}.")
        trigger = Trigger(source=chans[0], auto=True)
        self.capture(trigger)  # The first frame after a change can hold a transient.
        index = RANGES.index(volts)
        count = 8 if volts <= 0.01 else 2  # Low-frequency noise at the smallest ranges.
        for attempt in range(ZERO_PASSES + 1):
            frames = [self.capture(trigger) for _ in range(count)]
            changed = False
            for ch in chans:
                data = b"".join(f.data[f.channels.index(ch)] for f in frames)
                error = sum(data) / len(data) - 128
                trim.residual[(ch, index, multiplier)] = error
                if abs(error) > ZERO_OPEN_LIMIT or (volts >= 0.5 and max(data) - min(data) > 12):
                    raise CaptureError(
                        f"CH{ch + 1} is not at 0 V at {volts:g} V/div (mean code "
                        f"{error + 128:.1f}, codes {min(data)} to {max(data)}). "
                        "Disconnect all inputs and start the zero calibration again.")
                if abs(error) > ZERO_TOLERANCE and attempt < ZERO_PASSES:
                    step = self.calibration.codes_per_step(ch, volts, self.adc_inputs)
                    move = -round(error / step)
                    if move:
                        trim.set(ch, volts, multiplier,
                                 trim.get(ch, volts, multiplier) + move)
                        changed = True
            if not changed:
                break
            self._send_offsets(settings.ranges, self.adc_inputs, multiplier, force=False)
            self._sleep(0.01)
            self.capture(trigger)

    # Capture

    def arm(self, trigger: Trigger) -> None:
        """Set the edge trigger (if it changed) and start one frozen capture."""
        if self.settings is None:
            raise CaptureError("Call apply() before arm().")
        if trigger.source not in self.channels:
            raise SettingsError(f"Trigger source {trigger.source} is not an enabled channel.")
        center = min(255, max(0, round(trigger.level)))
        config = (trigger.source, bool(trigger.falling), center)
        if config != self._trigger_config:
            mask = (1 << self.lanes) - 1
            interleave = self.multiplier.bit_length() - 1
            discard = (8 // self.lanes).bit_length() - 1 - interleave
            self._cmd([0x12, 0, (mask << 2) | discard, 0, interleave,
                       self.channels.index(trigger.source)])
            self._cmd([0x11, 0, 0, int(bool(trigger.falling)), 0, 0])
            high, low = min(255, center + 3), max(0, center - 3)
            self._cmd([7, 0] + [high, high, low, low] * 4 + [center] * 8)
            self._trigger_config = config
        # Bit 0 enables the auto timeout. Bit 1 (rolling writes) stays 0 for a frozen capture.
        self._cmd([3, 0, int(bool(trigger.auto)), 0])
        self._armed = trigger

    def poll(self) -> Frame | None:
        """Check the armed capture. Return the frame when it is ready, else None."""
        if self._armed is None:
            raise CaptureError("Call arm() before poll().")
        self._cmd(CMD_STATUS)
        status = self.transport.bulk_read(512)[0]
        if not status & STATUS_READY:
            return None
        triggered = bool(status & STATUS_TRIGGERED)
        if not triggered and not self._armed.auto:
            self._armed = None
            raise CaptureError(f"Normal capture completed with no edge (status 0x{status:02X}).")
        self._cmd(CMD_ADDRESSES)
        trigger_addr, end_addr, phase = struct.unpack_from("<HHB", self.transport.bulk_read(512))
        length = self.depth * self.lanes
        start = start_address(trigger_addr, end_addr, length, triggered)
        index = None
        if triggered:
            after = capture_window(self.depth, self.lanes, self.rate)[1]
            index = trigger_index(trigger_addr, end_addr, start, phase, self.lanes, self.rate,
                                  after, self._armed.falling, self.multiplier)
            if not 0 <= index < self.depth:
                self._armed = None
                raise CaptureError(f"Trigger index {index} is outside the record.")
        data = self.read_frozen(start)
        self._armed = None
        return Frame(data, self.channels, self.rate, self.depth, triggered, index, start,
                     self.settings)

    def read_frozen(self, address: int) -> tuple[bytes, ...]:
        """Read the record that starts at a ring address. Split it into channels."""
        length = self.depth * self.lanes
        self._cmd(struct.pack("<BBH", 0x0E, 0, address))
        self._cmd([5, 0, 0, length // 512])
        self.transport.ping()
        data = self.transport.bulk_read(length)
        if len(data) != length:
            raise CaptureError(f"Incomplete record: {len(data)} of {length} bytes.")
        return tuple(bytes(data[i::self.lanes]) for i in range(len(self.channels)))

    def capture(self, trigger: Trigger, timeout: float = 3.0,
                interval: float = 0.006) -> Frame:
        """Arm, then poll until a frame is ready. Raise CaptureError after the timeout."""
        self.arm(trigger)
        deadline = self._clock() + timeout
        while True:
            frame = self.poll()
            if frame is not None:
                return frame
            if self._clock() >= deadline:
                self._armed = None
                raise CaptureError(f"No frame in {timeout} s.")
            self._sleep(interval)
