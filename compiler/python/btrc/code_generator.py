"""The code generator: a checked declaration to the target's code, by filling the target's templates.

A target's file has a template for every type and every core feature: text with a slot for each of
the feature's parameters. Generating a declaration's code is filling its templates from the inside
out. templates.py reads the templates, and this file fills them. It knows no target.

The code generator does three things itself, so that no template has to:

    parentheses   an expression gets them only where the target would parse the text differently
                  without them, or where the target's compiler warns without them (@clarify)
    names         a variable keeps its name from the program, with a number after it when the
                  declaration already has a variable of that name or the name is reserved in the
                  target (@reserved, and every identifier the target's own templates use)
    layout        the lines that fill a slot keep the indent of the slot's line, and a line whose
                  slots are all empty is left out
"""

from __future__ import annotations

from . import flow_analysis
from .inference import Core
from .lexer import unescape
from .loader import HELPER, TYPE, VALUE, Type
from .reader import Feature, LanguageError, Parameter
from .symbol_table import Local, Types
from .templates import Slot, Target


def calls(parameter: Parameter) -> bool:
    """Whether a parameter names a function that its feature calls."""
    return parameter.takes == "Function" and not parameter.has("declares")


def owns(feature: Feature) -> bool:
    """Whether the value of a feature has a reference of its own, as a new object has: the feature
    calls a function for it, or keeps the reference that it retains in it."""
    return any(each.has("retains") or (calls(each) and each.of == feature.result) for each in feature.parameters)


