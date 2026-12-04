"""Device control of the Hantek 6254BD: front-end set-up, settings, trigger, and raw capture.

Adapted from bench_driver.py of hantek6254bd-mac (MIT, Michael Rong), which uses register
knowledge from libhantek6xx4 (BSD-2-Clause, Phil Vachon). See THIRD_PARTY_NOTICES.md.

A frame holds raw unsigned 8-bit ADC codes. Code 128 is the centre of the screen and one
division is 25 codes. Conversion to volts is not done here; the frame carries the volts factor
of each channel (stage 135).
"""

from __future__ import annotations

import struct
import time
from dataclasses import dataclass, field
from typing import Callable

from ..usb.transport import CHIP_ADC, Transport, TransportError
from . import generator as gen
from .calibration import (
    AMPLITUDE_UNITY,
    EXTRA_GAIN_MIN,
    FULL_SCALE,
    AmplitudeTable,
    Calibration,
    CalibrationError,
    GainMatch,
    VoltsCal,
    ZeroTrim,
    fine_gain_writes,
    clip_codes,
    gain_packet,
    lane_order,
    stream_channels,
)
from .frontend import (
    ADC_DELAY,
    DEFAULT_OFFSETS,
    OFFSET_COMMAND,
    RELAY_DELAY,
    RELAY_KEEP_MASK,
    RELAY_SETTLE,
    adc_mux,
    gain_register,
    relay_bits,
)
from .record import (
    CMD_ADDRESSES,
    CMD_STATUS,
    STATUS_READY,
    STATUS_TRIGGERED,
    start_address,
    trigger_index,
)
from .timing import (
    CLOCK,
    RANGES,
    capture_window,
    depths_for,
    lane_count,
    sampling_clock,
)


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
    settings: Settings | None = field(repr=False, default=None)
    gains: tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0)
    """Volts factor of each channel (0-3) at its range: true volts / nominal volts."""
    clip_codes: tuple[tuple[int, int], ...] = ((0, 255),) * 4
    """Codes of a saturated ADC for each channel (0-3): (low, high). (0, 255) at stream gain
    1024; inside that range at a cmd 0x1E gain below 1024 (stage 250, G-19)."""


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
            raw_id = bytes(self.transport.id_string or b"")
            self.device_id = " ".join("".join(chr(b) if 32 <= b < 127 else " "
                                              for b in raw_id).split())
            self.dds_scale = gen.dds_scale(bytes(self.transport.unknown_info or b""))
            self.fpga_version = self.transport.fpga_version
            self._load_user_files()
            self._reset_state()
            self.initialize_frontend()
        except BaseException:
            self.close()
            raise

    def _load_user_files(self) -> None:
        """Load the zero trim, gain match and volts correction of this device. No path: an
        empty one. A damaged file raises CalibrationFileError (not a TransportError): the user
        must fix the file, so the GUI does not try again (stage 160)."""
        for name, kind in (("zero_trim", ZeroTrim), ("gain_match", GainMatch),
                           ("volts_cal", VoltsCal)):
            setattr(self, name, kind(device=self.device_id))
            file = getattr(self, name + "_path")
            if file is not None:
                setattr(self, name, kind.load(file, self.device_id))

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

    # Calibration (stage 190: the procedures are in autocal.py)

    def calibrate_zero(self, progress: Callable[[str], None] | None = None,
                       channels=(0, 1, 2, 3)) -> ZeroTrim:
        """Measure the zero trim with the inputs of `channels` open. Return it and use it.
        See autocal.calibrate_zero()."""
        from . import autocal

        return autocal.calibrate_zero(self, progress, channels)

    def calibrate_gain(self, progress: Callable[[str], None] | None = None) -> GainMatch:
        """Measure the gain match with the probe compensation output on one or more inputs.
        Return it and use it. See autocal.calibrate_gain()."""
        from . import autocal

        return autocal.calibrate_gain(self, progress)

    def _match_fullscale(self, match, ch, group, adc_inputs, rate, volts, level, ref) -> float:
        from . import autocal

        return autocal._match_fullscale(self, match, ch, group, adc_inputs, rate, volts, level,
                                        ref)

    def _phase_amplitudes(self, ch: int, chans, rate: float, volts: float, level: int,
                          channel_gain: bool = True, source: int | None = None,
                          fullscale: int | None = None):
        """Amplitude in codes of each sample phase of channel `ch` (the instruments use it).
        See autocal.phase_amplitudes()."""
        from . import autocal

        return autocal.phase_amplitudes(self, ch, chans, rate, volts, level, channel_gain,
                                        source, fullscale)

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
        limits = clip_codes(self._gains,
                            stream_channels(self.adc_inputs, lane_order(self.channels)))
        return Frame(data, self.channels, self.rate, self.depth, triggered, index, start,
                     self.settings, self.volts_cal.gains(self.settings.ranges), limits)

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
