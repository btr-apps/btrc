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

An expression whose type can't be inferred from the expression itself, like a number, is deferred.
Its type is inferred from the overload it is an argument of, or from that overload's own context.
"""

from __future__ import annotations

from . import lowering
from .loader import VALUE, Feature, Language, Parameter, a
from .parser import MANY, MEMBER, PARAMETER
from .symbol_table import CheckError, Expansion, Local, SymbolTable, Word


class Core:
    """A node of the typed tree: one use of a feature, which is a core feature once the declaration
    is checked. `values` has one entry per parameter: a Core, a list of them, or what a name
    refers to: a variable, a function, or the Word itself."""
    __slots__ = ("feature", "values", "word", "generics", "types", "type", "pending", "category", "deferred")

    def __init__(self, feature: Feature, values: list, word: Word):
        self.feature, self.values, self.word = feature, values, word
        self.generics = feature.generics  # its type parameters and those of the function it calls: each one's category
        self.types: dict[str, str] = {}  # the type of each type parameter, once inferred
        self.type: str | None = None  # an expression's type, once it has one
        self.pending: str | None = None  # the type parameter that its type is, while that isn't inferred yet
        self.category: str | None = None  # the category that type must be in
        self.deferred: list[tuple] = []  # (type parameter, an expression or a number whose type it will be)

    def described(self) -> str:
        """Its type for an error message, or its category while the type isn't inferred."""
        return self.type or a(self.category or "value")

    def resolve(self, wanted: str | None) -> tuple[bool, str | None]:
        """What a parameter expects here: (True, a type), or (False, a type parameter that has no
        type yet). A feature's type parameter can be a type parameter of the function it calls,
        which has a type in its turn."""
        if wanted in self.feature.generics:
            if wanted not in self.types:
                return False, wanted
            wanted = self.types[wanted]
        if wanted in self.generics and wanted not in self.feature.generics:
            if wanted not in self.types:
                return False, wanted
            wanted = self.types[wanted]
        return True, wanted


