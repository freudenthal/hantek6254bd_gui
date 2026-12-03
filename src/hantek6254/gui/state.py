"""Window state (stage 180): the user's setup of the real scope window between runs.

The window saves the state at close in `%LOCALAPPDATA%\\hantek6254\\window-state.json` (next to
the calibration files) and loads it at start (decisions.md §180). The generator output is off
at each start: the file always holds `"enabled": false` for the generator, and load forces it
(decision §140). `load()` checks every value before the control panel gets it. A file that is
not valid gives no state and a message; it never raises. `--simulated`, the instruments and
the tests make the window with no state path: no file.
"""

from __future__ import annotations

import base64
import json
import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ..device.calibration import default_trim_path
from ..device.generator import GeneratorSettings
from ..device.timing import RANGES, depths_for, lane_count
from .controls import DIVISIONS_Y, POSITION_LIMIT, PROBES, TIMEBASES
from .cursors import MODES
from .generator_panel import FREQUENCY_MIN

STATE_VERSION = 1
GENERATOR_KEYS = ("wave", "frequency", "amplitude", "offset", "duty")


def default_state_path() -> Path:
    return default_trim_path().with_name("window-state.json")


@dataclass(frozen=True)
class WindowState:
    enabled: tuple[bool, ...]
    ranges: tuple[float, ...]
    coupling: tuple[str, ...]
    probes: tuple[float, ...]
    offsets: tuple[float, ...]
    """Vertical position of each channel in divisions."""
    position: float
    """Horizontal position in divisions."""
    timebase: float
    depth: int
    source: int
    falling: bool
    level: float
    """Trigger level in volts at the probe tip."""
    auto: bool
    generator: GeneratorSettings
    cursor_mode: str
    folder: str
    geometry: bytes
    """QMainWindow.saveGeometry()."""

    @property
    def channels(self) -> tuple[int, ...]:
        return tuple(ch for ch in range(4) if self.enabled[ch])

    def to_json(self) -> dict:
        return {
            "version": STATE_VERSION,
            "enabled": list(self.enabled), "ranges": list(self.ranges),
            "coupling": list(self.coupling), "probes": list(self.probes),
            "offsets": list(self.offsets), "position": self.position,
            "timebase": self.timebase, "depth": self.depth, "source": self.source,
            "falling": self.falling, "level": self.level, "auto": self.auto,
            "generator": {**{k: getattr(self.generator, k) for k in GENERATOR_KEYS},
                          "enabled": False},
            "cursor_mode": self.cursor_mode, "folder": self.folder,
            "geometry": base64.b64encode(self.geometry).decode("ascii"),
        }

    @classmethod
    def from_json(cls, data) -> "WindowState":
        """Check every value. Raise ValueError (or KeyError, TypeError) that names the key."""
        if not isinstance(data, dict):
            raise ValueError(f"the file holds a JSON {type(data).__name__}, not an object")
        _need(data.get("version") == STATE_VERSION, "version", data.get("version"))
        enabled = _four(data, "enabled", lambda v: type(v) is bool)
        ranges = _four(data, "ranges", lambda v: _is_number(v) and v in RANGES)
        coupling = _four(data, "coupling", lambda v: v in ("DC", "AC"))
        probes = _four(data, "probes", lambda v: _is_number(v) and v in PROBES)
        offsets = _four(data, "offsets", lambda v: _is_number(v) and abs(v) <= DIVISIONS_Y)
        channels = tuple(ch for ch in range(4) if enabled[ch])
        _need(channels, "enabled", data["enabled"])
        position = _number(data, "position", lambda v: abs(v) <= POSITION_LIMIT)
        timebase = _number(data, "timebase", lambda v: v in TIMEBASES)
        depth = data["depth"]
        _need(type(depth) is int and depth in depths_for(lane_count(channels)), "depth", depth)
        source = data["source"]
        _need(type(source) is int and source in channels, "source", source)
        falling, auto = data["falling"], data["auto"]
        _need(type(falling) is bool, "falling", falling)
        _need(type(auto) is bool, "auto", auto)
        limit = DIVISIONS_Y * ranges[source] * probes[source]
        level = _number(data, "level", lambda v: abs(v) <= limit * (1 + 1e-9))
        generator = _generator(data["generator"])
        mode = data["cursor_mode"]
        _need(mode in MODES, "cursor_mode", mode)
        folder = data["folder"]
        _need(isinstance(folder, str), "folder", folder)
        try:
            geometry = base64.b64decode(data["geometry"], validate=True)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"key 'geometry': not valid base64 ({exc})") from exc
        return cls(enabled, tuple(float(v) for v in ranges), coupling,
                   tuple(float(v) for v in probes), tuple(float(v) for v in offsets),
                   float(position), float(timebase), depth, source, falling, float(level), auto,
                   generator, mode, folder, geometry)


def _need(ok, key: str, value) -> None:
    if not ok:
        raise ValueError(f"key {key!r}: {value!r} is not valid")


def _is_number(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _number(data: dict, key: str, check) -> float:
    value = data[key]
    _need(_is_number(value) and check(value), key, value)
    return value


def _four(data: dict, key: str, check) -> tuple:
    values = data[key]
    _need(isinstance(values, list) and len(values) == 4 and all(check(v) for v in values),
          key, values)
    return tuple(values)


def _generator(data) -> GeneratorSettings:
    _need(isinstance(data, dict) and all(k in data for k in GENERATOR_KEYS), "generator", data)
    wave = data["wave"]
    numbers = [data[k] for k in GENERATOR_KEYS[1:]]
    _need(isinstance(wave, str) and all(_is_number(v) for v in numbers), "generator", data)
    settings = GeneratorSettings(wave, *(float(v) for v in numbers), enabled=False)
    try:
        settings.validate()
    except ValueError as exc:
        raise ValueError(f"key 'generator': {exc}") from exc
    _need(settings.frequency >= FREQUENCY_MIN, "generator", data)
    return settings


def load(path) -> tuple[WindowState | None, str | None]:
    """Return (state, None), (None, None) for no file, or (None, message) for a file that is
    not valid (the window then uses the defaults). Never raises."""
    path = Path(path)
    try:
        if not path.is_file():
            return None, None
        return WindowState.from_json(json.loads(path.read_text(encoding="utf-8"))), None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        detail = f"key {exc}" if isinstance(exc, KeyError) else str(exc)
        return None, f"Window state file {path} is not used (the defaults are used): {detail}"


def save(state: WindowState, path) -> None:
    """Write the state atomically: a temporary file in the same folder, then replace (the
    pattern of Record.save()). A failure leaves the old file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(state.to_json(), indent=1)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
