"""Checked effects, contracts, and cross-module transitive effect verification.

Core features and declaration wrappers declare @effect tags and @forbids restrictions. Each
declaration's check summarizes its own direct effects and callees without reading other bodies;
effect_graph.py then searches the summaries of the whole program, with its concrete generic instances
and its per-parameter default helpers, so an edit that changes no summary checks nothing else again.
"""

from collections.abc import Iterable, Iterator
from functools import cache, partial, reduce

from . import constant_rules, groups, layout, passed, read_only, releases, replaced, sharing
from .flow_analysis import catches_all, declared, every, given, marked, origin, reassigned, variable, within
from .inference import Core
from .reader import PLACE
from .restrictions import CALLED, CLOSED, HAS, KEPT, OWN, SELF, STATIC, VALUE, WRITE
from .restrictions import advice, covers, ends_later, matching_forbid, plain
from .symbol_table import CheckError, Local, TypeParameter, UserType, Word


def supposed(checker, declaration: Core, asked: Iterable[Core | str], known: list) -> Iterator[tuple]:
    """What is an error in a declaration, or a call to look at, only if groups.py supposes some things, each as
    [the things, the token, the code and the text of the error] or [the things, a row like those in `inner`]. What the
    check without them found for the code stays: which variables give their object away."""
    todo, found = [(each,) for each in asked], (checker.owned, checker.taken)
    for what in todo:
        try:
            made = summarize(checker, declaration, what)
        except CheckError as error:
            yield what, origin(error.word), error.code, str(error)
        else:
            yield from ((what, row) for row in made["inner"] if row not in known)
            todo += [(*what, each) for each in made["asked"] if each not in asked and each not in what]
    checker.owned, checker.taken = found


