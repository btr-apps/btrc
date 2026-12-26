"""Runs a program on a device, or keeps a device running. `tests/devices/__init__.py` says how."""

import signal
import sys
from pathlib import Path

from tests.devices import DEVICES, device, hold, run_on


def main(words: list[str]) -> int:
    if len(words) >= 3 and words[0] == "run":
        done = run_on(words[1], words[2], words[3:], timeout=600)
        print(done.output, end="")
        for name, data in done.files.items():
            Path("build", "devices", name).parent.mkdir(parents=True, exist_ok=True)
            Path("build", "devices", name).write_bytes(data)
            print(f"build/devices/{name}: {len(data)} bytes", file=sys.stderr)
        return done.exit
    if len(words) == 2 and words[0] == "hold":
        hold(device(words[1]))
        print(f"{words[1]} is running, and stays until this program ends", flush=True)
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        signal.pause()
    if not words:
        for name in DEVICES:
            print(f"{name:17}{device(name).missing() or 'here'}")
        return 0
    print("usage: python3 -m tests.devices [run <device> <package> [arguments] | hold <device>]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
