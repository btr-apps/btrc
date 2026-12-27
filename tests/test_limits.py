"""Checks limits.toml: the limits that keep the compiler small, declarative and portable.

Run this file for a table of every limit against today's code, and name checks to list what each
one found:
    nix develop -c python3 -B tests/test_limits.py
    nix develop -c python3 -B tests/test_limits.py words width
"""

import ast
import collections
import io
import json
import os
import re
import sys
import tokenize
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import bind_gen, conventions, jobs, loader, manifest, reader  # noqa: E402
from btrc.meta import META, Meta  # noqa: E402

LIMITS = tomllib.loads((ROOT / "limits.toml").read_text())
SIZE, PYTHON, WORDS, TARGET_TEXT = LIMITS["size"], LIMITS["python"], LIMITS["words"], LIMITS["target_text"]
LANGUAGE, CORPUS, STDLIB = ROOT / "spec", ROOT / "tests" / "corpus", ROOT / "stdlib"
QUIET = {tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER}
ASSETS = {".png", ".jpg", ".ttf", ".otf", ".icc", ".exif", ".raw", ".gguf", ".safetensors", ".z"}


def hand_written() -> list[Path]:
    """Every file in the repo that a person or an agent wrote: nothing hidden, built or cached, and no package that
    `btrc-build bind` wrote from the declarations of a foreign library."""
    found = []
    for folder, folders, files in os.walk(ROOT):
        folders[:] = [name for name in folders if name not in ("build", "__pycache__") and not name.startswith(".")]
        manifest = Path(folder, "btrc.toml")
        if "btrc.toml" in files and manifest.read_text().startswith("# `btrc-build bind` wrote this file"):
            continue
        found += [Path(folder) / name for name in files if not name.startswith(".") and name != "build"]  # a link to one that has gone
    return sorted(found)


def manifests() -> dict[Path, dict]:
    """The btrc.toml of each package of the library, and of each package of tests."""
    return {path: tomllib.loads(path.read_text()) for folder in (STDLIB, ROOT / "tests" / "packages")
            for path in sorted(folder.rglob("btrc.toml")) if "build" not in path.relative_to(ROOT).parts}


def python() -> list[Path]:
    """The compiler's Python: every Python file outside tests/, so no folder is a way around a limit."""
    return [path for path in hand_written() if path.suffix == ".py" and path.relative_to(ROOT).parts[0] != "tests"]


def declared() -> tuple[set[str], set[str]]:
    """The words that the language's files declare: keywords, features, types, generic types,
    aliases, and targets. Multi-char target names are also checked inside strings."""
    language, meta = loader.load(LANGUAGE), Meta()
    words = (set(language.types) | set(language.generic) | set(language.aliases) | set(language.prelude)
             | {name for name in language.targets if len(name) > 1}
             | language.keywords | {feature.name for feature in language.features})
    alone = {word for word in words if word.isidentifier()} - set(meta.rules) - meta.kinds
    targets = {name for name in language.targets if len(name) > 1 and name.isidentifier()} - set(meta.rules) - meta.kinds
    return alone, targets


def unused() -> list[str]:
    """The annotations and kinds that spec/schema.btrd declares and that neither it, the language
    nor a package of stdlib/ or tests/corpus uses."""
    meta, used = Meta(), set()
    std_btrd = [p for p in STDLIB.rglob("*.btrd") if "build" not in p.relative_to(ROOT).parts] if STDLIB.exists() else []
    corp_btrd = [p for p in CORPUS.rglob("*.btrd") if "build" not in p.relative_to(ROOT).parts]
    for path in sorted({META, *LANGUAGE.rglob("*.btrd"), *std_btrd, *corp_btrd}):
        for declaration in reader.read(path, path.name):
            parameters = declaration.parameters if isinstance(declaration, reader.Feature) else []
            used |= {parameter.kind for parameter in parameters}
            used |= {each.name for owner in [declaration, *parameters] for each in owner.annotations}
    return sorted((set(meta.rules) | meta.kinds) - used)


def supplied() -> tuple[list[str], list[str]]:
    """The functions that a package of stdlib/ or tests/corpus declares with @native, and each
    template of a target's file that is for a function none of them declares."""
    language, stdlib, declared = loader.load(LANGUAGE), manifest.stdlib_packages(), []
    std_btrc = [p for p in STDLIB.rglob("*.btrc") if "build" not in p.relative_to(ROOT).parts] if STDLIB.exists() else []
    corp_btrc = [p for p in CORPUS.rglob("*.btrc") if "build" not in p.relative_to(ROOT).parts]
    for path in sorted([*std_btrc, *corp_btrc]):
        if "@native" not in (text := path.read_text()):
            continue
        root = next(folder for folder in path.parents if (folder / "btrc.toml").exists())
        package = manifest.package((root / "btrc.toml").read_text(), "btrc.toml", stdlib)["name"]
        module = ".".join([package, *path.relative_to(root).with_suffix("").parts])
        parsed = json.loads(jobs.parse({"source": text, "language": str(LANGUAGE), "identity": ""}))
        declared += [f"{module}.{each['label']}" for each in parsed.get("declarations", [])
                     if "names" in each["declares"]]
    extra = [f"{target} has code for {name}, which no package of stdlib/ or tests/corpus declares"
             for target, file in language.targets.items() for name in file.templates["native"] if name not in declared]
    return declared, extra


