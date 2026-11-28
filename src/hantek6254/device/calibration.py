"""Factory calibration table of the Hantek 6254BD.

The table is 577 little-endian uint16 words. Word 576 is the signature 0xFBCF. Words 0 to 575
are 4 channels x 12 volts-per-division blocks x 12 words. Only the blocks at word 60 (ranges up
to 0.1 V/div), 96 (up to 1 V/div), and 132 (above 1 V/div) are used. In a block, words 0-1, 2-3,
and 4-5 are a pair for 1, 2, and 4 ADC inputs. The midpoint of a pair is the DAC offset that
puts 0 V at code 128. The table holds no gain correction.

Layout from hantek6254bd-mac and libhantek6xx4 (see THIRD_PARTY_NOTICES.md).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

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
