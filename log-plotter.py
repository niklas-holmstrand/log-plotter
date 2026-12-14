#!/usr/bin/env python3
"""Plot streamed values from a serial device while passing log lines to stdout.

Setup lines start with the visible time scale in seconds, followed by
colon-delimited name:min:max triples, for example:
    S-10:temperature:0:100:pressure:0:10
Data lines contain one value per quantity, separated by whitespace or commas:
    P-21.5,1.02
"""

from __future__ import annotations

import argparse
from collections import deque
from datetime import datetime
import math
import os
import queue
import re
import select
import subprocess
import sys
import termios
import threading
import time
import tty
from typing import Any, NamedTuple, TextIO

DEFAULT_DEVICE = "/dev/ttyACM0"
RECONNECT_INTERVAL = 1.0
MAX_STORED_SAMPLES = 10_000

_LOG_LOCK = threading.Lock()
_RECORDING_FILE: TextIO | None = None
_RECORDING_ACTIVE = False


class Quantity(NamedTuple):
    name: str
    minimum: float
    maximum: float


def parse_setup(text: str) -> tuple[float, list[Quantity]]:
    fields = text.split(":")
    if len(fields) < 4 or (len(fields) - 1) % 3:
        raise ValueError("expected seconds followed by name:min:max triples")

    try:
        window_seconds = float(fields[0])
    except ValueError as exc:
        raise ValueError("time scale must be a number of seconds") from exc
    if not math.isfinite(window_seconds) or window_seconds <= 0:
        raise ValueError("time scale must be a finite number greater than zero")

    quantities = []
    for index in range(1, len(fields), 3):
        name = fields[index].strip()
        if not name:
            raise ValueError("quantity names cannot be empty")
        try:
            minimum = float(fields[index + 1])
            maximum = float(fields[index + 2])
        except ValueError as exc:
            raise ValueError(f"invalid limits for {name!r}") from exc
        if minimum >= maximum:
            raise ValueError(f"minimum must be less than maximum for {name!r}")
        quantities.append(Quantity(name, minimum, maximum))
    return window_seconds, quantities


def parse_values(text: str) -> list[float]:
    fields = [part for part in re.split(r"[\s,;:]+", text.strip()) if part]
    if not fields:
        raise ValueError("no values provided")
    try:
        return [float(field) for field in fields]
    except ValueError as exc:
        raise ValueError("data values must be numbers") from exc


