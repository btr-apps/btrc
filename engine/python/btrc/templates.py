"""A target's file, read once: its operators, its reserved names and its templates.

A target's file has a template for every type and every core feature, and for each function that
the target supplies: text with a slot for each parameter. This file parses the templates and
knows no target: any target that writes expressions with operators and parentheses works the same
way. code_generator.py fills them.

Each template is scanned once for the parentheses its slots need: the precedence of the whole,
and the loosest precedence each slot accepts without parentheses, given the operators next to it
(@binary, @unary). A symbol after a name, a number or a closing bracket is a binary operator.

A core feature can have more than one template: one with @when is for some types, as
floating-point addition differs from integer addition, and the one without is for the rest.
"""

import re
from collections.abc import Callable

from . import layout, meta
from .inference import Core
from .loader import ACCESS, COMPILED, HELPER, TYPE, VALUE, Language, TargetFile, Type, split
from .meta import LazyMap, byte_escapes, includes, optional_only, parse_flags, validate_line_template
from .reader import Declaration, Feature, LanguageError, Parameter, qualifiers
from .symbol_table import CheckError, Word

SLOT = re.compile(r"\{\{|\}\}|\{(\w+(?:<[\w<>,]+>)?)(?:\.(\w+))?(\+)?(?::([^{}|]*)(?:\|([^{}]*))?)?\}")
FREE = 99  # a slot that accepts any expression without parentheses
LAYOUT = ("module", "includes", "definitions")  # the slots of a @file layout that aren't sections
BUILT_IN = ("value", "n", "enclosing", "before", "cleanup", "unwind", "expr", "ret", "check", "after", "env", "cell",
            "params", "fields", "drops", "visits", "envParams", "inits", "captureArgs", "line", "name", *layout.LAYOUT_SLOTS)
AROUND = ("before", "after")  # a core feature's templates for a line before the statement it is in, and one after
OF_TYPE = ("name", "value", "n", "stride", "align")  # and those of a template of a generic type
WRITTEN = ("spelled", "identifier")  # and what every type has besides its named templates
OF_HELPER = ("n", "fields", "size", "offset", "count")  # and those of a helper that is written for a type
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
        self.prefix = prefix == "+"  # `+`: prefix each item instead of placing between items
        self.limit, self.beside, self.glue = FREE, [], ""

    def joined(self, items) -> str:
        """These items as the slot writes them, or its text for none."""
        text = self.separator.join(items)
        return (self.separator + text if self.prefix and items else text) or self.empty


class Template:
    def __init__(self, text: str, target: Target):
        parts, position = [], 0
        for found in SLOT.finditer(text):
            parts += [text[position:found.start()], Slot(*found.groups()) if found.group(1) else found.group()[0]]
            position = found.end()
        parts.append(text[position:])
        self.slots = [part for part in parts if isinstance(part, Slot)]
        lines: list[list] = [[]]  # each line's text and slots; its first part is text, which has its indent
        tokens = []
        for part in parts:
            if isinstance(part, Slot):
                lines[-1].append(part)
                tokens.append(part)
            else:
                first, *rest = part.split("\n")
                lines[-1].append(first)
                lines += [[each] for each in rest]
                tokens += target.scanner.findall(part)
        self.lines: list[tuple[str, list]] = [(line[0][:len(line[0]) - len(line[0].lstrip())], line) for line in lines]
        # One slot and nothing else, which a parameter fills.
        self.passthrough = len(tokens) == 1 and len(self.slots) == 1 and self.slots[0].name != HELPER
        self.precedence, self.operator = target.scan(tokens)
        target.identifiers.update(w for p, w in zip(["", *tokens], tokens)
                                  if isinstance(w, str) and (w[0].isalpha() or w[0] == "_") and p != ".")
        target.identifiers.update(w + "{n}" for w, slot in zip(tokens, tokens[1:])
                                  if isinstance(w, str) and isinstance(slot, Slot) and slot.name == "n")

    def fill(self, value: Callable[[Slot], str]) -> str:
        """The text with `value(slot)` in each slot."""
        made = []
        for indent, line in self.lines:
            text = ("".join(p if isinstance(p, str) else value(p).replace("\n", "\n" + indent) for p in line)
                    if indent else "".join(p if isinstance(p, str) else value(p) for p in line))
            if text.strip() or len(line) == 1:
                made.append(text)
        return "\n".join(made)


