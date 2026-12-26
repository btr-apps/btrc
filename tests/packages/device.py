"""Runs the program of a package of tests on a device, for `btrc-build test`.

    python3 -B tests/packages/device.py <device> <package> <seconds> [arguments]

Prints a line of JSON: the exit status and the output of the program, `late` if it was ended after these seconds, or
`missing` with the reason if the device isn't here.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "engine" / "python")]

from tests.devices import Missing, run_on  # noqa: E402


def main(device: str, package: str, seconds: str, *arguments: str) -> dict:
    data = Path(package, "data")
    try:
        done = run_on(device, package, arguments, timeout=float(seconds), files=[data] if data.is_dir() else [])
    except Missing as error:
        return {"missing": str(error)}
    except TimeoutError as error:
        return {"late": True, "output": str(error).partition("\n")[2], "exit": 124}
    return {"exit": done.exit, "output": done.output}


if __name__ == "__main__":
    print(json.dumps(main(*sys.argv[1:])))
