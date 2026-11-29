"""Start the Hantek 6254BD application."""

from __future__ import annotations

import argparse
import sys

import pyqtgraph as pg
from PyQt6.QtWidgets import QApplication

from ..acquisition.simulated import SimulatedScope
from ..device.scope import Scope
from .window import MainWindow


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hantek6254",
                                     description="Oscilloscope application for the Hantek 6254BD.")
    parser.add_argument("--simulated", action="store_true",
                        help="use the simulated device, not the scope")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    pg.setConfigOptions(antialias=True)
    if args.simulated:
        window = MainWindow(device_factory=SimulatedScope, device_name="Simulated device")
    else:
        window = MainWindow(device_factory=Scope, device_name="USB")
    window.resize(1300, 700)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
