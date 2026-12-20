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

from __future__ import annotations

from . import lowering
from .flow_analysis import Flow, ends, variable
from .inference import Core, Wider
from .lexer import unescape
from .loader import TYPE, VALUE, Language, split
from .reader import Feature, Parameter
from .parser import MANY, MEMBER, PARAMETER
from .symbol_table import CheckError, Expansion, Local, SymbolTable, Word


class Checker(Flow):
    def __init__(self, language: Language, table: SymbolTable):
        self.language, self.table, self.types = language, table, table.types
        self.owner: str | None = None  # the type this declaration declares, while its members are checked
        self.object: Local | None = None  # the object that this declaration's function is called on, if it is
        self.in_body = False  # whether the @body has begun: a variable declared before it is a parameter
        self.result: str | None = None  # the return type of this declaration's function
        self.declared: Word | None = None  # that function's name
        self.loops = 0  # how many loops' bodies the code being checked is inside
        self.expansions = 0  # how many shorthands this declaration has expanded so far
        self.provided: list[Local] = []  # variables of enclosing shorthand bodies, for @given parameters

    def declaration(self, tree: list) -> Core:
        return self.node(tree, Expansion(0, None, [], None, {}))

    def node(self, node: list, expansion: Expansion) -> Core:
        """Checks one node: picks the overload of its pattern that fits, or reports why none does."""
        if node[0] == PARAMETER:
            return self.substitute(node, expansion)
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
        given, tried, called = self.given(first, node[4], expansion), [], []
        if expansion.feature is not None and len(given) == 1 and node[4][0][0] == PARAMETER and type(given[0]) is Word:
            word = given[0]  # in a shorthand's body, a node that is one name of the program's is at that name
        if self.language.pattern_prelude[node[1]]:
            missing = [self.missing_prelude(feature) for feature in overloads]
            if all(missing):
                raise CheckError(word, "E0133", f"'{missing[0].rpartition('.')[2]}' is needed here, and no prelude of "
                                                f"this package declares it")
            for feature, order, absent in zip(overloads, orders, missing):
                if absent is None:
                    tried += self.fit(feature, order, given, word, called)
        else:
            for feature, order in zip(overloads, orders):
                tried += self.fit(feature, order, given, word, called)
        fits = [core for core in tried if isinstance(core, Core)]
        # Of those that fit: the ones that convert the fewest expressions, and of those the most specific.
        best = min(((len(core.converted), len(core.feature.generics)) for core in fits), default=None)
        fits = [core for core in fits if (len(core.converted), len(core.feature.generics)) == best]
        if len(fits) == 1:
            if self.types.has_native and not self.table.native and expansion.feature is None and fits[0].type:
                found = self.types.get(fits[0].type)
                if found is not None and found.native:
                    raise CheckError(word, "E0123", f"only a package that says @native can name "
                                                    f"'{found.instance_of or found.name}'")
            made = self.commit(fits[0])
            return self.narrow(made) if self.narrowed else made
        where, label = (called[0], called[0].text) if called else (word, first.label)
        if fits:
            raise CheckError(where, "E0107", f"'{label}' is ambiguous here: more than one declaration matches")
        self.unchecked(overloads, orders, given, word)
        # The overloads that found the function they call, if any. Else those whose names fit, if any.
        real = [miss for miss in tried if miss.called] or [miss for miss in tried if miss.named] or tried
        precise = [miss for miss in real if miss.code != "E0103"]
        found = [each for value in given for each in (value if isinstance(value, list) else [value])]
        described = ", ".join(each.described(self.language.spell) for each in found if isinstance(each, Core))
        # The overload that got furthest explains best, unless several got as far and there are types to list.
        alone = len(real) == 1 and (len(tried) > 1 or first.kind != VALUE or real[0].called)
        if precise or not (described or called) or alone:
            raise max(precise or real, key=lambda miss: miss.reached)
        raise CheckError(where, "E0106", f"no '{label}' takes ({described})")

    def given(self, feature: Feature, children: list, expansion: Expansion) -> list:
        """A node's children as every overload of its pattern gets them, in the pattern's order:
        expressions checked, names as Words, and code unchecked, since what code means depends on
        what is declared before it. An expression that follows code stays unchecked too."""
        found, after_code = [], False
        for index, child in zip(feature.order, children):
            takes = feature.parameters[index].takes
            if takes == "code" or (after_code and takes == "value"):
                found.append((child, expansion))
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
            elif takes in ("value", "Arguments"):
                found.append(self.checked(child, expansion))
            else:
                found.append(self.words(takes, child, expansion))
        return found

    def words(self, takes: str, child: list, expansion: Expansion) -> Word | list[Word]:
        """The type or the name that the program wrote for a parameter, as a word, or each of several."""
        if child[0] == MANY:
            found = [self.words(takes, each, expansion) for each in child[1]]
            return [word for each in found for word in (each if isinstance(each, list) else [each])]
        if takes == TYPE or (takes == "TypeArguments" and child[0] != PARAMETER):
            return self.written(child, expansion)
        return expansion.arguments[child[1]] if child[0] == PARAMETER else Word(child[2], child[1], expansion)

    def checked(self, child: list, expansion: Expansion) -> Core | list[Core]:
        """Checks what the program wrote for a parameter: one node, or each of several. Where a
        shorthand's body uses a parameter of its own that repeats, the program's nodes replace it."""
        if child[0] != MANY:
            return self.node(child, expansion)
        found = []
        for each in child[1]:
            made = self.node(each, expansion)
            found += made if isinstance(made, list) else [made]
        return found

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

    def fit(self, feature: Feature, order: tuple, given: list, word: Word, called: list) -> list:
        """Tries one overload on a node's children, once for each function that the name it calls
        can mean. Each try gives a Core if the overload fits, and the error that says why if it
        doesn't. It fits when each name refers to what its parameter expects and its expressions
        can have the types its parameters expect. When a type parameter needs a wider type than
        its first expression gave it, the overload is tried again with that type. `called` gets
        the name of the function that the node calls, if it calls one. `order` says which
        parameter each child is for: see Grammar.orders."""
        values = [None] * len(feature.parameters)
        for index, each in zip(order[0], given):
            if index is not None:  # one of several: see Grammar.add
                values[index] = each[0] if index in feature.single and len(each) == 1 else each
        for index in order[1]:  # what the pattern leaves out is none of it
            values[index] = []
        names = [value for parameter, value in zip(feature.parameters, values) if parameter.takes == "Function"
                 and not (parameter.has("declares") or parameter.has("memberOf") or parameter.has("extended"))]
        called += [] if called else names
        # The functions that it can call: those of the name it has, or the constructors of the type
        # that this declaration's type extends, or none.
        extended = self.types.chain(self.table.owner)[1:2] if feature.inherits else []
        if names and names[0].expansion.feature is not None and names[0].text in self.language.prelude:
            prelude = self.language.prelude[names[0].text]
            owner = self.types.generic.get(prelude) or self.types.get(prelude)
            functions = owner.shape["constructors"] if owner and owner.shape else []
        else:
            functions = self.table.functions.get(names[0].text, []) if names else [
                each for type in extended for each in type.shape["constructors"]] or [None]
        tried = [] if functions else [CheckError(names[0], "E0101", f"unknown name '{names[0].text}'", False)]
        for function in functions:
            wider: dict[str, str] = {}
            hidden = function and self.table.hidden(names[0] if names else word, function["name"], function["access"],
                                                    function["package"], function["result"])
            while not hidden:
                core = Core(feature, list(values), word)
                core.types.update(wider)
                try:
                    tried.append(self.fitted(core, function))
                    break
                except Wider as needed:
                    wider[needed.name] = needed.type
            tried += [hidden] if hidden else []
        return tried

    def fitted(self, core: Core, function: dict | None) -> Core | CheckError:
        feature, deferred, index = core.feature, [], 0
        try:
            for index, parameter in enumerate(feature.parameters):
                value = core.values[index]
                if index in feature.single and isinstance(value, list):
                    raise CheckError(core.word, "E0103", f"expected one value here, found {len(value)}")
                if parameter.has("self"):
                    if self.table.owner is None:
                        raise CheckError(core.word, "E0101", f"'{feature.label}' is for a function that is called "
                                                             f"on an object")
                    self.bind(core, parameter.kind, self.table.owner, core.word)
                if parameter.has("count"):
                    core.values[index] = self.count_of(core, parameter)
                    continue
                if parameter.has("given"):
                    provided = self.provided_for(core, parameter)
                    core.values[index] = self.added(self.language.reads, [provided], core.word)
                    continue
                if parameter.has("declares") or parameter.has("self") or parameter.has("virtual") or (
                        parameter.takes in ("code", "Module", "Character", "String")):
                    continue
                if parameter.takes == "Variable":  # a shorthand keeps the name, for its body to look up
                    local = value if isinstance(value, Local) else self.table.variable(value)
                    core.values[index] = local if feature.body is None else value
                    self.bind(core, parameter.of, local.type, core.word)
                elif parameter.takes == "Function":
                    if parameter.has("memberOf"):
                        function = self.member(core, parameter, value)
                    elif parameter.has("extended"):  # a constructor of the type that this one's type extends
                        value = core.word
                        if function is None:
                            continue
                        core.types.update(self.types.chain(self.table.owner)[1].arguments)
                    elif function.get("abstract"):
                        raise CheckError(value, "E0125", f"'{split(function['result'])[0].rpartition('.')[2]}' has no "
                                                         f"objects of its own: only a type that extends it has")
                    core.values[index] = function if feature.body is None else value
                    target = self.language.target  # only a function that the target supplies has `names`
                    if "names" in function and feature.body is None and target.supplied(function) is None:
                        raise CheckError(value, "E0124", f"{target.name} has no code for '{function['name']}', "
                                                         f"which only the target can supply")
                    core.generics = {**feature.generics, **function.get("generics", {})}
                    for each in [*function["parameters"], function["result"]]:
                        self.known(core, each, value)
                    self.bind(core, parameter.of, function["result"], value)
                elif parameter.takes == "TypeArguments":  # for the type parameters that nothing has given a type
                    own = [name for name in function.get("generics", {}) if name not in core.types] if value else []
                    if len(value) != len(own):
                        raise CheckError(value[0], "E0103", f"'{function['name']}' takes {len(own)} type argument"
                                                            f"{'s' * (len(own) != 1)}, not {len(value)}")
                    for name, each in zip(own, value):
                        self.bind(core, name, each.text, each)
                elif parameter.takes == "Arguments":
                    expected = function["parameters"] if function else []
                    if function is None and value:
                        raise CheckError(value[0].word, "E0103", f"'{self.types[self.table.owner].word}' extends no "
                                                                 f"type, so nothing takes these")
                    if len(value) != len(expected):
                        raise CheckError(core.word, "E0103", f"'{function['name']}' takes {len(expected)} argument"
                                                             f"{'s' * (len(expected) != 1)}, not {len(value)}")
                    for wanted, each in zip(expected, value):
                        self.expect(core, wanted, each, deferred)
                elif parameter.takes != "value":
                    for each in value if isinstance(value, list) else [value]:
                        self.name(core, parameter, each, deferred)
                else:
                    if parameter.has("result") and self.result is None:
                        raise CheckError(core.word, "E0103", f"'{feature.label}' can't have a value here: this "
                                                             f"function returns nothing")
                    if parameter.has("result"):
                        core.types.setdefault(parameter.kind, self.result)
                    if not isinstance(value, tuple):  # an expression that follows code: `late` checks it
                        self.expressions(core, index, deferred)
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
            passed = [each.takes for each in feature.parameters[:index] if not each.has("declares")]
            error.reached, error.called = index, "Function" in passed
            return error
        return core

    def name(self, core: Core, parameter: Parameter, value: Word, deferred: list) -> None:
        """Checks a type, the name of a type, a field, a category or a number that the program wrote
        for a parameter. Where the parameter has several, each is checked the same way."""
        if parameter.takes == TYPE:
            self.bind(core, parameter.of, value.text, value)
        elif parameter.takes == "TypeName":
            qualified = Word(self.qualified_type(value.text, value.expansion), value.token, value.expansion)
            generic, (known, expected) = self.types.generic.get(qualified.text), core.resolve(parameter.of)
            if generic is None or not generic.shape:
                self.bind(core, parameter.of, self.named(qualified).text, value)
            elif not known:  # a generic class by its name: the instance of it that the rest of the node infers
                core.types[parameter.of] = f"{qualified.text}<{','.join(generic.generics)}>"
            elif split(expected)[0] != qualified.text:  # or the instance of it that is expected here
                raise self.mismatch(value, expected, qualified.text)
        elif parameter.takes == "Field":
            self.bind(core, parameter.of, self.known(core, self.member(core, parameter, value), value), value)
        elif parameter.takes == "OfType" and value.text not in self.language.categories:
            raise CheckError(value, "E0102", f"unknown category '{value.text}'")
        elif parameter.takes == "Number":
            deferred.append((parameter.of, value))

    def added(self, feature: Feature, values: list, word: Word) -> Core:
        """A node of a feature that no program writes, which the checker adds itself."""
        made = self.fitted(Core(feature, values, word), None)
        if isinstance(made, CheckError):
            raise made
        return self.commit(made)

    def expressions(self, core: Core, index: int, deferred: list) -> None:
        """Checks the expressions that the program wrote for one parameter: each can have the type
        the parameter expects, and can be assigned to if the parameter is @assignable. A core
        feature assigns to the variable itself, whether a test has narrowed it or not."""
        parameter, value = core.feature.parameters[index], core.values[index]
        values = places = value if isinstance(value, list) else [value]
        if self.unwraps and parameter.has("assignable"):  # a narrowed read is assigned to as the variable it reads
            places = [self.place(each) for each in values]
            if core.feature.body is None:
                values, core.values[index] = places, places if isinstance(value, list) else places[0]
        for each, place in zip(values, places):
            if parameter.has("assignable"):
                self.assignable(core.feature, place)
            self.expect(core, parameter.kind, each, deferred, parameter.has("assignable"))

    def late(self, core: Core, index: int) -> None:
        """Checks an expression that followed code, now that the code is checked. If the overload's
        own type depended on it, that is inferred too."""
        deferred = []
        self.expressions(core, index, deferred)
        self.compatible(core, deferred)
        known, type = core.resolve(core.feature.result)
        if core.pending is not None and known:
            core.type, core.pending = type, None
        core.deferred += deferred
        self.convert(core)
        self.propagate(core)

    def assignable(self, feature: Feature, target: Core) -> None:
        """What a feature assigns to must be an @assignable expression: a variable or a field. A
        parameter that refers to an object can't be assigned, because the caller owns that
        reference and releases it."""
        if target.feature.annotation("assignable") is None:
            raise CheckError(target.word, "E0108", f"'{feature.label}' needs an expression that can be assigned to")
        for value in target.values:
            if isinstance(value, Local) and value.constant:
                raise CheckError(target.word, "E0108", f"'{value.text}' is a constant, so it can't be assigned")
            if isinstance(value, Local) and value.borrowed and self.types[value.type].reference_counted:
                raise CheckError(target.word, "E0108", f"'{value.text}' borrows its object from the caller, so it "
                                                       f"can't be assigned; copy it into a variable first")

    def commit(self, core: Core) -> Core:
        """Makes the overload that fits the node's meaning. It infers the deferred types that depend
        on it, expands a shorthand, declares what a core feature declares, and checks the code in
        its parameters, in the pattern's order."""
        feature, types, core.loose = core.feature, self.types, None
        if feature.annotation("native") is not None and not self.table.native:
            raise CheckError(core.word, "E0123", f"only a package that says @native can declare a function with "
                                                 f"'{feature.label}'")
        if feature.annotation("leaves") is not None and not self.loops:
            raise CheckError(core.word, "E0117", f"'{feature.label}' is only for the body of a loop")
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
        for index in feature.unwritten:
            parameter = feature.parameters[index]
            if not parameter.has("self"):
                continue
            if "Function" in feature.declares or any(each.has("body") for each in feature.parameters):
                # The object a member function is called on: a variable with this name.
                word = Word(parameter.name, core.word.token, core.word.expansion)
                self.object = self.table.declare(word, core.types[parameter.kind], True)
            elif self.object is None:
                raise CheckError(core.word, "E0101", f"'{feature.label}' is for a function that is called on an object")
            core.values[index] = self.object  # in the code of that function: the same object
        constructor = feature.annotation("constructor") is not None
        returns = feature.annotation("ends") is not None and not feature.annotation("ends").values
        if returns and self.result is not None and not any(each.has("result") for each in feature.parameters):
            raise CheckError(core.word, "E0109", f"'{feature.label}' needs a value here: '{self.declared.text}' "
                                                 f"returns {self.language.spell(self.result)}")
        sides: dict[bool, frozenset | None] = {}
        for index in feature.order:
            parameter, value = feature.parameters[index], core.values[index]
            type = core.resolve(parameter.of)[1] if parameter.has("declares") else None
            if type is not None and parameter.takes in ("Variable", "Field") and types[type].void:
                raise CheckError(value, "E0103", f"'{value.text}' can't be {types[type].word}, which has no values")
            if parameter.has("declares") and parameter.takes == "Function":
                self.declared, core.values[index] = value, self.table.own
                self.result = None if constructor or type is None or types[type].void else type
                if constructor and value.text != types[type].word:
                    raise CheckError(value, "E0101", f"the constructor of '{types[type].word}' is named "
                                                     f"'{types[type].word}'")
            elif parameter.has("declares") and parameter.takes == "TypeName":  # a new type, or a type parameter
                if not any(each.takes == "OfType" for each in feature.parameters):
                    # A generic class is checked as the type it is with its own type parameters.
                    given = [self.table.type_names[name] for name, _ in self.table.own["generics"]]
                    self.owner = core.types[parameter.of] = f"{self.table.module}.{value.text}" + (
                        f"<{','.join(given)}>" if given else "")
            elif parameter.has("declares") and parameter.takes == "Variable":
                made = core.values[index] = self.table.declare(value, type, not self.in_body)
                made.constant = parameter.has("constant")
                if feature.kind == self.language.top:  # a variable of the module
                    made.module = self.table.module
                    for each in core.values:
                        if isinstance(each, Core):
                            self.constant(each)
            elif parameter.takes == "Character" and value.text[0] == "'":  # as every target can write it
                value.text = str(ord(unescape(value.text)))
            elif isinstance(value, tuple):  # code, or an expression that follows code
                self.in_body = self.in_body or parameter.has("body")
                if parameter.has("scope"):
                    self.table.open()
                self.loops += parameter.has("loop")
                # With @where or @unless it runs only where the condition is true, or only where it is false.
                facts = frozenset() if parameter.guard is None else self.facts(
                    core.values[feature.order[feature.condition]], parameter.guard)
                core.values[index], after = self.guarded(facts, *value)
                if parameter.has("loop"):  # it can run again, or not at all: what it narrows isn't narrowed after it
                    self.loops -= 1
                elif parameter.guard is None:
                    self.narrowed = after
                else:
                    sides[parameter.guard] = None if ends(core.values[index], True) else after
                if parameter.has("scope"):
                    self.table.close()
                if parameter.takes == "value":
                    self.late(core, index)
        for index in feature.defaulted:  # code that the program left out: see @default
            if not core.values[index]:
                blank, at = self.language.defaults[feature.parameters[index].kind], core.word.token
                core.values[index] = [self.node([*blank[:2], at, at, blank[4]], core.word.expansion)]
        if sides:
            self.join(core.values[feature.order[feature.condition]], sides)
        for place, kept in feature.assigns:  # a variable that gets a new value
            local = core.values[place] if isinstance(core.values[place], Local) else variable(core.values[place])
            if local is not None:
                self.store(local, None if kept is None else core.values[kept])
        return core

    def expand_deferred(self, core: Core) -> None:
        """Expands a shorthand whose expansion waited until its context inferred its type."""
        saved, self.narrowed = self.narrowed, core.narrowed
        try:
            made = lowering.expand(self, core)
        finally:
            self.narrowed = saved
        core.become(made)

    def constant(self, core: Core) -> None:
        """The value of a module's variable is worked out wherever the variable is read, so it
        calls nothing and reads only other such variables."""
        for parameter, value in zip(core.feature.parameters, core.values):
            if parameter.takes in ("Function", "Field") or (isinstance(value, Local) and value.module is None):
                raise CheckError(core.word, "E0118", "the value of a module's constant is made of numbers, operators "
                                                     "and other constants")
            for each in value if isinstance(value, list) else [value]:
                if isinstance(each, Core):
                    self.constant(each)
