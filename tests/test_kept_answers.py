"""What the compiler works out once and keeps: each answer is the one that it would give again.

A check keeps what a node changes and ends, the target's template for it, and which types threads share. Whatever
rewrites a node has to clear that, or a rule could let a wrong program through. So here every answer is worked out each
time it is asked for, and compared with the first one.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_kept_answers
"""

import shutil
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

from manifests import CORE
from shared_tools import own_store

from btrc import groups, symbol_table, templates, type_text
from btrc.build import build


def same(what: str, first, now):
    if first != now:
        raise AssertionError(f"KEPT {what}: {first} at first, and {now} now")
    return now


class Facts(dict):
    """In place of a dict of facts: has none, so each is worked out again, and compares it with the first."""
    clears = True

    def __contains__(self, key) -> bool:
        return False

    def __setitem__(self, key, value) -> None:
        super().__setitem__(key, same(key[0].__name__, self.get(key, value), value))

    def clear(self) -> None:
        if self.clears:
            super().clear()


def compared() -> ExitStack:
    """While this is open, the compiler works out each answer again."""
    spell, emit = type_text.Spelling.spell, templates.Target.emit

    def emit_again(self, core, types):
        first, core.emit = core.emit, None
        now = emit(self, core, types)
        return now if first is None else same(f"template of {core.feature.name}", first, now)

    def kept(function):
        known = {}
        return lambda type: same(f"shares {type}", known.setdefault(type, now := function(type)), now)

    stack = ExitStack()
    for place, name, value in (
            (symbol_table.Types, "facts", property(
                lambda types: vars(types)["facts"],
                lambda types, given: vars(types).update(facts=None if given is None else Facts(given)))),
            (templates.Target, "emit", emit_again), (groups, "cache", kept),
            (type_text.Spelling, "spell", lambda self, type, full=False: same(
                f"spelling of {type}", spell(self, type, full), self.spelled_out(type, full)))):
        stack.enter_context(mock.patch.object(place, name, value, create=True))
    return stack


class KeptAnswers(unittest.TestCase):
    def setUp(self) -> None:
        own_store(self)  # what a store has is checked by nobody here
        folder = tempfile.TemporaryDirectory(prefix="btrc-kept-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def built(self, *packages: Path) -> list[str]:
        for package in packages:
            shutil.copytree(package, self.folder / package.name, ignore=shutil.ignore_patterns("build"))
        return build(self.folder / packages[0].name, self.folder / "store", jobs=1).diagnostics

    def test_each_answer_about_the_standard_library_stays_the_same(self) -> None:
        with compared():
            self.assertEqual(self.built(CORE), [])

    def test_an_answer_that_no_one_clears_is_noticed(self) -> None:
        corpus = CORE.parents[1] / "tests" / "corpus"
        with compared(), mock.patch.object(Facts, "clears", False):
            self.assertIn("KEPT ", "".join(self.built(corpus / "Gallery", corpus / "Shapes", CORE)))


if __name__ == "__main__":
    unittest.main()
