"""Shared test set-up (stage 230). pytest loads this file before the test files.

* Qt runs offscreen. The variable is set before any Qt import.
* I-03: no test can reach a real scope. `usb.core.find` raises for every test.
* The pyqtgraph config options are put back after each test.
* Fixtures that two or more files use: `qapp`, `make_window`, `app_env`.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sys  # noqa: E402

import pytest  # noqa: E402
import usb.core  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from helpers import close_windows, pyqtgraph_options, wait_until  # noqa: E402

I03_MESSAGE = "I-03: real USB access in a test (pass a fake finder)"


@pytest.fixture(autouse=True)
def no_real_usb(monkeypatch):
    """I-03 guard. A Transport made with no finder reads usb.core.find when it is made, so
    it gets this guard. A test that passes its own finder is not affected."""

    def guard(*args, **kwargs):
        raise AssertionError(I03_MESSAGE)

    monkeypatch.setattr(usb.core, "find", guard)


@pytest.fixture(autouse=True)
def keep_pyqtgraph_options():
    with pyqtgraph_options():
        yield


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def make_window(qapp):
    """make(factory=SimulatedScope, **kwargs) gives a MainWindow when its device is ready or
    it shows a message. The windows are closed and deleted after the test."""
    from hantek6254.acquisition import SimulatedScope
    from hantek6254.gui.window import MainWindow

    windows = []

    def make(factory=SimulatedScope, **kwargs):
        window = MainWindow(device_factory=factory, **kwargs)
        windows.append(window)
        assert wait_until(lambda: window.device_ready or window.message_label.text())
        return window

    yield make
    close_windows(windows)


@pytest.fixture
def app_env(monkeypatch, tmp_path):
    """For a test that calls app.main(): the user files in tmp_path; sys.excepthook and the
    stop action restored; the log handlers removed and closed after (stage 170)."""
    from hantek6254.gui import launcher

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(launcher, "on_error", None)
    yield tmp_path
    for handler in list(launcher.log.handlers):
        launcher.log.removeHandler(handler)
        handler.close()
