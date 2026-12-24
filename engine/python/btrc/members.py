"""Member, argument, name, assignable, operator and setter resolution inside the type checker.

Resolves fields, methods, properties, operators, named/default arguments, assignable targets,
declaration bindings, and @assignTarget redirections on an object's type.
"""

from . import layout
from .type_text import no_length
from .inference import Core, Inference, wrap_implicit
from .lexer import number
from .loader import TYPE, a, split
from .parser import LEAF, MANY, NODE
from .reader import LENGTH, Feature, Parameter
from .symbol_table import CheckError, UserType, Word


class Members(Inference):
    """The part of the type checker that resolves member accesses, names, arguments, operators and setters."""

    def assignable(self, feature: Feature, target: Core) -> None:
        """What a feature assigns to must be an assignable `@lvalue` expression."""
        layout.check_assignable(self, feature, target)

    def name(self, core: Core, parameter: Parameter, value: Word, deferred: list) -> None:
        """Checks a type, the name of a type, a field, a category or a number that the program wrote
        for a parameter. Where the parameter has several, each is checked the same way."""
        if parameter.takes == TYPE:
            if parameter.subtype is not None and value.text != parameter.subtype and not self.types.subtype(
                    value.text, parameter.subtype):
                raise self.mismatch(value, parameter.subtype, value.text)
            kept = core.feature.annotation("immutable") or any(
                each.of == parameter.of and each.has("immutable") for each in core.feature.parameters)
            self.bind(core, parameter.of, self.types.read_only(value.text) if kept else value.text, value)
        elif parameter.takes == "TypeName":
            if not isinstance(value, Word):
                raise CheckError(value.word, "E0101", "expected a type name", False)
            qualified = Word(self.qualified_type(value.text, value.expansion), value.token, value.expansion)
            generic, (known, expected) = self.types.generic.get(qualified.text), core.resolve(parameter.of)
            if parameter.has("matches") and self.matched is not None:
                got = self.named(qualified).text
                if got != self.matched:
                    raise self.mismatch(value, self.matched, got)
                self.bind(core, parameter.of, got, value)
            elif generic is None or not generic.shape:
                self.bind(core, parameter.of, self.named(qualified).text, value)
            elif not known and parameter.of in core.generics:
                core.types[parameter.of] = f"{qualified.text}<{','.join(generic.generics)}>"
            elif split(expected)[0] != qualified.text:  # or the instance of it that is expected here
                raise self.mismatch(value, expected, qualified.text)
        elif parameter.takes == "Field":
            self.bind(core, parameter.of, self.known(core, self.member(core, parameter, value), value), value)
        elif parameter.takes == "OfType" and value.text not in self.language.categories:
            raise CheckError(value, "E0102", f"unknown category '{value.text}'")
        elif parameter.takes == "Annotation":
            if (known := self.table.annotations.get(f":{value.text}")) is None:
                raise CheckError(value, "E0101", f"unknown annotation '@{value.text}'")
            if known[1] is not None and core.feature.kind in self.language.produced_kinds:
                raise CheckError(value, "E0139", f"'@{value.text}' is a rule, and a rule forbids effects")
        elif parameter.takes == "Number" and core.generics.get(parameter.of) == LENGTH:
            text = str(number(value.text)) if value.text.isdecimal() else value.text
            if (found := self.types.get(text)) is None or LENGTH not in found.categories:
                raise CheckError(value, "E0102", no_length(text, self.language.spell(text)))
            self.bind(core, parameter.of, text, value)
        elif parameter.takes == "Number":
            deferred.append((parameter.of, value))

    def check_function_ref(self, core: Core, function: dict, word: Word) -> None:
        """Validates a @memberOf `Function` parameter without `Arguments` against the feature's values."""
        feature = core.feature
        if (feature.accessor != "" or feature.setter_for is not None
                or any(p.takes == "Arguments" or p.has("binds") for p in feature.parameters)):
            return
        vals = [core.values[i] for i, p in enumerate(feature.parameters)
                if p.takes == "value" and isinstance(core.values[i], Core) and core.values[i].type]
        expected = function["parameters"]
        if len(expected) != len(vals):
            raise CheckError(word, "E0103", f"'{function['name']}' takes {len(expected)} argument"
                                            f"{'s' * (len(expected) != 1)}, not {len(vals)}")
        for exp, arg in zip(expected, vals):
            known, exp_t = core.resolve(exp)
            if known and exp_t != arg.type and self.conversion(arg.type, exp_t, arg.word) is None:
                raise self.mismatch(arg.word, exp_t, arg.type)

    def member(self, core: Core, parameter: Parameter, word: Word):
        """Member lookup: what a name refers to in the type that @memberOf names, which is the type
        of another parameter or a type parameter: a field's type, a property accessor, or a
        function. An object is read as the type that declares the member, and no overload fits worse for that."""
        named, *known = map(str, parameter.annotation("memberOf").values)
        other = next((each for each in core.feature.parameters if each.name == named), None)
        generic = named if other is None else other.kind if other.takes == "value" else other.of
        bound = core.resolve(generic)[1] if known else core.types.get(generic)
        if bound is None:
            raise CheckError(word, "E0104", "can't infer the type that this is a member of")
        # A generic class by its name has the functions that every instance of it has.
        type = self.types.get(bound) or self.types.generic.get(split(bound)[0])
        field, accessor = parameter.takes == "Field", core.feature.accessor
        if word.text in known:
            return parameter.of
        if type is None or known:
            raise CheckError(word, "E0102", self.types.instance(bound)) if type is None else CheckError(
                word, "E0101", f"'{type.word}' has no member '{word.text}'")
        if field and core.feature.components:
            return self.table.component(core, type, word)
        declaring, member = self.table.member(type, word, field, parameter.has("super"), accessor=accessor)
        conversion = (self.conversion(type.name, declaring.name, word)
                      if (field or accessor) and declaring is not type else None)
        if conversion and other is not None and other.takes == "value":
            index = core.feature.parameters.index(other)
            core.values[index] = wrap_implicit(core.values[index], conversion)
            core.types[generic] = declaring.name
        if not field:  # a function of a generic class has the class's type parameters
            for g, cat in member.get("constraints", ()):
                if g in declaring.arguments and cat not in self.types[declaring.arguments[g]].categories:
                    got = self.language.spell(declaring.arguments[g])
                    err = CheckError(word, "E0103", f"'{word.text}' requires {a(cat)}, not {got}")
                    err.called = True
                    raise err
            core.types.update(declaring.arguments)
        if field:
            is_static = word.text in (declaring.shape.get("variants") or ()) or word.text in declaring.static_fields
            want_static = other is not None and other.takes == "TypeName"
            if is_static != want_static:
                raise CheckError(word, "E0101",
                                 f"'{word.text}' is accessed on '{type.word}' itself, not on a value" if is_static
                                 else f"'{word.text}' is a field of an object, not of '{type.word}' itself")
        if not field and member["object"] != (other is None or other.takes != "TypeName"):
            raise CheckError(word, "E0101", f"'{word.text}' is called on an object, not on '{type.word}' itself"
                             if member["object"] else f"'{word.text}' is called on '{type.word}' itself, not on an "
                                                      f"object")
        if not field and not core.feature.callable:
            layout.check_mutating_call(self, core, member, word)
        return member

    def no_member(self, feature: Feature, given: list, found: list) -> None:
        """The error for a member of a type that has none, as in `4.name`."""
        name = next((each for i, each in zip(feature.order, given) if feature.parameters[i].has("memberOf")), None)
        if isinstance(name, Word):
            owner = (found[0] if isinstance(found[0], Core) else self.table.variable(found[0])).type
            if owner and not self.types[owner].functions:
                raise CheckError(name, "E0101", f"'{self.language.spell(owner)}' has no member '{name.text}'")

    def arguments(self, core: Core, index: int, function: dict | None, value: list, deferred: list) -> None:
        """Checks call arguments, reordering named arguments by parameter label and inserting
        @synthesized(defaultArgument) nodes for omitted parameters with default values."""
        expected = function["parameters"] if function else []
        if function is None:
            if value:
                raise CheckError(value[0].word, "E0103", f"'{self.types[self.table.owner].word}' extends no "
                                                         f"type, so nothing takes these")
            return
        labels, defaults, lazy = function.get("labels", []), set(function.get("defaults", [])), function.get("lazy", ())
        named = any(each.feature.named_argument for each in value)
        if not defaults and not named and len(value) != len(expected):
            raise CheckError(core.word, "E0103", f"'{function['name']}' takes {len(expected)} argument"
                                                 f"{'s' * (len(expected) != 1)}, not {len(value)}")
        ordered, seen_named, pos = [None] * len(expected), False, 0
        for each in value:
            if each.feature.named_argument:
                seen_named, (label_word, expr) = True, each.values
                if label_word.text not in labels:
                    raise CheckError(label_word, "E0103", f"'{function['name']}' has no parameter '{label_word.text}'")
                slot = labels.index(label_word.text)
                if ordered[slot] is not None:
                    raise CheckError(label_word, "E0103", f"argument for '{label_word.text}' is already given")
                ordered[slot], expr.raw = expr, (each.raw[0][4][1], each.raw[1])
            elif seen_named:
                raise CheckError(each.word, "E0103", "positional argument can't follow a named argument")
            elif pos >= len(expected):
                raise CheckError(core.word, "E0103", f"'{function['name']}' takes at most {len(expected)} "
                                                     f"argument{'s' * (len(expected) != 1)}, not {len(value)}")
            else:
                ordered[pos], pos = each, pos + 1
        for slot, (wanted, each) in enumerate(zip(expected, ordered)):
            if each is not None:
                ordered[slot] = self.closures.lazy(self, core, wanted, each) if slot in lazy else each
                self.expect(core, wanted, ordered[slot], deferred)
        for slot, wanted in enumerate(expected):
            if ordered[slot] is not None:
                continue
            if slot not in defaults:
                least = len(expected) - len(defaults)
                msg = (f"'{function['name']}' takes at least {least} argument{'s' * (least != 1)}, not {len(value)}"
                       if not named and defaults else f"'{function['name']}' needs an argument for '{labels[slot]}'")
                raise CheckError(core.word, "E0103", msg)
            if (placed := function.get("placed", {}).get(str(slot))) is not None:  # it stands at the call: see @place
                ordered[slot] = self.node([NODE, placed, *[core.word.token] * 2, []], core.word.expansion)
                self.expect(core, wanted, ordered[slot], deferred)
                continue
            arg = Core(self.language.default_argument,
                       [function, Word(str(slot), core.word.token, core.word.expansion)], core.word)
            arg.generics = {**arg.feature.generics, **function.get("generics", {})}
            known, resolved = core.resolve(wanted)
            if known:
                arg.type, arg.types[arg.feature.result] = resolved, resolved
            else:
                arg.pending = resolved
                deferred.append((wanted, arg))
            ordered[slot] = arg
        if core.feature.body is None:
            core.values[index] = ordered

    def operator_member(self, recv_type: UserType, name: str, arity: int, word: Word) -> tuple | None:
        """Looks up a program-declared instance operator member by name and arity, or None if absent."""
        try:
            declaring, fn = self.table.member(recv_type, Word(name, word.token, word.expansion), False, False, arity)
            return (declaring, fn) if fn["object"] and len(fn["generics"]) == len(declaring.shape["generics"]) else None
        except CheckError as error:
            if error.code == "E0101":
                return None
            raise

    def operator_call(self, pattern: int, first: Feature, given: list, word: Word, commit: bool = True) -> Core | None:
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
            made.types = {p.kind: v.type for p, v in zip(first.parameters, given)
                          if p.kind in first.generics and isinstance(v, Core) and v.type}
            if first.result in first.generics:
                made.types.setdefault(first.result, made.type)
            return made
        found = self.operator_member(recv, op_name, arity, word) if isinstance(recv, UserType) else None
        if not found:
            return None
        target, vals = ((first, [given[0], *given[1:], found[1]]) if first.annotation("lvalue") is not None
                        else (self.language.method_call, [given[0], found[1], [], list(given[1:])]))
        return self.finish_operator(target, vals, found[0], found[1], given[1:], word, commit)

    def setter_call(self, first: Feature, given: list, word: Word, commit: bool = True) -> Core:
        """Redirects assignment to an @lvalue node whose feature has an @assignTarget."""
        left, recv, setter = given[0], given[0].values[0], self.language.setters[given[0].feature.name]
        while isinstance(recv, Core) and recv.feature.cast:
            recv = recv.values[0]
        recv_type = self.types[recv.type]
        if setter.name not in self.language.setter_operators:
            if not setter.accessor:
                made = self.fitted(Core(setter, [left.values[0], *left.values[1:], given[1]], word), None)
                if isinstance(made, CheckError):
                    raise made
                return self.commit(made) if commit else made
            prop_name = left.values[1]["name"].rpartition(".")[2]
            declaring, fn = self.table.member(recv_type, Word(prop_name, word.token, word.expansion),
                                              False, False, accessor=setter.accessor)
            return self.finish_operator(setter, [recv, fn, given[1]], declaring, fn, [given[1]], word, commit)
        op_name, arity, _ = self.language.setter_operators[setter.name]
        found = self.operator_member(recv_type, op_name, arity, word) if isinstance(recv_type, UserType) else None
        if not found:
            raise CheckError(word, "E0108", f"'{left.feature.label}' can't be assigned")
        extra = [left.values[index] for index in left.feature.order[1:]] + [given[1]]
        return self.finish_operator(setter, [recv, *extra, found[1]], found[0], found[1], extra, word, commit)

    def finish_operator(self, feature: Feature, values: list, declaring: UserType, fn: dict, args: list,
                        word: Word, commit: bool = True) -> Core:
        """Type-checks arguments and receiver upcast for a resolved operator or setter call."""
        core, deferred = Core(feature, values, word), []
        core.generics, core.types = {**feature.generics, **fn.get("generics", {})}, dict(declaring.arguments)
        if feature.parameters[0].kind in feature.generics:
            core.types[feature.parameters[0].kind] = declaring.name
        if values[0].type != declaring.name:
            if (conv := self.conversion(values[0].type, declaring.name, values[0].word)) is not None:
                core.converted += ((values[0], conv),)
        for each in [*fn["parameters"], fn["result"]]:
            self.known(core, each, word)
        self.bind(core, feature.result, fn["result"], word)
        for wanted, each in zip(fn["parameters"], args):
            self.expect(core, wanted, each, deferred)
        known, result = core.resolve(feature.result)
        core.type, core.pending = (result, None) if known else (None, result)
        core.category, core.deferred = None if known else self.category(core, result), deferred
        if feature.setter_for is not None:
            layout.check_mutating_call(self, core, fn, word)
        self.compatible(core, deferred)
        return self.commit(core) if commit else core

    def bind_self(self, core: Core) -> None:
        """Declares or binds unwritten @self parameters on a member feature."""
        feature = core.feature
        for index in feature.unwritten:
            if not (parameter := feature.parameters[index]).has("self"):
                continue
            if "Function" in feature.declares or any(each.has("body") for each in feature.parameters):
                exp = next((core.values[i].expansion for i, p in enumerate(feature.parameters)
                            if p.has("declares") and isinstance(core.values[i], Word)), core.word.expansion)
                own, type = self.table.own, core.types[parameter.kind]
                if not own.get("constructor") and not self.language.restrictions & {*own.get("effects", ())}:
                    type = self.types.read_only(type)  # what a method says that it does, its code does
                self.object = self.table.declare(Word(parameter.name, core.word.token, exp), type, True)
                if not self.types[self.object.type].heap:
                    if feature.annotation("constructor") is not None or self.table.own.get("mutating"):
                        self.object.by_ref = True
                    else:
                        self.object.immutable = True
            elif self.object is None and self.owner is None:
                raise CheckError(core.word, "E0101", f"'{feature.label}' is for a function that is called on an object")
            core.values[index] = self.object

    def declare_item(self, core: Core, index: int, parameter: Parameter, value: Word, constructor: bool) -> None:
        """Declares a function, type, field, or variable (and default parameter metadata) in commit()."""
        feature, types, type = core.feature, self.types, core.resolve(parameter.of)[1]
        check_void = (parameter.takes == "Variable" or (parameter.takes == "Field" and "." not in value.text)
                      or (parameter.takes == "Function" and self.table.own.get("accessor") == "get"))
        if check_void and type is not None and types[type].void:
            shown = (self.table.own["name"].rpartition(".")[2]
                     if not self.in_body and parameter.takes == "Variable" and self.table.own.get("accessor") == "set"
                     else value.text)
            raise CheckError(value, "E0103", f"'{shown}' can't be {types[type].word}, which has no values")
        if type is not None and parameter.takes in ("Variable", "Field", "Function"):
            layout.check_size(self, value, type, constructor or parameter.takes == "Field" or (
                parameter.takes == "Variable" and not self.in_body and feature.kind in self.language.structural))
        if parameter.takes == "Function":
            if feature.annotation("variant") is not None and self.owner is not None:
                fn = self.types[self.owner].functions[value.text][0]
                core.values[index], self.current_fn = fn, fn
                return
            self.declared, core.values[index], self.current_fn = value, self.table.own, self.table.own
            self.result = None if constructor or type is None or types[type].void else type
            if constructor and value.text != types[type].word:
                raise CheckError(value, "E0101", f"the constructor of '{types[type].word}' is named "
                                                 f"'{types[type].word}'")
        elif parameter.takes == "TypeName" and not any(each.takes == "OfType" for each in feature.parameters):
            given = [self.table.type_names[name] for name, _ in self.table.own["generics"]]
            self.owner = core.types[parameter.of] = f"{self.table.module}.{value.text}" + (
                f"<{','.join(given)}>" if given else "")
            layout.check_packed(self, value)
            self.prepare_variants(core)
        elif parameter.takes == "Variable":
            made = core.values[index] = self.table.declare(value, type, not self.in_body)
            made.immutable, made.weak = parameter.has("immutable"), feature.weak
            if feature.kind == self.language.top:
                made.module = self.table.module
            elif not self.in_body and feature.kind not in self.language.structural:
                owner_fn = self.current_fn or self.table.own
                for i, p in enumerate(feature.parameters) if feature.default_value else ():
                    if p.has("defaultValue"):
                        core.values[i] = (owner_fn if p.takes == "Function"
                                          else Word(str(self.param_index), value.token, value.expansion))
                self.param_index += 1

    def prepare_variants(self, core: Core) -> None:
        """Sets up @underlying / @variant state and fills any spare-value parameter on a type declaration."""
        feature = core.feature
        under = next((p for p in feature.parameters if p.has("underlying")), None)
        if under is not None:
            self.underlying = core.resolve(under.of)[1]
            self.variant_next = 0
        elif any(p.kind in self.language.variant_kinds for p in feature.parameters):
            self.underlying = None
            self.variant_next = 1
        shape = self.types[self.owner].shape
        for i, p in enumerate(feature.parameters):
            if p.has("variant") and p.takes == "Number":
                spare = shape.get("spare")
                core.values[i] = Word(str(0 if spare is None else spare), core.word.token, core.word.expansion)

    def fit_variant(self, core: Core) -> None:
        """Binds a @variant node's owner type parameter and underlying integer type parameter."""
        for p in core.feature.parameters:
            if p.has("declares") and p.of in core.feature.generics and self.owner is not None:
                core.types[p.of] = self.owner
        if self.underlying is not None:
            for generic in core.feature.generics:
                if generic not in core.types:
                    core.types[generic] = self.underlying

    def fill_variant(self, core: Core) -> None:
        """Assigns the @variant Number value (integer value or 1-based tag) for one variant node."""
        feature = core.feature
        num_idx = next((i for i, p in enumerate(feature.parameters) if p.has("variant") and p.takes == "Number"), None)
        if num_idx is None:
            return
        if self.underlying is not None:
            lit = next(((p, core.values[i]) for i, p in enumerate(feature.parameters)
                        if p.takes == "Number" and not p.has("variant")), None)
            if lit is not None:
                val = int(lit[1].text)
                val = -val if lit[0].has("negative") else val
            else:
                val = self.variant_next
                backing = self.types[self.underlying]
                if not (backing.lowest <= val <= backing.highest):
                    word = next(core.values[i] for i, p in enumerate(feature.parameters) if p.has("declares"))
                    raise CheckError(word, "E0105", f"{val} doesn't fit in {backing.described}")
        else:
            val = self.variant_next
        self.variant_next = val + 1
        core.values[num_idx] = Word(str(val), core.word.token, core.word.expansion)

    def given_value(self, child: list, expansion, type_first: bool) -> tuple:
        """Checks a value child, falling back to a TypeName Word when an infix overload expects one."""
        is_read = (type_first and child[0] == NODE and len(child[4]) == 1 and child[4][0][0] == LEAF
                   and self.language.grammar.patterns[child[1]][0] is self.language.reads)
        if not is_read:
            return self.checked(child, expansion), None
        try:
            return self.checked(child, expansion), None
        except CheckError as error:
            if error.named:
                raise
            return Word(child[4][0][2], child[4][0][1], expansion), error

    def fit_bind_number(self, core: Core, index: int) -> None:
        """Fills an unwritten @binds Number parameter and binds its declared variable's type."""
        if self.binding is None:
            raise CheckError(core.word, "E0101", "nothing to bind here")
        bound_type, bound_index = self.binding
        core.values[index] = Word(str(bound_index), core.word.token, core.word.expansion)
        for other in core.feature.parameters:
            if other.has("declares") and other.of in core.feature.generics:
                self.bind(core, other.of, bound_type, core.word)

    def fit_case_tag(self, core: Core, index: int) -> None:
        """Fills an unwritten @variant Number tag on a branch clause from its matched variant."""
        feature = core.feature
        if feature.annotation("variant") is not None or "TypeName" in feature.declares:
            return
        for i, p in enumerate(feature.parameters):
            if not p.has("memberOf"):
                continue
            val = core.values[i]
            if p.takes == "Function" and isinstance(val, dict) and "tag" in val:
                core.values[index] = Word(str(val["tag"]), core.word.token, core.word.expansion)
                return
            if p.takes == "Field" and self.matched is not None:
                variants = (self.types[self.matched].shape or {}).get("variants") or {}
                if val.text in variants:
                    core.values[index] = Word(str(variants[val.text]), core.word.token, core.word.expansion)
                    return

    def commit_binds(self, core: Core, index: int, parameter: Parameter, value: tuple, start: int) -> int:
        """Checks a @binds code parameter, supplying each binding's type and 0-based position."""
        target = str(parameter.annotation("binds").values[0])
        if target in core.packs:
            bound_types = [core.resolve(name)[1] for name in core.packs[target]]
        elif target in core.feature.generics:
            bound_types = [core.resolve(target)[1]]
        else:
            fn = core.values[core.feature.by_name[target]]
            bound_types = [core.resolve(each)[1] for each in fn["parameters"]]
        child, expansion = value
        saved = self.binding
        try:
            if child[0] == MANY:
                items = child[1]
                if len(items) != len(bound_types):
                    raise CheckError(core.word, "E0103",
                                     f"expected {len(bound_types)} binding{'s' * (len(bound_types) != 1)}, "
                                     f"found {len(items)}")
                made = []
                for offset, (each, bound_type) in enumerate(zip(items, bound_types)):
                    self.binding = (bound_type, start + offset)
                    made.append(self.node(each, expansion))
                core.values[index] = made
            else:
                self.binding = (bound_types[0], start)
                core.values[index] = self.node(child, expansion)
        finally:
            self.binding = saved
        return len(bound_types)
