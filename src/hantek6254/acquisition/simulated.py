"""A simulated Hantek 6254BD with the same interface as hantek6254.device.Scope.

It needs no USB device. The settings rules are the same as on the scope, because it uses
Scope.validate(). Each channel has a signal function that gives volts at the BNC input for an
array of times. The simulator adds noise, applies AC coupling, converts to ADC codes (25 codes
per division, code 128 = 0 V), and clips to 0-255, as the scope does.
"""

from __future__ import annotations

import time
from typing import Callable, Sequence

import numpy as np

from ..device.calibration import Calibration
from ..device.generator import GeneratorSettings
from ..device.scope import CaptureError, Frame, Scope, Settings, SettingsError, Trigger
from .decode import CENTER, CODES_PER_DIV

Signal = Callable[[np.ndarray], np.ndarray]
"""A function from an array of times in seconds to an array of volts."""


def square(low: float, high: float, freq: float, duty: float = 0.5) -> Signal:
    return lambda t: np.where((t * freq) % 1.0 < duty, high, low)


def sine(amplitude: float, freq: float, offset: float = 0.0) -> Signal:
    return lambda t: offset + amplitude * np.sin(2 * np.pi * freq * t)


def triangle(amplitude: float, freq: float, offset: float = 0.0) -> Signal:
    return lambda t: offset + amplitude * (1 - 4 * np.abs((t * freq + 0.25) % 1.0 - 0.5))


def constant(volts: float) -> Signal:
    return lambda t: np.full(np.shape(t), float(volts))


DEFAULT_SIGNALS: tuple[Signal, ...] = (
    square(0.0, 2.0, 1000.0),   # as the compensation output of the scope (stage 050)
    sine(1.0, 2500.0),
    triangle(0.5, 500.0),
    constant(0.0),
)


class SimulatedScope:
    """A simulated scope. Use it as a context manager, or call open() and close()."""

    validate = staticmethod(Scope.validate)

    def __init__(self, signals: Sequence[Signal] | None = None, seed: int | None = 0,
                 noise_codes: float = 0.3,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):
        self.signals = tuple(DEFAULT_SIGNALS if signals is None else signals)
        if len(self.signals) != 4:
            raise ValueError("Give 4 signal functions, one for each channel.")
        self.seed = seed
        self.noise_codes = noise_codes
        self._sleep = sleep
        self._clock = clock
        self._rng = np.random.default_rng(seed)
        self.calibration: Calibration | None = None
        self.is_open = False
        self._reset_state()

    def _reset_state(self):
        self.settings: Settings | None = None
        self.channels: tuple[int, ...] = ()
        self.lanes = 0
        self.rate = 0.0
        self.depth = 0
        self._armed: Trigger | None = None
        self._last: Frame | None = None
        self._address = 0
        self.generator: GeneratorSettings | None = None

    # Life cycle

    def __enter__(self) -> "SimulatedScope":
        self.open()
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def open(self) -> None:
        self._rng = np.random.default_rng(self.seed)
        self.calibration = Calibration.uniform()
        self._reset_state()
        self.is_open = True

    def close(self) -> None:
        self.is_open = False
        self._reset_state()

    def _need_open(self):
        if not self.is_open:
            raise CaptureError("The simulated scope is not open.")

    # Settings

    def apply(self, settings: Settings) -> float:
        """Check and keep the settings. Return the actual sample rate in Hz."""
        self._need_open()
        lanes, rate, _divider, _multiplier = self.validate(settings)
        self.settings = Settings(tuple(settings.ranges), tuple(settings.coupling), rate,
                                 settings.depth, tuple(settings.channels))
        self.channels = self.settings.channels
        self.lanes, self.rate, self.depth = lanes, rate, settings.depth
        self._armed = None
        return rate

    def set_generator(self, settings: GeneratorSettings) -> None:
        """Check and keep the generator settings. The simulator has no generator output."""
        self._need_open()
        settings.validate()
        self.generator = settings

    # Capture

    def arm(self, trigger: Trigger) -> None:
        self._need_open()
        if self.settings is None:
            raise CaptureError("Call apply() before arm().")
        if trigger.source not in self.channels:
            raise SettingsError(f"Trigger source {trigger.source} is not an enabled channel.")
        self._armed = trigger

    def _codes(self, channel: int, t: np.ndarray) -> np.ndarray:
        volts = np.asarray(self.signals[channel](t), dtype=np.float64)
        if self.settings.coupling[channel] == "AC":
            volts = volts - volts.mean()
        codes = CENTER + volts * CODES_PER_DIV / self.settings.ranges[channel]
        if self.noise_codes:
            codes = codes + self._rng.normal(0.0, self.noise_codes, codes.shape)
        return np.clip(np.rint(codes), 0, 255).astype(np.uint8)

    def poll(self) -> Frame | None:
        """Return a frame, or None in normal mode when the window has no edge."""
        self._need_open()
        trigger = self._armed
        if trigger is None:
            raise CaptureError("Call arm() before poll().")
        depth, half = self.depth, self.depth // 2
        window = 2 * depth
        t = self._rng.uniform(0.0, 1.0) + np.arange(window) / self.rate
        codes = {ch: self._codes(ch, t) for ch in self.channels}
        source = codes[trigger.source].astype(np.int16)
        level = min(255, max(0, round(trigger.level)))
        before, after = source[:-1], source[1:]
        if trigger.falling:
            edges = np.flatnonzero((before > level) & (after <= level)) + 1
        else:
            edges = np.flatnonzero((before < level) & (after >= level)) + 1
        edges = edges[(edges >= half) & (edges <= window - depth + half)]
        if edges.size:
            start, index, triggered = int(edges[0]) - half, half, True
        elif trigger.auto:
            start, index, triggered = 0, None, False
        else:
            return None
        data = tuple(bytes(codes[ch][start:start + depth]) for ch in self.channels)
        self._address = (self._address + depth * self.lanes) & 0xFFFF
        self._last = Frame(data, self.channels, self.rate, depth, triggered, index,
                           self._address, self.settings)
        self._armed = None
        return self._last

    def read_frozen(self, address: int) -> tuple[bytes, ...]:
        """Give the last record again. The simulator keeps only the last record."""
        self._need_open()
        if self._last is None or address != self._last.start_address:
            raise CaptureError(f"The simulated scope has no record at 0x{address:04X}.")
        return self._last.data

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
