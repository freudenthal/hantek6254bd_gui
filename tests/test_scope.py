"""Device layer tests with a fake USB device. They need no scope (invariant I-03).

The expected command lists are written out by hand from bench_driver.py of hantek6254bd-mac
at commit f5476978 (references/hantek6254bd-mac.md sections 44 to 52).
"""

import struct

import pytest

from fake_usb import scope_device, usb_error
from hantek6254.device import CaptureError, Scope, Settings, SettingsError, Trigger
from hantek6254.device.scope import start_address, trigger_index
from hantek6254.device.timing import capture_window
from helpers import make_scope, writes


def spi_adc(register, value):
    return struct.pack("<BBBHBBB", 8, 0, 0, value, register, 4, 0)


def opened():
    scope, dev, clock = make_scope()
    scope.open()
    return scope, dev, clock


def table_words(dev):
    return struct.unpack("<577H", dev.ctrl_replies[(0xA2, 0x1600)])


def midpoint(words, base):
    return round((words[base] + words[base + 1]) / 2)


# Section 46: initialize_frontend().
DEFAULT_ROUTE = [spi_adc(0x3A, 0x0810), spi_adc(0x3B, 0x0204), spi_adc(0x0F, 0),
                 spi_adc(0x31, 0x0204), spi_adc(0x2A, 0x5550)]
WINDOW_INIT = struct.pack("<BBIHIH", 0x10, 0, 214828, 0, 205600, 0)
EXPECTED_INIT = (
    [struct.pack("<HIH", 0x0B, 100_000_000, 3), spi_adc(0x55, 63), WINDOW_INIT]
    + DEFAULT_ROUTE
    + [struct.pack("<HI", 0x0F, 99), WINDOW_INIT,
       bytes([8, 0, 0x36, 0x36, 0x36, 0x36, 1, 0]), bytes([8, 0, 6, 6, 6, 6, 1, 1])]
    + DEFAULT_ROUTE
    + [bytes([0x12, 0, 0x3D, 0, 0, 0])] * 2
    + [bytes([0, 0, 0x01, 0x62]), bytes([1, 0, 0x64, 0x70]), bytes([2, 0, 0x80, 0x69]),
       bytes([4, 0, 0xD9, 0x72]),
       struct.pack("<H4H16x", 0x1E, 1024, 1024, 1024, 1024),
       spi_adc(0x34, 0), spi_adc(0x35, 0), spi_adc(0x36, 0), spi_adc(0x37, 0),
       bytes([7, 0] + [132, 132, 124, 124] * 4 + [128] * 8),
       bytes([0x11, 0, 0, 0, 0, 0])]
)
FINE_ZERO = [spi_adc(r, 0) for r in range(0x34, 0x38)]


def route(code, low, high, clock):
    """Section 44 writes with the power-down of libhantek6xx4 (stage 107)."""
    return [spi_adc(0x0F, 0x0200), spi_adc(0x31, clock), spi_adc(0x0F, 0), spi_adc(0x33, 3),
            spi_adc(0x55, code), spi_adc(0x3A, low), spi_adc(0x3B, high)]


def test_open_runs_startup_calibration_and_frontend_init():
    scope, dev, clock = opened()
    log = dev.log
    calib = log.index(("ctrl_in", 0xA2, 0x1600, 0, 1154))
    assert ("ctrl_in", 0xA2, 0x15E0, 0, 8) in log[:calib]
    assert writes(dev, calib) == EXPECTED_INIT
    # Wake delays (4), then ADC 3 ms delays, the relay 4 ms and 50 ms delays.
    assert clock.sleeps[:4] == [0.002, 0.002, 0.002, 0.015]
    assert 0.004 in clock.sleeps and 0.05 in clock.sleeps
    assert len(scope.calibration.words) == 577


def test_open_rejects_bad_signature_and_closes():
    dev = scope_device()
    dev.ctrl_replies[(0xA2, 0x1600)] = bytes(1154)
    scope, dev, _ = make_scope(dev)
    with pytest.raises(CaptureError, match="signature"):
        scope.open()
    assert not scope.transport.is_open


def test_apply_four_channels_1v_dc_1msps():
    scope, dev, _ = opened()
    n = len(dev.log)
    rate = scope.apply(Settings((1.0,) * 4, ("DC",) * 4, 1_000_000, 4096, (0, 1, 2, 3)))
    assert rate == 1_000_000
    w = table_words(dev)
    expected = route(63, 0x0810, 0x0204, 0x0204) + [
        bytes([8, 0, 0x36, 0x36, 0x36, 0x36, 1, 0]), bytes([8, 0, 6, 6, 6, 6, 1, 1]),
        spi_adc(0x2A, 0),
    ] + FINE_ZERO + [struct.pack("<BBH", cmd, 0, midpoint(w, ch * 144 + 96 + 4))
         for ch, cmd in enumerate((0, 1, 2, 4))] + [
        struct.pack("<BBI", 0x0F, 0, 124),
        struct.pack("<BBIHIH", 0x10, 0, 393228, 0, 384000, 0),
    ]
    assert writes(dev, n) == expected


