"""Member, operator and setter resolution inside the type checker.

Looks up fields, methods and operators on an object's type (handling inheritance upcasts and
generic class arguments), and redirects assignments on @assignable nodes to their @setter feature.
"""

from __future__ import annotations

from .inference import Core, Inference
from .loader import TYPE, split
from .reader import Feature, Parameter
from .symbol_table import CheckError, Local, UserType, Word


class Members(Inference):
    """The part of the type checker that resolves member accesses, names, arguments, operators and setters."""

    def assignable(self, feature: Feature, target: Core) -> None:
        """What a feature assigns to must be an @assignable expression: a variable, field, property
        or indexed element. A parameter that refers to an object can't be assigned, because the
        caller owns that reference and releases it."""
        if target.feature.annotation("assignable") is None:
            raise CheckError(target.word, "E0108", f"'{feature.label}' needs an expression that can be assigned to")
        for value in target.values:
            if isinstance(value, Local) and value.constant:
                raise CheckError(target.word, "E0108", f"'{value.text}' is a constant, so it can't be assigned")
            if isinstance(value, Local) and value.borrowed and self.types[value.type].reference_counted:
                raise CheckError(target.word, "E0108", f"'{value.text}' borrows its object from the caller, so it "
                                                       f"can't be assigned; copy it into a variable first")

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

    def arguments(self, core: Core, index: int, function: dict | None, value: list, deferred: list) -> None:
        """Checks call arguments, reordering named arguments by parameter label and inserting
        @defaultArgument nodes for omitted parameters with default values."""
        expected = function["parameters"] if function else []
        if function is None:
            if value:
                raise CheckError(value[0].word, "E0103", f"'{self.types[self.table.owner].word}' extends no "
                                                         f"type, so nothing takes these")
            return
        labels, defaults = function.get("labels", []), set(function.get("defaults", []))
        named = any(each.feature.named_argument for each in value)
        if not defaults and not named:
            if len(value) != len(expected):
                raise CheckError(core.word, "E0103", f"'{function['name']}' takes {len(expected)} argument"
                                                     f"{'s' * (len(expected) != 1)}, not {len(value)}")
            for wanted, each in zip(expected, value):
                self.expect(core, wanted, each, deferred)
            return
        ordered: list = [None] * len(expected)
        seen_named, pos = False, 0
        for each in value:
            if each.feature.named_argument:
                seen_named = True
                label_word, expr = each.values
                if label_word.text not in labels:
                    raise CheckError(label_word, "E0103", f"'{function['name']}' has no parameter '{label_word.text}'")
                slot = labels.index(label_word.text)
                if ordered[slot] is not None:
                    raise CheckError(label_word, "E0103", f"argument for '{label_word.text}' is already given")
                ordered[slot] = expr
            else:
                if seen_named:
                    raise CheckError(each.word, "E0103", "positional argument can't follow a named argument")
                if pos >= len(expected):
                    raise CheckError(core.word, "E0103", f"'{function['name']}' takes at most {len(expected)} "
                                                         f"argument{'s' * (len(expected) != 1)}, not {len(value)}")
                ordered[pos], pos = each, pos + 1
        for slot, (wanted, each) in enumerate(zip(expected, ordered)):
            if each is not None:
                self.expect(core, wanted, each, deferred)
        for slot, wanted in enumerate(expected):
            if ordered[slot] is not None:
                continue
            if slot not in defaults:
                if not named and defaults:
                    least = len(expected) - len(defaults)
                    raise CheckError(core.word, "E0103", f"'{function['name']}' takes at least {least} argument"
                                                         f"{'s' * (least != 1)}, not {len(value)}")
                raise CheckError(core.word, "E0103", f"'{function['name']}' needs an argument for '{labels[slot]}'")
            arg = Core(self.language.default_argument,
                       [function, Word(str(slot), core.word.token, core.word.expansion)], core.word)
            arg.generics = {**arg.feature.generics, **function.get("generics", {})}
            arg.types = core.types
            known, resolved = core.resolve(wanted)
            if known:
                arg.type = resolved
            else:
                arg.pending = resolved
                deferred.append((wanted, arg))
            ordered[slot] = arg
        if core.feature.body is None:
            core.values[index] = ordered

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
