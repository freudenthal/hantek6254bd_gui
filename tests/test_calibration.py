"""Calibration table tests (references/hantek6254bd-mac.md section 60)."""

import struct

import pytest

from hantek6254.device.calibration import SIGNATURE, Calibration, CalibrationError


def table(words=None):
    words = list(range(576)) if words is None else words
    return struct.pack("<577H", *words, SIGNATURE)


def test_parse_and_round_trip():
    data = table()
    cal = Calibration.from_bytes(data)
    assert cal.words[:3] == (0, 1, 2) and cal.words[-1] == SIGNATURE
    assert cal.to_bytes() == data


@pytest.mark.parametrize("data, match", [
    (bytes(1154), "signature is 0x0000"),
    (bytes(1152), "1152 bytes"),
])
def test_bad_table_raises(data, match):
    with pytest.raises(CalibrationError, match=match):
        Calibration.from_bytes(data)


def test_midpoint_blocks():
    cal = Calibration.from_bytes(table())
    # Block 60 for <= 0.1 V/div, 96 for <= 1 V/div, 132 above. Pair 0, 2, 4 for 1, 2, 4 inputs.
    assert cal.midpoint(0, 0.002, 4) == round((64 + 65) / 2)
    assert cal.midpoint(0, 0.1, 1) == round((60 + 61) / 2)
    assert cal.midpoint(1, 0.2, 2) == round((144 + 98 + 144 + 99) / 2)
    assert cal.midpoint(1, 1.0, 2) == round((144 + 98 + 144 + 99) / 2)
    assert cal.midpoint(3, 2.0, 1) == round((432 + 132 + 432 + 133) / 2)
    assert cal.midpoint(3, 10.0, 1) == round((432 + 132 + 432 + 133) / 2)


def test_midpoint_rejects_bad_arguments():
    cal = Calibration.uniform()
    with pytest.raises(CalibrationError):
        cal.midpoint(4, 1.0, 4)
    with pytest.raises(CalibrationError):
        cal.midpoint(0, 1.0, 3)


def test_missing_lists_unset_used_words():
    words = [0xFFFF] * 576
    for ch in range(4):
        for block in (60, 96, 132):
            for k in range(12):
                words[ch * 144 + block + k] = 0x8000
    assert Calibration.from_bytes(table(words)).missing() == []
    words[96] = 0xFFFF       # used: channel 0, block 96, pair word 0
    words[60 + 6] = 0xFFFF   # not used: word 6 of a block
    assert Calibration.from_bytes(table(words)).missing() == [96]


def test_uniform():
    cal = Calibration.uniform(0x7000)
    assert cal.midpoint(2, 0.5, 4) == 0x7000 and cal.missing() == []


# Stage 105: amplitude table, cmd 0x1E packet, zero trim.

from hantek6254.device.calibration import (  # noqa: E402
    AMPLITUDE_SIGNATURE,
    AmplitudeTable,
    ZeroTrim,
    default_trim_path,
    gain_packet,
    stream_channels,
)


def amplitude_bytes(entries=None, signature=AMPLITUDE_SIGNATURE):
    """Words (channel*12 + entry)*6 + mode. entries maps (channel, entry) to 3 words."""
    words = [1024] * 288
    for (ch, entry), values in (entries or {}).items():
        words[(ch * 12 + entry) * 6:(ch * 12 + entry) * 6 + 3] = values
    return struct.pack("<289H", *words, signature)


def test_amplitude_table_parse_and_fallback():
    table = AmplitudeTable.from_bytes(amplitude_bytes({(0, 7): (1145, 1076, 1059)}))
    assert table.valid and table.raw(0, 0.5, 1) == 1145 and table.raw(0, 1.0, 4) == 1059
    for bad in (amplitude_bytes(signature=0xFFFF), bytes(10)):
        fallback = AmplitudeTable.from_bytes(bad)
        assert not fallback.valid and fallback.gain(0, 0.5, 1) == 1024


def test_amplitude_table_range_entries_and_limit():
    table = AmplitudeTable.from_bytes(amplitude_bytes({
        (1, 5): (1166, 1094, 1032), (1, 7): (1145, 1076, 1059), (1, 9): (1300, 1047, 1031)}))
    assert [table.raw(1, v, 1) for v in (0.002, 0.1)] == [1166, 1166]
    assert [table.raw(1, v, 2) for v in (0.2, 0.5, 1.0)] == [1076] * 3
    # 1300 is more than 180 from 1024: the vendor SDK uses 1024.
    assert table.raw(1, 2.0, 1) == 1024 and table.raw(1, 10.0, 2) == 1047