def test_apply_one_channel_1gsps_full_memory():
    scope, dev, _ = opened()
    n = len(dev.log)
    rate = scope.apply(Settings((0.05, 1.0, 1.0, 1.0), ("DC", "AC", "AC", "AC"),
                                1e9, 65536, (0,)))
    assert rate == 1e9
    w = table_words(dev)
    expected = route(25, 0x1010, 0x1010, 0x0001) + [
        bytes([8, 0, 0x2E, 0x32, 0x32, 0x32, 1, 0]), bytes([8, 0, 6, 2, 2, 2, 1, 1]),
        spi_adc(0x2B, 0x222),
    ] + FINE_ZERO + [
        struct.pack("<BBH", 0, 0, midpoint(w, 60)),
        struct.pack("<BBH", 1, 0, midpoint(w, 144 + 96)),
        struct.pack("<BBH", 2, 0, midpoint(w, 288 + 96)),
        struct.pack("<BBH", 4, 0, midpoint(w, 432 + 96)),
        struct.pack("<BBI", 0x0F, 0, 0),
        struct.pack("<BBIHIH", 0x10, 0, 13452, 0, 4096, 0),
    ]
    assert writes(dev, n) == expected


def test_apply_two_channels_route_and_gain_order():
    scope, dev, _ = opened()
    n = len(dev.log)
    scope.apply(Settings((1.0, 0.2, 1.0, 0.01), ("DC",) * 4, 5e8, 4096, (1, 3)))
    out = writes(dev, n)
    # Lanes: CH2 then CH4 (mux bits 3 and 1), two ADC inputs each.
    assert out[:7] == route(48, 0x0808, 0x0202, 0x0102)
    # Gain codes: CH2 0.2 V -> 5 in lane 0, CH4 0.01 V -> 7 in lane 1.
    assert out[9] == spi_adc(0x2B, 0x575)
    assert out[-2] == struct.pack("<BBI", 0x0F, 0, 0)


def test_apply_three_channels_puts_unused_channel_in_fourth_lane():
    scope, dev, _ = opened()
    n = len(dev.log)
    scope.apply(Settings((1.0,) * 4, ("DC",) * 4, 1e6, 4096, (0, 2, 3)))
    out = writes(dev, n)
    # Stage 107: input 4 samples CH2 (not enabled), not CH4 a second time.
    assert out[5:7] == [spi_adc(0x3A, 16 | 4 << 8), spi_adc(0x3B, 2 | 8 << 8)]
    assert scope.lanes == 4


def test_apply_same_settings_sends_nothing():
    scope, dev, _ = opened()
    s = Settings((1.0,) * 4, ("DC",) * 4, 1e6, 4096, (0, 1, 2, 3))
    scope.apply(s)
    n = len(dev.log)
    scope.apply(s)
    assert dev.log[n:] == []


def test_apply_rate_change_sends_only_divider_and_window():
    scope, dev, _ = opened()
    scope.apply(Settings((1.0,) * 4, ("DC",) * 4, 1e6, 4096, (0, 1, 2, 3)))
    n = len(dev.log)
    scope.apply(Settings((1.0,) * 4, ("DC",) * 4, 2.5e6, 4096, (0, 1, 2, 3)))
    assert [w[0] for w in writes(dev, n)] == [0x0F, 0x10]


@pytest.mark.parametrize("settings", [
    Settings(channels=()),
    Settings(channels=(1, 0)),
    Settings(channels=(0, 0)),
    Settings(channels=(4,)),
    Settings(ranges=(0.3, 1.0, 1.0, 1.0)),
    Settings(ranges=(1.0, 1.0, 1.0)),
    Settings(coupling=("GND", "DC", "DC", "DC")),
    Settings(depth=65536, channels=(0, 1)),
    Settings(depth=5000),
    Settings(rate=0),
])
def test_invalid_settings_raise(settings):
    scope, dev, _ = opened()
    n = len(dev.log)
    with pytest.raises(SettingsError):
        scope.apply(settings)
    assert dev.log[n:] == []


def test_arm_sends_trigger_then_only_arm_when_unchanged():
    scope, dev, _ = opened()
    scope.apply(Settings((1.0,) * 4, ("DC",) * 4, 1e6, 4096, (0, 1, 2, 3)))
    n = len(dev.log)
    trig = Trigger(source=2, falling=True, level=140.4, auto=False)
    scope.arm(trig)
    assert writes(dev, n) == [
        bytes([0x12, 0, 0x3D, 0, 0, 2]),
        bytes([0x11, 0, 0, 1, 0, 0]),
        bytes([7, 0] + [143, 143, 137, 137] * 4 + [140] * 8),
        bytes([3, 0, 0, 0]),
    ]
    n = len(dev.log)
    scope.arm(trig)
    assert writes(dev, n) == [bytes([3, 0, 0, 0])]


def test_arm_one_lane_interleave_and_level_clamp():
    scope, dev, _ = opened()
    scope.apply(Settings((1.0,) * 4, ("DC",) * 4, 1e9, 4096, (0,)))
    n = len(dev.log)
    scope.arm(Trigger(source=0, level=300, auto=True))
    assert writes(dev, n) == [
        bytes([0x12, 0, 0x04, 0, 3, 0]),
        bytes([0x11, 0, 0, 0, 0, 0]),
        bytes([7, 0] + [255, 255, 252, 252] * 4 + [255] * 8),
        bytes([3, 0, 1, 0]),
    ]


def test_arm_rejects_disabled_source_and_needs_apply():
    scope, dev, _ = opened()
    with pytest.raises(CaptureError):
        scope.arm(Trigger())
    scope.apply(Settings(channels=(0, 1)))
    with pytest.raises(SettingsError):
        scope.arm(Trigger(source=3))


def armed(trig=Trigger(source=0, level=150, auto=False), channels=(0, 1, 2, 3), depth=4096):
    scope, dev, clock = opened()
    scope.apply(Settings((1.0,) * 4, ("DC",) * 4, 1e6, depth, channels))
    scope.arm(trig)
    return scope, dev, clock


