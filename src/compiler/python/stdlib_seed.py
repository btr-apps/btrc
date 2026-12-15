"""Populate the installed compiler's read-only stdlib seed from its private build cache."""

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

# The prelude already supplies CallSite and the common collection templates.
# Import only the remaining closed groups. Extra roots can change which
# methods are reachable in a dependency and invalidate an analysis key.
PORTABLE_EXPORTS = (
    "Core.Bytes.BitPattern",
    "Core.Collections.FixedArray",
    "Core.Math.Float",
    "Core.Memory.CycleCollector",
    "Core.Memory.RuntimeCounters",
    "GPU.GPUFrameReader",
    "Net.HTTP.HTTPStatus",
    "Net.TLS.TLSStream",
    "System.CloudFiles.CloudFileEvent",
    "UI.Fonts.GUIInt",
    "UI.Native.GPUViewOverlay",
    "UI.Native.IClipboard",
    "UI.Native.IImageHandle",
    "UI.Native.Tray.ITray",
)


# These owners also have reusable C and headers. Their analysis depends
# on the caller's live Bytes and Strings methods, so do not offer a body
# receipt that would send the frontend through a speculative retry.
UNIT_ONLY_EXPORTS = ("Crypto.Hash.Fnv1a32", "UI.Canvas.Semantics", "UI.Canvas.Text")


# These public entry points reach native bindings. The SDK can still
# publish complete syntax for the ordinary modules in their import graphs.
INTERFACE_ROOTS = ("Media.DSP", "UI.Native", "UI.Native.IMaterialView", "UI.Native.IRecycledRows")


