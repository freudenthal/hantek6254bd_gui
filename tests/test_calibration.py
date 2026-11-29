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
