"""Path-sensitive linear resource obligation checker for `@closes` methods and parameters (`E0141`), and in the same way
where a variable has a task that nothing has joined yet."""

from functools import cache, partial, reduce

from . import flow_analysis, releases
from .flow_analysis import marked, steps
from .inference import Core
from .loader import VALUE, split
from .symbol_table import CheckError, Local, Word

CLOSED, STORED, ABSENT, OPEN, MAYBE, LENT = range(6)  # LENT: open, and closed by other code
UNCLOSED = (OPEN, MAYBE)
OTHER = Local("", "", False)  # stands for a @closes field that this code can't close
LOST, FAILS = " before being overwritten", " if an error occurs"


def join_state(a: int, b: int, optional: bool) -> int:
    if a == b:
        return a
    if optional and {a, b} == {OPEN, ABSENT}:
        return OPEN
    if LENT in (a, b) and {a, b} <= {LENT, ABSENT, STORED}:
        return LENT
    if a in (ABSENT, STORED, CLOSED) and b in (ABSENT, STORED, CLOSED):
        return CLOSED if CLOSED in (a, b) else STORED
    return CLOSED if isinstance(a, Local) or isinstance(b, Local) else MAYBE  # it isn't always the object of that field


def closing(types, name: str | None) -> dict[str, str]:
    """The fields that an object of a type has to close, with their types where this code can use them."""
    return {f: each.fields.get(f, [""])[0] for each in types.chain(name) for f in each.shape.get("closing", ())}


def own_fields(checker) -> dict[str, Local]:
    """What stands for each of those fields of the object that a function is called on."""
    given = closing(checker.types, checker.table.owner) if checker.object is not None else {}
    return {name: Local(f"{checker.object.text}.{name}", type, False) for name, type in given.items()}


