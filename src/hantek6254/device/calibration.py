"""Calibration data of the Hantek 6254BD.

This module holds six kinds of calibration data:

1. The factory table (EEPROM, read only): the DAC offset that puts 0 V at code 128.
2. The amplitude table (EEPROM 0x1B00, read only, stage 105): the cmd 0x1E gains.
3. The gain match (stage 106, 107): full scale and fine gain codes of the HMCAD1511.
4. The zero trim (stage 105): DAC steps to add to the factory offset.
5. The volts correction (stage 135): true volts / nominal volts by channel and range.
6. The generator trim (stage 140): offset, amplitude and frequency gains of Gen Out.

Items 3-6 belong to one unit. The user measures them, and they are in three files in
%LOCALAPPDATA%\\hantek6254: `gain-match.json` (3), `zero-trim.json` (4), and `volts-cal.json`
(5 and 6). The three classes save with one atomic write and load with one policy (stage 150):
a missing file or a file of another scope gives an empty object; a damaged file raises
CalibrationFileError.

The factory table is 577 little-endian uint16 words. Word 576 is the signature 0xFBCF. Words 0 to 575
are 4 channels x 12 volts-per-division blocks x 12 words. Only the blocks at word 60 (ranges up
to 0.1 V/div), 96 (up to 1 V/div), and 132 (above 1 V/div) are used. In a block, words 0-1, 2-3,
and 4-5 are a pair for 1, 2, and 4 ADC inputs. The midpoint of a pair is the DAC offset that
puts 0 V at code 128. The table holds no gain correction.

Layout from hantek6254bd-mac and libhantek6xx4 (see THIRD_PARTY_NOTICES.md).
"""

from __future__ import annotations

import json
import math
import os
import struct
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .timing import RANGES

WORDS = 577
SIZE = WORDS * 2
SIGNATURE = 0xFBCF
CHANNEL_WORDS = 144
BLOCKS = (60, 96, 132)
PAIR_OFFSET = {1: 0, 2: 2, 4: 4}
UNSET = 0xFFFF


class CalibrationError(ValueError):
    """The calibration table is not valid."""


class CalibrationFileError(CalibrationError):
    """A calibration file of the user is damaged. `path` is the file."""

    def __init__(self, message: str, path: Path):
        super().__init__(message)
        self.path = path


def _is_channel(ch) -> bool:
    """True for a channel field of a calibration file: an int from 0 to 3 (not 1.0 or true)."""
    return type(ch) is int and 0 <= ch <= 3


def _json_object(text: str) -> dict:
    data = json.loads(text)
    if not isinstance(data, dict):
        raise CalibrationError(f"The file holds a JSON {type(data).__name__}, not an object.")
    return data


