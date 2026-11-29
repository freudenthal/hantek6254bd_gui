"""Signal generator (stage 120): words, commands, validation, and Scope.set_generator().

Expected values are written out by hand from the vendor SDK DLL code (.llm references
hantek-sdk.md §60). No scope is needed (invariant I-03).
"""

import struct

import pytest

from fake_usb import scope_device
from hantek6254.acquisition import SimulatedScope
from hantek6254.device import CaptureError, GeneratorError, GeneratorSettings
from hantek6254.device import generator as gen
from test_scope import make_scope, writes

REAL_INFO = bytes.fromhex("0000A503FFFFABAB")   # EEPROM 0x15E0 of our scope
SCALE = 933 / 1024


def test_dds_scale():
    assert gen.dds_scale(REAL_INFO) == pytest.approx(0.9111328125)
    assert gen.dds_scale(bytes.fromhex("0000CD04")) == 1.0   # 1229 / 1024 = 1.2: not used
    assert gen.dds_scale(bytes.fromhex("00003303")) == 1.0   # 819 / 1024 < 0.8: not used
    assert gen.dds_scale(bytes.fromhex("00003403")) == pytest.approx(820 / 1024)
    assert gen.dds_scale(b"\x00\x00") == 1.0


def test_words():
    assert gen.DDS_CLOCK == pytest.approx(199902343.75)
    assert gen.frequency_word(1000.0) == 1408062414
    assert gen.frequency_word(25e6) == int(25e6 * 1408062.41402888)
    assert gen.amplitude_word(3.5) == 2048
    assert gen.amplitude_word(5.0) == 2048                      # clamped to 3500 mV
    assert gen.amplitude_word(1.0, SCALE) == 533                # trunc(1000 × 2048 × 0.911 / 3500)
    assert gen.offset_word(0.0) == 0x400000
    assert gen.offset_word(3.5) == 0
    assert gen.offset_word(-3.5) == 0x800000
    assert gen.offset_word(-0.5) == int((1 + 500 / 3500) * 4194304)


def test_parameters_command_as_sdk_sample():
    """SDK sample 1: sine 10 kHz, amplitude 1.5 V, offset -0.5 V."""
    packet = gen.cmd_parameters(GeneratorSettings("sine", 10e3, 1.5, -0.5, enabled=True), 1.0)
    word = int(10e3 * 1408062.41402888)
    expected = (bytes([0x35, 0]) + word.to_bytes(6, "little")
                + struct.pack("<IHHIH", int((1 + 500 / 3500) * 4194304), int(1500 * 2048 / 3500),
                              0, 2097152, 1023)
                + bytes(4) + b"\x01\x00")
    assert len(packet) == 28 and packet == expected
    dc = gen.cmd_parameters(GeneratorSettings("dc", 1e3, 1.0, 1.0, enabled=True))
    assert dc[12:14] == b"\x00\x00"                             # no amplitude for DC


def test_wave_points():
    sine = gen.wave_points("sine")
    assert len(sine) == 4096 and (sine[0], sine[1024], sine[3072]) == (2048, 1, 4095)
    square = gen.wave_points("square", 0.3)
    assert set(square[:1229]) == {1} and set(square[1229:]) == {4095}   # i / 4096 < 0.3
    ramp = gen.wave_points("ramp", 0.5)
    assert (ramp[0], ramp[2048]) == (4095, 1) and ramp[1024] == 2048
    assert set(gen.wave_points("dc")) == {2048}


def test_download_commands():
    points = gen.wave_points("square", 0.3)
    cmds = gen.cmd_download(points, 0xE005)
    assert cmds[0] == bytes([0x33, 0, 0xFF, 0x0F])
    assert len(cmds) == 1 + 17
    assert [c[1] for c in cmds[1:]] == [250] * 16 + [96]
    assert all(c[0] == 0x32 and len(c) == 2 + 2 * c[1] for c in cmds[1:])
    assert struct.unpack_from("<2h", cmds[1], 2) == (1 - 0x800, 1 - 0x800)
    assert struct.unpack_from("<h", cmds[-1], 2 + 2 * 95)[0] == 4095 - 0x800


