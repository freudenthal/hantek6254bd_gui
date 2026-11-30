"""Volts correction (stage 135): file, scope load, trigger code, decode, records. No scope
needed (invariant I-03)."""

import csv
import json
import struct

import numpy as np
import pytest

from fake_usb import finder_for, scope_device
from hantek6254.acquisition import SimulatedScope, decode
from hantek6254.analysis import Record, RecordError
from hantek6254.device import CaptureError, Scope, Settings, Trigger
from hantek6254.device.calibration import (
    CalibrationError,
    VoltsCal,
    default_trim_path,
    default_volts_path,
)
from hantek6254.device.scope import Frame
from hantek6254.usb import Transport

DEVICE_ID = "DSO 6000 V1.00"   # the id string of the fake scope


def cal_file(tmp_path, device=DEVICE_ID, factors=None):
    cal = VoltsCal(device=device, reference="test")
    for (ch, vdiv), f in (factors or {(2, 1.0): 1.05, (0, 0.01): 1.055}).items():
        cal.set(ch, vdiv, f)
    path = tmp_path / "volts-cal.json"
    cal.save(path)
    return path


def make_scope(**options):
    dev = scope_device()
    transport = Transport(backend=object(), finder=finder_for(dev), sleep=lambda s: None)
    clock = iter(range(10 ** 6)).__next__
    return Scope(transport, sleep=lambda s: None, clock=lambda: clock() * 1e-3,
                 **options), dev


def writes(dev, start=0):
    return [e[2] for e in dev.log[start:] if e[0] == "write"]


# File

def test_round_trip_and_default_factor(tmp_path):
    path = cal_file(tmp_path)
    cal = VoltsCal.load(path, DEVICE_ID)
    assert len(cal) == 2 and cal.reference == "test"
    assert cal.factor(2, 1.0) == 1.05 and cal.factor(0, 0.01) == 1.055
    assert cal.factor(1, 1.0) == 1.0 and cal.factor(2, 0.5) == 1.0
    assert cal.gains((0.01, 1.0, 1.0, 2.0)) == (1.055, 1.0, 1.05, 1.0)
    data = json.loads(path.read_text())
    assert data["version"] == 1 and data["device"] == DEVICE_ID
    assert sorted(data["gain"]) == [[0, 2, 1.055], [2, 8, 1.05]]


def test_missing_file_and_other_scope_give_no_correction(tmp_path):
    assert len(VoltsCal.load(tmp_path / "none.json", DEVICE_ID)) == 0
    other = VoltsCal.load(cal_file(tmp_path, device="another scope"), DEVICE_ID)
    assert len(other) == 0 and other.device == DEVICE_ID


@pytest.mark.parametrize("text", [
    "not json",
    json.dumps({"version": 2, "device": DEVICE_ID, "gain": []}),
    json.dumps({"version": 1, "device": DEVICE_ID, "gain": [[0, 2, 1.3]]}),
    json.dumps({"version": 1, "device": DEVICE_ID, "gain": [[4, 2, 1.0]]}),
    json.dumps({"version": 1, "device": DEVICE_ID, "gain": [[0, 12, 1.0]]}),
    json.dumps({"version": 1, "device": DEVICE_ID}),
])
def test_damaged_file_raises(tmp_path, text):
    path = tmp_path / "volts-cal.json"
    path.write_text(text)
    with pytest.raises(CalibrationError):
        VoltsCal.load(path, DEVICE_ID)


def test_set_refuses_a_factor_out_of_limits():
    with pytest.raises(CalibrationError, match="CH3 at 0.1 V/div"):
        VoltsCal().set(2, 0.1, 10.4)


def test_default_path_is_next_to_the_zero_trim():
    assert default_volts_path() == default_trim_path().with_name("volts-cal.json")


# Scope

def test_scope_without_path_has_no_correction(tmp_path):
    scope, _ = make_scope()
    scope.open()
    assert len(scope.volts_cal) == 0


def test_damaged_file_stops_open(tmp_path):
    path = tmp_path / "volts-cal.json"
    path.write_text("{}")
    scope, _ = make_scope(volts_cal_path=path)
    with pytest.raises(CaptureError, match="Volts correction"):
        scope.open()


