# Log Plotter

`log-plotter.py` is meant to combine debug-logging and plotting data from a Arduino environment, initially a Teensy controller. It replaces the serial console, reads messages from the standard serial device and directs them either to a debug-log or to some live graphs.

It is used from log-plot.cpp, .h in (currently) my balance-pin repo.


## Run

Start the plotter with the default device, `/dev/ttyACM0`:

```bash
python3 log-plotter.py
```

Select a different device with `--device`:

```bash
python3 log-plotter.py --device /dev/ttyACM1
```

If the device is unavailable or disconnected (before or during bootloading from 
Arduino ide), the program retries the connection once per second. Connection state changes are written to standard
output as timestamped `device opened` and `device closed` messages.

### Keyboard controls

When stdin is an interactive terminal, focus the terminal running the plotter
and press `+` to halve the visible time range (zoom in), `-` to double it
(zoom out), or Space to toggle log recording. The keys take effect immediately;
you do not need to press Enter.

The first Space press creates `recording.log` in the current directory and
starts writing timestamped log entries there instead of to standard output.
Standard output receives a `recording started` message. Press Space again to
resume logging to standard output; subsequent recordings in the same run append
to the existing `recording.log`. An active recording is closed when the graph
closes. The plotter restores the terminal settings when the graph closes. It
keeps up to the latest 10,000 samples in memory for zooming out.

## Input format

Each input line starts with one of these prefixes:

### Log message: `L-`

The text following `L-` is written to standard output with the current time,
or to `recording.log` while recording:

```text
L-Motor started
```

Example output:

```text
14.05.23.127 - Motor started
```

### Plot setup: `S-`

The setup line starts with the visible time scale in seconds, followed by one
or more `name:min:max` quantity entries. Separate all fields with colons:

```text
S-10:Angle:0:360:Speed:-20:20
```

This creates a 10-second plot with `Angle` and `Speed` quantities, each scaled
to its specified minimum and maximum. A new setup recreates the plot and
clears its previous samples.

### Plot data: `P-`

Send one numeric value for each quantity, in setup order. Values can be
separated by colons, commas, semicolons, or whitespace:

```text
P-34.6:-4.5
```

The graph scrolls to keep the latest data visible within the configured time
scale. Data must follow a valid setup, and each data line must contain the same
number of values as there are configured quantities.

Malformed setup and data messages are reported to standard error. Unrecognized
line prefixes are ignored.