def encoded(part: str) -> str:
    """A part of a name in the target. One that no program can write there starts with a digit."""
    return part if part.isidentifier() else "0x" + "x".join(f"{ord(c):x}" for c in part)


def ends(token: Slot | str) -> bool:
    """Whether an operand can end with this token, so that a symbol after it is a binary operator."""
    return not isinstance(token, str) or token in (")", "]", "}") or token[0].isalnum() or token[0] in "_\""


class Emit:
    """One template of a core feature, or of a generic type, with its named templates and its
    headers. `when` has, for each type parameter the template depends on, the types and categories
    it is for. `own` are the slots of a generic type's template that the code generator fills."""

    def __init__(self, target: Target, feature: Feature | Type, written: Declaration, earlier: list[Emit],
                 own: tuple = ()):
        self.name, self.param, self.partial = feature.name, None, bool(written.all("partial"))
        self.mutating, self.when = bool(written.all("mutating")), {}
        for each in written.all("when"):
            self.when.setdefault(str(each.values[0]), []).append([str(v) for v in each.values[1:]])
        self.above = {str(each.values[0]): size for each in written.all("when") if (size := each.number("above"))}
        if self.above and own and own != OF_HELPER:
            raise LanguageError(f"{written.where}: a template of a type can't have `above`")
        language, allowed = target.language, set(target.language.types) | target.language.categories | {COUNTED}
        for generic, groups in self.when.items():
            if generic not in feature.generics or any(set(w) - allowed for w in groups):
                raise LanguageError(f"{written.where}: @when names a type parameter of '{feature.name}', then types "
                                    f"and categories")
        if self.partial:
            self.template, self.named, self.around, self.includes, self.needs = None, {}, [], [], []
            return
        emit = written.only("emit")
        # The types each type parameter can have where the template is used: those of its category that
        # the template is for, and that no earlier template takes whatever the other types are.
        types = {generic: [type for type in language.types.values()
                           if (category is None or category in type.categories) and self.takes(generic, type)
                           and not any(list(each.when) == [generic] and each.takes(generic, type) for each in earlier)]
                 for generic, category in feature.generics.items()}
        extra_own = (() if not isinstance(feature, Feature) else (
            ("cleanup",) * bool(feature.scoped or feature.annotation("constructor"))
            + ("preconditions", "initStart") * bool(feature.annotation("constructor"))
            + ("unwind",) * bool(language.handler is not None and feature.kind != VALUE)
            + ("visit",) * ("TypeName" in feature.declares) + ("n", "inside") * self.mutating
            + ("n", "ret", "expr") * bool(feature.handles or feature.effects)
            + ("env",) * (feature.callable in ("statements", "reference", "bound")) + ("owner",) * bool(feature.assigns)
            + ("cell",) * (feature.generated == "cell") + ("failed",) * bool(feature.contract)
            + ("enclosing",) * ("Variable" in feature.declares) + ("kept",) * bool(feature.annotation("workgroup"))
            + ("enclosing", "result", "place") * (feature.kind == VALUE)
            + tuple(layout.LAYOUT_SLOTS) * bool("TypeName" in feature.declares or "Field" in feature.declares
                                                or any(p.has("memberOf") and p.takes == "Field"
                                                       for p in feature.parameters))))
        main_own = (*(own if own == OF_HELPER else own[:1]), *extra_own)
        self.template = target.template(emit.text(), feature, types, emit.where, main_own)
        self.named = {name: target.template(text, feature, types, emit.where, own or (*BUILT_IN, *extra_own))
                      for name, text in emit.named.items()}
        self.around = [(index, self.named[name]) for index, name in enumerate(AROUND) if name in self.named]
        # Whether each use has a number of its own, for the names in the lines that it puts before its statement.
        self.numbered = self.mutating or any(slot.name == "n" for index, each in self.around for slot in each.slots)
        self.includes = includes(written)
        # What a use of the feature needs in the sections of its file, like a helper function. A feature
        # that declares a function or a type puts its own forward declarations there instead, and one that a
        # virtual table is written from the lines for a function that the program doesn't use.
        declares = (any(each.has("declares") and each.takes in ("Function", "TypeName", "Field")
                        for each in feature.parameters)
                    or (isinstance(feature, Feature) and (any(feature.annotation(a) is not None for a in ACCESS)
                        or feature.kind in ("Declaration", "Member") and "declarations" in self.named)))
        self.needs = [] if declares or feature.table else [
            (name, self.named[name]) for name in target.sections if name in self.named]

    def suits(self, types: dict[str, Type], bound: Callable[[str], str]) -> bool:
        """Whether the template is for the types that the type parameters are bound to, and for how large they are."""
        return all(self.takes(each, types.get(bound(each))) for each in self.when) and all(
            layout.type_layout(types, bound(each))[0] > size for each, size in self.above.items())

    def takes(self, generic: str, type: Type | tuple[Type, ...] | None) -> bool:
        """Whether the template is for this type (or variadic pack of types) of a type parameter."""
        if not (groups := self.when.get(generic)):
            return True
        if isinstance(type, tuple):
            return any(self.takes(generic, each) for each in type)
        return type is not None and all(
            type.name in w or not type.categories.isdisjoint(w) or (type.reference_counted and COUNTED in w)
            for w in groups)


