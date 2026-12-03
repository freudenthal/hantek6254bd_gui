"""Zero calibration and gain match of the Hantek 6254BD (stage 190: moved from scope.py).

The procedures drive a Scope object: they call `scope.apply()`, `scope.capture()` and
`scope._phase_amplitudes()` through the object at each call (the model tests replace them on the
object). The DAC, gain and fine gain state stays on the Scope. Scope.calibrate_zero(),
Scope.calibrate_gain() and Scope._phase_amplitudes() call the functions here.
"""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING, Callable

import numpy as np

from .calibration import (
    EXTRA_GAIN_MIN,
    FINE_GAIN_LIMIT,
    FINE_GAIN_STEP,
    FULL_SCALE,
    FULL_SCALE_LIMIT,
    FULL_SCALE_STEP,
    GainMatch,
    ZeroTrim,
    branch_errors,
    gain_packet,
    lane_order,
)
from .frontend import OFFSET_COMMAND
from .scope import CaptureError, Settings, Trigger
from .timing import RANGES, depths_for, lane_count

if TYPE_CHECKING:
    from .scope import Scope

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


# Zero calibration

def calibrate_zero(scope: Scope, progress: Callable[[str], None] | None = None,
                   channels=(0, 1, 2, 3)) -> ZeroTrim:
    """Measure the zero trim with the inputs of `channels` open. Return it and use it.

    For each clock multiplier, channel, and range, change the offset DAC until the mean
    code is 128 within ZERO_TOLERANCE, or ZERO_PASSES passes are done. The trim keeps the
    last error of each point in `residual` (not saved). Save it with ZeroTrim.save().
    Raise CaptureError if an input is not open.
    """
    report = progress or (lambda text: None)
    trim = ZeroTrim(device=scope.device_id)
    old_trim, scope.zero_trim = scope.zero_trim, trim
    try:
        for multiplier, rate, groups in ZERO_PLAN:
            for chans in groups:
                chans = tuple(ch for ch in chans if ch in channels)
                if not chans:
                    continue
                for volts in RANGES:
                    _zero_point(scope, trim, multiplier, rate, chans, volts)
                worst = [max(abs(trim.residual[(ch, r, multiplier)]) for ch in chans)
                         for r in range(len(RANGES))]
                report(f"{rate / 1e6:g} MSa/s, CH "
                       + ", ".join(str(ch + 1) for ch in chans)
                       + ": largest error in codes, 2 mV to 10 V/div: "
                       + " ".join(f"{e:.2f}" for e in worst))
    except BaseException:
        scope.zero_trim = old_trim
        scope.settings = None
        raise
    scope.settings = None
    return trim


def _zero_point(scope: Scope, trim: ZeroTrim, multiplier: int, rate: float, chans,
                volts) -> None:
    settings = Settings((volts,) * 4, ("DC",) * 4, rate, 4096, chans)
    scope.apply(settings)
    if scope.multiplier != multiplier:
        raise CaptureError(f"Rate {rate:g} gives multiplier {scope.multiplier}, "
                           f"not {multiplier}.")
    trigger = Trigger(source=chans[0], auto=True)
    scope.capture(trigger)  # The first frame after a change can hold a transient.
    index = RANGES.index(volts)
    count = 8 if volts <= 0.01 else 2  # Low-frequency noise at the smallest ranges.
    for attempt in range(ZERO_PASSES + 1):
        frames = [scope.capture(trigger) for _ in range(count)]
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
                step = scope.calibration.codes_per_step(ch, volts, scope.adc_inputs)
                move = -round(error / step)
                if move:
                    trim.set(ch, volts, multiplier,
                             trim.get(ch, volts, multiplier) + move)
                    changed = True
        if not changed:
            break
        scope._send_offsets(settings.ranges, scope.adc_inputs, multiplier, force=False)
        scope._sleep(0.01)
        scope.capture(trigger)


# Gain match

