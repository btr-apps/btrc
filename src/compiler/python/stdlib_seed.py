"""Populate the installed compiler's read-only Core seed from its private build cache."""

import base64
import hashlib
import os
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from .application.modular import ModularGroupRecord, ModularTextReader, PrebuiltStdlib
from .application.modules import ModularHeaderIndex, ModuleUnitCompiler, ModuleUnitRecord
from .artifacts.cache import AtomicFileStore, CompilerCache, ModuleUnitArtifacts, ModuleUnitStore


def core_source(home: Path) -> str:
    """Keep the implicit prelude's C directives unchanged for ordinary clients."""
    manifest = home / "stdlib/Core/btrc.toml"
    package = tomllib.loads(manifest.read_text())["package"]
    imports = []
    for name in package["exports"]:
        if name in package["prelude"]:
            continue
        module = manifest.parent.joinpath(*name.split(".")).with_suffix(".btrc")
        # A single extra system include currently changes every group's C.
        # Leave optional platform-conditioned sources to the actual consumer.
        if not any(line.lstrip().startswith("#") for line in module.read_text().splitlines()):
            imports.append(f"import Library.Core.{name};\n")
    return "".join(imports) + "int main() { return 0; }\n"


def seed_entries(cache: Path, core: Path) -> dict[str, ModuleUnitArtifacts]:
    """Keep closed Core owners and their referenced headers, interfaces and summaries."""
    store = ModuleUnitStore(AtomicFileStore(), CompilerCache.MAX_ENTRY_BYTES)
    entries = {}
    required_units = set()
    needed = set()
    blobs = {}
    units = {}
    for directory in (cache / "modules-v1").iterdir():
        key = directory.name
        entry = store.load_artifacts(cache, key)
        if entry is None:
            raise ValueError(f"invalid module payload {key}")
        kind = entry.record
        if kind == PrebuiltStdlib.KIND:
            reader = ModularTextReader(entry.text[128:])  # skip the input receipt
            reader.read_str()  # analysis key
            shards = int(reader.read_str())
            reader.read_strings()  # mentioned names
            group = ModularGroupRecord.read_from(reader)
            if (
                not 1 <= shards <= ModuleUnitCompiler.MAX_GROUP_SHARDS
                or group is None
                or not reader.at_end()
                or group.has_main_entry
                or not Path(group.group).resolve(strict=True).is_relative_to(core)
            ):
                raise ValueError("invalid Core group receipt")
            required_units.add(group.group)
            required_units.update(f"{group.group}#shard:{i}" for i in range(1, shards))
            needed.add((group.BTRI_KIND, group.btri_digest))
            needed.add((group.BTRS_KIND, group.btrs_digest))
            entries[key] = entry
        elif kind == PrebuiltStdlib.INTERFACE_KIND:
            needed.add((ModularGroupRecord.BTRI_KIND, entry.text[:64]))
            entries[key] = entry
        elif kind in (ModularGroupRecord.BTRI_KIND, ModularGroupRecord.BTRS_KIND, ModularHeaderIndex.HEADER_BLOB_KIND):
            data = (
                entry.text.encode()
                if kind == ModularHeaderIndex.HEADER_BLOB_KIND
                else base64.b64decode(entry.text, validate=True)
            )
            blobs.setdefault((kind, hashlib.sha256(data).hexdigest()), {})[key] = entry
        elif kind.startswith("btrc-module-unit-record\t"):
            name = kind.split("\n", 2)[1].removeprefix("group\t")
            units[name] = (key, entry)
    for name in required_units:
        key, entry = units[name]
        record = ModuleUnitRecord.from_text(entry.record, entry.text, name)
        if record is None or record.defines_entry or record.uses_program_header:
            raise ValueError(f"nonportable Core unit {name}")
        entries[key] = entry
        needed.update((ModularHeaderIndex.HEADER_BLOB_KIND, digest) for _, digest, _, _ in record.headers)
    for ref in needed:
        entries.update(blobs[ref])
    return entries


def compile_core(out: Path, source: Path, destination: Path, flags: tuple[str, ...]) -> None:
    home = out / "share/btrc"
    with tempfile.TemporaryDirectory() as temporary:
        work = Path(temporary)
        cache = work / "cache"
        subprocess.run(
            [
                out / "bin/btrcc",
                "--strict-imports",
                *flags,
                "--module-units",
                "--jobs",
                "1",
                "--emit-units",
                work / "program",
                "--emit-link-plan",
                work / "plan.json",
                source,
                "-o",
                work / "program.c",
            ],
            cwd=home,
            env={
                "PATH": os.environ["PATH"],
                "TMPDIR": temporary,
                "HOME": temporary,
                "BTRC_HOME": str(home),
                "BTRC_CACHE_DIR": str(cache),
                "BTRC_STATE_DIR": str(work / "state"),
            },
            check=True,
        )
        for key, entry in seed_entries(cache, home / "stdlib/Core").items():
            directory = destination / key
            if directory.exists():  # Both runtimes share content-addressed blobs.
                continue
            directory.mkdir()
            names = ["record.txt", "unit.c"]
            if entry.interface_header:
                names.extend(["interface.header", "link-plan.json"])
            for name in names:
                target = directory / name
                data = (cache / "modules-v1" / key / name).read_bytes()
                if os.fsencode(source) in data or os.fsencode(work) in data:
                    raise ValueError(f"build-time path leaked into {key}/{name}")
                target.write_bytes(data)
                target.chmod(0o444)
            directory.chmod(0o555)


def install(out: Path) -> None:
    out = out.resolve(strict=True)
    home = out / "share/btrc"
    # A fixed root keeps the synthetic program's identity stable. Publish only
    # after both runtimes have finished with independent cold caches.
    source = out / "Core.btrc"
    program = core_source(home)
    with source.open("x") as stream:
        stream.write(program)
    try:
        with tempfile.TemporaryDirectory(dir=out) as stage:
            destination = Path(stage) / "modules-v1"
            destination.mkdir()
            compile_core(out, source, destination, ())
            compile_core(out, source, destination, ("--batch-runtime",))
            seed = home / "prebuilt"
            seed.mkdir()
            destination.rename(seed / "modules-v1").chmod(0o555)
            seed.chmod(0o555)
    finally:
        source.unlink()


if __name__ == "__main__":
    install(Path(sys.argv[1]))
