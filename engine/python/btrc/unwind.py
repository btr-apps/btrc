"""Structured error unwinding, throwing-call hoisting, handler frames, and contract emission.

Base class for `code_generator.Writer`. Knows no target syntax: every emitted fragment comes from
named templates on the language's `@handles`, `@contract`, and hoisted expression/loop core features.
"""

from collections.abc import Callable, Iterable

from . import closure_emit, flow_analysis, intervals, layout, ownership, releases, replaced, workgroups
from .inference import Core
from .loader import COMPILED, HELPER, VALUE
from .reader import Feature
from .symbol_table import Local
from .templates import Emit, Slot, Template
from .type_emit import TypeWriter


class Control(TypeWriter):
    """Error unwinding, expression hoisting, @handles frames, and @contract emission for `Writer`."""

    def declared_params(self, core: Core) -> list[Local]:
        """The parameters of a function or constructor node with a `@body`, and its object, or `self.fn_params`."""
        feat = core.feature
        if core.values and "Function" in feat.declares and any(p.has("body") for p in feat.parameters):
            return [*flow_analysis.given(core), *(
                value for parameter, value in zip(feat.parameters, core.values)
                if parameter.has("self") and isinstance(value, Local) and not value.by_ref)]
        return self.fn_params

    def fresh_name(self, base: str) -> str:
        count = self.counts[base] = self.counts.get(base, 0) + 1
        reserved = base in self.target.identifiers or self.target.reserves(base)
        separator = self.target.separator
        if f"{base}{separator}{{n}}" in self.target.identifiers:  # a word that the templates number: failed__{n}
            separator += "0n"
        return base if count == 1 and not reserved else f"{base}{separator}{count}"

    def raw_local(self, local: Local) -> str:
        """A variable's target identifier (or captured env access), without dereferencing a box."""
        if local in self.env_map:
            return self.env_map[local]
        if local.module is not None:  # a module's variable has its module in its name, like a function
            self.uses.add((local.module, local.text, 0))
            return self.target.symbol(local.module, local.text)
        if not local.emitted:
            local.emitted = self.fresh_name(local.text)
        return local.emitted

    def body_return_type(self, core: Core, name: str | None = None) -> str | None:
        """Non-void return type for a declaration's body, default helper, or start helper."""
        feat = core.feature
        if feat.default_value and name == "defaults" or feat.effects and name == "statics":
            return core.resolve(next(p for p in feat.parameters if p.has("declares") and p.takes == "Variable").of)[1]
        if name == "start" or not any(p.has("body") for p in feat.parameters):
            return None if name == "start" else self.return_type
        tp = next((p for p in feat.parameters if (p.has("declares") and p.takes == "Function")
                   or (feat.annotation("entry") is not None and p.kind == "Type" and p.of)), None)
        if tp is not None:
            rt = core.resolve(tp.of)[1]
            return None if feat.annotation("constructor") or self.types[rt].void else rt
        return None if name is None else self.return_type

    def handler_emit(self) -> Emit | None:
        h = self.target.language.handler
        return self.target.emits[h.name][-1] if h is not None and h.name in self.target.emits else None

    def fill(self, tpl: Template, subs=None, types=None, **values) -> str:
        """Fills a control-flow template with string/list values, named param sub-frames, types, and helpers."""
        def sub(slot: Slot) -> str:
            if slot.name == HELPER:
                return self.helper(slot.named)
            if types and slot.name in types:
                return self.type(types[slot.name], slot.named)
            val = subs.get((slot.name, slot.named), "") if subs and slot.named else values.get(slot.name, "")
            return (slot.separator.join(v for v in val if v) if isinstance(val, list) else val) or slot.empty
        return tpl.fill(sub)

    def stays(self, core: Core, place: Core) -> str:
        """The text that is 1 in the program's code if a place, a variable or a field that is read through one, keeps
        what it has while a node runs, and 0 if it may not. "" if it can't be 1."""
        found: set[tuple] = set()
        if self.reached is None or not intervals.lasts(self, place, intervals.assigned_locals(core, self.types), set()):
            return ""
        names = replaced.path(self.types, place)
        for node in flow_analysis.every(core):
            made = replaced.sets(self, node)
            if made is None or made & names:
                return ""
            found |= self.reached.get(node, set())
        return self.asked(names, found) if names else "1"

    def asked(self, names: Iterable[str], calls: Iterable[tuple]) -> str:
        """The text that is 1 or 0 once the whole program is known: replaced.asking."""
        self.asks.add(text := replaced.asking(names, calls))
        return f"\1{text}\1"

    def final(self, function: dict) -> str:
        """The text that is 1 if no class overrides a method. A new version of a program that runs can do so."""
        return "0" if self.reached is None else self.asked((), [(
            function["module"], function.get("declared_in", function["name"]) + "#", function["n"])])

    def hold_temp(self, type_name: str, text: str, retain: bool, stays: str = "") -> str:
        """Keeps an object expression alive in a statement temporary until the statement ends, unless its place does."""
        self.temporaries += 1
        number = str(self.temporaries)
        self.statements[-1][0].append(self.type(type_name, "temporary", "", number))
        self.statements[-1][1].append(self.type(type_name, "releaseTemporary", "", number))
        kept = self.type(type_name, "storeTemporary", self.type(type_name, "retain", text) if retain else text, number)
        return self.fill(self.handler_emit().named["choice"], check=stays, expr=text, ret=kept) if stays else kept

    def throws(self, core: Core) -> bool:
        """Whether `core` calls a function or closure that may produce the language's error effect."""
        return self.handler_emit() is not None and releases.throws(self.types, core)

    def cleanup_lines(self, scopes: int, statements: int, consume: bool) -> list[str]:
        """Release lines for open scopes and statements above `(scopes, statements)`."""
        own = [line for line in self.statements[-1][1] if not (consume and isinstance(line, ownership.Given))]
        if consume:
            del self.statements[-1][1][:]
        lines = own + [line for _, after in reversed(self.statements[statements:-1]) for line in after]
        lines += [self.release(local) for scope in reversed(self.scopes[scopes:]) for local in reversed(scope)
                  if local is not self.moved]
        if scopes == 0 and statements == 0:
            lines += reversed(self.fn_leave)
        return lines

    def unwind(self, consume: bool = False) -> list[str]:
        """Statements to unwind the current error to the nearest handler or out of the function."""
        h_emit = self.handler_emit()
        self.includes.update(h_emit.includes)
        target = next((h for h in reversed(self.handlers) if h["catch_label"] is not None), None)
        if target is not None:
            lines = self.cleanup_lines(target["scopes"], target["stmts"], consume)
            return [self.fill(h_emit.named["unwindGoto"], cleanup=lines, expr=target["catch_label"])]
        self.fails.add(("", 0))
        way, void = "fail" if self.failing else "unwind", self.return_type is None
        return [self.fill(h_emit.named[way + ("Void" if void else "Return")], ret="" if void else self.type(
            self.return_type, None), cleanup=self.cleanup_lines(0, 0, consume))]

    def hoist_call(self, core: Core, text: str, flag: str, throws: bool = True, given=()) -> tuple[str, int, str]:
        """Puts a call that may throw before its statement, with a test of whether it did: of its own flag,
        which has the number `flag`, or of the thread's error, unless the function's own declaration
        in the target says that its code never throws. A call that takes a variable over goes there too, and the lines
        in `given` that empty the variable follow it at once: the statement can give the variable another object."""
        self.temporaries += not flag
        num, h_emit = flag or str(self.temporaries), self.handler_emit()
        self.includes.update(h_emit.includes)
        void, function = core.type is None or self.types[core.type].void, releases.called(core)
        known = function and not core.feature.default_argument and not any(function.get(each) for each in (
            "abstract", "overrides", "inline", "constructor", "names"))
        name = next((self.value(core, p, v, Slot(p.name))[0] for p, v in zip(
            core.feature.parameters, core.values) if known and v is function), "")
        failed = self.fill(h_emit.named["failed"])  # what it needs comes before this function, which can be inline
        check = failed if not (flag or name) else self.fill(
            h_emit.named["flagged" if flag else "known"], n=num, expr=name)
        fails, self.fails = self.fails, set()
        unwind = self.unwind(False) if throws else []
        if name and self.fails and function["module"] == self.own["module"] and not (
                function["generics"] or function.get("virtual")):
            self.fails = {(function.get("declared_in", function["name"]), function["n"])}
        self.fails |= fails
        del self.statements[-1][1][:len(given)]
        self.statements[-1][0].extend([self.fill(
            h_emit.named[("hoist" if throws else "quiet") + ("Void" if void else "Value")], expr=text, n=num,
            ret="" if void else self.type(core.type, None), unwind=unwind, check=check,
            before=self.fill(h_emit.named["flag"], n=num) if flag else ""), *given])
        return self.hoisted_value(core, h_emit, n=num)

    def hoisted_value(self, core: Core, emit: Emit, types: dict | None = None, **values) -> tuple[str, int, str]:
        """The text for the value of a node that was put before its statement, which releases it at its end."""
        if core.type is None or self.types[core.type].void:
            return self.fill(emit.named["hoistEmpty"], types=types, **values), 0, ""
        ref = self.fill(emit.named["hoistRef"], types=types, **values)
        field = layout.static_field(self.types, core)
        if self.types[core.type].reference_counted and not (field and field.made):
            self.hoisted[core] = self.type(core.type, "release", ref)
            self.statements[-1][1].append(self.hoisted[core])
        return ref, 0, ""

    def failed(self, token: int) -> str:
        """Which contract a check is of, in the source's words, and where that is, except in the lines
        that other files get, which would change whenever the function moves."""
        text = self.target.escape(f"{self.own['name']}: {self.own['contracts'][str(token)]}")
        return text + f" ({self.own['module']}, line \x00N{token}\x00)" * self.placed

    def emit_contracts(self, contracts: list[Core], result_name: str | None = None) -> list[str]:
        """Emits @requires or @ensures check statements, binding @result locals when `result_name` is set."""
        lines: list[str] = []
        for contract in contracts:
            emit = self.target.emit(contract, self.types)
            self.includes.update(emit.includes)
            if result_name is not None:
                for p, v in zip(contract.feature.parameters, contract.values):
                    if p.has("result") and p.takes == "Variable" and v is not None:
                        v.emitted = result_name
            self.statements.append(([], []))
            text = emit.named["check"].fill(
                lambda s: self.failed(contract.word.token) if s.name == "failed" else self.slot(contract, s)[0])
            before, after = self.statement()
            lines.append("\n".join([*before, text, *after]))
        return lines

    def checked_posts(self, result_name: str | None) -> list[str]:
        """Runs postcondition checks outside function-local handlers, guarding an RC return value."""
        if not self.postconditions:
            return []
        rc = result_name is not None and self.return_type is not None and self.types[self.return_type].reference_counted
        self.statements.append(([], [self.type(self.return_type, "release", result_name)] if rc else []))
        saved, self.handlers = self.handlers, []
        lines = self.emit_contracts(self.postconditions, result_name)
        self.handlers = saved
        self.statements.pop()
        return lines

    def statement(self) -> tuple[list[str], list[str]]:
        """Ends a statement: the lines that go before it, and those after it."""
        before, after = self.statements.pop()
        return before, [line for line in after if not isinstance(line, ownership.Given)]

    def end_statement(self, core: Core, text: str, lines: bool = True) -> str:
        """A statement with the temporaries that are declared before it and released after it."""
        before, after = self.statement()
        if self.pending_locals and self.scopes:
            self.scopes[-1].extend(self.pending_locals)
            self.pending_locals.clear()
        text = "\n".join([*before, text, *after]) if text else text
        return self.on_line(core, text) if lines else text

    def on_line(self, core: Core, text: str) -> str:
        """Code with a marker of the token that it comes from, in a profile that keeps the program's lines."""
        token = flow_analysis.origin(core.word) if self.emit_lines and text else -1
        return f"\x00L{token}\x00\n{text}" if token >= 0 else text

    def emit_exit(self, core: Core, template: Template, emit: Emit) -> tuple[str, int, str]:
        """A statement that leaves a block or a function: its slots are filled once, and then its `cleanup` template
        has them if something ends here."""
        self.moved = ownership.returned(self, core)
        cleanup = emit.named["kept" if "kept" in emit.named and ownership.stays(self, core) else "cleanup"]
        once = self.once(core, template)
        text = cleanup.fill(once)
        self.moved = None
        if self.released:
            return text, 0, ""
        return template.fill(once), template.precedence, template.operator

    def once(self, core: Core, template: Template) -> Callable[[Slot], str]:
        """Fills the slots of a template, for each form of it that has them: what is in a slot is written once."""
        filled = {(s.name, s.named, s.prefix, s.separator): self.slot(core, s)[0] for s in template.slots}
        return lambda s: (self.slot(core, s)[0] if (found := filled.get(
            (s.name, s.named, s.prefix, s.separator))) is None else found)

    def leaving(self, kind: str, consume: bool, depth: int = -1, **values) -> str | None:
        """Saves a return, break or continue for the end of the next cleanup around it, if it leaves one."""
        outer = next((each for each in reversed(self.handlers) if each["has_cleanup"] and each["loops"] > depth), None)
        if outer is None:
            return None
        return self.fill(self.handler_emit().named["save" + kind], n=outer["id"], **values,
                         cleanup=self.cleanup_lines(outer["scopes"], outer["stmts"], consume))

    def loop_depth(self, kind: str) -> int:
        """The index of the loop that a break or a continue is for, or -1."""
        return max((at for at, loop in enumerate(self.loops) if kind == "Break" or loop[2]), default=-1)

    def emit_return(self, core: Core, emit: Emit) -> tuple[str, int, str] | None:
        """Handles `return [value];` inside cleanup handlers or functions with `@ensures`."""
        if not self.postconditions and not any(each["has_cleanup"] for each in self.handlers):
            return None
        result = next((each for each in zip(core.feature.parameters, core.values) if each[0].has("result")
                       and each[0].takes == "value"), None)
        text = self.value(core, *result, emit.template.slots[0])[0] if result else ""
        saved = self.leaving("Ret" if result else "Void", True, value=text)
        if saved is not None:
            return saved, 0, ""
        p_emit = self.target.emit(self.postconditions[0], self.types)
        self.includes.update(p_emit.includes)
        checks = self.checked_posts(self.fill(p_emit.named["returnRef"]) if result else None)
        lines = self.cleanup_lines(0, 0, True)
        return self.fill(p_emit.named["returnPost" if result else "returnPostVoid"], check=checks, cleanup=lines,
                         ret=result and self.type(self.return_type, None), value=text), 0, ""

    def emit_leave(self, core: Core) -> tuple[str, int, str] | None:
        """Intercepts `break`/`continue` escaping a cleanup handler frame."""
        kind = "Continue" if "loop" in core.feature.annotation("exits").words() else "Break"
        saved = self.leaving(kind, True, self.loop_depth(kind))
        return None if saved is None else (saved, 0, "")

    def emit_handles(self, core: Core, emit: Emit) -> tuple[str, int, str]:
        """Emits a `@handles` statement with exact unwind, cleanup, and ARC semantics."""
        self.temporaries += 1
        num, (_, g_idx, h_idx, c_idx) = str(self.temporaries), core.feature.handles
        catches, has_fin = core.values[h_idx], bool(core.values[c_idx])
        c_lbl = self.fill(emit.named["catchLabel"], n=num)
        f_lbl = self.fill(emit.named["finallyErrLabel"], n=num) if has_fin else None
        frame = {"id": num, "scopes": len(self.scopes), "stmts": len(self.statements), "loops": len(self.loops),
                 "catch_label": c_lbl if catches else f_lbl, "has_cleanup": has_fin}
        self.handlers.append(frame)
        body_text = self.slot(core, Slot(core.feature.parameters[g_idx].name, separator="\n"))[0]
        frame["catch_label"] = f_lbl
        catches_list = [self.value(core, core.feature.parameters[h_idx], each, Slot(""))[0] for each in catches]
        self.handlers.pop()
        dead = (self.fill(emit.named["unreachable"])
                if self.return_type is not None and flow_analysis.ends(core) else "")
        if not has_fin:
            return (self.fill(emit.template, n=num, body=body_text, catches=catches_list, unwind=self.unwind(False),
                              expr=dead), 0, "")
        ret_ref = self.fill(emit.named["retRef"], n=num)
        guard = [self.fill(emit.named["releaseSaved"], n=num)]
        if self.return_type is not None and self.types[self.return_type].reference_counted:
            guard.append(self.fill(emit.named["releaseRet"], n=num,
                                   expr=self.type(self.return_type, "release", ret_ref)))
        self.statements.append(([], guard))
        after_text = self.slot(core, Slot(core.feature.parameters[c_idx].name, separator="\n"))[0]
        self.statements.pop()
        r_ty = "" if self.return_type is None else self.type(self.return_type, None)
        tpl = emit.named["withFinallyVoid" if self.return_type is None else "withFinally"]
        return self.fill(tpl, n=num, ret=r_ty, body=body_text, catches=catches_list,
                         after=after_text, check=self.cleanup_dispatch(emit, num, ret_ref), expr=dead), 0, ""

    def cleanup_dispatch(self, emit: Emit, num: str, ret_ref: str) -> list[str]:
        """Builds post-cleanup dispatch statements for pending error, return, break, and continue."""
        out = [self.fill(emit.named["dispatchErr"], n=num, unwind=self.unwind(False))]
        void = self.return_type is None
        text = self.leaving("Void" if void else "Ret", False, value=ret_ref)
        if text is None:
            checks = self.checked_posts(None if void else ret_ref)
            text = self.fill(emit.named["finallyReturnVoid" if void else "finallyReturn"],
                             n=num, check=checks, cleanup=self.cleanup_lines(0, 0, False))
        out.append(self.fill(emit.named["dispatchRet"], n=num, expr=text))
        for kind, left in (("Break", "finallyBreak"), ("Continue", "finallyContinue")):
            if (depth := self.loop_depth(kind)) <= 0:
                continue
            text = self.leaving(kind, False, depth)
            if text is None:
                scopes, stmts, _ = self.loops[depth]
                text = self.fill(emit.named[left], cleanup=self.cleanup_lines(scopes, stmts, False))
            out.append(self.fill(emit.named["dispatch" + kind], n=num, expr=text))
        return out

    def put_around(self, core: Core, emit: Emit) -> None:
        """Adds a node's own lines before and after the statement that it is in."""
        for index, around in emit.around:
            self.statements[-1][index].append(around.fill(lambda slot: self.slot(core, slot)[0]))

    def emit_hoisted(self, core: Core, emit: Emit) -> tuple[str, int, str]:
        """Emits short-circuit expressions or loop headers using sub-frames when hoisting occurs."""
        feature, value = core.feature, core.feature.kind == VALUE
        slots = {s.name: s for s in (*emit.named["hoisted"].slots, *emit.template.slots) if s.named is None}
        # What is worked out before the node, and what gets statements of its own. A loop's code has those already.
        before = {slot.name for slot in emit.named["hoisted"].slots if slot.named == "before"}
        framed = [p for p in feature.parameters if (p.name in before if value else p.takes == "value")]
        plain = [p for p in feature.parameters if (p.name in slots and p not in framed if value else p.has("loop"))]
        texts, subs = {}, {}
        for p in [*plain, *framed] if value else [*framed, *plain]:
            if p in framed:
                self.statements.append(([], []))
                self.put_around(core, emit)
            texts[p.name] = self.slot(core, slots[p.name])[0]
            if p in framed:
                subs[(p.name, "before")], subs[(p.name, "after")] = self.statement()
        waiting = "waiting" in emit.named and workgroups.marks(core)
        if not waiting and not any(subs.values()) and emit.template.slots:
            return emit.template.fill(lambda s: texts[s.name]), emit.template.precedence, emit.template.operator
        self.temporaries += 1
        void = not value or core.type is None or self.types[core.type].void
        named = emit.named["waiting" if waiting else
                           "hoistedVoid" if value and void and "hoistedVoid" in emit.named else "hoisted"]
        vals: dict = {"n": str(self.temporaries), **texts, "ret": "" if void else self.type(core.type, None)}
        text = self.fill(named, subs=subs, types=core.types, **vals)
        if not value:
            return text, 0, ""
        self.statements[-1][0].append(text)
        return self.hoisted_value(core, emit, core.types, **vals)

    def helper(self, name: str) -> str:
        """A helper's code. What the helper has for the sections of a file goes there once, after
        what the helpers that it uses have."""
        emit = self.target.helpers[name][-1]

        def fill(slot: Slot) -> str:
            return self.helper(slot.named) if slot.name != COMPILED else (
                f"\x00C{slot.named}\x00{slot.separator}\x00{slot.empty}\x00")

        self.need(emit, (each.fill(fill) for _, each in emit.needs))
        return emit.template.fill(fill)

    def source(self, core: Core) -> Core:
        """The expression that this one only passes through, as parentheses do: the target writes
        the two the same way. An object as a type that it inherits from is that object too."""
        if core.values is None:  # a member checked separately has no expression or template here
            return core
        feature, template = core.feature, self.target.emit(core, self.types).template
        if (feature.cast and not feature.owns_result) or (
                template.passthrough and template.slots[0].name not in feature.generics):
            inner = core.values[0 if (feature.cast and not feature.owns_result)
                                else feature.by_name[template.slots[0].name]]
            return self.source(inner) if isinstance(inner, Core) else core
        return core

    def release(self, local: Local) -> str:
        if local.boxed:
            return closure_emit.fill_cell(self, local.type, "release", register=not local.weak,
                                          value=self.raw_local(local))
        if local.weak:
            return ownership.fill_weak(self, "release", value=self.local(local))[0]
        return self.type(local.type, "release", self.local(local))

    def queue_hooks(self, core: Core) -> None:
        """Keeps what the body of a function starts and ends with: its contracts, and effects such as `@realtime`."""
        kept = self.preconditions if core.feature.contract == "precondition" else self.postconditions
        if core.feature.contract and core not in kept:
            kept.append(core)
        self.fn_hooks += [each.feature for each in core.values or () if isinstance(each, Core)
                          and each.feature.kind in self.target.language.effect_kinds
                          and "enter" in self.target.emit(each, self.types).named and each.feature not in self.fn_hooks]

    def hooks(self, effects: Iterable[Feature], form: str = "enter") -> tuple[list[str], list[str]]:
        """The lines that code has first and last for effects that it promises, such as raising the realtime depth.
        In a body that is a function of its own, `around` had both already, and only the form `apart` is left."""
        first, last = {}, {}  # each line once, even if two effects have it
        for emit in filter(None, (self.target.emits.get(each.name, [None])[-1] for each in effects)):
            if form in emit.named:
                self.includes.update(emit.includes)
                first[self.fill(emit.named[form])] = None
                if form == "enter":
                    last[self.fill(emit.named["leave"])] = None
        return [*first], [*last]

    def around(self, slot: Slot) -> str:
        """The lines before or after a call of a function's body."""
        if slot.name == "before":
            (lines, self.fn_leave), self.fn_first = self.hooks(self.fn_hooks), "apart"
        else:
            lines, self.fn_leave = self.fn_leave[::-1], []
        return slot.separator.join(lines)

    def visit_slot(self, core: Core) -> str:
        """Fills `{visit}` on a type declaration from `visitSlot`, or `noVisitSlot` if its objects hold no reference."""
        emit = self.target.emit(core, self.types)
        tp = next((p for p in core.feature.parameters if p.has("declares") and p.takes == "TypeName"), None)
        owner = core.types.get(tp.of) if tp is not None else None
        weak = any(len(info) > 3 and info[3] for each in self.types.chain(owner) for info in each.fields.values())
        key = "visitSlot" if weak or any(releases.owned(self.types, owner)) else "noVisitSlot"
        return emit.named[key].fill(lambda s: self.slot(core, s)[0]) if key in emit.named else ""

    def cleanup_slot(self, core: Core, slot: Slot) -> str:
        """Fills `{cleanup}` for `@exits`, `@terminates`, constructors, and scoped block features."""
        feature = core.feature
        if (lv := feature.annotation("exits")) is not None:
            frame = next(e for e in reversed(self.loops) if e[2]) if "loop" in lv.words() else self.loops[-1]
            lines = self.cleanup_lines(frame[0], frame[1], True)
        elif (end := feature.annotation("terminates")) is not None and not end.values and not end.named:
            lines = self.cleanup_lines(0, 0, True)
        else:
            body = flow_analysis.marked(core, "body")
            body = flow_analysis.steps(core) if body is None else body
            lines = ([] if not self.scopes or flow_analysis.ends(body, "any")
                     else [self.release(local) for local in reversed(self.scopes[-1])])
            if feature.annotation("constructor") is not None:
                self.scopes = self.scopes[:-1]  # what comes next, as a default value, is a function of its own
                for p, old in self.saved_emitted.items():
                    p.emitted = old
                    self.boxed_active.discard(p)
        self.released = bool(lines)
        return slot.separator.join(lines)
