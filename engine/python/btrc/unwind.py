"""Structured error unwinding, throwing-call hoisting, handler frames, and contract emission.

Base class for `code_generator.Writer`. Knows no target syntax: every emitted fragment comes from
named templates on the language's `@handles`, `@contract`, and hoisted expression/loop core features.
"""

from . import closure_emit, effects, flow_analysis, layout, ownership, releases
from .inference import Core
from .loader import HELPER, TYPE_NAME, VALUE, Type
from .symbol_table import Local, value_parts
from .templates import Emit, Slot, Template


class Control:
    """Error unwinding, expression hoisting, @handles frames, and @contract emission for `Writer`."""

    def declared_params(self, core: Core) -> list[Local]:
        """Parameter `Local`s declared on a function/constructor node with a `@body`, or `self.fn_params`."""
        feat = core.feature
        if core.values and "Function" in feat.declares and any(p.has("body") for p in feat.parameters):
            out = []
            for p, c in zip(feat.parameters, core.values):
                if p.takes == "code" and not p.has("body") and isinstance(c, list):
                    for item in c:
                        while (isinstance(item, Core) and item.values
                               and (item.feature.closes or item.feature.bounds in ("min", "range"))):
                            item = item.values[-1]
                        if isinstance(item, Core) and item.values:
                            out += [v for pp, v in zip(item.feature.parameters, item.values)
                                    if pp.has("declares") and isinstance(v, Local)]
            return out
        return self.fn_params

    def fresh_name(self, base: str) -> str:
        count = self.counts[base] = self.counts.get(base, 0) + 1
        reserved = base in self.target.identifiers or self.target.reserves(base)
        return base if count == 1 and not reserved else f"{base}{self.target.separator}{count}"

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

    def value_dep(self, name: str) -> str | None:
        """Symbol of a non-heap type whose layout/helpers must precede anything containing it by value."""
        found = self.types.get(name)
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
            deps.update(dep for ft in value_parts(type) if (dep := self.value_dep(ft)))
        return sorted(deps)

    def type_fill(self, type: Type, slot: Slot, value: str, number: str, symbol: str, deps: list[str]) -> str:
        """Fills one slot of a type's template, including nested generic types like `{Vec4<T>}`."""
        if slot.name == HELPER:
            return self.helper(slot.named)
        if slot.name in type.arguments:
            arg = type.arguments[slot.name]
            if isinstance(arg, tuple):
                items = [t for i, each in enumerate(arg) if (t := self.type_helper(slot.named, each, str(i)))]
                joined = "".join(slot.separator + t for t in items) if slot.prefix else slot.separator.join(items)
                return joined or slot.empty
            return self.type_helper(slot.named, arg)
        if "<" in slot.name:
            sub = TYPE_NAME.sub(lambda m: type.arguments.get(m.group(), m.group()), slot.name)
            flat = self.target.language.flat(sub)
            if dep := self.value_dep(flat):
                deps.append(dep)
            return self.type(flat, slot.named)
        if slot.name in ("stride", "align"):
            sz, al = layout.type_layout(self.types, type.name)
            return str(sz if slot.name == "stride" else al)
        return {"value": value, "n": number}.get(slot.name, symbol)

    def body_return_type(self, core: Core, name: str | None = None) -> str | None:
        """Non-void return type for a declaration's body, default helper, or start helper."""
        feat = core.feature
        if feat.default_value and name == "defaults":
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

    def hold_temp(self, type_name: str, text: str, retain: bool) -> str:
        """Keeps an object expression alive in a statement temporary until the statement ends."""
        self.temporaries += 1
        number = str(self.temporaries)
        self.statements[-1][0].append(self.type(type_name, "temporary", "", number))
        self.statements[-1][1].append(self.type(type_name, "releaseTemporary", "", number))
        return self.type(type_name, "storeTemporary", self.type(type_name, "retain", text) if retain else text, number)

    def throws(self, core: Core) -> bool:
        """Whether `core` calls a function or closure that may produce the language's error effect."""
        return self.handler_emit() is not None and effects.throws(self.types, core)

    def cleanup_lines(self, scopes: int, statements: int, consume: bool) -> list[str]:
        """Release lines for open scopes and statements above `(scopes, statements)`."""
        own = [line for line in self.statements[-1][1] if not (consume and isinstance(line, ownership.Given))]
        if consume:
            del self.statements[-1][1][:]
        lines = own + [line for _, after in reversed(self.statements[statements:-1]) for line in after]
        lines += [self.release(local) for scope in reversed(self.scopes[scopes:]) for local in reversed(scope)
                  if local is not self.moved]
        if scopes == 0 and statements == 0 and self.fn_leave and self.fn_entered:
            lines += list(reversed(self.fn_leave))
        return lines

    def unwind(self, consume: bool = False) -> list[str]:
        """Statements to unwind the current error to the nearest handler or out of the function."""
        h_emit = self.handler_emit()
        self.includes.update(h_emit.includes)
        target = next((h for h in reversed(self.handlers) if h["catch_label"] is not None), None)
        if target is not None:
            lines = self.cleanup_lines(target["scopes"], target["stmts"], consume)
            return [self.fill(h_emit.named["unwindGoto"], cleanup=lines, expr=target["catch_label"])]
        self.fails = True
        way, void = "fail" if self.failing else "unwind", self.return_type is None
        return [self.fill(h_emit.named[way + ("Void" if void else "Return")], ret="" if void else self.type(
            self.return_type, None), cleanup=self.cleanup_lines(0, 0, consume))]

    def hoist_call(self, core: Core, text: str, flag: str) -> tuple[str, int, str]:
        """Puts a call that may throw before its statement, with a test of whether it did: of its own flag,
        which has the number `flag`, or of the thread's error, unless the function's own declaration
        in the target says that its code never throws."""
        self.temporaries += not flag
        num, h_emit = flag or str(self.temporaries), self.handler_emit()
        self.includes.update(h_emit.includes)
        void, function = core.type is None or self.types[core.type].void, releases.called(core)
        known = function and not core.feature.default_argument and not any(function.get(each) for each in (
            "virtual", "abstract", "overrides", "inline", "constructor", "names"))
        name = next((self.value(core, p, v, Slot(p.name, None, None, "", None))[0] for p, v in zip(
            core.feature.parameters, core.values) if known and v is function), "")
        check = self.fill(h_emit.named["flagged" if flag else "known" if name else "failed"], n=num, expr=name)
        self.statements[-1][0].append(self.fill(
            h_emit.named["hoistVoid" if void else "hoistValue"], expr=text, n=num, check=check,
            ret="" if void else self.type(core.type, None), unwind=self.unwind(False),
            before=self.fill(h_emit.named["flag"], n=num) if flag else ""))
        return self.hoisted_value(core, h_emit, n=num)

    def hoisted_value(self, core: Core, emit: Emit, types: dict | None = None, **values) -> tuple[str, int, str]:
        """The text for the value of a node that was put before its statement, which releases it at its end."""
        if core.type is None or self.types[core.type].void:
            return self.fill(emit.named["hoistEmpty"], types=types, **values), 0, ""
        ref = self.fill(emit.named["hoistRef"], types=types, **values)
        if self.types[core.type].reference_counted:
            self.hoisted[id(core)] = self.type(core.type, "release", ref)
            self.statements[-1][1].append(self.hoisted[id(core)])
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
        saved = self.handlers
        self.handlers = []
        try:
            return self.emit_contracts(self.postconditions, result_name)
        finally:
            self.handlers = saved
            self.statements.pop()

    def statement(self) -> tuple[list[str], list[str]]:
        """Ends a statement: the lines that go before it, and those after it."""
        before, after = self.statements.pop()
        return before, [line for line in after if not isinstance(line, ownership.Given)]

    def emit_exit(self, core: Core, template: Template, cleanup: Template) -> tuple[str, int, str]:
        """A statement that leaves a block or a function: its slots are filled once, and then its `cleanup` template
        has them if something ends here."""
        self.moved = ownership.returned(self, core)
        filled = {(s.name, s.named): self.slot(core, s)[0] for s in template.slots}
        text = cleanup.fill(lambda s: filled.get((s.name, s.named)) or self.slot(core, s)[0])
        self.moved = None
        if self.released:
            return text, 0, ""
        return template.fill(lambda s: filled[(s.name, s.named)]), template.precedence, template.operator

    def emit_return(self, core: Core, emit: Emit) -> tuple[str, int, str] | None:
        """Handles `return [value];` inside cleanup handlers or functions with `@ensures`."""
        h_emit = self.handler_emit()
        fin = next((h for h in reversed(self.handlers) if h["has_cleanup"]), None)
        if fin is None and not self.postconditions:
            return None
        val_idx = next((i for i, p in enumerate(core.feature.parameters) if p.has("result") and p.takes == "value"),
                       None)
        val_text = (self.value(core, core.feature.parameters[val_idx], core.values[val_idx],
                               emit.template.slots[0])[0] if val_idx is not None else "")
        if fin is not None:
            lines = self.cleanup_lines(fin["scopes"], fin["stmts"], True)
            return self.fill(h_emit.named["saveRet" if val_idx is not None else "saveVoid"],
                             n=fin["id"], value=val_text, cleanup=lines), 0, ""
        p_emit = self.target.emit(self.postconditions[0], self.types)
        self.includes.update(p_emit.includes)
        ret_ref = self.fill(p_emit.named["returnRef"]) if val_idx is not None else None
        checks = self.checked_posts(ret_ref)
        lines = self.cleanup_lines(0, 0, True)
        if val_idx is not None:
            return self.fill(p_emit.named["returnPost"], ret=self.type(self.return_type, None),
                             value=val_text, check=checks, cleanup=lines), 0, ""
        return self.fill(p_emit.named["returnPostVoid"], check=checks, cleanup=lines), 0, ""

    def emit_leave(self, core: Core) -> tuple[str, int, str] | None:
        """Intercepts `break`/`continue` escaping a cleanup handler frame."""
        is_cont = "loop" in core.feature.annotation("exits").words()
        t_depth = (next(i for i in range(len(self.loops) - 1, -1, -1) if self.loops[i][2])
                   if is_cont else len(self.loops) - 1)
        fin = next((h for h in reversed(self.handlers) if h["has_cleanup"] and h["loops"] > t_depth), None)
        if fin is None:
            return None
        lines = self.cleanup_lines(fin["scopes"], fin["stmts"], True)
        return self.fill(self.handler_emit().named["saveContinue" if is_cont else "saveBreak"],
                         n=fin["id"], cleanup=lines), 0, ""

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
        body_text = self.slot(core, Slot(core.feature.parameters[g_idx].name, None, None, "\n", None))[0]
        frame["catch_label"] = f_lbl
        h_param = core.feature.parameters[h_idx]
        h_slot = Slot(h_param.name, None, None, "", None)
        catches_list = [self.value(core, h_param, each, h_slot)[0] for each in catches]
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
        after_text = self.slot(core, Slot(core.feature.parameters[c_idx].name, None, None, "\n", None))[0]
        self.statements.pop()
        r_ty = "" if self.return_type is None else self.type(self.return_type, None)
        tpl = emit.named["withFinallyVoid" if self.return_type is None else "withFinally"]
        return self.fill(tpl, n=num, ret=r_ty, body=body_text, catches=catches_list,
                         after=after_text, check=self.cleanup_dispatch(emit, num, ret_ref), expr=dead), 0, ""

    def cleanup_dispatch(self, emit: Emit, num: str, ret_ref: str) -> list[str]:
        """Builds post-cleanup dispatch statements for pending error, return, break, and continue."""
        out = [self.fill(emit.named["dispatchErr"], n=num, unwind=self.unwind(False))]
        outer = next((h for h in reversed(self.handlers) if h["has_cleanup"]), None)
        if outer is not None:
            lines = self.cleanup_lines(outer["scopes"], outer["stmts"], False)
            ret_act = self.fill(emit.named["saveRet" if self.return_type is not None else "saveVoid"],
                                n=outer["id"], value=ret_ref, cleanup=lines)
        else:
            checks = self.checked_posts(ret_ref if self.return_type is not None else None)
            lines = self.cleanup_lines(0, 0, False)
            ret_act = self.fill(emit.named["finallyReturn" if self.return_type is not None else "finallyReturnVoid"],
                                n=num, check=checks, cleanup=lines)
        out.append(self.fill(emit.named["dispatchRet"], n=num, expr=ret_act))
        for is_cont, key, o_key, f_key in ((False, "dispatchBreak", "saveBreak", "finallyBreak"),
                                           (True, "dispatchContinue", "saveContinue", "finallyContinue")):
            t_depth = (next((i for i in range(len(self.loops) - 1, -1, -1) if self.loops[i][2]), -1)
                       if is_cont else len(self.loops) - 1)
            if t_depth <= 0:
                continue
            o_fin = next((h for h in reversed(self.handlers) if h["has_cleanup"] and h["loops"] > t_depth), None)
            if o_fin is not None:
                act = self.fill(emit.named[o_key], n=o_fin["id"],
                                cleanup=self.cleanup_lines(o_fin["scopes"], o_fin["stmts"], False))
            else:
                frame = self.loops[t_depth]
                act = self.fill(emit.named[f_key], cleanup=self.cleanup_lines(frame[0], frame[1], False))
            out.append(self.fill(emit.named[key], n=num, expr=act))
        return out

    def put_around(self, core: Core, emit: Emit) -> None:
        """Adds a node's own lines before and after the statement that it is in."""
        for index, around in emit.around:
            self.statements[-1][index].append(around.fill(lambda slot: self.slot(core, slot)[0]))

    def emit_hoisted(self, core: Core, emit: Emit) -> tuple[str, int, str]:
        """Emits short-circuit expressions or loop headers using sub-frames when hoisting occurs."""
        feature = core.feature
        slots = {s.name: s for s in (*emit.named["hoisted"].slots, *emit.template.slots) if s.named is None}
        if feature.kind == VALUE:
            texts, subs = {}, {}
            for name in [p.name for p in feature.parameters if p.name in slots]:
                if not any(s.name == name and s.named == "before" for s in emit.named["hoisted"].slots):
                    texts[name] = self.slot(core, slots[name])[0]
                    continue
                self.statements.append(([], []))
                self.put_around(core, emit)
                texts[name] = self.slot(core, slots[name])[0]
                subs[(name, "before")], subs[(name, "after")] = self.statement()
            if not any(subs.values()) and emit.template.slots:
                return emit.template.fill(lambda s: texts[s.name]), emit.template.precedence, emit.template.operator
            self.temporaries += 1
            void = core.type is None or self.types[core.type].void
            vals: dict = {"n": str(self.temporaries), **texts, "ret": "" if void else self.type(core.type, None)}
            self.statements[-1][0].append(
                self.fill(emit.named["hoistedVoid" if void and "hoistedVoid" in emit.named else "hoisted"],
                          subs=subs, types=core.types, **vals))
            return self.hoisted_value(core, emit, core.types, **vals)
        texts, subs = {}, {}
        for p in feature.parameters:
            if p.takes == "value":
                self.statements.append(([], []))
                texts[p.name] = self.slot(core, slots[p.name])[0]
                subs[(p.name, "before")], subs[(p.name, "after")] = self.statement()
        loop_p = next(p for p in feature.parameters if p.has("loop"))
        texts[loop_p.name] = self.slot(core, slots[loop_p.name])[0]
        if not any(subs.values()) and emit.template.slots:
            return emit.template.fill(lambda s: texts[s.name]), emit.template.precedence, emit.template.operator
        self.temporaries += 1
        return self.fill(emit.named["hoisted"], subs=subs, types=core.types, n=str(self.temporaries), **texts), 0, ""

    def type_helper(self, name: str | None, type_name: str, number: str = "") -> str:
        """Fills a helper that is written for a type, or one of the type's own named templates."""
        if name not in self.target.type_helpers:
            return self.type(type_name, name)
        found = self.types[type_name]
        emit = next(each for each in self.target.type_helpers[name] if all(each.takes(g, found) for g in each.when))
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

    def source(self, core: Core) -> Core:
        """The expression that this one only passes through, as parentheses do: the target writes
        the two the same way. An object as a type that it inherits from is that object too."""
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
        """Keeps what the body of a function starts and ends with: a contract, and the `(val, emit)` of
        effect wrappers (such as `@realtime`)."""
        kept = self.preconditions if core.feature.contract == "precondition" else self.postconditions
        if core.feature.contract and core not in kept:
            kept.append(core)
        if core.values is None:
            return
        effect_kinds = self.target.language.effect_kinds
        for param, val in zip(core.feature.parameters, core.values):
            if param.kind in effect_kinds and isinstance(val, Core):
                e_emit = self.target.emit(val, self.types)
                if "enter" in e_emit.named and "leave" in e_emit.named and (val, e_emit) not in self.fn_hooks:
                    self.fn_hooks.append((val, e_emit))

    def enter_body_hooks(self, body, texts: list[str]) -> tuple[bool, list[str]]:
        """Emits queued effect entry hooks when needed, returning saved `(fn_entered, fn_leave)` state."""
        saved = (self.fn_entered, list(self.fn_leave))
        active = bool(self.fn_hooks and (not self.in_inline or self.preconditions or self.postconditions
                                         or releases.may_release(self.types, self.borrowed_locals, body)))
        self.fn_entered = active
        self.fn_leave.clear()
        if active:
            for val, e_emit in self.fn_hooks:
                self.includes.update(e_emit.includes)
                enter_s = e_emit.named["enter"].fill(lambda s, v=val: self.slot(v, s)[0])
                leave_s = e_emit.named["leave"].fill(lambda s, v=val: self.slot(v, s)[0])
                if enter_s and enter_s not in texts:
                    texts.append(enter_s)
                if leave_s and leave_s not in self.fn_leave:
                    self.fn_leave.append(leave_s)
        return saved

    def visit_slot(self, core: Core) -> str:
        """Fills `{visit}` on a type declaration from `visitSlot` (cyclic) or `noVisitSlot` (acyclic)."""
        emit = self.target.emit(core, self.types)
        tp = next((p for p in core.feature.parameters if p.has("declares") and p.takes == "TypeName"), None)
        owner = core.types.get(tp.of) if tp is not None else None
        key = "visitSlot" if any(releases.owned(self.types, owner)) else "noVisitSlot"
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
            body = next((core.values[i] for i, p in enumerate(feature.parameters) if p.has("body")), None)
            if body is None:
                body = next((core.values[i] for i, p in enumerate(feature.parameters)
                             if p.takes == "code" and not p.has("binds")), [])
            lines = ([] if not self.scopes or flow_analysis.ends(body, "any")
                     else [self.release(local) for local in reversed(self.scopes[-1])])
            if feature.annotation("constructor") is not None:
                for p, old in self.saved_emitted.items():
                    p.emitted = old
                    self.boxed_active.discard(p)
        self.released = bool(lines)
        return slot.separator.join(lines)

    def symbol(self, type: Type) -> str:
        """The name in the target of a type that a program declares. An instance of a generic class
        has its type arguments in its name, as an instance of a generic function has."""
        return self.target.symbol(type.module, type.word, [*type.arguments.values()])
