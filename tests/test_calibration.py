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
