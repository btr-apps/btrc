"""Path-sensitive linear resource obligation checker for `@closes` methods and parameters (`E0141`)."""

from __future__ import annotations

from . import flow_analysis
from .flow_analysis import every
from .inference import Core
from .loader import VALUE
from .symbol_table import CheckError, Local, Word

CLOSED, STORED, ABSENT, OPEN, MAYBE = range(5)
UNCLOSED = (OPEN, MAYBE)


def join_state(a: int, b: int, optional: bool) -> int:
    if a == b:
        return a
    if optional and {a, b} == {OPEN, ABSENT}:
        return OPEN
    if a in (ABSENT, STORED, CLOSED) and b in (ABSENT, STORED, CLOSED):
        return CLOSED if CLOSED in (a, b) else STORED
    return MAYBE


def join_envs(envs: list, opts: dict[Local, bool]) -> dict[Local, int] | None:
    live = [e for e in envs if e is not None]
    if not live:
        return None
    out = dict(live[0])
    for nxt in live[1:]:
        for loc in list(out):
            if loc in nxt:
                out[loc] = join_state(out[loc], nxt[loc], opts.get(loc, False))
            else:
                del out[loc]
    return out


def null_facts(cond: Core, truth: bool) -> set[Local]:
    """Optional locals proven null (ABSENT) when `cond` evaluates to `truth`."""
    if not isinstance(cond, Core) or cond.values is None:
        return set()
    feat = cond.feature
    if feat.logic == "negation":
        return null_facts(cond.values[0], not truth)
    if feat.logic == "conjunction":
        return null_facts(cond.values[0], True) | null_facts(cond.values[1], True) if truth else set()
    if feat.logic == "disjunction":
        return null_facts(cond.values[0], False) | null_facts(cond.values[1], False) if not truth else set()
    if not truth and (nar := feat.annotation("narrows")) is not None:
        idx = feat.by_name[str(nar.values[0])]
        loc = flow_analysis.variable(cond.values[idx], True)
        return {loc} if loc is not None else set()
    return set()


