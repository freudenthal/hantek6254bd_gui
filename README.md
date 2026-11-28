# hantek6254

An open-source oscilloscope application for the Hantek 6254BD USB oscilloscope on Windows 11.

It uses the Microsoft WinUSB driver and libusb. It does not use the Hantek kernel driver or the
Hantek DLLs. Thus it operates with Memory Integrity (HVCI) on.

## Status

This version is not complete.

* The application window operates with a **simulated device** only. The simulated device gives
  a 2 V square wave on CH1, a sine wave on CH2, a triangle wave on CH3, and 0 V on CH4.
* The settings are fixed: 1 V/div on all channels, 1 MSa/s, 4096 points, a rising-edge trigger on
  CH1 at 1 V, auto mode.
* The Python package can operate the real scope (`hantek6254.device.Scope`). The window will use
  the real scope in a later version.

## Requirements

* Windows 11, x64. Memory Integrity can stay on.
* Python 3.12 or later.
* [uv](https://docs.astral.sh/uv/) to install and run the application.
* For the real scope: a USB 2.0 high-speed port, and the WinUSB driver on the scope (see below).

## Install

```
git clone <repository URL> hantek6254
cd hantek6254
uv sync
```

## Run

```
uv run hantek6254
```

Use the buttons at the top of the window:

* **Run** — capture frames continuously.
* **Stop** — stop the capture.
* **Single** — capture one frame, then stop.

The status bar shows the state, the sample rate, the frame count, and the frame rate. If an
error occurs, the status bar shows it and the capture stops.

The vertical axis shows divisions. One division is the volts per division of the channel, which
the legend shows.

## Install the WinUSB driver for the real scope

Do this one time for each USB port that you use. You need administrator rights.

1. Connect the scope. Close the Hantek software.
2. Download Zadig from <https://zadig.akeo.ie/> and start it.
3. Select **Options → List All Devices**.
4. Select the device with USB ID `04B5 6CDE`. Windows can show it as `DSO Device`.
   **Caution:** make sure that the USB ID is `04B5 6CDE`. Do not replace the driver of a
   different device.
5. Select **WinUSB** as the target driver. Click **Replace Driver** (or **Install Driver**).
6. Disconnect the scope and connect it again.

After this, the Hantek software does not find the scope. To use the Hantek software again,
remove the WinUSB driver in Device Manager and install the Hantek driver again.

## Development

```
uv sync
uv run pytest -q
```

The unit tests do not need a scope.

## License

MIT. See `LICENSE`. This product contains code adapted from hantek6254bd-mac (MIT) and
libhantek6xx4 (BSD-2-Clause). See `THIRD_PARTY_NOTICES.md`.
