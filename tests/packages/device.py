"""Runs the program of a package of tests on a device, for `btrc-build test`.

    python3 -B tests/packages/device.py <device> <package> <program> <seconds> [arguments]

The program is the one that an earlier run named, or empty for a build. Prints a line of JSON: that program, the exit status, the
output and the error output, `late` if it was ended after these seconds, or `missing` with the reason if the device isn't here.
`left` has the modules that don't compile for the device, with their first error: the program is built without them.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests"), str(ROOT / "engine" / "python")]

from tests.devices import HOME, Streams, device, started  # noqa: E402

# What a target has on none of its devices, by the name of a TestNeed.
LACKS = {"web": {"Sockets": "a page has no sockets", "Folders": "a page has no folders, and its files have no links, owners, modes or times",
                 "POSIX": "a page has no processes, no environment and no POSIX", "ChildProcesses": "a page has no processes, no environment and no POSIX"},
         "windows": {"POSIX": "Windows has no functions of POSIX"}}
ERROR = re.compile(r"(?m)^(\S+\.btrc):\d+(?::\d+)?: error .*$")


def build(here, package: Path) -> tuple[Path, dict[str, str]]:
    """The package's program for a device, and the modules that aren't in it because the device's system lacks what they use."""
    left, now = {}, package
    while True:
        try:
            return here.built(now), left
        except RuntimeError as error:
            wrong = {at[1]: at[0] for at in reversed([*ERROR.finditer(str(error))]) if (now / at[1]).is_file() and at[1] != "Main.btrc"}
            if not wrong:
                raise
        left |= wrong
        now = Path(os.environ.get("BTRC_DEVICES_STORE") or HOME) / "packages" / here.name / package.name
        shutil.rmtree(now, ignore_errors=True)
        shutil.copytree(package, now, ignore=shutil.ignore_patterns("build", "data"))
        manifest = (now / "btrc.toml").read_text()
        (now / "btrc.toml").write_text(re.sub(r'path = "([^"]+)"', lambda at: f'path = "{(package / at[1]).resolve()}"', manifest))
        for module in left:
            (now / module).unlink()


def main(name: str, package: str, built: str, seconds: str, *arguments: str) -> dict:
    here = device(name)
    if why := here.missing():
        return {"missing": why}
    program, left = (Path(built), {}) if built else build(here, Path(package).resolve())
    if not built and sys.platform == "darwin":  # the Mac's disk: what would make the next build quick has up to 260 MB for each package
        for state in Path(package, "build").glob(f"state.{here.target}*"):
            state.unlink(missing_ok=True)
    data = Path(package, "data")
    started(here)
    with tempfile.TemporaryDirectory(prefix="btrc-device-", ignore_cleanup_errors=True) as folder:
        room = Path(os.path.realpath(folder), "room")
        room.mkdir()
        if data.is_dir():
            shutil.copytree(data, room / "data")
        texts, late = [Path(folder, each) for each in ("output", "errors")], {}
        with texts[0].open("wb", buffering=0) as output, texts[1].open("wb", buffering=0) as errors:
            try:
                status = here.run(program, list(arguments), float(seconds), room, Streams(subprocess.DEVNULL, output, errors), {})
            except TimeoutError:
                status, late = 124, {"late": True}
        return {"program": str(program), "left": left, "lacks": LACKS.get(here.target, {}) | here.lacks, "exit": status, **late, **{each.name: each.read_text(errors="replace") for each in texts}}


if __name__ == "__main__":
    print(json.dumps(main(*sys.argv[1:])))
