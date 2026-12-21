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

from . import closure_emit, flow_analysis, ownership
from .inference import Core
from .lexer import unescape
from .loader import HELPER, TYPE, VALUE, Type
from .reader import Feature, LanguageError, Parameter
from .symbol_table import Local, Types
from .templates import Slot, Target
from .unwind import Control


def calls(parameter: Parameter) -> bool:
    """Whether a parameter names a function that its feature calls."""
    return parameter.takes == "Function" and not parameter.has("declares")


def owns(feature: Feature) -> bool:
    """Whether the value of a feature has a reference of its own, as a new object has: the feature
    calls a function for it, has @retains, or keeps the reference that it retains in it."""
    return feature.owns_result or any(
        each.has("retains") or (calls(each) and each.of == feature.result) for each in feature.parameters)


def grouped(needs: dict[tuple[str, str], tuple[str, tuple[str, ...]] | None]) -> dict[str, list]:
    """What code needs in the sections of its file, by section."""
    found: dict[str, list] = {}
    for (name, text), meta in needs.items():
        found.setdefault(name, []).append([meta[0], list(meta[1]), text] if meta else text)
    return found


class Writer(Control):
    """Generates the code of one declaration. It tracks the names it gave the declaration's
    variables, the headers the code needs, the other declarations the code uses, and the references
    the function has to release at each point."""

    def __init__(self, target: Target, types: Types, enclosing: str = "",
                 borrowed: frozenset[Local] = frozenset()):
        self.target, self.types, self.enclosing = target, types, enclosing
        self.borrowed_locals = borrowed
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
        self.return_type: str | None = None  # current function's non-void return type for error/contract unwinding
        self.hoisted: set[int] = set()  # ids of Core nodes hoisted into `before` with their own `after` release
        self.handlers: list[dict] = []  # stack of active `@handles` (`try`/`catch`/`finally`) frames
        self.preconditions: list[Core] = []  # queued `@contract(precondition)` wrappers for the current body
        self.postconditions: list[Core] = []  # queued `@contract(postcondition)` wrappers for the current body
        self.pre_done = False  # True once `{preconditions}` was emitted explicitly before `@body`
        self.pending_locals: list[Local] = []  # RC locals declared by the current statement, active after it runs
        self.defer_locals = False  # True while emitting a statement with a value initializer
        self.closures: list[str] = []  # hoisted closure definitions emitted before enclosing definition/inline helper
        self.closure_count = 0
        self.env_map: dict[Local, str] = {}  # captured locals inside a closure body -> env access expression
        self.boxed_active: set[Local] = set()  # boxed locals currently accessed via cell dereference
        self.raw_cell = False  # True when reading a boxed local's raw cell pointer for capture passing
        self.fn_params: list[Local] = []  # parameters of the enclosing function/constructor for entry boxing
        self.saved_emitted: dict[Local, str] = {}  # original parameter emitted names before entry boxing
        self.fn_enter: list[str] = []  # effect entry hooks (e.g. @realtime depth enter) for current body
        self.fn_leave: list[str] = []  # effect exit hooks (e.g. @realtime depth leave) for current body
        self.fn_entered = False  # True once `fn_enter` has been emitted for the current body
        self.in_inline = False  # True while emitting an `@inline` helper body
        self.in_weak = False  # True while emitting a direct weak field/assignment initializer
        self.skip_weak_id = 0  # id of the weak lvalue Core currently being emitted without weakLoad

    def declaration(self, core: Core) -> tuple[str, dict, dict, list]:
        """A declaration's definition; its forward declarations, which are its lines for the
        sections of a file, with the headers and the other declarations that those lines need;
        what its definition needs in the sections of its own file, like a helper function; and the
        entries of its virtual table that are instances of generic functions. Each of those is the
        functions whose call can reach the entry, the entry's function, and the lines that the
        entry's node has for the sections of the file: see @generated(virtualTable)."""
        definition = closure_emit.prepend_closures(self, self.emit(core)[0])
        entries = [[sorted({node.use for node in nodes}), use, {
            name: text for name in self.target.sections for text in [self.named(nodes[0], name)] if text}]
            for use, nodes in sorted(self.entries.items())]
        saved, self.includes, self.uses, self.needs = (self.includes, self.uses, self.needs), set(), set(), {}
        self.temporaries, self.pre_done = 0, False
        self.hoisted.clear()
        self.boxed_active.clear()
        sections = {}
        for name in self.target.sections:
            self.counts.clear()
            self.fn_enter.clear()
            self.fn_leave.clear()
            sections[name] = closure_emit.prepend_closures(self, self.named(core, name))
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
        if feature.contract and core not in (self.preconditions if feature.contract == "precondition"
                                             else self.postconditions):
            (self.preconditions if feature.contract == "precondition" else self.postconditions).append(core)
        self.queue_effect_hooks(core)
        emit = self.target.emit(core, self.types)
        template, main = emit.named.get(name), emit.template
        if template is not None:
            if core.values and (boxed := closure_emit.emit_boxed_bind(self, core, name, template)) is not None:
                return boxed
            self.includes.update(emit.includes)
            if core.values is None:  # the type's own code uses this member
                self.uses.add(core.use)
            saved_ret, saved_params, saved_weak = self.return_type, self.fn_params, self.in_weak
            saved_hooks = (self.fn_entered, self.in_inline)
            self.in_inline = self.in_inline or name == "inlineHelpers"
            if feature.weak:
                self.in_weak = True
            is_fn = bool(core.values and "Function" in feature.declares
                         and any(p.has("body") for p in feature.parameters))
            self.return_type, self.fn_params = self.body_return_type(core, name), self.declared_params(core)
            saved_emitted = {p: p.emitted for p in self.fn_params if p.boxed} if is_fn else {}
            try:
                clean_key = f"{name}Cleanup" if f"{name}Cleanup" in emit.named else "cleanup"
                if (not feature.exits and name != "cleanup" and clean_key in emit.named
                        and any(feature.parameters[i].takes == "value" for s in template.slots
                                if (i := feature.by_name.get(s.name)) is not None)):
                    self.statements.append(([], []))
                    filled = {(s.name, s.named): self.slot(core, s)[0] for s in template.slots}
                    before, after = self.statements.pop()
                    chosen = emit.named[clean_key] if before or after else template
                    return chosen.fill(lambda s: s.separator.join(before if s.name == "before" else after)
                                       if s.name in ("before", "cleanup")
                                       else filled.get((s.name, s.named), "") if (s.name, s.named) in filled
                                       else self.slot(core, s)[0])
                return template.fill(lambda slot: self.slot(core, slot)[0])
            finally:
                for p, old in saved_emitted.items():
                    p.emitted = old
                    self.boxed_active.discard(p)
                self.return_type, self.fn_params, self.in_weak = saved_ret, saved_params, saved_weak
                self.fn_entered, self.in_inline = saved_hooks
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
        if core.feature.contract:
            bucket = self.preconditions if core.feature.contract == "precondition" else self.postconditions
            if core not in bucket:
                bucket.append(core)
        self.queue_effect_hooks(core)
        if core.feature.callable in ("statements", "reference", "bound"):
            return closure_emit.emit_callable(self, core, emit)
        if core.feature.kind != VALUE and (boxed := closure_emit.emit_boxed_stmt(self, core, emit)) is not None:
            return boxed
        if core.feature.assigns and ownership.is_weak_expr(self.types, core.values[core.feature.assigns[0][0]]):
            return ownership.emit_weak_assign(self, core)
        if core.feature.handles is not None:
            return self.emit_handles(core, emit)
        if "hoisted" in emit.named and (core.feature.condition is not None or core.feature.loops):
            return self.emit_hoisted(core, emit)
        if emit.needs:
            emit_deps = tuple(sorted({d for t in core.types.values()
                                      if isinstance(t, str) and (d := self.value_dep(t))}))
            emit_meta = ("", emit_deps) if emit_deps else None
            for name, needed in emit.needs:
                self.needs[name, needed.fill(lambda slot: self.slot(core, slot)[0])] = emit_meta
        for index, around in emit.around:  # a line before the statement that the node is in, or one after it
            self.statements[-1][index].append(around.fill(lambda slot: self.slot(core, slot)[0]))
        if core.feature.exits:
            if core.feature.annotation("leaves") is not None and (left := self.emit_leave(core)) is not None:
                return left
            err = self.target.language.error_effect
            if (core.feature.annotation("ends") is not None and not (err and err in core.feature.effects)
                    and (ret := self.emit_return(core, emit)) is not None):
                return ret
        if cleanup is not None:  # evaluate slots once, then pick cleanup or plain exit template
            filled = {(s.name, s.named): self.slot(core, s)[0] for s in template.slots}
            text = cleanup.fill(lambda s: filled[(s.name, s.named)] if (s.name, s.named) in filled
                                else self.slot(core, s)[0])
            if self.released:
                return text, 0, ""
            return template.fill(lambda s: filled[(s.name, s.named)]), template.precedence, template.operator
        if template.passthrough:
            return ownership.maybe_weak_load(self, core, self.slot(core, template.slots[0]))
        saved_ret, saved_params, prev_saved = self.return_type, self.fn_params, self.saved_emitted
        is_fn = bool(core.values and "Function" in core.feature.declares
                     and any(p.has("body") for p in core.feature.parameters))
        self.return_type = self.body_return_type(core)
        self.fn_params = self.declared_params(core)
        saved_emitted: dict[Local, str] = {}
        if is_fn:
            self.saved_emitted = saved_emitted
        ctor_box = core.feature.annotation("constructor") is not None and any(p.boxed for p in self.fn_params)
        scoped = (core.feature.scoped and bool(self.scopes)) or ctor_box
        prev_defer = self.defer_locals
        if core.feature.kind != VALUE:
            self.defer_locals = not core.feature.scoped and any(p.takes == "value" for p in core.feature.parameters)
        if scoped:
            self.scopes.append([])
        try:
            text = template.fill(lambda slot: self.slot(core, slot)[0])
            if id(core) != self.skip_weak_id and not self.raw_cell and ownership.is_weak_expr(self.types, core):
                return ownership.maybe_weak_load(self, core, (text, template.precedence, template.operator))
            if self.throws(core):
                return self.hoist_call(core, text)
            return text, template.precedence, template.operator
        finally:
            for p, old in saved_emitted.items():
                p.emitted = old
                self.boxed_active.discard(p)
            self.return_type, self.fn_params, self.defer_locals, self.saved_emitted = (
                saved_ret, saved_params, prev_defer, prev_saved)
            if scoped:
                self.scopes.pop()

    def slot(self, core: Core, slot: Slot) -> tuple[str, int, str]:
        """What goes in one slot of a node's template."""
        feature = core.feature
        if slot.name == HELPER:
            return self.helper(slot.named), 0, ""
        if slot.name in core.packs:
            items = [t for i, p in enumerate(core.packs[slot.name])
                     if (t := self.type_helper(slot.named, core.resolve(p)[1], str(i)))]
            joined = "".join(slot.separator + t for t in items) if slot.prefix else slot.separator.join(items)
            return joined or slot.empty, 0, ""
        if slot.name in feature.generics or "<" in slot.name:
            return self.type(core.resolve(slot.name)[1], slot.named), 0, ""
        index = feature.by_name.get(slot.name)
        if index is None:
            if slot.name == "n":
                return self.item_number, 0, ""
            if slot.name == "visit":
                return self.visit_slot(core), 0, ""
            if slot.name == "unwind":
                return slot.separator.join(self.unwind(core.feature.exits)), 0, ""
            if slot.name == "preconditions":
                self.pre_done = True
                boxed = closure_emit.box_params(self, self.fn_params) if self.scopes else []
                return slot.separator.join([*boxed, *self.emit_contracts(self.preconditions)]), 0, ""
            return self.cleanup_slot(core, slot), 0, ""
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
        if parameter.has("body") and self.fn_params:
            texts += closure_emit.box_params(self, self.fn_params)
        saved_hook_state = self.enter_body_hooks(value, texts) if parameter.has("body") else None
        if parameter.has("body") and self.preconditions and not self.pre_done:
            texts += self.emit_contracts(self.preconditions)
        if branch:
            self.loops.append((len(self.scopes), len(self.statements), False))
        is_stmt = code and slot.named is None and not parameter.has("binds")
        for item_idx, each in enumerate(value):
            if is_stmt:
                self.statements.append(([], []))
            # One of a node's named templates, or one of a written type's.
            prev_num = self.item_number
            self.item_number = str(item_idx)
            text = self.named(each, slot.named) if slot.named and isinstance(each, Core) else self.value(
                core, parameter, each, slot)[0]
            self.item_number = prev_num
            if is_stmt:  # a statement: its temporaries are declared before it and released after it
                before, after = self.statements.pop()
                text = "\n".join([*before, text, *after]) if text else text
                if self.pending_locals and self.scopes:
                    self.scopes[-1].extend(self.pending_locals)
                    self.pending_locals.clear()
            texts.append(text)
        if branch:
            self.loops.pop()
        if parameter.has("body") and self.postconditions and self.return_type is None and not flow_analysis.ends(value):
            texts += self.emit_contracts(self.postconditions)
        if scoped:  # the end of a scope releases its variables, last declared first
            locals = self.scopes.pop()
            if not flow_analysis.ends(value, "any"):
                texts += [self.release(local) for local in reversed(locals)]
                if parameter.has("body") and self.fn_leave and self.fn_entered:
                    texts += list(reversed(self.fn_leave))
        if saved_hook_state is not None:
            self.fn_entered, self.fn_leave[:] = saved_hook_state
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
            owned = (self.scopes and not value.borrowed and value not in self.borrowed_locals
                     and (self.types[value.type].reference_counted or value.boxed))
            if (parameter.has("declares") and owned and core.feature.kind != VALUE
                    and value not in self.scopes[-1] and value not in self.pending_locals):
                (self.pending_locals if self.defer_locals else self.scopes[-1]).append(value)
            text = self.local(value)
            if (not parameter.has("declares") and value.boxed and not value.weak
                    and self.types[value.type].reference_counted
                    and any(calls(each) for each in core.feature.parameters)):
                return self.hold_temp(value.type, text, True), 1, ""
            return text, 0, ""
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
        saved_weak, self.in_weak = self.in_weak, False
        text, precedence, operator = self.emit(value)
        self.in_weak = saved_weak
        type = self.types[value.type] if value.type else None
        tpl = self.target.emit(core, self.types).template
        is_pass = core.feature.cast or (tpl.passthrough and tpl.slots[0].name == parameter.name)
        if type is not None and type.reference_counted and not is_pass:
            borrow_decl = (core.feature.kind != VALUE and any(
                p.has("declares") and isinstance(v, Local) and v in self.borrowed_locals
                for p, v in zip(core.feature.parameters, core.values)))
            source, stored = self.source(value), (not self.in_weak and not borrow_decl) and (
                parameter.has("retains") or parameter.has("result"))
            hoisted = id(source) in self.hoisted
            static_fn = source.feature.callable == "statements" and not source.closure["captures"]
            new = False if (hoisted or static_fn) else (
                owns(source.feature) or ownership.is_weak_expr(self.types, source))
            passed = (core.feature.name in self.target.supplies or core.feature.callable == "apply"
                      or any(calls(each) for each in core.feature.parameters))
            boxed_recv = (core.feature.annotation("assignable") is not None
                          and any(isinstance(each, Local) and each.boxed for each in source.values))
            from_field = (not hoisted and not new and (boxed_recv or (
                passed and source.feature.annotation("assignable") is not None
                and not any(isinstance(each, Local) and not each.boxed for each in source.values))))
            if stored and not new and source.feature.parameters:  # what takes nothing, like `null`, has no reference
                text, precedence, operator = self.type(type.name, "retain", text), 1, ""
            elif not stored and (new or from_field):
                text, precedence, operator = self.hold_temp(type.name, text, from_field), 1, ""
        binary, family = self.target.binary, self.target.binary[operator][1] if operator else None
        clarified = any((binary[beside][1], family) in self.target.clarify
                        and not (beside == operator and binary[operator][3]) for beside in slot.beside)
        glued = slot.glue and text.startswith(slot.glue[-1])
        if value.feature.kind == VALUE and (precedence > slot.limit or clarified or glued):
            return f"({text})", 0, ""
        return text, precedence, operator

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
        if type.base_type is not None:
            return self.type(type.base_type, named, value, number)
        if type.instance_of is None:  # a type that a program declares: the templates of the feature that declares it
            emits = self.target.emits[type.feature]
            f = self.target.language.by_name[type.feature]
            bound = {p.of: type if p.has("declares") else self.types.get((type.shape or {}).get("underlying"))
                     for p in f.parameters if p.of and (p.has("declares") or p.has("underlying"))}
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

    def local(self, local: Local) -> str:
        return closure_emit.emit_local(self, local)
