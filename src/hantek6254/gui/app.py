"""Start the Hantek 6254BD application."""

from __future__ import annotations

import argparse
import functools
import sys

import pyqtgraph as pg
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from ..acquisition.simulated import SimulatedScope
from ..device.calibration import (
    CalibrationError,
    CalibrationFileError,
    GainMatch,
    default_gain_path,
    default_trim_path,
    default_volts_path,
)
from ..device.scope import Scope
from ..usb.transport import TransportError
from . import launcher
from .state import default_state_path
from .window import MainWindow


def scope_factory():
    """The real scope with the saved zero trim, gain match, and volts correction."""
    return functools.partial(Scope, zero_trim_path=default_trim_path(),
                             gain_match_path=default_gain_path(),
                             volts_cal_path=default_volts_path())


def zero_calibration(path=None, factory=None, out=print) -> int:
    """Measure the zero trim with all inputs open and save it. Return the exit code."""
    path = default_trim_path() if path is None else path
    factory = factory or functools.partial(Scope, gain_match_path=default_gain_path())
    out("Zero calibration. Disconnect all four inputs. Let the scope warm up for 15 minutes "
        "first. This takes about 1 minute.")
    try:
        with factory() as scope:
            trim = scope.calibrate_zero(out)
    except (TransportError, CalibrationFileError) as exc:
        out(f"Zero calibration failed: {exc}")
        return 1
    trim.save(path)
    worst = max(abs(e) for e in trim.residual.values())
    out(f"Saved {len(trim)} points to {path}. Largest remaining error: {worst:.2f} codes.")
    return 0


def gain_calibration(path=None, factory=None, out=print) -> int:
    """Measure the gain match with the compensation output and save it, merged with the
    channels of an earlier run. Return the exit code."""
    path = default_gain_path() if path is None else path
    factory = factory or functools.partial(Scope, zero_trim_path=default_trim_path())
    out("Gain match. Connect probes from one or more inputs to the probe compensation output "
        "(x1 for 0.2 to 10 V/div, x10 for 10 to 100 mV/div). Run the zero calibration first. "
        "This takes about 2 minutes.")
    try:
        with factory() as scope:
            match = scope.calibrate_gain(out)
    except (TransportError, CalibrationFileError) as exc:
        out(f"Gain match failed: {exc}")
        return 1
    try:
        older = GainMatch.load(path, match.device)
    except CalibrationError as exc:
        out(f"The old file is not used: {exc}")
        older = GainMatch(match.device)
    merged = match.merge(older)
    merged.save(path)
    out(f"Saved {len(merged)} channel entries to {path}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hantek6254",
                                     description="Oscilloscope application for the Hantek 6254BD.")
    parser.add_argument("--simulated", action="store_true",
                        help="use the simulated device, not the scope")
    parser.add_argument("--zero-cal", action="store_true",
                        help="measure the zero level with all inputs open, save it, and exit")
    parser.add_argument("--gain-cal", action="store_true",
                        help="measure the gain at 500 MSa/s and 1 GSa/s with the probe "
                             "compensation output, save it, and exit")
    parser.add_argument("--install-shortcut", action="store_true",
                        help="make a desktop and Start menu shortcut (no console) and exit")
    parser.add_argument("--remove-shortcut", action="store_true",
                        help="delete the desktop and Start menu shortcut and exit")
    parser.add_argument("record", nargs="?",
                        help="a record file (.hk6254) to open at start")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if args.zero_cal:
        return zero_calibration()
    if args.gain_cal:
        return gain_calibration()
    if args.install_shortcut or args.remove_shortcut:
        return shortcut_command(args.install_shortcut)
    # Both entries write the log and set the hook (stage 170): with the default hook PyQt6
    # aborts on an exception in a slot, and the generator is not switched off.
    path = launcher.setup_log()
    launcher.install_hook(path)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setWindowIcon(launcher.app_icon())
    pg.setConfigOptions(antialias=True)
    if args.simulated:
        # No window state file for the simulated device (stage 180).
        window = MainWindow(device_factory=SimulatedScope, device_name="Simulated device")
        window.resize(1400, 760)
    else:
        # The window loads its saved state (and size) and saves it at close (stage 180).
        window = MainWindow(device_factory=scope_factory(), device_name="USB",
                            state_path=default_state_path())
    # Qt deletes the window when it closes. A Python garbage collection later can delete the
    # plot parts in a bad order (pyqtgraph legend error).
    window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    launcher.on_error = window.request_stop.emit
    try:
        window.show()
        if args.record:
            window.open_record(args.record)
        return app.exec()
    finally:
        launcher.on_error = None


def shortcut_command(install: bool, out=print, run=None) -> int:
    """--install-shortcut and --remove-shortcut. Return the exit code."""
    kwargs = {} if run is None else {"run": run}
    try:
        if install:
            paths = launcher.install_shortcuts(**kwargs)
            out("Shortcut made: " + ", ".join(paths))
        else:
            paths = launcher.remove_shortcuts(**kwargs)
            out("Shortcut removed: " + ", ".join(paths) if paths else "No shortcut found.")
    except OSError as exc:
        out(f"Shortcut failed: {exc}")
        return 1
    return 0


def gui_main(argv: list[str] | None = None) -> int:
    """Entry point of hantek6254-gui.exe (no console): log to a file, and show an error that
    stops the start or happens in a Qt slot in a message box."""
    path = launcher.setup_log()
    launcher.set_app_id()
    launcher.log.info("Start %s", " ".join(sys.argv))
    launcher.install_hook(path)
    try:
        code = main(argv)
    except Exception:
        launcher.report_error(*sys.exc_info(), path)
        return 1
    launcher.log.info("Exit %s", code)
    return code


if __name__ == "__main__":
    sys.exit(main())
