"""Record files (`.hk6254`) and CSV export.

The file layout is the same as `waveform.py` of hantek6254bd-mac (MIT, Michael Rong), so that
the two applications read each other's records. See THIRD_PARTY_NOTICES.md.

A record is compact JSON with these keys and no others:
`version` (1 if the channels are 1..n and n is not 3, else 2), `raw` (base64 ADC codes, one
string for each channel), `rate` (Hz), `scales` (V/div at the BNC, 4), `probes` (4),
`couplings` (4), `source` (0-based channel), `slope` ("Rising" or "Falling"), `level` (trigger
level in volts at the probe tip), `trigger_index` (int or null), `time_div` (s), `channels`
(1-based). A file can also have `averages` and `average` (averaged codes, one list for each
channel), and `gains` (the volts factor of each of the 4 channels, stage 135; only when a factor
is not 1), and `clip_codes` (the codes of a saturated ADC, a [low, high] pair for each of
the 4 channels, stage 250; only when a pair is not [0, 255]). `gains` and `clip_codes` are not
in the upstream format.
"""

from __future__ import annotations

import base64
import binascii
import csv
import json
import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..acquisition.decode import CENTER, CODES_PER_DIV, Waveform, codes_to_volts
from ..device.calibration import VOLTS_FACTOR_LIMIT
from ..device.scope import Frame, Settings, Trigger
from ..device.timing import DEPTHS, MEMORY, RANGES

EXTENSION = ".hk6254"
MAX_FILE_SIZE = 8_000_000
RECORD_PROBES = (1, 10, 100)
MAX_AVERAGES = 64


class RecordError(ValueError):
    """The record file is not valid."""