class ClosesFlow:
    """Path-sensitive linear resource obligation analyzer for `@closes` types (`E0141`). `fields` has what stands for
    each `@closes` field of the object that the function is called on, and that is the state of a variable that has the
    same object as the field."""

    def __init__(self, checker, closes_params: list[Local], info_fn, tag: str, fields: dict[str, Local] | None = None):
        self.checker, self.closes_params, self.info_fn, self.tag = checker, closes_params, info_fn, tag
        self.fields, self.own, self.ends = fields or {}, [*(fields or {}).values()], False
        self.declaration: Core | None = None
        self.receivers = cache(lambda: releases.receivers(checker, self.declaration))
        self.info = cache(lambda name: info_fn(checker, name) if name else (False, False))
        self.handlers: list[dict] = []
        self.loops: list[dict] = []
        self.getters: dict[Core, tuple[dict, int]] = {}  # the function that gets a value, and as which parameter

    def join(self, envs: list[dict | None]) -> dict[Local, int] | None:
        live = [each for each in envs if each is not None]
        return {loc: reduce(partial(join_state, optional=self.info(loc.type)[1]), (each[loc] for each in live))
                for loc in live[0] if all(loc in each for each in live)} if live else None

    def root_local(self, core, env: dict | None = None) -> Local | None:
        core = releases.itself(self.checker.language, core) if isinstance(core, Core) else core
        name = flow_analysis.member(core, "Field") if isinstance(core, Core) else None
        if name and isinstance(on := core.values[0], Core) and name in closing(self.checker.types, on.type):
            return self.fields.get(name if flow_analysis.variable(on, True) is self.checker.object else "", OTHER)
        loc = core if isinstance(core, Local) else flow_analysis.variable(core, True)
        return held if isinstance(held := (env or {}).get(loc), Local) else loc

    def refuse(self, word: Word, text: str) -> None:
        raise CheckError(word, "E0141", text)

    def closes(self, function: dict, receiver) -> bool:
        """Whether a method closes the object that it is called on."""
        return bool(function.get("closes"))

    def did(self, node: Core, env: dict[Local, int]) -> None:
        """What a node does to variables beside that. If it throws, it can have done it already."""

    def within(self, env: dict[Local, int], outer) -> dict[Local, int]:
        """What stays known where only these variables are left."""
        return {each: state for each, state in env.items() if each in outer}

    def ensure_closed(self, env: dict[Local, int], locs, word: Word, tail: str) -> None:
        for loc in locs:
            stays = loc in self.own and not (
                self.ends or tail == LOST or tail == FAILS and self.checker.table.own.get("constructor"))
            if (st := env.get(loc)) in (CLOSED, MAYBE) and stays:
                self.refuse(word, f"'{loc.text}' is closed{tail}: only a function with '{self.tag}' can leave it so")
            if st in UNCLOSED and not stays:
                verb = "may not be" if st == MAYBE or tail.startswith(" if") else "must be"
                given = f": what keeps it says '{self.tag}' on that parameter" * bool(self.checker.table.own["types"])
                self.refuse(word, f"'{loc.text}' {verb} closed{tail}{given}")

    def check_alive(self, env: dict[Local, int], loc: Local | None, word: Word) -> None:
        if (st := env.get(loc)) in (CLOSED, MAYBE):
            self.refuse(word, f"'{loc.text}' {'may already be' if st == MAYBE else 'was already'} closed")

    def check_own(self, env: dict[Local, int], loc: Local, word: Word) -> None:
        if env.get(loc) == LENT:
            self.refuse(word, "only the code that has to close this object can close it or give it away")

    def check_given(self, loc: Local | None, word: Word) -> None:
        if loc is not None and loc.borrowed and loc not in self.closes_params:
            self.refuse(word, f"'{loc.text}' is borrowed: mark parameter '{loc.text}' with '{self.tag}'")

    def run(self, declaration: Core) -> bool:
        """Follows the code of a function. Whether this is one: what a closure runs isn't."""
        self.declaration = declaration
        body_node = flow_analysis.within(declaration, lambda each: each.has("body") and each.takes == "code")
        if body_node is None:
            return False
        own, type, env = self.checker.table.own, self.checker.table.owner, dict.fromkeys(self.closes_params, OPEN)
        destroys = self.checker.object is not None and not body_node.feature.declares  # not a program's start
        self.ends = destroys or bool(own.get("closes"))
        env.update({self.checker.object: STORED} if destroys else {})
        for each in filter(lambda each: each.feature.inherits, flow_analysis.every([value for parameter, value in zip(
                body_node.feature.parameters, body_node.values) if not parameter.has("body")])):
            self.expr(each, env, False)  # the parent's constructor, before the fields have their initial values
        for name, loc in self.fields.items():
            field = own.get("constructor") and self.checker.types[type].fields.get(name)
            empty = field and (field[2] or self.info(loc.type)[1])
            env[loc] = STORED if destroys and self.info(type)[0] else ABSENT if empty else OPEN
        after = self.stmts(marked(body_node, "body"), env, body_node.word)
        if after is not None:
            self.ensure_closed(after, list(after), body_node.word, " before leaving this function")
        return True

    def may_throw(self, node: Core) -> bool:
        return self.checker.language.handler is not None and releases.throws(self.checker.types, node)

    def emit_exit(self, kind: str, env: dict[Local, int], word: Word) -> None:
        loop = None if kind in ("err", "ret") else self.loops[-1] if kind == "brk" else next(
            each for each in reversed(self.loops) if each["loop"])
        outer = next((each for each in reversed(self.handlers) if kind == "err" or each["fin"] and (
            loop is None or each["loops"] > loop["depth"])), None)
        env, frame = dict(env), outer or loop or {"outer": ()}  # what ends on this way out goes on where the code does
        self.ensure_closed(env, [each for each in env if each not in frame["outer"]], word, FAILS if (
            kind == "err") else " before exiting" if loop is None else " before leaving")
        if frame is outer or loop:
            env = self.within(env, frame["outer"])
            frame[kind].append((env, word) if frame is outer else env)

    def apply_truth(self, env: dict[Local, int], cond: Core, truth: bool) -> dict[Local, int]:
        null = {self.fields.get(each[1] if each[0] is self.checker.object else "") if isinstance(each, tuple) else
                self.root_local(each, env) for each in self.checker.facts(cond, truth, True)}
        return {loc: ABSENT if loc in null and self.info(loc.type)[1] else state for loc, state in env.items()}

    def stmts(self, items: list, env: dict[Local, int] | None, word: Word) -> dict[Local, int] | None:
        owned = []
        for item in items:
            if env is None:
                break
            env = self.stmt(item, env, owned)
        if env is not None:
            self.ensure_closed(env, owned, word, " before leaving this scope")
            for loc in owned:
                env.pop(loc, None)
        return env

    def stmt(self, node: Core, env: dict[Local, int], owned: list[Local]) -> dict[Local, int] | None:
        feat = node.feature
        if feat.handles is not None:
            return self.handles(node, env)
        if (scope := marked(node, "scope")) is not None:
            return self.stmts(scope, env, node.word)
        if len(node.values) == 1 and feat.parameters[0].takes == "code" and isinstance(node.values[0], Core):
            return self.stmt(node.values[0], env, owned)
        if (lv := feat.annotation("exits")) is not None:
            self.emit_exit("cont" if "loop" in lv.words() else "brk", env, node.word)
            return None
        if (end := feat.annotation("terminates")) is not None and not end.values and not end.named:
            is_err = self.checker.language.error_effect in feat.effects
            self.operands(node, env, False if is_err else "store")
            self.emit_exit("err" if is_err else "ret", env, node.word)
            return None
        if "Variable" in feat.declares and not feat.weak:
            loc = marked(node, "declares")
            init = next((v for p, v in flow_analysis.operands(node) if p.takes == "value"), None)
            st = self.eval_init(init, env) if init is not None else ABSENT
            if self.info(loc.type)[0]:
                env[loc] = st
                owned.append(loc)
            return env
        if feat.scrutinee is not None:
            return self.switch_stmt(node, env)
        if any(p.has("loop") for p in feat.parameters):
            return self.loop_stmt(node, env)
        if feat.condition is not None:
            return self.join([self.stmt(arm, each, []) if isinstance(arm, Core) else each
                              for arm, each in self.guarded(node, env)])
        self.operands(node, env)
        if feat.weak and "Variable" in feat.declares:
            of = self.root_local(next(v for p, v in zip(feat.parameters, node.values) if p.takes == "value"))
            self.check_alive(env, of, node.word)
            env.update({marked(node, "declares"): LENT} if env.get(of) in (*UNCLOSED, LENT) else {})
        return env

    def operands(self, node: Core, env: dict[Local, int], consume: str | bool = False) -> None:
        for _, value in flow_analysis.in_order(node):
            self.expr(value, env, consume)

    def guarded(self, node: Core, env: dict[Local, int]) -> list[tuple]:
        """The two arms of a condition, each with what is known where it runs."""
        cond = node.values[node.feature.order[node.feature.condition]]
        self.expr(cond, env, False)
        return [(next((v for p, v in zip(node.feature.parameters, node.values) if p.guard is truth), None),
                 self.apply_truth(env, cond, truth)) for truth in (True, False)]

    def eval_init(self, init: Core, env: dict[Local, int]) -> int:
        if (held := self.root_local(init, env)) in self.own and self.expr(init, env, False) is not None:
            return held
        if held is not None and held.weak and env.get(held) == LENT and self.expr(init, env, False):
            return LENT
        res = self.expr(init, env, "transfer")
        return res if res in (ABSENT, STORED, OPEN) else (OPEN if self.info(init.type)[0] else STORED)

    def switch_stmt(self, node: Core, env: dict[Local, int]) -> dict[Local, int] | None:
        self.expr(node.values[node.feature.scrutinee], env, False)
        frame = {"loop": False, "depth": len(self.loops), "outer": set(env), "brk": [], "cont": []}
        self.loops.append(frame)
        outs = [self.stmts(steps(a), dict(env), a.word)
                for a in marked(node, "matches", "code") if a.feature.generated != "unreachable"]
        self.loops.pop()
        return self.join(outs + frame["brk"])

    def loop_stmt(self, node: Core, env: dict[Local, int]) -> dict[Local, int] | None:
        feat = node.feature
        body = marked(node, "loop")
        cond = flow_analysis.loop_test(node)
        step = next((v for p, v in flow_analysis.operands(node) if p.takes == "value" and p.guard is True), None)
        cur, before, exits = None, dict(env), []
        frame = {"loop": True, "depth": len(self.loops), "outer": set(env), "brk": [], "cont": []}

        def test(state: dict[Local, int]) -> dict[Local, int]:
            self.expr(cond, state, False)
            exits.extend([self.apply_truth(state, cond, False)] * (not flow_analysis.always(cond, True)))
            return self.apply_truth(state, cond, True)

        self.loops.append(frame)
        while before != cur:
            cur = before
            frame["cont"].clear()
            back = self.stmt(body, dict(cur) if feat.condition is None else test(cur), [])
            back = self.join([back, *frame["cont"]])
            if back is not None and feat.condition is None:
                back = test(back)
            elif back is not None and step is not None:
                self.expr(step, back, False)
            before = self.join([cur, back])
        self.loops.pop()
        return self.join(exits + frame["brk"])

    def handles(self, node: Core, env: dict[Local, int]) -> dict[Local, int] | None:
        _, g_idx, h_idx, c_idx = node.feature.handles
        handlers, cleanup = node.values[h_idx], node.values[c_idx] or []
        frame = {"err": [], "ret": [], "brk": [], "cont": [], "fin": bool(cleanup), "loops": len(self.loops),
                 "outer": set(env)}
        self.handlers.append(frame)
        norm = self.stmt(node.values[g_idx], dict(env), [])
        caught, frame["err"] = frame["err"], []
        outs = [norm]
        if handlers:
            c_in = self.join([e for e, _ in caught]) if caught else dict(env)
            outs += [self.stmt(steps(h), dict(c_in), []) for h in handlers]
        uncaught = caught * (not flow_analysis.catches_all(node)) + frame["err"]
        self.handlers.pop()
        norm_after = self.stmts(cleanup, self.join(outs), node.word)
        for kind, items in (("err", uncaught), ("ret", frame["ret"]), ("brk", frame["brk"]), ("cont", frame["cont"])):
            for e, w in items:
                if (fin_e := self.stmts(cleanup, dict(e), node.word)) is not None:
                    self.emit_exit(kind, fin_e, w)
        return norm_after

    def expr(self, node: Core, env: dict[Local, int], consume) -> int | None:
        feat = node.feature
        if feat.callable == "statements" and node.closure is not None:
            lent = {}
            for cap in node.closure["captures"]:
                loc = cap.source or cap
                given = () if isinstance(env.get(loc), Local) else None  # nothing but the object of the field closes it
                if env.get(loc) in (*UNCLOSED, LENT) and not (
                        cap.boxed or cap.weak or self.checker.language.box_effects <= node.closure["forbids"]):
                    given = self.receivers()(node)
                for call, at in given or ():
                    self.checker.lent.append((call, at, node.word, f"'{loc.text}' must be closed here, but "
                                              f"'{releases.called(call)['name']}' can keep the closure that has it"))
                if given is not None:
                    lent[loc] = LENT
                    continue
                self.check_alive(env, loc, node.word)
                if env.get(loc) in (*UNCLOSED, LENT):  # the closure could close the object a second time
                    self.refuse(node.word, f"'{loc.text}' must be closed here, not captured while open")
            inner = ClosesFlow(self.checker, [], self.info_fn, self.tag)
            inner.declaration = self.declaration
            if (after := inner.stmt(marked(node, "body"), lent, [])) is not None:
                inner.ensure_closed(after, list(after), node.word, " before leaving this closure")
            return STORED
        if feat.generated == "temporary":
            loc, init, res = node.values[0], node.values[1], node.values[2]
            st, tracked = self.eval_init(init, env), self.info(loc.type)[0]
            if tracked:
                env[loc] = st
            out = self.expr(res, env, consume)
            if tracked:
                self.ensure_closed(env, [loc], node.word, " before leaving this expression")
                env.pop(loc, None)
            return out
        if feat.generated == "sequence":
            self.expr(node.values[0], env, False)
            return self.expr(node.values[1], env, consume)
        if feat.assigns:
            return self.assign_expr(node, env)
        if feat.setter_for is not None:
            vals = [v for p, v in flow_analysis.operands(node) if p.takes == "value"]
            for v in vals:
                self.expr(v, env, "store" if v is vals[-1] else False)
            self.did(node, env)
            if self.may_throw(node):
                self.emit_exit("err", env, node.word)
            return STORED
        if feat.condition is not None and feat.kind == VALUE:
            arms = self.guarded(node, env)
            t_r, e_r = (self.expr(arm, each, consume) if isinstance(arm, Core) else ABSENT for arm, each in arms)
            merged = self.join([each for _, each in arms])
            env.clear()
            env.update(merged)
            return join_state(STORED if t_r is None else t_r, STORED if e_r is None else e_r, self.info(node.type)[1])
        if self.checker.language.converts(feat):
            return self.expr(node.values[0], env, consume)
        if (loc := self.root_local(node, env)) is not None:
            self.operands(node, env)
            self.check_alive(env, loc, node.word)
            state = env.get(loc, STORED)
            if loc is OTHER and consume or loc in self.own and state != ABSENT and consume in ("transfer", "store"):
                self.refuse(node.word, f"'{flow_analysis.member(node, "Field") or loc.text}' belongs to its object, "
                                       f"which has to close it: no other code can close, keep or replace it")
            if consume:
                self.check_own(env, loc, node.word)
            if state == OPEN and consume in ("close", "transfer", "store"):
                self.checker.moved.add(loc)
                env[loc] = STORED if consume == "store" else CLOSED
                return OPEN if consume == "transfer" else env[loc]
            return state
        if not feat.parameters and self.info(node.type)[1]:
            return ABSENT
        if any(p.takes == "Field" and p.has("memberOf") for p in feat.parameters):
            self.operands(node, env)
            return STORED
        fn = releases.called(node)
        if feat.callable in ("reference", "bound"):
            self.operands(node, env)
            if fn.get("closes") or fn.get("closes_params"):
                self.refuse(node.word, f"'{fn['name']}' uses '{self.tag}' and can't be a function value")
            return STORED
        closed = []
        for p, v in zip(feat.parameters, node.values):
            if p.takes == "Arguments":
                closed = [v[idx] for idx in fn.get("closes_params", ()) if idx < len(v)]
                self.getters.update({releases.itself(self.checker.language, each): (fn, at)
                                     for at, each in enumerate(v) if isinstance(each, Core)})
            elif p.takes == "Variable" and not p.has("declares") and isinstance(v, Local):
                self.check_alive(env, v, node.word)
        recv = next((v for p, v in zip(feat.parameters, node.values)
                     if p.takes in ("value", "Variable") and not p.has("declares")), None)
        ends = self.closes(fn, recv)
        for p, v in flow_analysis.in_order(node):
            self.expr(v, env, "close" if v in closed else "recv_close" if ends and p is feat.parameters[0] else False)
        if ends:
            loc, own = self.root_local(recv, env), self.checker.table.own
            if loc is not self.checker.object or not (
                    loc in env or own.get("closes") or own.get("constructor") and self.own):
                self.check_given(loc, node.word)
            else:
                parents = any(p.has("super") for p in feat.parameters)
                for name, each in self.fields.items():
                    if not parents or name not in self.checker.types[self.checker.table.owner].fields:
                        self.check_alive(env, each, node.word)
                        env[each] = CLOSED
            if loc in env:
                self.check_alive(env, loc, node.word)
                self.check_own(env, loc, node.word)
                env[loc] = CLOSED
        self.did(node, env)
        if self.may_throw(node):
            self.emit_exit("err", env, node.word)
        if self.info(node.type)[0] and (fn or feat.callable == "apply") and not feat.accessor:
            if not consume:
                self.refuse(node.word, releases.unclosed(self.checker.language, node, self.tag,
                                                         *self.getters.get(node, ({}, 0))))
            return OPEN
        return STORED

    def assign_expr(self, node: Core, env: dict[Local, int]) -> int:
        p_idx, v_idx = node.feature.assigns[0]
        if v_idx is None:
            self.expr(node.values[p_idx], env, False)
            return STORED
        left, rhs = node.values[p_idx], node.values[v_idx]
        if (loc := self.root_local(left)) is not None and loc is not OTHER:
            self.check_given(source := self.root_local(rhs, env) if loc in self.own else None, node.word)
            st = self.eval_init(rhs, env) if loc not in self.own else (
                ABSENT if self.expr(rhs, env, "transfer") == ABSENT else OPEN)
            self.ensure_closed(env, [loc], node.word, LOST)
            env.update({v: loc if v is source else CLOSED for v, held in env.items() if v is source or held is loc})
            if self.info(loc.type)[0]:
                env[loc] = st
            return STORED
        self.expr(left, env, "store") if loc is OTHER else self.operands(left, env)
        self.expr(rhs, env, not releases.is_weak_expr(self.checker.types, left) and "store")
        return STORED


