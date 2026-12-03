"""Device control of the Hantek 6254BD: front-end set-up, settings, trigger, and raw capture.

Adapted from bench_driver.py of hantek6254bd-mac (MIT, Michael Rong), which uses register
knowledge from libhantek6xx4 (BSD-2-Clause, Phil Vachon). See THIRD_PARTY_NOTICES.md.

A frame holds raw unsigned 8-bit ADC codes. Code 128 is the centre of the screen and one
division is 25 codes. Conversion to volts is not done here; the frame carries the volts factor
of each channel (stage 135).
"""

from __future__ import annotations

import math
import struct
import time
from dataclasses import dataclass, field
from typing import Callable

from ..usb.transport import CHIP_ADC, Transport, TransportError
from . import generator as gen
from .calibration import (
    AMPLITUDE_RANGE,
    AMPLITUDE_UNITY,
    EXTRA_GAIN_MIN,
    FINE_GAIN_LIMIT,
    FINE_GAIN_STEP,
    FULL_SCALE,
    FULL_SCALE_LIMIT,
    FULL_SCALE_STEP,
    AmplitudeTable,
    Calibration,
    CalibrationError,
    GainMatch,
    VoltsCal,
    ZeroTrim,
    branch_errors,
    fine_gain_writes,
    gain_packet,
    lane_order,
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

GAIN_CANDIDATES = {5: (0.05, 0.1, 0.02, 0.01), 7: (0.5, 1.0, 0.2), 9: (2.0, 5.0)}
"""Gain match: ranges to try for each range group. The range with the largest usable
amplitude (GAIN_USABLE divisions, no clipping) is used."""
GAIN_USABLE = (1.5, 8.0)
GAIN_MODES = ((1, 1e9), (2, 500e6))
GAIN_REFERENCE_RATE = 25e6
GAIN_WINDOW = (8e-6, 30e-6)
"""Seconds before and after the edge of the compensation signal that the gain match uses."""
GAIN_FRAMES = 8
"""Frames for one gain measurement. The offset DAC moves the zero over one code across the
frames (dither): at 25 MSa/s the codes have almost no noise."""
GAIN_PASSES = 3
INPUT_RATES = (25e6, 250e6)
"""4 ADC inputs: 25 MSa/s shows only the even branch of an input, 250 MSa/s both (stage 107)."""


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
    gains: tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0)
    """Volts factor of each channel (0-3) at its range: true volts / nominal volts."""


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
                 clock: Callable[[], float] = time.monotonic, zero_trim_path=None,
                 gain_match_path=None, volts_cal_path=None):
        self.transport = transport if transport is not None else Transport()
        self._sleep = sleep
        self._clock = clock
        self.zero_trim_path = zero_trim_path
        """File of the zero trim (see calibrate_zero()). None: no trim."""
        self.calibration: Calibration | None = None
        self.amplitude = AmplitudeTable.unity()
        self.zero_trim = ZeroTrim()
        self.gain_match_path = gain_match_path
        """File of the gain match (see calibrate_gain()). None: no match."""
        self.gain_match = GainMatch()
        self.volts_cal_path = volts_cal_path
        """File of the volts correction (stage 135). None: no correction."""
        self.volts_cal = VoltsCal()
        self.device_id = ""
        self.dds_scale = 1.0
        """Generator amplitude scale from EEPROM 0x15E0 (see generator.dds_scale())."""
        self.fpga_version: int | None = None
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
        self._fine = (0,) * 8
        self._fullscale = FULL_SCALE[4]
        self.generator: gen.GeneratorSettings | None = None
        """Last generator settings sent. None: not known (the output keeps its state when the
        application closes, and the start-up does not change it)."""
        self._wave_key = None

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
            self.dds_scale = gen.dds_scale(bytes(getattr(self.transport, "unknown_info", b"")
                                                 or b""))
            self.fpga_version = getattr(self.transport, "fpga_version", None)
            if self.zero_trim_path is not None:
                try:
                    self.zero_trim = ZeroTrim.load(self.zero_trim_path, self.device_id)
                except CalibrationError as exc:
                    raise CaptureError(str(exc)) from exc
            self.gain_match = GainMatch(self.device_id)
            if self.gain_match_path is not None:
                try:
                    self.gain_match = GainMatch.load(self.gain_match_path, self.device_id)
                except CalibrationError as exc:
                    raise CaptureError(str(exc)) from exc
            self.volts_cal = VoltsCal(device=self.device_id)
            if self.volts_cal_path is not None:
                try:
                    self.volts_cal = VoltsCal.load(self.volts_cal_path, self.device_id)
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

    # Signal generator (stage 120)

    def set_generator(self, settings: gen.GeneratorSettings) -> None:
        """Set the generator output. Sends only what changed since the last call: the
        parameters (frequency, amplitude, offset), the wave table (wave or duty), and on/off.
        The first call after open() sends all. With a generator trim in `volts_cal` (stage
        140) the parameters are the trimmed values; `self.generator` keeps the set values."""
        settings.validate()
        old = self.generator
        commands: list[bytes] = []
        if not settings.enabled:
            if old is None or old.enabled:
                commands.append(gen.cmd_on_off(False))
        else:
            if old is None or self._wave_key is None:
                commands.append(gen.cmd_control(0))
            if old is None or not old.enabled or (old.frequency, old.amplitude, old.offset,
                                                   old.wave) != (settings.frequency,
                                                                 settings.amplitude,
                                                                 settings.offset,
                                                                 settings.wave):
                commands.append(gen.cmd_parameters(settings, self.dds_scale,
                                                   self.volts_cal.generator))
            if settings.wave_key() != self._wave_key:
                commands += gen.cmd_download(gen.wave_points(*settings.wave_key()),
                                             self.fpga_version, self.dds_scale)
            if old is None or not old.enabled:
                commands.append(gen.cmd_on_off(True))
        for command in commands:
            self._cmd(command)
        if settings.enabled:
            self._wave_key = settings.wave_key()
        self.generator = settings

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
        """ADC mode and input select. Power down around the mode write (libhantek6xx4): without
        it the 2-input mode starts in one of two states with different branch errors (stage
        107). The power-down resets the gain control (0x33, fine gains off) and the full scale
        code, so write them after the power-up, and let _sync_adc_gain() write the fine gains
        again."""
        low, high = adc_mux(adc_inputs, order)
        clock = {4: 0x0204, 2: 0x0102, 1: 0x0001}[adc_inputs]
        self.adc(0x0F, 0x0200)
        self.adc(0x31, clock)
        self.adc(0x0F, 0)
        self.adc(0x33, 0x0003)
        self.adc(0x55, FULL_SCALE[adc_inputs])
        self._fullscale = FULL_SCALE[adc_inputs]
        self._fine = None
        self.adc(0x3A, low)
        self.adc(0x3B, high)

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
        # HMCAD1511 fine gain of the 8 branches, all 0 (stage 106).
        for register, value in fine_gain_writes(self._fine):
            self.adc(register, value)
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
        # cmd 0x10 sends the window as uint32 clock ticks (stage 150: a low rate gave
        # struct.error after the route and relay writes).
        if max(capture_window(settings.depth, lanes, rate)) > 0xFFFFFFFF:
            raise SettingsError(
                f"Rate {rate:g} Sa/s is too low for depth {settings.depth}: the capture window "
                "is more than 0xFFFFFFFF clock ticks.")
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
        # Three channels use four lanes. The fourth lane samples the channel that is not
        # enabled and the frame leaves it out. (hantek6254bd-mac repeats the last channel:
        # two ADC inputs on one channel make CH3 read 1 % high, stage 107.)
        order = lane_order(channels)
        old = self.settings
        # Until the last write is done the scope state is not known: a failure then makes the
        # next apply() send all (stage 150).
        self.settings = None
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
        self._sync_adc_gain(adc_inputs, channels, settings.ranges)
        self._send_offsets(settings.ranges, adc_inputs, multiplier, force=range_changed)
        gains = self.stream_gains(settings.ranges, adc_inputs, order, channels)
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

    def _sync_adc_gain(self, adc_inputs: int, channels, ranges, fullscale=None) -> None:
        """Write the HMCAD1511 full scale and fine gains of the gain match (stage 106)."""
        if fullscale is None:
            fullscale = self.gain_match.fullscale_code(channels, ranges, adc_inputs)
        if fullscale != self._fullscale:
            self.adc(0x55, fullscale)
            self._fullscale = fullscale
        fine = self.gain_match.codes(adc_inputs, channels)
        if fine != self._fine:
            for register, value in fine_gain_writes(fine):
                self.adc(register, value)
            self._fine = fine

    def stream_gains(self, ranges, adc_inputs: int, order, channels,
                     channel_gain: bool = True) -> tuple:
        """cmd 0x1E gains. A channel with a gain match: the rest that the shared full scale
        code, the second ADC input, and the extra factor leave, if it is EXTRA_GAIN_MIN or more
        (else x1). A channel without a match: the table ratio (stage 105). With
        channel_gain=False: all x1."""
        if adc_inputs == 4 or not channel_gain:
            return (AMPLITUDE_UNITY,) * 4
        used = self.gain_match.fullscale_code(channels, ranges, adc_inputs)
        gains = []
        for k, ch in enumerate(stream_channels(adc_inputs, order)):
            if self.gain_match.has(ch, adc_inputs):
                factor = self.gain_match.stream_factor(ch, ranges, adc_inputs, used,
                                                       second=adc_inputs == 2 and k >= 2)
                gains.append(AMPLITUDE_UNITY if abs(factor - 1) < EXTRA_GAIN_MIN
                             else round(AMPLITUDE_UNITY * factor))
            else:
                gains.append(self.amplitude.gain(ch, ranges[ch], adc_inputs))
        return tuple(gains)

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

    # Gain match

    def calibrate_gain(self, progress: Callable[[str], None] | None = None) -> GainMatch:
        """Measure the gain match with the probe compensation output on one or more inputs.

        Find the channels and range groups with a usable square wave. For 4 ADC inputs: put
        each signal channel on each ADC input that it can use and find the fine gain codes of
        the two branches that give the amplitude of the channel on input 0 (stage 107). For 1
        and 2 ADC inputs: find the full scale code of each channel and range group that gives
        the 25 MSa/s amplitude, then the fine gain code of each branch (a second signal channel
        gives the second ADC input). Check the result. Return the match and use it. Save it
        with GainMatch.save(). Raise CaptureError if no input has a usable signal.
        """
        report = progress or (lambda text: None)
        old = self.gain_match
        match = GainMatch(self.device_id)
        self.gain_match = match
        try:
            usable = self._scan_signals()
            found = {key: ranges[0] for key, ranges in usable.items()}
            if not found:
                raise CaptureError("No input has a usable square wave. Connect a probe to the "
                                   "compensation output (1.5 to 8 divisions at a range).")
            report("Signal found: " + ", ".join(
                f"CH{ch + 1} {v:g} V/div" for (ch, _), (v, _, _) in sorted(found.items())))
            self._match_inputs(match, usable, report)
            refs = {}
            for (ch, group), (volts, low, high) in sorted(found.items()):
                refs[(ch, group)] = self._phase_amplitudes(
                    ch, (ch,), GAIN_REFERENCE_RATE, volts, round((low + high) / 2)).mean()
            for adc_inputs, rate in GAIN_MODES:
                slopes = {}
                for (ch, group), (volts, low, high) in sorted(found.items()):
                    slopes[(ch, group)] = self._match_fullscale(
                        match, ch, group, adc_inputs, rate, volts, round((low + high) / 2),
                        refs[(ch, group)])
                self._match_branches(match, adc_inputs, rate, found, report)
                # The branch codes move the mean a little, and the fit is a line: refine.
                for (ch, group), (volts, low, high) in sorted(found.items()):
                    self._refine_fullscale(match, ch, group, adc_inputs, rate, volts,
                                           round((low + high) / 2), refs[(ch, group)],
                                           slopes[(ch, group)])
            for (ch, group), (volts, low, high) in sorted(found.items()):
                level = round((low + high) / 2)
                for adc_inputs, rate in GAIN_MODES:
                    p = self._phase_amplitudes(ch, (ch,), rate, volts, level)
                    match.residual[(ch, group, adc_inputs)] = (
                        (p.mean() / refs[(ch, group)] - 1) * 100, p.max() - p.min())
                report(f"CH{ch + 1} {volts:g} V/div: " + ", ".join(
                    f"{rate / 1e6:g} MSa/s {match.residual[(ch, group, n)][0]:+.2f} %, "
                    f"full scale {match.fullscale[(ch, group, n)]}, core spread "
                    f"{match.residual[(ch, group, n)][1]:.2f} codes"
                    for n, rate in GAIN_MODES))
        except BaseException:
            self.gain_match = old
            self.settings = None
            raise
        self.settings = None
        return match

    def _scan_signals(self) -> dict:
        """Return {(channel, group): [(volts per div, low code, high code), ...]} of the usable
        ranges, the largest amplitude first."""
        usable = {}
        for group, candidates in GAIN_CANDIDATES.items():
            for volts in candidates:
                self.apply(Settings((volts,) * 4, ("DC",) * 4, 1e6, 4096, (0, 1, 2, 3)))
                trigger = Trigger(source=0, auto=True)
                self.capture(trigger)
                frames = [self.capture(trigger) for _ in range(2)]
                for ch in range(4):
                    data = sorted(b"".join(f.data[ch] for f in frames))
                    low, high = data[len(data) // 20], data[len(data) * 19 // 20]
                    near = sum(1 for c in data if abs(c - low) <= 3 or abs(c - high) <= 3)
                    divisions = (high - low) / 25
                    if (data[0] > 0 and data[-1] < 255 and near > 0.8 * len(data)
                            and GAIN_USABLE[0] <= divisions <= GAIN_USABLE[1]):
                        usable.setdefault((ch, group), []).append((volts, low, high))
        for ranges in usable.values():
            ranges.sort(key=lambda r: r[1] - r[2])
        return usable

    def _match_inputs(self, match, usable, report) -> None:
        """4 ADC inputs: fine gain codes [even, odd] of each signal channel on each ADC input
        it can use (input k needs k enabled channels below it). The target is the amplitude of
        the channel alone (input 0, even branch). The codes are the mean over the usable
        ranges (the error changes with the ADC coarse gain by up to 0.2 %)."""
        channels = sorted({ch for ch, _ in usable})
        for ch in channels:
            ranges = [(v, round((lo + hi) / 2)) for (c, _), rs in sorted(usable.items())
                      if c == ch for v, lo, hi in rs]
            refs = {v: self._phase_amplitudes(ch, (ch,), INPUT_RATES[0], v, level,
                                              channel_gain=False).mean() for v, level in ranges}
            for k in range(min(ch, 3) + 1):
                chans = tuple(range(k)) + (ch,)
                codes = match.inputs[(ch, k)] = [0, 0]
                for _ in range(GAIN_PASSES):
                    even, odd = self._input_errors(ch, chans, k, ranges, refs)
                    if k:
                        codes[0] = self._clamp_fine(codes[0] - round(even / FINE_GAIN_STEP))
                    codes[1] = self._clamp_fine(codes[1] - round(odd / FINE_GAIN_STEP))
                    if max(abs(even), abs(odd)) < 0.001:
                        break
            for k in range(min(ch, 3) + 1):
                chans = tuple(range(k)) + (ch,)
                errors, spreads = [], []
                for v, level in ranges:
                    a = self._phase_amplitudes(ch, chans, INPUT_RATES[0], v, level,
                                               channel_gain=False).mean()
                    p = self._phase_amplitudes(ch, chans, INPUT_RATES[1], v, level,
                                               channel_gain=False)
                    errors.append((a / refs[v] - 1) * 100)
                    spreads.append(p.max() - p.min())
                worst = max(errors, key=abs)
                match.input_residual[(ch, k)] = (worst, max(spreads))
            report(f"CH{ch + 1} 4 ADC inputs: " + ", ".join(
                f"input {k + 1} codes {match.inputs[(ch, k)]} "
                f"{match.input_residual[(ch, k)][0]:+.2f} %, core spread "
                f"{match.input_residual[(ch, k)][1]:.2f} codes" for k in range(min(ch, 3) + 1)))

    def _input_errors(self, ch, chans, k, ranges, refs) -> tuple[float, float]:
        """Mean relative errors of the even and odd branch of channel `ch` on input `k`."""
        even, odd = [], []
        for v, level in ranges:
            a = self._phase_amplitudes(ch, chans, INPUT_RATES[0], v, level,
                                       channel_gain=False).mean()
            p = self._phase_amplitudes(ch, chans, INPUT_RATES[1], v, level, channel_gain=False)
            e = a / refs[v] - 1 if k else 0.0
            even.append(e)
            odd.append(p[1::2].mean() / p[0::2].mean() * (1 + e) - 1)
        return sum(even) / len(even), sum(odd) / len(odd)

    @staticmethod
    def _clamp_fine(code: int) -> int:
        return max(FINE_GAIN_LIMIT[0], min(FINE_GAIN_LIMIT[1], code))

    def _find_signals(self) -> dict:
        """Return {(channel, group): (volts per div, low code, high code)} of usable signals."""
        return {key: ranges[0] for key, ranges in self._scan_signals().items()}

    def _match_fullscale(self, match, ch, group, adc_inputs, rate, volts, level, ref) -> float:
        """Full scale code from two points (the default, and 10 codes below)."""
        default = FULL_SCALE[adc_inputs]
        a0 = self._phase_amplitudes(ch, (ch,), rate, volts, level, channel_gain=False,
                                    fullscale=default).mean()
        a1 = self._phase_amplitudes(ch, (ch,), rate, volts, level, channel_gain=False,
                                    fullscale=default - 10).mean()
        per_code = (a1 / a0 - 1) / 10 or FULL_SCALE_STEP
        wanted = default - (ref / a0 - 1) / per_code
        code = max(FULL_SCALE_LIMIT[0], min(FULL_SCALE_LIMIT[1], round(wanted)))
        match.fullscale[(ch, group, adc_inputs)] = code
        match.extra.pop((ch, group, adc_inputs), None)
        return per_code

    def _refine_fullscale(self, match, ch, group, adc_inputs, rate, volts, level, ref,
                          per_code) -> None:
        """One more step from the code of the fit, then the extra factor for a rest that the
        code limits leave."""
        key = (ch, group, adc_inputs)
        amp = self._phase_amplitudes(ch, (ch,), rate, volts, level, channel_gain=False,
                                     fullscale=match.fullscale[key]).mean()
        wanted = match.fullscale[key] - (ref / amp - 1) / per_code
        code = max(FULL_SCALE_LIMIT[0], min(FULL_SCALE_LIMIT[1], round(wanted)))
        if code != match.fullscale[key]:
            match.fullscale[key] = code
            amp = self._phase_amplitudes(ch, (ch,), rate, volts, level, channel_gain=False,
                                         fullscale=code).mean()
        if abs(ref / amp - 1) >= EXTRA_GAIN_MIN:
            match.extra[key] = ref / amp

    def _match_branches(self, match, adc_inputs, rate, found, report) -> None:
        keys = sorted(found, key=lambda k: (k[1] != 7, k))
        a, group = keys[0]
        volts, low, high = found[(a, group)]
        second = [ch for (ch, g) in found if g == group and ch > a]
        match.branch[adc_inputs] = [0] * 8
        for _ in range(GAIN_PASSES):
            # The branches belong to the ADC: use the mean of all signal channels of the group.
            deviation = {0: [0.0] * 8}
            firsts = [a] + second
            for ch in firsts:
                _, low_c, high_c = found[(ch, group)]
                p = self._phase_amplitudes(ch, (ch,), rate, volts, round((low_c + high_c) / 2),
                                           channel_gain=False)
                deviation[0] = [d + (v / p.mean() - 1) / len(firsts)
                                for d, v in zip(deviation[0], p)]
            if adc_inputs == 2 and second:
                b = second[0]
                _, low_b, high_b = found[(b, group)]
                p = self._phase_amplitudes(b, (a, b), rate, volts, round((low_b + high_b) / 2),
                                           channel_gain=False, source=a)
                deviation[1] = list(p / p.mean() - 1)
            errors = branch_errors(adc_inputs, deviation)
            codes = match.branch[adc_inputs]
            for k in range(8):
                codes[k] = max(FINE_GAIN_LIMIT[0], min(FINE_GAIN_LIMIT[1],
                               codes[k] - round(errors[k] / FINE_GAIN_STEP)))
            if max(map(abs, errors)) < 0.001:
                break
        if adc_inputs == 2 and second:
            b = second[0]
            _, low_b, high_b = found[(b, group)]
            level = round((low_b + high_b) / 2)
            code = match.fullscale[(b, group, 2)]
            alone = self._phase_amplitudes(b, (b,), rate, volts, level, channel_gain=False,
                                           fullscale=code).mean()
            paired = self._phase_amplitudes(b, (a, b), rate, volts, level, channel_gain=False,
                                            source=a, fullscale=code).mean()
            match.second = alone / paired
            report(f"{rate / 1e6:g} MSa/s second ADC input factor {match.second:.4f}")
        report(f"{rate / 1e6:g} MSa/s branch codes {match.branch[adc_inputs]}")

    def _phase_amplitudes(self, ch: int, chans, rate: float, volts: float, level: int,
                          channel_gain: bool = True, source: int | None = None,
                          fullscale: int | None = None):
        """Amplitude in codes of each sample phase (index mod 8) of channel `ch`, measured
        GAIN_WINDOW from the rising edges, with the offset DAC dither over one code.
        `fullscale` replaces the register 0x55 code of the gain match."""
        import numpy as np

        chans = tuple(chans)
        depth = depths_for(lane_count(chans))[-1]
        self.apply(Settings((volts,) * 4, ("DC",) * 4, rate, depth, chans))
        # apply() sends nothing for the same settings, so write the gain values here.
        self._sync_adc_gain(self.adc_inputs, chans, self.settings.ranges, fullscale)
        order = lane_order(chans)
        gains = self.stream_gains(self.settings.ranges, self.adc_inputs, order, chans,
                                  channel_gain)
        if gains != self._gains:
            self._cmd(gain_packet(gains))
            self._gains = gains
        trigger = Trigger(source=ch if source is None else source, level=level, auto=False)
        a, b = (round(t * self.rate) for t in GAIN_WINDOW)
        step = self.calibration.codes_per_step(ch, volts, self.adc_inputs)
        base = self._dacs[ch]
        high, low, count = np.zeros(8), np.zeros(8), 0
        self.capture(trigger)
        try:
            for j in range(GAIN_FRAMES):
                self._cmd(struct.pack("<BBH", OFFSET_COMMAND[ch], 0,
                                      min(0xFFFF, max(0, base + round((j / GAIN_FRAMES - 0.5)
                                                                      / step)))))
                frame = self.capture(trigger)
                x = np.frombuffer(frame.data[frame.channels.index(ch)], np.uint8).astype(float)
                t = frame.trigger_index
                if t is None or t - b < 0 or t + b > x.size:
                    continue
                h, lo = x[t + a:t + b], x[t - b:t - a]
                if h.mean() <= lo.mean():
                    continue  # A falling edge: not usable.
                for phase in range(8):
                    high[phase] += h[(phase - (t + a)) % 8::8].mean()
                    low[phase] += lo[(phase - (t - b)) % 8::8].mean()
                count += 1
        finally:
            self._cmd(struct.pack("<BBH", OFFSET_COMMAND[ch], 0, base))
        if count < GAIN_FRAMES // 2:
            raise CaptureError(f"CH{ch + 1}: too few frames with a rising edge at "
                               f"{rate / 1e6:g} MSa/s.")
        return (high - low) / count

    # Capture

    def arm(self, trigger: Trigger) -> None:
        """Set the edge trigger (if it changed) and start one frozen capture."""
        if self.settings is None:
            raise CaptureError("Call apply() before arm().")
        if trigger.source not in self.channels:
            raise SettingsError(f"Trigger source {trigger.source} is not an enabled channel.")
        # The level is a code of the nominal scale. Send the code whose corrected volts are
        # the same (stage 135).
        factor = self.volts_cal.factor(trigger.source, self.settings.ranges[trigger.source])
        center = min(255, max(0, round(128 + (trigger.level - 128) / factor)))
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
        reply = self.transport.bulk_read(512)
        # From here an exception leaves the capture not armed; only "not ready" keeps it.
        armed, self._armed = self._armed, None
        if len(reply) < 1:
            raise CaptureError(f"Short status reply: {len(reply)} bytes")
        status = reply[0]
        if not status & STATUS_READY:
            self._armed = armed
            return None
        triggered = bool(status & STATUS_TRIGGERED)
        if not triggered and not armed.auto:
            raise CaptureError(f"Normal capture completed with no edge (status 0x{status:02X}).")
        self._cmd(CMD_ADDRESSES)
        reply = self.transport.bulk_read(512)
        if len(reply) < 5:
            raise CaptureError(f"Short address reply: {len(reply)} bytes")
        trigger_addr, end_addr, phase = struct.unpack_from("<HHB", reply)
        length = self.depth * self.lanes
        start = start_address(trigger_addr, end_addr, length, triggered)
        index = None
        if triggered:
            after = capture_window(self.depth, self.lanes, self.rate)[1]
            index = trigger_index(trigger_addr, end_addr, start, phase, self.lanes, self.rate,
                                  after, armed.falling, self.multiplier)
            if not 0 <= index < self.depth:
                raise CaptureError(f"Trigger index {index} is outside the record.")
        data = self.read_frozen(start)
        return Frame(data, self.channels, self.rate, self.depth, triggered, index, start,
                     self.settings, self.volts_cal.gains(self.settings.ranges))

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
