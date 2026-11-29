"""Start the Hantek 6254BD application."""

from __future__ import annotations

import argparse
import functools
import sys

import pyqtgraph as pg
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from ..acquisition.simulated import SimulatedScope
from ..device.calibration import default_trim_path
from ..device.scope import Scope
from ..usb.transport import TransportError
from .window import MainWindow


def zero_calibration(path=None, factory=Scope, out=print) -> int:
    """Measure the zero trim with all inputs open and save it. Return the exit code."""
    path = default_trim_path() if path is None else path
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hantek6254",
                                     description="Oscilloscope application for the Hantek 6254BD.")
    parser.add_argument("--simulated", action="store_true",
                        help="use the simulated device, not the scope")
    parser.add_argument("--zero-cal", action="store_true",
                        help="measure the zero level with all inputs open, save it, and exit")
    parser.add_argument("record", nargs="?",
                        help="a record file (.hk6254) to open at start")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if args.zero_cal:
        return zero_calibration()
    app = QApplication.instance() or QApplication(sys.argv[:1])
    pg.setConfigOptions(antialias=True)
    if args.simulated:
        window = MainWindow(device_factory=SimulatedScope, device_name="Simulated device")
    else:
        factory = functools.partial(Scope, zero_trim_path=default_trim_path())
        window = MainWindow(device_factory=factory, device_name="USB")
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