def test_amplitude_gain_is_ratio_to_four_inputs():
    table = AmplitudeTable.from_bytes(amplitude_bytes({(2, 7): (1145, 1076, 1059)}))
    assert table.gain(2, 0.5, 4) == 1024
    assert table.gain(2, 0.5, 2) == round(1024 * 1076 / 1059)
    assert table.gain(2, 1.0, 1) == round(1024 * 1145 / 1059)
    assert table.gain(0, 1.0, 1) == 1024


def test_stream_channels():
    assert stream_channels(4, (2, 0, 1, 3)) == (2, 0, 1, 3)
    assert stream_channels(2, (1, 3, 0, 2)) == (1, 1, 3, 3)
    assert stream_channels(1, (3, 0, 1, 2)) == (3, 3, 3, 3)


def test_gain_packet():
    assert gain_packet((1024,) * 4) == struct.pack("<H4H16x", 0x1E, 1024, 1024, 1024, 1024)
    packet = gain_packet((1145, 1024, 900, 1024))
    head = struct.unpack_from("<H4H4I", packet)
    assert len(packet) == 26 and head[:5] == (0x1E, 1145, 1024, 900, 1024)
    # Offset = ((1 - g/1024) * 128 + 0.5) * 1024, 25-bit two's complement.
    assert head[5] == (-14976) & 0x1FFFFFF and head[6] == 0 and head[7] == 16384
    assert head[8] == 0


def test_codes_per_step():
    words = [0] * 576
    words[2 * 144 + 60 + 4], words[2 * 144 + 60 + 5] = 13360, 43811
    cal = Calibration.from_bytes(table(words))
    assert cal.codes_per_step(2, 0.1, 4) == pytest.approx(0.8 * 255 / 30451)
    assert cal.codes_per_step(2, 0.002, 4) == pytest.approx(50 * 0.8 * 255 / 30451)


def test_zero_trim_json_round_trip(tmp_path):
    trim = ZeroTrim(device="DSO 6000 M1")
    trim.set(2, 0.002, 8, -119)
    trim.set(3, 1.0, 1, 4)
    assert trim.get(2, 0.002, 8) == -119 and trim.get(2, 0.002, 1) == 0 and len(trim) == 2
    path = tmp_path / "sub" / "zero-trim.json"
    trim.save(path)
    loaded = ZeroTrim.load(path, "DSO 6000 M1")
    assert loaded.steps == trim.steps and loaded.device == "DSO 6000 M1"
    # Another scope, or no file: an empty trim.
    assert len(ZeroTrim.load(path, "DSO 6000 M2")) == 0
    assert len(ZeroTrim.load(tmp_path / "none.json", "x")) == 0


@pytest.mark.parametrize("text", [
    "not json",
    '{"version": 2, "device": "", "steps": []}',
    '{"version": 1, "device": "", "steps": [[4, 0, 1, 5]]}',
    '{"version": 1, "device": "", "steps": [[0, 0, 3, 5]]}',
    '{"version": 1, "device": ""}',
])
def test_zero_trim_damaged_file_raises(tmp_path, text):
    path = tmp_path / "zero-trim.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(CalibrationError):
        ZeroTrim.load(path, "")


