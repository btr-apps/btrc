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

import contextlib
import hashlib

from . import closure_emit, exclusive, flow_analysis, layout, loop_reads, ownership, rules, workgroups
from .inference import Core
from .lexer import unescape
from .loader import HELPER, TYPE, VALUE
from .reader import Parameter
from .releases import called as called_function, is_weak_expr, owns
from .symbol_table import CheckError, Local, Types
from .templates import Slot, Target
from .type_text import float_bits
from .unwind import Control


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
                 borrowed: frozenset[Local] = frozenset(), emit_lines: bool = False, profile_tpl: str = "",
                 own: dict | None = None):
        self.target, self.types, self.enclosing = target, types, enclosing
        self.borrowed_locals, self.emit_lines, self.profile_tpl = borrowed, emit_lines, profile_tpl
        self.includes, self.uses, self.needs, self.entries = set(), set(), {}, {}
        self.released, self.item_number, self.closures, self.closure_count = False, "", [], 0
        self.in_inline, self.in_weak, self.own, self.placed = False, False, own or {}, True
        self.skip_weak, self.current_word, self.struct_info = None, None, None
        self.only_called: frozenset[Local] = frozenset()  # the parameters that it only calls
        # What exclusive.taken finds, the parameters that own their object, and what let_go empties for the next node.
        self.taken, self.owned, self.gave = set(), [], []
        self.lent: dict[Core, str] = {}  # what says for a lambda whether it can stay in this frame
        self.reached: dict[Core, set[tuple]] | None = None  # what each node calls, if that can't change while it runs
        self.asks: set[str] = set()
        self.lasting: dict[Core, str] = {}  # the value of a temporary, and what says whether it needs no reference
        # What makes it throw: functions of its file, or ("", 0). A build with lines can be a live patch, which can.
        self.fails: set[tuple[str, int]] = {("", 0)} if emit_lines or profile_tpl else set()
        self.begin()

    def begin(self) -> None:
        """Starts a function, which has its own names, scopes, handlers and contracts."""
        self.counts, self.scopes, self.statements, self.loops = {}, [], [([], [])], [(0, 0, False)]
        self.return_type, self.temporaries, self.hoisted, self.handlers = None, 0, {}, []
        self.places: dict[int, str] = {}  # where a value is made that has a template for that, by its node
        self.kept: dict[Core, tuple] = {}  # what a node is after the lines that it has put before a statement
        self.preconditions, self.postconditions, self.pre_done = [], [], False
        self.whole: dict[Core, str] = {}  # what follows the statements of a constructor that set the last field
        self.pending_locals, self.defer_locals, self.env_map, self.boxed_active = [], False, {}, set()
        self.renamed: set[Local] = set()  # variables that are another name for a place
        self.following: dict[Core, tuple[list, int]] = {}  # the block of a statement, and where the next one is in it
        self.fn_params, self.saved_emitted, self.fn_hooks, self.fn_leave, self.fn_first = [], {}, [], [], "enter"
        self.by_value: list[Local] = []  # a closure's parameters, which are values even if they are large
        self.failing, self.copies, self.held, self.moved = False, {}, {}, None

    @contextlib.contextmanager
    def within(self, core: Core, name: str | None = None):
        """What a node or its named template sets while it is written is as it was before when it ends."""
        saved = (self.return_type, self.fn_params, self.in_weak, self.in_inline, self.failing, self.scopes,
                 self.current_word, self.struct_info, self.saved_emitted, self.defer_locals, self.item_number)
        self.return_type, self.fn_params = self.body_return_type(core, name), self.declared_params(core)
        self.current_word, self.struct_info = core.word, layout.struct_info_for(self, core)
        own = {}
        if core.values and "Function" in core.feature.declares and any(p.has("body") for p in core.feature.parameters):
            own, self.saved_emitted = {p: p.emitted for p in self.fn_params}, {}
        yield
        for p, old in own.items():
            p.emitted = old
            self.boxed_active.discard(p)
        (self.return_type, self.fn_params, self.in_weak, self.in_inline, self.failing, self.scopes,
         self.current_word, self.struct_info, self.saved_emitted, self.defer_locals, self.item_number) = saved

    def nested(self) -> "Writer":
        """The writer of a closure, which is a function of its own in the same declaration."""
        inner = Writer(self.target, self.types, self.enclosing, self.borrowed_locals, self.emit_lines, self.profile_tpl,
                       self.own)
        inner.includes, inner.uses, inner.needs, inner.entries = self.includes, self.uses, self.needs, self.entries
        inner.closures, inner.closure_count, inner.placed = self.closures, self.closure_count, self.placed
        inner.reached, inner.asks, inner.taken = self.reached, self.asks, self.taken
        inner.in_weak, inner.current_word = self.in_weak, self.current_word
        return inner

    def finish_section(self, core: Core, text: str) -> str:
        """A section of the file, after the functions of its closures. It has no surrounding statement to carry an
        expression's extra lines."""
        if any(self.statements[0]):
            self.cannot_hoist(core)
        made, self.closures[:] = [*self.closures, text], []
        return "\n\n".join(filter(None, made))

    def cannot_hoist(self, core: Core) -> None:
        raise CheckError(core.word, "E0143", f"target '{self.target.name}' doesn't support "
                         f"'{core.feature.label}' with hoisted expressions")

    def declaration(self, core: Core) -> tuple[str, dict, dict, list]:
        """A declaration's definition; its forward declarations, which are its lines for the
        sections of a file, with the headers and the other declarations that those lines need;
        what its definition needs in the sections of its own file, like a helper function; and the
        entries of its virtual table that are instances of generic functions. Each of those is the
        functions whose call can reach the entry, the entry's function, and the lines that the
        entry's node has for the sections of the file: see @synthesized(virtualTable)."""
        definition = self.finish_section(core, self.emit(core)[0])
        self.emit_lines = self.placed = False
        entries = [[sorted({node.use for node in nodes}), use, {
            name: text for name in self.target.sections for text in [self.named(nodes[0], name)] if text}]
            for use, nodes in sorted(self.entries.items())]
        saved = self.includes, self.uses, self.needs
        forward = self.apart(core, self.target.sections)
        uses = self.includes, self.uses
        if "exported" in self.own:
            self.enclosing, _ = self.own["exported"]
            forward["exported"] = self.apart(core, ["inlinePrototype", "inlineWrapper"])
        self.includes, self.uses = saved[0] | uses[0], saved[1] | uses[1]
        return definition, forward, grouped(saved[2]), entries

    def apart(self, core: Core, names: list[str]) -> dict:
        """Some of a declaration's named templates, with the headers and the other declarations that they need."""
        self.includes, self.uses, self.needs, sections = set(), set(), {}, {}
        for name in names:
            self.begin()
            sections[name] = self.finish_section(core, self.named(core, name))
        return {"sections": {name: text for name, text in sections.items() if text},
                "includes": sorted(self.includes), "uses": sorted(self.uses), "needs": grouped(self.needs)}

    def named(self, core: Core, name: str) -> str:
        """One of a node's named templates, filled: what the node puts in a section of the file, or
        what a template around it asks for with {parameter.name}. A node whose main template only
        passes one parameter through uses that parameter's named template."""
        feature = core.feature
        if feature.name not in self.target.emits:
            if core.values is not None and self.target.partial:
                raise CheckError(core.word, "E0143", f"target '{self.target.name}' doesn't support '{feature.label}'")
            return ""
        self.queue_hooks(core)
        emit = self.target.emit(core, self.types)
        if name.startswith("inline") and self.target.language.error_effect not in self.own.get("forbids", ()):
            name = name.replace("inline", "failing") if name.replace("inline", "failing") in emit.named else name
        template, main = closure_emit.chosen(self, core, emit, name), emit.template
        if template is not None:
            with self.within(core, name):
                ownership.place(self, core, emit)
                if core.values and (boxed := closure_emit.emit_boxed_bind(self, core, name, template)) is not None:
                    return boxed
                self.includes.update(emit.includes)
                if core.values is None:  # the type's own code uses this member
                    self.uses.add(core.use)
                self.failing = self.failing or name == "failingHelpers"
                self.in_inline = self.in_inline or self.failing or name == "inlineHelpers"
                self.in_weak = self.in_weak or feature.weak
                clean_key = f"{name}Cleanup" if f"{name}Cleanup" in emit.named else "cleanup"
                value = next((core.values[i] for s in template.slots if (i := feature.by_name.get(
                    s.name)) is not None and feature.parameters[i].takes == "value"), None)
                if value is not None and not feature.exits and name != "cleanup" and (
                        clean_key in emit.named or len(self.statements) == 1):
                    self.statements.append(([], []))
                    once = self.once(core, template)
                    before, after = self.statement()
                    if (before or after) and clean_key not in emit.named:
                        self.cannot_hoist(core)
                    lines = {"before": before, "cleanup": after}
                    text = (emit.named[clean_key] if before or after else template).fill(
                        lambda s: s.separator.join(lines[s.name]) if s.name in lines else once(s))
                    return self.on_line(value, text) if "Field" in feature.declares or feature.default_value else text
                text = template.fill(lambda slot: self.slot(core, slot)[0])
                return text if text or name != "init" else self.emit(core)[0]  # the node's own text is data
        if name in ("init", "written"):  # a place without a form of its own is written as it is read
            return layout.emit_init(self, core) if name == "init" else self.emit(core)[0]
        if core.values is None or not main.passthrough or main.slots[0].name in feature.generics:
            return ""
        inner = core.values[feature.by_name[main.slots[0].name]]
        return self.named(inner, name) if isinstance(inner, Core) else ""

    def emit(self, core: Core) -> tuple[str, int, str]:
        """A node's code, its precedence, and its operator. `a[next()] += 1` reads the place that it assigns to:
        what that place needs before the statement is there once."""
        if core.values is None:  # a member that is checked by itself: its code is generated with it
            return "", 0, ""
        kept, before = self.kept.get(core), self.statements[-1][0] if self.statements else []
        if kept is not None and any(each[0] is kept[0] for each in self.statements):
            return kept[1]
        prev_word, self.current_word, lines = self.current_word, core.word, len(before)
        made = self.emit_core(core)
        self.current_word = prev_word
        if len(before) > lines and core.feature.annotation("lvalue") is None:
            self.kept[core] = before, made
        return made

    def emit_core(self, core: Core) -> tuple[str, int, str]:
        core = self.held.get(core, core)
        if (first := ownership.first(self, core)) is not None:
            return ownership.hold(self, core, *first)
        called = self.target.calls.get(core.feature.name)
        if called:
            closure_emit.lend(self, core, called)
        if called and "names" in (core.values[called[0]] or ()):
            # Only a function that the target supplies has the names of its parameters in its
            # signature. A call of one is written as a node of its own: the function's template.
            function = core.values[called[0]]
            made = Core(self.target.supplied(function), list(core.values[called[1]]), core.word)
            made.types = {name.lstrip("$"): core.resolve(name)[1] for name in function["generics"]}
            core, made.type = made, core.type
        elif called and (lit := layout.emit_const_ctor(self, core, called)) is not None:
            return lit, 0, ""
        if core.feature.otherwise and not core.checked:
            raise AssertionError(f"nothing checked the index of '{core.feature.name}'")
        emit = self.target.emits[core.feature.name][-1] if not self.lasting.keys().isdisjoint(
            each for each in core.values if isinstance(each, Core)) else self.target.emit(core, self.types)
        template = closure_emit.chosen(self, core, emit)
        throws, function = self.throws(core), called_function(core)
        if flags := throws and "failing" in emit.named and function.get("inline") and not (
                function.get("virtual") or function.get("constructor")):
            template = emit.named["failing"]
        template = emit.named["into"] if id(core) in self.places else template
        cleanup = emit.named.get("cleanup") if core.feature.exits else None
        self.includes.update(emit.includes)
        self.queue_hooks(core)
        if core.feature.callable in ("statements", "reference", "bound"):
            return closure_emit.emit_callable(self, core, emit)
        if core.feature.kind != VALUE and (boxed := closure_emit.emit_boxed_stmt(self, core, emit)) is not None:
            return boxed
        if core.feature.assigns and is_weak_expr(self.types, core.values[core.feature.assigns[0][0]]):
            return ownership.emit_weak_assign(self, core)
        if "shared" in emit.named and ownership.place_owner(self, core.values[core.feature.assigns[0][0]]):
            template = emit.named["shared"]
        if core.feature.handles is not None:
            return self.emit_handles(core, emit)
        if "hoisted" in emit.named and (core.feature.kind == VALUE or core.feature.loops):
            with loop_reads.copied(self, core):
                return self.emit_hoisted(core, emit)
        if emit.needs:
            saved_lines, self.emit_lines = self.emit_lines, False
            self.need(emit, (each.fill(lambda slot: self.slot(core, slot)[0]) for _, each in emit.needs),
                      after=[self.value_dep(each) for each in core.types.values() if isinstance(each, str)])
            self.emit_lines = saved_lines
        with self.within(core):
            if emit.numbered or flags:
                self.temporaries += 1
                self.item_number = str(self.temporaries)
            self.put_around(core, emit)
            ownership.place(self, core, emit)
            if core.feature.exits:
                if core.feature.annotation("exits") is not None and (left := self.emit_leave(core)) is not None:
                    return left
                if flow_analysis.returns(core) and (ret := self.emit_return(core, emit)) is not None:
                    return ret
            if cleanup is not None:
                return self.emit_exit(core, template, emit)
            if template.passthrough:
                return ownership.maybe_weak_load(self, core, self.slot(core, template.slots[0]))
            if core.feature.kind != VALUE:
                self.defer_locals = not core.feature.scoped and any(p.takes == "value" for p in core.feature.parameters)
            if core.feature.scoped and self.scopes or core.feature.annotation("constructor") is not None:
                self.scopes = [*self.scopes, []]
            gave, text = len(self.gave), template.fill(lambda slot: ownership.chosen(self, core, emit, slot))
            given = exclusive.let_go(self, core, gave)
            if throws or given is not None:
                return self.hoist_call(core, text, self.item_number if flags else "", throws, given or [])
            return ownership.maybe_weak_load(self, core, (text, template.precedence, template.operator))

    def slot(self, core: Core, slot: Slot) -> tuple[str, int, str]:
        """What goes in one slot of a node's template."""
        feature = core.feature
        if slot.name == HELPER:
            return self.helper(slot.named), 0, ""
        if slot.name in core.packs:
            items = [t for i, p in enumerate(core.packs[slot.name])
                     if (t := self.type_helper(slot.named, core.resolve(p)[1], str(i)))]
            return slot.joined(items), 0, ""
        if slot.name in feature.generics or "<" in slot.name:
            return self.type_helper(slot.named, core.resolve(slot.name)[1]), 0, ""
        index = feature.by_name.get(slot.name)
        if index is None:
            if (lv := layout.slot_value(self, core, slot)) is not None:
                return lv, 0, ""
            if slot.name in ("lent", "calls"):
                [local] = flow_analysis.declared(core)
                return (closure_emit.lent(self, self.enclosing, self.item_number) if slot.name == "lent"
                        else str(int(local in self.only_called))), 0, ""
            if slot.name in ("owner", "inside", "final"):
                return self.final(self.own) if slot.name == "final" else ownership.owner_slot(self, core, slot), 0, ""
            if slot.name in ("n", "enclosing", "place", "visit", "unwind"):
                return (self.item_number if slot.name == "n" else self.enclosing if slot.name == "enclosing"
                        else self.places[id(core)] if slot.name == "place"
                        else self.visit_slot(core) if slot.name == "visit"
                        else slot.separator.join(self.unwind(core.feature.exits))), 0, ""
            if slot.name == "check":  # effect_graph.forward chooses
                names = ["failed", "never"] if self.fails else ["never"]
                return "\0".join(self.fill(self.handler_emit().named[each]) for each in names).join(
                    ["\0", "\0"] if len(names) > 1 else ["", ""]), 0, ""
            if slot.name == "preconditions":
                self.pre_done = True
                boxed = closure_emit.box_params(self, self.fn_params) if self.scopes else []
                return slot.separator.join([*boxed, *self.emit_contracts(self.preconditions)]), 0, ""
            if slot.name in ("result", "before", "after"):
                return self.type(core.type, slot.named) if slot.name == "result" else self.around(slot), 0, ""
            if slot.name == "kept":
                return slot.separator.join(workgroups.keep(self, core)), 0, ""
            return self.cleanup_slot(core, slot), 0, ""
        parameter, value = feature.parameters[index], core.values[index]
        if not isinstance(value, list):
            if slot.named and isinstance(value, Core):
                times = layout.length(self.types, core.type) if slot.separator else 1  # once for each element
                return slot.separator.join([self.named(value, slot.named)] * times), 0, ""
            if not parameter.has("loop"):
                return self.value(core, parameter, value, slot)
            self.loops.append((len(self.scopes), len(self.statements), True))
            made = self.value(core, parameter, value, slot)
            self.loops.pop()
            return made
        return self.items(core, parameter, value, slot), 0, ""

    def items(self, core: Core, parameter: Parameter, value: list, slot: Slot) -> str:
        """What a parameter has that takes more than one node, such as the statements of a function's body."""
        scoped, code, texts = parameter.has("scope") or parameter.has("body"), parameter.takes == "code", []
        branch, leave = core.feature.annotation("exhaustive") is not None and parameter.has("matches"), self.fn_leave
        if scoped:
            self.scopes.append([])
        if parameter.has("body"):
            texts += closure_emit.box_params(self, [*self.fn_params, *self.by_value])
            # An @inline function is code of its caller, so it raises the realtime depth no more than that does.
            enter, self.fn_leave = self.hooks(() if self.in_inline else self.fn_hooks, self.fn_first)
            texts += enter
            if self.preconditions and not self.pre_done:
                texts += self.emit_contracts(self.preconditions)
            if whole := self.target.emit(core, self.types).named.get("whole"):  # an object of the class from there on
                rules.unset_after(self.types, value, flow_analysis.marked(core, "self"), {}, last := [])
                self.whole = dict.fromkeys(last or [None], whole.fill(lambda each: self.slot(core, each)[0]))
                texts.append(self.whole.get(None, ""))
        if branch:
            self.loops.append((len(self.scopes), len(self.statements), False))
        is_stmt = code and slot.named is None and not parameter.has("binds")
        for item_idx, each in enumerate(value):
            if is_stmt:
                self.statements.append(([], []))
                self.following[each] = value, item_idx + 1
            # One of a node's named templates, or one of a written type's.
            prev_num = self.item_number
            self.item_number = str(item_idx)
            text = self.named(each, slot.named) if slot.named and isinstance(each, Core) else self.value(
                core, parameter, each, slot)[0]
            self.item_number = prev_num
            texts += [self.end_statement(each, text, "\n" in slot.separator) if is_stmt else text, self.whole.get(each)]
        if branch:
            self.loops.pop()
        if parameter.has("body") and self.postconditions and self.return_type is None and not flow_analysis.ends(value):
            texts += self.emit_contracts(self.postconditions)
        if scoped:  # the end of a scope releases its variables, last declared first
            locals = self.scopes.pop()
            if not flow_analysis.ends(value, "any"):
                texts += [self.release(local) for local in reversed(locals)]
                if parameter.has("body"):
                    texts += reversed(self.fn_leave)
        self.fn_leave = leave
        return slot.joined([text for text in texts if text])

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
        if self.copies and (copy := loop_reads.copy(self, core, value)):
            text = self.type(value.type, "copyRead", "", copy)
            return ownership.handed(self, core, value, text, True) or text, 0, ""
        if parameter.takes in (TYPE, "TypeName"):
            type = core.types.get(parameter.of, value.text)
            return self.symbol(self.types[type]) if parameter.has("declares") else self.type(type, slot.named), 0, ""
        if parameter.takes == "Variable" or parameter.has("self"):
            # Or a node that reads it, where ownership.first found it before the rest of the node.
            value = self.held.get(value, value).values[0] if isinstance(value, Core) else value
            if (parameter.takes == "Variable" and parameter.has("declares")
                    and core.feature.kind in self.target.language.structural
                    and core.feature.kind != self.target.language.top):
                return value.text + self.target.separator * self.target.reserves(value.text), 0, ""
            owned = (self.scopes and not value.borrowed and value not in self.borrowed_locals
                     and (self.types[value.type].reference_counted or value.boxed))
            if (parameter.has("declares") and owned and core.feature.kind != VALUE
                    and value not in self.scopes[-1] and value not in self.pending_locals):
                (self.pending_locals if self.defer_locals else self.scopes[-1]).append(value)
            declared = parameter.has("declares") or parameter.has("self") and "Function" in core.feature.declares
            raw = declared and (value.by_ref or value in self.fn_params)
            text = self.raw_local(value) if raw else closure_emit.emit_local(self, value, slot.named)
            if not declared and (given := ownership.handed(self, core, value, text)):
                return given, 1, ""
            if (not parameter.has("declares") and value.boxed and not value.weak
                    and self.types[value.type].reference_counted and not layout.is_mut_receiver(core, parameter)
                    and loop_reads.loses(self, core, core)):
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
            names, between = value.text.split("."), self.target.separator
            return between.join(names) + between * (len(names) > 1 or self.target.reserves(value.text)), 0, ""
        if parameter.takes == "String":
            text = unescape(value.text)
            text = slot.separator.join(map(str, text.encode())) if slot.separator else self.target.escape(text)
            return hashlib.sha256(text.encode()).hexdigest()[:24] if slot.named else text, 0, ""
        if not isinstance(value, Core):
            return float_bits(value.text, self.types[core.resolve(parameter.of)[1]].mantissa) if (
                slot.named == "bits") else value.text, 0, ""
        saved_weak, self.in_weak = self.in_weak, False
        text, precedence, operator = self.emit(value)
        self.in_weak = saved_weak
        type = self.types[value.type] if value.type else None
        kept, place = True if self.source(value) in self.hoisted or value in self.held else None, ""
        if type is not None and type.reference_counted and not ownership.is_rc_passthrough(self, core, parameter):
            borrow_decl = core.feature.kind != VALUE and not self.borrowed_locals.isdisjoint(
                flow_analysis.declared(core))
            source, hoisted, stored = self.source(value), bool(kept), (not self.in_weak and not borrow_decl) and (
                parameter.has("retains") or parameter.has("result") or value in exclusive.handed(core))
            static_fn = source.feature.callable == "statements" and not source.closure["captures"]
            new = False if (hoisted or static_fn or source in self.lent) else (
                owns(source.feature) or is_weak_expr(self.types, source))
            boxed_recv = (type.heap and core.feature.annotation("lvalue") is not None
                          and any(isinstance(each, Local) and each.boxed for each in source.values))
            from_field = (not hoisted and not new and (boxed_recv or (
                source.feature.annotation("lvalue") is not None
                and not any(isinstance(each, Local) and not each.boxed for each in source.values)
                and loop_reads.loses(self, core, source))))
            if value in self.lasting:
                text, precedence, operator = self.hold_temp(type.name, text, True, self.lasting[value]), 1, ""
            elif stored:  # what takes nothing, like `null`, has no reference
                if not new and source.feature.parameters and not ownership.moves(self, core, parameter, source):
                    text, precedence, operator, kept = self.type(type.name, "retain", text), 1, "", False
            elif new or from_field:
                kept, place = False, text if from_field else ""
                text, precedence, operator = self.hold_temp(
                    type.name, text, from_field, self.stays(core, source) if from_field else ""), 1, ""
        if given := ownership.handed(self, core, value, text, kept, place):
            return given, 1, ""
        binary, family = self.target.binary, self.target.binary[operator][1] if operator else None
        clarified = any((binary[beside][1], family) in self.target.clarify
                        and not (beside == operator and binary[operator][3]) for beside in slot.beside)
        glued = slot.glue and text.startswith(slot.glue[-1])
        if value.feature.kind == VALUE and (precedence > slot.limit or clarified or glued):
            return f"({text})", 0, ""
        return text, precedence, operator

    def local(self, local: Local) -> str:
        return closure_emit.emit_local(self, local)