def test_poll_not_ready_returns_none():
    scope, dev, _ = armed()
    dev.bulk_replies.append(b"\x00")
    n = len(dev.log)
    assert scope.poll() is None
    assert writes(dev, n) == [bytes([6, 0])]


def test_poll_triggered_reads_and_splits_frame():
    scope, dev, _ = armed()
    data = bytes(i % 251 for i in range(16384))
    dev.bulk_replies.extend([b"\x03", struct.pack("<HHB", 0x9000, 0xC000, 5), data])
    n = len(dev.log)
    frame = scope.poll()
    assert writes(dev, n) == [bytes([6, 0]), bytes([0x0D, 0]),
                              struct.pack("<BBH", 0x0E, 0, 0x7000), bytes([5, 0, 0, 32])]
    assert dev.log[-2] == ("ctrl_in", 0xB2, 0, 0, 10)
    assert dev.log[-1] == ("read", 0x86, 16384)
    assert frame.triggered and frame.start_address == 0x7000
    # End 0xC000 - start 0x7000 = 5120 samples, post window 3072, phase 5: offset 0, delay 0.2.
    assert frame.trigger_index == 2048
    assert frame.data == tuple(data[i::4] for i in range(4))
    assert frame.channels == (0, 1, 2, 3) and frame.depth == 4096


def test_poll_three_channels_drops_fourth_lane():
    scope, dev, _ = armed(channels=(0, 1, 3))
    data = bytes(i % 4 for i in range(16384))
    dev.bulk_replies.extend([b"\x03", struct.pack("<HHB", 0x9000, 0xB000, 7), data])
    frame = scope.poll()
    assert frame.data == (bytes(4096), bytes([1]) * 4096, bytes([2]) * 4096)


def test_poll_auto_timeout_uses_end_address():
    scope, dev, _ = armed(Trigger(source=0, auto=True))
    dev.bulk_replies.extend([b"\x02", struct.pack("<HHB", 0x1234, 0x2000, 0), bytes(16384)])
    frame = scope.poll()
    assert not frame.triggered and frame.trigger_index is None
    assert frame.start_address == 0xE000


def test_poll_normal_without_edge_raises():
    scope, dev, _ = armed()
    dev.bulk_replies.append(b"\x02")
    with pytest.raises(CaptureError, match="no edge"):
        scope.poll()


def test_poll_trigger_index_outside_record_raises():
    # An end address equal to the trigger address puts the trigger before the record start.
    scope, dev, _ = armed()
    dev.bulk_replies.extend([b"\x03", struct.pack("<HHB", 0x9000, 0x9000, 0), bytes(16384)])
    with pytest.raises(CaptureError, match="outside"):
        scope.poll()


def test_poll_short_record_raises():
    scope, dev, _ = armed()
    dev.bulk_replies.extend([b"\x03", struct.pack("<HHB", 0x9000, 0xB000, 5), bytes(100)])
    with pytest.raises(CaptureError, match="Incomplete record"):
        scope.poll()


def test_poll_needs_arm():
    scope, dev, _ = opened()
    scope.apply(Settings())
    with pytest.raises(CaptureError):
        scope.poll()


def test_capture_polls_until_ready():
    scope, dev, clock = opened()
    scope.apply(Settings((1.0,) * 4, ("DC",) * 4, 1e6, 4096, (0, 1, 2, 3)))
    dev.bulk_replies.extend([b"\x00", b"\x00", b"\x03",
                             struct.pack("<HHB", 0x9000, 0xB000, 5), bytes(16384)])
    n = len(clock.sleeps)
    frame = scope.capture(Trigger(source=0, level=150, auto=False))
    assert frame.triggered
    assert clock.sleeps[n:] == [0.006, 0.006]


def test_capture_timeout_raises():
    scope, dev, clock = opened()
    scope.apply(Settings())
    for _ in range(1000):
        dev.bulk_replies.append(b"\x00")
    with pytest.raises(CaptureError, match="No frame"):
        scope.capture(Trigger(), timeout=0.05)


def test_formulas():
    assert start_address(0x1000, 0x5000, 0x4000, True) == 0xF000
    assert start_address(0x1000, 0x5000, 0x10000, True) == 0x5008   # 8-byte overrun
    assert start_address(0x1000, 0xFFFC, 0x10000, False) == 0x0004
    assert start_address(0x1000, 0x5000, 0x4000, False) == 0x1000
    # 1 lane, 1 MSa/s: post window 3072, phase 0 gives 7, delay 27 ticks = 0.216 samples.
    assert trigger_index(0x1000, 0x2000, 0x0000, 0, 1, 1e6, 384000) == 8192 - 3072 + 7
    # 4 lanes, 250 MSa/s: group 2, end - start = 5120 samples, delay 54 (rising) or 56 samples.
    after = capture_window(4096, 4, 250e6)[1]
    assert trigger_index(0x9000, 0xC000, 0x7000, 6, 4, 250e6, after, False, 2) == 2048 + 1 - 54
    assert trigger_index(0x9000, 0xC000, 0x7000, 6, 4, 250e6, after, True, 2) == 2048 + 1 - 56


def test_trigger_index_two_lanes_250_msa():
    # Post window 3072 samples = 6144 bytes. end - trigger - 6144 = 48: bit 3 is 0, offset +2.
    # Phase 5 (odd): offset +0. end - start = 10288 bytes = 5144 samples.
    after = capture_window(4096, 2, 250e6)[1]
    assert trigger_index(0x9000, 0xA830, 0x8000, 5, 2, 250e6, after, False, 2) == 2072 + 2 - 54
    # end - trigger - 6144 = 56: bit 3 is 1, offset +0. Phase 4 (even): offset +1.
    assert trigger_index(0x9000, 0xA838, 0x8000, 4, 2, 250e6, after, False, 2) == 2076 + 1 - 54
    # The same addresses at 125 MSa/s (multiplier 1) use (7 - phase) % 4.
    after = capture_window(4096, 2, 125e6)[1]
    assert trigger_index(0x9000, 0xA838, 0x8000, 4, 2, 125e6, after) == 5148 - 3072 + 3 - 27