def test_trigger_code_is_at_the_corrected_volts(tmp_path):
    scope, dev = make_scope(volts_cal_path=cal_file(tmp_path))
    scope.open()
    scope.apply(Settings((1.0,) * 4, ("DC",) * 4, 1e6, 4096, (0, 1, 2, 3)))
    n = len(dev.log)
    # Nominal code 153 = +1 V at 1 V/div. CH3 reads 5 % low: +1 V is code 128 + 25 / 1.05.
    scope.arm(Trigger(source=2, falling=False, level=153, auto=False))
    assert bytes([7, 0] + [155, 155, 149, 149] * 4 + [152] * 8) in writes(dev, n)
    # CH2 has no factor: the code does not change.
    n = len(dev.log)
    scope.arm(Trigger(source=1, falling=False, level=153, auto=False))
    assert bytes([7, 0] + [156, 156, 150, 150] * 4 + [153] * 8) in writes(dev, n)


def test_frame_has_the_factors_of_its_ranges(tmp_path):
    scope, dev = make_scope(volts_cal_path=cal_file(tmp_path))
    scope.open()
    scope.apply(Settings((0.01, 1.0, 1.0, 2.0), ("DC",) * 4, 1e6, 4096, (0, 1, 2, 3)))
    dev.bulk_replies.extend([b"\x03", struct.pack("<HHB", 0x9000, 0xB000, 5), bytes(16384)])
    frame = scope.capture(Trigger(source=0, level=150, auto=False))
    assert frame.gains == (1.055, 1.0, 1.05, 1.0)


# Decode and records

def frame_with(gains):
    with SimulatedScope() as sim:
        sim.apply(Settings(ranges=(1.0, 0.5, 1.0, 1.0), coupling=("DC",) * 4, rate=1e6,
                           depth=4096, channels=(0, 1)))
        frame = sim.capture(Trigger(source=0, level=153))
    return Frame(frame.data, frame.channels, frame.rate, frame.depth, frame.triggered,
                 frame.trigger_index, frame.start_address, frame.settings, gains)


def test_decode_multiplies_by_the_factor():
    plain, corrected = decode(frame_with((1.0,) * 4)), decode(frame_with((1.04, 0.98, 1, 1)))
    assert np.allclose(corrected.volts[0], plain.volts[0] * 1.04)
    assert np.allclose(corrected.volts[1], plain.volts[1] * 0.98)


def test_record_keeps_the_factors(tmp_path):
    frame = frame_with((1.04, 0.98, 1.0, 1.0))
    rec = Record.from_frame(frame, (1, 1, 1, 1), Trigger(source=0, level=153), 1.0, 0.5e-3)
    assert rec.gains == (1.04, 0.98, 1.0, 1.0)
    assert np.allclose(rec.waveform().volts[0], decode(frame).volts[0])
    path = tmp_path / "r.hk6254"
    rec.save(path)
    assert json.loads(path.read_text())["gains"] == [1.04, 0.98, 1.0, 1.0]
    loaded = Record.load(path)
    assert loaded.gains == rec.gains
    rec.write_csv(tmp_path / "r.csv")
    with open(tmp_path / "r.csv", newline="") as f:
        rows = list(csv.reader(f))
    assert np.isclose(float(rows[1][1]), rec.waveform().volts[0][0])


def test_record_without_factors_has_no_gains_key(tmp_path):
    rec = Record.from_frame(frame_with((1.0,) * 4), (1, 1, 1, 1), Trigger(source=0, level=153),
                            1.0, 0.5e-3)
    assert "gains" not in rec.to_json()
    data = rec.to_json()
    assert Record.from_json(data).gains == (1.0,) * 4


@pytest.mark.parametrize("gains", [[1.0, 1.0, 1.0], [1.0, 1.0, 1.0, 2.0], [1, 1, 1, True],
                                   "1,1,1,1"])
def test_bad_gains_raise(gains):
    rec = Record.from_frame(frame_with((1.0,) * 4), (1, 1, 1, 1), Trigger(source=0, level=153),
                            1.0, 0.5e-3)
    data = rec.to_json()
    data["gains"] = gains
    with pytest.raises(RecordError, match="gains"):
        Record.from_json(data)