def summarize(checker, declaration: Core, suppose: tuple[Core | str, ...] = ()) -> dict:
    """Checks direct/virtual effect violations locally and returns a compact summary for BFS.

    `calls` are what it calls, each as [module, label, n, caught + OWN + SELF, token, type arguments...], and at the
    end what is known of the object, if that inherits the method, and of those for its parameters. Some
    labels are more than a declaration: `Vector.push#` is whichever method a call of `Vector.push`
    can run, `Task#` a release of a `Task`, `Task.start$` a release of what `Task.start` returns,
    `Vector.resize@1` the default of a parameter, and `main'1` a closure that `main` makes. `nodes`
    are those that this declaration alone can describe, `inner` the closures with a restriction, each
    with a text that says what it takes that other threads could change, and `under` pairs of one of
    those labels and one of the methods or types that it is. `kinds` are such pairs that aren't there for what ends
    with a value, and `held` pairs only for that: releases.holds. `lends` has each closure that the declaration gets and
    only calls or gives to other calls, as its place among the parameters and those calls. `fields` are the facts of
    sharing.py, and `when` what is an error only if other code can change what a type's @send methods use, or if a
    function changes what it's given: groups.py says which types and calls to `suppose` that of. Each begins with a
    list of all that has to be so. `runs` has the closures that code gets and calls, each as its place among the
    parameters and whether what it throws is caught, and `given` a closure that a call gives, as the call, the place
    there and what the closure is: effect_graph.run. `sets` are the fields that it assigns, or [""] for code that nobody
    can see, and the checker's `reached` gets what each node calls: effect_graph.keeps. `needs`
    is what the constants that it makes read of others: constant_rules.needs."""
    own, err_eff, types = checker.table.own, checker.language.error_effect, checker.types
    own_forbids, own_effects = list(own.get("forbids", ())), list(own.get("effects", ()))
    decl_word = checker.declared or declaration.word
    decl_name = decl_word.text or own["name"]
    inner = within(declaration, lambda each: each.has("declares") and each.takes == "Function") or declaration
    self_eff, self_forb = set(inner.feature.effects), list(inner.feature.forbids)
    for eff in own_effects:
        if (forbid := matching_forbid(own_forbids, eff)) is not None and (
                eff not in self_eff or matching_forbid(self_forb, eff) is None):
            raise CheckError(decl_word, "E0136",
                             f"effect '{plain(eff)}' conflicts with restriction '{plain(forbid)}' on '{decl_name}'")
    entry: list[str] = []  # the restrictions that hold from the start of the program
    nodes: list[list] = []
    ending: list[tuple] = []
    inners: list[list] = []
    when: list[list] = []
    statics: set[tuple] = set()  # the static fields whose object this can change, alone or with a call that can do so
    effect_kinds, op_cats = checker.language.effect_kinds, set(checker.language.operator_categories.values())
    op_feats = checker.language.op_feats
    cell_effs = checker.language.cell.effects if checker.language.cell is not None else ()
    box_effs = tuple(sorted(checker.language.box_effects))
    weak_effs = checker.language.weak_effects
    ends, results, moved = releases.lasts(checker, declaration)
    for each in releases.borrowed(types, every(declaration)):  # another thread can drop all others of an object that
        if not sharing.shares(checker, each.type):  # it can have, so this one is the last
            ends.setdefault(each, []).extend(releases.objects(types, each.type))
    takes = given(inner) if own["parameters"] else []
    alone = [each for at, each in enumerate(takes) if at in own["exclusive_params"]]
    checker.owned, checker.taken = [each for each in alone if types[each.type].reference_counted], set()
    ends.setdefault(inner, []).extend(one for each in checker.owned for one in releases.ending(types, each.type))
    changing = cache(lambda call: sharing.changing(checker, call, ends, conditions))
    closed: set[Core] = set()  # what gives a variable its first value, where only this code has what the variable has
    code: dict[Core, tuple] = {}  # each closure without a restriction that this makes, with its node
    function_in = cache(lambda name: next((types[each] for each in releases.objects(types, name) if (
        checker.language.closure_category in types[each].categories)), None))  # also of one that can be absent
    closures = {each: at for at, each in enumerate(takes) if function_in(each.type)}
    # What calls the function counts what these do. A restriction of the function itself asks for closures with it.
    lent = {} if own_forbids or not closures else {
        each: at for each, at in closures.items() if each not in reassigned(declaration)}
    passes = passed.Passed(checker, declaration, takes)

    def target(module: str, label: str, n: int, arguments: Iterable[str], caught: bool = False) -> tuple:
        """The key of a call. A type argument that is a type parameter leaves the instance open."""
        given = [*releases.flat(arguments)]
        known = all(each in types and not isinstance(types[each], TypeParameter) for each in given)
        return module, label, n, caught, *(given if known else ())

    def release(name: str) -> tuple:
        type = types[name]
        return target(type.module, f"{type.word}#", 0, type.arguments.values()) if isinstance(type, UserType) else (
            "", f"{checker.language.spell(name)}#", 0, False)

    def callee(core: Core, function: dict, caught: bool = False, mark: str = "") -> tuple:
        """The key of a function that a node names, or of all the methods that can replace it."""
        mark = "#" * bool(function.get("virtual") and not function.get("inline") and function["access"] != "private"
                          and not any(each.has("super") for each in core.feature.parameters)) + mark
        module, name, n, *given = function.get("nearest") or (
            function["module"], function.get("declared_in", function["name"]), function["n"],
            *(core.resolve(each)[1] for each in function.get("generics", ())))
        on = next((each for each in core.values if isinstance(each, Core | Local)), None)
        me = on and (on if isinstance(on, Local) else variable(on))
        itself = me is not None and me is checker.object
        signs = passes.signs(core, None if itself else on, me, (module, name.partition(".")[0]))
        return *target(module, name + mark, n, given, caught + SELF * itself), *signs

    def dropped(each: Core | str) -> list[tuple]:
        """The keys of what losing the last reference to an object of a type, or to a call's result, runs."""
        if isinstance(each, str):
            return [release(each)]
        function = releases.called(each)
        if "tag" in function or "names" in function and releases.written(checker, each, "keep"):
            return []
        if (not function or "names" in function or function.get("abstract")
                or function.get("constructor") and types[each.type].heap):
            return [release(name) for name in releases.ending(types, each.type)]
        return [callee(each, function, mark="$")]

    def summary(node, enforced: list[str], tokens: bool, risk: str | None = None, gets: Iterable[Local] = ()) -> dict:
        """What some code does by itself, with each fact's first token, or 0 for all without `tokens`.
        `risk` says what a closure takes that other threads could change, and is "" if there is
        nothing: then it can change only objects that it made, and call only the closures that it made.
        So can a node that groups.py finds nothing of the kind for, and each row of `calls` says that. `gets` are the
        parameters of a closure: what calls it lets it write to the ranges among them."""
        direct: dict[str, int] = {}
        calls: dict[tuple, int] = {}
        references: dict[tuple, int] = {}  # closures checked against their own promises and also from the entry
        vcalls: list[list] = []
        runs: list[list] = []
        assigned: set[str] = set()
        new = sharing.alone(checker, declaration) if node is declaration else None
        limited = risk != "" and set(box_effs) & set(enforced)
        known = limited or checker.has_exclusive or checker.has_statics or own.get("constructor") or any(
            item.type and types[item.type].reference_counted or sharing.filled(types, item)
            for item in every(node))  # it can have made an object, or write to memory
        fresh = alone if node is declaration else [each for each in gets if read_only.writable(types, each.type)]
        gives = node is declaration and own["exclusive"] == "result" and not checker.table.native
        reach = groups.Groups(checker, cache(lambda name: sharing.shares(checker, name) or types[name].native),
                              cache(lambda name: sharing.shares(checker, name, inside=False)), fresh, gives, suppose)
        if known:
            shared = sharing.vouches(checker.language, own) if node is declaration else set(box_effs) <= set(enforced)
            if shared:
                params = set(takes) - set(alone) if node is declaration else gets
                reach.borrowed = {p for p in params if read_only.writable(types, read_only.stored(types, p.type))}
            reach.check(node)
            statics.update(reach.changed)
            when.extend([[[*each, fact], *also], origin(word), "E0148" if fact == KEPT else "E0136", text]
                        for (call, fact, text), word in reach.later.items() for each in conditions(call)
                        for also in (changing(call) if fact == KEPT else [()]))
            if node is declaration:
                outer.append(reach)
        waiting: dict[str, set[tuple]] = {}  # the calls with what a thread uses, for each text
        turns: set[tuple] = set()  # those of methods for one thread at a time

        def at(item: Core) -> str | None:
            """Why other threads could change what a node has: None if only a caller knows, "" if none can."""
            found = "" if risk == "" else reach.at_risk.get(item, "") if known else None
            return found if risk or not found else None

        def danger(item: Core) -> str:
            """Why a node can't change what it has, if another thread could use that at the same time."""
            return reach.busy.get(item) or limited and at(item) or ""

        def call(item: Core, key: tuple, on: Core | None = None) -> None:
            on = on or item  # what gives the object that a node ends
            # What only the end of the object can get to, and that is in use or at risk.
            ends = key[1][-1] == "$" or key[1][-1] == "#" and not (key[0] and "." in key[1])
            used, last = (next(filter(None, each), "") for each in zip(("", ""), *(
                reach.ends.get(each, ("", "")) for each in (item, on) if ends)))
            mine = OWN * (at(on) == "" and not last) | CLOSED * (item in closed or not changing(item))
            calls.setdefault((*key[:3], key[3] | mine, *key[4:]), origin(item.word))
            checker.reached.setdefault(item, set()).add((*key[:3], *key[4:]))
            statics.update((*each, (*key[:4], 0, *key[4:])) for each in reach.statics.get(on, ()))
            beside(item, key)
            if why := danger(on) or used or limited and last:
                alone = on not in reach.busy and sharing.one_at_a_time(checker.language, releases.called(on))
                (turns if alone else waiting.setdefault(why, set())).add((*key[:4], origin(item.word), *key[4:]))

        def beside(item: Core, key: tuple) -> None:
            """Notes what a node reaches while a thread runs: that must not change what a static field leads to, nor
            call a closure that C has, if code that this function doesn't see can have given that closure to C."""
            for calls, text in reach.beside.get(item, ()):
                ways = [one for call in calls for one in conditions(call)] if calls else [(key,)]
                why = f"{text}this can change that through a field that all threads share"
                when.extend([[[*each, STATIC], [key, STATIC]], origin(item.word), "E0136", why] for each in ways)
                if not calls:
                    why = f"{text}a callback that C calls here can change that: join it first, or give it a copy"
                    when.append([[[key, CALLED]], origin(item.word), "E0148", why])

        def read(item: Core) -> list[list]:
            """The static fields that lead to what a closure takes, as what it calls: it uses what they have."""
            return [[*each, 0, OWN | HAS, origin(item.word)] for each in sorted(reach.statics.get(item, ()))]

        def record(found: Iterable[str], word: Word, label: str, is_caught: bool, hint: str = "") -> None:
            for eff in found:
                if is_caught and eff == err_eff:
                    continue
                direct.setdefault(eff, origin(word))
                if (forbid := matching_forbid(enforced, eff)) is not None:
                    check = word.expansion.feature and word.expansion.feature.name
                    why = f"has effect '{plain(eff)}', forbidden here ({plain(forbid)})"
                    if any(each.otherwise == check for each in checker.language.features if each.otherwise):
                        raise CheckError(word.expansion.word, "E0136", "this index isn't proven to be in range, and "
                                         f"its check {why}: compare it with the length")
                    raise CheckError(word, "E0136", hint or f"'{label}' {why}" + advice(
                        checker.language, enforced, eff))

        def unsure(name: str, forbids: Iterable[str], item: Core, is_caught: bool, lent: bool = False) -> None:
            alone = at(item) == "" and name[-1] == "'"  # it can change only what this code has alone
            vcalls.append([name, sorted({*forbids, *box_effs}) if alone else list(forbids), is_caught,
                           origin(item.word) if tokens else 0, lent])
            if ends_later(checker.language, forbids):
                calls.setdefault((*VALUE, is_caught), origin(item.word))
            called = name.rstrip("'")
            if not set(box_effs) <= set(forbids):
                statics.update(reach.statics.get(item, ()))
                if why := danger(item):
                    raise CheckError(item.word, "E0136", f"call to '{called}' isn't allowed here{why}")
            for forbid in enforced:
                if not (covers(forbids, (forbid,)) or is_caught and forbid == err_eff or alone and forbid in box_effs
                        or node is declaration and forbid in entry):  # the program itself makes what it can call
                    raise CheckError(item.word, "E0136",
                                     f"call to '{called}' can't guarantee avoiding '{plain(forbid)}'")

        def give(item: Core, key: tuple, is_caught: bool) -> None:
            """Notes the closures that a call gives, which count here if the function runs them."""
            for at, value in enumerate(releases.itself(checker.language, each) for each in releases.gets(item)):
                if (type := function_in(value.type)) is None:
                    continue
                names = releases.called(value) if value.feature.callable in ("reference", "bound") else {}
                function = code.get(value) or names.get("module") and callee(value, names)
                named = variable(value, True)
                place = None if enforced else lent.get(named)
                what = [*function[:3], 0, 0, *function[4:]] if function else place if place is not None else [
                    named.text if named else releases.field(value)[1] or value.feature.label,
                    sorted(value.closure["forbids"] if value.closure else type.forbids), False, 0]
                nodes.append([label := f"{own['name']}@@{len(nodes)}", own["n"], {
                    "given": [[*key[:3], 0, 0, *key[4:]], 0 if key == VALUE else at, what]}])
                calls.setdefault(target(checker.table.module, label, own["n"], own.get("types", ()), is_caught),
                                 origin(item.word))

        def walk(item, is_caught: bool) -> None:
            if isinstance(item, list):
                for each in item:
                    walk(each, is_caught)
                return
            if not isinstance(item, Core) or item.values is None or item.feature.table:
                if isinstance(item, Core) and not item.feature.declares and any(
                        p.has("body") for p in item.feature.parameters):
                    ending.append(target(*item.use[:3], item.use[3:]))  # the code that ends an object of the type
                return
            feat, params = item.feature, item.feature.parameters
            if feat.forbids and feat.annotation("entry"):
                entry.extend(feat.forbids)
            if feat.callable == "statements" and item.closure is not None:
                record(cell_effs if item.closure["captures"] else (), item.word, feat.label, is_caught)
                lam_forbids = sorted(item.closure["forbids"])
                gets = item.closure["param_locals"]
                bad = sharing.risk_of(checker, item, [each.type for each in gets]) if lam_forbids else None
                made = summary(marked(item, "body"), lam_forbids, bad is not None or checker.table.tokens, bad, gets)
                if lam_forbids and at(item) != "":  # what the thread changes, this code changes for its caller
                    direct.update((each, origin(item.word)) for each, _ in made.get("direct", ()) if each == WRITE)
                    calls.update(((*row[:4], *row[5:]), origin(item.word)) for row in made.pop("turns", ()))
                for each in item.closure["captures"] if set(box_effs) & set(lam_forbids) else ():
                    if each.boxed or (checker.language.closure_category in types[each.type].categories
                                      and not types[each.type].forbids.issuperset(box_effs)):
                        why = "it changes here, so copy it into a variable of its own" if each.boxed else (
                            "its type doesn't say that it's safe there")
                        raise CheckError(item.word, "E0136", f"another thread can't use '{each.text}': {why}")
                if lam_forbids and (taken := [*made.get("calls", ()), *read(item)]):
                    inners.append([lam_forbids, taken, "", True])
                nodes.append([label := f"{own['name']}'{len(nodes)}", own["n"], made])
                key = target(checker.table.module, label, own["n"], own.get("types", ()))
                if lam_forbids:
                    references[key] = origin(item.word) * tokens
                else:
                    code[item] = key
                    call(item, key)
                return
            # A static field is made at its first use. A local is made where it is declared.
            if (feat.effects and feat.kind in checker.language.structural and "Variable" in feat.declares
                    and item is not node and any(p.takes == "value" for p in params)):
                label, made = f"{own['name']}.{marked(item, 'declares').text}", summary(item, [], True)
                itself = f"{WRITE}{checker.table.module}.{label}"  # what its value can't reach
                nodes.append([label, 0, {**made, "direct": [*made["direct"], [itself, 0]]}])
                inners.append([[itself], made.get("calls", ()), "", label])
                assigned.add("")
                return
            if feat.default_value:
                fn_d = next(v for p, v in zip(params, item.values) if p.has("defaultValue") and isinstance(v, dict))
                idx_w = next(v for p, v in zip(params, item.values) if p.has("defaultValue") and p.takes == "Number")
                val_node = next(v for p, v in zip(params, item.values) if p.takes == "value")
                if sub := summary(val_node, enforced, False):
                    nodes.append([label := f"{fn_d['name']}@{idx_w.text}", fn_d["n"], sub])
                    if enforced:
                        call(val_node, (checker.table.module, label, fn_d["n"], False))
                return
            if feat.handles is not None:
                _, g_idx, h_idx, c_idx = feat.handles
                walk(item.values[g_idx], is_caught or catches_all(item))
                walk(item.values[h_idx], is_caught)
                walk(item.values[c_idx], is_caught)
                return
            if feat.endless and item not in checker.bounded:
                proof = next(each.label for each in checker.language.features if each.proven == "loop")
                record((feat.endless,), item.word, feat.label, is_caught, f"nothing shows that this '{feat.label}' ends"
                       f": compare a number that each round moves with a limit, or say why it ends with "
                       f"'{proof}(\"why\")'")
            if any(each not in checker.moved for each in declared(item)):
                closed.update(releases.itself(checker.language, each) for each in item.values if isinstance(each, Core))
            if any(each.boxed for each in declared(item)):
                record(cell_effs, item.word, feat.label, is_caught)
            if feat.kind not in effect_kinds and not {"Function", "TypeName"} & {*feat.declares} and (
                    not releases.runs_methods(feat)):
                record(feat.effects, item.word, feat.label, is_caught)
            for has, function in releases.methods(types, item):
                call(item, target(function["module"], function.get("declared_in", function["name"]) + "#",
                                  function["n"], has.arguments.values(), is_caught))
            if weak_effs and feat.assigns and releases.is_weak_expr(types, item.values[feat.assigns[0][0]]):
                record(weak_effs, item.word, feat.label, is_caught)
            if sharing.uncovers(item, partial(sharing.shares, checker)):
                record(box_effs, item.word, feat.label, is_caught, (
                    "what this cast finds can be changed by other threads, so give the closure a "
                    f"'{checker.language.spell(checker.language.present(item.type))}'"))
            assigned.update({""} if (found := replaced.sets(checker, item)) is None else found)
            if (named := layout.static_field(types, item)) and named.made:
                key = target(named.owner.module, f"{named.owner.word}.{named.name}", 0, (), is_caught + OWN)
                calls[key] = origin(item.word)
                checker.reached.setdefault(item, set()).add(key[:3])
                beside(item, key)
            elif named and not named.constant and (
                    PLACE not in types[named.type].categories):  # any thread can change it, and not only as one step
                record(box_effs, item.word, named.name, is_caught)
            for each, key in [(each, key) for each in ends.get(item, ()) for key in dropped(each)]:
                call(item, key, each if isinstance(each, Core) else None)
            if sharing.gives_closure(checker, item):
                direct.setdefault(CALLED if item is declaration else KEPT, origin(item.word))
            if releases.writes(types, item, new):
                if at(item) != "":
                    direct.setdefault(WRITE, origin(item.word))
                statics.update(reach.statics.get(item, ()))
                if why := danger(item):
                    raise CheckError(item.word, "E0136", f"a write to an object isn't allowed here{why}")
            shared, used, unsaid = reach.filled.get(item, ("", "", ""))
            if unsaid and risk != "":
                direct.setdefault(WRITE, origin(item.word))
                statics.update(reach.statics.get(item, ()))
            both = {*releases.flat(own["types"])}.intersection(each.type for each in sharing.filled(types, item))
            if used or limited and shared and both and feat.callable == "apply":
                raise CheckError(item.word, "E0136", f"a write to a range isn't allowed here{used}" if used else (
                    f"this closure can write to the '{checker.language.spell(min(both))}' that it gets, and other "
                    f"threads can have that too: give it one that is 'const'"))
            gives = [VALUE] if feat.callable == "apply" else []  # the functions that this gives something
            if gives:
                value = releases.applied(item)
                place = None if enforced else lent.get(variable(releases.itself(checker.language, value), True))
                runs.extend([[place, is_caught]] if place is not None else [])
                unsure(f"{feat.label}'", sorted(types[value.type].forbids), item, is_caught, place is not None)
            if (feat.name in op_feats and item.values and isinstance(item.values[0], Core)
                    and item.values[0].type and isinstance(tp := types[item.values[0].type], TypeParameter)
                    and tp.reference_counted and not op_cats.isdisjoint(tp.categories)):
                unsure(feat.label, (), item, is_caught)
                assigned.add("")
            is_raise = feat.annotation("terminates") is not None and err_eff and err_eff in feat.effects
            for param, val in zip(params, item.values):
                if (is_raise or param.takes != "Function" or param.has("declares") or param.has("defaultValue")
                        or not isinstance(val, dict)):
                    continue
                fn_forbids = val.get("forbids", ())
                if any(p.takes == "Arguments" for p in params) and set(feat.effects) - set(val.get("effects", ())):
                    raise CheckError(item.word, "E0136", f"'{feat.label}' takes a function with effect "
                                                         f"'{feat.effects[0]}', which '{val['name']}' doesn't have")
                if blocked := [each for each in val.get("effects", ()) if each in fn_forbids]:
                    if missing := next((each for each in blocked if each not in feat.effects), None):
                        raise CheckError(item.word, "E0136",
                                         f"'{val['name']}' has effect '{missing}', so it can't be called directly")
                    continue  # The feature names the function. Only the arguments run here.
                open_ = "names" not in val and val.get("module") and "tag" not in val
                if feat.callable in ("reference", "bound"):
                    forbids = sorted(types[item.type].forbids) if item.type and open_ else ()
                    if open_ and not forbids:
                        call(item, callee(item, val, mark="'"))
                    if forbids:
                        key, taken = callee(item, val), sharing.risk_of(checker, item, val["parameters"])
                        references.setdefault(key, origin(item.word) * tokens)
                        row = [*key[:3], key[3] + OWN * (taken == ""), origin(item.word), *key[4:]]
                        inners.append([forbids, [row, *read(item)], taken, True])
                    continue
                record(val.get("effects", ()), item.word, val["name"], is_caught)
                if feat.default_argument and "names" not in val and val.get("module"):
                    call(item, (val["module"], f"{val['name']}@{item.values[1].text}", val["n"], is_caught))
                elif open_:
                    gives.append(callee(item, val, is_caught))
                    call(item, gives[-1])
            for param, val in zip(params, item.values):
                if isinstance(val, (Core, list)) and param.kind not in effect_kinds:
                    walk(val, is_caught)
            for key in gives:
                give(item, key, is_caught)

        if node is declaration:
            direct.update((eff, origin(decl_word)) for eff in own_effects)
            if own.get("constructor") and checker.table.owner is not None:
                calls[(checker.table.module, types[checker.table.owner].word, 0, False)] = origin(decl_word)
        walk(node, False)
        inners.extend([box_effs, sorted(map(list, uses)), why, bool(risk)] for why, uses in waiting.items())
        return {k: v for k, v in (
            ("direct", sorted([e, t * tokens] for e, t in direct.items())), ("vcalls", vcalls), ("runs", runs),
            ("calls", rows({key: token * tokens for key, token in calls.items()})), ("references", rows(references)),
            ("sets", sorted({""} & assigned or assigned)), ("turns", node is not declaration and sorted(turns))) if v}

    def rows(calls: dict[tuple, int]) -> list[list]:
        return sorted(([*key[:4], token, *key[4:]] for key, token in calls.items()), key=lambda row: (len(row), row))

    def conditions(what: Core | str) -> list[tuple]:
        """Which types, functions or fields something that groups.py asked can be about, one of which is enough."""
        if isinstance(what, str):
            return [(release(each),) for each in releases.objects(types, what)]
        function = releases.called(what)
        return [(callee(what, function),)] if function else [field[:2] for field in [fields.field(what)] if field]

    outer: list[groups.Groups] = []
    made = summary(declaration, own_forbids, bool(own_forbids) or checker.table.tokens)
    asked = outer[0].asked if outer else {}
    if suppose:
        return {"inner": inners, "asked": asked}
    fields = sharing.Fields(checker, declaration, release, callee, outer[0].given if outer else {}.__contains__)
    when += [[[list(each) for each in all], *row] for what, *row in supposed(checker, declaration, asked, inners)
             for all in reduce(lambda done, one: [(*has, way) for has in done for way in conditions(one)], what, [()])]
    when += [[[[callee(call, releases.called(call)), at]], origin(word), "E0141", text]
             for call, at, word, text in checker.lent]
    receivers = cache(lambda: releases.receivers(checker, declaration))
    lends = [[at, [[callee(call, releases.called(call)), place] for call, place in found]]
             for each, at in closures.items() if (found := receivers()(each)) is not None]
    # Only an instance can give an object of a generic class to an interface. The class without its
    # arguments would add its destructor even when no instance makes this conversion.
    under, kinds, held = ({(release(to), release(each)) for to, each in pairs if release(to) != release(each) and (
        not isinstance(types[each], UserType) or passes.concrete(each))} for pairs in (
            moved, [pair for node in every(declaration) for pair in releases.flows(types, node)],
            releases.holds(checker, every(declaration), takes)))
    under, kinds, held = under | kinds & held, kinds - held, held - kinds
    if results:
        ways = dict.fromkeys((key for each in results for key in dropped(each)), 0)
        nodes.append([own["name"] + "$", own["n"], {"calls": rows(ways)}])
    if checker.owner is not None and types[checker.owner].heap:  # what a release of one of its objects runs
        ending += [release(name) for each, _ in releases.owned(types, checker.owner)
                   for name in releases.ending(types, each)]
        nodes.append([f"{types[checker.owner].word}#", 0, {"calls": rows(dict.fromkeys(ending, 0))}])
        under |= {(release(each.name), release(checker.owner)) for each in types.chain(checker.owner)[1:]}
    under |= {tuple(target(each["module"], each["name"] + mark, each["n"], type.arguments.values())
                    for type, each in pair) for pair in checker.replaced for mark in ("#", "#$")}
    return {**({"forbids": own_forbids} if own_forbids else {}), **made, **{k: v for k, v in (
        ("entry", entry), ("lends", lends), ("vouches", sharing.vouches(checker.language, own)),
        ("late", any(ends_later(checker.language, checker.language.by_name[each].forbids)
                     for each in own.get("promises", ()))),
        ("statics", sorted(map(list, statics), key=str)), ("needs", constant_rules.needs(checker, declaration)),
        ("nodes", sorted(nodes, key=lambda row: row[:2])), ("inner", inners), ("when", when),
        ("fields", sorted(map(list, fields.found), key=str)), *((name, sorted([[
            [*k[:4], 0, *k[4:]] for k in pair] for pair in pairs], key=str)) for name, pairs in (
                ("under", under), ("kinds", kinds), ("held", held)))) if v}}
