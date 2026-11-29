"""Start the Hantek 6254BD application."""

from __future__ import annotations

import argparse
import sys

import pyqtgraph as pg
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from ..acquisition.simulated import SimulatedScope
from ..device.scope import Scope
from .window import MainWindow


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hantek6254",
                                     description="Oscilloscope application for the Hantek 6254BD.")
    parser.add_argument("--simulated", action="store_true",
                        help="use the simulated device, not the scope")
    parser.add_argument("record", nargs="?",
                        help="a record file (.hk6254) to open at start")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    pg.setConfigOptions(antialias=True)
    if args.simulated:
        window = MainWindow(device_factory=SimulatedScope, device_name="Simulated device")
    else:
        window = MainWindow(device_factory=Scope, device_name="USB")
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
