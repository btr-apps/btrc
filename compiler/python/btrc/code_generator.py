"""The code generator: a checked declaration to the target's code, by filling the target's templates.

A target's file has a template for every type and every core feature: text with a slot for each of
the feature's parameters. Generating a declaration's code is filling its templates from the inside
out. This file parses templates and fills them, and knows no target: any target that writes
expressions with operators and parentheses works the same way.

A core feature can have more than one template: one with @when is for some types, as
floating-point addition differs from integer addition, and the one without is for the rest.

The code generator does three things itself, so that no template has to:

    parentheses   an expression gets them only where the target would parse the text differently
                  without them, or where the target's compiler warns without them (@clarify). Each
                  template is scanned once for this: the precedence of the whole, and the loosest
                  precedence each slot accepts without parentheses, given the operators next to it
                  (@binary, @unary). A symbol after a name, a number or a closing bracket is a
                  binary operator
    names         a variable keeps its name from the program, with a number after it when the
                  declaration already has a variable of that name or the name is reserved in the
                  target (@reserved, and every identifier the target's own templates use)
    layout        the lines that fill a slot keep the indent of the slot's line, and a line whose
                  slots are all empty is left out
"""

from __future__ import annotations

import re
from collections.abc import Callable

from . import flow_analysis
from .inference import Core
from .loader import TYPE, VALUE, Language, TargetFile, Type, split
from .reader import Annotation, Declaration, Feature, LanguageError, Parameter
from .symbol_table import Local, Types

SLOT = re.compile(r"\{\{|\}\}|\{(\w+(?:<[\w<>,]+>)?)(?:\.(\w+))?(\+)?(?::([^{}|]*)(?:\|([^{}]*))?)?\}")
FREE = 99  # a slot that accepts any expression without parentheses
LAYOUT = ("module", "includes", "definitions")  # the slots of a @file layout that aren't sections
BUILT_IN = ("value", "n", "cleanup")  # the slots of a named template that the code generator fills itself
AROUND = ("before", "after")  # a core feature's templates for a line before the statement it is in, and one after
OF_TYPE = ("name", "value", "n")  # and those of a template of a generic type
COUNTED = "referenceCounted"  # in @when: the types that are reference counted


class Slot:
    """A slot in a template: `{name}`, `{name.named}`, `{name:separator|empty}` or `{name+:prefix}`.
    The name is a parameter's or a type parameter's, or a type made of type parameters: `{Optional<T>}`.
    `limit` is the loosest precedence an expression can have and go there without parentheses,
    `beside` the operators next to the slot, and `glue` a prefix operator right before it, which
    an expression that starts with the same character would merge with."""
    __slots__ = ("name", "named", "prefix", "separator", "empty", "limit", "beside", "glue")

    def __init__(self, name: str, named: str | None, prefix: str | None, separator: str | None, empty: str | None):
        self.name, self.named, self.separator, self.empty = name, named, separator or "", empty or ""
        self.prefix = bool(prefix)  # `{parameter+:text}` writes the text before each item, not between them
        self.limit, self.beside, self.glue = FREE, [], ""


class Template:
    def __init__(self, text: str, target: Target):
        parts, position = [], 0
        for found in SLOT.finditer(text):
            parts += [text[position:found.start()], Slot(*found.groups()) if found.group(1) else found.group()[0]]
            position = found.end()
        parts.append(text[position:])
        self.slots = [part for part in parts if isinstance(part, Slot)]
        self.lines: list[list] = [[]]  # each line's text and slots; its first part is text, which has its indent
        tokens = []
        for part in parts:
            if isinstance(part, Slot):
                self.lines[-1].append(part)
                tokens.append(part)
            else:
                first, *rest = part.split("\n")
                self.lines[-1].append(first)
                self.lines += [[each] for each in rest]
                tokens += target.scanner.findall(part)
        self.passthrough = len(tokens) == 1 and len(self.slots) == 1  # one slot and nothing else
        self.precedence, self.operator = target.scan(tokens)
        words = [token for token in tokens if isinstance(token, str)]
        target.identifiers.update(word for word in words if word[0].isalpha() or word[0] == "_")

    def fill(self, value: Callable[[Slot], str]) -> str:
        """The text with `value(slot)` in each slot."""
        made = []
        for line in self.lines:
            indent = line[0][:len(line[0]) - len(line[0].lstrip())]
            text = "".join(part if isinstance(part, str) else value(part).replace("\n", "\n" + indent) for part in line)
            if text.strip() or len(line) == 1:
                made.append(text)
        return "\n".join(made)