def test_default_trim_path(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert default_trim_path() == tmp_path / "hantek6254" / "zero-trim.json"


# Stage 106: gain match.

from hantek6254.device.calibration import (  # noqa: E402
    GainMatch,
    branch_errors,
    default_gain_path,
    fine_gain_writes,
)


def test_fine_gain_writes_two_complement_and_limits():
    writes = fine_gain_writes([1, -1, 63, -64, 100, -100, 0, 5])
    assert writes == [(0x34, 1 | 0x7F << 8), (0x35, 63 | 0x40 << 8), (0x36, 63 | 0x40 << 8),
                      (0x37, 0 | 5 << 8)]


def test_branch_errors_map():
    phases = [0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7]
    # 1 ADC input: branch 1-8 = phase 0, 2, 5, 7, 3, 1, 6, 4.
    assert branch_errors(1, {0: phases}) == pytest.approx([0.0, 0.2, 0.5, 0.7, 0.3, 0.1, 0.6, 0.4])
    # 2 ADC inputs: branch 1 = phases 0 and 4 of input 0; branches 5-8 are input 1.
    errors = branch_errors(2, {0: phases})
    assert errors[:4] == pytest.approx([0.2, 0.4, 0.3, 0.5]) and errors[4:] == [0.0] * 4
    errors = branch_errors(2, {0: phases, 1: [1.0] * 8})
    assert errors[4:] == pytest.approx([1.0] * 4)


def match_example():
    match = GainMatch("DSO X")
    match.branch = {1: [1, 2, 3, 4, 5, 6, 7, 8], 2: [0, -64, 63, 0, 0, 0, 0, 1]}
    match.fullscale = {(0, 7, 1): 2, (0, 7, 2): 47, (1, 7, 2): 43, (1, 5, 2): 40}
    match.extra = {(0, 7, 1): 0.99}
    match.second = 1.004
    match.inputs = {(0, 0): [0, -30], (1, 0): [0, -20], (1, 1): [-50, -45], (3, 3): [-20, -10]}
    return match


def test_gain_match_lookup():
    match = match_example()
    ranges = (0.5, 0.05, 1.0, 1.0)
    assert match.codes(1) == (1, 2, 3, 4, 5, 6, 7, 8) and match.codes(1, (2,)) == match.codes(1)
    # 4 ADC inputs: the codes of the channel on each input; else the mean of the other
    # channels on that input; else 0.
    assert match.codes(4, (0, 1, 2, 3)) == (0, -30, -50, -45, 0, 0, -20, -10)
    assert match.codes(4, (2, 3)) == (0, -25, -50, -45, 0, 0, -20, -10)
    assert GainMatch().codes(4, (0,)) == (0,) * 8
    assert match.has(0, 1) and not match.has(1, 1) and not match.has(2, 2)
    # Group 9 (2 V/div) and group 5 without a value use group 7.
    assert match.fullscale_code((0,), (2.0,) * 4, 1) == 2
    assert match.fullscale_code((1,), ranges, 2) == 40
    assert match.fullscale_code((0, 1), ranges, 2) == round((47 + 40) / 2)
    assert match.fullscale_code((2,), ranges, 2) == 48 and match.fullscale_code((0,), ranges, 4) == 63
    assert match.extra_factor(0, 0.5, 1) == 0.99 and match.extra_factor(1, 0.5, 2) == 1.0
    # CH2 (code 40) with the shared code 44, on the second input.
    factor = match.stream_factor(1, ranges, 2, 44, second=True)
    assert factor == pytest.approx((1 + 0.0024 * 4) * 1.004)
    assert match.stream_factor(3, ranges, 2, 44, second=False) == 1.0


def test_gain_match_json_merge_and_load(tmp_path):
    match = match_example()
    path = tmp_path / "g.json"
    match.save(path)
    loaded = GainMatch.load(path, "DSO X")
    assert (loaded.branch, loaded.fullscale, loaded.extra, loaded.second, loaded.inputs) == (
        match.branch, match.fullscale, match.extra, match.second, match.inputs)
    assert len(GainMatch.load(path, "DSO Y")) == 0 and len(GainMatch.load(tmp_path / "n", "")) == 0
    newer = GainMatch("DSO X")
    newer.branch = {1: [0] * 8}
    newer.fullscale = {(2, 7, 1): 10, (0, 7, 1): 5}
    newer.inputs = {(3, 3): [-25, -12], (2, 1): [-40, -38]}
    merged = newer.merge(match)
    # The new run replaces the branch codes of the ADC input counts that it measured.
    assert merged.branch == {1: [0] * 8, 2: match.branch[2]}
    assert merged.fullscale[(0, 7, 1)] == 5 and merged.fullscale[(1, 7, 2)] == 43
    assert (0, 7, 1) not in merged.extra and merged.second == 1.004
    assert merged.inputs == {**match.inputs, (3, 3): [-25, -12], (2, 1): [-40, -38]}


def test_gain_match_version_2_file_loads(tmp_path):
    import json as json_module
    data = json_module.loads(match_example().to_json())
    data["version"] = 2
    del data["inputs"]
    path = tmp_path / "g.json"
    path.write_text(json_module.dumps(data), encoding="utf-8")
    loaded = GainMatch.load(path, "DSO X")
    assert loaded.inputs == {} and loaded.codes(4, (0,)) == (0,) * 8
    assert loaded.branch == match_example().branch and len(loaded.fullscale) == 4


@pytest.mark.parametrize("change", [
    {"version": 1},
    {"branch": {"1": [0] * 7}},
    {"branch": {"3": [0] * 8}},
    {"branch": {"1": [64] + [0] * 7}},
    {"fullscale": [[0, 6, 1, 3]]},
    {"fullscale": [[0, 7, 1, 64]]},
    {"extra": [[0, 7, 1, 1.5]]},
    {"second": 1.2},
    {"inputs": [[1, 2, 0, 0]]},
    {"inputs": [[0, 0, 64, 0]]},
])
def test_gain_match_damaged_file_raises(tmp_path, change):
    import json as json_module
    data = json_module.loads(match_example().to_json())
    data.update(change)
    path = tmp_path / "g.json"
    path.write_text(json_module.dumps(data), encoding="utf-8")
    with pytest.raises(CalibrationError):
        GainMatch.load(path, "DSO X")


def test_default_gain_path(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert default_gain_path() == tmp_path / "hantek6254" / "gain-match.json"


# Stage 150: one atomic save and one load policy for the three per-unit files.

import json  # noqa: E402

from hantek6254.device import calibration  # noqa: E402
from hantek6254.device.calibration import (  # noqa: E402
    ZERO_TRIM_LIMIT,
    CalibrationFileError,
    VoltsCal,
)


def unit_files():
    trim = ZeroTrim(device="DSO X")
    trim.set(0, 1.0, 1, 40)
    cal = VoltsCal(device="DSO X")
    cal.set(0, 1.0, 1.04)
    return {"zero": trim, "gain": match_example(), "volts": cal}


KINDS = {"zero": "Zero trim", "gain": "Gain match", "volts": "Volts correction"}


@pytest.mark.parametrize("name", ["zero", "gain", "volts"])
def test_failed_save_keeps_the_old_file(tmp_path, monkeypatch, name):
    data = unit_files()[name]
    path = tmp_path / f"{name}.json"
    data.save(path)
    old = path.read_bytes()
    data.device = "DSO Y"

    def fail(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(calibration.os, "replace", fail)
    with pytest.raises(OSError, match="disk full"):
        data.save(path)
    assert path.read_bytes() == old
    assert [p.name for p in tmp_path.iterdir()] == [path.name]


@pytest.mark.parametrize("name", ["zero", "gain", "volts"])
def test_save_replaces_the_file(tmp_path, name):
    data = unit_files()[name]
    path = tmp_path / "sub" / f"{name}.json"
    path.parent.mkdir()
    path.write_text("old", encoding="utf-8")
    data.save(path)
    assert path.read_text(encoding="utf-8") == data.to_json()
    assert [p.name for p in path.parent.iterdir()] == [path.name]
    assert len(type(data).load(path, "DSO X")) == len(data)


@pytest.mark.parametrize("text", ["[]", "null", '"x"', "7"])
@pytest.mark.parametrize("name", ["zero", "gain", "volts"])
def test_file_that_is_not_an_object_raises(tmp_path, name, text):
    path = tmp_path / f"{name}.json"
    path.write_text(text, encoding="utf-8")
    cls = type(unit_files()[name])
    with pytest.raises(CalibrationFileError, match=f"{KINDS[name]} file .* is damaged") as info:
        cls.load(path, "DSO X")
    assert info.value.path == path and isinstance(info.value, CalibrationError)


@pytest.mark.parametrize("name", ["zero", "gain", "volts"])
def test_missing_file_or_other_device_gives_an_empty_object(tmp_path, name):
    data = unit_files()[name]
    cls = type(data)
    path = tmp_path / f"{name}.json"
    empty = cls.load(path, "DSO X")
    assert len(empty) == 0 and empty.device == "DSO X"
    data.save(path)
    other = cls.load(path, "DSO Y")
    assert len(other) == 0 and other.device == "DSO Y"


def bad_channel(name, ch):
    data = json.loads(unit_files()[name].to_json())
    if name == "zero":
        data["steps"][0][0] = ch
    elif name == "gain":
        data["fullscale"][0][0] = ch
    else:
        data["gain"][0][0] = ch
    return json.dumps(data)


@pytest.mark.parametrize("ch", [1.0, True, 0.0, False, -1, 4, "1"])
@pytest.mark.parametrize("name", ["zero", "gain", "volts"])
def test_channel_must_be_an_int_from_0_to_3(tmp_path, name, ch):
    path = tmp_path / f"{name}.json"
    path.write_text(bad_channel(name, ch), encoding="utf-8")
    with pytest.raises(CalibrationFileError):
        type(unit_files()[name]).load(path, "DSO X")


@pytest.mark.parametrize("ch", [1.0, True])
def test_gain_match_input_channel_must_be_an_int(tmp_path, ch):
    data = json.loads(match_example().to_json())
    data["inputs"] = [[ch, 0, 0, 0]]
    path = tmp_path / "g.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(CalibrationFileError, match="input entry"):
        GainMatch.load(path, "DSO X")


@pytest.mark.parametrize("step, ok", [(ZERO_TRIM_LIMIT, True), (-ZERO_TRIM_LIMIT, True),
                                      (ZERO_TRIM_LIMIT + 1, False),
                                      (-ZERO_TRIM_LIMIT - 1, False)])
def test_zero_trim_step_limit(tmp_path, step, ok):
    path = tmp_path / "zero-trim.json"
    path.write_text(json.dumps({"version": 1, "device": "DSO X", "steps": [[2, 0, 1, step]]}),
                    encoding="utf-8")
    if ok:
        assert ZeroTrim.load(path, "DSO X").get(2, 0.002, 1) == step
    else:
        with pytest.raises(CalibrationFileError, match="Zero trim entry"):
            ZeroTrim.load(path, "DSO X")
