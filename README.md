# hantek6254

An open-source oscilloscope application for the Hantek 6254BD USB oscilloscope on Windows 11.

It uses the Microsoft WinUSB driver and libusb. It does not use the Hantek kernel driver or the
Hantek DLLs. Thus it operates with Memory Integrity (HVCI) on.

## Status

This version is not complete.

* The application operates the real scope: 4 channels, volts per division, coupling, probe
  factor, timebase, and an edge trigger.
* Not available yet: measurements, cursors, export, record length, trigger position, and
  vertical position.
* The gain and offset accuracy is not measured yet. At 2 V/div the trace can show an offset of
  about +0.25 V.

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

Connect the scope, then start the application:

```
uv run hantek6254
```

To try the application without a scope, use the simulated device. It gives a 2 V square wave on
CH1, a sine wave on CH2, a triangle wave on CH3, and 0 V on CH4.

```
uv run hantek6254 --simulated
```

### Buttons

* **Run** — capture frames continuously.
* **Stop** — stop the capture.
* **Single** — capture one frame, then stop.

### Controls

* **Channels** — for each channel: on or off, volts per division, DC or AC coupling, and the
  probe factor (×1 or ×10). Set the probe factor to the setting of the probe. At least one
  channel stays on.
* **Horizontal** — time per division. The screen has 10 divisions. The application selects the
  sample rate, and shows it below the time per division. At the shortest times per division,
  the record can be shorter than the screen.
* **Trigger** — source channel, rising or falling edge, level in volts, and mode. **Auto** shows
  a frame also when there is no trigger event. **Normal** shows a frame only after a trigger
  event. The trigger point is at time 0, at the centre of the screen.

The dashed horizontal line shows the trigger level, in the colour of the source channel. Drag
the line to change the level.

### Display

The vertical axis shows divisions. One division is the volts per division of the channel, which
the legend shows. The horizontal axis shows the time from the trigger point.

The status bar shows the state, the sample rate, the trigger status of the last frame, the frame
count, and the frame rate.

### Connection and errors

* If the scope is not connected, the status bar shows **No device**. The application tries to
  connect again every 2 seconds. Connect the scope, and the buttons become available.
* If you disconnect the scope during a capture, the capture stops and the status bar shows
  **No device**. Connect the scope again. The application connects again and keeps your
  settings. Push **Run** to start the capture again.
* If a frame is not valid, the status bar shows the error and the capture continues.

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
