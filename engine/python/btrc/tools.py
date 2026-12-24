"""The parts of btrc that are programs in btrc: the packages in tools/. One is built when something first needs it, and
then it's kept in the store. It gets files and arguments, and what it makes is in files or is what it prints.
"""

import os
import subprocess
import sys

from .build import ENGINE, ROOT, executable_on_path, sources
from .packages import keep
from .run import BuildError
from .store import digest, key

FOLDER = os.path.join(ROOT, "tools")


def tool(store, name: str) -> str:
    """The program of tools/<name>, for this computer. The store has a copy of tools/ in which it's built: btrc's own
    folder can be one where nobody writes, and a tool can use the packages beside it. The build finds out whether there
    is something to do, in a process of its own, because the build of another package can be what asks."""
    store, wants = os.path.realpath(store), os.environ.get("BTRC_TOOL")
    if wants:
        raise BuildError("E0900", f"tools/{wants} can't be built from a package that needs tools/{name}")
    files = {}
    for folder in sorted(each.path for each in os.scandir(FOLDER) if each.is_dir()):
        for path in sources(folder, folder, ("",)):
            with open(path, "rb") as file:
                files[os.path.relpath(path, FOLDER).replace(os.sep, "/")] = file.read()
    home = os.path.join(store, "tools", key("tools", sorted((path, digest(data)) for path, data in files.items())))
    if not os.path.isdir(home):
        keep(home, files)
    os.utime(home)  # so that the store keeps it
    # SDKROOT and BTRC_CC can be for another system, which is what the package that asks is built for.
    other = {"SDKROOT", *(["BTRC_CC", "BTRC_AR"] if executable_on_path("cc") else [])}
    made = subprocess.run([sys.executable, "-B", "-S", "-m", "btrc.build", os.path.join(home, name), store],
                          capture_output=True, text=True, stdin=subprocess.DEVNULL,
                          env={**{each: value for each, value in os.environ.items() if each not in other},
                               "PYTHONPATH": os.path.dirname(ENGINE), "BTRC_TOOL": name})
    if made.returncode:
        raise BuildError("E0900", f"tools/{name} can't be built:\n{made.stderr.strip()}")
    return made.stdout.strip()
