"""Factory calibration table of the Hantek 6254BD.

The table is 577 little-endian uint16 words. Word 576 is the signature 0xFBCF. Words 0 to 575
are 4 channels x 12 volts-per-division blocks x 12 words. Only the blocks at word 60 (ranges up
to 0.1 V/div), 96 (up to 1 V/div), and 132 (above 1 V/div) are used. In a block, words 0-1, 2-3,
and 4-5 are a pair for 1, 2, and 4 ADC inputs. The midpoint of a pair is the DAC offset that
puts 0 V at code 128. The table holds no gain correction.

Layout from hantek6254bd-mac and libhantek6xx4 (see THIRD_PARTY_NOTICES.md).

Stage 105 adds the amplitude table (EEPROM 0x1B00) and a zero trim that the user measures with
the inputs open.
"""

from __future__ import annotations

import json
import math
import os
import struct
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


def gain_packet(gains, zero: int = 128) -> bytes:
    """cmd 0x1E: 4 stream gains (1024 = x1), then 4 offsets that keep `zero` in place.

    The FPGA truncates after the multiply. The offset adds half a code to round. The vendor
    SDK does not add it (the zero then moves down by up to 1 code).
    """
    offsets = []
    for g in gains:
        if g == AMPLITUDE_UNITY:
            offsets.append(0)
            continue
        value = math.floor(((1 - g / AMPLITUDE_UNITY) * zero + 0.5) * 1024 + 0.5)
        offsets.append(value & 0x1FFFFFF)
    return struct.pack("<H4H4I", 0x1E, *gains, *offsets)


# Zero trim (stage 105). The factory table has one zero for each block of ranges. The open
# input still reads up to 36 codes off at 2 mV/div. The trim is a DAC correction for each
# channel, range, and clock multiplier, measured on the scope with the inputs open.

ZERO_TRIM_VERSION = 1


class ZeroTrim:
    """DAC steps to add to the calibration midpoint, by (channel, range index, multiplier)."""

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
        data = json.loads(text)
        if data.get("version") != ZERO_TRIM_VERSION:
            raise CalibrationError(f"Zero trim version {data.get('version')!r} is not known.")
        steps = {}
        for ch, r, m, s in data["steps"]:
            if ch not in range(4) or r not in range(len(RANGES)) or m not in (1, 2, 4, 8):
                raise CalibrationError(f"Zero trim entry {[ch, r, m, s]!r} is not valid.")
            steps[(ch, r, m)] = int(s)
        return cls(steps, str(data.get("device", "")))

    def save(self, path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.to_json(), encoding="utf-8")

    @classmethod
    def load(cls, path, device: str) -> "ZeroTrim":
        """Load the trim of `device`. A missing file or a file of another scope gives an empty
        trim. A damaged file raises CalibrationError."""
        path = Path(path)
        if not path.is_file():
            return cls(device=device)
        try:
            trim = cls.from_json(path.read_text(encoding="utf-8"))
        except (ValueError, KeyError, TypeError) as exc:
            raise CalibrationError(f"Zero trim file {path} is damaged: {exc}") from exc
        return trim if trim.device == device else cls(device=device)


def default_trim_path() -> Path:
    """Zero trim file in the user data directory."""
    base = os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share"
    return Path(base) / "hantek6254" / "zero-trim.json"