class Tasks(ClosesFlow):
    """Where a variable can have a task that nothing has joined yet. A method of a task that has an effect joins it. A
    task that nothing joins goes on when its variable ends or gets another value, and is `left` from there on."""

    def __init__(self, checker):
        super().__init__(checker, [], lambda checker, type: (self.has(type), type not in self.names), "")
        self.names = checker.language.tasks
        self.open: dict[Core, set[Local]] = {}  # the variables with such a task after each node
        self.left: dict[Local, Local] = {}  # by variable, what stands for the tasks that it had and that go on
        self.words: dict[Local, Word] = {}  # where a variable lets go of its task, the first of these places

    def has(self, type: str | None) -> bool:
        """Whether a value of a type is a task, or can be one."""
        return split(self.checker.language.present(type))[0] in self.names

    def refuse(self, word: Word, text: str) -> None:
        pass

    def ensure_closed(self, env: dict[Local, int], locs, word: Word, tail: str) -> None:
        for each in locs:
            if env.get(each) in UNCLOSED and each not in self.left.values():
                self.words.setdefault(each, word)
                env[self.left.setdefault(each, Local(each.text, each.type, True))] = OPEN

    def within(self, env: dict[Local, int], outer) -> dict[Local, int]:
        return super().within(env, {*outer, *self.left.values()})

    def join(self, envs: list[dict | None]) -> dict[Local, int] | None:
        after = super().join(envs)
        for each in envs if after is not None else ():
            after.update((local, state) for local, state in (each or {}).items() if local in self.left.values())
        return after

    def closes(self, function: dict, receiver) -> bool:
        return isinstance(receiver, Core | Local) and self.has(receiver.type) and bool(function.get("effects"))

    def saw(self, node: Core, env: dict[Local, int] | None) -> None:
        open = self.open.setdefault(node, set())
        open.update(each for each, state in (env or {}).items() if state in UNCLOSED)

    def expr(self, node: Core, env: dict[Local, int], consume) -> int | None:
        state = None if node.closure and "captures" in node.closure else super().expr(node, env, consume)
        self.saw(node, env)
        return state

    def assign_expr(self, node: Core, env: dict[Local, int]) -> int:
        state = super().assign_expr(node, env)
        self.saw(node.values[node.feature.assigns[0][0]], env)  # the place is written to after the value is there
        return state

    def stmt(self, node: Core, env: dict[Local, int], owned: list[Local]) -> dict[Local, int] | None:
        after = super().stmt(node, env, owned)
        self.saw(node, after)
        return after