def _atomic_write(path, text: str) -> None:
    """Write `text` to a temporary file in the same folder, then replace `path`. A failure
    leaves the old file as it was and no temporary file (the pattern of Record.save())."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class _UnitFile:
    """Save and load policy of the per-unit calibration files (stage 150)."""

    KIND = ""
    """Name in the error message, for example "Zero trim"."""
    device: str

    def to_json(self) -> str:
        raise NotImplementedError

    @classmethod
    def from_json(cls, text: str):
        raise NotImplementedError

    def save(self, path) -> None:
        _atomic_write(path, self.to_json())

    @classmethod
    def load(cls, path, device: str):
        """Load the data of `device`. A missing file or a file of another scope gives an empty
        object. A damaged file raises CalibrationFileError."""
        path = Path(path)
        if not path.is_file():
            return cls(device=device)
        try:
            data = cls.from_json(path.read_text(encoding="utf-8"))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise CalibrationFileError(f"{cls.KIND} file {path} is damaged: {exc}", path) from exc
        return data if data.device == device else cls(device=device)


def block_start(volts_per_div: float) -> int:
    return 60 if volts_per_div <= 0.1 else 96 if volts_per_div <= 1 else 132


@dataclass(frozen=True)
class Calibration:
    words: tuple[int, ...]

    def __post_init__(self):
        if len(self.words) != WORDS:
            raise CalibrationError(f"Calibration table has {len(self.words)} words, not {WORDS}.")
        if self.words[-1] != SIGNATURE:
            raise CalibrationError(
                f"Calibration table signature is 0x{self.words[-1]:04X}, not 0x{SIGNATURE:04X}.")

    @classmethod
    def from_bytes(cls, data: bytes) -> "Calibration":
        if len(data) != SIZE:
            raise CalibrationError(f"Calibration table is {len(data)} bytes, not {SIZE}.")
        return cls(struct.unpack(f"<{WORDS}H", data))

    @classmethod
    def uniform(cls, midpoint: int = 0x8000) -> "Calibration":
        """A table with the same midpoint everywhere. For the simulated device and tests."""
        return cls((midpoint,) * (WORDS - 1) + (SIGNATURE,))

    def to_bytes(self) -> bytes:
        return struct.pack(f"<{WORDS}H", *self.words)

    def pair_index(self, channel: int, volts_per_div: float, adc_inputs: int) -> int:
        if channel not in range(4):
            raise CalibrationError(f"Invalid channel {channel}. Use 0 to 3.")
        if adc_inputs not in PAIR_OFFSET:
            raise CalibrationError(f"Invalid ADC input count {adc_inputs}. Use 1, 2, or 4.")
        return channel * CHANNEL_WORDS + block_start(volts_per_div) + PAIR_OFFSET[adc_inputs]

    def midpoint(self, channel: int, volts_per_div: float, adc_inputs: int) -> int:
        """DAC offset that puts 0 V at code 128."""
        base = self.pair_index(channel, volts_per_div, adc_inputs)
        return round((self.words[base] + self.words[base + 1]) / 2)

    def missing(self) -> list[int]:
        """Indexes of the used words that are unset (0xFFFF)."""
        used = [ch * CHANNEL_WORDS + block + k
                for ch in range(4) for block in BLOCKS for k in range(6)]
        return [i for i in used if self.words[i] == UNSET]

    def codes_per_step(self, channel: int, volts_per_div: float, adc_inputs: int) -> float:
        """Approximate change of the zero code for one DAC step (positive: the code goes up).

        The pair spans codes 0 to 255 at the base range of its block. The span on the scope is
        DAC_SPAN_FACTOR of that (stage 105). Use this value only as the first step of a search.
        """
        base = self.pair_index(channel, volts_per_div, adc_inputs)
        span = abs(self.words[base + 1] - self.words[base]) or 1
        ratio = RANGE_RATIO[RANGES.index(volts_per_div)]
        return DAC_SPAN_FACTOR * 255 / span * ratio


# Amplitude table (EEPROM 0x1B00), stage 105. The vendor SDK reads it (dsoHTRDAmpCali) and
# sends it with cmd 0x1E. The product does not use the SDK; the layout was read from its x86
# code for interoperability.

AMPLITUDE_WORDS = 289
AMPLITUDE_SIZE = AMPLITUDE_WORDS * 2
AMPLITUDE_SIGNATURE = 0xFACF
AMPLITUDE_UNITY = 1024
AMPLITUDE_LIMIT = 180
"""The vendor SDK replaces a word that is more than this from 1024 with 1024."""
AMPLITUDE_RANGE = (5, 5, 5, 5, 5, 5, 7, 7, 7, 9, 9, 9)
"""Table entry for each range index. Only the entries 5, 7, and 9 hold data."""
AMPLITUDE_MODE = {1: 0, 2: 1, 4: 2}

RANGE_RATIO = (50, 20, 10, 5, 2, 1, 5, 2, 1, 5, 2, 1)
"""Gain of each range against the base range of its block (libhantek6xx4 scale table)."""
DAC_SPAN_FACTOR = 0.8
"""Measured codes per DAC step / pair prediction: 0.77 to 0.84 (stage 105, CH3 and CH4)."""


@dataclass(frozen=True)
class AmplitudeTable:
    """Gain of each channel, range, and ADC input count, in units of 1/1024."""

    words: tuple[int, ...]
    valid: bool = True

    @classmethod
    def from_bytes(cls, data: bytes) -> "AmplitudeTable":
        """Parse the table. A bad size or signature gives the unity table (valid=False)."""
        if len(data) != AMPLITUDE_SIZE:
            return cls.unity()
        words = struct.unpack(f"<{AMPLITUDE_WORDS}H", data)
        if words[-1] != AMPLITUDE_SIGNATURE:
            return cls.unity()
        return cls(words)

    @classmethod
    def unity(cls) -> "AmplitudeTable":
        return cls((AMPLITUDE_UNITY,) * (AMPLITUDE_WORDS - 1) + (AMPLITUDE_SIGNATURE,), False)

    def raw(self, channel: int, volts_per_div: float, adc_inputs: int) -> int:
        """Table word as the vendor SDK uses it."""
        entry = AMPLITUDE_RANGE[RANGES.index(volts_per_div)]
        word = self.words[(channel * 12 + entry) * 6 + AMPLITUDE_MODE[adc_inputs]]
        return word if abs(word - AMPLITUDE_UNITY) <= AMPLITUDE_LIMIT else AMPLITUDE_UNITY

    def gain(self, channel: int, volts_per_div: float, adc_inputs: int) -> int:
        """Gain for cmd 0x1E: the table word of the ADC input count divided by the word of
        4 ADC inputs. With 4 ADC inputs the gain is 1024 (decisions.md §70)."""
        if adc_inputs == 4:
            return AMPLITUDE_UNITY
        four = self.raw(channel, volts_per_div, 4)
        return round(AMPLITUDE_UNITY * self.raw(channel, volts_per_div, adc_inputs) / four)


def stream_channels(adc_inputs: int, order: tuple[int, ...]) -> tuple[int, ...]:
    """Channel in each of the 4 FPGA data streams that the cmd 0x1E gains apply to (stage 105).

    4 ADC inputs: stream k is lane k. 2 ADC inputs: streams 0 and 1 hold the first input,
    2 and 3 the second. 1 ADC input: all streams hold the one channel (interleaved samples).
    """
    if adc_inputs == 4:
        return tuple(order[:4])
    if adc_inputs == 2:
        return (order[0], order[0], order[1], order[1])
    return (order[0],) * 4


def gain_offset(gain: int, zero: int = 128) -> int:
    """cmd 0x1E offset of one stream, in 1/1024 code, signed. 0 at gain 1024."""
    if gain == AMPLITUDE_UNITY:
        return 0
    return math.floor(((1 - gain / AMPLITUDE_UNITY) * zero + 0.5) * 1024 + 0.5)


def gain_packet(gains, zero: int = 128) -> bytes:
    """cmd 0x1E: 4 stream gains (1024 = x1), then 4 offsets that keep `zero` in place.

    The FPGA truncates after the multiply. The offset adds half a code to round. The vendor
    SDK does not add it (the zero then moves down by up to 1 code).
    """
    offsets = [gain_offset(g, zero) & 0x1FFFFFF for g in gains]
    return struct.pack("<H4H4I", 0x1E, *gains, *offsets)


CODE_LIMITS = (0, 255)
"""Limit codes of a stream at gain 1024: the ADC codes 0 and 255."""


def limit_codes(gain: int, zero: int = 128) -> tuple[int, int]:
    """The codes that a saturated ADC (code 0 and code 255) gives after cmd 0x1E (stage 250).

    The FPGA gives floor((code x gain + offset) / 1024) and clamps the result to 0-255. At a
    gain of 1024 or more the limits are 0 and 255. Below 1024 they are inside that range:
    gain 1000 gives 3 and 252, gain 960 gives 8 and 247 (measured, decisions.md §190).
    """
    offset = gain_offset(gain, zero)
    low, high = ((code * gain + offset) // 1024 for code in CODE_LIMITS)
    return max(0, min(255, low)), max(0, min(255, high))


def clip_codes(gains, streams) -> tuple[tuple[int, int], ...]:
    """Limit codes of each channel 0-3 for the 4 stream gains and the channel of each stream
    (stream_channels()). A channel in two or more streams gets the highest low limit and the
    lowest high limit. A channel in no stream gets CODE_LIMITS."""
    pairs = []
    for ch in range(4):
        limits = [limit_codes(g) for g, stream in zip(gains, streams) if stream == ch]
        pairs.append((max(low for low, _ in limits), min(high for _, high in limits))
                     if limits else CODE_LIMITS)
    return tuple(pairs)


# Gain match (stage 106). Against 4 ADC inputs, a channel reads up to 7 % low at 1 GSa/s (1 ADC
# input) and up to 2 % off at 500 MSa/s (2 ADC inputs), and the 8 HMCAD1511 branches differ by up
# to 1 %. The match holds, for 1 and 2 ADC inputs: the full scale code (register 0x55) of each
# channel and range group, and a fine gain code for each branch (registers 0x34-0x37). Both act
# before the 8-bit codes. The cmd 0x1E multiply acts on the 8-bit codes and truncates: a gain
# within 0.8 % of x1 changes no code (stage 106). It is used only for a rest that 0x55 cannot
# reach. The user measures the match with the probe compensation output.
# Stage 107: with 4 ADC inputs, inputs 2-4 read 0.2-0.9 % above input 1, and the odd branch of
# an input differs from the even branch by up to 0.5 %. The match holds fine gain codes for
# each channel on each ADC input.

BRANCH_PHASES = {
    1: {1: (0,), 2: (2,), 3: (5,), 4: (7,), 5: (3,), 6: (1,), 7: (6,), 8: (4,)},
    2: {1: (0, 4), 2: (2, 6), 3: (1, 5), 4: (3, 7), 5: (0, 4), 6: (2, 6), 7: (1, 5), 8: (3, 7)},
    4: {b: (0, 2, 4, 6) if b % 2 else (1, 3, 5, 7) for b in range(1, 9)},
}
"""Sample phases (index mod 8 in the record of a channel) of each branch at the full rate of the
mode. Measured in stage 106 and 107. With 2 ADC inputs, branches 1-4 sample the first input and
5-8 the second. With 4 ADC inputs, branches 2k+1 and 2k+2 sample input k (0-3); at 250 MSa/s
they give the even and odd samples, at 125 MSa/s and less only branch 2k+1 is in the record."""
FINE_GAIN_STEP = 0.000118
"""Gain change for one fine gain step (stage 106: 0.50-0.62 % for 48 steps)."""
FINE_GAIN_LIMIT = (-64, 63)
FULL_SCALE = {1: 25, 2: 48, 4: 63}
"""Default HMCAD1511 full scale code (register 0x55) for 1, 2, 4 ADC inputs."""
FULL_SCALE_LIMIT = (0, 63)
FULL_SCALE_STEP = 0.0024
"""Gain decrease for one full scale code up (stage 106: 0.23-0.26 % per code)."""
EXTRA_GAIN_MIN = 0.008
"""A rest smaller than this is not sent with cmd 0x1E (it changes no code)."""
GAIN_MATCH_VERSION = 3
GAIN_MATCH_VERSIONS = (2, 3)
"""Versions that load. Version 2 (stage 106) has no 4-input codes."""
GAIN_GROUPS = (5, 7, 9)


def branch_input(adc_inputs: int, branch: int) -> int:
    """ADC input (0-3) that a branch samples. With 1 ADC input all branches sample input 0."""
    if adc_inputs == 4:
        return (branch - 1) // 2
    return 1 if adc_inputs == 2 and branch > 4 else 0


def lane_order(channels) -> tuple[int, ...]:
    """Channel on each ADC input and lane: the enabled channels, then the other channels."""
    channels = tuple(channels)
    return channels + tuple(ch for ch in range(4) if ch not in channels)


def fine_gain_writes(codes) -> list[tuple[int, int]]:
    """HMCAD1511 (register, value) writes for 8 fine gain codes (7-bit two's complement)."""
    codes = [max(FINE_GAIN_LIMIT[0], min(FINE_GAIN_LIMIT[1], int(c))) & 0x7F for c in codes]
    return [(0x34 + k, codes[2 * k] | codes[2 * k + 1] << 8) for k in range(4)]


def branch_errors(adc_inputs: int, deviation) -> list[float]:
    """Relative error of each branch. `deviation` maps the ADC input (0 or 1) to the relative
    errors of the 8 sample phases. A branch of an input that is not in `deviation` gives 0."""
    errors = []
    for b in range(1, 9):
        source = deviation.get(branch_input(adc_inputs, b))
        phases = BRANCH_PHASES[adc_inputs][b]
        errors.append(sum(source[p] for p in phases) / len(phases) if source else 0.0)
    return errors


class GainMatch(_UnitFile):
    """Measured gain corrections for 1 and 2 ADC inputs (stage 106) and 4 ADC inputs (stage
    107)."""

    KIND = "Gain match"

    def __init__(self, device: str = ""):
        self.device = device
        self.branch: dict[int, list[int]] = {}
        """Fine gain code of branches 1-8, by ADC input count (1 or 2)."""
        self.inputs: dict[tuple[int, int], list[int]] = {}
        """4 ADC inputs: fine gain codes [even branch, odd branch] by (channel, ADC input 0-3).
        The even branch of input 0 is the reference and stays 0."""
        self.fullscale: dict[tuple[int, int, int], int] = {}
        """Full scale code by (channel, range group 5, 7, or 9, ADC input count)."""
        self.extra: dict[tuple[int, int, int], float] = {}
        """cmd 0x1E factor for a rest that the full scale code cannot reach. Same key."""
        self.second = 1.0
        """Gain of the first ADC input / gain of the second, with 2 ADC inputs (stage 106)."""
        self.residual: dict = {}
        """Check results of calibrate_gain(). Not saved."""
        self.input_residual: dict = {}
        """4-input check results of calibrate_gain() by (channel, ADC input). Not saved."""

    def __len__(self) -> int:
        return len(self.fullscale) + len(self.inputs)

    def input_codes(self, channel: int, adc_input: int) -> tuple[int, int]:
        """4 ADC inputs: the codes of `channel` on `adc_input`. Not measured: the mean of the
        other channels on that input, else 0."""
        own = self.inputs.get((channel, adc_input))
        if own is not None:
            return tuple(own)
        others = [v for (ch, k), v in self.inputs.items() if k == adc_input]
        if not others:
            return (0, 0)
        return tuple(round(sum(v[i] for v in others) / len(others)) for i in range(2))

    def codes(self, adc_inputs: int, channels=()) -> tuple[int, ...]:
        """Fine gain codes of branches 1-8. 4 ADC inputs: from the channel on each input."""
        if adc_inputs == 4:
            return tuple(c for k, ch in enumerate(lane_order(channels))
                         for c in self.input_codes(ch, k))
        return tuple(self.branch.get(adc_inputs, (0,) * 8))

    def _key(self, channel: int, volts_per_div: float, adc_inputs: int):
        """Key of the nearest measured range group: the group itself, then 7, 9, 5."""
        group = AMPLITUDE_RANGE[RANGES.index(volts_per_div)]
        for g in (group, 7, 9, 5):
            if (channel, g, adc_inputs) in self.fullscale:
                return (channel, g, adc_inputs)
        return None

    def has(self, channel: int, adc_inputs: int) -> bool:
        return any(k[0] == channel and k[2] == adc_inputs for k in self.fullscale)

    def fullscale_code(self, channels, ranges, adc_inputs: int) -> int:
        """Register 0x55 for the enabled channels: the mean of their codes. A channel with no
        code does not count. No code at all: the default."""
        codes = [self.fullscale[k] for k in (self._key(ch, ranges[ch], adc_inputs)
                                              for ch in channels) if k is not None]
        if adc_inputs == 4 or not codes:
            return FULL_SCALE[adc_inputs]
        return round(sum(codes) / len(codes))

    def extra_factor(self, channel: int, volts_per_div: float, adc_inputs: int) -> float:
        key = self._key(channel, volts_per_div, adc_inputs)
        return self.extra.get(key, 1.0) if key else 1.0

    def stream_factor(self, channel: int, ranges, adc_inputs: int, used: int,
                      second: bool) -> float:
        """Rest gain of a channel when the full scale code `used` is not its own (two channels
        share register 0x55), times the second-input factor, times the extra factor."""
        key = self._key(channel, ranges[channel], adc_inputs)
        if key is None:
            return 1.0
        factor = 1 + FULL_SCALE_STEP * (used - self.fullscale[key])
        if second:
            factor *= self.second
        return factor * self.extra.get(key, 1.0)

    def merge(self, older: "GainMatch") -> "GainMatch":
        """Return this match with the entries of `older` that this one does not have. The
        branch codes of 1 and 2 ADC inputs belong to the ADC: the new run replaces them
        (stage 107: with the power-down route they do not change with the channel)."""
        merged = GainMatch(self.device)
        merged.branch = {**older.branch, **self.branch}
        merged.inputs = {**older.inputs, **self.inputs}
        merged.fullscale = {**older.fullscale, **self.fullscale}
        merged.extra = {k: v for k, v in older.extra.items() if k not in self.fullscale}
        merged.extra.update(self.extra)
        merged.second = self.second if self.second != 1.0 else older.second
        merged.residual = self.residual
        merged.input_residual = self.input_residual
        return merged

    def to_json(self) -> str:
        return json.dumps({
            "version": GAIN_MATCH_VERSION, "device": self.device,
            "branch": {str(n): list(v) for n, v in sorted(self.branch.items())},
            "inputs": [[ch, k, *v] for (ch, k), v in sorted(self.inputs.items())],
            "fullscale": [[ch, g, n, c] for (ch, g, n), c in sorted(self.fullscale.items())],
            "extra": [[ch, g, n, round(f, 6)] for (ch, g, n), f in sorted(self.extra.items())],
            "second": round(self.second, 6),
        }, indent=1)

    @classmethod
    def from_json(cls, text: str) -> "GainMatch":
        data = _json_object(text)
        if data.get("version") not in GAIN_MATCH_VERSIONS:
            raise CalibrationError(f"Gain match version {data.get('version')!r} is not known.")
        match = cls(str(data.get("device", "")))

        def key(ch, group, n):
            if not _is_channel(ch) or group not in GAIN_GROUPS or n not in (1, 2):
                raise CalibrationError(f"Gain match key {[ch, group, n]!r} is not valid.")
            return (ch, group, n)

        for n, codes in data["branch"].items():
            if int(n) not in (1, 2) or len(codes) != 8 or not all(
                    FINE_GAIN_LIMIT[0] <= int(c) <= FINE_GAIN_LIMIT[1] for c in codes):
                raise CalibrationError(f"Gain match branch entry {n!r} is not valid.")
            match.branch[int(n)] = [int(c) for c in codes]
        for ch, k, even, odd in data.get("inputs", []):
            if not _is_channel(ch) or k not in range(ch + 1) or not all(
                    FINE_GAIN_LIMIT[0] <= int(c) <= FINE_GAIN_LIMIT[1] for c in (even, odd)):
                raise CalibrationError(f"Gain match input entry {[ch, k, even, odd]!r} is not "
                                       "valid.")
            match.inputs[(ch, k)] = [int(even), int(odd)]
        for ch, group, n, code in data["fullscale"]:
            if not FULL_SCALE_LIMIT[0] <= int(code) <= FULL_SCALE_LIMIT[1]:
                raise CalibrationError(f"Gain match full scale code {code!r} is not valid.")
            match.fullscale[key(ch, group, n)] = int(code)
        for ch, group, n, factor in data["extra"]:
            if not 0.85 < float(factor) < 1.2:
                raise CalibrationError(f"Gain match factor {factor!r} is not valid.")
            match.extra[key(ch, group, n)] = float(factor)
        match.second = float(data.get("second", 1.0))
        if not 0.95 < match.second < 1.05:
            raise CalibrationError(f"Gain match second input factor {match.second!r} is not "
                                   "valid.")
        return match


def default_gain_path() -> Path:
    return default_trim_path().with_name("gain-match.json")


# Zero trim (stage 105). The factory table has one zero for each block of ranges. The open
# input still reads up to 36 codes off at 2 mV/div. The trim is a DAC correction for each
# channel, range, and clock multiplier, measured on the scope with the inputs open.

ZERO_TRIM_VERSION = 1
ZERO_TRIM_LIMIT = 0x4000
"""Largest |DAC steps| of a zero trim entry in a file (measured: -123 to -49)."""


class ZeroTrim(_UnitFile):
    """DAC steps to add to the calibration midpoint, by (channel, range index, multiplier)."""

    KIND = "Zero trim"

    def __init__(self, steps: dict | None = None, device: str = ""):
        self.steps: dict[tuple[int, int, int], int] = dict(steps or {})
        self.device = device
        self.residual: dict[tuple[int, int, int], float] = {}
        """Last measured error in codes of each point (calibrate_zero()). Not saved."""

    def get(self, channel: int, volts_per_div: float, multiplier: int) -> int:
        return self.steps.get((channel, RANGES.index(volts_per_div), multiplier), 0)

    def set(self, channel: int, volts_per_div: float, multiplier: int, steps: int) -> None:
        self.steps[(channel, RANGES.index(volts_per_div), multiplier)] = int(steps)

    def __len__(self) -> int:
        return len(self.steps)

    def to_json(self) -> str:
        items = [[ch, r, m, s] for (ch, r, m), s in sorted(self.steps.items())]
        return json.dumps({"version": ZERO_TRIM_VERSION, "device": self.device,
                           "steps": items}, indent=1)

    @classmethod
    def from_json(cls, text: str) -> "ZeroTrim":
        data = _json_object(text)
        if data.get("version") != ZERO_TRIM_VERSION:
            raise CalibrationError(f"Zero trim version {data.get('version')!r} is not known.")
        steps = {}
        for ch, r, m, s in data["steps"]:
            if (not _is_channel(ch) or r not in range(len(RANGES)) or m not in (1, 2, 4, 8)
                    or abs(int(s)) > ZERO_TRIM_LIMIT):
                raise CalibrationError(f"Zero trim entry {[ch, r, m, s]!r} is not valid.")
            steps[(ch, r, m)] = int(s)
        return cls(steps, str(data.get("device", "")))


def default_trim_path() -> Path:
    """Zero trim file in the user data directory."""
    base = os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share"
    return Path(base) / "hantek6254" / "zero-trim.json"


# Volts correction (stage 135). The scope reads 1.5-5.8 % low against a DC reference, by
# channel and range (G-13). The factor of each channel and range comes from a measurement
# against a reference (stage 135: the FNIRSI 2C53T meter); the decode multiplies by it.

VOLTS_CAL_VERSION = 1
VOLTS_FACTOR_LIMIT = (0.85, 1.2)

# Generator trim (stage 140). Against the FNIRSI meter (stage 130) the output was
# 1.0695 x set + 11.3 mV (DC and offset), the amplitude 2.7-3.7 % low, the frequency +244 ppm
# (G-12). Each gain is true / set; the scope sends the set value that gives the true value.

GENERATOR_GAIN_LIMIT = (0.85, 1.2)
GENERATOR_FREQUENCY_LIMIT = (0.999, 1.001)
GENERATOR_ZERO_LIMIT = 0.1
"""Volts: largest |offset_zero|."""


@dataclass(frozen=True)
class GeneratorTrim:
    offset_gain: float = 1.0
    """True / set of the offset (and the "dc" output)."""
    offset_zero: float = 0.0
    """Volts out at a set offset of 0."""
    amplitude_gain: float = 1.0
    frequency_gain: float = 1.0

    def __post_init__(self) -> None:
        values = (self.offset_gain, self.offset_zero, self.amplitude_gain, self.frequency_gain)
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in values):
            raise CalibrationError(f"Generator trim {values!r} is not valid.")
        for name in ("offset_gain", "amplitude_gain"):
            if not GENERATOR_GAIN_LIMIT[0] <= getattr(self, name) <= GENERATOR_GAIN_LIMIT[1]:
                raise CalibrationError(f"Generator trim {name} {getattr(self, name)!r} is out "
                                       f"of range {GENERATOR_GAIN_LIMIT}.")
        if not GENERATOR_FREQUENCY_LIMIT[0] <= self.frequency_gain <= GENERATOR_FREQUENCY_LIMIT[1]:
            raise CalibrationError(f"Generator trim frequency_gain {self.frequency_gain!r} is "
                                   f"out of range {GENERATOR_FREQUENCY_LIMIT}.")
        if abs(self.offset_zero) > GENERATOR_ZERO_LIMIT:
            raise CalibrationError(f"Generator trim offset_zero {self.offset_zero!r} V is more "
                                   f"than {GENERATOR_ZERO_LIMIT} V.")

    def offset(self, volts: float) -> float:
        """The set offset that gives `volts` at the output."""
        return (volts - self.offset_zero) / self.offset_gain

    def amplitude(self, volts: float) -> float:
        return volts / self.amplitude_gain

    def frequency(self, hertz: float) -> float:
        return hertz / self.frequency_gain

    def to_dict(self) -> dict:
        return {"offset_gain": round(self.offset_gain, 6),
                "offset_zero": round(self.offset_zero, 6),
                "amplitude_gain": round(self.amplitude_gain, 6),
                "frequency_gain": round(self.frequency_gain, 9)}

    @classmethod
    def from_dict(cls, data: dict) -> "GeneratorTrim":
        if not isinstance(data, dict) or set(data) != set(cls().to_dict()):
            raise CalibrationError(f"Generator trim {data!r} is not valid.")
        return cls(**{k: float(v) for k, v in data.items()})


