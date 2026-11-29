"""Generator panel (stage 125): text and steps, ranges, and the path to the worker.

They run offscreen with the simulated device (invariants I-03 and I-04).
"""

import os
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from hantek6254.acquisition import SimulatedScope  # noqa: E402
from hantek6254.device import GeneratorSettings  # noqa: E402
from hantek6254.gui.generator_panel import (  # noqa: E402
    GeneratorPanel, format_frequency, parse_frequency, step_125,
)
from test_gui import Plug, make_window, qapp, wait_until  # noqa: E402,F401  (fixtures)


@pytest.mark.parametrize("text, hertz", [
    ("1000", 1000.0), ("2.5k", 2500.0), ("2.5 kHz", 2500.0), ("1 MHz", 1e6), ("1M", 1e6),
    ("250 mHz", 0.25), ("250m", 0.25), ("12.5 hz", 12.5), (" 3e3 ", 3000.0), (".5", 0.5),
])
def test_parse_frequency(text, hertz):
    assert parse_frequency(text) == pytest.approx(hertz)


@pytest.mark.parametrize("text", ["", "k", "1 GHz", "1 kV", "abc", "1..2"])
def test_parse_frequency_refuses(text):
    assert parse_frequency(text) is None


def test_format_frequency():
    assert format_frequency(1000.0) == "1 kHz"
    assert format_frequency(25e6) == "25 MHz"
    assert format_frequency(1234.5678) == "1.23457 kHz"
    assert format_frequency(0.25) == "250 mHz"
    assert parse_frequency(format_frequency(1234.5)) == pytest.approx(1234.5)


def test_step_125():
    assert step_125(1000.0, 1) == 2000.0
    assert step_125(2000.0, 1) == 5000.0
    assert step_125(5000.0, 1) == 10000.0
    assert step_125(1000.0, -1) == 500.0
    assert step_125(1500.0, 1) == 2000.0 and step_125(1500.0, -1) == 1000.0
    assert step_125(0.1, 3) == 1.0 and step_125(1.0, -3) == 0.1
    assert step_125(20e6, 1) == 50e6   # the box clamps it to 25 MHz


@pytest.fixture
def panel(qapp):
    panel = GeneratorPanel()
    sent = []
    panel.changed.connect(sent.append)
    yield panel, sent
    panel.deleteLater()


def test_panel_defaults_and_settings(panel):
    panel, sent = panel
    assert panel.settings() == GeneratorSettings("sine", 1000.0, 1.0, 0.0, 0.5, False)
    assert panel.amplitude_box.value() == 2.0   # shown in Vpp
    assert panel.output_button.text() == "Output off"
    assert not panel.duty_box.isEnabled() and panel.amplitude_box.isEnabled()
    panel.output_button.click()
    assert sent[-1].enabled and panel.output_button.text() == "Output on"
    panel.amplitude_box.setValue(3.0)
    assert sent[-1].amplitude == 1.5
    assert len(sent) == 2


def test_frequency_box_text_and_steps(panel):
    panel, sent = panel
    box = panel.frequency_box
    box.lineEdit().setText("2.5k")
    box.interpretText()
    assert box.value() == 2500.0 and sent[-1].frequency == 2500.0
    assert box.text() == "2.5 kHz"
    box.stepUp()
    assert box.value() == 5000.0
    box.stepDown()
    box.stepDown()
    assert box.value() == 1000.0
    box.setValue(20e6)
    box.stepUp()
    assert box.value() == 25e6   # the maximum
    box.lineEdit().setText("1 GHz")
    box.interpretText()
    assert box.value() == 25e6   # refused text: no change


def test_wave_enables_duty_and_amplitude(panel):
    panel, sent = panel
    for wave, duty, amplitude in (("square", True, True), ("ramp", True, True),
                                  ("dc", False, False), ("sine", False, True)):
        panel.wave_box.setCurrentIndex(panel.wave_box.findData(wave))
        assert sent[-1].wave == wave
        assert panel.duty_box.isEnabled() == duty
        assert panel.amplitude_box.isEnabled() == amplitude
        assert panel.frequency_box.isEnabled() == (wave != "dc")
    panel.wave_box.setCurrentIndex(panel.wave_box.findData("square"))
    panel.duty_box.setValue(25.0)
    assert sent[-1].duty == 0.25


def test_amplitude_and_offset_limit_each_other(panel):
    panel, sent = panel
    panel.amplitude_box.setValue(7.0)
    assert panel.offset_box.maximum() == pytest.approx(0.0)
    panel.amplitude_box.setValue(4.0)
    panel.offset_box.setValue(3.0)
    assert panel.offset_box.value() == pytest.approx(1.5)   # clamped: 2 V + 1.5 V = 3.5 V
    assert panel.amplitude_box.maximum() == pytest.approx(4.0)
    # DC: the offset can go to 3.5 V. Back to sine, the amplitude becomes smaller.
    panel.wave_box.setCurrentIndex(panel.wave_box.findData("dc"))
    panel.offset_box.setValue(3.0)
    assert panel.offset_box.value() == 3.0
    panel.wave_box.setCurrentIndex(panel.wave_box.findData("sine"))
    assert panel.amplitude_box.value() == pytest.approx(1.0) and panel.offset_box.value() == 3.0
    for settings in sent:
        settings.validate()


def test_panel_reaches_device_in_worker_thread(make_window):
    calls = []

    class Device(SimulatedScope):
        def set_generator(self, settings):
            calls.append((settings, threading.get_ident()))
            super().set_generator(settings)

    window = make_window(Device)
    assert window.device_ready
    assert wait_until(lambda: calls)
    assert calls[0][0] == window.generator.settings() and not calls[0][0].enabled   # at open
    window.generator.output_button.click()
    assert wait_until(lambda: len(calls) == 2)
    assert calls[1][0].enabled
    assert all(ident != threading.get_ident() for _, ident in calls)
    window.close()
    assert calls[-1][0] == GeneratorSettings(enabled=False) and len(calls) == 3   # off


def test_change_during_run_keeps_frames(make_window):
    window = make_window()
    window.run_button.click()
    assert wait_until(lambda: window.frame_count >= 2)
    window.generator.output_button.click()
    window.generator.frequency_box.stepUp()
    assert wait_until(lambda: window.worker.generator.frequency == 2000.0)
    count = window.frame_count
    assert wait_until(lambda: window.frame_count >= count + 3)
    assert window.state == "Running" and window.message_label.text() == ""


def test_settings_sent_again_after_reconnect(make_window):
    plug = Plug()
    window = make_window(plug, retry_ms=20)
    window.generator.output_button.click()
    assert wait_until(lambda: plug.devices[0].generator is not None
                      and plug.devices[0].generator.enabled)
    plug.connected = False
    window.run_button.click()
    assert wait_until(lambda: window.state_label.text() == "No device")
    window.generator.wave_box.setCurrentIndex(window.generator.wave_box.findData("square"))
    plug.connected = True
    assert wait_until(lambda: window.device_ready)
    device = plug.devices[-1]
    assert wait_until(lambda: device.generator is not None)
    assert device.generator == window.generator.settings() and device.generator.wave == "square"