def ends(token: Slot | str) -> bool:
    """Whether an operand can end with this token, so that a symbol after it is a binary operator."""
    return not isinstance(token, str) or token in (")", "]", "}") or token[0].isalnum() or token[0] in "_\""


def calls(parameter: Parameter) -> bool:
    """Whether a parameter names a function that its feature calls."""
    return parameter.takes == "Function" and not parameter.has("declares")


def owns(feature: Feature) -> bool:
    """Whether the value of a feature has a reference of its own, as a new object has: the feature
    calls a function for it, or keeps the reference that it retains in it."""
    return any(each.has("retains") or (calls(each) and each.of == feature.result) for each in feature.parameters)


def only(declaration: Declaration, name: str) -> Annotation:
    """The annotation of this name on a declaration, which must have exactly one."""
    found = declaration.all(name)
    if len(found) != 1:
        raise LanguageError(f"{declaration.where}: '{declaration.name}' needs one @{name}")
    return found[0]


class Emit:
    """One template of a core feature, or of a generic type, with its named templates and its
    headers. `when` has, for each type parameter the template depends on, the types and categories
    it is for. `own` are the slots of a generic type's template that the code generator fills."""

    def __init__(self, target: Target, feature: Feature | Type, written: Declaration, earlier: list[Emit],
                 own: tuple = ()):
        emit = only(written, "emit")
        self.name = feature.name
        self.when = {str(each.values[0]): [str(value) for value in each.values[1:]] for each in written.all("when")}
        language = target.language
        for generic, wanted in self.when.items():
            if generic not in feature.generics or set(wanted) - set(language.types) - language.categories - {COUNTED}:
                raise LanguageError(f"{emit.where}: @when names a type parameter of '{feature.name}', then types "
                                    f"and categories")
        # The types each type parameter can have where the template is used: those of its category that
        # the template is for, and that no earlier template takes whatever the other types are.
        types = {generic: [type for type in language.types.values()
                           if (category is None or category in type.categories) and self.takes(generic, type)
                           and not any(list(each.when) == [generic] and each.takes(generic, type) for each in earlier)]
                 for generic, category in feature.generics.items()}
        self.template = target.template(emit.text(), feature, types, emit.where, own[:1])
        self.named = {name: target.template(text, feature, types, emit.where, own or BUILT_IN)
                      for name, text in emit.named.items()}
        self.around = [(index, self.named[name]) for index, name in enumerate(AROUND) if name in self.named]
        self.includes = includes(written)
        # What a use of the feature needs in the sections of its file, like a helper function. A feature
        # that declares a function or a type puts its own forward declarations there instead.
        declares = any(each.has("declares") and each.takes in ("Function", "TypeName") for each in feature.parameters)
        self.needs = [] if declares else [(name, self.named[name]) for name in target.sections if name in self.named]

    def takes(self, generic: str, type: Type | None) -> bool:
        """Whether the template is for this type of a type parameter."""
        wanted = self.when.get(generic)
        return wanted is None or type is not None and (type.name in wanted or not type.categories.isdisjoint(wanted)
                                                       or (type.reference_counted and COUNTED in wanted))


