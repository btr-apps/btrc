"""What the code of a type writes, from its tree: the type's name, with the types and the lengths in it."""

import re
from collections.abc import Callable

from .annotations import settled
from .lexer import number, unescape
from .loader import TYPE, TYPE_NAME, Language, Type, renamed, split
from .parser import LEAF, MANY, NODE, PARAMETER
from .reader import LENGTH, PLACE, qualifiers, qualify_type
from .symbol_table import CheckError, Expansion, Word
from .type_text import STEPS, no_length, worked_out


def children(language: Language, node: list) -> list[tuple]:
    """A node's children, each with the parameter it was written for. Overloads differ only in the
    types of their parameters and in the parts they leave out, and the first overload of the node's
    pattern is the one that the children are for."""
    feature = language.grammar.patterns[node[1]][0]
    return [(feature.parameters[index], child) for index, child in zip(feature.order, node[4])]


def nodes(child: list) -> list:
    return child[1] if child[0] == MANY else [child]


def collect_effects(language: Language, node: list, effects_out: list[str], forbids_out: list[str]) -> str:
    """Extracts @effect (specialized with child labels when nested) and @forbids tags from an effect node."""
    feat = language.grammar.patterns[node[1]][0]
    named = [child[2] for param, child in children(language, node) if param.takes == "Annotation"]
    forbids_out += [f for f in (*feat.forbids, *(f":{each}" for each in named)) if f not in forbids_out]
    if feat.effects:
        sub = [language.grammar.patterns[e[1]][0].label for p, c in children(language, node)
               if p.takes == "code" for e in nodes(c) if e[0] == NODE and language.grammar.patterns[e[1]][0].effects]
        for eff in feat.effects:
            effects_out += [t for t in ([f"{eff}:{lbl}" for lbl in sub] if sub else [eff]) if t not in effects_out]
    return "".join([feat.label, *named])


def name(leaf: list, context) -> str:
    return leaf[2]


def constant(language: Language, node: list, leaf: Callable = name, context=None) -> str:
    """The whole number that an expression writes, or "" for one that writes none. What has a name in it stays
    text until that is known: `HALF * 2 + 1` is `@plus(@times(HALF;2);1)`."""
    if node[0] != NODE:
        return leaf(node, context)
    features, parts = language.grammar.patterns[node[1]], node[4]
    parameters = [features[0].parameters[index] for index in features[0].order]
    role = next((each.bounds for each in features if each.bounds in STEPS), "")
    if role or any(each.bounds == "same" for each in features):
        operands = [constant(language, each, leaf, context) for each in parts]
        return "" if "" in operands else worked_out(f"@{role}({operands[0]};{operands[1]})") if role else operands[0]
    if len(parts) == 1 and parts[0][0] == LEAF:
        text, kind = parts[0][2], parameters[0].kind
        if kind == "Number" and isinstance(number(text), int):
            return f"{'-' * parameters[0].has('negative')}{number(text)}"
        return str(ord(unescape(text, "'"))) if kind == "Character" else (
            leaf(parts[0], context) if kind == "Variable" else "")
    if len(parts) == 2 and parameters[1].kind == "Field" and parts[1][0] == LEAF:  # a constant of a type: `Filter.TAPS`
        owner = parts[0][4][0] if parts[0][0] == NODE and len(parts[0][4]) == 1 else parts[0]
        return leaf([LEAF, owner[1], f"{owner[2]}.{parts[1][2]}"], context) if owner[0] == LEAF else ""
    return ""


def quoted(language: Language, node: list) -> str:
    """The text in quotes that an expression is, or "" for another one."""
    literal = language.grammar.patterns[node[1]][0]
    alone = len(node[4]) == 1 and literal.parameters[0].takes == "String"  # a literal can have a default value after it
    return node[4][0][2] if literal.result in language.texts and alone else ""


def names(text: str) -> list[str]:
    """The constants and type parameters that a length has in it."""
    return sorted({each for each in TYPE_NAME.findall(text) if not each.isdecimal()})


