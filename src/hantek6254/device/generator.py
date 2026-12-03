"""Signal generator (DDS) of the 6254BD: settings and the bulk commands.

The commands come from the vendor SDK hardware DLL (x86), read for interoperability in
stage 120 (`.llm/references/hantek-sdk.md` §60). The product does not load the DLL. Measured
against the FNIRSI meter (stage 130, G-12): DC and offset 1.0695 × set + 11.3 mV, amplitude
2.7-3.7 % low with the factory scale, frequency +244 ppm against the scope clock. A per-unit
generator trim in `volts-cal.json` (stage 140, `calibration.GeneratorTrim`) makes
`cmd_parameters()` send the values that give the set values. The output stays on when the
application closes.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass

__all__ = ["GeneratorSettings", "GeneratorError", "WAVES", "FREQUENCY_MAX", "OUTPUT_MAX",
           "dds_scale", "frequency_word", "amplitude_word", "offset_word", "wave_points",
           "cmd_on_off", "cmd_control", "cmd_parameters", "cmd_download"]

WAVES = {"sine": 0, "ramp": 1, "square": 2, "dc": 4}
"""Wave name → DLL wave type (`ddsSDKSetWaveType`). Noise (8, 9) is not offered."""
DDS_CLOCK = 2 ** 48 / 1408062.41402888
"""199.902 MHz: the DLL frequency scale (2^48 / clock, `0x10012300`)."""
FREQUENCY_MAX = 25e6
"""Measured (stage 120): 25 MHz still gives a sine (amplitude −13 dB); 50 MHz does not."""
OUTPUT_MAX = 3.5
"""Volts. The DLL clamps the amplitude and the offset to 3500 mV (`ddsSetFAOC`).
ASSUMPTION: the output cannot pass ±3.5 V, so amplitude + |offset| ≤ 3.5 V."""
AMPLITUDE_WORD_MAX = 2048
"""ASSUMPTION: the full DAC scale of the amplitude word (3500 mV at scale 1). Stage 140
checks the output at 3.5 V with the trim."""
DUTY_MIN, DUTY_MAX = 0.01, 0.99
WAVE_POINTS = 4096
"""Points of the wave table (`ddsSetWaveType` downloads 0x1000 points)."""
BLOCK_POINTS = 250
"""Points in one download command (cmd 0x32)."""
NEW_FPGA = 0xC000
"""The DLL sends raw points to an FPGA with version ≥ 0xC000 (ours: 0xE005)."""

CMD_ON_OFF = 0x30
CMD_DOWNLOAD = 0x32
CMD_LENGTH = 0x33
CMD_CONTROL = 0x34
CMD_PARAMETERS = 0x35


class GeneratorError(ValueError):
    """Generator settings out of range."""


@dataclass(frozen=True)
class GeneratorSettings:
    wave: str = "sine"
    frequency: float = 1000.0
    """Hz."""
    amplitude: float = 1.0
    """Volts: the peak from the offset (Vpp / 2). Not used for "dc"."""
    offset: float = 0.0
    """Volts. For "dc" this is the output voltage."""
    duty: float = 0.5
    """Square: high part of the period. Ramp: rising part (0.5 = triangle)."""
    enabled: bool = False

    def validate(self) -> None:
        if self.wave not in WAVES:
            raise GeneratorError(f"Unknown wave {self.wave!r}. Use one of: {', '.join(WAVES)}.")
        if not 0 < self.frequency <= FREQUENCY_MAX:
            raise GeneratorError(
                f"Frequency {self.frequency:g} Hz is out of range (0 to {FREQUENCY_MAX:g} Hz).")
        if not 0 <= self.amplitude <= OUTPUT_MAX:
            raise GeneratorError(f"Amplitude {self.amplitude:g} V is out of range "
                                 f"(0 to {OUTPUT_MAX:g} V).")
        peak = abs(self.offset) + (0.0 if self.wave == "dc" else self.amplitude)
        if peak > OUTPUT_MAX + 1e-9:
            raise GeneratorError(f"Amplitude + |offset| = {peak:g} V is more than "
                                 f"{OUTPUT_MAX:g} V.")
        if not DUTY_MIN <= self.duty <= DUTY_MAX:
            raise GeneratorError(f"Duty {self.duty:g} is out of range "
                                 f"({DUTY_MIN:g} to {DUTY_MAX:g}).")

    def wave_key(self) -> tuple[str, float]:
        """The values that need a new wave download."""
        return self.wave, (self.duty if self.wave in ("ramp", "square") else 0.5)


def dds_scale(info: bytes) -> float:
    """Amplitude scale from the DDS calibration (EEPROM 0x15E0): word 1 / 1024 if it is
    between 0.8 and 1.2, else 1 (`dsoGetDDSCali`). Ours: 933 / 1024 = 0.911."""
    if len(info) < 4:
        return 1.0
    scale = struct.unpack_from("<H", info, 2)[0] / 1024
    return scale if 0.8 < scale < 1.2 else 1.0


def frequency_word(frequency: float) -> int:
    """48-bit DDS phase step: trunc(f × 2^48 / 199.902 MHz)."""
    return int(frequency * 2 ** 48 / DDS_CLOCK) & (2 ** 48 - 1)


def amplitude_word(volts: float, scale: float = 1.0, trimmed: bool = False) -> int:
    """trunc(mV × 2048 × scale / 3500). 3500 mV = 2048 at scale 1. The DLL clamps the
    millivolts at 3500. With a generator trim (stage 140) the set value can pass 3500 mV
    (3.5 V / amplitude gain 0.968 = 3.62 V): clamp the word at AMPLITUDE_WORD_MAX instead."""
    millivolts = int(round(volts * 1000))
    if not trimmed:
        return int((min(millivolts, 3500) << 11) * scale * (1 / 3500)) & 0xFFFF
    return min(int((max(millivolts, 0) << 11) * scale * (1 / 3500)), AMPLITUDE_WORD_MAX)


def offset_word(volts: float) -> int:
    """trunc((1 − mV / 3500) × 2^22): 0 V = 0x400000, +3.5 V = 0, −3.5 V = 0x800000."""
    millivolts = max(-3500, min(3500, int(round(volts * 1000))))
    return int((1 - millivolts * (1 / 3500)) * 4194304) & 0xFFFFFFFF


def _wave_value(x: float, kind: int, duty: float) -> float:
    if kind == 0:
        return math.sin(2 * math.pi * x)
    if kind == 1:
        if x < duty:
            return 2 * x / duty - 1
        return (x - duty) * (-2 / (1 - duty)) + 1
    if kind == 2:
        return 1.0 if x < duty else -1.0
    return 0.0


def wave_points(wave: str, duty: float = 0.5) -> list[int]:
    """The DLL wave table: 4096 points, trunc(2048 − value × 2047), 0..4095 (phase 0).
    A value of +1 gives the highest output voltage (measured: square duty 0.3 is high for
    0.31 of the period after the rising edge)."""
    kind = WAVES[wave]
    points = []
    for i in range(WAVE_POINTS):
        p = int(2048 - _wave_value(i / WAVE_POINTS, kind, duty) * 2047)
        points.append(max(0, min(4095, p)))
    return points


def cmd_on_off(on: bool) -> bytes:
    """`ddsSetOnOff`: byte 2 = 1 switches the output off."""
    return bytes([CMD_ON_OFF, 0, 0 if on else 1, 0])


def cmd_control(value: int = 0) -> bytes:
    """`ddsSetCmd` for an FPGA ≥ 0xC000: 0 = continuous wave. Bit 0 is always set."""
    low = value & 0x5F
    if low % 2 == 0:
        low += 1
    if low & 0x18 == 0x18:
        low &= 0xEF
    return bytes([CMD_CONTROL, 0, low, (value >> 8) & 0xFF])


def cmd_parameters(settings: GeneratorSettings, scale: float = 1.0, trim=None) -> bytes:
    """`ddsSetFAOC` (28 bytes) as `ddsSDKSetFre` sends it: AM depth 1, FM 1, no burst.
    `trim` (calibration.GeneratorTrim, stage 140): send the frequency, offset, and amplitude
    that give the set values at the output. None: the same bytes as the DLL."""
    frequency, offset = settings.frequency, settings.offset
    amplitude = 0.0 if settings.wave == "dc" else settings.amplitude
    if trim is not None:
        frequency, offset = trim.frequency(frequency), trim.offset(offset)
        amplitude = trim.amplitude(amplitude)
    packet = bytearray(28)
    packet[0] = CMD_PARAMETERS
    packet[2:8] = frequency_word(frequency).to_bytes(6, "little")
    packet[8:12] = offset_word(offset).to_bytes(4, "little")
    packet[12:14] = amplitude_word(amplitude, scale, trim is not None).to_bytes(2, "little")
    # Bytes 14-15: burst periods - 1 (0 = continuous).
    packet[16:20] = int((2 - 1.0) * 2097152).to_bytes(4, "little")   # AM depth 1.0
    packet[20:22] = int(1.0 * 1023.5).to_bytes(2, "little")
    packet[26] = 1
    return bytes(packet)


def cmd_download(points: list[int], fpga_version: int | None = None,
                 scale: float = 1.0) -> list[bytes]:
    """`ddsDownload`: cmd 0x33 with the point count − 1, then cmd 0x32 blocks of up to 250
    points (16-bit LE). FPGA ≥ 0xC000: point − 0x800 (signed)."""
    n = len(points)
    commands = [bytes([CMD_LENGTH, 0, (n - 1) & 0xFF, (n - 1) >> 8 & 0xFF])]
    new = fpga_version is None or fpga_version >= NEW_FPGA
    for start in range(0, n, BLOCK_POINTS):
        block = points[start:start + BLOCK_POINTS]
        data = bytearray([CMD_DOWNLOAD, len(block)])
        for p in block:
            if new:
                data += struct.pack("<h", p - 0x800)
            else:
                # ASSUMPTION: older FPGA path of the DLL (not tested; our FPGA is 0xE005).
                data += struct.pack("<H", max(0, int((p - 0x800) * scale) + 0x800))
        commands.append(bytes(data))
    return commands
