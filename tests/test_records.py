import base64
import csv
import json

import numpy as np
import pytest

from hantek6254.acquisition import SimulatedScope
from hantek6254.analysis import Record, RecordError
import dataclasses

from hantek6254.device import Settings, Trigger


def capture(channels=(0, 1, 2, 3), depth=4096):
    with SimulatedScope() as scope:
        scope.apply(Settings(ranges=(1.0, 0.5, 1.0, 1.0), coupling=("DC", "AC", "DC", "DC"),
                             rate=1e6, depth=depth, channels=channels))
        return scope.capture(Trigger(source=channels[0], level=153))


def record(**kwargs):
    frame = capture(**kwargs)
    return Record.from_frame(frame, (1, 10, 1, 1), Trigger(source=frame.channels[0], level=153),
                             1.0, 0.5e-3)


def upstream_like(**changes):
    """A file with the header values of SAMPLE-CH1-CH2.hk6254 (hantek6254bd-mac)."""
    raw = [bytes([0xB1] * 4096), bytes([0x9B] * 4096), bytes([0x80] * 4096),
           bytes([0x81] * 4096)]
    data = {"raw": [base64.b64encode(r).decode() for r in raw], "rate": 801282.0512820513,
            "scales": [0.1, 0.2, 0.5, 0.5], "probes": [1, 1, 1, 1],
            "couplings": ["DC", "DC", "DC", "DC"], "source": 0, "slope": "Rising",
            "level": 0.11, "trigger_index": 2050, "time_div": 0.0002, "version": 1,
            "channels": [1, 2, 3, 4]}
    data.update(changes)
    return data


def write(tmp_path, data, name="r.hk6254"):
    path = tmp_path / name
    path.write_text(json.dumps(data, separators=(",", ":")))
    return path


def test_round_trip(tmp_path):
    rec = record()
    path = tmp_path / "a.hk6254"
    rec.save(path)
    loaded = Record.load(path)
    assert loaded == rec
    assert list(tmp_path.iterdir()) == [path]   # no temporary file stays
    data = json.loads(path.read_text())
    assert data["version"] == 1 and data["channels"] == [1, 2, 3, 4]
    assert data["probes"] == [1, 10, 1, 1] and data["level"] == 1.0
    assert set(data) == {"raw", "rate", "scales", "probes", "couplings", "source", "slope",
                         "level", "trigger_index", "time_div", "version", "channels"}


@pytest.mark.parametrize("channels,version", [((0, 2), 2), ((0, 1, 2), 2), ((0,), 1),
                                               ((1,), 2)])
def test_version_by_channels(tmp_path, channels, version):
    rec = record(channels=channels)
    rec.save(tmp_path / "a.hk6254")
    assert json.loads((tmp_path / "a.hk6254").read_text())["version"] == version
    assert Record.load(tmp_path / "a.hk6254").channels == channels


def test_deep_record_round_trip(tmp_path):
    rec = record(channels=(0,), depth=65536)
    rec.save(tmp_path / "a.hk6254")
    assert Record.load(tmp_path / "a.hk6254").raw == rec.raw


def test_upstream_file_loads(tmp_path):
    rec = Record.load(write(tmp_path, upstream_like()))
    assert rec.channels == (0, 1, 2, 3) and rec.depth == 4096 and rec.trigger_index == 2050
    assert rec.scales == (0.1, 0.2, 0.5, 0.5) and rec.level == 0.11
    wave = rec.waveform()
    assert wave.volts[0][0] == pytest.approx((0xB1 - 128) * 0.1 / 25)
    assert wave.time[2050] == 0.0 and wave.triggered


def test_waveform_uses_average_and_probes(tmp_path):
    avg = [[130.5] * 4096] * 4
    rec = Record.load(write(tmp_path, upstream_like(averages=4, average=avg,
                                                    probes=[10, 1, 1, 100])))
    assert rec.waveform().volts[0][0] == pytest.approx(2.5 * 0.1 * 10 / 25)
    rec.write_csv(tmp_path / "a.csv")
    header = (tmp_path / "a.csv").read_text().splitlines()[0]
    assert header.startswith("time_s,CH1_avg_V")