class Target:
    """A target's file, read once: its operators, its templates and its reserved names."""

    def __init__(self, language: Language, name: str, file: TargetFile, lazy: bool = False,
                 identifiers: set[str] | None = None):
        declaration = file.target
        self.language, self.name, self.partial = language, name, bool(declaration.all("partial"))
        ext = optional_only(declaration, "extends")
        self.extends = str(ext.values[0]) if ext is not None and ext.values else ""
        # Whether its programs can be for another system than this computer's, so that `cc` may not make them.
        self.foreign = bool(self.extends) and meta.default_of(file.target) != meta.system()
        self.stages, self.line_profiles = parse_flags(declaration)
        self.flags = self.flags_for("") or []
        self.reserved = [re.compile(text) for each in declaration.all("reserved") for text in each.texts()]
        self.separator = declaration.only("separator").text()
        entries = optional_only(declaration, "entries")
        self.entries = str(entries.values[0]) if entries is not None else ""
        probe = optional_only(declaration, "probe")
        self.probe, raw_ext = (probe.text(), probe.named.get("extension", "")) if probe is not None else ("", "")
        if raw_ext and not isinstance(raw_ext, str):
            raise LanguageError(f"{probe.where}: @probe `extension` must be a string")
        self.probe_ext = raw_ext or ""
        self.processor_probe = str(probe.named.get("processor", "")) if probe is not None else ""
        self.processors = [row.named["processor"] for row in declaration.all("predefined") if "processor" in row.named]
        fmt = optional_only(declaration, "format")
        if fmt is not None and not fmt.words():
            raise LanguageError(f"{fmt.where}: @format takes 'words' or 'bitstream'")
        self.format = next(iter(fmt.words())) if fmt is not None else ""
        if self.format and self.probe:
            raise LanguageError(f"{declaration.where}: {name} can't combine @format with @probe")
        self.has_cast = any("cast" in each.words() for each in declaration.all("unary"))
        # Two names joined by the separator must read one way, so no name has it or ends with a start of it.
        self.endings = [self.separator[:size] for size in range(1, len(self.separator))]
        self.unwritable = re.compile("|".join([re.escape(self.separator), *(
            re.escape(each) + r"(?!\w)" for each in self.endings)]), re.ASCII)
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
        self.scanner = re.compile("|".join([r'"(?:[^"\\]|\\.)*"', r"'(?:[^'\\]|\\.)*'", r"\w+",
                                            *map(re.escape, symbols), r"\S"]))
        self.identifiers: set[str] = set(identifiers) if identifiers is not None else set()
        layout = declaration.only("file")
        self.file, self.extension = Template(layout.text(), self), layout.named.get("extension", "")
        self.line_template = validate_line_template(layout, name) if not lazy else str(layout.named.get("line", ""))
        hdr = optional_only(declaration, "header")
        self.header = Template(hdr.text(), self) if hdr is not None else None
        if self.header is None:
            for group in file.templates.values():
                for decls in group.values():
                    for each in decls:
                        if includes(each):
                            raise LanguageError(f"{each.where}: {name} uses @include without @header")
        self.sections = [slot.name for slot in self.file.slots if slot.name not in LAYOUT]
        all_profs = {profile for _, profile in self.stages}
        self.profile_templates = frozenset(
            k[8:] for decls in file.templates["irreducible"].values() for each in decls
            if (em := optional_only(each, "emit")) is not None
            for k in em.named if k.startswith("profile_") and k[8:] in all_profs)
        cores = {feature.name: feature for feature in language.features
                 if feature.body is None and feature.kind not in (TYPE, "Function", "Arguments", *language.type_kinds)
                 and not feature.error}
        # Each core feature that calls a function: where the function and its arguments are among its parameters.
        self.calls = {name: (kinds.index("Function"), kinds.index("Arguments")) for name, kinds in (
            (name, [each.takes for each in feature.parameters]) for name, feature in cores.items())
            if "Arguments" in kinds}
        types, self.natives = file.templates["type"], file.templates["native"]
        self.types = {}  # each type's template, its headers, and what a file that uses it needs in each section
        for type in language.types:
            if type not in types or (types[type][0].all("partial") and not any(e.all("when") for e in types[type])):
                continue
            if not lazy and (bad := next((each for each in types[type] if each.all("when")), None)) is not None:
                raise LanguageError(f"{bad.where}: @when goes on a template of an irreducible feature or of a "
                                    f"generic type, and '{type}' is neither")
            emit = types[type][-1].only("emit")
            self.types[type] = emit, includes(types[type][-1]), [(name, emit.named[name])
                                                                      for name in self.sections if name in emit.named]
        # Each helper, and each that is written for a type, which the templates after it in the file can use.
        self.helpers: dict[str, list[Emit]] = {}
        self.type_helpers: dict[str, list[Emit]] = {}
        for helper, written in file.templates[HELPER].items():
            generics = written[0].generics
            if any(each.generics != generics for each in written) or len(generics) > 1:
                raise LanguageError(f"{written[0].where}: helper '{helper}' takes at most one type parameter")
            feature = Feature(helper, VALUE, None, generics, [], [], None, written[0].where)
            emits = self.templates(feature, written, OF_HELPER if generics else (COMPILED,))
            for each in emits:
                each.param = next(iter(generics), None)
            (self.type_helpers if generics else self.helpers)[helper] = emits
        self.supplies: dict[str, tuple] = {}  # each function that it supplies: its signature and its feature
        if not lazy:
            for each in (each for written in self.natives.values() for each in written if each.all("emit")):
                for text in (each.only("emit").text(), *each.only("emit").named.values()):
                    Template(text, self)  # reserves its names now, not when a program first calls the function
            for declared, tpls in (({**language.types, **language.generic}, types),
                                   (cores, file.templates["irreducible"])):
                if not self.partial:
                    for missing in sorted(set(declared) - set(tpls)):
                        raise LanguageError(f"{declaration.where}: {name} has no template for '{missing}'")
                for extra in sorted(set(tpls) - set(declared)):
                    raise LanguageError(f"{tpls[extra][0].where}: {name} has a template for '{extra}', which the "
                                        f"language doesn't declare")
            for decls in (types, file.templates["irreducible"]):
                for item, written in decls.items():
                    if any(e.all("partial") and (e.all("emit") or (not e.all("when") and len(written) > 1))
                           for e in written):
                        raise LanguageError(f"{written[0].where}: @partial on '{item}' stands alone without @emit")
        raw_emits = {name: (cores[name], w) for name, w in file.templates["irreducible"].items()
                     if not (w[0].all("partial") and not w[0].all("when"))}
        raw_generic = {name: (type, types[name], OF_TYPE) for name, type in language.generic.items()
                       if name in types and not (types[name][0].all("partial") and not types[name][0].all("when"))}
        if lazy:
            self.emits = LazyMap(raw_emits, self.templates)
            self.generic = LazyMap(raw_generic, self.templates)
        else:
            self.emits = {name: self.templates(*spec) for name, spec in raw_emits.items()}
            self.generic = {name: self.templates(*spec) for name, spec in raw_generic.items()}
            # A function that the target supplies is compiled when a program first calls it. Its words are reserved from
            # the start, so that the name of a variable doesn't depend on which was called before.
            for emit in (each for written in self.natives.values() for one in written for each in one.all("emit")):
                for text in (emit.text(), *emit.named.values()):
                    Template(text, self)
        self.escaped = byte_escapes(declaration, name, raw_emits)
        self.sized = [name for name, (_, written) in raw_emits.items() if any(
            each.number("above") for one in written for each in one.all("when"))]

    def flags_for(self, profile: str = "") -> list[str] | None:
        """Compiler flags for `profile` (or default when empty), or None if `profile` isn't declared."""
        if profile and all(profile != each for _, each in self.stages):
            return None
        return self.flags_of("compile", profile)

    def flags_of(self, stage: str, profile: str = "") -> list[str]:
        """What `@flags` says for one stage and one profile, or for the default one."""
        return [*self.stages.get((stage, "*"), ()), *self.stages.get((stage, profile or "default"), ())]

    def escape(self, text: str) -> str:
        """The UTF-8 bytes of `text`, escaped as the target's @escape says."""
        return "".join(self.escaped[byte] for byte in text.encode("utf-8"))

    def reserves(self, name: str) -> bool:
        """Whether a name is one of the target's reserved names, which it can't use as it is."""
        return any(each.fullmatch(name) for each in self.reserved)

    def supplied(self, function: dict) -> Feature | None:
        """A function that the target supplies, as a feature: its parameters are the function's,
        and its templates are the ones that the target's file has under the function's name. None
        if the file has none."""
        name = f"{function['module']}.{function['name']}"
        written = self.natives.get(name)
        signature = function["names"], function["parameters"], function["generics"]
        if written and self.supplies.get(name, (None,))[0] != signature:
            parameters = [Parameter(each, type, None, []) for each, type in zip(*signature[:2])]
            for parameter in parameters:
                parameter.takes = "value"
            generics = {generic.lstrip("$"): category for generic, category in signature[2].items()}
            feature = Feature(name, function["result"], None, generics, parameters, [], None, written[0].where)
            feature.language = self.language
            self.emits[name] = self.templates(feature, written)
            self.supplies[name] = signature, feature, bool(function.get("forbids"))
        return self.supplies[name][1] if written else None

    def templates(self, owner: Feature | Type, written: list[Declaration], own: tuple = ()) -> list[Emit]:
        """The templates of a core feature, or of a generic type: exact @when templates first, then
        category @when templates in the file's order, then the one for the rest."""
        def rank(decl: Declaration) -> tuple[int, int, int]:
            whens, mut = decl.all("when"), bool(decl.all("mutating"))
            if not whens and not mut:
                return (1, 0, 0)
            exact = sum(1 for w in whens if all(str(v) in self.language.types for v in w.values[1:]))
            return (0, -exact, -len(whens) - mut)

        made, ordered = [], sorted(written, key=rank)
        for at, each in reversed([*enumerate(ordered, 1)]):
            rest = next((later for later in ordered[at:] if later.all("emit") and each.narrows(later)), None)
            if rest is not None and each.all("emit"):
                each.only("emit").follow(rest.only("emit"))
        for each in ordered:
            made.append(Emit(self, owner, each, list(made), own))
        if (made[-1].when or made[-1].mutating) and not self.partial:
            raise LanguageError(f"{written[-1].where}: every template of '{owner.name}' has a @when, and one must "
                                f"be for the rest")
        skip = {*self.sections, *AROUND}
        if not made[-1].when and not made[-1].mutating:
            for each in made[:-1]:
                if not each.partial:
                    for key, tpl in made[-1].named.items():
                        if key not in skip:
                            each.named.setdefault(key, tpl)
        if isinstance(owner, Feature) and not made[-1].when:
            req = (("makeLocal", "declareBox", "makeParam", "makeOwned", "deref", "release", "envRead", "envField",
                    "envParam", "envInit", "envDrop", "plainField", "plainParam", "plainInit", "plainDrop")
                   if owner.generated == "cell" else ("staticDef", "heapDef", "heapPlainDef", "heapExpr")
                   if owner.callable == "statements"
                   else ("thunk",) if owner.callable in ("reference", "bound")
                   else ("load", "store", "release") if owner.weak and "Variable" in owner.declares else ())
            for key in req:
                if key not in made[-1].named:
                    raise LanguageError(f"{written[-1].where}: '{owner.name}' requires named template `{key}`")
        return made

    def template(self, text: str, feature: Feature, types: dict[str, list], where: str, more: tuple = ()) -> Template:
        """A core feature's template. Its slots can name only the feature's parameters and type
        parameters, and `{T.name}` needs every type that T can have there to have that template."""
        made = Template(text, self)
        for slot in made.slots:
            named = [*feature.generics, *(parameter.name for parameter in feature.parameters), *more]
            if slot.name == HELPER and slot.named not in self.helpers:
                raise LanguageError(f"{where}: there's no helper '{slot.named}' before '{feature.name}'")
            if slot.name not in [*named, HELPER] and not (
                    "<" in slot.name and self.language.typed(slot.name, feature.generics)):
                raise LanguageError(f"{where}: '{feature.name}' has no parameter or type parameter '{slot.name}'")
            if slot.named and slot.name == feature.variadic:
                if slot.named not in self.type_helpers:
                    raise LanguageError(f"{where}: there's no parameterized helper '{slot.named}' before "
                                        f"'{feature.name}'")
                continue
            if slot.named in ("before", "after") and isinstance(feature, Feature) and slot.name in feature.by_name:
                continue
            own = slot.named in (None, "", *WRITTEN, *self.type_helpers)
            for type in [] if own else types.get(slot.name, []):
                if type.name in self.types and slot.named not in self.types[type.name][0].named:
                    raise LanguageError(f"{where}: '{type.name}' has no `{slot.named}`, which '{feature.name}' uses")
        return made

    def emit(self, core: Core, types: dict[str, Type]) -> Emit:
        """The template to write a node with: the first that is for the node's types."""
        emits = self.emits.get(core.feature.name)
        if emits is None:
            raise CheckError(core.word, "E0143", f"target '{self.name}' doesn't support '{core.feature.label}'")
        if len(emits) == 1 and not emits[0].when and not emits[0].mutating and not emits[0].partial:
            return emits[0]
        is_mut = None
        for emit in emits:
            if emit.mutating:
                is_mut = layout.is_mutating(core) if is_mut is None else is_mut
            if (emit.mutating and not is_mut) or (
                    emit.when and not emit.suits(types, lambda each: core.resolve(each)[1])):
                continue
            if emit.partial:
                break
            return emit
        raise CheckError(core.word, "E0143",
                         f"target '{self.name}' doesn't support '{core.feature.label}' for these types")

    def by_address(self, types: dict[str, Type], type: str) -> Emit | None:
        """The template of a parameter of this type, if a function gets the address of its value."""
        return next((each for name in self.sized for each in self.emits[name]
                     if "address" in each.named and each.above and each.suits(types, lambda _: type)), None)

    def type_emit(self, type: Type, types: dict[str, Type], word: Word) -> Emit:
        """Resolves the Emit template for a user-declared or generic type, raising E0143 if unsupported."""
        emits, check = (), None
        if type.instance_of is None and type.shape is not None and type.feature in self.emits:
            f = self.language.by_name[type.feature]
            bound = {p.of: type if p.has("declares") else types.get((type.shape or {}).get("underlying"))
                     for p in f.parameters if p.of and (p.has("declares") or p.has("underlying"))}
            emits, check = self.emits[type.feature], lambda e: all(e.takes(g, bound.get(g, type)) for g in e.when)
        elif type.instance_of in self.generic:
            emits = self.generic[type.instance_of]
            check = lambda e: all(e.takes(g, tuple(types[x] for x in a) if isinstance(a, tuple) else types[a])
                                  for g in e.when for a in [type.arguments[g]])
        for emit in emits:
            if not emit.when or check(emit):
                if emit.partial:
                    break
                return emit
        raise CheckError(word, "E0143",
                         f"target '{self.name}' doesn't support type '{self.language.spell(type.name)}'")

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
                elif isinstance(before, str) and (before in self.unary or (self.has_cast and before == ")")):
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
                if self.has_cast and token == ")" and depth == 0 and after and (
                        after == "(" or ends(after)) and after not in (")", "]"):
                    precedence = max(precedence, self.unary_precedence)  # a cast: `(type)` before an operand
            elif depth == 0 and binary and token in self.binary and self.binary[token][0] >= precedence:
                precedence, operator = self.binary[token][0], token
            elif depth == 0 and not binary and token in self.unary:
                precedence = max(precedence, self.unary_precedence)
        return precedence, operator

    def symbol(self, module: str, name: str, types: list[str] | tuple = (), n: int = 0) -> str:
        """The name in the target of a function or type: its module's parts and its own, joined by
        the separator. Non-identifier operator names and overload numbers are encoded with a leading
        digit so they never collide with program identifiers on any target."""
        parts = [*map(encoded, module.split(".")), *map(encoded, name.split(".", 1))]
        parts += [f"0n{n}"] * bool(n) + ([str(len(types)), *map(self.identifier, types)] if types else [])
        return self.separator.join(parts)

    def identifier(self, type: str) -> str:
        """A type as part of a name in the target: its own parts, how many type arguments it has,
        and each of those the same way. No two types get the same one, since no part of a name is
        a number."""
        forbids, base = qualifiers(type)
        head, arguments = split(base)
        prefix = [f"0e{len(forbids)}", *map(encoded, sorted(forbids))] if forbids else []
        return self.separator.join([*prefix, *head.split("."), str(len(arguments)), *map(self.identifier, arguments)])

    def module(self, name: str, headers: list[str], sections: dict[str, list[str]], definitions: list[str]) -> str:
        """One module's file, by the target's @file layout."""
        inc = [self.header.fill(lambda slot: header) for header in headers] if self.header else []
        values = {"module": [name], "includes": inc, "definitions": definitions, **sections}
        text = self.file.fill(lambda slot: slot.separator.join(values[slot.name]) or slot.empty)
        return re.sub(r"\n{3,}", "\n\n", text)


def load(language: Language, name: str = "", lazy: bool = False, identifiers: set[str] | None = None) -> Target:
    """Selects and compiles one target of `language`: `name` if given, the sole target, or the unique @default target
    for this computer."""
    if not language.targets:
        raise LanguageError(f"{language.name}: no target declared")
    if name and name not in language.targets:
        raise LanguageError(f"{language.name}: unknown target '{name}'")
    defaults = meta.defaults({each: meta.default_of(file.target) for each, file in language.targets.items()})
    if not name and len(defaults) > 1:
        raise LanguageError(f"{language.name}: more than one target has @default for this computer")
    if not name and not defaults and len(language.targets) > 1:
        raise LanguageError(f"{language.name}: has {len(language.targets)} targets, and none has @default")
    chosen = name or [*defaults, *language.targets][0]
    return Target(language, chosen, language.targets[chosen], lazy, identifiers)
