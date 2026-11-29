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
    GainMatch,
    default_gain_path,
    default_trim_path,
)
from ..device.scope import Scope
from ..usb.transport import TransportError
from .window import MainWindow


def scope_factory():
    """The real scope with the saved zero trim and gain match."""
    return functools.partial(Scope, zero_trim_path=default_trim_path(),
                             gain_match_path=default_gain_path())


def zero_calibration(path=None, factory=None, out=print) -> int:
    """Measure the zero trim with all inputs open and save it. Return the exit code."""
    path = default_trim_path() if path is None else path
    factory = factory or functools.partial(Scope, gain_match_path=default_gain_path())
    out("Zero calibration. Disconnect all four inputs. Let the scope warm up for 15 minutes "
        "first. This takes about 1 minute.")
    try:
        with factory() as scope:
            trim = scope.calibrate_zero(out)
    except TransportError as exc:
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
        "This takes about 1 minute.")
    try:
        with factory() as scope:
            match = scope.calibrate_gain(out)
    except TransportError as exc:
        out(f"Gain match failed: {exc}")
        return 1
    try:
        older = GainMatch.load(path, match.device)
    except CalibrationError as exc:
        out(f"The old file is not used: {exc}")
        older = GainMatch(match.device)
    merged = match.merge(older)
    merged.save(path)
    out(f"Saved {len(merged)} channel and range factors to {path}.")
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
    parser.add_argument("record", nargs="?",
                        help="a record file (.hk6254) to open at start")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if args.zero_cal:
        return zero_calibration()
    if args.gain_cal:
        return gain_calibration()
    app = QApplication.instance() or QApplication(sys.argv[:1])
    pg.setConfigOptions(antialias=True)
    if args.simulated:
        window = MainWindow(device_factory=SimulatedScope, device_name="Simulated device")
    else:
        window = MainWindow(device_factory=scope_factory(), device_name="USB")
    # Qt deletes the window when it closes. A Python garbage collection later can delete the
    # plot parts in a bad order (pyqtgraph legend error).
    window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    window.resize(1400, 760)
    window.show()
    if args.record:
        window.open_record(args.record)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
