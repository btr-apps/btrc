"""Member, operator and setter resolution inside the type checker.

Looks up fields, methods and operators on an object's type (handling inheritance upcasts and
generic class arguments), and redirects assignments on @assignable nodes to their @setter feature.
"""

from __future__ import annotations

from .inference import Core, Inference
from .loader import TYPE, split
from .reader import Feature, Parameter
from .symbol_table import CheckError, UserType, Word


class Members(Inference):
    """The part of the type checker that resolves member accesses, names, operators and setters."""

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

    def member(self, core: Core, parameter: Parameter, word: Word):
        """Member lookup: what a name refers to in the type that @memberOf names, which is the type
        of another parameter or a type parameter: a field's type, a property accessor, or a
        function. An object is read as the type that declares the member."""
        named = str(parameter.annotation("memberOf").values[0])
        other = next((each for each in core.feature.parameters if each.name == named), None)
        generic = named if other is None else other.kind if other.takes == "value" else other.of
        bound = core.types.get(generic)
        if bound is None:
            raise CheckError(word, "E0104", "can't infer the type that this is a member of")
        # A generic class by its name has the functions that every instance of it has.
        type = self.types.get(bound) or self.types.generic.get(split(bound)[0])
        field, prop = parameter.takes == "Field", parameter.takes == "Property"
        if type is None:
            raise CheckError(word, "E0102", self.types.instance(bound))
        declaring, member = self.table.member(type, word, field, parameter.has("extended"), prop=prop)
        conversion = (self.conversion(type.name, declaring.name, word)
                      if (field or prop) and declaring is not type else None)
        if conversion and other is not None and other.takes == "value":
            core.converted += ((core.values[core.feature.parameters.index(other)], conversion),)
            core.types[generic] = declaring.name
        if not field:  # a function or property of a generic class has the class's type parameters
            core.types.update(declaring.arguments)
        if not field and not prop and member["object"] != (other is None or other.takes != "TypeName"):
            raise CheckError(word, "E0101", f"'{word.text}' is called on an object, not on '{type.word}' itself"
                             if member["object"] else f"'{word.text}' is called on '{type.word}' itself, not on an "
                                                      f"object")
        return member

    def operator_member(self, recv_type: UserType, name: str, arity: int, word: Word) -> tuple | None:
        """Looks up a program-declared operator member by name and arity, returning None if absent."""
        try:
            return self.table.member(recv_type, Word(name, word.token, word.expansion), False, False, arity)
        except CheckError as error:
            if error.code == "E0101":
                return None
            raise

    def operator_call(self, pattern: int, first: Feature, given: list, word: Word) -> Core | None:
        """Resolves a program-declared operator overload on the receiver's type (or an abstract
        type parameter carrying the operator's protocol category)."""
        op_name, arity, category, fixed = self.language.pattern_operators[pattern]
        if not given or not isinstance(given[0], Core) or not given[0].type or len(given) - 1 != arity:
            return None
        recv = self.types[given[0].type]
        if recv.abstract and category and category in recv.categories:
            if arity == 1 and (not isinstance(given[1], Core) or given[1].type != recv.name):
                return None
            made = Core(first, list(given), word)
            made.type = fixed or recv.name
            return made
        found = self.operator_member(recv, op_name, arity, word) if isinstance(recv, UserType) else None
        if not found:
            return None
        if first.annotation("assignable") is not None:
            return self.finish_operator(first, [given[0], *given[1:], found[1]], found[0], found[1], given[1:], word)
        return self.finish_operator(self.language.method_call, [given[0], found[1], [], list(given[1:])],
                                    found[0], found[1], given[1:], word)

    def setter_call(self, first: Feature, given: list, word: Word) -> Core:
        """Redirects assignment to an @assignable node whose feature has a @setter."""
        left = given[0]
        setter = self.language.setters[left.feature.name]
        recv, recv_type = left.values[0], self.types[left.values[0].type]
        if setter.name not in self.language.setter_operators:
            prop_name = left.values[1]["name"].rpartition(".")[2]
            declaring, fn = self.table.member(recv_type, Word(prop_name, word.token, word.expansion),
                                              False, False, prop=True, write=True)
            return self.finish_operator(setter, [recv, fn, given[1]], declaring, fn, [given[1]], word)
        op_name, arity, _ = self.language.setter_operators[setter.name]
        found = self.operator_member(recv_type, op_name, arity, word) if isinstance(recv_type, UserType) else None
        if not found:
            raise CheckError(word, "E0108", f"'{left.feature.label}' can't be assigned")
        extra = [left.values[index] for index in left.feature.order[1:]] + [given[1]]
        return self.finish_operator(setter, [recv, *extra, found[1]], found[0], found[1], extra, word)

    def finish_operator(self, feature: Feature, values: list, declaring: UserType, fn: dict, args: list,
                        word: Word) -> Core:
        """Type-checks arguments and receiver upcast for a resolved operator or setter call."""
        core, deferred = Core(feature, values, word), []
        core.generics = {**feature.generics, **fn.get("generics", {})}
        core.types.update(declaring.arguments)
        if feature.parameters[0].kind in feature.generics:
            core.types[feature.parameters[0].kind] = declaring.name
        if values[0].type != declaring.name:
            conversion = self.conversion(values[0].type, declaring.name, values[0].word)
            if conversion is not None:
                core.converted += ((values[0], conversion),)
        for each in [*fn["parameters"], fn["result"]]:
            self.known(core, each, word)
        self.bind(core, feature.result, fn["result"], word)
        for wanted, each in zip(fn["parameters"], args):
            self.expect(core, wanted, each, deferred)
        known, result = core.resolve(feature.result)
        core.type, core.pending = (result, None) if known else (None, result)
        core.category = None if known else self.category(core, result)
        self.compatible(core, deferred)
        core.deferred = deferred
        return self.commit(core)
