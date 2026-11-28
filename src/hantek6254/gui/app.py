"""Start the Hantek 6254BD application."""

from __future__ import annotations

import argparse
import sys

import pyqtgraph as pg
from PyQt6.QtWidgets import QApplication

from .window import MainWindow


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hantek6254",
                                     description="Oscilloscope application for the Hantek 6254BD.")
    parser.add_argument("--simulated", action="store_true", default=True,
                        help="use the simulated device (the only device in this version)")
    parser.parse_args(sys.argv[1:] if argv is None else argv)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    pg.setConfigOptions(antialias=True)
    window = MainWindow()
    window.resize(1100, 650)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
