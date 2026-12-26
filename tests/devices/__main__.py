"""Runs a program on a device, or shuts a device down. `tests/devices/__init__.py` says how."""

import sys
from pathlib import Path

from tests.devices import DEVICES, device, run_on


def main(words: list[str]) -> int:
    if len(words) >= 3 and words[0] == "run":
        done = run_on(words[1], words[2], words[3:], timeout=600)
        print(done.output, end="")
        for name, data in done.files.items():
            Path("build", "devices", name).parent.mkdir(parents=True, exist_ok=True)
            Path("build", "devices", name).write_bytes(data)
            print(f"build/devices/{name}: {len(data)} bytes", file=sys.stderr)
        return done.exit
    if len(words) == 2 and words[0] == "stop":
        device(words[1]).stop()
        return 0
    if not words:
        for name in DEVICES:
            print(f"{name:20}{device(name).missing() or 'here'}")
        return 0
    print("usage: python3 -m tests.devices [run <device> <package> [arguments] | stop <device>]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
