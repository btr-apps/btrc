"""What each name means.

A unit sees the variables its own code declares, in scopes that open and close where the features
say, and the functions its module can see, which the build hands it by name. Every word has a
color: 0 if the program wrote it, and a new one for each use of a shorthand, which the words of
that shorthand's body get. A name is found only by a word of its own color, so a variable a
shorthand makes up and a variable of the program never meet, whatever they are called.

Two walks over a unit's tree need no check and no other unit, so the parse job does them: what the
unit shows the others, and which names it may need from them.
"""

from __future__ import annotations

from .loader import Feature, Language
from .parser import LEAF, MANY, NODE


class Frame:
    """Where words come from: the program, or one use of a shorthand. `passed` is what the program
    put in each of that shorthand's holes, and `word` where it used the shorthand."""
    __slots__ = ("color", "feature", "passed", "word")

    def __init__(self, color: int, feature: Feature | None, passed: list, word: Word | None):
        self.color, self.feature, self.passed, self.word = color, feature, passed, word


class Word:
    """A name or a number as written: its text, its token in the unit, and the frame it is from."""
    __slots__ = ("text", "token", "frame")

    def __init__(self, text: str, token: int, frame: Frame):
        self.text, self.token, self.frame = text, token, frame


class CheckError(Exception):
    """Something wrong in a unit, at one of its words."""

    def __init__(self, word: Word, code: str, message: str):
        super().__init__(message)
        self.word, self.code = word, code


class Local:
    """A variable. `spelled` is its name in the target, once the code generator gives it one."""
    __slots__ = ("text", "type", "spelled")

    def __init__(self, text: str, type: str):
        self.text, self.type, self.spelled = text, type, ""


class SymbolTable:
    def __init__(self, functions: dict[str, list[dict]], own: dict | None):
        self.functions = functions  # each name the unit may call: the functions it can mean
        self.own = own  # the function the unit declares, if it declares one
        self.scopes: list[dict[tuple[str, int], Local]] = [{}]

    def open(self) -> None:
        self.scopes.append({})

    def close(self) -> None:
        self.scopes.pop()

    def declare(self, word: Word, type: str) -> Local:
        """A new variable in the innermost scope, which can't have one of that name already."""
        named = word.text, word.frame.color
        if named in self.scopes[-1]:
            raise CheckError(word, "E0111", f"'{word.text}' is already declared in this scope")
        self.scopes[-1][named] = Local(word.text, type)
        return self.scopes[-1][named]

    def variable(self, word: Word) -> Local:
        for scope in reversed(self.scopes):
            if (word.text, word.frame.color) in scope:
                return scope[word.text, word.frame.color]
        raise CheckError(word, "E0101", f"unknown name '{word.text}'")


def filled(language: Language, node: list) -> list[tuple]:
    """A node's holes with what fills each. Overloads differ only in the types their holes take, so
    the first one of the node's pattern says what each hole is."""
    feature = language.grammar.patterns[node[1]][0]
    return [(feature.holes[index], piece) for index, piece in zip(feature.order, node[4])]


def interface(language: Language, node: list, shown: dict) -> dict:
    """What a unit shows the others: the function it declares, the types of its parameters and of
    its result as written, and where it is named. Nothing in a @body is read."""
    holes = filled(language, node)
    written = {hole.of: piece[2] for hole, piece in holes if hole.kind == "Type" and piece[0] == LEAF}
    for hole, piece in holes:
        if hole.has("body"):
            continue
        if hole.has("declares") and hole.kind == "Function":
            shown.update(name=piece[2], token=piece[1], result=written.get(hole.of, hole.of))
        elif hole.has("declares"):
            shown["takes"].append(written.get(hole.of, hole.of))
        for each in piece[1] if piece[0] == MANY else [piece]:
            if each[0] == NODE:
                interface(language, each, shown)
    return shown


def mentions(language: Language, node: list, functions: set[str], modules: list[list]) -> None:
    """The functions a unit names without declaring them, and the modules it names with their tokens."""
    for hole, piece in filled(language, node):
        if piece[0] == LEAF and hole.kind == "Function" and not hole.has("declares"):
            functions.add(piece[2])
        elif piece[0] == LEAF and hole.kind == "Module":
            modules.append([piece[2], piece[1]])
        for each in piece[1] if piece[0] == MANY else [piece]:
            if each[0] == NODE:
                mentions(language, each, functions, modules)
