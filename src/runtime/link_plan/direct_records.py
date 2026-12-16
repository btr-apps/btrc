"""Verify native objects against the files and include lookups their compilation observed."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, ClassVar

from src.runtime.link_plan.plan_json import SHA256_DIGEST, PlanJson

if TYPE_CHECKING:
    from concurrent.futures import ThreadPoolExecutor


@dataclass
class CacheProbe:
    key: str | None = None
    scan_s: float = 0.0
    reason: str = "unreadable-input"
    manifest: dict[str, object] | None = None
    receipt_hit: bool = False
    # Set when a direct record named the key: the digest the object had when
    # the record was written, which the restored object must still have.
    object_digest: str | None = None


def compile_inputs(command: list[str]) -> list[str]:
    """Driver inputs in their original order, excluding the output and compile action."""
    arguments = command[1:]
    output = arguments.index("-o")
    del arguments[output : output + 2]
    arguments.remove("-c")
    return arguments


class SharedQueries[T]:
    """One lookup per input key. Spawned workers inherit only completed answers."""

    def __init__(self, results: dict[tuple[str, ...], T] | None = None) -> None:
        self._results = results if results is not None else {}
        self._gates: dict[tuple[str, ...], threading.Lock] = {}
        self._lock = threading.Lock()

    def __reduce__(self):
        with self._lock:
            return type(self), (self._results.copy(),)

    def resolve(self, key: tuple[str, ...], probe: Callable[[], T]) -> T:
        with self._lock:
            if key in self._results:
                return self._results[key]
            gate = self._gates.setdefault(key, threading.Lock())
        with gate:
            with self._lock:
                if key in self._results:
                    return self._results[key]
            result = probe()
            with self._lock:
                self._results[key] = result
                del self._gates[key]
            return result


class HeaderNames:
    """Every header name a file could make the preprocessor look up.

    Read from the text, live or not: each include, include_next and import
    directive and each __has_include operand, in every branch of every
    conditional, so the list is a superset of the lookups any configuration
    makes. A directive may follow comments on its line, which the
    preprocessor reads as spaces. A computed include names the object-like
    macro it expands. A file whose lookups cannot be named this way (a
    directive spelled with a digraph or trigraph, a comment after `#` that
    runs onto the next line, an include through a function-like macro or
    other expression, an embed, a module import, a dependency pragma) or whose
    output can depend on the clock or a file's time (__DATE__, __TIME__,
    __TIMESTAMP__) reads as None.
    """

    # Older command records may lack the search places of macro names
    # split across lines. The shared file sets and object format are unchanged.
    VERSION = 2
    _KEYWORDS = (b"include", b"import", b"embed")
    _COMMENTS = rb"(?:/\*(?:(?!\*/)[^\n])*\*/[ \t]*)*"
    # What may stand between a line's start and a directive keyword: the end
    # of a comment opened on an earlier line, comments, `#` and blanks.
    _LEAD = re.compile(rb"(?:[^\n]*\*/)?[ \t]*" + _COMMENTS + rb"(#|%:|\?\?=)[ \t]*" + _COMMENTS)
    _DIRECTIVE = re.compile(rb"(include_next|include|import|embed)\b([^\n]*)")
    _COMMENT = re.compile(rb"/\*.*?\*/")
    _NAME = re.compile(rb'[ \t]*(?:<([^>\n]*)>|"([^"\n]*)")')
    _MACRO = re.compile(rb"[ \t]*([A-Za-z_][A-Za-z0-9_]*)[ \t]*(?://[^\n]*|/\*[^\n]*)?")
    _PROBE = re.compile(rb"__has_include(?:_next)?\b")
    _PROBE_OPERAND = re.compile(rb'[ \t]*\([ \t]*(?:<([^>\n]*)>|"([^"\n]*)")[ \t]*\)')
    _PROBE_DEFINITION = re.compile(rb"[ \t]*#[ \t]*(?:define|undef|ifdef|ifndef)[ \t]+")
    _PRAGMA = re.compile(rb"^[ \t]*#[ \t]*pragma\b[^\n]*\bdependency\b", re.M)
    _UNNAMED = (b"__DATE__", b"__has_embed", b"@import")
    _CLOCK = re.compile(rb"__TIME(?:STAMP)?__")

    @staticmethod
    def _spliced(data: bytes) -> bytes:
        if b"\\\n" in data or b"\\\r\n" in data:
            return data.replace(b"\\\r\n", b"").replace(b"\\\n", b"")
        return data

    @staticmethod
    def _named(match: re.Match[bytes]) -> tuple[str, str]:
        if match[1] is not None:
            return "angle", os.fsdecode(match[1])
        return "quote", os.fsdecode(match[2])

    # Comments and the literals a comment marker may sit inside, as the
    # preprocessor lexes them; a literal ends at its line's end at the latest.
    _LEXEMES = re.compile(rb'/\*.*?(?:\*/|\Z)|//[^\n]*|"(?:\\.|[^"\\\n])*"?|\'(?:\\.|[^\'\\\n])*\'?', re.S)
    _RAW_STRING = re.compile(rb'(?<![A-Za-z0-9_])(?:u8|u|U|L)?R"')

    @classmethod
    def _uncommented(cls, text: bytes, lines: bool) -> bytes:
        """`text` with each comment read as the space it is. A block comment
        that spans lines keeps its newlines when `lines` is set."""

        def blank(match: re.Match[bytes]) -> bytes:
            lexeme = match[0]
            if lexeme.startswith(b"/*"):
                return b" " + b"\n" * lexeme.count(b"\n") if lines else b" "
            return b" " if lexeme.startswith(b"//") else lexeme

        return cls._LEXEMES.sub(blank, text)

    @classmethod
    def read(cls, data: bytes) -> tuple[tuple[tuple[str, str], ...], tuple[str, ...]] | None:
        """(literal names as (kind, name), macros a computed include expands), or None.

        The first reading takes every line that looks like a directive, so it
        may also take one inside a comment; an extra name only adds places.
        When that reading refuses, the file is read again with its comments
        removed, as the preprocessor sees it, and that reading decides."""
        text = cls._spliced(data)
        if any(word in text for word in cls._UNNAMED) or (b"__TIME" in text and cls._CLOCK.search(text)):
            return None
        if b"dependency" in text and cls._PRAGMA.search(text):
            return None
        found = cls._scan(text)
        if found is not None:
            return found
        if cls._RAW_STRING.search(text):
            return None
        # Whether a directive may start on the line a block comment ends on,
        # or continue past one, is the preprocessor's reading: take both.
        readings = [cls._scan(cls._uncommented(text, lines)) for lines in (True, False)]
        if any(reading is None for reading in readings):
            return None
        return (
            tuple(dict.fromkeys(name for reading in readings for name in reading[0])),
            tuple(dict.fromkeys(macro for reading in readings for macro in reading[1])),
        )

    @classmethod
    def _scan(cls, text: bytes) -> tuple[tuple[tuple[str, str], ...], tuple[str, ...]] | None:
        # Check for a multiline comment after a directive marker. Find
        # the literal opener first, then check the prefix only there.
        opened = text.find(b"/*")
        while opened >= 0:
            marker = opened
            while marker and text[marker - 1] in b" \t":
                marker -= 1
            if text.endswith((b"#", b"%:", b"??="), 0, marker):
                end = text.find(b"\n", opened + 2)
                if text.find(b"*/", opened + 2, len(text) if end < 0 else end) < 0:
                    return None
            opened = text.find(b"/*", opened + 2)
        names: list[tuple[str, str]] = []
        macros: list[str] = []
        positions = []
        for word in cls._KEYWORDS:
            found = text.find(word)
            while found >= 0:
                positions.append(found)
                found = text.find(word, found + 1)
        for start in sorted(positions):
            lead = cls._LEAD.fullmatch(text, text.rfind(b"\n", 0, start) + 1, start)
            if lead is None:
                continue
            if lead[1] != b"#":
                return None
            directive = cls._DIRECTIVE.match(text, start)
            if directive is None:
                continue
            if directive[1] == b"embed":
                return None
            operand = cls._COMMENT.sub(b" ", directive[2])
            name = cls._NAME.match(operand)
            if name is not None:
                names.append(cls._named(name))
                continue
            macro = cls._MACRO.fullmatch(operand.rstrip(b" \t\r"))
            if macro is None:
                return None
            macros.append(macro[1].decode("ascii"))
        if b"__has_include" in text:
            for probe in cls._PROBE.finditer(text):
                line = text.rfind(b"\n", 0, probe.start()) + 1
                if cls._PROBE_DEFINITION.fullmatch(text, line, probe.start()):
                    continue
                operand = cls._PROBE_OPERAND.match(text, probe.end())
                if operand is not None:
                    names.append(cls._named(operand))
                    continue
                if text[probe.end() : probe.end() + 256].lstrip(b" \t").startswith(b"("):
                    return None
        return tuple(dict.fromkeys(names)), tuple(dict.fromkeys(macros))

    @classmethod
    def definitions(cls, data: bytes, macro: str) -> list[tuple[str, str] | None]:
        """Each definition of `macro` in `data`: the header name it spells, or None."""
        text = cls._spliced(data)
        token = macro.encode()
        if token not in text:
            return []
        pattern = re.compile(
            rb"^[ \t]*#[ \t]*define[ \t]+" + re.escape(token) + rb"(\(|[ \t][^\n]*|$)",
            re.M,
        )
        found: list[tuple[str, str] | None] = []
        for match in pattern.finditer(text):
            replacement = cls._COMMENT.sub(b" ", match[1]).strip(b" \t\r")
            name = cls._NAME.fullmatch(replacement)
            found.append(None if match[1].startswith(b"(") or name is None else cls._named(name))
        return found


@dataclass(slots=True)
class _Inputs:
    """A unit or SDK set owns its expectations, never the observed values."""

    files: list[list]
    places: list[list]

    @classmethod
    def read(cls, record: dict) -> _Inputs:
        files, places = record["files"], record["places"]
        for rows in (files, places):
            if not isinstance(rows, list) or not all(
                isinstance(row, list) and len(row) == 2 and isinstance(row[0], str) and row[1] is not None
                for row in rows
            ):
                raise ValueError("invalid direct input record")
        return cls(files, places)


@dataclass(slots=True)
class DirectCandidate:
    """A matching command and manifest, still awaiting input validation."""

    path: Path
    key: str
    object_digest: str
    inputs: _Inputs
    set_name: str


@dataclass(slots=True)
class _InputBatch:
    """Reuse the command pool. Each path has exactly one reader per observation."""

    pool: ThreadPoolExecutor
    jobs: int

    def observe[T](self, names: Iterable[str], read: Callable[[str], T]) -> dict[str, T | None]:
        paths = list(dict.fromkeys(names))
        if not paths:
            return {}
        # Stripe the unique paths over a bounded number of tasks. A large SDK
        # can contain thousands of short stat calls per translation unit.
        width = min(self.jobs, len(paths))

        def stripe(start: int) -> dict[str, T | None]:
            values = {}
            for i in range(start, len(paths), width):
                path = paths[i]
                try:
                    values[path] = read(path)
                except OSError, ValueError, TypeError, KeyError, RecursionError:
                    values[path] = None
            return values

        if width == 1:
            return stripe(0)
        result = {}
        for values in self.pool.map(stripe, range(width)):
            result.update(values)
        return result

    def matching[K, T](
        self, records: dict[K, _Inputs], read: Callable[[str], T], kind: Callable[[str], str]
    ) -> set[K]:
        """Reject a changed input for just the records expecting its old value."""
        files = self.observe((path for record in records.values() for path, _ in record.files), read)
        current = {
            key: record
            for key, record in records.items()
            if all(files[path] == expected for path, expected in record.files)
        }
        places = self.observe((path for record in current.values() for path, _ in record.places), kind)
        return {
            key for key, record in current.items() if all(places[path] == expected for path, expected in record.places)
        }


class DirectRecords:
    """Name a unit's cached object from its command and the files it read.

    A validated object key is a function of the compile command, the compiler,
    the environment and the preprocessor's view of the file system: the bytes
    of every file it read and the answer to every header lookup it made. After
    a build validates a key, a record keeps the files read with their digests,
    and every place a header lookup could land outside an immutable Nix store
    object, with what was there (nothing, a file, a directory). A later build
    whose command, compiler and environment are the same and whose files and
    places all still answer as recorded reuses the key without preprocessing.

    The places come from the header search list the driver reports (`-v`) and
    the header names the files read spell (HeaderNames): each name joined
    with the includer's directory, every quote directory and every system
    directory, so a header created earlier on a search path, or a probe that
    now succeeds, is a miss. A unit any of whose files cannot be read this way,
    or whose search list holds a header map or a mutable framework directory,
    gets no record and is always preprocessed. A file that sits at one of those
    places without being read is recorded only if its directory predates the
    build, so a file created while the unit compiled is never mistaken for one
    the preprocessor already passed over.

    Files inside an immutable store object are recorded by identity (device,
    inode, size, mtime), shared between units as one set; the rest by SHA-256.
    Any failure is a miss.
    """

    SCHEMA = 1
    _LANGUAGES: ClassVar[Mapping[str, str]] = MappingProxyType(
        {
            ".c": "c",
            ".cc": "c++",
            ".cpp": "c++",
            ".cxx": "c++",
            ".m": "objective-c",
            ".mm": "objective-c++",
        }
    )
    # A file system may stamp a change made just after the build started with
    # an earlier time. A stamp in whole seconds comes from one that keeps no
    # finer time (FAT keeps two seconds, HFS+ and ext3 one) and may be that
    # far behind; a finer stamp trails the clock by at most a scheduler tick,
    # or exFAT's 10 ms.
    SLACK_NS = 2_000_000_000
    FINE_SLACK_NS = 100_000_000

    @classmethod
    def may_postdate(cls, stamp_ns: int, started_ns: int) -> bool:
        """Whether a file system time stamp may record a change made at or
        after `started_ns`."""
        slack = cls.SLACK_NS if stamp_ns % 1_000_000_000 == 0 else cls.FINE_SLACK_NS
        return stamp_ns >= started_ns - slack

    def __init__(
        self,
        directory: Path,
        target: str,
        digest: Callable[[Path], str],
        *,
        environment: Callable[[Sequence[str]], Mapping[str, str] | None] | None = None,
        cwd: Path | None = None,
    ) -> None:
        self._environment = environment
        self._cwd = cwd
        self.directory = directory
        self._target = target
        self._digest = digest
        self._lock = threading.Lock()
        self._immutable: dict[str, bool] = {}
        self._searches = SharedQueries[dict[str, object] | None]()
        self._names = SharedQueries[tuple[tuple[tuple[str, str], ...], tuple[str, ...]] | None]()
        self._kinds: dict[str, str] = {}
        self._immutable_paths: dict[str, bool] = {}
        self._facts = SharedQueries[tuple[bool, list[int] | None, frozenset[str], tuple[str, ...]] | None]()
        self._header_places: dict[tuple[str, str, str, str], frozenset[str]] = {}
        self._fixed_definitions: dict[tuple[str, str, str], tuple[tuple[str, str], ...]] = {}
        self._set_places: dict[str, list[list[str]]] = {}
        self._fresh_directories: dict[str, bool] = {}
        self.started_ns = time.time_ns()

    def begin(self, *, restore_only: bool = False) -> None:
        # Probing a prelude must not move the freshness boundary past the
        # translation units whose original probes are still in flight.
        if not restore_only:
            self.started_ns = time.time_ns()
            self._fresh_directories.clear()
        self._kinds.clear()

    # -- shared observations ------------------------------------------------

    _STORE_OBJECT = re.compile(r"/nix/store/[0123456789abcdfghijklmnpqrsvwxyz]{32}-[^/]+")

    def _store_object(self, path: str) -> str | None:
        """The /nix/store object `path` lies inside, if it names one."""
        found = self._STORE_OBJECT.match(path)
        if found is None or ".." in found[0] or (len(path) > found.end() and path[found.end()] != "/"):
            return None
        return found[0]

    def _immutable_object(self, root: str) -> bool:
        with self._lock:
            known = self._immutable.get(root)
        if known is not None:
            return known
        try:
            store, entry = os.lstat("/nix/store"), os.lstat(root)
            immutable = (
                stat.S_ISDIR(store.st_mode)
                and store.st_uid == 0
                and (not store.st_mode & (stat.S_IWGRP | stat.S_IWOTH) or bool(store.st_mode & stat.S_ISVTX))
                and stat.S_ISDIR(entry.st_mode)
                and entry.st_uid == 0
                and not entry.st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
            )
        except OSError:
            immutable = False
        with self._lock:
            self._immutable[root] = immutable
        return immutable

    def immutable(self, path: str) -> bool:
        """Whether nothing at `path` can change: as spelled, it lies inside a
        registered store object. The native header reader trusts the same
        objects the same way when it reuses a receipt (insideImmutableObject):
        a registered object's directory is root-owned and unwritable, and a
        different content is a different path. A spelling with a `..`
        component may leave the object through a symlink, so it is not."""
        known = self._immutable_paths.get(path)
        if known is None:
            root = None if ".." in path.split("/") else self._store_object(path)
            known = root is not None and self._immutable_object(root)
            self._immutable_paths[path] = known
        return known

    def kind(self, path: str) -> str:
        known = self._kinds.get(path)
        if known is not None:
            return known
        try:
            mode = os.stat(path).st_mode
            found = "file" if stat.S_ISREG(mode) else "directory" if stat.S_ISDIR(mode) else "other"
        except FileNotFoundError, NotADirectoryError:
            found = "absent"
        except OSError as error:
            found = f"error-{error.errno}"
        with self._lock:
            self._kinds[path] = found
        return found

    @staticmethod
    def _identity(path: str) -> list[int]:
        status = os.stat(path)
        return [status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns]

    # -- lookup -------------------------------------------------------------

    @staticmethod
    def supports(arguments: Sequence[str]) -> bool:
        """An observed object can be reused only if its lookup can be recorded."""
        return not any(
            arg.startswith(("@", "-include", "-imacros", "-ivfsoverlay", "-fmodule", "-iapinotes", "--embed-dir"))
            or arg in {"-I-", "-index-header-map"}
            for arg in arguments
        )

    def lookup(self, identity: dict[str, object]) -> str:
        return hashlib.sha256(
            PlanJson.encoded(
                {"schema": self.SCHEMA, "target": self._target, "header_names": HeaderNames.VERSION, **identity}
            )
        ).hexdigest()

    def _read_json(self, path: Path) -> object:
        return json.loads(
            PlanJson.read_regular(path),
            object_pairs_hook=PlanJson.unique_object,
            parse_constant=PlanJson.reject_constant,
        )

    def candidate(self, lookup: str) -> DirectCandidate | None:
        """Read one record in the worker pool. Keep only its outstanding checks."""
        try:
            path = self.directory / f"{lookup}.json"
            record = self._read_json(path)
            if not isinstance(record, dict) or record.get("schema") != self.SCHEMA or record.get("lookup") != lookup:
                return None
            key, digest = record["key"], record["object"]
            if not isinstance(key, str) or not SHA256_DIGEST.fullmatch(key) or not SHA256_DIGEST.fullmatch(digest):
                return None
            # The cache entry's manifest must still be the one the record was
            # written beside: a damaged entry is a miss, as it is without one.
            if self._digest(self.directory.parent / f"{key}.json") != record["manifest"]:
                return None
            name = record["set"]
            if not isinstance(name, str) or not SHA256_DIGEST.fullmatch(name):
                return None
            return DirectCandidate(path, key, digest, _Inputs.read(record), name)
        except OSError, ValueError, TypeError, KeyError, RecursionError:
            return None

    def _read_set(self, name: str) -> _Inputs | None:
        record = self._read_json(self.directory / f"set-{name}.json")
        if not isinstance(record, dict) or record.get("schema") != self.SCHEMA or record.get("name") != name:
            return None
        return _Inputs.read(record)

    def validate(
        self,
        candidates: list[DirectCandidate | CacheProbe | None],
        pool: ThreadPoolExecutor,
        jobs: int,
        *,
        touch: bool,
    ) -> list[CacheProbe | None]:
        """Observe inputs only after the final command record has been read.

        Compare mutable content first. Only surviving units need their SDK
        sets. Reuse neither observation across probes or after compilation.
        """
        units = {i: item for i, item in enumerate(candidates) if isinstance(item, DirectCandidate)}
        results = [None if isinstance(item, DirectCandidate) else item for item in candidates]
        if not units:
            return results
        batch = _InputBatch(pool, jobs)
        current = batch.matching(
            {i: unit.inputs for i, unit in units.items()}, lambda path: self._digest(Path(path)), self.kind
        )
        sets = batch.observe((units[i].set_name for i in current), self._read_set)
        valid = batch.matching(
            {name: inputs for name, inputs in sets.items() if inputs is not None}, self._identity, self.kind
        )
        for i in current:
            unit = units[i]
            if unit.set_name in valid:
                results[i] = CacheProbe(key=unit.key, reason="validated", object_digest=unit.object_digest)
        if touch:
            batch.observe((str(units[i].path) for i in current if results[i] is not None), os.utime)
        return results

    def recorded(self, lookup: str) -> bool:
        """Whether any record, current or not, was written for `lookup`."""
        return (self.directory / f"{lookup}.json").exists()

    # -- recording ----------------------------------------------------------

    def unrecordable(self, lookup: str) -> None:
        """Note that `lookup`'s unit read what no record can describe. The
        note names no object, so `find` misses; it only keeps the unit on
        the preprocessing path, which names objects without a record."""
        with contextlib.suppress(OSError):
            self.directory.mkdir(exist_ok=True)
            self._publish(f"{lookup}.json", {"schema": self.SCHEMA, "lookup": lookup, "unrecordable": True})

    def _search(self, runner: Callable, command: list[str], source: Path) -> dict[str, object] | None:
        """The driver's header search list for `command`, with every directory
        it ignored because it did not exist."""
        arguments = compile_inputs(command)
        # The search list depends on the language, which the driver infers
        # from the source's name unless `-x` gives it: /dev/null has none.
        explicit = any(argument.startswith("-x") for argument in arguments)
        language = None if explicit else self._LANGUAGES.get(source.suffix)
        if not explicit and language is None:
            return None
        shape = tuple(
            part
            for argument in arguments
            for part in (
                ((os.devnull,) if language is None else ("-x", language, os.devnull))
                if argument == str(source)
                else (argument,)
            )
        )
        return self._searches.resolve((command[0], *shape), lambda: self._probe_search(runner, command[0], shape))

    def _probe_search(self, runner: Callable, tool: str, shape: tuple[str, ...]) -> dict[str, object] | None:
        found = None
        with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
            probe = [tool, *shape, "-E", "-v", "-o", os.devnull]
            kwargs: dict[str, object] = {
                "capture_output": True,
                "text": True,
                "check": False,
                "shell": False,
            }
            env = self._environment(probe) if self._environment else None
            if env is not None:
                kwargs["env"] = env
            completed = runner(probe, **kwargs)
            if completed.returncode == 0:
                found = self._parse_search(completed.stderr, self._cwd)
        return found

    @staticmethod
    def _absolute(path: str, cwd: Path | None = None) -> str:
        """`path` from the working directory, spelled as given: normalizing
        `..` away would change where a path through a symlink leads."""
        return path if os.path.isabs(path) else os.path.join(cwd or os.getcwd(), path)

    @staticmethod
    def _parse_search(text: str, cwd: Path | None = None) -> dict[str, object] | None:
        quote: list[str] = []
        angle: list[list[object]] = []
        missing: list[str] = []
        section: list | None = None
        ended = False
        for line in text.splitlines():
            if line.startswith("ignoring nonexistent directory "):
                missing.append(
                    DirectRecords._absolute(line.removeprefix("ignoring nonexistent directory ").strip('"'), cwd)
                )
            elif line == '#include "..." search starts here:':
                section = quote
            elif line == "#include <...> search starts here:":
                section = angle
            elif line == "End of search list.":
                section, ended = None, True
            elif section is not None and line.startswith(" "):
                entry = line[1:]
                if entry.endswith(" (headermap)"):
                    return None
                framework = entry.endswith(" (framework directory)")
                entry = DirectRecords._absolute(entry.removesuffix(" (framework directory)"), cwd)
                if section is quote:
                    if framework:
                        return None
                    quote.append(entry)
                else:
                    angle.append([entry, framework])
        if not ended:
            return None
        return {"quote": quote, "angle": angle, "missing": missing}

    def _file_names(self, path: str, digest: str) -> tuple[tuple[tuple[str, str], ...], tuple[str, ...]] | None:
        def scan():
            with contextlib.suppress(OSError):
                data = Path(path).read_bytes()
                if hashlib.sha256(data).hexdigest() == digest:
                    return HeaderNames.read(data)
            return None

        return self._names.resolve((path, digest), scan)

    @staticmethod
    def _places(kind: str, name: str, includer: str, search: dict[str, object]) -> Iterator[tuple[str, str]]:
        """Every place a lookup of `name` from a file in `includer` may visit,
        with the directory it was joined to."""
        if os.path.isabs(name):
            yield name, name
            return
        if kind == "quote":
            yield os.path.join(includer, name), includer
            for directory in search["quote"]:
                yield os.path.join(directory, name), directory
        for directory, framework in search["angle"]:
            if not framework:
                yield os.path.join(directory, name), directory
                continue
            head, separator, rest = name.partition("/")
            if separator:
                for section in ("Headers", "PrivateHeaders"):
                    yield os.path.join(directory, f"{head}.framework", section, rest), directory

    def _mutable_places(
        self, includer: str, names: Sequence[tuple[str, str]], search: dict[str, object], shape: str
    ) -> frozenset[str]:
        """The places outside immutable store objects that `names`, spelled in
        a file in `includer`, may make the preprocessor visit."""
        found: set[str] = set()
        for kind, name in names:
            # Files with different include lists still search for the same
            # name in the same places. Only quoted names use the includer.
            key = (kind, name, includer if kind == "quote" else "", shape)
            known = self._header_places.get(key)
            if known is None:
                places: set[str] = set()
                contained = ".." not in name.split("/") and not os.path.isabs(name)
                for place, base in self._places(kind, name, includer, search):
                    if contained and self.immutable(base):
                        continue
                    for spelling in {place, os.path.normpath(place)}:
                        if contained or not self.immutable(spelling):
                            places.add(spelling)
                known = frozenset(places)
                self._header_places[key] = known
            found.update(known)
        return frozenset(found)

    def _definitions(self, path: str, digest: str, macro: str) -> tuple[tuple[str, str], ...] | None:
        """Resolve a computed include. Only immutable inputs can share the
        answer, including the common case of no definition in this file."""
        key = (path, digest, macro)
        if key in self._fixed_definitions:
            return self._fixed_definitions[key]
        data = Path(path).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            return None
        names: list[tuple[str, str]] = []
        for name in HeaderNames.definitions(data, macro):
            if name is None:
                return None
            names.append(name)
        result = tuple(names)
        if self.immutable(path):
            self._fixed_definitions[key] = result
        return result

    def _file_facts(
        self, path: str, digest: str, search: dict[str, object], shape: str
    ) -> tuple[bool, list[int] | None, frozenset[str], tuple[str, ...]] | None:
        """For one file a unit read: whether it is immutable, its identity if
        so, the mutable places its header names may visit, and the macros its
        computed includes expand. None when its lookups cannot be named."""
        def inspect():
            found = self._file_names(path, digest)
            if found is None:
                return None
            fixed = self.immutable(path)
            return (
                fixed,
                self._identity(path) if fixed else None,
                self._mutable_places(os.path.dirname(path), found[0], search, shape),
                found[1],
            )

        return self._facts.resolve((path, digest, shape), inspect)

    def _fresh(self, directory: str) -> bool:
        """Whether `directory` may have changed since this build began."""
        with self._lock:
            known = self._fresh_directories.get(directory)
        if known is not None:
            return known
        try:
            fresh = self.may_postdate(os.stat(directory).st_mtime_ns, self.started_ns)
        except OSError:
            fresh = True
        with self._lock:
            self._fresh_directories[directory] = fresh
        return fresh

    def recordable_search(self, runner: Callable, command: list[str], source: Path) -> dict[str, object] | None:
        """Return the search list only when a direct record can track its lookups."""
        search = self._search(runner, command, source)
        if search is None or any(
            framework and not self.immutable(directory) for directory, framework in search["angle"]
        ):
            return None
        return search

    def record(
        self,
        runner: Callable,
        command: list[str],
        source: Path,
        lookup: str,
        key: str,
        object_digest: str,
        manifest_digest: str,
        files: list[tuple[str, str]],
    ) -> bool:
        """Keep `lookup` -> (`key`, `object_digest`) for a unit that read
        `files`, beside the cache entry whose manifest has `manifest_digest`."""
        try:
            arguments = compile_inputs(command)
            if not self.supports(arguments):
                return False
            search = self.recordable_search(runner, command, source)
            if search is None:
                return False
            shape = json.dumps(search, sort_keys=True)
            files = [(self._absolute(path, self._cwd), digest) for path, digest in dict(files).items()]
            read = {os.path.normpath(path) for path, _ in files}
            if os.path.normpath(os.path.abspath(source)) not in read:
                return False
            mutable: list[list[str]] = []
            stored: list[list[object]] = []
            shared_places: set[str] = set()
            own_places: set[str] = {place for place in search["missing"] if not self.immutable(place)}
            for path, digest in files:
                facts = self._file_facts(path, digest, search, shape)
                if facts is None:
                    return False
                fixed, identity, file_places, file_macros = facts
                if fixed:
                    stored.append([path, identity])
                else:
                    mutable.append([path, digest])
                (shared_places if fixed else own_places).update(file_places)
                # A computed include's name comes from a definition in any
                # file the unit read, so its places are the unit's own.
                for macro in file_macros:
                    if any(
                        argument == "-D" or argument.startswith((f"-D{macro}", f"-U{macro}")) for argument in arguments
                    ):
                        return False
                    spelled = []
                    for other, other_digest in files:
                        definitions = self._definitions(other, other_digest, macro)
                        if definitions is None:
                            return False
                        spelled.extend(definitions)
                    own_places.update(self._mutable_places(os.path.dirname(path), spelled, search, shape))
            stored.sort()
            name = hashlib.sha256(PlanJson.encoded({"search": search, "files": stored})).hexdigest()
            with self._lock:
                shared = self._set_places.get(name)
            if shared is None:
                shared = sorted([place, self.kind(place)] for place in shared_places)
                with self._lock:
                    self._set_places[name] = shared
            own = sorted([place, self.kind(place)] for place in own_places)
            for place, kind in (*shared, *own):
                # A file at a lookup place that was not read either lost to an
                # earlier place, sits in a dead branch, or appeared after the
                # preprocessor looked: only an old directory rules out the last.
                if kind == "file" and os.path.normpath(place) not in read and self._fresh(os.path.dirname(place)):
                    return False
            self.directory.mkdir(exist_ok=True)
            if not (self.directory / f"set-{name}.json").is_file():
                self._publish(
                    f"set-{name}.json", {"schema": self.SCHEMA, "name": name, "files": stored, "places": shared}
                )
            self._publish(
                f"{lookup}.json",
                {
                    "schema": self.SCHEMA,
                    "lookup": lookup,
                    "key": key,
                    "object": object_digest,
                    "manifest": manifest_digest,
                    "set": name,
                    "files": sorted(mutable),
                    "places": own,
                },
            )
        except OSError, ValueError, TypeError, KeyError, UnicodeError:
            return False
        return True

    def _publish(self, name: str, record: dict[str, object]) -> None:
        with tempfile.NamedTemporaryFile(dir=self.directory, prefix=".direct-", delete=False) as stream:
            candidate = Path(stream.name)
            stream.write(PlanJson.encoded(record))
        try:
            os.replace(candidate, self.directory / name)
        finally:
            candidate.unlink(missing_ok=True)

    def prune(self, cutoff: float) -> None:
        with contextlib.suppress(OSError):
            for entry in os.scandir(self.directory):
                if entry.name.endswith(".json") and entry.stat(follow_symlinks=False).st_mtime < cutoff:
                    Path(entry.path).unlink(missing_ok=True)