class VoltsCal(_UnitFile):
    """Volts factor (true volts / nominal volts) by (channel, range index). Factor 1 for a
    range with no entry. Optional generator trim (stage 140)."""

    KIND = "Volts correction"

    def __init__(self, factors: dict | None = None, device: str = "", reference: str = "",
                 generator: GeneratorTrim | None = None):
        self.factors: dict[tuple[int, int], float] = dict(factors or {})
        self.device = device
        self.reference = reference
        """What the factors were measured against (text)."""
        self.generator = generator
        """Generator trim, or None (the set values go out as they are)."""

    def __len__(self) -> int:
        return len(self.factors)

    def factor(self, channel: int, volts_per_div: float) -> float:
        return self.factors.get((channel, RANGES.index(volts_per_div)), 1.0)

    def gains(self, ranges) -> tuple[float, ...]:
        """The factor of each channel at its range."""
        return tuple(self.factor(ch, v) for ch, v in enumerate(ranges))

    def set(self, channel: int, volts_per_div: float, factor: float) -> None:
        if not VOLTS_FACTOR_LIMIT[0] <= float(factor) <= VOLTS_FACTOR_LIMIT[1]:
            raise CalibrationError(f"Volts factor {factor!r} of CH{channel + 1} at "
                                   f"{volts_per_div:g} V/div is not valid.")
        self.factors[(channel, RANGES.index(volts_per_div))] = float(factor)

    def to_json(self) -> str:
        items = [[ch, r, round(f, 6)] for (ch, r), f in sorted(self.factors.items())]
        data = {"version": VOLTS_CAL_VERSION, "device": self.device,
                "reference": self.reference, "gain": items}
        if self.generator is not None:
            data["generator"] = self.generator.to_dict()
        return json.dumps(data, indent=1)

    @classmethod
    def from_json(cls, text: str) -> "VoltsCal":
        data = _json_object(text)
        if data.get("version") != VOLTS_CAL_VERSION:
            raise CalibrationError(f"Volts correction version {data.get('version')!r} is not "
                                   "known.")
        factors = {}
        for ch, r, f in data["gain"]:
            if (not _is_channel(ch) or type(r) is not int
                    or r not in range(len(RANGES))
                    or not VOLTS_FACTOR_LIMIT[0] <= float(f) <= VOLTS_FACTOR_LIMIT[1]):
                raise CalibrationError(f"Volts correction entry {[ch, r, f]!r} is not valid.")
            factors[(ch, r)] = float(f)
        generator = None
        if data.get("generator") is not None:
            generator = GeneratorTrim.from_dict(data["generator"])
        return cls(factors, str(data.get("device", "")), str(data.get("reference", "")),
                   generator)


def default_volts_path() -> Path:
    return default_trim_path().with_name("volts-cal.json")