# Captures on the scope (stage 100): lanes, depth, rate, falling, start, trigger address, end
# address, phase, and the edge crossing of the trigger level. The trigger address formula of
# hantek6254bd-mac gave an index 3.5 to 8 samples from the crossing for each of these.
MEASURED = [
    (1, 4096, 6250000.0, False, 0x0E90, 0x1690, 0x22A0, 7, 2062.92),
    (1, 4096, 125000000.0, False, 0xB600, 0xBE00, 0xCA18, 5, 2047.00),
    (1, 65536, 6250000.0, False, 0x1C68, 0x9C50, 0x1C60, 7, 32758.88),
    (1, 65536, 125000000.0, False, 0xAF18, 0x2EF8, 0xAF10, 7, 32733.00),
    (2, 4096, 1562500.0, True, 0x12A8, 0x22A8, 0x3AB8, 7, 2055.62),
    (2, 4096, 125000000.0, False, 0xB708, 0xC708, 0xDF28, 5, 2040.00),
    (2, 32768, 1562500.0, True, 0x1100, 0x90E8, 0x10F8, 7, 16379.66),
    (2, 32768, 125000000.0, False, 0xC228, 0x4200, 0xC220, 5, 16356.00),
    (4, 16384, 125000000.0, False, 0xBDD0, 0x3D90, 0xBDC8, 7, 8164.00),
    # 2 lanes at 250 MSa/s: the 4 combinations of end - trigger bit 3 and phase bit 0.
    (2, 4096, 250000000.0, False, 0x9970, 0xA970, 0xC1A8, 5, 2022.43),
    (2, 4096, 250000000.0, False, 0x2AE8, 0x3AE8, 0x5318, 5, 2020.35),
    (2, 4096, 250000000.0, False, 0x8D88, 0x9D88, 0xB5B8, 4, 2021.05),
    (2, 4096, 250000000.0, False, 0x4E08, 0x5E08, 0x7640, 6, 2023.05),
]


@pytest.mark.parametrize("lanes, depth, rate, falling, start, trig, end, phase, crossing", MEASURED)
def test_trigger_index_matches_measured_edge(lanes, depth, rate, falling, start, trig, end, phase,
                                             crossing):
    after = capture_window(depth, lanes, rate)[1]
    multiplier = max(1, round(rate / 125e6))
    index = trigger_index(trig, end, start, phase, lanes, rate, after, falling, multiplier)
    assert abs(index - crossing) <= 1


# Stage 105: amplitude table (cmd 0x1E) and zero trim.

from hantek6254.device.calibration import ZeroTrim, gain_packet  # noqa: E402
from hantek6254.device.scope import Frame  # noqa: E402

DEVICE_ID = "DSO 6000 V1.00"


def amplitude_reply(values):
    """values maps (channel, entry) to the words for 1, 2, and 4 ADC inputs."""
    words = [1024] * 288
    for (ch, entry), triple in values.items():
        words[(ch * 12 + entry) * 6:(ch * 12 + entry) * 6 + 3] = triple
    return struct.pack("<289H", *words, 0xFACF)


def test_open_reads_amplitude_table_and_device_id():
    scope, dev, _ = opened()
    assert ("ctrl_in", 0xA2, 0x1B00, 0, 578) in dev.log
    # scope_device() answers a blank table (zeros): no signature, so the gains are x1.
    assert not scope.amplitude.valid
    assert scope.device_id == DEVICE_ID and len(scope.zero_trim) == 0


def test_apply_sends_stream_gains_for_one_and_two_adc_inputs():
    dev = scope_device()
    dev.ctrl_replies[(0xA2, 0x1B00)] = amplitude_reply(
        {(0, 7): (1145, 1076, 1059), (1, 7): (1126, 1071, 1042)})
    scope, dev, _ = make_scope(dev)
    scope.open()
    assert scope.amplitude.valid
    n = len(dev.log)
    scope.apply(Settings((0.5,) * 4, ("DC",) * 4, 1e9, 4096, (0,)))
    out = writes(dev, n)
    g1 = round(1024 * 1145 / 1059)
    before, after = capture_window(4096, 1, 1e9)
    assert out[-3:] == [gain_packet((g1,) * 4), struct.pack("<BBI", 0x0F, 0, 0),
                        struct.pack("<BBIHIH", 0x10, 0, before, 0, after, 0)]
    # Two channels at 500 MSa/s: streams 0, 1 hold CH1 and 2, 3 hold CH2.
    n = len(dev.log)
    scope.apply(Settings((0.5,) * 4, ("DC",) * 4, 5e8, 4096, (0, 1)))
    a, b = round(1024 * 1076 / 1059), round(1024 * 1071 / 1042)
    assert gain_packet((a, a, b, b)) in writes(dev, n)
    # Four ADC inputs: x1 again.
    n = len(dev.log)
    scope.apply(Settings((0.5,) * 4, ("DC",) * 4, 1e6, 4096, (0, 1)))
    assert gain_packet((1024,) * 4) in writes(dev, n)
    n = len(dev.log)
    scope.apply(Settings((0.5,) * 4, ("DC",) * 4, 2e6, 4096, (0, 1)))
    assert all(w[0] != 0x1E for w in writes(dev, n))