class Checker:
    def __init__(self, language: Language, table: SymbolTable):
        self.language, self.table, self.types = language, table, table.types
        self.owner: str | None = None  # the type this declaration declares, while its members are checked
        self.in_body = False  # whether the @body has begun: a variable declared before it is a parameter
        self.result: str | None = None  # the return type of this declaration's function
        self.declared: Word | None = None  # that function's name
        self.expansions = 0  # how many shorthands this declaration has expanded so far

    def declaration(self, tree: list) -> Core:
        return self.node(tree, Expansion(0, None, [], None))

    def node(self, node: list, expansion: Expansion) -> Core:
        """Checks one node: picks the overload of its pattern that fits, or reports why none does."""
        if node[0] == PARAMETER:
            return self.substitute(node, expansion)
        overloads = self.language.grammar.patterns[node[1]]
        first, word = overloads[0], Word("", node[2], expansion)
        if node[0] == MEMBER:  # checked by itself: here it is only a member of the type being declared
            stub = Core(first, None, word)
            stub.types = {parameter.kind: self.owner for parameter in first.parameters if parameter.has("self")}
            return stub
        given = self.given(first, node[4], expansion)
        called = [each for index, each in zip(first.order, given) if first.parameters[index].takes == "Function"
                  and not first.parameters[index].has("declares") and not first.parameters[index].has("memberOf")]
        if called and called[0].text not in self.table.functions:
            raise CheckError(called[0], "E0101", f"unknown name '{called[0].text}'")
        tried = []
        for feature in overloads:
            values = [None] * len(feature.parameters)
            for index, each in zip(feature.order, given):
                values[index] = each
            for function in self.table.functions[called[0].text] if called else [None]:
                tried.append(self.fit(Core(feature, list(values), word), function))
        fits = [core for core in tried if isinstance(core, Core)]
        fewest = min((len(core.feature.generics) for core in fits), default=0)
        fits = [core for core in fits if len(core.feature.generics) == fewest]  # the most specific overloads
        if len(fits) == 1:
            return self.commit(fits[0])
        where, label = (called[0], called[0].text) if called else (word, first.label)
        if fits:
            raise CheckError(where, "E0107", f"'{label}' is ambiguous here: more than one declaration matches")
        real = [miss for miss in tried if miss.named] or tried  # the overloads whose names fit, if any
        precise = [miss for miss in real if miss.code != "E0103"]
        if precise or (len(real) == 1 and (len(tried) > 1 or first.kind != VALUE)):
            raise max(precise or real, key=lambda miss: miss.reached)  # the overload that got furthest explains best
        found = [each for value in given for each in (value if isinstance(value, list) else [value])]
        described = ", ".join(each.described() for each in found if isinstance(each, Core))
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
            elif takes in ("value", "Arguments"):
                found.append(self.checked(child, expansion))
            elif child[0] == PARAMETER:
                found.append(expansion.arguments[child[1]])
            else:
                found.append(Word(child[2], child[1], expansion))
        return found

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
            return argument
        made = self.checked(*argument)
        if expansion.feature.parameters[node[1]].takes == "value":
            expansion.arguments[node[1]] = made
        return made

    def fit(self, core: Core, function: dict | None) -> Core | CheckError:
        """Tries one overload on a node. It fits when each name refers to what its parameter
        expects and its expressions can have the types its parameters expect. If it doesn't fit, the error
        says why."""
        feature, deferred, index = core.feature, [], 0
        try:
            for index, parameter in enumerate(feature.parameters):
                value = core.values[index]
                if parameter.has("self"):
                    if self.table.owner is None:
                        raise CheckError(core.word, "E0003", f"'{feature.label}' is a member of a type, so it is "
                                                             f"declared inside one")
                    self.bind(core, parameter.kind, self.table.owner, core.word)
                if parameter.has("declares") or parameter.has("self") or parameter.takes in ("code", "Module"):
                    continue
                if parameter.takes == "Type":
                    qualified = self.table.type_names.get(value.text, value.text)
                    if qualified not in self.types:
                        raise CheckError(value, "E0102", f"unknown type '{value.text}'", False)
                    self.bind(core, parameter.of, qualified, value)
                elif parameter.takes == "Variable":
                    core.values[index] = value if isinstance(value, Local) else self.table.variable(value)
                    self.bind(core, parameter.of, core.values[index].type, core.word)
                elif parameter.takes == "Field":
                    self.bind(core, parameter.of, self.known(core, self.member(core, parameter, value), value), value)
                elif parameter.takes == "Function":
                    if parameter.has("memberOf"):
                        function = self.member(core, parameter, value)
                    core.values[index] = function
                    core.generics = {**feature.generics, **function.get("generics", {})}
                    for each in [*function["parameters"], function["result"]]:
                        self.known(core, each, value)
                    self.bind(core, parameter.of, function["result"], value)
                elif parameter.takes == "OfType":
                    if value.text not in self.language.categories:
                        raise CheckError(value, "E0102", f"unknown category '{value.text}'")
                elif parameter.takes == "Number":
                    deferred.append((parameter.of, value))
                elif parameter.takes == "Arguments":
                    expected = function["parameters"]
                    if len(value) != len(expected):
                        raise CheckError(core.word, "E0103", f"'{function['name']}' takes {len(expected)} arguments, "
                                                             f"not {len(value)}")
                    for wanted, each in zip(expected, value):
                        self.expect(core, wanted, each, deferred)
                else:
                    if parameter.has("result") and self.result is None:
                        raise CheckError(core.word, "E0103", f"'{feature.label}' can't have a value here: this "
                                                             f"function returns nothing")
                    if parameter.has("result"):
                        core.types.setdefault(parameter.kind, self.result)
                    # An expression that follows code is still a tuple here: `late` checks it.
                    for each in [] if isinstance(value, tuple) else value if isinstance(value, list) else [value]:
                        if parameter.has("assignable"):
                            self.assignable(feature, each)
                        self.expect(core, parameter.kind, each, deferred)
            known, result = core.resolve(feature.result)
            if not known:
                core.pending, core.category = result, core.generics[result]
            elif feature.kind == VALUE:
                core.type = result
            self.compatible(core, deferred)
            core.deferred = deferred
        except CheckError as error:
            error.reached = index
            return error
        return core

    def assignable(self, feature: Feature, target: Core) -> None:
        """What a feature assigns to must be an @assignable expression: a variable or a field. A
        parameter that refers to an object can't be assigned, because the caller owns that
        reference and releases it."""
        if target.feature.annotation("assignable") is None:
            raise CheckError(target.word, "E0108", f"'{feature.label}' needs an expression that can be assigned to")
        for value in target.values:
            if isinstance(value, Local) and value.borrowed and self.types[value.type].reference_counted:
                raise CheckError(target.word, "E0108", f"'{value.text}' borrows its object from the caller, so it "
                                                       f"can't be assigned; copy it into a variable first")

    def known(self, core: Core, type: str, word: Word) -> str:
        """A type that another declaration's interface names. If there is no such type, that
        declaration reports it, so the error here has no code and isn't printed."""
        if type not in self.types and type not in core.generics:
            raise CheckError(word, "", f"unknown type '{type}'")
        return type

    def member(self, core: Core, parameter: Parameter, word: Word):
        """Member lookup: what a name refers to in the type of the parameter that @memberOf names: a
        field's type, or a function. A type's own members can use its private ones."""
        names = [each.name for each in core.feature.parameters]
        other = core.feature.parameters[names.index(str(parameter.annotation("memberOf").values[0]))]
        bound = core.types.get(other.kind if other.takes == "value" else other.of)
        if bound is None:
            raise CheckError(word, "E0104", "can't infer the type that this is a member of")
        type, field = self.types[bound], parameter.takes == "Field"
        found = (type.fields if field else type.functions).get(word.text)
        if found is None:
            if word.text not in (type.functions if field else type.fields):
                raise CheckError(word, "E0101", f"'{type.word}' has no member '{word.text}'")
            raise CheckError(word, "E0101", f"'{word.text}' is a function of '{type.word}', not a field" if field else
                             f"'{word.text}' is a field of '{type.word}', not a function")
        member, exported = (found[0], found[1]) if field else (found[0], found[0]["exported"])
        if not exported and type.name != self.table.owner:
            raise CheckError(word, "E0115", f"'{word.text}' is private to '{type.word}'")
        if not field and member["object"] != (other.takes != "Type"):
            raise CheckError(word, "E0101", f"'{word.text}' is called on an object, not on '{type.word}' itself"
                             if member["object"] else f"'{word.text}' is called on '{type.word}' itself, not on an "
                                                      f"object")
        return member

    def compatible(self, core: Core, deferred: list) -> None:
        """An expression with no type yet must be in the category of the type its parameter expects."""
        for wanted, value in deferred:
            (known, type), fine = core.resolve(wanted), True
            found = value.category if isinstance(value, Core) else None
            if known:
                fine = found is None or found in self.types[type].categories
            elif type == core.pending:
                fine = None in (found, core.category) or found == core.category
                core.category = core.category or found
            if not fine:
                expected = type if type in self.types else a(core.category)
                raise CheckError(value.word, "E0103", f"expected {expected}, found {value.described()}")

    def late(self, core: Core, index: int) -> None:
        """Checks the type of an expression that followed code, now that the code is checked. If the
        overload's own type depended on it, that is inferred too."""
        value, deferred = core.values[index], []
        for each in value if isinstance(value, list) else [value]:
            self.expect(core, core.feature.parameters[index].kind, each, deferred)
        self.compatible(core, deferred)
        if core.pending in core.types:
            core.type, core.pending = core.resolve(core.pending)[1], None
        core.deferred += deferred
        self.propagate(core)

    def expect(self, core: Core, wanted: str, value: Core, deferred: list) -> None:
        """Checks an expression against the type its parameter expects: now if the expression has
        a type, and later if it is deferred."""
        if value.pending is None:
            self.bind(core, wanted, value.type, value.word)
        else:
            deferred.append((wanted, value))

    def bind(self, core: Core, wanted: str | None, type: str, word: Word) -> None:
        """Checks a type against what a parameter expects. If that is a type parameter with no type
        yet, this type becomes its type."""
        known, wanted = core.resolve(wanted)
        if not known:
            category, bound = core.generics[wanted], self.types.get(type)
            if category is not None and bound is not None and category not in bound.categories:
                raise CheckError(word, "E0103", f"expected {a(category)}, found {type}")
            core.types[wanted] = type
        elif wanted is not None and wanted != type:
            raise CheckError(word, "E0103", f"expected {wanted}, found {type}")

    def commit(self, core: Core) -> Core:
        """Makes the overload that fits the node's meaning. It infers the deferred types that depend
        on it, expands a shorthand, declares what a core feature declares, and checks the code in
        its parameters, in the pattern's order."""
        feature, types = core.feature, self.types
        self.propagate(core)
        if feature.body is not None:
            return lowering.expand(self, core)
        for index, parameter in enumerate(feature.parameters):
            if parameter.has("self"):  # the object a member function is called on: a variable with the parameter's name
                word = Word(parameter.name, core.word.token, core.word.expansion)
                core.values[index] = self.table.declare(word, core.types[parameter.kind], True)
        constructor = feature.annotation("constructor") is not None
        returns = feature.annotation("ends") is not None and not feature.annotation("ends").values
        if returns and self.result is not None and not any(each.has("result") for each in feature.parameters):
            raise CheckError(core.word, "E0109", f"'{feature.label}' needs a value here: '{self.declared.text}' "
                                                 f"returns {self.result}")
        for index in feature.order:
            parameter, value = feature.parameters[index], core.values[index]
            type = core.resolve(parameter.of)[1] if parameter.has("declares") else None
            if parameter.has("declares") and parameter.takes == "Function":
                self.declared, core.values[index] = value, self.table.own
                self.result = None if constructor or type is None or types[type].void else type
                if constructor and value.text != types[type].word:
                    raise CheckError(value, "E0101", f"the constructor of '{types[type].word}' is named "
                                                     f"'{types[type].word}'")
            elif parameter.has("declares") and parameter.takes == "Type":  # a new type, unless it is a type parameter
                if not any(each.takes == "OfType" for each in feature.parameters):
                    self.owner = core.types[parameter.of] = f"{self.table.module}.{value.text}"
            elif parameter.has("declares") and parameter.takes == "Variable":
                if types[type].void:
                    raise CheckError(value, "E0103", f"'{value.text}' can't be {type}, which has no values")
                core.values[index] = self.table.declare(value, type, not self.in_body)
            elif isinstance(value, tuple):  # code, or an expression that follows code
                self.in_body = self.in_body or parameter.has("body")
                if parameter.has("scope"):
                    self.table.open()
                core.values[index] = self.checked(*value)
                if parameter.has("scope"):
                    self.table.close()
                if parameter.takes == "value":
                    self.late(core, index)
        return core

    def propagate(self, core: Core) -> None:
        """Infers the deferred types that depend on this overload's type parameters, now that those
        have types. What depends on the overload's own result type stays deferred until the
        overload's context gives that type."""
        deferred, core.deferred = core.deferred, []
        for wanted, value in deferred:
            known, type = core.resolve(wanted)
            if known:
                self.infer(value, type)
            elif type == core.pending:
                core.deferred.append((wanted, value))
            else:
                category = core.generics[type]
                where = value if isinstance(value, Word) else value.word
                raise CheckError(where, "E0104", f"can't infer which {category + ' ' if category else ''}type this is")

    def infer(self, value: Core | Word, type: str) -> None:
        """Gives a deferred expression the type its context expects, and checks that a number fits
        in that type's range."""
        if isinstance(value, Word):
            limits = self.types[type]
            if limits.lowest is None or not limits.lowest <= int(value.text) <= limits.highest:
                raise CheckError(value, "E0105", f"{value.text} doesn't fit in {limits.described}")
        else:
            value.types[value.pending], value.type, value.pending = type, type, None
            self.propagate(value)