class ClosesFlow:
    """Path-sensitive linear resource obligation analyzer for `@closes` types (`E0141`)."""

    def __init__(self, checker, closes_params: list[Local], info_fn, tag: str):
        self.checker = checker
        self.closes_params = closes_params
        self.info_fn = info_fn
        self.tag = tag
        self.opts: dict[Local, bool] = {}
        self.cache: dict[str, tuple[bool, bool]] = {}
        self.handlers: list[dict] = []
        self.loops: list[dict] = []
        self.own_closes = bool(checker.table.own.get("closes"))
        self.self_local = checker.object
        self.err_eff = checker.language.error_effect

    def info(self, type_name: str | None) -> tuple[bool, bool]:
        if not type_name:
            return False, False
        if type_name not in self.cache:
            self.cache[type_name] = self.info_fn(self.checker, type_name)
        return self.cache[type_name]

    def root_local(self, core) -> Local | None:
        while isinstance(core, Core) and core.values and (
                core.feature.cast or core.feature in self.checker.language.narrowed
                or core.feature in self.checker.language.implicit):
            core = core.values[0]
        return flow_analysis.variable(core, True)

    def ensure_closed(self, env: dict[Local, int], locs, word: Word, tail: str) -> None:
        for loc in locs:
            if (st := env.get(loc)) in UNCLOSED:
                verb = "may not be" if st == MAYBE or tail.startswith(" if") else "must be"
                raise CheckError(word, "E0141", f"'{loc.text}' {verb} closed{tail}")

    def check_alive(self, env: dict[Local, int], loc: Local, word: Word) -> None:
        if (st := env.get(loc)) in (CLOSED, MAYBE):
            raise CheckError(word, "E0141", f"'{loc.text}' {'may already be' if st == MAYBE else 'was already'} closed")

    def run(self, declaration: Core) -> None:
        body_node = next((n for n in every(declaration) if n.feature.callable != "statements"
                          and any(p.has("body") and p.takes == "code" for p in n.feature.parameters)), None)
        if body_node is None:
            return
        env: dict[Local, int] = {}
        for loc in self.closes_params:
            self.opts[loc] = self.info(loc.type)[1]
            env[loc] = OPEN
        body = next(v for p, v in zip(body_node.feature.parameters, body_node.values) if p.has("body"))
        if (after := self.stmts(body, env, body_node.word)) is not None:
            self.ensure_closed(after, list(after), body_node.word, " before leaving this function")

    def may_throw(self, node: Core) -> bool:
        if not self.err_eff or self.checker.language.handler is None or node.feature.kind != VALUE:
            return False
        if node.feature.callable in ("reference", "bound"):
            return False
        if node.feature.callable == "apply":
            tgt = next(v for p, v in zip(node.feature.parameters, node.values)
                       if p.takes == "value" and p.kind != node.feature.variadic)
            while isinstance(tgt, Core) and tgt.feature.cast:
                tgt = tgt.values[0]
            return self.err_eff not in self.checker.types[tgt.type].forbids
        fn = next((v for p, v in zip(node.feature.parameters, node.values)
                   if p.takes == "Function" and not p.has("declares") and isinstance(v, dict)
                   and ("tag" not in v or node.feature.default_argument)), None)
        return fn is not None and self.err_eff not in fn.get("forbids", ()) and (
            "names" not in fn or self.err_eff in fn.get("effects", ()))

    def emit_exit(self, kind: str, env: dict[Local, int], word: Word) -> None:
        if kind == "err":
            if self.handlers:
                self.handlers[-1]["err"].append((dict(env), word))
            else:
                self.ensure_closed(env, list(env), word, " if an error occurs")
        elif kind == "ret":
            if fin := next((h for h in reversed(self.handlers) if h["fin"]), None):
                fin["ret"].append((dict(env), word))
            else:
                self.ensure_closed(env, list(env), word, " before exiting")
        else:
            tgt = next(f for f in reversed(self.loops) if f["loop"]) if kind == "cont" else self.loops[-1]
            if fin := next((h for h in reversed(self.handlers) if h["fin"] and h["loops"] > tgt["depth"]), None):
                fin[kind].append((dict(env), word))
            else:
                self.ensure_closed(env, [k for k in env if k not in tgt["outer"]], word, " before leaving")
                tgt[kind].append({k: v for k, v in env.items() if k in tgt["outer"]})

    def apply_truth(self, env: dict[Local, int], cond: Core, truth: bool) -> dict[Local, int]:
        out = dict(env)
        for loc in null_facts(cond, truth):
            if loc in out and self.opts.get(loc):
                out[loc] = ABSENT
        return out

    def stmts(self, items: list, env: dict[Local, int] | None, word: Word, owned: list[Local] | None = None):
        scoped = owned is None
        owned = [] if scoped else owned
        for item in items:
            if env is None:
                break
            env = self.stmt(item, env, owned)
        if env is not None and scoped and owned:
            self.ensure_closed(env, owned, word, " before leaving this scope")
            for loc in owned:
                env.pop(loc, None)
        return env

    def stmt(self, node: Core, env: dict[Local, int], owned: list[Local]) -> dict[Local, int] | None:
        feat = node.feature
        if feat.handles is not None:
            return self.handles(node, env)
        if any(p.has("scope") for p in feat.parameters):
            return self.stmts(next(v for p, v in zip(feat.parameters, node.values) if p.has("scope")), env, node.word)
        if len(node.values) == 1 and feat.parameters[0].takes == "code" and isinstance(node.values[0], Core):
            return self.stmt(node.values[0], env, owned)
        if (lv := feat.annotation("exits")) is not None:
            self.emit_exit("cont" if "loop" in lv.words() else "brk", env, node.word)
            return None
        if (end := feat.annotation("terminates")) is not None and not end.values and not end.named:
            is_err = bool(self.err_eff and self.err_eff in feat.effects)
            for p, v in zip(feat.parameters, node.values):
                if p.takes == "value" and isinstance(v, Core):
                    self.expr(v, env, False if is_err else "store")
            self.emit_exit("err" if is_err else "ret", env, node.word)
            return None
        if "Variable" in feat.declares and not feat.weak:
            loc = next(v for p, v in zip(feat.parameters, node.values) if p.has("declares") and isinstance(v, Local))
            init = next((v for p, v in zip(feat.parameters, node.values)
                         if p.takes == "value" and isinstance(v, Core)), None)
            st = self.eval_init(init, env) if init is not None else ABSENT
            if (ci := self.info(loc.type))[0]:
                self.opts[loc] = ci[1]
                env[loc] = st
                owned.append(loc)
            return env
        if feat.scrutinee is not None:
            return self.switch_stmt(node, env)
        if any(p.has("loop") for p in feat.parameters):
            return self.loop_stmt(node, env)
        if feat.condition is not None:
            cond = node.values[feat.order[feat.condition]]
            self.expr(cond, env, False)
            t_p = next((v for p, v in zip(feat.parameters, node.values) if p.guard is True), None)
            e_p = next((v for p, v in zip(feat.parameters, node.values) if p.guard is False), None)
            t_e = self.apply_truth(env, cond, True)
            e_e = self.apply_truth(env, cond, False)
            return join_envs([self.stmt(t_p, t_e, []) if isinstance(t_p, Core) else t_e,
                              self.stmt(e_p, e_e, []) if isinstance(e_p, Core) else e_e], self.opts)
        for p, v in zip(feat.parameters, node.values):
            if p.takes == "value" and isinstance(v, Core):
                self.expr(v, env, False)
        return env

    def eval_init(self, init: Core, env: dict[Local, int]) -> int:
        res = self.expr(init, env, "transfer")
        return res if res in (ABSENT, STORED, OPEN) else (OPEN if self.info(init.type)[0] else STORED)

    def switch_stmt(self, node: Core, env: dict[Local, int]) -> dict[Local, int] | None:
        self.expr(node.values[node.feature.scrutinee], env, False)
        arms = next(v for p, v in zip(node.feature.parameters, node.values) if p.has("matches") and p.takes == "code")
        frame = {"loop": False, "depth": len(self.loops), "outer": set(env), "brk": [], "cont": []}
        self.loops.append(frame)
        try:
            outs = [self.stmts(next((v for p, v in zip(a.feature.parameters, a.values)
                                     if p.takes == "code" and not p.has("binds")), []), dict(env), a.word)
                    for a in arms if a.feature.generated != "unreachable"]
        finally:
            self.loops.pop()
        return join_envs(outs + frame["brk"], self.opts)

    def loop_stmt(self, node: Core, env: dict[Local, int]) -> dict[Local, int] | None:
        feat = node.feature
        body = next(v for p, v in zip(feat.parameters, node.values) if p.has("loop"))
        cond = next((v for p, v in zip(feat.parameters, node.values)
                     if p.takes == "value" and p.guard is None and isinstance(v, Core)), None)
        step = next((v for p, v in zip(feat.parameters, node.values)
                     if p.takes == "value" and p.guard is True and isinstance(v, Core)), None)
        cur, exits = dict(env), []
        frame = {"loop": True, "depth": len(self.loops), "outer": set(env), "brk": [], "cont": []}
        self.loops.append(frame)
        try:
            while True:
                frame["cont"].clear()
                if feat.condition is None:
                    back = join_envs([self.stmt(body, dict(cur), []), *frame["cont"]], self.opts)
                    if back is not None and cond is not None:
                        self.expr(cond, back, False)
                        exits.append(self.apply_truth(back, cond, False))
                        nxt = join_envs([cur, self.apply_truth(back, cond, True)], self.opts)
                    else:
                        nxt = cur
                else:
                    if cond is not None:
                        self.expr(cond, cur, False)
                        exits.append(self.apply_truth(cur, cond, False))
                    b_in = self.apply_truth(cur, cond, True) if cond is not None else dict(cur)
                    back = join_envs([self.stmt(body, b_in, []), *frame["cont"]], self.opts)
                    if back is not None and step is not None:
                        self.expr(step, back, False)
                    nxt = join_envs([cur, back], self.opts) if back is not None else cur
                if nxt == cur:
                    break
                cur = nxt
        finally:
            self.loops.pop()
        return join_envs(exits + frame["brk"], self.opts)

    def handles(self, node: Core, env: dict[Local, int]) -> dict[Local, int] | None:
        eff_name, g_idx, h_idx, c_idx = node.feature.handles
        handlers, cleanup = node.values[h_idx], node.values[c_idx]
        all_err = any(isinstance(h, Core) and h.resolve(p.of)[1] == p.subtype
                      for h in handlers for p in h.feature.parameters if p.subtype is not None)
        outer = set(env)
        frame = {"err": [], "ret": [], "brk": [], "cont": [], "fin": bool(cleanup), "loops": len(self.loops)}
        self.handlers.append(frame)
        norm = self.stmt(node.values[g_idx], dict(env), [])
        caught = []
        for e, w in frame["err"]:
            self.ensure_closed(e, [k for k in e if k not in outer], w, " if an error occurs")
            caught.append(({k: v for k, v in e.items() if k in outer}, w))
        frame["err"].clear()
        outs = [norm] if norm is not None else []
        if handlers:
            c_in = join_envs([e for e, _ in caught], self.opts) if caught else dict(env)
            outs += [self.stmt(next(v for p, v in zip(h.feature.parameters, h.values) if p.takes == "code"),
                               dict(c_in), []) for h in handlers]
        uncaught = list(frame["err"]) if (eff_name == self.err_eff and all_err) else caught + list(frame["err"])
        self.handlers.pop()
        if not cleanup:
            for e, w in uncaught:
                self.emit_exit("err", e, w)
            return join_envs(outs, self.opts)
        norm_in = join_envs(outs, self.opts)
        norm_after = self.stmts(cleanup, norm_in, node.word) if norm_in is not None else None
        for kind, items in (("err", uncaught), ("ret", frame["ret"]), ("brk", frame["brk"]), ("cont", frame["cont"])):
            for e, w in items:
                if (fin_e := self.stmts(cleanup, dict(e), node.word)) is not None:
                    self.emit_exit(kind, fin_e, w)
        return norm_after

    def expr(self, node: Core, env: dict[Local, int], consume) -> int | None:
        feat = node.feature
        if feat.callable == "statements" and node.closure is not None:
            for cap in node.closure["captures"]:
                self.check_alive(env, cap, node.word)
                if env.get(cap) in UNCLOSED:
                    raise CheckError(node.word, "E0141", f"'{cap.text}' must be closed here, not captured while open")
            inner = ClosesFlow(self.checker, [], self.info_fn, self.tag)
            body = next(v for p, v in zip(feat.parameters, node.values) if p.has("body"))
            if (after := inner.stmt(body, {}, node.word)) is not None:
                inner.ensure_closed(after, list(after), node.word, " before leaving this closure")
            return STORED
        if feat.generated == "temporary":
            loc, init, res = node.values[0], node.values[1], node.values[2]
            st, ci = self.eval_init(init, env), self.info(loc.type)
            if ci[0]:
                self.opts[loc] = ci[1]
                env[loc] = st
            out = self.expr(res, env, consume)
            if ci[0]:
                self.ensure_closed(env, [loc], node.word, " before leaving this expression")
                env.pop(loc, None)
            return out
        if feat.generated == "sequence":
            self.expr(node.values[0], env, False)
            return self.expr(node.values[1], env, consume)
        if feat.assigns:
            return self.assign_expr(node, env)
        if feat.setter_for is not None:
            vals = [v for p, v in zip(feat.parameters, node.values) if p.takes == "value" and isinstance(v, Core)]
            for v in vals[:-1]:
                self.expr(v, env, False)
            if vals:
                self.expr(vals[-1], env, "store")
            if self.may_throw(node):
                self.emit_exit("err", env, node.word)
            return STORED
        if feat.condition is not None and feat.kind == VALUE:
            cond = node.values[feat.order[feat.condition]]
            self.expr(cond, env, False)
            t_p = next((v for p, v in zip(feat.parameters, node.values) if p.guard is True), None)
            e_p = next((v for p, v in zip(feat.parameters, node.values) if p.guard is False), None)
            t_e, e_e = self.apply_truth(env, cond, True), self.apply_truth(env, cond, False)
            t_r = self.expr(t_p, t_e, consume) if isinstance(t_p, Core) else ABSENT
            e_r = self.expr(e_p, e_e, consume) if isinstance(e_p, Core) else ABSENT
            if (merged := join_envs([t_e, e_e], self.opts)) is not None:
                env.clear()
                env.update(merged)
            return join_state(STORED if t_r is None else t_r, STORED if e_r is None else e_r, self.info(node.type)[1])
        if feat.cast or feat in self.checker.language.implicit or feat in self.checker.language.narrowed:
            return self.expr(node.values[0], env, consume)
        if feat.annotation("lvalue") is not None and len(node.values) == 1 and isinstance(node.values[0], Local):
            loc = node.values[0]
            self.check_alive(env, loc, node.word)
            st = env.get(loc)
            if consume == "recv_close":
                return STORED if st is None else st
            if consume == "close" and st == OPEN:
                env[loc] = CLOSED
                return CLOSED
            if consume == "transfer" and st == OPEN:
                env[loc] = CLOSED
                return OPEN
            if consume == "store" and st == OPEN:
                env[loc] = STORED
                return STORED
            return STORED if st is None else st
        if not feat.parameters and self.info(node.type)[1]:
            return ABSENT
        if any(p.takes == "Field" and p.has("memberOf") for p in feat.parameters):
            for p, v in zip(feat.parameters, node.values):
                if p.takes == "value" and isinstance(v, Core):
                    self.expr(v, env, False)
            return STORED
        fn = next((v for p, v in zip(feat.parameters, node.values)
                   if p.takes == "Function" and not p.has("declares") and isinstance(v, dict)), None)
        if feat.callable in ("reference", "bound"):
            for p, v in zip(feat.parameters, node.values):
                if p.takes == "value" and isinstance(v, Core):
                    self.expr(v, env, False)
            if fn is not None and (fn.get("closes") or fn.get("closes_params")):
                raise CheckError(node.word, "E0141", f"'{fn['name']}' uses '{self.tag}' and can't be a function value")
            return STORED
        c_params = set(fn.get("closes_params", ())) if fn is not None else set()
        for p, v in zip(feat.parameters, node.values):
            if p.takes == "Arguments" and isinstance(v, list):
                for idx, arg in enumerate(v):
                    if isinstance(arg, Core):
                        self.expr(arg, env, "close" if idx in c_params else False)
            elif p.takes == "Variable" and not p.has("declares") and isinstance(v, Local):
                self.check_alive(env, v, node.word)
            elif p.takes == "value" and isinstance(v, Core):
                self.expr(v, env, "recv_close" if (fn and fn.get("closes") and p is feat.parameters[0]) else False)
        if fn is not None and fn.get("closes"):
            recv = next((v for p, v in zip(feat.parameters, node.values)
                         if p.takes in ("value", "Variable") and not p.has("declares")), None)
            loc = recv if isinstance(recv, Local) else self.root_local(recv)
            if loc is not None:
                if loc.borrowed and loc not in self.closes_params:
                    if not (loc is self.self_local and self.own_closes):
                        raise CheckError(node.word, "E0141",
                                         f"'{loc.text}' is borrowed: mark parameter '{loc.text}' with '{self.tag}'")
                elif loc in env:
                    self.check_alive(env, loc, node.word)
                    env[loc] = CLOSED
        if self.may_throw(node):
            self.emit_exit("err", env, node.word)
        if self.info(node.type)[0] and (fn is not None or feat.callable == "apply") and not feat.accessor:
            if not consume:
                raise CheckError(node.word, "E0141", f"resource of type '{self.checker.language.spell(node.type)}' "
                                                     f"must be closed, stored, or returned")
            return OPEN
        return STORED

    def assign_expr(self, node: Core, env: dict[Local, int]) -> int:
        p_idx, v_idx = node.feature.assigns[0]
        if v_idx is None:
            self.expr(node.values[p_idx], env, False)
            return STORED
        left, rhs = node.values[p_idx], node.values[v_idx]
        if (loc := flow_analysis.variable(left, True)) is not None:
            st = self.eval_init(rhs, env)
            if env.get(loc) in UNCLOSED:
                raise CheckError(node.word, "E0141", f"'{loc.text}' must be closed before being overwritten")
            if (ci := self.info(loc.type))[0]:
                self.opts[loc] = ci[1]
                env[loc] = st
            return STORED
        for p, v in zip(left.feature.parameters, left.values):
            if p.takes == "value" and isinstance(v, Core):
                self.expr(v, env, False)
        self.expr(rhs, env, "store")
        return STORED