def trim_file(tmp_path, entries, device=DEVICE_ID):
    trim = ZeroTrim(device=device)
    for ch, volts, multiplier, steps in entries:
        trim.set(ch, volts, multiplier, steps)
    path = tmp_path / "zero-trim.json"
    trim.save(path)
    return path


def test_zero_trim_adds_to_midpoint_and_follows_multiplier(tmp_path):
    path = trim_file(tmp_path, [(0, 1.0, 1, 40), (0, 1.0, 2, -25), (3, 1.0, 1, 7)])
    scope, dev, _ = make_scope(zero_trim_path=path)
    scope.open()
    assert len(scope.zero_trim) == 3
    w = table_words(dev)
    n = len(dev.log)
    scope.apply(Settings((1.0,) * 4, ("DC",) * 4, 1e6, 4096, (0, 1, 2, 3)))
    out = writes(dev, n)
    assert struct.pack("<BBH", 0, 0, midpoint(w, 96 + 4) + 40) in out
    assert struct.pack("<BBH", 4, 0, midpoint(w, 432 + 96 + 4) + 7) in out
    # 250 MSa/s: multiplier 2. Only the changed offsets are sent again.
    n = len(dev.log)
    scope.apply(Settings((1.0,) * 4, ("DC",) * 4, 2.5e8, 4096, (0, 1, 2, 3)))
    assert writes(dev, n) == [
        struct.pack("<BBH", 0, 0, midpoint(w, 96 + 4) - 25),
        struct.pack("<BBH", 4, 0, midpoint(w, 432 + 96 + 4)),
        struct.pack("<BBI", 0x0F, 0, 0),
        struct.pack("<BBIHIH", 0x10, 0, *capture_window(4096, 4, 2.5e8)[:1], 0,
                    capture_window(4096, 4, 2.5e8)[1], 0)]


def test_zero_trim_of_another_scope_is_not_used(tmp_path):
    path = trim_file(tmp_path, [(0, 1.0, 1, 40)], device="DSO 6000 OTHER")
    scope, _, _ = make_scope(zero_trim_path=path)
    scope.open()
    assert len(scope.zero_trim) == 0


def test_damaged_zero_trim_raises_and_closes(tmp_path):
    # Stage 160: a damaged user file is a CalibrationFileError, not a TransportError.
    from hantek6254.device.calibration import CalibrationFileError
    from hantek6254.usb import TransportError

    path = tmp_path / "zero-trim.json"
    path.write_text("{", encoding="utf-8")
    scope, _, _ = make_scope(zero_trim_path=path)
    with pytest.raises(CalibrationFileError, match="damaged") as info:
        scope.open()
    assert not isinstance(info.value, TransportError) and info.value.path == path
    assert not scope.transport.is_open


def test_damaged_gain_match_raises_and_closes(tmp_path):
    from hantek6254.device.calibration import CalibrationFileError
    from hantek6254.usb import TransportError

    path = tmp_path / "gain-match.json"
    path.write_text("[]", encoding="utf-8")
    scope, _, _ = make_scope(gain_match_path=path)
    with pytest.raises(CalibrationFileError, match="Gain match file") as info:
        scope.open()
    assert not isinstance(info.value, TransportError) and info.value.path == path
    assert not scope.transport.is_open


