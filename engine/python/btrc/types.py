"""The type checker: overload resolution and type inference.

A declaration's syntax tree goes in. A typed tree comes out, with core features only and a type
for every type parameter of every node: the tree that the code generator fills the target's
templates from.

A node is checked in two steps. First its expressions are checked, each by itself, and every
overload of its pattern is tried on them: an overload fits when each name refers to what its
parameter expects (a variable, a function, a field or a type) and each expression can have the
type its parameter expects. Then the overload that fits declares what it declares and checks the
code in its parameters, in the pattern's order, so each statement sees the names declared before
it. An expression that follows code in the pattern can use what that code declares, so it is
checked in its turn, after the code, and plays no part in choosing the overload.

inference.py infers the types: those of each overload's type parameters, and those of the
expressions that have none by themselves.
"""

from . import arguments, closures, effects, layout, lengths, lowering, parts
from .flow_analysis import Flow, variable
from .inference import Core, Wider
from .lexer import unescape
from .loader import VALUE, Language, split
from .reader import Feature
from .parser import MEMBER, PARAMETER
from .symbol_table import CheckError, Expansion, Local, SymbolTable, Word, merge_generics, shadows_callee


class Checker(Flow):
    closures = closures

    def __init__(self, language: Language, table: SymbolTable, target=None):
        self.language, self.table, self.types, self.target = language, table, table.types, target
        self.owner: str | None = None  # the type this declaration declares, while its members are checked
        self.object: Local | None = None  # the object that this declaration's function is called on, if it is
        self.in_body = False  # whether the @body has begun: a variable declared before it is a parameter
        self.result: str | None = None  # the return type of this declaration's function
        self.declared: Word | None = None  # that function's name
        self.replaced: list[tuple] = []  # each function that another has the code for, and that one, with their types
        self.param_index = 0  # 0-based index of the next parameter while checking a function header
        self.loops = 0  # how many loops' bodies the code being checked is inside
        self.breaks = 0  # how many loops or @exhaustive branches the code being checked is inside
        self.matched: str | None = None  # scrutinee type of the innermost @matches branch
        self.expansions = 0  # how many shorthands this declaration has expanded so far
        self.provided: list[Local] = []  # variables of enclosing shorthand bodies, for @context parameters
        self.binding: tuple[str, int] | None = None  # current (type, 0-based index) inside a @binds child
        self.underlying: str | None = None  # @underlying type while checking a type's @variant children
        self.variant_next = 0  # next auto-assigned value or 1-based tag for @variant children
        self.current_fn: dict | None = None  # active function dict for @defaultValue parameter ownership
        self.contracts: list[tuple[Core, int]] = []  # queued @contract wrappers checked right before parent/body
        self.preconditions: list[Core] = []  # checked @contract(precondition) cores for constructor rules
        # What a declaration has, so that rules.py can leave out what doesn't concern it.
        self.has_exhaustive = self.has_handles = self.has_lambdas = self.has_statics = False
        self.has_places = self.has_workgroup = False
        self.has_exclusive = bool(table.own.get("exclusive") or table.own.get("exclusive_params"))
        self.bounded: set[Core] = set()  # the loops that end: see loop_ends.py
        self.mutated, self.relied = set(), {}  # by token: variables that closures assign, and the names of those that
        # it relied on as ones that no closure assigns
        self.lasting: list = []  # the errors of lambdas that keep an object, unless another function clears a field
        self.lent: list[tuple] = []  # each open resource in a closure that is given to a call, as the error if it's kept
        self.root_tree: list = []  # declaration root tree for closure narrowing soundness
        self.root_exp: Expansion | None = None
        self.inferred_returns: list | None = None  # active return list while inferring a block lambda's return type

    measure = lengths.measure

    def declaration(self, tree: list) -> Core:
        self.root_tree, self.root_exp = tree, Expansion(0, None, [], None, {})
        return self.node(tree, self.root_exp)

    def node(self, node: list, expansion: Expansion) -> Core:
        """Checks one node: picks the overload of its pattern that fits, or reports why none does."""
        if node[0] == PARAMETER:
            return self.substitute(node, expansion)
        node = closures.own_call(self, node, expansion)
        overloads, orders = self.language.grammar.patterns[node[1]], self.language.grammar.orders[node[1]]
        first, word = overloads[0], Word("", node[2], expansion)
        if node[0] == MEMBER:  # checked by itself: here it is only a member of the type being declared
            stub = Core(first, None, word)
            stub.types = {parameter.kind: self.owner for parameter in first.parameters if parameter.has("self")}
            stub.use = (self.table.module, node[3], node[4], *self.table.own["types"])
            return stub
        if self.narrowed and any(feature.loops for feature in overloads):
            # A loop can run its code again: nothing that it assigns is narrowed in it.
            self.narrowed = self.unassigned(self.narrowed, node, expansion)
        given, fallback_err = self.given(first, node[4], expansion, self.language.grammar.type_first[node[1]])
        tried, called = [], []
        if first.named_argument:
            return Core(first, given, word)
        if expansion.feature is not None and len(given) == 1 and node[4][0][0] == PARAMETER and type(given[0]) is Word:
            word = given[0]  # in a shorthand's body, a node that is one name of the program's is at that name
        if first.assigns and given and isinstance(given[0], Core) and given[0].feature.name in self.language.setters:
            try:
                return self.setter_call(first, given, word)
            except CheckError as error:
                if error.code == "E0103":
                    self.unchecked(overloads, orders, given, word, node[1], True)
                raise
        if node[1] in self.language.pattern_operators:
            try:
                if (op_made := self.operator_call(node[1], first, given, word)) is not None:
                    return self.narrow(op_made) if self.narrowed else op_made
            except CheckError as error:
                if error.code != "E0103":
                    raise
                error.called, error.reached = True, 1
                tried.append(error)
        over = list(zip(overloads, orders))
        if self.language.pattern_prelude[node[1]]:
            missing = [self.missing_prelude(f.sig_prelude, word) for f in overloads]
            tried += filter(None, missing[:1])  # the first overload is what the pattern means where nothing fits
            over = [each for each, m in zip(over, missing) if m is None]
        for group in self.filter_overloads(over, node[1], given):
            for feature, order in group:
                tried += self.fit(feature, order, given, word, called)
            if fits := [core for core in tried if isinstance(core, Core)]:
                break
        if len(fits) > 1 and closures.disambiguate(self, fits, given):
            tried, called = [r for f, o in over for r in self.fit(f, o, given, word, [])], []
            fits = [core for core in tried if isinstance(core, Core)]
        # Of those that fit: the ones that convert the fewest expressions, and of those the most specific.
        ranks = [self.rank(core) for core in fits]
        makes = {core.feature: head for core in fits if (head := split(core.feature.result)[0]) in self.types.generic}
        fits = [core for core, rank in zip(fits, ranks) if rank == min(ranks)]
        if len(fits) == 1:
            if self.types.has_native:
                self.check_native(self.types.get(fits[0].type), word, expansion)
            made = self.commit(fits[0])
            if (head := makes.get(fits[0].feature)) is not None:
                made.others = [(f, o, given) for f, o in zip(overloads, orders) if (f, o) not in over
                               or makes.get(f, head) != head]
                if made.type and (first, orders[0]) not in over:  # only a context that expects this type gives it
                    made.pending, made.category, made.type = made.type, self.types.generic[head].category, None
            return self.narrow(made) if self.narrowed else made
        if len(fits) > 1 and all(c.pending is not None and c.category is not None for c in fits):
            if (super_cat := self.supercategory([c.category for c in fits])) is not None:
                holder = Core(fits[0].feature, list(fits[0].values), word)
                holder.pending, holder.category = fits[0].pending, super_cat
                holder.others = [(f, o, given) for f, o in over if f in makes or f in [core.feature for core in fits]]
                return holder
        where, label = (called[0], called[0].text) if called else (word, first.label)
        if fits:
            raise CheckError(where, "E0107", f"'{label}' is ambiguous here: more than one declaration matches")
        if fallback_err is not None and not any(miss.named for miss in tried):
            raise fallback_err
        self.unchecked(overloads, orders, given, word, node[1])
        real = [miss for miss in tried if miss.called] or [miss for miss in tried if miss.named] or tried
        precise, found = [miss for miss in real if miss.code != "E0103"], [
            each for value in given for each in (value if isinstance(value, list) else [value])]
        described = ", ".join(each.described(self.language.spell) for each in found if isinstance(each, Core))
        alone = first.loops or len(real) == 1 and (len(tried) > 1 or first.kind != VALUE or real[0].called)
        has_named = not real[0].called and any(isinstance(each, Core) and each.feature.named_argument for each in found)
        if precise or not (described or called) or alone or has_named:
            raise max(precise or real, key=lambda miss: miss.reached)
        self.no_member(first, given, found)
        raise CheckError(where, "E0106", f"no '{label}' takes ({described})")

    def given(self, feature: Feature, children: list, expansion: Expansion, type_first: bool = False) -> tuple:
        """A node's children as every overload of its pattern gets them, in the pattern's order:
        expressions checked, names as Words, and code unchecked, since what code means depends on
        what is declared before it. An expression that follows code stays unchecked too."""
        found, after_code, fallback_err = [], False, None
        for pos, (index, child) in enumerate(zip(feature.order, children)):
            param, takes = feature.parameters[index], feature.parameters[index].takes
            if takes == "code" or param.has("body") or (after_code and takes == "value") or (
                    feature.contract and takes == "value"):
                found.append((child, expansion))
                if not param.has("binds"):
                    after_code = True
            elif feature.condition is not None and feature.parameters[index].guard is not None:
                # It runs only where the condition is true, or only where it is false.
                facts = self.facts(found[feature.condition], feature.parameters[index].guard)
                for position, other in enumerate(feature.order):
                    if facts and feature.parameters[other].has("loop"):  # it runs after the loop's body
                        facts = self.unassigned(facts, children[position], expansion)
                made, after = self.guarded(facts, child, expansion)
                found.append(made)
                self.narrowed &= after
            elif takes in ("value", "Arguments") or (pos == 0 and type_first and takes == "TypeName"):
                made, err = self.given_value(child, expansion, pos == 0 and type_first)
                fallback_err = err or fallback_err
                found.append(made)
            else:
                found.append(self.words(takes, child, expansion))
        return found, fallback_err

    def substitute(self, node: list, expansion: Expansion) -> Core | list[Core]:
        """The program's argument for the parameter that a shorthand's body uses here. Code is
        checked now, where the body uses it. So is an expression that followed code, and its
        checked form then replaces it."""
        argument = expansion.arguments[node[1]]
        if not isinstance(argument, tuple):
            if self.unwraps:
                self.fresh(argument, self.narrowed)
            return self.narrow(argument) if self.narrowed else argument
        made = self.checked(*argument)
        if expansion.feature.parameters[node[1]].takes == "value":
            expansion.arguments[node[1]] = made
        return made

    def fit(self, feature: Feature, order: tuple, given: list, word: Word, called: list, types=()) -> list:
        """Tries one overload on a node's children, once for each function that the name it calls
        can mean. Each try gives a Core if the overload fits, and the error that says why if it
        doesn't. It fits when each name refers to what its parameter expects and its expressions
        can have the types its parameters expect. When a type parameter needs a wider type than
        its first expression gave it, the overload is tried again with that type. `called` gets
        the name of the function that the node calls, if it calls one. `order` says which
        parameter each child is for: see Grammar.orders."""
        values = [None] * len(feature.parameters)
        for i, each in zip(order[0], given):
            if i is not None:  # one of several: see Grammar.add
                values[i] = each[0] if i not in feature.repeats and isinstance(each, list) and len(each) == 1 else each
        for index in order[1]:  # what the pattern leaves out is none of it
            values[index] = []
        callee = None if feature.callee is None else values[feature.callee]
        called += [callee] if callee is not None and not called else []
        # The functions that it can call: those of the name it has, or the constructors of the type
        # that this declaration's type extends, or none.
        extended = self.types.chain(self.table.owner)[1:2] if feature.inherits else []
        if callee is not None and callee.expansion.feature is not None and callee.text in self.language.prelude:
            prelude = self.language.prelude[callee.text]
            owner = self.types.generic.get(prelude) or self.types.get(prelude)
            functions = owner.shape["constructors"] if owner and owner.shape else []
        elif callee is not None and shadows_callee(self, callee):
            functions = []
        elif callee is not None and callee.text not in self.table.functions and (
                made := self.types.get(self.table.type_names.get(callee.text))) and made.shape:  # an alias of a type
            functions, types = made.shape["constructors"], {**made.arguments, **dict(types)}
        else:
            functions = self.table.functions.get(callee.text, []) if callee is not None else [
                each for type in extended for each in type.shape["constructors"]] or [None]
        if feature.callable == "reference":
            functions = [fn for fn in functions if fn is None or not fn.get("constructor")]
        tried = [] if functions else [CheckError(callee, "E0101", f"unknown name '{callee.text}'", False)]
        for function in functions:
            wider: dict[str, str] = dict(types)
            hidden = function and self.table.hidden(callee or word, function["name"], function["access"],
                                                    function["package"], function["result"])
            while not hidden:
                core = Core(feature, list(values), word)
                core.types.update(wider)
                core.widened = len(wider) > len(types)
                try:
                    tried.append(self.fitted(core, function))
                    break
                except Wider as needed:
                    wider[needed.name] = needed.type
            tried += [hidden] if hidden else []
        return tried

    def fitted(self, core: Core, function: dict | None) -> Core | CheckError:
        feature, deferred, retry, index = core.feature, [], [], 0
        if function is not None and function.get("test") and core.word.expansion.feature is None:
            raise CheckError(core.word, "E0115", f"'{function['name']}' is a test, so no code can call it")
        if feature.variadic is not None:
            self.setup_variadic(core)
        try:
            if feature.callable in ("expression", "statements", "reference", "bound"):
                self.has_lambdas = self.has_lambdas or feature.callable != "reference"
                return closures.fit(self, core, function)
            if feature.annotation("variant") is not None:
                self.fit_variant(core)
            for index, parameter in enumerate(feature.parameters):
                value = core.values[index]
                if (w := feature.exact.get(index)) is not None and isinstance(value, list) and len(value) != w:
                    raise CheckError(core.word, "E0103", f"expected {w} value{'s' * (w != 1)} here, found {len(value)}")
                if parameter.annotations:
                    if parameter.has("self"):
                        owner = self.table.owner or self.owner
                        if owner is None:
                            raise CheckError(core.word, "E0101", f"'{feature.label}' is for a function that is called "
                                                                 f"on an object")
                        self.bind(core, parameter.kind, owner, core.word)
                        continue
                    if parameter.has("count"):
                        core.values[index] = lengths.count_of(core, parameter)
                        continue
                    if parameter.has("place"):
                        core.values[index] = arguments.place_of(self, core, parameter)
                        continue
                    if parameter.has("typeName") or parameter.has("parts"):
                        core.values[index] = parts.filled(self, core, parameter)
                        continue
                    if parameter.has("tests"):
                        value = core.values[index] = parts.listed(self, core, parameter)
                    if parameter.has("context"):
                        core.values[index] = self.added(self.language.reads, [self.provided_for(core, parameter)],
                                                        core.word)
                        continue
                    if parameter.has("binds") and parameter.takes == "Number":
                        self.fit_bind_number(core, index)
                        continue
                    if parameter.has("variant") and parameter.takes == "Number":
                        self.fit_case_tag(core, index)
                        continue
                    if any(parameter.has(a) for a in ("declares", "virtual", "defaultValue", "components")) or (
                            parameter.has("result") and parameter.takes == "Variable"):
                        continue
                if parameter.takes in ("code", "Module", "Character", "String", "Name"):
                    continue
                if parameter.takes == "Variable":  # a shorthand keeps the name, for its body to look up
                    local = value if isinstance(value, Local) else self.table.variable(value)
                    core.values[index] = local if feature.body is None else value
                    self.bind(core, parameter.of, local.type, core.word)
                elif parameter.takes == "Function":
                    if parameter.has("overload"):
                        raise CheckError(core.word, "E0103", f"no '{feature.label}' on this type", False)
                    if parameter.has("memberOf"):
                        function = self.member(core, parameter, value)
                    elif parameter.has("super"):  # a constructor of the type that this one's type extends
                        value = core.word
                        if function is None:
                            continue
                        core.types.update(self.types.chain(self.table.owner)[1].arguments)
                    elif function.get("abstract"):
                        raise CheckError(value, "E0125", f"'{split(function['result'])[0].rpartition('.')[2]}' has no "
                                                         f"objects of its own: only a type that extends it has")
                    core.values[index], core.named = function if feature.body is None else value, value
                    self.has_exclusive |= "exclusive" in function or "exclusive_params" in function
                    target = self.target or self.language.target  # only a function that the target supplies has `names`
                    if "names" in function and feature.body is None and target.supplied(function) is None:
                        raise CheckError(value, "E0124", f"{target.name} has no code for '{function['name']}', "
                                                         f"which only the target can supply")
                    core.generics = merge_generics(core.generics, function, self.language.types)
                    for each in [*function["parameters"], function["result"]]:
                        self.known(core, each, value)
                    self.bind(core, parameter.of, function["result"], value)
                    if parameter.has("memberOf") and feature.body is None:
                        self.check_function_ref(core, function, value)
                elif parameter.takes == "TypeArguments":  # for the type parameters that nothing has given a type
                    own = [name for name in function.get("generics", {}) if name not in core.types] if value else []
                    if len(value) != len(own):
                        raise CheckError(value[0], "E0103", f"'{function['name']}' takes {len(own)} type argument"
                                                            f"{'s' * (len(own) != 1)}, not {len(value)}")
                    for name, each in zip(own, value):
                        self.bind(core, name, each.text, each)
                elif parameter.takes == "Arguments":
                    arguments.check(self, core, index, function, value, deferred)
                elif parameter.takes != "value":
                    for each in value if isinstance(value, list) else [value]:
                        self.name(core, parameter, each, deferred)
                else:
                    if parameter.has("result") and self.result is None and self.inferred_returns is None:
                        raise CheckError(core.word, "E0103", f"'{feature.label}' can't have a value here: this "
                                                             f"function returns nothing")
                    if parameter.has("result") and self.result is not None:
                        core.types.setdefault(parameter.kind, self.result)
                    if not isinstance(value, tuple):  # an expression that follows code: `late` checks it
                        if isinstance(value, Word):
                            raise CheckError(value, "E0101", f"'{value.text}' is a type, not a variable", False)
                        if parameter.has("matches") and self.matched is not None and feature.scrutinee is None:
                            self.bind(core, parameter.kind, self.matched, core.word)
                        if not (parameter.has("result") and self.inferred_returns is not None):
                            self.expressions(core, index, deferred, retry)
            for wanted, val in retry:
                if not core.resolve(wanted)[0]:
                    self.bind(core, wanted, val.type, val.word)
                else:
                    self.expect(core, wanted, val, deferred)
            known, result = core.resolve(feature.result)
            if not known:
                core.pending, core.category = result, self.category(core, result)
            elif feature.kind == VALUE and result not in self.types:
                raise CheckError(core.word, "E0102", self.types.instance(result))
            elif feature.kind == VALUE:
                core.type = result
            self.compatible(core, deferred)
            core.deferred = deferred
        except CheckError as error:
            passed = [each for each in feature.parameters[:index] if not each.has("declares")]
            error.reached, error.called = index, error.called or any(  # what the name means, or `memberOf` says so
                each.takes == "Function" or each.has("memberOf") and len(each.annotation("memberOf").values) > 1
                for each in passed)
            return error
        return core

    def commit(self, core: Core) -> Core:
        """Makes the overload that fits the node's meaning. It infers the deferred types that depend
        on it, expands a shorthand, declares what a core feature declares, and checks the code in
        its parameters, in the pattern's order."""
        feature, types, core.loose = core.feature, self.types, None
        if absent := self.missing_prelude(feature.prelude, core.word):
            raise absent
        self.table.check_feature_access(feature, core.word)
        if (lv := feature.annotation("exits")) is not None:
            if "loop" in lv.words() and not self.loops:
                raise CheckError(core.word, "E0117", f"'{feature.label}' is only for the body of a loop")
            if not (self.loops or self.breaks):
                raise CheckError(core.word, "E0117", f"'{feature.label}' is only for a loop or a branch")
        if feature.callable in ("expression", "statements"):
            return core
        if core.converted:
            self.convert(core)
        self.propagate(core)
        if feature.error:  # the program's own code is what is wrong, whichever body it is in
            word = core.word
            while word.expansion.feature is not None:
                word = word.expansion.word
            raise CheckError(word, "E0121", feature.error[0 if variable(core.values[0]) else -1])
        if feature.body is not None:
            if core.pending is not None and feature.steps is not None:
                core.narrowed = self.narrowed
                return core
            return lowering.expand(self, core)
        if feature.unwritten:
            self.bind_self(core)
        constructor, ends_ann = feature.annotation("constructor") is not None, feature.annotation("terminates")
        returns = (ends_ann is not None and not ends_ann.values and not ends_ann.named
                   and not (self.language.error_effect and self.language.error_effect in feature.effects))
        if returns and self.inferred_returns is not None:
            closures.record_return(self, core)
        elif returns and self.result is not None and not any(each.has("result") for each in feature.parameters):
            want = self.language.spell(self.result)
            msg = f"'{feature.label}' needs a value here: '{self.declared.text}' returns {want}"
            raise CheckError(core.word, "E0109", msg)
        sides, saves_fn, saves_type = {}, "Function" in feature.declares, "TypeName" in feature.declares
        saved_fn = (self.param_index, self.current_fn) if saves_fn else None
        saved_type = (self.underlying, self.variant_next) if saves_type else None
        scrut = feature.scrutinee
        self.has_exhaustive |= scrut is not None
        self.has_handles |= feature.handles is not None
        self.has_workgroup |= feature.annotation("workgroup") is not None
        saved_match = (self.matched, self.breaks) if scrut is not None else None
        if scrut is not None:
            self.matched, self.breaks = core.values[scrut].type, self.breaks + 1
        if saves_fn:
            self.param_index = 0
        if feature.annotation("variant") is not None:
            self.fill_variant(core)
        scoped = feature.scoped
        if scoped:
            self.table.open()
        bind_pos = 0
        try:
            if feature.handles is not None:
                self.commit_handles(core)
            else:
                for index in feature.order:
                    parameter, value = feature.parameters[index], core.values[index]
                    if feature.contract and parameter.takes == "value":
                        self.contracts.append((core, index))
                    elif parameter.has("declares"):
                        self.declare_item(core, index, parameter, value, constructor)
                    elif parameter.takes == "Character" and value.text[0] == "'":  # as every target can write it
                        value.text = str(ord(unescape(value.text, "'")))
                    elif isinstance(value, tuple) and parameter.has("binds"):
                        bind_pos += self.commit_binds(core, index, parameter, value, bind_pos)
                    elif isinstance(value, tuple) and parameter.has("matches"):
                        self.commit_matches(core, index, value)
                    elif isinstance(value, tuple):  # code, or an expression that follows code
                        if self.contracts and (parameter.has("body") or (constructor and index in feature.defaulted)):
                            effects.check_contracts(self, value if parameter.has("body") else None)
                        self.commit_code(core, index, parameter, value, sides)
        finally:
            if scoped:
                self.table.close()
            if saves_fn:
                self.param_index, self.current_fn = saved_fn
            if saves_type:
                self.underlying, self.variant_next = saved_type
            if scrut is not None:
                self.matched, self.breaks = saved_match
        for index in feature.defaulted:  # code that the program left out: see @default
            if not core.values[index]:
                blank, at = self.language.defaults[feature.parameters[index].kind], core.word.token
                core.values[index] = [self.node([*blank[:2], at, at, blank[4]], core.word.expansion)]
        if sides:
            self.join(core.values[feature.order[feature.condition]], sides)
        for place, kept in feature.assigns:  # a variable that gets a new value
            direct = core.values[place] if isinstance(core.values[place], Local) else variable(core.values[place])
            if (local := direct or layout.root(types, core.values[place])) is not None:
                self.store(local, None if kept is None or direct is None else core.values[kept])
        return core

    def expand_deferred(self, core: Core) -> None:
        lowering.expand_deferred(self, core)