@pytest.mark.parametrize("changes,message", [
    ({"version": 3}, "version"),
    ({"channels": [2, 1, 3, 4]}, "channel list"),
    ({"channels": [1, 2, 3, 5]}, "channel list"),
    ({"channels": [1, 2, 4, 3]}, "channel list"),
    ({"version": 1, "channels": [1, 2, 4]}, "channel count"),
    ({"raw": ["@@@@"] * 4}, "base64"),
    ({"rate": 0}, "out of range"),
    ({"rate": 2e9}, "out of range"),
    ({"time_div": 2000}, "out of range"),
    ({"level": "1"}, "numbers"),
    ({"source": 3, "channels": [1, 2, 3], "version": 2}, "channel count"),
    ({"slope": "Up"}, "slope"),
    ({"trigger_index": 4096}, "trigger index"),
    ({"trigger_index": 1.5}, "trigger index"),
    ({"scales": [0.1, 0.2, 0.3, 0.5]}, "not supported"),
    ({"probes": [1, 1, 1, 5]}, "not supported"),
    ({"couplings": ["DC", "DC", "GND", "DC"]}, "not supported"),
    ({"scales": [0.1, 0.2, 0.5]}, "4 values"),
    ({"averages": 2}, "average count"),
    ({"averages": 65, "average": [[128] * 4096] * 4}, "average count"),
    ({"averages": 2, "average": [[300] * 4096] * 4}, "averaged samples"),
    ({"extra": 1}, "Unknown keys"),
])
def test_bad_files_are_rejected(tmp_path, changes, message):
    with pytest.raises(RecordError, match=message):
        Record.load(write(tmp_path, upstream_like(**changes)))


def test_bad_depths_and_missing_keys(tmp_path):
    short = [base64.b64encode(bytes(1000)).decode()] * 4
    with pytest.raises(RecordError, match="depth"):
        Record.load(write(tmp_path, upstream_like(raw=short)))
    big = [base64.b64encode(bytes(32768)).decode()] * 4
    with pytest.raises(RecordError, match="memory"):
        Record.load(write(tmp_path, upstream_like(raw=big)))
    data = upstream_like()
    del data["slope"]
    with pytest.raises(RecordError, match="valid record"):
        Record.load(write(tmp_path, data))


def test_not_json_too_large_and_missing(tmp_path):
    (tmp_path / "x.hk6254").write_text("hello")
    with pytest.raises(RecordError, match="not JSON"):
        Record.load(tmp_path / "x.hk6254")
    (tmp_path / "big.hk6254").write_bytes(b" " * 8_000_001)
    with pytest.raises(RecordError, match="too large"):
        Record.load(tmp_path / "big.hk6254")
    with pytest.raises(RecordError, match="Cannot read"):
        Record.load(tmp_path / "none.hk6254")


def test_csv_export(tmp_path):
    rec = record(channels=(0, 1))
    rec.write_csv(tmp_path / "a.csv")
    with open(tmp_path / "a.csv", newline="") as f:
        rows = list(csv.reader(f))
    assert rows[0] == ["time_s", "CH1_V", "CH2_V", "CH1_code", "CH2_code"]
    assert len(rows) == 4097
    k = rec.origin
    assert float(rows[1 + k][0]) == 0.0
    code = rec.raw[1][k]
    assert int(rows[1 + k][4]) == code
    assert float(rows[1 + k][2]) == pytest.approx((code - 128) * 0.5 * 10 / 25)
    assert float(rows[2][0]) - float(rows[1][0]) == pytest.approx(1 / rec.rate)


def test_from_frame_settings():
    rec = record()
    assert rec.scales == (1.0, 0.5, 1.0, 1.0) and rec.couplings[1] == "AC"
    assert rec.slope == "Rising" and rec.source == 0 and rec.time_div == 0.5e-3
    assert rec.settings.depth == 4096 and rec.trigger_index == 2048
    wave = rec.waveform()
    assert np.ptp(wave.volts[0]) == pytest.approx(2.0, abs=0.1)


# Stage 250: clip codes of a saturated ADC (G-19).

def test_clip_codes_round_trip(tmp_path):
    rec = record(channels=(0, 1))
    assert rec.clip_codes == ((0, 255),) * 4
    raw = (bytes([252]) * rec.depth, rec.raw[1])
    rec = dataclasses.replace(rec, raw=raw, clip_codes=((3, 252), (0, 255), (0, 255), (0, 255)))
    path = tmp_path / "c.hk6254"
    rec.save(path)
    assert json.loads(path.read_text())["clip_codes"] == [[3, 252], [0, 255], [0, 255], [0, 255]]
    loaded = Record.load(path)
    assert loaded == rec and loaded.waveform().clipped == (True, False)


def test_clip_codes_from_frame():
    frame = capture(channels=(0,))
    frame = dataclasses.replace(frame, clip_codes=((8, 247),) + ((0, 255),) * 3)
    rec = Record.from_frame(frame, (1, 1, 1, 1), Trigger(), 1.0, 0.5e-3)
    assert rec.clip_codes == frame.clip_codes


@pytest.mark.parametrize("value", [
    [0, 255], [[0, 255]] * 3, [[0, 255]] * 3 + [[0, 300]], [[0, 255]] * 3 + [[200, 100]],
    [[0, 255]] * 3 + [[True, 255]], [[0, 255]] * 3 + [[128, 255]], [[0, 255]] * 3 + [[3.0, 252]],
    "x",
])
def test_bad_clip_codes_are_rejected(tmp_path, value):
    with pytest.raises(RecordError, match="clip codes"):
        Record.load(write(tmp_path, upstream_like(clip_codes=value)))
