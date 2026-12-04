# hantek6254

An open-source oscilloscope application for the Hantek 6254BD USB oscilloscope on Windows 11.

It uses the Microsoft WinUSB driver and libusb. It does not use the Hantek kernel driver or the
Hantek DLLs. Thus it operates with Memory Integrity (HVCI) on.

## Status

This version is not complete.

* The application operates the real scope: 4 channels, volts per division, coupling, probe
  factor, vertical position, timebase, horizontal position, record length, and an edge trigger.
* Measurements, cursors, record files (save and open), and CSV export are available.
* Zero calibration and gain match commands correct the offset and gain (see Accuracy). A
  volts correction file corrects the volts of each channel and range (see Volts correction).
* A desktop shortcut starts the application with one click.
* The window sets the signal generator output (see Signal generator). Python code can also
  set it.

## Requirements

* Windows 11, x64. Memory Integrity can stay on.
* Python 3.12 or later.
* [uv](https://docs.astral.sh/uv/) to install and run the application.
* For the real scope: a USB 2.0 high-speed port, and the WinUSB driver on the scope (see below).

## Install

```
git clone https://github.com/freudenthal/hantek6254bd_gui hantek6254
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

To open a record file at start, add its name:

```
uv run hantek6254 capture.hk6254
```

### Start with one click

Make a shortcut on the desktop and in the Start menu, one time:

```
uv run hantek6254 --install-shortcut
```

The shortcut "Hantek 6254BD" starts the application with no console window. It uses the
environment of this folder: if you move or delete the folder, or delete `.venv`, run `uv sync`
and the command again. `uv run hantek6254 --remove-shortcut` deletes the shortcut.

At each start (from the shortcut or with `uv run hantek6254`) the application writes a log
to `%LOCALAPPDATA%\hantek6254\hantek6254.log`: connect, disconnect, and errors.
A message that repeats is written one time, with the number of repeats. If an unexpected error
occurs, the capture stops, a message box shows it, and the log holds the details.

### Buttons

* **Run** — capture frames continuously.
* **Stop** — stop the capture.
* **Single** — capture one frame, then stop.
* **Reset zoom** — show the time/div window again (see Zoom and scroll).

### Controls

* **Channels** — for each channel: on or off, volts per division, DC or AC coupling, the probe
  factor (×1, ×10, or ×100), and the vertical position in divisions. Set the probe factor to the
  setting of the probe. At least one channel stays on. The vertical position moves the trace on
  the screen only. The input range of the scope does not move: a signal more than about 5
  divisions from 0 V is clipped also when you move the trace.
* **Horizontal** — time per division, position, and depth. The screen has 10 divisions.
  * **Position** is the time at the centre of the screen, in divisions from the trigger point.
    The trigger point is always at the centre of the record, so a position that is not 0 makes
    the record longer in time and the sample rate lower.
  * **Depth** is the number of samples in each channel: 4096 to 16384 with 3 or 4 channels,
    to 32768 with 2 channels, to 65536 with 1 channel. A larger depth gives a higher sample
    rate for the same time per division.
  * The application selects the sample rate, and shows it below the depth. At the shortest
    times per division the scope cannot sample fast enough to fill the record in 10 divisions.
    Then the record is longer than the screen.
* **Trigger** — source channel, rising or falling edge, level in volts, and mode. **Auto** shows
  a frame also when there is no trigger event. **Normal** shows a frame only after a trigger
  event. The trigger point is at time 0, at the centre of the screen.

The dashed horizontal line shows the trigger level, in the colour of the source channel. Drag
the line to change the level.

### Cursors

Set **Mode** to **Time** or **Voltage** to show two cursor lines. Drag the lines.

* **Time** shows t1, t2, the difference Δt, and 1/Δt.
* **Voltage** shows V1, V2, and the difference ΔV, in volts of the channel that you select.

### Measurements

The table below the plot shows, for each channel that is on: peak-to-peak, maximum, minimum,
mean, RMS, frequency, and period. The values use all samples of the record, also the samples
that are not on the screen. Mean and RMS are not cycle values: a part of a period at the record
ends changes them a little. The frequency comes from the rising crossings of the middle level,
with a hysteresis of 10 % of peak-to-peak. It shows — if the record has fewer than 2 rising
crossings. **Clipped** means that the signal goes outside the input range: the values are not
correct. At 500 MSa/s and 1 GSa/s the scope multiplies the data by a factory gain; the
application uses the codes of a clipped signal at that gain, so **Clipped** is correct in all
modes. While the capture runs, the table changes 4 times per second.

### Files

The **File** menu has these commands. Save and Export use the last frame (or the open record).

* **Open record** (Ctrl+O) — open a record file (`.hk6254`). The capture stops, and the
  application shows the record and its settings: the status bar shows **Replay**. You can change
  the volts per division and the positions, and use the cursors. Push **Run** or **Single** to go
  back to the scope, with the settings of the record.
* **Save record** (Ctrl+S) — save the raw samples and the settings as a record file. The file
  format is the format of the hantek6254bd-mac application. A record saved with a volts
  correction (see Volts correction) has one more item, `gains`: the volts factor of each
  channel. A record of a frame at a factory gain below 1 has one more item, `clip_codes`: the
  codes of a clipped signal for each channel. The hantek6254bd-mac application can refuse
  such a file. This application opens
  the record files of hantek6254bd-mac.
* **Export CSV** (Ctrl+E) — save a CSV file with one line for each sample: `time_s`, the volts
  of each channel (`CH1_V` ...), and the raw ADC codes (`CH1_code` ...). Time 0 is the trigger
  point.

### Display

The vertical axis shows divisions. One division is the volts per division of the channel, which
the legend shows. The legend also shows a vertical position that is not 0. The horizontal axis shows the time from the trigger point.

The status bar shows the state, the sample rate, the trigger status of the last frame, the frame
count, the frame rate, the calibration files in use, and the last message. The calibration
label is `Cal: zero gain volts`: each word is `-` when that file is not in use (no file, an
empty file, or a file of a different scope). Hold the mouse on the label to see the file
paths. Hold the mouse on the message to see all of a long message.

### Zoom and scroll

Time/div sets the window: 10 divisions. Depth sets the number of points in the record, thus the
sample rate. When the sample rate is at its maximum (fast time/div), a large depth gives a
record that is longer than the window. Use zoom and scroll to see all of it.

* **Mouse wheel** — zoom the time axis in or out around the mouse pointer.
* **Left drag** on an empty part of the plot — scroll the time axis. A drag on the trigger level
  line or on a cursor line moves that line.
* **Right drag** — zoom the time axis.
* **Double-click** or **Reset zoom** — show the time/div window again.

The view stays inside the record and shows at least 20 samples. The voltage axis does not
move. The axis label shows the zoom factor and the time between two ticks, for example
`Time (50 ns/div, zoom ×3.3, 20 ns/tick)`. A new frame keeps the zoom. A change of time/div or
horizontal position, and a record that you open, reset it. Zoom changes only the view: the
scope settings and the measurements (full record) do not change. When a time cursor pair is
fully out of the view, it moves into the view.

### Connection and errors

* If the scope is not connected, the status bar shows **No device**. The application tries to
  connect again every 2 seconds. Connect the scope, and the buttons become available.
* If you disconnect the scope during a capture, the capture stops and the status bar shows
  **No device**. Connect the scope again. The application connects again and keeps your
  settings. Push **Run** to start the capture again.
* If a frame is not valid, the status bar shows the error and the capture continues.
* If a calibration file (`zero-trim.json`, `gain-match.json`, or `volts-cal.json`) is
  damaged, the application does not open the scope. The status bar shows **No device** and
  `Error: ...` with the file name and "Delete the file or make it again". The application
  does not try again. Delete the file or make it again, then start the application again.
* The first frame after each connection is not shown: on the scope it can read up to 16 %
  too much peak-to-peak.

### Window settings

When you close the window, the application saves your settings in
`%LOCALAPPDATA%\hantek6254\window-state.json`: the channels (on or off, volts per division,
coupling, probe factor, vertical position), the time per division, horizontal position, depth,
trigger, the signal generator values, the cursor mode, the last folder, and the window size
and position. At the next start the window uses them. The signal generator output is always
off at start. If the file is not valid, the window uses the default settings and writes a
warning to the log. To go back to the default settings, close the application and delete the
file. The simulated device (`--simulated`) does not read or write the file.

### Accuracy

These values were measured on one 6254BD with the probe compensation output (1 kHz), open
inputs, and a FNIRSI 2C53T meter as the DC reference. Other units can be different.

* **Volts** — without a volts correction file, the scope reads 1.5 to 5.8 % low (1.5 to 1.9 %
  at 2 V/div, 3.4 to 3.9 % at 0.2 to 1 V/div, 5.3 to 5.8 % at 10 to 100 mV/div; one channel
  1.4 to 1.8 % different from the others). With the volts correction file of the scope (see
  Volts correction): within ±0.5 % of the meter at 10 mV/div to 10 V/div with 1, 2, or 4
  channels, and within 0.35 % at 5 mV/div. At 2 mV/div the factor repeats only to about ±2 %.
  The probe compensation output of the measured scope is about 2.08 V, not 2.00 V.
* **Channel match** — after the gain match (see below): up to 250 MSa/s a channel reads the same within
  0.2 % with any set of channels (measured on CH3 and CH4), and at 500 MSa/s and 1 GSa/s
  within 0.5 % of the low-rate
  value. Neighbouring samples agree within about 0.2 code. Without the gain match: with two or
  more channels, the second and later channels read up to 0.9 % high; at 500 MSa/s and 1 GSa/s
  the application uses the amplitude table in the scope memory (−0.2 to +2.6 %; without any
  correction up to 7.7 % low), and neighbouring samples can differ by up to 2 %.
* **Zero level** — without a zero calibration, the zero level at 20 mV/div and below is too
  high by about 2 to 3 mV (at 2 mV/div, more than 1 division). After the zero calibration (see
  below) it is within 0.3 code (0.012 division) at 20 mV/div and above, and within about 0.3 mV
  at 2 to 10 mV/div. With the CH2 input shorted it was within 0.06 mV at 2 mV/div to
  0.1 V/div. (On the test bench all channels read about −5.5 mV at 0 V: the cause was the
  bench ground wiring, not the scope.)
* **AC coupling** — at 1 V/div, 1 kHz: the mean is within 0.15 code of 0 V, the amplitude
  within 0.03 % of DC coupling, and the tilt of the square wave 0.11 %.
* **First frame** — the first frame after the scope opens reads 10 to 16 % too much
  peak-to-peak. The window does not show it.
* **Time** — all sample rates agree within 0.001 %. The trigger point (time 0) is within 1
  sample of the edge up to 250 MSa/s, and within 3 samples at 500 MSa/s and 1 GSa/s.
* **Bandwidth** — not measured.

### Zero calibration

Do this one time for each scope, and again if the zero level moves (for example after a long
time or at a very different room temperature).

1. Connect the scope and let it warm up for 15 minutes.
2. Disconnect all four inputs (no probes, no cables).
3. Run `uv run hantek6254 --zero-cal` in the `hantek6254` folder. It takes about 1 minute.

The command saves the result in `%LOCALAPPDATA%\hantek6254\zero-trim.json`. The application
uses it when it opens the scope. The file holds the identification of the scope. The
application does not use the file with a different scope. If an input is not at 0 V, the
command stops with a message and saves nothing.

### Gain match

Do this after the zero calibration. It corrects the gain at 500 MSa/s and 1 GSa/s, and the
gain of the second, third, and fourth channel when two or more channels are on.

1. Connect probes from one or more inputs to the probe compensation output of the scope. Set
   the probes to ×1. CH3 and CH4 give the most data: with probes on these two inputs the
   command can measure all four ADC inputs.
2. Run `uv run hantek6254 --gain-cal`. It finds the inputs with the signal by itself and takes
   about 1 minute.
3. Optional: set the probes to ×10 and run it again (for 10 to 100 mV/div). Move the probes to
   the other inputs and run it again. Each run keeps the values of the other inputs.

The command saves the result in `%LOCALAPPDATA%\hantek6254\gain-match.json`. The application
uses it for the same scope only. An input with no match uses the values of the other inputs
(4 ADC inputs) or the amplitude table correction (500 MSa/s and 1 GSa/s).

### Volts correction

The zero calibration and the gain match make the channels and modes agree with each other.
They do not make the volts correct. The file `%LOCALAPPDATA%\hantek6254\volts-cal.json` holds
a factor (true volts / shown volts) for each channel and volts per division, measured against
a voltage reference. It can also hold a correction for the signal generator.

* The file belongs to one scope: it holds the identification of the scope, and the
  application does not use it with a different scope.
* The application uses it when it opens the scope. The volts, the measurements, the
  cursors, and CSV export use the factors. The trigger level is at the corrected volts.
* With no file, the application uses the nominal scale (see Accuracy).
* The application has no command to make the file. Make it from your own measurements
  against a voltage reference. A factor must be from 0.85 to 1.2.

### Signal generator

The scope has a signal generator output ("Gen Out"). The row "Signal generator" under the
measurement table sets it:

* **Wave**: Sine, Square, Ramp, or DC.
* **Frequency**: type a value with an SI prefix, for example `1000`, `2.5k`, `1 MHz`, or
  `250 m` (250 mHz). Press Enter to send it. The arrows and the mouse wheel go in 1-2-5 steps
  (1 kHz, 2 kHz, 5 kHz, ...). Off for DC.
* **Amplitude**: peak to peak (Vpp), 0 to 7 Vpp. Off for DC.
* **Offset**: −3.5 to 3.5 V. For DC its name is **DC level**: the output voltage. Vpp / 2 +
  |offset| cannot be more than 3.5 V: each box limits the range of the other.
* **Duty**: 1 to 99 %, Square and Ramp only. Square: the high part of the period. Ramp: the
  rising part (50 % gives a triangle).
* **Output off / Output on**: switches the output. It is green when the output is on.

A change goes to the scope at once, also during Run. When the window opens or connects again,
it sends the row settings, so an output that an earlier session left on goes off. When the
window closes, the output goes off.

You can also set it from Python, in the project folder (`uv run python`):

```python
from hantek6254.device import GeneratorSettings, Scope

with Scope() as scope:
    scope.set_generator(GeneratorSettings("sine", frequency=1000, amplitude=1.0, offset=0.0,
                                          enabled=True))
```

* `wave`: `"sine"`, `"square"`, `"ramp"`, or `"dc"`.
* `frequency`: more than 0 Hz, up to 25 MHz. Above about 2 MHz the amplitude falls (−0.7 dB
  at 2 MHz, −8.3 dB at 10 MHz, −18.8 dB at 25 MHz, measured with 6 scope inputs on the
  output; a second scope saw the same fall, so the cause is the generator and the cable
  load).
* `amplitude`: the peak from the offset (half of Vpp), 0 to 3.5 V. `offset`: −3.5 to 3.5 V.
  Amplitude + |offset| must not be more than 3.5 V. For `"dc"`, the output is the offset.
* `duty`: 0.01 to 0.99. Square: the high part of the period. Ramp: the rising part (0.5 gives
  a triangle).
* `enabled=False` switches the output off.

From Python, the output stays on when your script closes the scope, also after the scope is
opened again. To stop it, send the settings with `enabled=False`.

`Scope()` with no arguments does not use the generator correction. To use it from Python:
`Scope(volts_cal_path=default_volts_path())`, with
`from hantek6254.device.calibration import default_volts_path`. The window always uses it.

Accuracy, measured on one scope against the FNIRSI meter and on CH1 of the scope:

* Without a correction: DC and offset 1.0695 × set value + 11.3 mV; amplitude 3.7 to 8.4 %
  low; frequency +0.024 %.
* With the generator correction in `volts-cal.json`: DC within −1.0 to +2.0 mV from −1.8 to
  +2.6 V; amplitude −0.29 to −0.51 % (0.05 Hz, meter) and +0.57 to +0.76 % (CH1 with its volts
  correction; −2.2 % at 100 mV); offset and DC −2.6 to −15.9 mV (CH1); frequency within
  0.0001 % at 1 and 10 kHz.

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
