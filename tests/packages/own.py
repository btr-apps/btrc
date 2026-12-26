"""The one place where the tools of this folder delete and overwrite.

Names of files come from the messages of a compiler, from the texts of tests and from the command line, and a path can lead anywhere
through `..` or a link. So each is resolved first, and refused if it isn't in the folder that the tool owns.
"""

import os
import shutil
import tomllib
from pathlib import Path

MARK = ".copy-of-the-repository"  # is in each folder that `copied` has made
BUILT = ("build", ".git", "__pycache__", "node_modules")


def lists(packages: Path) -> dict[str, dict]:
    """What the moved.toml of each package says, by the name of the package."""
    return {file.parent.name: tomllib.loads(file.read_text()) for file in sorted(packages.glob("*/moved.toml"))}


class Own:
    """A folder whose content the tools may delete and overwrite."""

    def __init__(self, folder: Path):
        self.folder = Path(os.path.realpath(folder))

    @classmethod
    def copied(cls, source: Path, folder: Path) -> "Own":
        """A copy of `source` in a folder that somebody has named. What is there already goes only if an earlier run has made it."""
        source, real = (Path(os.path.realpath(each)) for each in (source, folder))
        if source == real or source in real.parents or real in source.parents:
            raise PermissionError(f"{folder} is {real}, and a copy of {source} can't be there: nothing was changed")
        if real.exists() and not (real.is_dir() and ((real / MARK).is_file() or not any(real.iterdir()))):
            raise PermissionError(f"{real} is there already, and none of these tools has made it: nothing was changed")
        shutil.rmtree(real, ignore_errors=True)
        shutil.copytree(source, real, symlinks=True, ignore=shutil.ignore_patterns(*BUILT))
        (real / MARK).touch()
        return cls(real)

    def at(self, path: str | Path) -> Path:
        """Where `path` is after all links and `..`, if that is below this folder. The folder itself isn't."""
        real = Path(os.path.realpath(self.folder / path))
        if self.folder not in real.parents:
            raise PermissionError(f"{path} is {real}, and that isn't in {self.folder}: nothing was changed")
        return real

    def remove(self, path: str | Path) -> None:
        """Deletes a file, or a folder with everything in it, if there is one. A link isn't deleted, and neither is what it leads to."""
        real = self.at(path)
        if (self.folder / path).is_symlink():
            raise PermissionError(f"{path} is a link to {real}: nothing was changed")
        if real.is_dir():
            shutil.rmtree(real)
        else:
            real.unlink(missing_ok=True)

    def write(self, path: str | Path, content: str | bytes) -> None:
        """Puts a file there, in place of one that is there already."""
        real = self.at(path)
        real.parent.mkdir(parents=True, exist_ok=True)
        real.write_bytes(content if isinstance(content, bytes) else content.encode())

    def copy(self, source: Path, path: str | Path, *without: str) -> Path:
        """Puts a copy of a folder there, in place of one that is there already. A link becomes a copy of what it leads to."""
        self.remove(path)
        shutil.copytree(source, self.at(path), ignore=shutil.ignore_patterns(*without))
        return self.at(path)
