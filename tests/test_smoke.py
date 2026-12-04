"""Smoke tests. They need no scope (invariant I-03)."""

import pytest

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


# Stage 230: the guards of conftest.py.

def test_i03_guard_refuses_real_usb():
    import usb.core

    from hantek6254.usb import Transport

    with pytest.raises(AssertionError, match="I-03"):
        usb.core.find(idVendor=0x04B5, idProduct=0x6CDE)
    with pytest.raises(AssertionError, match="I-03"):
        Transport(backend=object()).open()   # no finder: usb.core.find of this test


def test_pyqtgraph_options_come_back_after_an_error():
    import pyqtgraph as pg

    from helpers import pyqtgraph_options

    old = pg.getConfigOption("mouseRateLimit")
    with pytest.raises(RuntimeError), pyqtgraph_options():
        pg.setConfigOption("mouseRateLimit", -1)
        pg.CONFIG_OPTIONS["stage230"] = True
        raise RuntimeError("a test fails before its own restore")
    assert pg.getConfigOption("mouseRateLimit") == old
    assert "stage230" not in pg.CONFIG_OPTIONS


def test_strict_fake_device_refuses_an_unscripted_reply():
    from fake_usb import FakeDevice, scope_device

    loose = FakeDevice()
    assert loose.ctrl_transfer(0xC0, 0xA2, 0x1234, 0, 4) == bytearray(4)
    assert loose.read(0x86, 8) == bytearray(8)
    strict = scope_device()
    assert strict.strict
    with pytest.raises(AssertionError, match="no reply for control IN 0xA2 0x1234"):
        strict.ctrl_transfer(0xC0, 0xA2, 0x1234, 0, 4)
    strict.read(0x86, 512)   # the one scripted bulk reply
    with pytest.raises(AssertionError, match="no bulk reply"):
        strict.read(0x86, 512)