def calibrate_gain(scope: Scope, progress: Callable[[str], None] | None = None) -> GainMatch:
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
    old = scope.gain_match
    match = GainMatch(scope.device_id)
    scope.gain_match = match
    try:
        usable = _scan_signals(scope)
        # {(channel, group): (volts per div, low code, high code, trigger level)}
        found = {key: (*ranges[0], round((ranges[0][1] + ranges[0][2]) / 2))
                 for key, ranges in usable.items()}
        if not found:
            raise CaptureError("No input has a usable square wave. Connect a probe to the "
                               "compensation output (1.5 to 8 divisions at a range).")
        report("Signal found: " + ", ".join(
            f"CH{ch + 1} {v:g} V/div" for (ch, _), (v, *_) in sorted(found.items())))
        _match_inputs(scope, match, usable, report)
        refs = {}
        for (ch, group), (volts, _, _, level) in sorted(found.items()):
            refs[(ch, group)] = scope._phase_amplitudes(
                ch, (ch,), GAIN_REFERENCE_RATE, volts, level).mean()
        for adc_inputs, rate in GAIN_MODES:
            slopes = {}
            for (ch, group), (volts, _, _, level) in sorted(found.items()):
                slopes[(ch, group)] = _match_fullscale(
                    scope, match, ch, group, adc_inputs, rate, volts, level,
                    refs[(ch, group)])
            _match_branches(scope, match, adc_inputs, rate, found, report)
            # The branch codes move the mean a little, and the fit is a line: refine.
            for (ch, group), (volts, _, _, level) in sorted(found.items()):
                _refine_fullscale(scope, match, ch, group, adc_inputs, rate, volts, level,
                                  refs[(ch, group)], slopes[(ch, group)])
        for (ch, group), (volts, _, _, level) in sorted(found.items()):
            for adc_inputs, rate in GAIN_MODES:
                p = scope._phase_amplitudes(ch, (ch,), rate, volts, level)
                match.residual[(ch, group, adc_inputs)] = (
                    (p.mean() / refs[(ch, group)] - 1) * 100, p.max() - p.min())
            report(f"CH{ch + 1} {volts:g} V/div: " + ", ".join(
                f"{rate / 1e6:g} MSa/s {match.residual[(ch, group, n)][0]:+.2f} %, "
                f"full scale {match.fullscale[(ch, group, n)]}, core spread "
                f"{match.residual[(ch, group, n)][1]:.2f} codes"
                for n, rate in GAIN_MODES))
    except BaseException:
        scope.gain_match = old
        scope.settings = None
        raise
    scope.settings = None
    return match


def _scan_signals(scope: Scope) -> dict:
    """Return {(channel, group): [(volts per div, low code, high code), ...]} of the usable
    ranges, the largest amplitude first."""
    usable = {}
    for group, candidates in GAIN_CANDIDATES.items():
        for volts in candidates:
            scope.apply(Settings((volts,) * 4, ("DC",) * 4, 1e6, 4096, (0, 1, 2, 3)))
            trigger = Trigger(source=0, auto=True)
            scope.capture(trigger)
            frames = [scope.capture(trigger) for _ in range(2)]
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


