"""Window state tests (stage 180). Offscreen, simulated device, all files in tmp_path."""

import json
import logging
import os
import sys
import time
import types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from hantek6254.device.generator import GeneratorSettings  # noqa: E402
from hantek6254.gui import state as state_module  # noqa: E402
from hantek6254.gui.controls import DEFAULT_TIMEBASE  # noqa: E402
from hantek6254.gui.state import STATE_VERSION, WindowState, load, save  # noqa: E402
from hantek6254.gui.window import MainWindow  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def wait_until(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if condition():
            return True
        time.sleep(0.002)
    return False


@pytest.fixture
def windows(qapp):
    made = []

    def make(**kwargs):
        window = MainWindow(**kwargs)
        made.append(window)
        assert wait_until(lambda: window.device_ready)
        return window

    yield make
    for window in made:
        window.close()
        window.deleteLater()
    QApplication.processEvents()


def example(tmp_path) -> WindowState:
    return WindowState(
        enabled=(True, True, False, True), ranges=(0.5, 2.0, 1.0, 0.005),
        coupling=("DC", "AC", "DC", "DC"), probes=(1.0, 10.0, 1.0, 100.0),
        offsets=(1.0, -0.5, 0.0, 2.5), position=1.5, timebase=2e-3, depth=4096, source=1,
        falling=True, level=0.5, auto=False,
        generator=GeneratorSettings("square", 2000.0, 0.75, 0.25, 0.3, False),
        cursor_mode="Time", folder=str(tmp_path), geometry=b"\x01\xd9\xd0\xcb geometry")


def test_round_trip_keeps_every_field(tmp_path):
    path = tmp_path / "sub" / "window-state.json"
    state = example(tmp_path)
    save(state, path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["version"] == STATE_VERSION == 1
    assert set(data) == {"version", "enabled", "ranges", "coupling", "probes", "offsets",
                         "position", "timebase", "depth", "source", "falling", "level",
                         "auto", "generator", "cursor_mode", "folder", "geometry"}
    assert data["generator"]["enabled"] is False
    loaded, message = load(path)
    assert message is None and loaded == state
    assert [p.name for p in path.parent.iterdir()] == [path.name]


def test_failed_save_keeps_the_old_file(tmp_path, monkeypatch):
    path = tmp_path / "window-state.json"
    save(example(tmp_path), path)
    old = path.read_bytes()

    def fail(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(state_module.os, "replace", fail)
    with pytest.raises(OSError):
        save(example(tmp_path.parent), path)
    assert path.read_bytes() == old
    assert [p.name for p in tmp_path.iterdir()] == [path.name]


def test_missing_file_gives_no_state_and_no_message(tmp_path):
    assert load(tmp_path / "none.json") == (None, None)


def valid_text(tmp_path, change=None):
    data = example(tmp_path).to_json()
    if change:
        change(data)
    return json.dumps(data)


def set_key(key, value):
    def change(data):
        data[key] = value
    return change


def set_item(key, index, value):
    def change(data):
        data[key][index] = value
    return change


BAD = {
    "not json": lambda tmp: "{not json",
    "list": lambda tmp: "[]",
    "null": lambda tmp: "null",
    "version": lambda tmp: valid_text(tmp, set_key("version", 2)),
    "probe": lambda tmp: valid_text(tmp, set_item("probes", 0, 3.0)),
    "range": lambda tmp: valid_text(tmp, set_item("ranges", 0, 0.3)),
    "source off": lambda tmp: valid_text(tmp, set_key("source", 2)),
    "no channel": lambda tmp: valid_text(tmp, set_key("enabled", [False] * 4)),
    "depth": lambda tmp: valid_text(tmp, set_key("depth", 1000)),
    "timebase": lambda tmp: valid_text(tmp, set_key("timebase", 3e-3)),
    "offset": lambda tmp: valid_text(tmp, set_item("offsets", 0, 6.0)),
    "position": lambda tmp: valid_text(tmp, set_key("position", 51.0)),
    "level": lambda tmp: valid_text(tmp, set_key("level", 101.0)),
    "coupling": lambda tmp: valid_text(tmp, set_item("coupling", 0, "GND")),
    "bool probe": lambda tmp: valid_text(tmp, set_item("probes", 0, True)),
    "generator": lambda tmp: valid_text(tmp, set_item("generator", "wave", "noise")),
    "frequency": lambda tmp: valid_text(tmp, set_item("generator", "frequency", 0.0001)),
    "cursor": lambda tmp: valid_text(tmp, set_key("cursor_mode", "Both")),
    "geometry": lambda tmp: valid_text(tmp, set_key("geometry", "not base64!")),
    "missing key": lambda tmp: valid_text(tmp, lambda d: d.pop("auto")),
}


@pytest.mark.parametrize("name", list(BAD))
def test_bad_file_gives_the_defaults_and_a_warning(tmp_path, windows, caplog, name):
    path = tmp_path / "window-state.json"
    path.write_text(BAD[name](tmp_path), encoding="utf-8")
    state, message = load(path)
    assert state is None and str(path) in message
    caplog.set_level(logging.WARNING, logger="hantek6254")
    window = windows(state_path=path)
    assert window.controls.probes == [1.0] * 4 and window.controls.timebase == DEFAULT_TIMEBASE
    assert window.controls.enabled == [True] * 4 and window.controls.position == 0.0
    assert any(r.levelno == logging.WARNING and str(path) in r.getMessage()
               for r in caplog.records)
    assert window.message_label.text() == message


def test_restart_keeps_the_setup(tmp_path, windows):
    path = tmp_path / "window-state.json"
    window = windows(state_path=path)
    c = window.controls
    c.probe_boxes[1].setCurrentIndex(1)          # CH2 ×10
    c.channel_boxes[2].setChecked(False)         # CH3 off
    c.timebase_box.setCurrentText("2 ms/div")
    c.position_box.setValue(1.5)
    c.offset_boxes[0].setValue(1.0)
    c.source_box.setCurrentText("CH2")
    c.edge_box.setCurrentIndex(1)                # falling
    c.level_box.setValue(0.5)
    c.mode_box.setCurrentIndex(1)                # Normal
    window.close()
    assert path.is_file()

    window = windows(state_path=path)
    c = window.controls
    assert c.probe_boxes[1].currentText() == "×10" and c.probes == [1.0, 10.0, 1.0, 1.0]
    assert c.enabled == [True, True, False, True]
    assert c.timebase == pytest.approx(2e-3) and c.timebase_box.currentText() == "2 ms/div"
    assert c.position == 1.5 and c.offsets[0] == 1.0
    assert (c.source, c.falling, c.level_volts, c.auto) == (1, True, 0.5, False)
    assert c.source_box.currentText() == "CH2" and c.mode_box.currentText() == "Normal"
    assert window.worker.settings == c.settings() and window.worker.settings.channels == (0, 1, 3)
    assert window.worker.probes == (1.0, 10.0, 1.0, 1.0)
    assert window.worker.trigger == c.trigger()


def test_generator_output_is_off_at_start(tmp_path, windows):
    path = tmp_path / "window-state.json"
    path.write_text(valid_text(tmp_path, set_item("generator", "enabled", True)),
                    encoding="utf-8")
    window = windows(state_path=path)
    settings = window.generator.settings()
    assert (settings.wave, settings.frequency, settings.enabled) == ("square", 2000.0, False)
    assert not window.generator.output_button.isChecked()
    assert window.worker.generator == settings and not window.worker.generator.enabled
    # The close saves the output as off, also after the user switched it on.
    window.generator.output_button.setChecked(True)
    window.close()
    assert json.loads(path.read_text(encoding="utf-8"))["generator"]["enabled"] is False


def test_folder_and_cursor_mode_come_back(tmp_path, windows):
    path = tmp_path / "window-state.json"
    folder = tmp_path / "records"
    folder.mkdir()
    path.write_text(valid_text(tmp_path, set_key("folder", str(folder))), encoding="utf-8")
    window = windows(state_path=path)
    assert window.folder == folder and window.cursors.mode_box.currentText() == "Time"
    window.close()
    folder.rmdir()
    window = windows(state_path=path)
    assert window.folder == type(folder).home()


def test_geometry_comes_back(tmp_path, windows):
    path = tmp_path / "window-state.json"
    window = windows(state_path=path)
    assert (window.width(), window.height()) == (1400, 760)   # no file: the default size
    window.show()
    window.resize(1700, 700)
    assert wait_until(lambda: (window.width(), window.height()) == (1700, 700))
    window.close()
    window = windows(state_path=path)
    # restoreGeometry() fits the window to the screen. The offscreen screen is 800 x 800,
    # less than the window minimum width (about 1620), so only the height can come back whole.
    screen = QApplication.primaryScreen().availableGeometry()
    assert window.height() == 700
    assert window.width() == min(1700, screen.width())


def test_no_state_path_reads_and_writes_no_file(tmp_path, windows, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    state_module.default_state_path().parent.mkdir(parents=True)
    state_module.default_state_path().write_text("{not json", encoding="utf-8")
    window = windows()
    assert window.state_path is None and window.message_label.text() == ""
    window.close()
    assert state_module.default_state_path().read_text(encoding="utf-8") == "{not json"
    assert sorted(p.name for p in (tmp_path / "hantek6254").iterdir()) == ["window-state.json"]


@pytest.fixture
def app_env(monkeypatch, tmp_path):
    from hantek6254.gui import launcher

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(launcher, "on_error", None)
    yield tmp_path
    for handler in list(launcher.log.handlers):
        launcher.log.removeHandler(handler)
        handler.close()


def test_app_main_passes_the_state_path_for_the_scope_only(qapp, monkeypatch, app_env):
    from hantek6254.gui import app

    windows = []

    class FakeWindow:
        request_stop = types.SimpleNamespace(emit=lambda: None)

        def __init__(self, **kwargs):
            self.kwargs, self.size = kwargs, None
            windows.append(self)

        def resize(self, *size):
            self.size = size

        def setAttribute(self, *args):
            pass

        def show(self):
            pass

    monkeypatch.setattr(app, "MainWindow", FakeWindow)
    monkeypatch.setattr(QApplication, "exec", lambda self: 0)
    assert app.main([]) == 0
    assert windows[0].kwargs["state_path"] == app_env / "hantek6254" / "window-state.json"
    assert windows[0].size is None   # the window sets its own size
    assert app.main(["--simulated"]) == 0
    assert windows[1].kwargs.get("state_path") is None and windows[1].size == (1400, 760)