def grouped(needs: dict[tuple[str, str], tuple[str, tuple[str, ...]] | None]) -> dict[str, list]:
    """What code needs in the sections of its file, by section."""
    found: dict[str, list] = {}
    for (name, text), meta in needs.items():
        found.setdefault(name, []).append([meta[0], list(meta[1]), text] if meta else text)
    return found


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
        self.loops = [(0, 0, False)]  # (scopes, statements, is_loop) at function, loop, and branch boundaries
        self.needs: dict[tuple[str, str], tuple[str, tuple[str, ...]] | None] = {}
        # The instances of generic functions that a virtual table has, each with the table's nodes for it.
        self.entries: dict[tuple, list[Core]] = {}
        self.temporaries = 0
        self.released = False  # whether the last {cleanup} had anything to release
        self.item_number = ""  # 0-based index of the current item while filling a repeating list slot

    def declaration(self, core: Core) -> tuple[str, dict, dict, list]:
        """A declaration's definition; its forward declarations, which are its lines for the
        sections of a file, with the headers and the other declarations that those lines need;
        what its definition needs in the sections of its own file, like a helper function; and the
        entries of its virtual table that are instances of generic functions. Each of those is the
        functions whose call can reach the entry, the entry's function, and the lines that the
        entry's node has for the sections of the file: see @generated(virtualTable)."""
        definition = self.emit(core)[0]
        entries = [[sorted({node.use for node in nodes}), use, {
            name: text for name in self.target.sections for text in [self.named(nodes[0], name)] if text}]
            for use, nodes in sorted(self.entries.items())]
        saved, self.includes, self.uses, self.needs = (self.includes, self.uses, self.needs), set(), set(), {}
        sections = {name: self.named(core, name) for name in self.target.sections}
        forward = {"sections": {name: text for name, text in sections.items() if text},
                   "includes": sorted(self.includes), "uses": sorted(self.uses), "needs": grouped(self.needs)}
        self.includes |= saved[0]
        self.uses |= saved[1]
        return definition, forward, grouped(saved[2]), entries

    def named(self, core: Core, name: str) -> str:
        """One of a node's named templates, filled: what the node puts in a section of the file, or
        what a template around it asks for with {parameter.name}. A node whose main template only
        passes one parameter through uses that parameter's named template."""
        feature = core.feature
        if feature.name not in self.target.emits:
            return ""
        emit = self.target.emit(core, self.types)
        template, main = emit.named.get(name), emit.template
        if template is not None:
            self.includes.update(emit.includes)
            if core.values is None:  # the type's own code uses this member
                self.uses.add(core.use)
            if (not feature.exits and name != "cleanup" and "cleanup" in emit.named
                    and any(feature.parameters[i].takes == "value" for s in template.slots
                            if (i := feature.by_name.get(s.name)) is not None)):
                self.statements.append(([], []))
                filled = {(s.name, s.named): self.slot(core, s)[0] for s in template.slots}
                before, after = self.statements.pop()
                chosen = emit.named["cleanup"] if before or after else template
                return chosen.fill(lambda s: s.separator.join(before if s.name == "before" else after)
                                   if s.name in ("before", "cleanup")
                                   else filled.get((s.name, s.named), "") if (s.name, s.named) in filled
                                   else self.slot(core, s)[0])
            return template.fill(lambda slot: self.slot(core, slot)[0])
        if core.values is None or not main.passthrough or main.slots[0].name in feature.generics:
            return ""
        inner = core.values[feature.by_name[main.slots[0].name]]
        return self.named(inner, name) if isinstance(inner, Core) else ""

    def emit(self, core: Core) -> tuple[str, int, str]:
        """A node's code, its precedence, and its operator."""
        if core.values is None:  # a member that is checked by itself: its code is generated with it
            return "", 0, ""
        called = self.target.calls.get(core.feature.name)
        if called and "names" in (core.values[called[0]] or ()):
            # Only a function that the target supplies has the names of its parameters in its
            # signature. A call of one is written as a node of its own: the function's template.
            function = core.values[called[0]]
            made = Core(self.target.supplied(function), list(core.values[called[1]]), core.word)
            made.types = {name.lstrip("$"): core.resolve(name)[1] for name in function["generics"]}
            core, made.type = made, core.type
        emit = self.target.emit(core, self.types)
        template, cleanup = emit.template, emit.named.get("cleanup") if core.feature.exits else None
        self.includes.update(emit.includes)
        if emit.needs:
            emit_deps = tuple(sorted({d for t in core.types.values()
                                      if isinstance(t, str) and (d := self.value_dep(t))}))
            emit_meta = ("", emit_deps) if emit_deps else None
            for name, needed in emit.needs:
                self.needs[name, needed.fill(lambda slot: self.slot(core, slot)[0])] = emit_meta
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
        scoped = core.feature.annotation("scope") is not None and bool(self.scopes)
        if scoped:
            self.scopes.append([])
        try:
            return template.fill(lambda slot: self.slot(core, slot)[0]), template.precedence, template.operator
        finally:
            if scoped:
                self.scopes.pop()

    def slot(self, core: Core, slot: Slot) -> tuple[str, int, str]:
        """What goes in one slot of a node's template."""
        feature = core.feature
        if slot.name == HELPER:
            return self.helper(slot.named), 0, ""
        if slot.name in feature.generics or "<" in slot.name:
            return self.type(core.resolve(slot.name)[1], slot.named), 0, ""
        index = feature.by_name.get(slot.name)
        if index is None:
            if slot.name == "n":
                return self.item_number, 0, ""
            if (lv := feature.annotation("leaves")) is not None:
                frame = (next(e for e in reversed(self.loops) if e[2]) if "loop" in lv.words() else self.loops[-1])
                lines = self.cleanup(frame[0], frame[1])
            elif (end := feature.annotation("ends")) is not None and not end.values and not end.named:
                lines = self.cleanup(0, 0)
            else:
                body = next((core.values[i] for i, p in enumerate(feature.parameters)
                             if p.takes == "code" and not p.has("binds")), [])
                lines = ([] if not self.scopes or flow_analysis.ends(body, "any")
                         else [self.release(local) for local in reversed(self.scopes[-1])])
            self.released = bool(lines)
            return slot.separator.join(lines), 0, ""
        parameter, value = feature.parameters[index], core.values[index]
        if not isinstance(value, list):
            if slot.named and isinstance(value, Core):
                return self.named(value, slot.named), 0, ""
            if not parameter.has("loop"):
                return self.value(core, parameter, value, slot)
            self.loops.append((len(self.scopes), len(self.statements), True))
            made = self.value(core, parameter, value, slot)
            self.loops.pop()
            return made
        scoped, code, texts = parameter.has("scope") or parameter.has("body"), parameter.takes == "code", []
        branch = feature.annotation("exhaustive") is not None and parameter.has("matches")
        if scoped:
            self.scopes.append([])
        if branch:
            self.loops.append((len(self.scopes), len(self.statements), False))
        for item_idx, each in enumerate(value):
            if code:
                self.statements.append(([], []))
            # One of a node's named templates, or one of a written type's.
            prev_num = self.item_number
            self.item_number = str(item_idx)
            text = self.named(each, slot.named) if slot.named and isinstance(each, Core) else self.value(
                core, parameter, each, slot)[0]
            self.item_number = prev_num
            if code:  # a statement: its temporaries are declared before it and released after it
                before, after = self.statements.pop()
                text = "\n".join([*before, text, *after]) if text else text
            texts.append(text)
        if branch:
            self.loops.pop()
        if scoped:  # the end of a scope releases its variables, last declared first
            locals = self.scopes.pop()
            texts += [] if flow_analysis.ends(value, "any") else [self.release(local) for local in reversed(locals)]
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
        if parameter.takes == "Function":  # an instance of a generic member has its types in its name
            own_fn = parameter.has("declares") or parameter.has("defaultValue")
            types = value.get("types", ()) if own_fn else [core.resolve(name)[1] for name in value.get("generics", {})]
            use = (value["module"], value.get("declared_in", value["name"]), value["n"], *types)
            if core.feature.table and types and len(core.use) > 3:
                self.entries.setdefault(use, []).append(core)
            elif not (own_fn and parameter.has("defaultValue")):
                self.uses.add(use)
            return self.target.symbol(value["module"], value["name"], types, value["n"]), 0, ""
        if parameter.takes == "Field":  # a field with a reserved name or dotted synthetic name uses the separator
            if "." in value.text:
                return self.target.separator.join(value.text.split(".")) + self.target.separator, 0, ""
            return value.text + self.target.separator * self.target.reserves(value.text), 0, ""
        if parameter.takes == "String":
            return self.target.escape(unescape(value.text)), 0, ""
        if not isinstance(value, Core):
            return value.text, 0, ""
        text, precedence, operator = self.emit(value)
        type = self.types[value.type] if value.type else None
        if type is not None and type.reference_counted and self.source(core) is core:
            source, stored = self.source(value), parameter.has("retains") or parameter.has("result")
            new = owns(source.feature)
            passed = core.feature.name in self.target.supplies or any(calls(each) for each in core.feature.parameters)
            from_field = (not new and passed and source.feature.annotation("assignable") is not None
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
        the two the same way. An object as a type that it inherits from is that object too."""
        feature, template = core.feature, self.target.emit(core, self.types).template
        if feature.cast or (template.passthrough and template.slots[0].name not in feature.generics):
            inner = core.values[0 if feature.cast else feature.by_name[template.slots[0].name]]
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
            emits = self.target.emits[type.feature]
            bound = {p.of: type if p.has("declares") else self.types.get((type.shape or {}).get("underlying"))
                     for f in self.target.language.features if f.name == type.feature for p in f.parameters
                     if p.of and (p.has("declares") or p.has("underlying"))}
            emit = next((each for each in emits[:-1] if all(each.takes(g, bound.get(g, type)) for g in each.when)),
                        emits[-1])
            symbol, template = self.symbol(type), emit.named.get(named or "type")
            self.uses.add((type.module, type.word, 0, *type.arguments.values()))
        else:  # an instance of a generic type: that type's templates for these type arguments
            emit = next(each for each in self.target.generic[type.instance_of]
                        if all(each.takes(g, tuple(self.types[e] for e in arg) if isinstance(arg, tuple)
                                          else self.types[arg])
                               for g in each.when for arg in [type.arguments[g]]))
            template, symbol = emit.named.get(named) if named else emit.template, self.target.identifier(name)
            if template is None and emit.template.passthrough and emit.template.slots[0].name in type.arguments:
                return self.type(type.arguments[emit.template.slots[0].name], named, value, number)  # like that type
        if template is None:
            raise LanguageError(f"{self.target.name}: '{emit.name}' has no `{named}`, which '{type.word}' needs")

        def fill(slot: Slot) -> str:
            if slot.name == HELPER:
                return self.helper(slot.named)
            if slot.name in type.arguments:
                arg = type.arguments[slot.name]
                if isinstance(arg, tuple):
                    items = [t for i, each in enumerate(arg) if (t := self.type_helper(slot.named, each, str(i)))]
                    joined = "".join(slot.separator + t for t in items) if slot.prefix else slot.separator.join(items)
                    return joined or slot.empty
                return self.type(arg, slot.named)
            return {"value": value, "n": number}.get(slot.name, symbol)

        text = template.fill(fill)
        self.includes.update(emit.includes)
        meta = (symbol, tuple(self.type_deps(type))) if type.instance_of else None
        for section, needed in emit.needs if type.instance_of else []:
            self.needs[section, needed.fill(fill)] = meta
        return text

    def value_dep(self, name: str) -> str | None:
        """Symbol of a non-heap type whose layout/helpers must precede anything containing it by value."""
        found = self.types.lookup(name)
        if found is None or found.heap or found.native:
            return None
        if found.instance_of is not None:
            return self.target.identifier(found.name)
        return self.symbol(found) if found.shape is not None else None

    def type_deps(self, type: Type) -> list[str]:
        """Symbols whose layouts/helpers must precede `type`'s own layout/helpers."""
        deps: set[str] = set()
        if type.instance_of is not None:
            for arg in type.arguments.values():
                for each in (arg if isinstance(arg, tuple) else (arg,)):
                    if dep := self.value_dep(each):
                        deps.add(dep)
        elif type.shape is not None:
            if type.extends and (parent := self.types.get(type.extends)) is not None:
                deps.add(self.symbol(parent))
            skip = type.shape.get("variants") or ()
            deps.update(dep for fname, (ft, *_) in type.fields.items()
                        if fname not in skip and (dep := self.value_dep(ft)))
            if not type.heap:
                deps.update(dep for fns in type.functions.values() for fn in fns if "tag" in fn
                            for param in fn["parameters"] if (dep := self.value_dep(type.of(param))))
        return sorted(deps)

    def type_helper(self, name: str | None, type_name: str, number: str) -> str:
        """Fills a parameterized helper template (or the plain type if `name` is None) for one variadic element."""
        if name is None:
            return self.type(type_name, None)
        found = self.types[type_name]
        emit = next(each for each in self.target.helpers[name] if all(each.takes(g, found) for g in each.when))
        self.includes.update(emit.includes)

        def fill(slot: Slot) -> str:
            if slot.name == HELPER:
                return self.helper(slot.named)
            if slot.name == emit.param:
                return self.type(type_name, slot.named)
            return number

        for section, needed in emit.needs:
            self.needs[section, needed.fill(fill)] = None
        return emit.template.fill(fill)

    def helper(self, name: str) -> str:
        """A helper's code. What the helper has for the sections of a file goes there once, after
        what the helpers that it uses have."""
        emit = self.target.helpers[name][-1]
        self.includes.update(emit.includes)
        for section, needed in emit.needs:
            self.needs[section, needed.fill(lambda slot: self.helper(slot.named))] = None
        return emit.template.fill(lambda slot: self.helper(slot.named))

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
            reserved = local.text in self.target.identifiers or self.target.reserves(local.text)
            local.emitted = local.text if count == 1 and not reserved else f"{local.text}{self.target.separator}{count}"
        return local.emitted
