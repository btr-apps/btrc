"""Enforces rails.toml: the limits that keep the engine small, declarative and portable.

Run this file for a table of every rail against today's code, and name rails to list what each
one found:
    nix develop -c python3 -B tests/test_rails.py
    nix develop -c python3 -B tests/test_rails.py words width

A rail with a number under [debt] must match it exactly, so debt is only ever paid down. Every
other rail must be inside its limit.
"""

import ast
import collections
import io
import os
import re
import sys
import tokenize
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "compiler" / "python"))

from btrc import loader  # noqa: E402
from btrc.old.language import Language  # noqa: E402

RAILS = tomllib.loads((ROOT / "rails.toml").read_text())
SIZE, PYTHON, WORDS, TARGET_TEXT = RAILS["size"], RAILS["python"], RAILS["words"], RAILS["target_text"]
QUIET = {tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER}


def hand_written() -> list[Path]:
    """Every file in the repo that a person or an agent wrote: nothing hidden, built or cached."""
    found = []
    for folder, folders, files in os.walk(ROOT):
        folders[:] = [name for name in folders if name not in ("build", "__pycache__") and not name.startswith(".")]
        found += [Path(folder) / name for name in files if not name.startswith(".")]
    return sorted(found)


def python() -> list[Path]:
    """The engine: every Python file outside tests/, so no folder is a way around a limit."""
    return [path for path in hand_written() if path.suffix == ".py" and path.relative_to(ROOT).parts[0] != "tests"]


def declared() -> tuple[set[str], set[str]]:
    """The words the repo's languages declare: what a pattern spells, and the name of each feature
    and type. First those of language/, which the old language half still reads, then those of the
    languages that only the new mechanisms read."""
    language = Language.load(ROOT / "language")
    words, others = set(language.types), set()
    for syntax in language.syntaxes:
        words |= {word for kind, word in syntax.words if kind == "literal"}
        words |= {feature.name for feature in syntax.features}
    for folder in RAILS["languages"]["folders"]:
        language = loader.load(ROOT / folder)
        others |= set(language.types) | language.words | {feature.name for feature in language.features}
    return {word for word in words if word.isidentifier()}, {word for word in others if word.isidentifier()}


def unused() -> list[str]:
    """The annotations and kinds that compiler/meta.btrd declares and that neither it nor a language
    under [languages] uses: words the engine would read for btrc alone."""
    meta, used, files = loader.Meta(), set(), [loader.META]
    for folder in RAILS["languages"]["folders"]:
        files += sorted((ROOT / folder).rglob("*.btrd"))
    for path in files:
        for declaration in loader.read(path, path.name):
            holes = declaration.holes if isinstance(declaration, loader.Feature) else []
            used |= {hole.kind for hole in holes}
            used |= {each.name for owner in [declaration, *holes] for each in owner.annotations}
    return sorted((set(meta.rules) | meta.kinds) - used)


def engine(path: Path, alone: set[str], anywhere: re.Pattern, found: dict[str, list[str]]) -> int:
    """Adds what one engine file breaks to `found`, and returns how many lines of code it holds."""
    source, where = path.read_text(), str(path.relative_to(ROOT))
    tree = ast.parse(source)
    owners = (ast.Module, ast.ClassDef, ast.FunctionDef)
    documented = [node.body[0].value for node in ast.walk(tree)
                  if isinstance(node, owners) and ast.get_docstring(node) is not None]
    statements = collections.Counter()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if not any(node is text for text in documented):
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


def standing() -> dict[str, tuple[int, int, list[str]]]:
    """Each rail's value today, its limit, and what it found, by the name [debt] uses for it."""
    found = collections.defaultdict(list)
    own, others = declared()
    alone = own | set(WORDS["alone"])
    anywhere = re.compile("|".join(rf"(?<!\w){re.escape(word)}(?!\w)" if word.isidentifier() else re.escape(word)
                                   for word in WORDS["anywhere"]))
    sizes = {}
    for path in python():
        name = str(path.relative_to(ROOT))
        frozen = name.startswith(RAILS["old"]["folder"] + "/") or name in RAILS["old"]["beside"]
        sizes[name] = engine(path, alone if frozen else alone | others, anywhere, found)
    target_text = re.compile(r"@(?:%s)\(" % "|".join(TARGET_TEXT["annotations"]))
    for path in hand_written():
        name = str(path.relative_to(ROOT))
        if path.suffix in RAILS["native"]["extensions"]:
            found["native"].append(name)
            continue
        lines = path.read_text().splitlines()
        if len(lines) > SIZE["source"]:
            found["source"].append(f"{name}: {len(lines)} lines")
        if path.suffix in (".btrd", ".btrc") and name not in TARGET_TEXT["files"]:
            found["target_text"] += [f"{name}:{number}: {line.strip()}" for number, line in enumerate(lines, 1)
                                     for _ in target_text.findall(line)]
    found["rules"] = [name for name in RAILS["rules"]["others"] if (ROOT / name).exists()]
    found["vocabulary"] = unused()
    quoted = " ".join(re.findall(r"`([^`\n]+)`", (ROOT / "AGENTS.md").read_text()))
    for name in re.findall(r"[\w./-]+", quoted):
        looks_like_a_path = ("/" in name or "." in name.strip(".")) and not name.startswith(("-", ".", "/"))
        if looks_like_a_path and not (ROOT / name).exists():
            found["paths"].append(f"AGENTS.md names {name}, which doesn't exist")
    old = {name: size for name, size in sizes.items() if name.startswith(RAILS["old"]["folder"] + "/")}
    new = {name: size for name, size in sizes.items() if name not in old}
    rails = {"lines": (sum(new.values()), SIZE["lines"], [f"{name}: {size}" for name, size in new.items()]),
             "old": (sum(old.values()), 0, [f"{name}: {size}" for name, size in old.items()])}
    rails |= {f"file {name}": (size, SIZE["file"], []) for name, size in sizes.items()}
    counted = ("width", "packed", "words", "imports", "reflection", "target_text", "vocabulary", "native", "source",
               "rules", "paths")
    rails |= {name: (len(found[name]), 0, found[name]) for name in counted}
    return rails


def report(named: list[str]) -> str:
    rails, owed = standing(), RAILS["debt"]
    rows = [f"{'rail':<44}{'limit':>7}{'today':>7}"]
    rows += [f"{name:<44}{limit:>7}{now:>7}{'   debt' if name in owed else '   BROKEN' if now > limit else ''}"
             for name, (now, limit, _) in rails.items() if now > limit or not name.startswith("file ")]
    for name in named:
        rows += ["", f"{name}:", *(f"  {entry}" for entry in rails[name][2])]
    return "\n".join(rows)


class Rails(unittest.TestCase):
    def test_every_rail_holds(self):
        owed = dict(RAILS["debt"])
        for name, (now, limit, _) in standing().items():
            with self.subTest(rail=name):
                debt = owed.pop(name, None)
                if debt is None:
                    self.assertLessEqual(now, limit, f"{name} is past its limit: python3 -B tests/test_rails.py {name}")
                elif now <= limit:
                    self.fail(f"{name} is inside its limit now: delete its line from [debt] in rails.toml")
                elif now < debt:
                    self.fail(f"{name} fell from {debt} to {now}: lower its [debt] line in rails.toml to {now}")
                else:
                    self.assertEqual(now, debt, f"{name} grew past its debt; debt only goes down")
        self.assertFalse(owed, "[debt] in rails.toml names rails that don't exist")


if __name__ == "__main__":
    print(report(sys.argv[1:]))
