"""One-click start on Windows (stage 110): icon, log file, error box, and shortcuts.

`hantek6254-gui.exe` (a GUI entry point, no console) runs `gui_main()`. With no console, an
error at start would not be seen, so it goes to a log file and a message box. Stage 170: the
console entry `main()` also writes the log and sets the same hook (`install_hook()`).
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Callable

from PyQt6.QtCore import QPointF, QRectF, Qt, QThread
from PyQt6.QtGui import QColor, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import QApplication, QMessageBox

from ..device.calibration import default_trim_path

APP_NAME = "Hantek 6254BD"
APP_ID = "hantek6254.app"
SHORTCUT_NAME = f"{APP_NAME}.lnk"
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)
LOG_BYTES = 256 * 1024
log = logging.getLogger("hantek6254")


def data_dir() -> Path:
    """%LOCALAPPDATA%\\hantek6254: the folder of the zero trim and the gain match."""
    return default_trim_path().parent


def log_path() -> Path:
    return data_dir() / "hantek6254.log"


def icon_path() -> Path:
    return data_dir() / "hantek6254.ico"


# Icon

def draw_icon(size: int) -> QImage:
    """The application icon: a yellow trace on a dark screen with a grid."""
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    margin = size * 0.04
    screen = QRectF(margin, margin, size - 2 * margin, size - 2 * margin)
    p.setPen(QPen(QColor("#5f6b78"), max(1.0, size / 32)))
    p.setBrush(QColor("#14191f"))
    p.drawRoundedRect(screen, size * 0.16, size * 0.16)
    if size >= 32:
        p.setPen(QPen(QColor("#33404c"), max(1.0, size / 128)))
        for k in range(1, 4):
            x = screen.left() + screen.width() * k / 4
            y = screen.top() + screen.height() * k / 4
            p.drawLine(QPointF(x, screen.top() + margin), QPointF(x, screen.bottom() - margin))
            p.drawLine(QPointF(screen.left() + margin, y), QPointF(screen.right() - margin, y))
    # A square wave, as on the probe compensation output.
    left, right = screen.left() + size * 0.12, screen.right() - size * 0.12
    high, low = screen.top() + size * 0.3, screen.bottom() - size * 0.3
    step = (right - left) / 4
    path = QPainterPath(QPointF(left, low))
    for k in range(4):
        x = left + k * step
        y0, y1 = (low, high) if k % 2 == 0 else (high, low)
        path.lineTo(QPointF(x, y1))
        path.lineTo(QPointF(x + step, y1))
    p.setPen(QPen(QColor("#f5d33f"), max(1.5, size / 14), Qt.PenStyle.SolidLine,
                  Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(path)
    p.end()
    return image


def app_icon() -> QIcon:
    icon = QIcon()
    for size in ICON_SIZES:
        icon.addPixmap(QPixmap.fromImage(draw_icon(size)))
    return icon


def write_icon(path: Path | None = None) -> Path:
    """Write the icon as a .ico file (256 px; Windows scales it). Return the path."""
    path = icon_path() if path is None else Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not draw_icon(256).save(str(path), "ICO"):
        raise OSError(f"Cannot write the icon {path}.")
    return path


# Log and errors

def setup_log(path: Path | None = None) -> Path:
    """Log to a small rotating file. Return its path."""
    path = log_path() if path is None else Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not any(getattr(h, "baseFilename", None) == str(path) for h in log.handlers):
        handler = logging.handlers.RotatingFileHandler(path, maxBytes=LOG_BYTES, backupCount=1,
                                                       encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(handler)
    log.setLevel(logging.INFO)
    return path


on_error: Callable[[], None] | None = None
"""Stop action that report_error() runs before it shows a box. main() sets it to the
window's request_stop.emit, so acquisition stops before the box (stage 170)."""
_box_open = False


def report_error(exc_type, exc, tb, path: Path | None = None):
    """Write the traceback to the log and show it in a message box. Return the application
    (the caller keeps it while the box is open).

    One box at a time: while a box is open, a new error goes to the log only. A box only on
    the GUI thread; on another thread the error goes to the log only (stage 170)."""
    global _box_open
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    log.error("Unexpected error:\n%s", text)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    if _box_open or QThread.currentThread() is not app.thread():
        return app
    if on_error is not None:
        try:
            on_error()
        except Exception:  # noqa: BLE001  (the box must still show)
            log.exception("The stop action before the error box failed.")
    box = QMessageBox(QMessageBox.Icon.Critical, APP_NAME,
                      f"{exc_type.__name__}: {exc}\n\nDetails are in {path or log_path()}.")
    box.setDetailedText(text)
    _box_open = True
    try:
        box.exec()
    finally:
        _box_open = False
    return app


def install_hook(path: Path | None = None):
    """Set sys.excepthook for both entries (main() and gui_main()): print the traceback to
    stderr, write it to the log, and show report_error(). PyQt6 calls the hook for an
    exception in a slot (with the default hook it aborts). Return the hook."""

    def hook(exc_type, exc, tb):
        if sys.stderr is not None:   # None in hantek6254-gui.exe (no console)
            try:
                traceback.print_exception(exc_type, exc, tb, file=sys.stderr)
            except Exception:  # noqa: BLE001  (the log and the box still follow)
                pass
        report_error(exc_type, exc, tb, path)

    hook.launcher_log = path or log_path()
    sys.excepthook = hook
    return hook


def set_app_id() -> None:
    """Group the windows under the application icon in the Windows task bar."""
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)


# Shortcuts

SHORTCUT_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$folders = @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))
foreach ($folder in $folders) {
    $file = Join-Path $folder $env:HK_NAME
    if ($env:HK_MODE -eq 'install') {
        $link = (New-Object -ComObject WScript.Shell).CreateShortcut($file)
        $link.TargetPath = $env:HK_TARGET
        $link.WorkingDirectory = $env:HK_DIR
        $link.IconLocation = $env:HK_ICON
        $link.Description = 'Hantek 6254BD oscilloscope'
        $link.Save()
        Write-Output $file
    } elseif (Test-Path -LiteralPath $file) {
        Remove-Item -LiteralPath $file
        Write-Output $file
    }
}
"""


def gui_executable() -> Path:
    """hantek6254-gui.exe of the running Python environment."""
    return Path(sys.executable).with_name("hantek6254-gui.exe")


def _run_shortcut_script(mode: str, run, **env) -> list[str]:
    environment = {**os.environ, "HK_MODE": mode, "HK_NAME": SHORTCUT_NAME, **env}
    result = run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                  SHORTCUT_SCRIPT], env=environment, capture_output=True, text=True)
    if result.returncode != 0:
        raise OSError(result.stderr.strip() or f"PowerShell exit code {result.returncode}")
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def install_shortcuts(run=subprocess.run, target: Path | None = None) -> list[str]:
    """Make the desktop and Start menu shortcuts. Return their paths."""
    target = gui_executable() if target is None else Path(target)
    if not target.is_file():
        raise OSError(f"{target} does not exist. Run 'uv sync' in the hantek6254 folder.")
    icon = write_icon()
    return _run_shortcut_script("install", run, HK_TARGET=str(target), HK_ICON=str(icon),
                                HK_DIR=str(Path.home()))


def remove_shortcuts(run=subprocess.run) -> list[str]:
    """Delete the desktop and Start menu shortcuts. Return the paths deleted."""
    return _run_shortcut_script("remove", run)