@dataclass(frozen=True)
class Record:
    raw: tuple[bytes, ...]
    """ADC codes, one bytes object for each channel in `channels`."""
    rate: float
    scales: tuple[float, float, float, float]
    """Volts per division at the BNC (probe ×1)."""
    probes: tuple[float, float, float, float]
    couplings: tuple[str, str, str, str]
    source: int
    slope: str
    level: float
    """Trigger level in volts at the probe tip."""
    trigger_index: int | None
    time_div: float
    channels: tuple[int, ...]
    """0-based channel numbers."""
    average: tuple[tuple[float, ...], ...] | None = None
    """Averaged codes from a file of another application, or None."""
    averages: int = 1
    gains: tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0)
    """Volts factor of each channel (true volts / nominal volts, stage 135)."""
    clip_codes: tuple[tuple[int, int], ...] = ((0, 255),) * 4
    """Codes of a saturated ADC for each channel (low, high), from Frame.clip_codes."""

    @property
    def depth(self) -> int:
        return len(self.raw[0])

    @property
    def origin(self) -> int:
        return self.depth // 2 if self.trigger_index is None else self.trigger_index

    @property
    def settings(self) -> Settings:
        return Settings(tuple(self.scales), tuple(self.couplings), self.rate, self.depth,
                        tuple(self.channels))

    @classmethod
    def from_frame(cls, frame: Frame, probes, trigger: Trigger, level: float,
                   time_div: float) -> "Record":
        """Make a record of a captured frame. `level` is in volts at the probe tip."""
        settings = frame.settings
        source = trigger.source if trigger.source in frame.channels else frame.channels[0]
        return cls(tuple(bytes(d) for d in frame.data), float(frame.rate),
                   tuple(float(v) for v in settings.ranges),
                   tuple(float(p) for p in probes), tuple(settings.coupling),
                   int(source), "Falling" if trigger.falling else "Rising",
                   float(level), frame.trigger_index, float(time_div), tuple(frame.channels),
                   gains=tuple(float(g) for g in frame.gains),
                   clip_codes=tuple((int(lo), int(hi)) for lo, hi in frame.clip_codes))

    # Volts

    def codes(self) -> tuple[np.ndarray, ...]:
        """Codes for the display: the averaged codes if the file has them, else the raw codes."""
        if self.average is not None:
            return tuple(np.asarray(a, dtype=np.float64) for a in self.average)
        return tuple(np.frombuffer(r, dtype=np.uint8) for r in self.raw)

    def waveform(self) -> Waveform:
        time = (np.arange(self.depth, dtype=np.float64) - self.origin) / self.rate
        volts = tuple(codes_to_volts(c, self.scales[ch], self.probes[ch], self.gains[ch])
                      for ch, c in zip(self.channels, self.codes()))
        clipped = tuple(bool(min(r) <= self.clip_codes[ch][0] or max(r) >= self.clip_codes[ch][1])
                        for ch, r in zip(self.channels, self.raw))
        return Waveform(tuple(self.channels), volts, time, self.rate,
                        self.trigger_index is not None, clipped)

    # Files

    def to_json(self) -> dict:
        ids = [ch + 1 for ch in self.channels]
        version = 1 if ids == list(range(1, len(ids) + 1)) and len(ids) != 3 else 2
        data = {
            "raw": [base64.b64encode(r).decode("ascii") for r in self.raw],
            "rate": self.rate,
            "scales": list(self.scales),
            "probes": [_number(p) for p in self.probes],
            "couplings": list(self.couplings),
            "source": self.source,
            "slope": self.slope,
            "level": self.level,
            "trigger_index": self.trigger_index,
            "time_div": self.time_div,
            "version": version,
            "channels": ids,
        }
        if self.average is not None and self.averages > 1:
            data.update(averages=self.averages, average=[list(a) for a in self.average])
        if any(g != 1.0 for g in self.gains):
            data["gains"] = [round(g, 6) for g in self.gains]
        if any(tuple(pair) != (0, 255) for pair in self.clip_codes):
            data["clip_codes"] = [list(pair) for pair in self.clip_codes]
        return data

    def save(self, filename) -> None:
        """Write the record. A temporary file is written first, so a failure does not leave a
        damaged file."""
        path = Path(filename)
        text = json.dumps(self.to_json(), separators=(",", ":"), allow_nan=False)
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="ascii") as out:
                out.write(text)
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    @classmethod
    def load(cls, filename) -> "Record":
        path = Path(filename)
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise RecordError(f"Cannot read {path.name}: {exc.strerror}.") from exc
        if size > MAX_FILE_SIZE:
            raise RecordError(f"{path.name} is too large ({size} bytes). The limit is "
                              f"{MAX_FILE_SIZE} bytes.")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RecordError(f"{path.name} is not a record file (not JSON).") from exc
        try:
            return cls.from_json(data)
        except RecordError as exc:
            raise RecordError(f"{path.name}: {exc}") from exc

    @classmethod
    def from_json(cls, data) -> "Record":
        try:
            return cls._from_json(dict(data))
        except (KeyError, TypeError, IndexError, AttributeError, OverflowError,
                ValueError) as exc:
            if isinstance(exc, RecordError):
                raise
            raise RecordError(f"Not a valid record ({type(exc).__name__}: {exc}).") from exc

    @classmethod
    def _from_json(cls, data: dict) -> "Record":
        version = data.pop("version")
        if version not in (1, 2) or type(version) is not int:
            raise RecordError(f"Record version {version!r} is not supported. Use 1 or 2.")
        average = data.pop("average", None)
        averages = data.pop("averages", 1)
        gains = data.pop("gains", [1.0] * 4)
        if (not isinstance(gains, list) or len(gains) != 4
                or not all(isinstance(g, (int, float)) and not isinstance(g, bool)
                           and VOLTS_FACTOR_LIMIT[0] <= g <= VOLTS_FACTOR_LIMIT[1]
                           for g in gains)):
            raise RecordError("The volts factors (gains) are not valid.")
        limits = data.pop("clip_codes", [[0, 255]] * 4)
        if (not isinstance(limits, list) or len(limits) != 4
                or not all(isinstance(p, list) and len(p) == 2
                           and all(type(v) is int for v in p)
                           and 0 <= p[0] < CENTER < p[1] <= 255 for p in limits)):
            raise RecordError("The clip codes are not valid.")
        ids = data.pop("channels")
        if (not isinstance(ids, list) or not ids
                or any(type(i) is not int or i not in range(1, 5) for i in ids)
                or ids != sorted(set(ids))):
            raise RecordError("The channel list is not valid.")
        if not isinstance(data["raw"], list):
            raise RecordError("The raw data is not a list.")
        try:
            raw = tuple(base64.b64decode(ch, validate=True) for ch in data.pop("raw"))
        except (binascii.Error, ValueError) as exc:
            raise RecordError("The raw data is not valid base64.") from exc
        known = {"rate", "scales", "probes", "couplings", "source", "slope", "level",
                 "trigger_index", "time_div"}
        unknown = set(data) - known
        if unknown:
            raise RecordError(f"Unknown keys: {', '.join(sorted(unknown))}.")
        n = len(raw)
        if n != len(ids) or (version == 1 and (n == 3 or ids != list(range(1, n + 1)))):
            raise RecordError("The channel count does not agree with the data.")
        depth = len(raw[0])
        if depth not in DEPTHS or any(len(r) != depth for r in raw):
            raise RecordError(f"The record depth is not valid ({[len(r) for r in raw]}).")
        if (4 if n == 3 else n) * depth > MEMORY:
            raise RecordError("The record is larger than the scope memory.")
        rate, time_div, level = data["rate"], data["time_div"], data["level"]
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                   for v in (rate, time_div, level)):
            raise RecordError("Rate, time/div, and level must be numbers.")
        if not (0 < rate <= 1e9 and 0 < time_div <= 1000 and math.isfinite(level)):
            raise RecordError("The rate, time/div, or level is out of range.")
        channels = tuple(i - 1 for i in ids)
        source, slope = data["source"], data["slope"]
        if type(source) is not int or source not in channels or slope not in ("Rising", "Falling"):
            raise RecordError("The trigger source or slope is not valid.")
        index = data["trigger_index"]
        if index is not None and (type(index) is not int or not 0 <= index < depth):
            raise RecordError("The trigger index is not valid.")
        scales, probes, couplings = (tuple(data[k]) for k in ("scales", "probes", "couplings"))
        if any(len(v) != 4 for v in (scales, probes, couplings)):
            raise RecordError("Scales, probes, and couplings must have 4 values each.")
        if (not all(s in RANGES for s in scales) or not all(p in RECORD_PROBES for p in probes)
                or not all(c in ("AC", "DC") for c in couplings)):
            raise RecordError("A scale, probe, or coupling value is not supported.")
        if type(averages) is not int or not 1 <= averages <= MAX_AVERAGES \
                or (average is None) != (averages == 1):
            raise RecordError("The average count is not valid.")
        if average is not None:
            if (len(average) != n or any(len(a) != depth for a in average)
                    or not all(isinstance(v, (int, float)) and 0 <= v <= 255
                               for a in average for v in a)):
                raise RecordError("The averaged samples are not valid.")
            average = tuple(tuple(float(v) for v in a) for a in average)
        return cls(raw, float(rate), tuple(float(s) for s in scales),
                   tuple(float(p) for p in probes), couplings, source, slope, float(level),
                   index, float(time_div), channels, average, averages,
                   tuple(float(g) for g in gains), tuple((lo, hi) for lo, hi in limits))

    def write_csv(self, filename) -> None:
        """Write time, volts, and codes of each sample. The header is as upstream:
        time_s, CHn_V (or CHn_avg_V) for each channel, CHn_code for each channel."""
        unit = "avg_V" if self.average is not None and self.averages > 1 else "V"
        time = (np.arange(self.depth) - self.origin) / self.rate
        codes = self.codes()
        volts = [(c - CENTER) * self.scales[ch] * self.probes[ch] * self.gains[ch]
                 / CODES_PER_DIV for ch, c in zip(self.channels, codes)]
        raw = [np.frombuffer(r, dtype=np.uint8) for r in self.raw]
        with open(filename, "w", newline="", encoding="ascii") as out:
            writer = csv.writer(out)
            writer.writerow(["time_s", *(f"CH{ch + 1}_{unit}" for ch in self.channels),
                             *(f"CH{ch + 1}_code" for ch in self.channels)])
            for k in range(self.depth):
                writer.writerow([float(time[k]), *(float(v[k]) for v in volts),
                                 *(int(r[k]) for r in raw)])


def _number(value: float):
    """Write a whole number as an int, as upstream does for probes."""
    return int(value) if float(value).is_integer() else value
