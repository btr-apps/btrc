"""Runs the program of a package of tests on a device, for `btrc-build test`.

    python3 -B tests/packages/device.py <device> <package> <program> <seconds> [arguments]

The program is the one that an earlier run named, or empty for a build. Prints a line of JSON: that program, the exit status, the
output and the error output, `late` if it was ended after these seconds, or `missing` with the reason if the device isn't here.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests"), str(ROOT / "engine" / "python")]

from tests.devices import Streams, device, started  # noqa: E402


def main(name: str, package: str, built: str, seconds: str, *arguments: str) -> dict:
    here = device(name)
    if why := here.missing():
        return {"missing": why}
    program, data = Path(built) if built else here.built(Path(package).resolve()), Path(package, "data")
    started(here)
    with tempfile.TemporaryDirectory(prefix="btrc-device-", ignore_cleanup_errors=True) as folder:
        room = Path(os.path.realpath(folder), "room")
        room.mkdir()
        if data.is_dir() and here.has_files:
            shutil.copytree(data, room / "data")
        texts, late = [Path(folder, each) for each in ("output", "errors")], {}
        with texts[0].open("wb", buffering=0) as output, texts[1].open("wb", buffering=0) as errors:
            try:
                status = here.run(program, list(arguments), float(seconds), room, Streams(subprocess.DEVNULL, output, errors), {})
            except TimeoutError:
                status, late = 124, {"late": True}
        return {"program": str(program), "lacks": getattr(here, "lacks", {}), "exit": status, **late, **{each.name: each.read_text(errors="replace") for each in texts}}


if __name__ == "__main__":
    print(json.dumps(main(*sys.argv[1:])))
