"""Launcher tests (stage 110): icon, log, error box, shortcuts. No scope, no real shortcut."""

import os
import subprocess
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from hantek6254.gui import app as app_module  # noqa: E402
from hantek6254.gui import launcher  # noqa: E402


@pytest.fixture
def local(tmp_path, monkeypatch, qapp):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    yield tmp_path / "hantek6254"
    for handler in list(launcher.log.handlers):
        launcher.log.removeHandler(handler)
        handler.close()


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def boxes(monkeypatch):
    shown = []

    def exec_(box):
        shown.append((box.text(), box.detailedText()))
        return 0

    monkeypatch.setattr(QMessageBox, "exec", exec_)
    return shown


def test_icon_sizes_and_ico_file(local):
    for size in launcher.ICON_SIZES:
        image = launcher.draw_icon(size)
        assert (image.width(), image.height()) == (size, size)
        assert image.pixelColor(size // 2, size // 2).alpha() == 255
        assert image.pixelColor(0, 0).alpha() == 0  # round corner
    assert len(launcher.app_icon().availableSizes()) == len(launcher.ICON_SIZES)
    path = launcher.write_icon()
    assert path == local / "hantek6254.ico"
    assert path.read_bytes()[:4] == b"\x00\x00\x01\x00"


def test_log_and_error_box(local, boxes):
    path = launcher.setup_log()
    launcher.setup_log()  # a second call adds no second handler
    assert len(launcher.log.handlers) == 1
    try:
        raise ValueError("bad value")
    except ValueError:
        launcher.report_error(*sys.exc_info(), path)
    text = path.read_text(encoding="utf-8")
    assert "Unexpected error" in text and "ValueError: bad value" in text
    assert "ValueError: bad value" in boxes[0][0] and str(path) in boxes[0][0]
    assert "Traceback" in boxes[0][1]


def test_gui_main_reports_an_error_at_start(local, boxes, monkeypatch):
    def broken(argv=None):
        raise RuntimeError("no display")

    monkeypatch.setattr(app_module, "main", broken)
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    assert app_module.gui_main([]) == 1
    log_text = (local / "hantek6254.log").read_text(encoding="utf-8")
    assert "Start" in log_text and "RuntimeError: no display" in log_text
    assert "RuntimeError: no display" in boxes[0][0]
    # The hook also catches an error in a Qt slot.
    try:
        raise KeyError("slot")
    except KeyError:
        sys.excepthook(*sys.exc_info())
    assert "KeyError" in boxes[1][0]


def test_gui_main_normal_exit_is_logged(local, monkeypatch):
    monkeypatch.setattr(app_module, "main", lambda argv=None: 0)
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    assert app_module.gui_main([]) == 0
    assert "Exit 0" in (local / "hantek6254.log").read_text(encoding="utf-8")


class FakeRun:
    def __init__(self, code=0, out="", err=""):
        self.calls = []
        self.result = subprocess.CompletedProcess([], code, out, err)

    def __call__(self, args, env, capture_output, text):
        self.calls.append((args, env))
        return self.result


def test_install_shortcuts_passes_paths_in_the_environment(local, tmp_path):
    target = tmp_path / "hantek6254-gui.exe"
    target.write_bytes(b"MZ")
    run = FakeRun(out="C:\\Users\\x\\Desktop\\Hantek 6254BD.lnk\r\nC:\\P\\Hantek 6254BD.lnk\r\n")
    paths = launcher.install_shortcuts(run=run, target=target)
    assert paths == ["C:\\Users\\x\\Desktop\\Hantek 6254BD.lnk", "C:\\P\\Hantek 6254BD.lnk"]
    args, env = run.calls[0]
    assert args[:4] == ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"]
    assert str(target) not in args[4]  # paths go in the environment, not in the command
    assert env["HK_MODE"] == "install" and env["HK_TARGET"] == str(target)
    assert env["HK_ICON"] == str(local / "hantek6254.ico") and env["HK_NAME"] == launcher.SHORTCUT_NAME
    assert (local / "hantek6254.ico").is_file()


def test_install_needs_the_gui_executable(local, tmp_path):
    with pytest.raises(OSError, match="uv sync"):
        launcher.install_shortcuts(run=FakeRun(), target=tmp_path / "missing.exe")


def test_remove_shortcuts_and_errors(local):
    run = FakeRun(out="C:\\D\\Hantek 6254BD.lnk\n")
    assert launcher.remove_shortcuts(run=run) == ["C:\\D\\Hantek 6254BD.lnk"]
    assert run.calls[0][1]["HK_MODE"] == "remove"
    with pytest.raises(OSError, match="Access denied"):
        launcher.remove_shortcuts(run=FakeRun(code=1, err="Access denied"))


def test_shortcut_command_output(local, monkeypatch):
    lines = []
    assert app_module.shortcut_command(False, lines.append, run=FakeRun()) == 0
    assert lines[-1] == "No shortcut found."
    assert app_module.shortcut_command(False, lines.append, run=FakeRun(code=5)) == 1
    assert lines[-1].startswith("Shortcut failed")
    called = []
    monkeypatch.setattr(app_module, "shortcut_command", lambda install: called.append(install) or 0)
    assert app_module.main(["--install-shortcut"]) == 0 and called == [True]
    assert app_module.main(["--remove-shortcut"]) == 0 and called == [True, False]


def test_gui_executable_is_next_to_python():
    assert launcher.gui_executable().parent == launcher.Path(sys.executable).parent