def open_serial_device(device: str) -> TextIO:
    try:
        subprocess.run(
            ["stty", "-F", device, "115200", "raw", "-echo"],
            check=True,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise OSError("stty command was not found") from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip()
        raise OSError(
            f"could not configure {device}: {detail or exc}"
        ) from exc

    try:
        return open(device, "r", encoding="utf-8", errors="replace")
    except OSError as exc:
        raise OSError(f"could not open {device}: {exc}") from exc


def log_stdout(message: str) -> None:
    with _LOG_LOCK:
        timestamp = datetime.now().strftime("%H.%M.%S.%f")[:-3]
        output = (
            _RECORDING_FILE
            if _RECORDING_ACTIVE and _RECORDING_FILE is not None
            else sys.stdout
        )
        print(f"{timestamp} - {message}", file=output, flush=True)


def toggle_recording() -> None:
    global _RECORDING_ACTIVE, _RECORDING_FILE

    with _LOG_LOCK:
        if _RECORDING_ACTIVE:
            _RECORDING_ACTIVE = False
            return

        if _RECORDING_FILE is None:
            try:
                _RECORDING_FILE = open("recording.log", "w", encoding="utf-8")
            except OSError as exc:
                print(
                    f"plotter: could not create recording.log: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
                return

        timestamp = datetime.now().strftime("%H.%M.%S.%f")[:-3]
        print(f"{timestamp} - recording started", file=sys.stdout, flush=True)
        _RECORDING_ACTIVE = True


def close_recording() -> None:
    global _RECORDING_ACTIVE, _RECORDING_FILE

    with _LOG_LOCK:
        _RECORDING_ACTIVE = False
        if _RECORDING_FILE is not None:
            try:
                _RECORDING_FILE.close()
            except OSError as exc:
                print(
                    f"plotter: could not close recording.log: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
            finally:
                _RECORDING_FILE = None


def enable_keyboard_zoom() -> tuple[int, list[Any]] | None:
    if not sys.stdin.isatty():
        print(
            "plotter: stdin is not a terminal; keyboard zoom is disabled",
            file=sys.stderr,
        )
        return None

    fd = sys.stdin.fileno()
    original_settings = None
    try:
        original_settings = termios.tcgetattr(fd)
        tty.setcbreak(fd)
        settings = termios.tcgetattr(fd)
        settings[3] &= ~termios.ECHO
        termios.tcsetattr(fd, termios.TCSANOW, settings)
    except (OSError, termios.error) as exc:
        if original_settings is not None:
            try:
                termios.tcsetattr(fd, termios.TCSADRAIN, original_settings)
            except (OSError, termios.error) as restore_exc:
                print(
                    f"plotter: could not restore terminal settings: {restore_exc}",
                    file=sys.stderr,
                    flush=True,
                )
        print(
            f"plotter: keyboard zoom is disabled: {exc}",
            file=sys.stderr,
            flush=True,
        )
        return None
    return fd, original_settings


def zoom_time_range(window_seconds: float, key: str) -> float:
    new_window = window_seconds / 2 if key == "+" else window_seconds * 2
    if not math.isfinite(new_window) or new_window <= 0:
        raise ValueError("time range is outside the supported numeric range")
    return new_window


def read_input(events: queue.Queue[str], device: str) -> None:
    """Keep reading the serial device, reconnecting after it disappears."""
    closed_logged = False
    while True:
        try:
            source = open_serial_device(device)
        except OSError as exc:
            if not closed_logged:
                log_stdout("device closed")
                print(f"plotter: could not open {device}: {exc}", file=sys.stderr, flush=True)
                closed_logged = True
            time.sleep(RECONNECT_INTERVAL)
            continue

        log_stdout("device opened")
        closed_logged = False
        try:
            for line in source:
                events.put(line.rstrip("\r\n"))
        except OSError as exc:
            print(f"plotter: serial read failed: {exc}", file=sys.stderr, flush=True)
        finally:
            try:
                source.close()
            except OSError as exc:
                print(f"plotter: serial close failed: {exc}", file=sys.stderr, flush=True)

        log_stdout("device closed")
        closed_logged = True
        time.sleep(RECONNECT_INTERVAL)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--device",
        default=DEFAULT_DEVICE,
        help=f"serial device to read (default: {DEFAULT_DEVICE})",
    )
    args = parser.parse_args()

    try:
        import matplotlib.pyplot as plt
        from matplotlib.animation import FuncAnimation
    except ImportError:
        print(
            "plotter: matplotlib is required; install it with 'python -m pip install matplotlib'",
            file=sys.stderr,
        )
        return 2

    events: queue.Queue[str] = queue.Queue()
    threading.Thread(
        target=read_input, args=(events, args.device), daemon=True
    ).start()

    figure = plt.figure()
    quantities: list[Quantity] = []
    axes = []
    lines = []
    samples: deque[tuple[float, list[float]]] = deque(maxlen=MAX_STORED_SAMPLES)
    started_at = time.monotonic()
    latest_time = 0.0
    window_seconds = 60.0
    keyboard_fd: int | None = None

    def setup_plot(new_window_seconds: float, new_quantities: list[Quantity]) -> None:
        nonlocal quantities, axes, lines, latest_time, started_at, window_seconds
        quantities = new_quantities
        window_seconds = new_window_seconds
        samples.clear()
        latest_time = 0.0
        started_at = time.monotonic()
        figure.clear()
        grid = figure.subplots(len(quantities), 1, sharex=True, squeeze=False)
        axes = [row[0] for row in grid]
        lines = []
        for ax, quantity in zip(axes, quantities):
            (line,) = ax.plot([], [], label=quantity.name)
            ax.set_ylim(quantity.minimum, quantity.maximum)
            ax.set_ylabel(quantity.name)
            ax.legend(loc="upper right")
            ax.grid(True)
            lines.append(line)
        axes[-1].set_xlabel("Time (s)")
        figure.tight_layout()

    def process_line(line: str) -> None:
        nonlocal latest_time
        if line.startswith("L-"):
            log_stdout(line[2:])
        elif line.startswith("S-"):
            try:
                setup_plot(*parse_setup(line[2:]))
            except ValueError as exc:
                print(
                    f"plotter: invalid setup: {exc}; received {line!r}",
                    file=sys.stderr,
                    flush=True,
                )
        elif line.startswith("P-"):
            if not quantities:
                print(
                    f"plotter: received data before setup: {line!r}",
                    file=sys.stderr,
                    flush=True,
                )
                return
            try:
                values = parse_values(line[2:])
                if len(values) != len(quantities):
                    raise ValueError(
                        f"expected {len(quantities)} values, received {len(values)}"
                    )
            except ValueError as exc:
                print(f"plotter: invalid data: {exc}", file=sys.stderr, flush=True)
                return
            latest_time = time.monotonic() - started_at
            samples.append((latest_time, values))

    def update(_frame: int):
        nonlocal keyboard_fd, window_seconds
        while True:
            try:
                event = events.get_nowait()
            except queue.Empty:
                break
            process_line(event)

        if keyboard_fd is not None:
            try:
                while select.select([keyboard_fd], [], [], 0)[0]:
                    key = os.read(keyboard_fd, 1).decode("ascii", errors="ignore")
                    if not key:
                        keyboard_fd = None
                        break
                    if key in ("+", "-"):
                        try:
                            window_seconds = zoom_time_range(window_seconds, key)
                        except ValueError as exc:
                            print(f"plotter: {exc}", file=sys.stderr, flush=True)
                    elif key == " ":
                        toggle_recording()
            except (OSError, ValueError) as exc:
                print(
                    f"plotter: keyboard input failed; zoom disabled: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
                keyboard_fd = None

        if samples and lines:
            left = max(0.0, latest_time - window_seconds)
            right = max(window_seconds, latest_time)
            visible_samples = [sample for sample in samples if sample[0] >= left]
            x_values = [sample[0] for sample in visible_samples]
            for index, line in enumerate(lines):
                line.set_data(
                    x_values, [sample[1][index] for sample in visible_samples]
                )
            for ax in axes:
                ax.set_xlim(left, right if right > left else left + 1)
        return lines

    keyboard_state = enable_keyboard_zoom()
    if keyboard_state is not None:
        keyboard_fd = keyboard_state[0]
    try:
        animation = FuncAnimation(
            figure, update, interval=50, blit=False, cache_frame_data=False
        )
        # Keep a reference alive for as long as the GUI is open.
        _ = animation
        plt.show()
    finally:
        close_recording()
        if keyboard_state is not None:
            try:
                termios.tcsetattr(
                    keyboard_state[0],
                    termios.TCSADRAIN,
                    keyboard_state[1],
                )
            except (OSError, termios.error) as exc:
                print(
                    f"plotter: could not restore terminal settings: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