def check_python(path: Path, alone: set[str], anywhere: re.Pattern, read: set[str], found: dict[str, list[str]]) -> int:
    """Adds what one Python file is over to `found`, and returns how many lines of code it has."""
    source, where = path.read_text(), str(path.relative_to(ROOT))
    tree = ast.parse(source)
    owners = (ast.Module, ast.ClassDef, ast.FunctionDef)
    documented = [node.body[0].value for node in ast.walk(tree)
                  if isinstance(node, owners) and ast.get_docstring(node) is not None]
    statements = collections.Counter()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if not any(node is text for text in documented) and node.value not in read:
                words = [node.value] if node.value in alone else anywhere.findall(node.value)
                found["words"] += [f"{where}:{node.lineno}: {word} in {node.value!r}" for word in words]
        elif isinstance(node, ast.Import) or (isinstance(node, ast.ImportFrom) and not node.level):
            modules = [node.module] if isinstance(node, ast.ImportFrom) else [alias.name for alias in node.names]
            found["imports"] += [f"{where}:{node.lineno}: {module}" for module in modules
                                 if module.split(".")[0] not in PYTHON["imports"]]
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in PYTHON["reflection"]:
            found["reflection"].append(f"{where}:{node.lineno}: {node.func.id}")
        if isinstance(node, ast.stmt):
            statements[node.lineno] += 1
    found["packed"] += [f"{where}:{line}" for line, count in sorted(statements.items()) if count > 1]
    found["width"] += [f"{where}:{number}: {len(line)} characters"
                       for number, line in enumerate(source.splitlines(), 1) if len(line) > SIZE["width"]]
    lines = set()
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type not in QUIET:
            lines.update(range(token.start[0], token.end[0] + 1))
    for text in documented:
        lines.difference_update(range(text.lineno, text.end_lineno + 1))
    return len(lines)


def measured() -> dict[str, tuple[int, int, list[str]]]:
    """Each check by name: its value today, its limit, and what it found."""
    found = collections.defaultdict(list)
    meta = Meta()
    decl_alone, decl_targets = declared()
    alone, read = decl_alone | set(WORDS["alone"]), set(meta.rules) | meta.kinds
    parts = [rf"(?<!\w){re.escape(w)}(?!\w)" if w.isidentifier() else re.escape(w) for w in WORDS["anywhere"]]
    parts += [re.escape(t) for t in sorted(decl_targets)]
    anywhere = re.compile("|".join(parts))
    sizes = {str(path.relative_to(ROOT)): check_python(path, alone, anywhere, read, found) for path in python()}
    target_text = re.compile(r"@(?:%s)\(" % "|".join(TARGET_TEXT["annotations"]))
    for path in hand_written():
        name = str(path.relative_to(ROOT))
        if path.suffix in LIMITS["native"]["extensions"]:
            found["native"].append(name)
            continue
        if path.suffix in ASSETS:
            continue
        lines = path.read_text(errors="replace").splitlines()
        if len(lines) > SIZE["source"]:
            found["source"].append(f"{name}: {len(lines)} lines")
        if path.suffix in (".btrd", ".btrc") and name not in TARGET_TEXT["files"]:
            found["target_text"] += [f"{name}:{number}: {line.strip()}" for number, line in enumerate(lines, 1)
                                     for _ in target_text.findall(line)]
    found["rules"] = [name for name in LIMITS["rules"]["others"] if (ROOT / name).exists()]
    natives, extra = supplied()
    found["unused"] = unused() + extra
    quoted = " ".join(re.findall(r"`([^`\n]+)`", (ROOT / "AGENTS.md").read_text()))
    for name in re.findall(r"[\w./-]+", quoted):
        looks_like_a_path = ("/" in name or "." in name.strip(".")) and not name.startswith(("-", ".", "/"))
        if looks_like_a_path and not (ROOT / name).exists():
            found["paths"].append(f"AGENTS.md names {name}, which doesn't exist")
    checks = {"lines": (sum(sizes.values()), SIZE["lines"], [f"{name}: {size}" for name, size in sizes.items()])}
    checks |= {f"file {name}": (size, SIZE["file"], []) for name, size in sizes.items()}
    checks["supplied"] = (len(natives), LIMITS["native"]["supplied"], natives)
    counted = ("width", "packed", "words", "imports", "reflection", "target_text", "unused", "native", "source",
               "rules", "paths")
    checks |= {name: (len(found[name]), 0, found[name]) for name in counted}
    return checks