def _match_inputs(scope: Scope, match, usable, report) -> None:
    """4 ADC inputs: fine gain codes [even, odd] of each signal channel on each ADC input
    it can use (input k needs k enabled channels below it). The target is the amplitude of
    the channel alone (input 0, even branch). The codes are the mean over the usable
    ranges (the error changes with the ADC coarse gain by up to 0.2 %)."""
    channels = sorted({ch for ch, _ in usable})
    for ch in channels:
        ranges = [(v, round((lo + hi) / 2)) for (c, _), rs in sorted(usable.items())
                  if c == ch for v, lo, hi in rs]
        refs = {v: scope._phase_amplitudes(ch, (ch,), INPUT_RATES[0], v, level,
                                           channel_gain=False).mean() for v, level in ranges}
        for k in range(min(ch, 3) + 1):
            chans = tuple(range(k)) + (ch,)
            codes = match.inputs[(ch, k)] = [0, 0]
            for _ in range(GAIN_PASSES):
                even, odd = _input_errors(scope, ch, chans, k, ranges, refs)
                if k:
                    codes[0] = _clamp_fine(codes[0] - round(even / FINE_GAIN_STEP))
                codes[1] = _clamp_fine(codes[1] - round(odd / FINE_GAIN_STEP))
                if max(abs(even), abs(odd)) < 0.001:
                    break
        for k in range(min(ch, 3) + 1):
            chans = tuple(range(k)) + (ch,)
            errors, spreads = [], []
            for v, level in ranges:
                a = scope._phase_amplitudes(ch, chans, INPUT_RATES[0], v, level,
                                            channel_gain=False).mean()
                p = scope._phase_amplitudes(ch, chans, INPUT_RATES[1], v, level,
                                            channel_gain=False)
                errors.append((a / refs[v] - 1) * 100)
                spreads.append(p.max() - p.min())
            worst = max(errors, key=abs)
            match.input_residual[(ch, k)] = (worst, max(spreads))
        report(f"CH{ch + 1} 4 ADC inputs: " + ", ".join(
            f"input {k + 1} codes {match.inputs[(ch, k)]} "
            f"{match.input_residual[(ch, k)][0]:+.2f} %, core spread "
            f"{match.input_residual[(ch, k)][1]:.2f} codes" for k in range(min(ch, 3) + 1)))


def _input_errors(scope: Scope, ch, chans, k, ranges, refs) -> tuple[float, float]:
    """Mean relative errors of the even and odd branch of channel `ch` on input `k`."""
    even, odd = [], []
    for v, level in ranges:
        a = scope._phase_amplitudes(ch, chans, INPUT_RATES[0], v, level,
                                    channel_gain=False).mean()
        p = scope._phase_amplitudes(ch, chans, INPUT_RATES[1], v, level, channel_gain=False)
        e = a / refs[v] - 1 if k else 0.0
        even.append(e)
        odd.append(p[1::2].mean() / p[0::2].mean() * (1 + e) - 1)
    return sum(even) / len(even), sum(odd) / len(odd)


def _clamp_fine(code: int) -> int:
    return max(FINE_GAIN_LIMIT[0], min(FINE_GAIN_LIMIT[1], code))


def _clamp_fullscale(code: int) -> int:
    return max(FULL_SCALE_LIMIT[0], min(FULL_SCALE_LIMIT[1], code))


def _match_fullscale(scope: Scope, match, ch, group, adc_inputs, rate, volts, level,
                     ref) -> float:
    """Full scale code from two points (the default, and 10 codes below)."""
    default = FULL_SCALE[adc_inputs]
    a0 = scope._phase_amplitudes(ch, (ch,), rate, volts, level, channel_gain=False,
                                 fullscale=default).mean()
    a1 = scope._phase_amplitudes(ch, (ch,), rate, volts, level, channel_gain=False,
                                 fullscale=default - 10).mean()
    per_code = (a1 / a0 - 1) / 10 or FULL_SCALE_STEP
    wanted = default - (ref / a0 - 1) / per_code
    match.fullscale[(ch, group, adc_inputs)] = _clamp_fullscale(round(wanted))
    match.extra.pop((ch, group, adc_inputs), None)
    return per_code


def _refine_fullscale(scope: Scope, match, ch, group, adc_inputs, rate, volts, level, ref,
                      per_code) -> None:
    """One more step from the code of the fit, then the extra factor for a rest that the
    code limits leave."""
    key = (ch, group, adc_inputs)
    amp = scope._phase_amplitudes(ch, (ch,), rate, volts, level, channel_gain=False,
                                  fullscale=match.fullscale[key]).mean()
    wanted = match.fullscale[key] - (ref / amp - 1) / per_code
    code = _clamp_fullscale(round(wanted))
    if code != match.fullscale[key]:
        match.fullscale[key] = code
        amp = scope._phase_amplitudes(ch, (ch,), rate, volts, level, channel_gain=False,
                                      fullscale=code).mean()
    if abs(ref / amp - 1) >= EXTRA_GAIN_MIN:
        match.extra[key] = ref / amp