class Target:
    """A target's file, read once: its operators, its templates and its reserved names."""

    def __init__(self, language: Language, name: str, file: TargetFile):
        declaration = file.target
        self.language, self.name = language, name
        self.flags = [text for each in declaration.all("flags") for text in each.texts()]
        self.reserved = [re.compile(text) for each in declaration.all("reserved") for text in each.texts()]
        self.separator, self.probe = only(declaration, "separator").text(), only(declaration, "probe").text()
        self.binary: dict[str, tuple] = {}  # operator -> (precedence, family, right-associative, associative)
        for each in declaration.all("binary"):
            words = each.words()
            if each.number("precedence") is None:
                raise LanguageError(f"{each.where}: @binary has a precedence")
            for symbol in each.texts():
                self.binary[symbol] = (each.number("precedence"), each.named.get("family"), "right" in words,
                                       "associative" in words)
        self.unary = {symbol for each in declaration.all("unary") for symbol in each.texts()}
        self.unary_precedence = max([each.number("precedence") or 0 for each in declaration.all("unary")], default=0)
        self.clarify = {tuple(each.texts()) for each in declaration.all("clarify")}
        symbols = sorted({*self.binary, *self.unary}, key=len, reverse=True)
        self.scanner = re.compile("|".join([r'"(?:[^"\\]|\\.)*"', r"\w+", *map(re.escape, symbols), r"\S"]))
        self.identifiers: set[str] = set()  # the identifiers its templates use, which no variable can be named
        layout = only(declaration, "file")
        self.file, self.extension = Template(layout.text(), self), layout.named.get("extension", "")
        self.header = Template(only(declaration, "header").text(), self)
        self.sections = [slot.name for slot in self.file.slots if slot.name not in LAYOUT]
        cores = {feature.name: feature for feature in language.features
                 if feature.body is None and feature.kind != TYPE and not feature.error}
        for declared, templates in (({**language.types, **language.generic}, file.types), (cores, file.cores)):
            for missing in sorted(set(declared) - set(templates)):
                raise LanguageError(f"{declaration.where}: {name} has no template for '{missing}'")
            for extra in sorted(set(templates) - set(declared)):
                raise LanguageError(f"{templates[extra][0].where}: {name} has a template for '{extra}', which the "
                                    f"language doesn't declare")
        self.types = {}  # each type's template, its headers, and what a file that uses it needs in each section
        for type in language.types:
            emit = only(file.types[type][-1], "emit")
            if any(each.all("when") for each in file.types[type]):
                raise LanguageError(f"{emit.where}: @when goes on a template of a core feature or of a generic "
                                    f"type, and '{type}' is neither")
            self.types[type] = emit, includes(file.types[type][-1]), [(name, emit.named[name])
                                                                      for name in self.sections if name in emit.named]
        self.emits = {name: self.templates(cores[name], written) for name, written in file.cores.items()}
        self.generic = {name: self.templates(type, file.types[name], OF_TYPE)
                        for name, type in language.generic.items()}

    def templates(self, owner: Feature | Type, written: list[Declaration], own: tuple = ()) -> list[Emit]:
        """The templates of a core feature, or of a generic type: the ones for some types first,
        in the file's order, then the one for the rest."""
        made: list[Emit] = []
        for each in sorted(written, key=lambda each: not each.all("when")):
            made.append(Emit(self, owner, each, list(made), own))
        if made[-1].when:
            raise LanguageError(f"{written[-1].where}: every template of '{owner.name}' has a @when, and one must "
                                f"be for the rest")
        return made

    def template(self, text: str, feature: Feature, types: dict[str, list], where: str, more: tuple = ()) -> Template:
        """A core feature's template. Its slots can name only the feature's parameters and type
        parameters, and `{T.name}` needs every type that T can have there to have that template."""
        made = Template(text, self)
        for slot in made.slots:
            named = [*feature.generics, *(parameter.name for parameter in feature.parameters), *more]
            if slot.name not in named and not ("<" in slot.name and self.language.typed(slot.name, feature.generics)):
                raise LanguageError(f"{where}: '{feature.name}' has no parameter or type parameter '{slot.name}'")
            for type in types.get(slot.name, []) if slot.named else []:
                if slot.named not in self.types[type.name][0].named:
                    raise LanguageError(f"{where}: '{type.name}' has no `{slot.named}`, which '{feature.name}' uses")
        return made

    def emit(self, core: Core, types: dict[str, Type]) -> Emit:
        """The template to write a node with: the first that is for the node's types."""
        emits = self.emits[core.feature.name]
        for emit in emits if len(emits) > 1 else []:
            if all(emit.takes(generic, types.get(core.resolve(generic)[1])) for generic in emit.when):
                return emit
        return emits[-1]

    def scan(self, tokens: list) -> tuple[int, str]:
        """Scans a template the way the target parses an expression, far enough to find the
        precedence of the whole and its operator, and sets the limit of each slot."""
        precedence, operator, depth = 0, "", 0
        for index, token in enumerate(tokens):
            before = tokens[index - 1] if index else ""
            after = tokens[index + 1] if index + 1 < len(tokens) else ""
            binary = index > 0 and ends(before)  # whether a symbol here is a binary operator
            if isinstance(token, Slot):
                if isinstance(before, str) and before in self.binary and index > 1 and ends(tokens[index - 2]):
                    level, _, right, associative = self.binary[before]
                    token.limit = min(token.limit, level if right or associative else level - 1)
                    token.beside.append(before)
                elif isinstance(before, str) and (before in self.unary or before == ")"):
                    token.limit = min(token.limit, self.unary_precedence)
                    token.glue = before if before in self.unary else ""
                if isinstance(after, str) and after in self.binary:
                    level, _, right, _ = self.binary[after]
                    token.limit = min(token.limit, level - 1 if right else level)
                    token.beside.append(after)
                elif after in ("(", "["):
                    token.limit = min(token.limit, 1)
            elif token in ("(", "[", "{"):  # a call, an index, or the braces after a type in parentheses
                precedence = max(precedence, 1) if depth == 0 and binary else precedence
                depth += 1
            elif token in (")", "]", "}"):
                depth -= 1
                if token == ")" and depth == 0 and after and (after == "(" or ends(after)) and after not in (")", "]"):
                    precedence = max(precedence, self.unary_precedence)  # a cast: `(type)` before an operand
            elif depth == 0 and binary and token in self.binary and self.binary[token][0] >= precedence:
                precedence, operator = self.binary[token][0], token
            elif depth == 0 and not binary and token in self.unary:
                precedence = max(precedence, self.unary_precedence)
        return precedence, operator

    def symbol(self, module: str, name: str, types: list[str] | tuple = ()) -> str:
        """The name in the target of a function or a type: its module's parts and its own, joined
        by the separator. An instance of a generic function has its types after that."""
        parts = [*module.split("."), *name.split(".")]
        return self.separator.join(parts + [str(len(types)), *map(self.identifier, types)] if types else parts)

    def identifier(self, type: str) -> str:
        """A type as part of a name in the target: its own parts, how many type arguments it has,
        and each of those the same way. No two types get the same one, since no part of a name is
        a number."""
        head, arguments = split(type)
        return self.separator.join([*head.split("."), str(len(arguments)), *map(self.identifier, arguments)])

    def module(self, name: str, headers: list[str], sections: dict[str, list[str]], definitions: list[str]) -> str:
        """One module's file, by the target's @file layout."""
        values = {"module": [name], "includes": [self.header.fill(lambda slot: header) for header in headers],
                  "definitions": definitions, **sections}
        text = self.file.fill(lambda slot: slot.separator.join(values[slot.name]) or slot.empty)
        return re.sub(r"\n{3,}", "\n\n", text)