def report(checks: dict, named: list[str]) -> str:
    rows = [f"{'check':<44}{'limit':>7}{'today':>7}"]
    rows += [f"{name:<44}{limit:>7}{now:>7}{'   OVER' if now > limit else ''}"
             for name, (now, limit, _) in checks.items() if now > limit or not name.startswith("file ")]
    for name in named:
        rows += ["", f"{name}:", *(f"  {entry}" for entry in checks[name][2])]
    return "\n".join(rows)


class Limits(unittest.TestCase):
    maxDiff = None  # each module that is wrong is named
    def test_everything_is_inside_its_limit(self):
        for name, (now, limit, _) in measured().items():
            with self.subTest(check=name):
                self.assertLessEqual(now, limit, f"{name} is over its limit: python3 -B tests/test_limits.py {name}")

    def test_processes_end_by_their_numbers(self):
        """A pattern that is empty, or wrong once, ends every process of this user: all that others run here, and the simulators."""
        files = [path for path in hand_written() if path.relative_to(ROOT).parts[0] in ("stdlib", "tests", "tools")]
        named = [str(path.relative_to(ROOT)) for path in files if re.search(rb"\b(p|kill)(kill|all)\b", path.read_bytes())]
        self.assertEqual(named, [], "these end processes by a pattern in place of the number that the start gave")

    def test_each_manifest_is_right_on_every_system(self):
        """The engine's own checks of a btrc.toml, for each system: a key in the wrong table, or a module whose file isn't there."""
        language, wrong = loader.load(LANGUAGE), []
        surface = conventions.load_surface(language)
        systems = surface.part("host", "targets").split(",")
        for path, package in manifests().items():
            text = path.read_text()
            if path.parent.name == "ManifestErrors" and re.search(r"#\s*\d+:\s*error E\d+", text):
                continue  # ManifestErrors/btrc.toml intentionally tests invalid manifest tables and keys
            files = [str(file) for file in path.parent.rglob("*.btrc")]
            wrong += [f"{path}:{line}: {why}" for line, why in manifest.errors(text, package, language, LANGUAGE)]
            wrong += [f"{path}: {system}: {why}" for system in systems
                      for why in bind_gen.platform_files(str(path.parent), package, system, files)[2]]
        self.assertEqual(wrong, [])

    def test_each_module_is_only_on_systems_that_have_what_it_imports(self):
        """A module of the UI, or of tests, that imports what one system has, such as a class of WinUI, is in the manifest's list for it.
        A run of tests on a phone or in a browser leaves out what doesn't compile there and names it, so tests count for computers."""
        systems, listed, files = {}, {}, {}
        everywhere = {*conventions.load_surface(loader.load(LANGUAGE)).part("host", "targets").split(",")}
        for path, package in manifests().items():
            for entry in package.get("native", {}).get("bindings", []) + package.get("platform", {}).get("modules", []):
                for file in entry.get("modules", [entry["file"]] if "file" in entry else []):
                    listed.setdefault(path.parent / file, set()).update(entry.get("os", everywhere))
                if "module" in entry:
                    systems.setdefault(entry["module"], set()).update(entry.get("os", everywhere))
            for file in path.parent.rglob("*.btrc"):
                # What a build or a check has left there isn't part of the library.
                if "build" not in file.relative_to(path.parent).parts and next(folder for folder in file.parents if (folder / "btrc.toml").exists()) == path.parent:
                    files[file] = ".".join((package["package"]["name"], *file.relative_to(path.parent).with_suffix("").parts))
        imports = {file: [f"{path}.{name.strip()}".rstrip(".") for path, names in
                          re.findall(r"^import ([\w.]+?)(?:\.\{([^}]*)\})?;", file.read_text(), re.MULTILINE) for name in names.split(",")]
                   for file in files}
        own = {file for file in files if STDLIB not in file.parents
               or next(folder for folder in file.parents if (folder / "btrc.toml").exists()) == STDLIB / "UI"}
        placed = set(systems)  # the manifest gives such a module a file for each system, and one of them may have the module's name
        systems = {name: listed.get(file, everywhere) for file, name in files.items()} | systems
        for _ in range(5):  # a module below, such as the classes of WinUI, needs no list: it is where all that it imports is
            systems |= {files[file]: systems[files[file]].intersection(*(systems.get(name, everywhere) for name in imports[file]))
                        for file in files.keys() - own if files[file] not in placed}
        missing = {f"{file.relative_to(ROOT)} imports {name}": sorted(
            (listed.get(file, everywhere) - systems.get(name, everywhere)) & (everywhere if STDLIB in file.parents else {"macos", "linux", "windows"}))
            for file in sorted(own) for name in imports[file]}
        self.assertEqual({each: names for each, names in missing.items() if names}, {}, "the btrc.toml beside these modules has them for too many systems")


if __name__ == "__main__":
    today = measured()
    print(report(today, sys.argv[1:]))
    sys.exit(any(now > limit for now, limit, _ in today.values()))