class StdlibSeed:
    """Build the portable stdlib cache for both runtimes and publish it once."""

    @staticmethod
    def seed_source(home: Path) -> tuple[str, dict[str, str]]:
        """Keep the implicit prelude's C directives unchanged for ordinary clients."""
        root = (home / "stdlib").resolve(strict=True)
        core = tomllib.loads((root / "Core/btrc.toml").read_text())["package"]
        prelude = tuple(f"Core.{name}" for name in core["prelude"])
        imports = []
        owners = {}
        for name in (*prelude, *PORTABLE_EXPORTS, *UNIT_ONLY_EXPORTS):
            module = root.joinpath(*name.split(".")).with_suffix(".btrc")
            if not module.is_relative_to(root) or module.resolve(strict=True) != module:
                raise ValueError(f"noncanonical seed owner {name}")
            if name not in prelude:
                if any(line.lstrip().startswith("#") for line in module.read_text().splitlines()):
                    raise ValueError(f"platform directives in seed owner {name}")
                imports.append(f"import Library.{name};\n")
            owners[str(module)] = name
        return "".join(imports) + "int main() { return 0; }\n", owners

    @staticmethod
    def seed_entries(
        cache: Path, owners: dict[str, str], *, interfaces_only: bool = False
    ) -> dict[str, ModuleUnitArtifacts]:
        """Keep only the requested owners and their verified header, interface and summary blobs."""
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
            if interfaces_only and kind not in (PrebuiltStdlib.INTERFACE_KIND, ModularGroupRecord.BTRI_KIND):
                raise ValueError(f"unexpected stdlib interface payload {key}")
            if kind == PrebuiltStdlib.KIND:
                text = entry.text[128:]
                if entry.text[:64] != hashlib.sha256(text.encode()).hexdigest():
                    raise ValueError("invalid stdlib input receipt")
                reader = ModularTextReader(text)
                analysis_key = reader.read_str()
                shards = int(reader.read_str())
                reader.read_strings()  # mentioned names
                group = ModularGroupRecord.read_from(reader)
                if (
                    not 1 <= shards <= ModuleUnitCompiler.MAX_GROUP_SHARDS
                    or group is None
                    or not reader.at_end()
                    or not analysis_key
                    or group.group not in owners
                    or group.native_digest
                    or group.has_main_entry
                    or group.has_pruned_bodies
                    or group.needs_foreign_bodies
                    or group.warnings
                    or group.weak_targets
                ):
                    raise ValueError("invalid stdlib group receipt")
                required_units.add(group.group)
                required_units.update(f"{group.group}#shard:{i}" for i in range(1, shards))
                if owners[group.group] not in UNIT_ONLY_EXPORTS:
                    needed.add((group.BTRI_KIND, group.btri_digest))
                    needed.add((group.BTRS_KIND, group.btrs_digest))
                    entries[key] = entry
            elif kind == PrebuiltStdlib.INTERFACE_KIND:
                if len(entry.text) != 128:
                    raise ValueError("invalid stdlib interface receipt")
                needed.add((ModularGroupRecord.BTRI_KIND, entry.text[:64]))
                entries[key] = entry
            elif kind in (
                ModularGroupRecord.BTRI_KIND,
                ModularGroupRecord.BTRS_KIND,
                ModularHeaderIndex.HEADER_BLOB_KIND,
            ):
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
                raise ValueError(f"nonportable stdlib unit {name}")
            entries[key] = entry
            needed.update((ModularHeaderIndex.HEADER_BLOB_KIND, digest) for _, digest, _, _ in record.headers)
        for ref in needed:
            entries.update(blobs[ref])
        return entries

    @classmethod
    def compile_seed(
        cls,
        out: Path,
        source: Path,
        destination: Path,
        owners: dict[str, str],
        flags: tuple[str, ...],
        *,
        interfaces_only: bool = False,
    ) -> None:
        home = out / "share/btrc"
        # The compiler opens private caches without following symlink ancestors.
        # Resolve TMPDIR before creating the workspace so its leaf stays private.
        temp_root = Path(tempfile.gettempdir()).resolve(strict=True)
        with tempfile.TemporaryDirectory(dir=temp_root) as temporary:
            work = Path(temporary)
            cache = work / "cache"
            if interfaces_only:
                arguments = ["--seed-stdlib-interfaces", source]
            else:
                arguments = [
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
                ]
            subprocess.run(
                [out / "bin/btrcc", *arguments],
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
            entries = cls.seed_entries(cache, owners, interfaces_only=interfaces_only)
            if interfaces_only and not entries:
                raise ValueError("empty stdlib interface seed")
            for key, entry in entries.items():
                directory = destination / key
                if directory.exists():  # Both runtimes share content-addressed blobs.
                    if interfaces_only and (directory / "unit.c").read_bytes() != entry.text.encode():
                        raise ValueError(f"conflicting stdlib interface payload {key}")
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

    @classmethod
    def install(cls, out: Path) -> None:
        out = out.resolve(strict=True)
        home = out / "share/btrc"
        # A fixed root keeps the synthetic program's identity stable. Publish only
        # after both runtimes have finished with independent cold caches.
        source = out / "StdlibSeed.btrc"
        program, owners = cls.seed_source(home)
        with source.open("x") as stream:
            stream.write(program)
        try:
            with tempfile.TemporaryDirectory(dir=out) as stage:
                destination = Path(stage) / "modules-v1"
                destination.mkdir()
                # Realtime analysis changes the shard key and can change
                # bounded-loop lowering. Build both keys with the compiler.
                for roots in ("", "@realtime int seedTick() { return 0; }\n"):
                    if roots:
                        source.write_text(program + roots)
                    for flags in ((), ("--batch-runtime",)):
                        cls.compile_seed(out, source, destination, owners, flags)
                # Effect checks may need a portable owner's real bodies. Give
                # those clients full syntax alongside the checked unit.
                source.write_text("".join(f"import Library.{name};\n" for name in INTERFACE_ROOTS) + program)
                cls.compile_seed(out, source, destination, {}, (), interfaces_only=True)
                seed = home / "prebuilt"
                seed.mkdir()
                destination.rename(seed / "modules-v1").chmod(0o555)
                seed.chmod(0o555)
        finally:
            source.unlink()


# Preserve the module's packaging API.
seed_source = StdlibSeed.seed_source
seed_entries = StdlibSeed.seed_entries
compile_seed = StdlibSeed.compile_seed
install = StdlibSeed.install


if __name__ == "__main__":
    install(Path(sys.argv[1]))