def _match_branches(scope: Scope, match, adc_inputs, rate, found, report) -> None:
    keys = sorted(found, key=lambda k: (k[1] != 7, k))
    a, group = keys[0]
    volts = found[(a, group)][0]
    second = [ch for (ch, g) in found if g == group and ch > a]
    match.branch[adc_inputs] = [0] * 8
    for _ in range(GAIN_PASSES):
        # The branches belong to the ADC: use the mean of all signal channels of the group.
        deviation = {0: [0.0] * 8}
        firsts = [a] + second
        for ch in firsts:
            p = scope._phase_amplitudes(ch, (ch,), rate, volts, found[(ch, group)][3],
                                        channel_gain=False)
            deviation[0] = [d + (v / p.mean() - 1) / len(firsts)
                            for d, v in zip(deviation[0], p)]
        if adc_inputs == 2 and second:
            b = second[0]
            p = scope._phase_amplitudes(b, (a, b), rate, volts, found[(b, group)][3],
                                        channel_gain=False, source=a)
            deviation[1] = list(p / p.mean() - 1)
        errors = branch_errors(adc_inputs, deviation)
        codes = match.branch[adc_inputs]
        for k in range(8):
            codes[k] = _clamp_fine(codes[k] - round(errors[k] / FINE_GAIN_STEP))
        if max(map(abs, errors)) < 0.001:
            break
    if adc_inputs == 2 and second:
        b = second[0]
        level = found[(b, group)][3]
        code = match.fullscale[(b, group, 2)]
        alone = scope._phase_amplitudes(b, (b,), rate, volts, level, channel_gain=False,
                                        fullscale=code).mean()
        paired = scope._phase_amplitudes(b, (a, b), rate, volts, level, channel_gain=False,
                                         source=a, fullscale=code).mean()
        match.second = alone / paired
        report(f"{rate / 1e6:g} MSa/s second ADC input factor {match.second:.4f}")
    report(f"{rate / 1e6:g} MSa/s branch codes {match.branch[adc_inputs]}")


def phase_amplitudes(scope: Scope, ch: int, chans, rate: float, volts: float, level: int,
                     channel_gain: bool = True, source: int | None = None,
                     fullscale: int | None = None):
    """Amplitude in codes of each sample phase (index mod 8) of channel `ch`, measured
    GAIN_WINDOW from the rising edges, with the offset DAC dither over one code.
    `fullscale` replaces the register 0x55 code of the gain match."""
    chans = tuple(chans)
    depth = depths_for(lane_count(chans))[-1]
    scope.apply(Settings((volts,) * 4, ("DC",) * 4, rate, depth, chans))
    # apply() sends nothing for the same settings, so write the gain values here.
    scope._sync_adc_gain(scope.adc_inputs, chans, scope.settings.ranges, fullscale)
    order = lane_order(chans)
    gains = scope.stream_gains(scope.settings.ranges, scope.adc_inputs, order, chans,
                               channel_gain)
    if gains != scope._gains:
        scope._cmd(gain_packet(gains))
        scope._gains = gains
    trigger = Trigger(source=ch if source is None else source, level=level, auto=False)
    a, b = (round(t * scope.rate) for t in GAIN_WINDOW)
    step = scope.calibration.codes_per_step(ch, volts, scope.adc_inputs)
    base = scope._dacs[ch]
    high, low, count = np.zeros(8), np.zeros(8), 0
    scope.capture(trigger)
    try:
        for j in range(GAIN_FRAMES):
            scope._cmd(struct.pack("<BBH", OFFSET_COMMAND[ch], 0,
                                   min(0xFFFF, max(0, base + round((j / GAIN_FRAMES - 0.5)
                                                                   / step)))))
            frame = scope.capture(trigger)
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
        scope._cmd(struct.pack("<BBH", OFFSET_COMMAND[ch], 0, base))
    if count < GAIN_FRAMES // 2:
        raise CaptureError(f"CH{ch + 1}: too few frames with a rising edge at "
                           f"{rate / 1e6:g} MSa/s.")
    return (high - low) / count