def whole(types: dict, text: str, values: dict, used: list[str]) -> int | None:
    """The number that `text` is with these values for the names in it, unless a step leaves the range of one
    of the types that are used, where the program would get another number."""
    text = renamed(text, {each: str(value) for each, value in values.items()})
    ranges = [(types[each].lowest, types[each].highest) for each in used if each in types and not types[each].mantissa]
    if len(ranges) < len(used) or None in values.values() or (None, None) in ranges:
        return None
    lowest, highest = max(low for low, _ in ranges), min(high for _, high in ranges)
    made = worked_out(text, lowest, highest)
    return int(made) if made.lstrip("-").isdecimal() and lowest <= int(made) <= highest else None


def written(language: Language, node: list, leaf: Callable = name, context=None, length: Callable = name) -> str:
    """The type that type code writes. The result of each feature of that kind says which type it
    writes, from the types that its own parameters write. `leaf` gives the type of a name, and `length`
    the number of a constant: the name itself, unless the caller knows better."""
    if node[0] == MANY:  # each of several, as the arguments of a generic type are written
        return ",".join(written(language, each, leaf, context, length) for each in node[1])
    if node[0] != NODE:
        res = str(number(node[2])) if node[0] == LEAF and node[2][0].isdecimal() else leaf(node, context)
        return language.aliases.get(res, res)
    feature = language.grammar.patterns[node[1]][0]
    if feature.of is None:  # helper kind inside a Type feature (e.g. a named/unnamed parameter type)
        return next(written(language, child, leaf, context, length) for index, child in zip(feature.order, node[4])
                    if feature.parameters[index].kind == TYPE)
    if feature.right:  # `f32[2][3]` is two arrays of three: the last length that is written is the innermost
        lengths = []
        while node[0] == NODE and language.grammar.patterns[node[1]][0].right:
            lengths.append(constant(language, node[4][1], length, context))
            node = node[4][0]
        made = written(language, node, leaf, context, length)
        for each in lengths:
            made = f"{split(feature.of)[0]}<{made},{each}>"
        return made
    # What the type and each of its effects forbid, and the type that each parameter writes.
    forbids, found = [[*feature.forbids]] if feature.forbids else [], {}
    for index, child in zip(feature.order, node[4]):
        if feature.parameters[index].kind in language.effect_kinds:
            for each in [one for one in nodes(child) if one[0] == NODE]:
                forbids.append([])
                collect_effects(language, each, [], forbids[-1])
        else:
            found[feature.parameters[index].of] = written(language, child, leaf, context, length)
    head, *arguments = [renamed(text, found) for text in (split(feature.of)[0], *split(feature.of)[1])]
    made = language.flat(f"{head}<{','.join(filter(None, arguments))}>" if arguments else head)
    already, base = qualifiers(made)
    if [] in forbids:
        return f"@!{base}"
    return qualify_type(already.union(*forbids), base) if forbids else made


def example(language: Language, value) -> tuple[str, str] | None:
    """The type that an expression would have if each number in it that has no type had the type of the widest range for
    such a number, and the first of those numbers with that type written out."""
    found = {}
    for wanted, each in value.deferred or ():
        if isinstance(each, Word):
            whole, sign = isinstance(number(each.text), int), any(p.has("negative") for p in value.feature.parameters)
            type = min([one for one in language.types.values() if one.lowest is not None and (
                one.mantissa is None) == whole], key=lambda one: one.lowest).name
            return type, f"{type}({'-' * sign}{each.text})"
        if wanted not in found and (made := example(language, each)) is not None:
            found[wanted] = made
    if not found or {*found} != {*value.unbound(value.pending or "")}:
        return None
    return renamed(value.pending, {name: type for name, (type, _) in found.items()}), [*found.values()][0][1]


def unknown(core) -> CheckError:
    """The error for an expression with a type parameter that nothing gives a type."""
    own = [name for name in core.generics if name not in core.types and name not in core.feature.generics]
    what = f"'{own[0].lstrip('$')}' is: write it out in the call" if own else "this is"
    return CheckError(core.word, "E0104", f"can't infer which type {what}")


def both_ways(language: Language, value) -> str:
    """How a program can say which type a list, a map or an object with bare numbers in it has, for the error."""
    ways = None if isinstance(value, Word) or "<" not in (value.pending or "") else example(language, value)
    return f": write out its type, such as {language.spell(ways[0])}, or a number's, such as {ways[1]}" if ways else ""