def grouped(needs: dict[tuple[str, str], None]) -> dict[str, list[str]]:
    """What code needs in the sections of its file, by section."""
    found: dict[str, list[str]] = {}
    for name, text in needs:
        found.setdefault(name, []).append(text)
    return found


def includes(written: Declaration) -> list[str]:
    return [text for each in written.all("include") for text in each.texts()]


def target(language: Language) -> Target:
    """The language's one target."""
    if len(language.targets) != 1:
        raise LanguageError(f"{language.name}: a language has one target for now, and this has "
                            f"{len(language.targets)}")
    [(name, file)] = language.targets.items()
    return Target(language, name, file)


class Writer:
    """Generates the code of one declaration. It tracks the names it gave the declaration's
    variables, the headers the code needs, the other declarations the code uses, and the references
    the function has to release at each point."""

    def __init__(self, target: Target, types: Types):
        self.target, self.types = target, types
        self.counts: dict[str, int] = {}
        self.includes: set[str] = set()
        self.uses: set[tuple] = set()  # the functions and types the code uses, each as (module, label, n, types...)
        self.scopes: list[list[Local]] = []  # the reference-counted variables of each open scope
        self.statements: list[tuple[list, list]] = [([], [])]  # for each open statement: lines before and after it
        self.loops = [(0, 0)]  # how many scopes and statements were open where each loop's body began
        self.needs: dict[tuple[str, str], None] = {}  # what the code needs in a section of its file, once each
        self.temporaries = 0
        self.released = False  # whether the last {cleanup} had anything to release

    def declaration(self, core: Core) -> tuple[str, dict, dict]:
        """A declaration's definition; its forward declarations, which are its lines for the
        sections of a file, with the headers and the other declarations that those lines need; and
        what its definition needs in the sections of its own file, like a helper function."""
        definition = self.emit(core)[0]
        saved, self.includes, self.uses, self.needs = (self.includes, self.uses, self.needs), set(), set(), {}
        sections = {name: self.named(core, name) for name in self.target.sections}
        forward = {"sections": {name: text for name, text in sections.items() if text},
                   "includes": sorted(self.includes), "uses": sorted(self.uses), "needs": grouped(self.needs)}
        self.includes |= saved[0]
        self.uses |= saved[1]
        return definition, forward, grouped(saved[2])

    def named(self, core: Core, name: str) -> str:
        """One of a node's named templates, filled: what the node puts in a section of the file, or
        what a template around it asks for with {parameter.name}. A node whose main template only
        passes one parameter through uses that parameter's named template."""
        feature, emit = core.feature, self.target.emit(core, self.types)
        template, main = emit.named.get(name), emit.template
        if template is not None:
            self.includes.update(emit.includes)
            if core.values is None:  # the type's own code uses this member
                self.uses.add(core.use)
            return template.fill(lambda slot: self.slot(core, slot)[0])
        if core.values is None or not main.passthrough or main.slots[0].name in feature.generics:
            return ""
        inner = core.values[[parameter.name for parameter in feature.parameters].index(main.slots[0].name)]
        return self.named(inner, name) if isinstance(inner, Core) else ""

    def emit(self, core: Core) -> tuple[str, int, str]:
        """A node's code, its precedence, and its operator."""
        if core.values is None:  # a member that is checked by itself: its code is generated with it
            return "", 0, ""
        emit = self.target.emit(core, self.types)
        template, cleanup = emit.template, emit.named.get("cleanup")
        self.includes.update(emit.includes)
        for name, needed in emit.needs:
            self.needs[name, needed.fill(lambda slot: self.slot(core, slot)[0])] = None
        for index, around in emit.around:  # a line before the statement that the node is in, or one after it
            line = around.fill(lambda slot: self.slot(core, slot)[0])
            if line not in self.statements[-1][index]:
                self.statements[-1][index].append(line)
        if cleanup is not None:  # a return: if the function has references to release, they are released first
            text = cleanup.fill(lambda slot: self.slot(core, slot)[0])
            if self.released:
                return text, 0, ""
        if template.passthrough:
            return self.slot(core, template.slots[0])
        return template.fill(lambda slot: self.slot(core, slot)[0]), template.precedence, template.operator

    def slot(self, core: Core, slot: Slot) -> tuple[str, int, str]:
        """What goes in one slot of a node's template."""
        feature = core.feature
        if slot.name in feature.generics or "<" in slot.name:
            return self.type(core.resolve(slot.name)[1], slot.named), 0, ""
        names = [parameter.name for parameter in feature.parameters]
        if slot.name not in names:  # {cleanup}
            lines = self.cleanup(*self.loops[-1 if feature.annotation("leaves") is not None else 0])
            self.released = bool(lines)
            return slot.separator.join(lines), 0, ""
        parameter, value = feature.parameters[names.index(slot.name)], core.values[names.index(slot.name)]
        if not isinstance(value, list):
            if slot.named and isinstance(value, Core):
                return self.named(value, slot.named), 0, ""
            if not parameter.has("loop"):
                return self.value(core, parameter, value, slot)
            self.loops.append((len(self.scopes), len(self.statements)))
            made = self.value(core, parameter, value, slot)
            self.loops.pop()
            return made
        scoped, code, texts = parameter.has("scope") or parameter.has("body"), parameter.takes == "code", []
        if scoped:
            self.scopes.append([])
        for each in value:
            if code:
                self.statements.append(([], []))
            text = self.named(each, slot.named) if slot.named else self.value(core, parameter, each, slot)[0]
            if code:  # a statement: its temporaries are declared before it and released after it
                before, after = self.statements.pop()
                text = "\n".join([*before, text, *after]) if text else text
            texts.append(text)
        if scoped:  # the end of a scope releases its variables, last declared first
            locals = self.scopes.pop()
            texts += [] if flow_analysis.ends(value, True) else [self.release(local) for local in reversed(locals)]
        texts = [text for text in texts if text]
        joined = "".join(slot.separator + text for text in texts) if slot.prefix else slot.separator.join(texts)
        return joined or slot.empty, 0, ""

    def value(self, core: Core, parameter: Parameter, value, slot: Slot) -> tuple[str, int, str]:
        """One value of a parameter, in the target's code. An expression gets parentheses if the
        slot would parse differently without them.

        A reference-counted object is retained where it is stored (@retains, or a return value),
        unless it is a new object, which already has the one reference. Where it isn't stored,
        the statement keeps it in a temporary until the statement ends in two cases: a new object,
        which nothing else would release; and an object read from a field and passed to a
        function, because the function can assign to that field and still needs the object. A
        node that only passes the value through, as parentheses do, does neither: what takes the
        node's value does."""
        if parameter.takes in (TYPE, "TypeName"):
            type = core.types.get(parameter.of, value.text)
            if parameter.has("declares"):
                return self.symbol(self.types[type]), 0, ""
            return self.type(type, slot.named), 0, ""
        if parameter.takes == "Variable" or parameter.has("self"):
            owned = self.scopes and self.types[value.type].reference_counted
            if parameter.has("declares") and owned and value not in self.scopes[-1]:
                self.scopes[-1].append(value)
            return self.local(value), 0, ""
        if parameter.takes == "Function":  # an instance of a generic function has its types in its name
            types = value["types"] if parameter.has("declares") else [core.resolve(name)[1]
                                                                    for name in value.get("generics", {})]
            self.uses.add((value["module"], value["name"], value["n"], *types))
            return self.target.symbol(value["module"], value["name"], types), 0, ""
        if not isinstance(value, Core):
            return value.text, 0, ""
        text, precedence, operator = self.emit(value)
        type = self.types[value.type] if value.type else None
        if type is not None and type.reference_counted and self.source(core) is core:
            source, stored = self.source(value), parameter.has("retains") or parameter.has("result")
            new, passed = owns(source.feature), any(calls(each) for each in core.feature.parameters)
            from_field = (passed and source.feature.annotation("assignable") is not None
                          and not any(isinstance(each, Local) for each in source.values))
            if stored and not new and source.feature.parameters:  # what takes nothing, like `null`, has no reference
                text, precedence, operator = self.type(type.name, "retain", text), 1, ""
            elif not stored and (new or from_field):
                self.temporaries += 1
                number = str(self.temporaries)
                self.statements[-1][0].append(self.type(type.name, "temporary", "", number))
                self.statements[-1][1].append(self.type(type.name, "releaseTemporary", "", number))
                text = self.type(type.name, "retain", text) if from_field else text
                text, precedence, operator = self.type(type.name, "storeTemporary", text, number), 1, ""
        binary, family = self.target.binary, self.target.binary[operator][1] if operator else None
        clarified = any((binary[beside][1], family) in self.target.clarify
                        and not (beside == operator and binary[operator][3]) for beside in slot.beside)
        glued = slot.glue and text.startswith(slot.glue[-1])
        if value.feature.kind == VALUE and (precedence > slot.limit or clarified or glued):
            return f"({text})", 0, ""
        return text, precedence, operator

    def source(self, core: Core) -> Core:
        """The expression that this one only passes through, as parentheses do: the target writes
        the two the same way."""
        feature, template = core.feature, self.target.emit(core, self.types).template
        if template.passthrough and template.slots[0].name not in feature.generics:
            inner = core.values[[parameter.name for parameter in feature.parameters].index(template.slots[0].name)]
            return self.source(inner) if isinstance(inner, Core) else core
        return core

    def cleanup(self, scopes: int, statements: int) -> list[str]:
        """The lines that release the references the function has at this point: this statement's
        own temporaries, which then aren't released after it, those of the statements around it,
        and the variables of the open scopes, last declared first. A feature that leaves a loop's
        body releases only what the body has: the scopes and statements opened after that many."""
        own = self.statements[-1][1]
        lines = own + [line for _, after in reversed(self.statements[statements:-1]) for line in after]
        del own[:]
        return lines + [self.release(local) for scope in reversed(self.scopes[scopes:]) for local in reversed(scope)]

    def release(self, local: Local) -> str:
        return self.type(local.type, "release", self.local(local))

    def type(self, name: str, named: str | None, value: str = "", number: str = "") -> str:
        """A type in the target's code, or one of its named templates, filled: how the type is
        written, or how its values are retained and released, where {value} is the value and {n}
        tells one statement's temporaries apart."""
        if name in self.target.types:
            emit, needed, needs = self.target.types[name]
            self.includes.update(needed)
            if needs:
                self.needs.update(dict.fromkeys(needs))
            return emit.named[named] if named else emit.text()
        type = self.types[name]
        if type.instance_of is None:  # a type that a program declares: the templates of the feature that declares it
            emit, symbol = self.target.emits[type.feature][-1], self.symbol(type)
            template = emit.named.get(named or "type")
            self.uses.add((type.module, type.word, 0, *type.arguments.values()))
        else:  # an instance of a generic type: that type's templates for these type arguments
            emit = next(each for each in self.target.generic[type.instance_of]
                        if all(each.takes(generic, self.types[type.arguments[generic]]) for generic in each.when))
            template, symbol = emit.named.get(named) if named else emit.template, self.target.identifier(name)
            if template is None and emit.template.passthrough and emit.template.slots[0].name in type.arguments:
                return self.type(type.arguments[emit.template.slots[0].name], named, value, number)  # like that type
        if template is None:
            raise LanguageError(f"{self.target.name}: '{emit.name}' has no `{named}`, which '{type.word}' needs")

        def fill(slot: Slot) -> str:
            if slot.name in type.arguments:
                return self.type(type.arguments[slot.name], slot.named)
            return {"value": value, "n": number}.get(slot.name, symbol)

        text = template.fill(fill)
        self.includes.update(emit.includes)
        for section, needed in emit.needs if type.instance_of else []:
            self.needs[section, needed.fill(fill)] = None
        return text

    def symbol(self, type: Type) -> str:
        """The name in the target of a type that a program declares. An instance of a generic class
        has its type arguments in its name, as an instance of a generic function has."""
        return self.target.symbol(type.module, type.word, [*type.arguments.values()])

    def local(self, local: Local) -> str:
        """A variable's name in the target: its own, or its own and a number when the declaration
        already has that name or the name is reserved in the target."""
        if local.module is not None:  # a module's variable has its module in its name, like a function
            self.uses.add((local.module, local.text, 0))
            return self.target.symbol(local.module, local.text)
        if not local.emitted:
            count = self.counts[local.text] = self.counts.get(local.text, 0) + 1
            reserved = (local.text in self.target.identifiers
                        or any(each.fullmatch(local.text) for each in self.target.reserved))
            local.emitted = local.text if count == 1 and not reserved else f"{local.text}{self.target.separator}{count}"
        return local.emitted