def model_capture(scope, error0, gain=0.9, span=None):
    """Replace capture(): the zero error moves with the DAC by gain x the predicted step."""
    base = {}

    def capture(trigger):
        data = []
        for ch in scope.channels:
            volts = scope.settings.ranges[ch]
            key = (ch, volts, scope.multiplier)
            mid = scope.calibration.midpoint(ch, volts, scope.adc_inputs)
            base.setdefault(key, mid)
            step = scope.calibration.codes_per_step(ch, volts, scope.adc_inputs)
            mean = 128 + error0(ch, volts) + (scope._dacs[ch] - base[key]) * step * gain
            low = int(mean // 1)
            high_count = round((mean - low) * 4096)
            data.append(bytes([low + 1]) * high_count + bytes([low]) * (4096 - high_count))
        return Frame(tuple(data), scope.channels, scope.rate, 4096, False, None, 0,
                     scope.settings)

    scope.capture = capture


def test_calibrate_zero_converges(tmp_path):
    dev = scope_device()
    # A table with a real DAC span (pair 13000, 44000) for every block.
    words = []
    for _ in range(4):
        block = [0] * 144
        for start in (60, 96, 132):
            block[start:start + 6] = [13000, 44000] * 3
        words += block
    dev.ctrl_replies[(0xA2, 0x1600)] = struct.pack("<577H", *words, 0xFBCF)
    scope, dev, _ = make_scope(dev)
    scope.open()
    model_capture(scope, lambda ch, v: (0.003 / v) * (1 + ch / 10) * 25 / 10)
    lines = []
    trim = scope.calibrate_zero(lines.append)
    assert len(lines) == 8  # multipliers 1, 2 (4 channels), 4 (2 sets), 8 (4 sets)
    assert len(trim.residual) == 4 * 12 * 4
    assert max(abs(e) for e in trim.residual.values()) <= 0.25
    assert trim.get(0, 0.002, 8) < 0 and trim.device == DEVICE_ID
    assert scope.zero_trim is trim and scope.settings is None
    trim.save(tmp_path / "t.json")
    assert ZeroTrim.load(tmp_path / "t.json", DEVICE_ID).steps == trim.steps


def test_calibrate_zero_rejects_a_connected_input():
    scope, dev, _ = opened()
    model_capture(scope, lambda ch, v: 80.0 if ch == 1 else 0.0)
    old = scope.zero_trim
    with pytest.raises(CaptureError, match="CH2 is not at 0 V"):
        scope.calibrate_zero(channels=(1,))
    assert scope.zero_trim is old


# Stage 106: gain match in apply() and calibrate_gain().

from hantek6254.device.calibration import (  # noqa: E402
    BRANCH_PHASES,
    FULL_SCALE,
    GainMatch,
    fine_gain_writes,
)


def match_file(tmp_path):
    match = GainMatch(DEVICE_ID)
    match.branch = {1: [5, -5, 10, 0, 0, 0, 0, 1], 2: [1, 2, 3, 4, 5, 6, 7, 8]}
    match.fullscale = {(0, 7, 1): 3, (0, 7, 2): 46, (1, 7, 2): 40}
    path = tmp_path / "gain-match.json"
    match.save(path)
    return path


def test_apply_writes_full_scale_and_fine_gains(tmp_path):
    scope, dev, _ = make_scope(gain_match_path=match_file(tmp_path))
    scope.open()
    assert len(scope.gain_match) == 3
    n = len(dev.log)
    scope.apply(Settings((0.5,) * 4, ("DC",) * 4, 1e9, 4096, (0,)))
    out = writes(dev, n)
    assert out[4] == spi_adc(0x55, 25)  # the route writes the default
    i = out.index(spi_adc(0x55, 3))
    assert out[i + 1:i + 5] == [spi_adc(r, v) for r, v in fine_gain_writes([5, -5, 10, 0, 0, 0,
                                                                            0, 1])]
    assert all(w[0] != 0x1E for w in out)  # the gain match gives x1: no cmd 0x1E
    # Two channels at 500 MSa/s: the shared code is the mean (43). CH2 on the second input
    # keeps 0.72 %: below 0.8 %, no cmd 0x1E.
    n = len(dev.log)
    scope.apply(Settings((0.5,) * 4, ("DC",) * 4, 5e8, 4096, (0, 1)))
    out = writes(dev, n)
    assert spi_adc(0x55, 43) in out and all(w[0] != 0x1E for w in out)
    # Four ADC inputs and no 4-input codes: the default code and fine gains 0.
    n = len(dev.log)
    scope.apply(Settings((0.5,) * 4, ("DC",) * 4, 1e6, 4096, (0, 1)))
    out = writes(dev, n)
    assert spi_adc(0x55, 63) in out and spi_adc(0x34, 0) in out and spi_adc(0x37, 0) in out


def test_apply_writes_four_input_codes_of_the_channels(tmp_path):
    match = GainMatch(DEVICE_ID)
    match.inputs = {(2, 0): [0, -30], (2, 1): [-50, -40], (3, 1): [-44, -38], (3, 2): [-60, -20]}
    path = tmp_path / "g.json"
    match.save(path)
    scope, dev, _ = make_scope(gain_match_path=path)
    scope.open()
    n = len(dev.log)
    scope.apply(Settings((0.5,) * 4, ("DC",) * 4, 1e6, 4096, (2, 3)))
    out = writes(dev, n)
    # CH3 on input 1, CH4 on input 2. CH1 on input 3 has no codes: the CH4 codes of input 3.
    # CH2 on input 4: no codes on that input, 0.
    for r, v in fine_gain_writes([0, -30, -44, -38, -60, -20, 0, 0]):
        assert spi_adc(r, v) in out
    # A new channel order: CH1 on input 1 uses the CH3 codes of input 1, CH3 on input 2 its own.
    n = len(dev.log)
    scope.apply(Settings((0.5,) * 4, ("DC",) * 4, 1e6, 4096, (0, 2)))
    out = writes(dev, n)
    for r, v in fine_gain_writes([0, -30, -50, -40, -60, -20, 0, 0]):
        assert spi_adc(r, v) in out


def test_apply_sends_rest_with_cmd_1e_when_large(tmp_path):
    match = GainMatch(DEVICE_ID)
    match.fullscale = {(0, 7, 2): 50, (1, 7, 2): 40}
    match.extra = {}
    path = tmp_path / "g.json"
    match.save(path)
    scope, dev, _ = make_scope(gain_match_path=path)
    scope.open()
    n = len(dev.log)
    scope.apply(Settings((0.5,) * 4, ("DC",) * 4, 5e8, 4096, (0, 1)))
    out = writes(dev, n)
    # Shared code 45: CH1 is 5 codes low (1 - 1.2 %), CH2 5 codes high (+1.2 %).
    g1, g2 = round(1024 * (1 - 0.012)), round(1024 * 1.012)
    assert gain_packet((g1, g1, g2, g2)) in out


def test_apply_without_gain_match_writes_defaults(tmp_path):
    scope, dev, _ = opened()
    n = len(dev.log)
    scope.apply(Settings((0.5,) * 4, ("DC",) * 4, 1e9, 4096, (0,)))
    out = writes(dev, n)
    fine = [w for w in out if w[:2] == bytes([8, 0]) and w[6] == 4 and w[5] in range(0x34, 0x38)]
    # The route powers the ADC down, so the fine gains are written again (all 0).
    assert out.count(spi_adc(0x55, 25)) == 1 and fine == FINE_ZERO
    assert all(w[0] != 0x1E for w in out)


def model_gain_capture(scope, signal=(0, 1)):
    """capture() of a scope with the compensation output on `signal` channels: mode gain
    errors, branch errors, register 0x55 and fine gain effects, and the cmd 0x1E gains."""
    import math

    mode_error = {(0, 1): -0.065, (1, 1): -0.052, (0, 2): -0.008, (1, 2): -0.015}
    branch_error = {1: [0.003, 0.010, -0.006, -0.007, 0.004, 0.001, -0.002, -0.003],
                    2: [0.003, 0.009, -0.006, -0.007, 0.006, 0.002, -0.004, -0.004]}
    # 4 ADC inputs (stage 107): error of a channel on input k (even branch), and of the odd
    # branch of each input against its even branch.
    input_error = {(1, 1): 0.006, (2, 1): 0.006, (2, 2): 0.007, (3, 1): 0.005, (3, 2): 0.007,
                   (3, 3): 0.0025}
    odd_error = (0.004, -0.0005, -0.003, -0.0012)
    golden = (math.sqrt(5) - 1) / 2

    def phase_gain(ch, phase):
        n = scope.adc_inputs
        if n == 4:
            k = scope.channels.index(ch)
            odd = phase % 2 == 1 and scope.rate >= 250e6
            return (1 + input_error.get((ch, k), 0.0) + (odd_error[k] if odd else 0.0)
                    + 0.000118 * scope._fine[2 * k + odd])
        first = scope.channels.index(ch) == 0
        branch = next(b for b, ps in BRANCH_PHASES[n].items() if phase in ps
                      and (n == 1 or (b <= 4) == first))
        stream = (phase // 2) if n == 1 else (phase % 4 >= 2) + (0 if first else 2)
        return ((1 + mode_error.get((ch, n), -0.01))
                * (1 - 0.0024 * (scope._fullscale - FULL_SCALE[n]))
                * (1 + branch_error[n][branch - 1] + 0.000118 * scope._fine[branch - 1])
                * scope._gains[stream] / 1024)

    def capture(trigger):
        import numpy as np

        depth = scope.depth
        volts = scope.settings.ranges
        i = np.arange(depth)
        dither = (i // 8 * golden) % 1
        if scope.rate > 2e6:
            high = i >= depth // 2
        else:
            high = (i // 500) % 2 == 1
        data = []
        for ch in scope.channels:
            if ch not in signal:
                data.append(bytes([128]) * depth)
                continue
            amp = 2.0 / volts[ch] * 25
            gains = np.array([phase_gain(ch, p) for p in range(8)])[i % 8]
            level = 128 + np.where(high, amp * gains, 0.0)
            data.append(np.clip(np.floor(level + dither), 0, 255).astype(np.uint8).tobytes())
        return Frame(tuple(data), scope.channels, scope.rate, depth, True, depth // 2, 0,
                     scope.settings)

    scope.capture = capture


def test_calibrate_gain_with_a_model():
    scope, dev, _ = opened()
    model_gain_capture(scope)
    lines = []
    match = scope.calibrate_gain(lines.append)
    assert "CH1 0.5 V/div" in lines[0] and "CH2 0.5 V/div" in lines[0]
    assert set(match.fullscale) == {(0, 7, 1), (0, 7, 2), (1, 7, 1), (1, 7, 2)}
    # 6.5 % low needs about 27 codes less than 25: the limit 0, and a rest in cmd 0x1E.
    assert match.fullscale[(0, 7, 1)] == 0 and (0, 7, 1) in match.extra
    assert 40 <= match.fullscale[(1, 7, 2)] <= 44
    for (ch, group, n), (error, spread) in match.residual.items():
        assert abs(error) < 0.5 and spread < 0.5, (ch, n, error, spread)
    assert scope.gain_match is match and scope.settings is None
    # 4 ADC inputs: CH1 can only be on input 1, CH2 on inputs 1 and 2.
    assert set(match.inputs) == {(0, 0), (1, 0), (1, 1)}
    assert match.inputs[(0, 0)][0] == 0 and abs(match.inputs[(0, 0)][1] + 34) <= 2
    assert abs(match.inputs[(1, 1)][0] + 51) <= 2


def test_calibrate_gain_four_inputs_with_a_model():
    scope, dev, _ = opened()
    model_gain_capture(scope, signal=(2, 3))
    lines = []
    match = scope.calibrate_gain(lines.append)
    assert set(match.inputs) == {(2, 0), (2, 1), (2, 2), (3, 0), (3, 1), (3, 2), (3, 3)}
    # Input 3: 0.7 % high needs -59 steps; the odd branch -0.3 % more needs about +25 less.
    assert abs(match.inputs[(3, 2)][0] + 59) <= 2 and abs(match.inputs[(3, 2)][1] + 34) <= 3
    assert abs(match.inputs[(3, 3)][0] + 21) <= 2
    for (ch, k), (error, spread) in match.input_residual.items():
        assert abs(error) < 0.1 and spread < 0.2, (ch, k, error, spread)
    assert any("CH4 4 ADC inputs" in line and "input 4" in line for line in lines)
    # A 3-channel set (CH1, CH2, CH3) puts CH4 on the fourth input: CH3 uses its input 3 codes.
    assert scope.gain_match.codes(4, (0, 1, 2))[4:6] == tuple(match.inputs[(2, 2)])


def test_calibrate_gain_needs_a_signal():
    scope, dev, _ = opened()
    model_gain_capture(scope, signal=())
    old = scope.gain_match
    with pytest.raises(CaptureError, match="No input has a usable square wave"):
        scope.calibrate_gain()
    assert scope.gain_match is old


# Stage 150: device-layer error paths.

from hantek6254.device.calibration import FULL_SCALE_LIMIT, FULL_SCALE_STEP  # noqa: E402


class Constant:
    def __init__(self, value):
        self.value = value

    def mean(self):
        return self.value


def test_match_fullscale_falls_back_to_the_nominal_slope():
    # G-16: equal amplitudes at both codes give a zero slope; the fallback must not crash.
    scope, dev, _ = opened()
    scope._phase_amplitudes = lambda *args, **kwargs: Constant(50.0)
    match = GainMatch(DEVICE_ID)
    per_code = scope._match_fullscale(match, 0, 7, 1, 1e9, 0.5, 128, 50.0 * 1.01)
    assert per_code == FULL_SCALE_STEP
    code = match.fullscale[(0, 7, 1)]
    assert FULL_SCALE_LIMIT[0] <= code <= FULL_SCALE_LIMIT[1]
    assert code == round(FULL_SCALE[1] - 0.01 / FULL_SCALE_STEP)


def test_validate_refuses_a_rate_too_low_for_the_window():
    scope, dev, _ = opened()
    n = len(dev.log)
    with pytest.raises(SettingsError, match="too low for depth 4096"):
        scope.apply(Settings((1.0,) * 4, ("DC",) * 4, 10, 4096, (0, 1, 2, 3)))
    assert writes(dev, n) == []
    # 100 Sa/s is above the limit (about 89 Sa/s at depth 4096).
    assert Scope.validate(Settings((1.0,) * 4, ("DC",) * 4, 100, 4096, (0, 1, 2, 3)))


def fail_first_relay_write(dev):
    """Make the first relay write (8, 0, relay bytes, 1, 0) raise once. An ADC SPI write also
    starts with 8, 0, but its byte 2 is 0."""
    real = dev.write
    failed = []

    def write(endpoint, data, timeout=None):
        data = bytes(data)
        if (not failed and len(data) == 8 and data[:2] == b"\x08\x00" and data[2]
                and data[6:] == b"\x01\x00"):
            failed.append(data)
            dev.log.append(("write", endpoint, data))
            raise usb_error(-1)
        return real(endpoint, data, timeout)

    dev.write = write
    return failed


def test_apply_after_a_write_error_sends_all_again():
    from hantek6254.device.scope import gain_register
    from hantek6254.usb import TransportError

    scope, dev, _ = opened()
    scope.apply(Settings((1.0,) * 4, ("DC",) * 4, 1e6, 4096, (0, 1, 2, 3)))
    failed = fail_first_relay_write(dev)
    changed = Settings((0.5,) * 4, ("DC",) * 4, 1e6, 4096, (0, 1, 2, 3))
    with pytest.raises(TransportError):
        scope.apply(changed)
    assert failed and scope.settings is None
    n = len(dev.log)
    scope.apply(changed)
    out = writes(dev, n)
    registers = [w[5] for w in out if len(w) == 8 and w[:3] == b"\x08\x00\x00"]
    assert 0x3A in registers and 0x3B in registers
    assert failed[0] in out
    assert spi_adc(*gain_register(changed.ranges, (0, 1, 2, 3), 4)) in out
    assert scope.settings == changed


def test_poll_short_status_reply_raises():
    scope, dev, _ = armed()
    dev.bulk_replies.append(b"")
    with pytest.raises(CaptureError, match="Short status reply: 0 bytes"):
        scope.poll()
    assert scope._armed is None


def test_poll_short_address_reply_raises():
    scope, dev, _ = armed()
    dev.bulk_replies.extend([b"\x03", b"\x00\x90"])
    with pytest.raises(CaptureError, match="Short address reply: 2 bytes"):
        scope.poll()
    assert scope._armed is None


def test_poll_error_after_ready_leaves_capture_not_armed():
    scope, dev, _ = armed()
    dev.bulk_replies.append(b"\x00")
    assert scope.poll() is None and scope._armed is not None
    dev.bulk_replies.extend([b"\x03", struct.pack("<HHB", 0x9000, 0xB000, 5), bytes(100)])
    with pytest.raises(CaptureError, match="Incomplete record"):
        scope.poll()
    assert scope._armed is None


# Stage 250: limit codes of a saturated ADC at the cmd 0x1E gains (G-19).

from hantek6254.device.calibration import clip_codes, limit_codes  # noqa: E402


def test_limit_codes_measured_on_the_scope():
    assert limit_codes(1024) == (0, 255)
    assert limit_codes(1107) == limit_codes(1040) == (0, 255)   # past 0-255: the FPGA clamps
    assert limit_codes(1000) == (3, 252)
    assert limit_codes(960) == (8, 247)


def test_clip_codes_follow_the_streams():
    assert clip_codes((1024,) * 4, (0, 1, 2, 3)) == ((0, 255),) * 4
    assert clip_codes((1024, 1024, 1000, 1000), (0, 0, 1, 1)) == \
        ((0, 255), (3, 252), (0, 255), (0, 255))
    assert clip_codes((1024, 1000, 1107, 960), (2,) * 4) == \
        ((0, 255), (0, 255), (8, 247), (0, 255))


def test_frame_has_the_clip_codes_of_the_sent_gains():
    dev = scope_device()
    dev.ctrl_replies[(0xA2, 0x1B00)] = amplitude_reply({(0, 7): (1000, 1059, 1059)})
    scope, dev, _ = make_scope(dev)
    scope.open()
    scope.apply(Settings((0.5,) * 4, ("DC",) * 4, 1e9, 4096, (0,)))
    gain = round(1024 * 1000 / 1059)
    assert scope._gains == (gain,) * 4 and limit_codes(gain)[0] > 0
    scope.arm(Trigger(source=0, auto=True))
    dev.bulk_replies.extend([b"\x02", struct.pack("<HHB", 0x1234, 0x2000, 0), bytes(4096)])
    frame = scope.poll()
    assert frame.clip_codes == (limit_codes(gain),) + ((0, 255),) * 3