def test_on_off_and_control_commands():
    assert gen.cmd_on_off(True) == bytes([0x30, 0, 0, 0])
    assert gen.cmd_on_off(False) == bytes([0x30, 0, 1, 0])
    assert gen.cmd_control(0) == bytes([0x34, 0, 1, 0])       # continuous
    assert gen.cmd_control(4) == bytes([0x34, 0, 5, 0])       # burst (ddsSetCmd(4))
    assert gen.cmd_control(0x44) == bytes([0x34, 0, 0x45, 0]) # ddsEmitSingle, first command
    assert gen.cmd_control(0x18) == bytes([0x34, 0, 0x09, 0])


@pytest.mark.parametrize("settings", [
    GeneratorSettings("noise"),
    GeneratorSettings(frequency=0.0),
    GeneratorSettings(frequency=25.1e6),
    GeneratorSettings(amplitude=-0.1),
    GeneratorSettings(amplitude=3.6),
    GeneratorSettings(amplitude=2.0, offset=1.6),
    GeneratorSettings(duty=0.0),
    GeneratorSettings("square", duty=1.0),
    GeneratorSettings("dc", offset=-3.6),
])
def test_invalid_settings(settings):
    with pytest.raises(GeneratorError):
        settings.validate()


def test_valid_edges():
    GeneratorSettings(frequency=25e6, amplitude=2.0, offset=-1.5).validate()
    GeneratorSettings("dc", amplitude=3.5, offset=3.5).validate()   # DC: amplitude not used


def opened_e005():
    dev = scope_device()
    dev.bulk_replies[0] = b"\x05\xe0" + bytes(510)   # FPGA version 0xE005 as on our scope
    scope, dev, clock = make_scope(dev)
    scope.open()
    return scope, dev


def test_scope_set_generator_sends_only_changes():
    scope, dev = opened_e005()
    assert scope.dds_scale == pytest.approx(SCALE) and scope.fpga_version == 0xE005
    assert scope.generator is None
    sine = GeneratorSettings("sine", 1000.0, 1.0, 0.0, enabled=True)
    start = len(dev.log)
    scope.set_generator(sine)
    sent = writes(dev, start)
    assert sent[0] == gen.cmd_control(0)
    assert sent[1] == gen.cmd_parameters(sine, SCALE)
    assert sent[2:20] == gen.cmd_download(gen.wave_points("sine"), 0xE005)
    assert sent[20] == gen.cmd_on_off(True) and len(sent) == 21

    def step(settings):
        start = len(dev.log)
        scope.set_generator(settings)
        return writes(dev, start)

    assert step(sine) == []
    faster = GeneratorSettings("sine", 2000.0, 1.0, 0.0, enabled=True)
    assert step(faster) == [gen.cmd_parameters(faster, SCALE)]
    square = GeneratorSettings("square", 2000.0, 1.0, 0.0, 0.5, True)
    sent = step(square)
    assert sent[0] == gen.cmd_parameters(square, SCALE) and sent[1][0] == 0x33 and len(sent) == 19
    narrow = GeneratorSettings("square", 2000.0, 1.0, 0.0, 0.25, True)
    sent = step(narrow)
    assert sent[0][0] == 0x33 and len(sent) == 18             # download only
    off = GeneratorSettings("square", 2000.0, 1.0, 0.0, 0.25, False)
    assert step(off) == [gen.cmd_on_off(False)]
    assert step(off) == []
    assert step(narrow) == [gen.cmd_parameters(narrow, SCALE), gen.cmd_on_off(True)]


def test_scope_first_disable_sends_off_and_invalid_sends_nothing():
    scope, dev = opened_e005()
    start = len(dev.log)
    scope.set_generator(GeneratorSettings())                   # enabled=False, state unknown
    assert writes(dev, start) == [gen.cmd_on_off(False)]
    start = len(dev.log)
    with pytest.raises(GeneratorError):
        scope.set_generator(GeneratorSettings(frequency=-1.0, enabled=True))
    assert writes(dev, start) == []
    scope.close()
    assert scope.generator is None                               # not known after close


def test_simulated_set_generator():
    sim = SimulatedScope()
    with pytest.raises(CaptureError):
        sim.set_generator(GeneratorSettings())
    sim.open()
    settings = GeneratorSettings("ramp", 500.0, 0.5, 0.2, 0.5, True)
    sim.set_generator(settings)
    assert sim.generator == settings
    with pytest.raises(GeneratorError):
        sim.set_generator(GeneratorSettings(amplitude=9.0))