class TypeCode:
    """Reads the types in the code of a declaration, for a `Checker`."""

    def result_types(self, result, seen=()):
        """A result and the types it inherits, still written with the feature's type parameters."""
        yield result
        head, args = split(result)
        if head not in seen and (generic := self.types.generic.get(head)) and generic.shape:
            names = dict(zip(generic.generics, args))
            for base in filter(None, (generic.extends, *generic.implements)):
                yield from self.result_types(renamed(base, names), (*seen, head))

    def written(self, node: list, expansion: Expansion) -> Word:
        """The type that type code writes, as a word at its first token."""
        text = settled(written(self.language, node, self.leaf, expansion, self.length), self.table.annotations)
        return self.named(Word(text, node[2], expansion))

    def missing_prelude(self, needed: tuple[str, ...], word: Word) -> CheckError | None:
        """The error for the first @prelude type that a feature needs and that this package has no prelude for."""
        name = next((each for each in needed if each not in self.types and each not in self.types.generic), None)
        return None if name is None else CheckError(
            word, "E0133", f"'{name.rpartition('.')[2]}' is needed here, and no prelude of this package declares it: "
                           f"{'.'.join(name.split('.')[:2])} does")

    def length(self, child: list, expansion: Expansion) -> str:
        """The number of a constant in type code, or the name of a type parameter that stands for one."""
        if child[0] == PARAMETER:
            return expansion.arguments[child[1]].text
        if (own := self.table.local(word := Word(child[2], child[1], expansion))) is None:
            return self.qualified_type(child[2], expansion)
        if own.const_value is None:
            raise CheckError(word, "E0102", no_length(word.text, word.text))
        return str(own.const_value)

    def leaf(self, child: list, expansion: Expansion) -> str:
        """A name in type code: a type, or a generic type. In a shorthand's body it can be the
        type that the program wrote for one of the shorthand's parameters, one of the shorthand's
        type parameters, or a @prelude type."""
        if child[0] == PARAMETER:
            return expansion.arguments[child[1]].text
        qualified = self.qualified_type(child[2], expansion)
        for each in TYPE_NAME.findall(qualified):  # an alias can stand for one with others in it
            self.check_native(self.types.generic.get(each) or dict.get(self.types, each),
                              Word(qualified, child[1], expansion), expansion)
        if qualified not in self.types.generic:
            self.named(Word(qualified, child[1], expansion))
        return qualified

    def check_native(self, found: Type | None, word: Word, expansion: Expansion) -> None:
        """Refuses a @native type in code that a package without @native wrote, and notes that there is a place."""
        self.has_places |= found is not None and PLACE in found.categories
        if found and found.native and not (self.table.native or self.table.generated) and expansion.feature is None:
            raise CheckError(word, "E0123", f"only a package with `native = true` can name '"
                                            f"{found.instance_of or found.name}'")

    def qualified_type(self, name: str, expansion: Expansion) -> str:
        """A type name as resolved here: a shorthand's type parameter, a @prelude type inside a
        shorthand's body, or the module's own visible types."""
        if name in expansion.types:
            return expansion.types[name]
        if expansion.feature is not None and name in self.language.prelude:
            return self.language.prelude[name]
        return self.table.type_names.get(name, self.language.aliases.get(name, name))

    def length_of(self, word: Word) -> Word:
        """Checks that a word is a number that a length can be, and gives it back in decimal."""
        text = str(number(word.text)) if word.text[0].isdecimal() else word.text
        if (found := self.types.get(text)) is None or LENGTH not in found.categories:
            raise CheckError(word, "E0102", no_length(text, self.language.spell(text)))
        return Word(text, word.token, word.expansion)

    def named(self, word: Word) -> Word:
        """Checks that a word is a type that a program can write, and gives the word back."""
        if unknown := re.search(r"@:(\w+)", word.text):
            raise CheckError(word, "E0101", f"unknown annotation '@{unknown[1]}'", False)
        if "@!" in word.text:
            raise CheckError(word, "E0139", self.types.instance(word.text, True), False)
        found = self.types.get(word.text)
        if found is None or (found.void and found.instance_of is not None):
            loop = next((each for each in TYPE_NAME.findall(word.text) if each in self.table.type_names), None)
            raise CheckError(word, "E0102", f"'{loop}' stands for itself" if loop and found is None else
                             self.types.instance(word.text, True), False)
        return word
