"""Smoke tests. They need no scope (invariant I-03)."""

import hantek6254


def test_version():
    assert hantek6254.__version__ == "0.1.0"


def test_libusb_backend_loads():
    # libusb_package supplies libusb-1.0.dll. A backend that is not None proves the DLL loads.
    import usb.core  # noqa: F401  (pyusb)
    import libusb_package

    backend = libusb_package.get_libusb1_backend()
    assert backend is not None


def test_gui_libraries_import():
    import PyQt6.QtWidgets  # noqa: F401
    import pyqtgraph  # noqa: F401
