"""Member, argument, name, assignable, operator and setter resolution inside the type checker.

Resolves fields, methods, properties, operators, named/default arguments, assignable targets,
declaration bindings, and @assignTarget redirections on an object's type.
"""

from . import layout, read_only
from .derived import lacks
from .inference import Core, Inference, wrap_implicit
from .loader import TYPE, VALUE, a, split
from .parser import LEAF, MANY, NODE
from .reader import LENGTH, Feature, Parameter, qualify_type
from .symbol_table import CheckError, UserType, Word, named, resolved
from .type_text import plural


class Members(Inference):
    """The part of the type checker that resolves member accesses, names, arguments, operators and setters."""

    def name(self, core: Core, parameter: Parameter, value: Word, deferred: list) -> None:
        """Checks a type, the name of a type, a field, a category or a number that the program wrote
        for a parameter. Where the parameter has several, each is checked the same way."""
        if parameter.takes == TYPE:
            if parameter.subtype is not None and value.text != parameter.subtype and not self.types.subtype(
                    value.text, parameter.subtype):
                raise self.mismatch(value, parameter.subtype, value.text)
            kept = core.feature.annotation("immutable") or any(
                each.of == parameter.of and each.has("immutable") for each in core.feature.parameters)
            self.bind(core, parameter.of, read_only.read_only(self.types, value.text) if kept else value.text, value)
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
            self.bind(core, parameter.of, self.length_of(value).text, value)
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
            takes = plural(len(expected), "argument")
            raise CheckError(word, "E0103", f"'{function['name']}' takes {takes}, not {len(vals)}")
        for exp, arg in zip(expected, vals):
            known, exp_t = core.resolve(exp)
            if known and exp_t != arg.type and self.conversion(arg.type, exp_t, arg.word) is None:
                raise self.mismatch(arg.word, exp_t, arg.type)

    def owner_of(self, core: Core, parameter: Parameter, word: Word) -> tuple:
        """The type that @memberOf names, which is the type of another parameter or a type parameter: that type, its
        name, the other values of the annotation, that parameter, and its type parameter."""
        named, *known = map(str, parameter.annotation("memberOf").values)
        other = next((each for each in core.feature.parameters if each.name == named), None)
        generic = named if other is None else other.kind if other.takes == "value" else other.of
        bound = core.resolve(generic)[1] if known else core.types.get(generic)
        if bound is None:
            raise CheckError(word, "E0104", "can't infer the type that this is a member of")
        # A generic class by its name has the functions that every instance of it has.
        return self.types.get(bound) or self.types.generic.get(split(bound)[0]), bound, known, other, generic

    def member(self, core: Core, parameter: Parameter, word: Word):
        """Member lookup: what a name refers to in the type that @memberOf names: a field's type, a property accessor,
        or a function. An object is read as the type that declares the member, and no overload fits worse for that."""
        type, bound, known, other, generic = self.owner_of(core, parameter, word)
        field, accessor = parameter.takes == "Field", core.feature.accessor
        if word.text in known and not any(word.text in (*each.static_fields, *each.functions)
                                          for each in self.types.chain(bound)):  # one of its own comes first
            return core.resolve(parameter.of)[1]
        if type is None or known:
            raise CheckError(word, "E0102", self.types.instance(bound)) if type is None else CheckError(
                word, "E0101", f"'{type.word}' has no member '{word.text}'")
        if field and core.feature.components:
            return self.table.component(core, type, word)
        declaring, member = self.table.member(type, word, field, parameter.has("super"), accessor=accessor)
        conversion = (self.conversion(type.name, declaring.name, word)
                      if (field or accessor) and declaring is not type else None)
        if conversion and other is not None:
            index = core.feature.parameters.index(other)
            if other.takes == "value":
                core.values[index] = wrap_implicit(core.values[index], conversion)
            core.types[generic] = declaring.name
        if not field:  # a function of a generic class has the class's type parameters
            for g, cat in member.get("constraints", ()):
                if g in declaring.arguments and cat not in self.types[declaring.arguments[g]].categories:
                    got = self.language.spell(declaring.arguments[g])
                    err = CheckError(word, "E0103", f"'{word.text}' requires {a(cat)}, not {got}"
                                     + lacks(self.types, declaring.arguments[g], cat))
                    err.called = True
                    raise err
            core.types.update(declaring.arguments)
        if field:
            if word.text in declaring.static_fields:
                self.has_statics = True
                layout.check_static(declaring, word, word.text)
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
        if len(given) < 2:  # a feature that changes a place without a value to set, such as @wipe(place)
            raise CheckError(given[0].word, "E0108", f"'{first.label}' needs a variable or a field, not a call")
        left, recv, setter = given[0], given[0].values[0], self.language.setters[given[0].feature.name]
        while isinstance(recv, Core) and recv.feature.cast:
            recv = recv.values[0]
        recv_type = self.types[recv.type]
        if setter.name not in self.language.setter_operators:
            made = Core(setter, [left.values[0], *left.values[1:], given[1]], word)
            if setter.accessor:
                prop_name = left.values[1]["name"].rpartition(".")[2]
                declaring, fn = self.table.member(recv_type, Word(prop_name, word.token, word.expansion),
                                                  False, False, accessor=setter.accessor)
                field = next((each for each in recv_type.fields if each.startswith(f"{recv_type.word}.{prop_name}.")
                              ), None) if self.table.own.get("constructor") and recv.values == [self.object] else None
                if field is None:
                    made = self.finish_operator(setter, [recv, fn, given[1]], declaring, fn, [given[1]], word, commit)
                    made.named = left.named
                    return made
                # The object isn't one of the class until this has set the last field, so no table has the setter yet.
                made = Core(self.language.member, [recv, Word(field, left.named.token, left.named.expansion)], word)
                made = Core(first, [self.fitted(made, None), given[1]], word)
            if isinstance(made := self.fitted(made, None), CheckError):
                raise made
            return self.commit(made) if commit else made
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
        if values[0].type != declaring.name and (
                conv := self.conversion(values[0].type, declaring.name, values[0].word)) is not None:
            core.converted += ((values[0], conv),)
        for each in [*fn["parameters"], fn["result"]]:
            self.known(core, each, word)
        self.bind(core, feature.result, fn["result"], word)
        for wanted, each in zip(fn["parameters"], args):
            self.expect(core, wanted, each, deferred)
        if feature.setter_for is not None:
            layout.check_mutating_call(self, core, fn, word)
        self.fits(core, deferred)
        return self.commit(core) if commit else core

    def fits(self, core: Core, deferred: list) -> None:
        """Gives an overload whose parameters fit the type of its result, or what is known of that type while a type
        parameter in it has none, and checks the expressions that have no type yet."""
        known, result = core.resolve(core.feature.result)
        category = None if known else self.category(core, result)
        if core.closure is not None:
            result = qualify_type(core.closure["forbids"], result)
        if not known:
            core.pending, core.category = result, category
        elif core.feature.kind == VALUE:
            if result not in self.types:
                raise CheckError(core.word, "E0102", self.types.instance(result))
            core.type = result
        self.compatible(core, deferred)
        core.deferred = deferred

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
                    type = read_only.read_only(self.types, type)  # what a method says that it does, its code does
                self.object = self.table.declare(Word(parameter.name, core.word.token, exp), type, True)
                if not self.types[self.object.type].heap:
                    if feature.annotation("constructor") is not None or self.table.own.get("mutating"):
                        self.object.by_ref = True
                    else:
                        self.object.immutable = True
            elif self.object is None and self.owner is None:
                raise CheckError(core.word, "E0101", f"'{feature.label}' is for a function that is called on an object")
            core.values[index] = self.object

    def open_to_all(self, value: Word, type: str) -> None:
        """Checks that what every package can use has a type that every package can use. What a type extends or
        implements may be hidden: each member that it inherits says itself who can use it."""
        owner, access = self.owner or self.table.owner, self.table.own["access"]
        if owner is not None and access == "public":
            shape = self.types[owner].shape
            access = shape["access"]
            if self.owner is not None and access == "public":  # the declaration of the type, with its fields
                access = {**shape.get("static_fields", {}), **shape["fields"]}.get(value.text, ("", access))[1]
        for each in sorted(named([type])) if access == "public" else ():
            found = self.types.generic.get(each) or self.types.get(each)
            if isinstance(found, UserType) and found.shape["access"] != "public":
                raise CheckError(value, "E0131", f"every package can use '{value.text}', but only this one can use its "
                                                 f"type '{found.word}'")

    def declare_item(self, core: Core, index: int, parameter: Parameter, value: Word, constructor: bool) -> None:
        """Declares a function, type, field, or variable (and default parameter metadata) in commit()."""
        feature, types, type = core.feature, self.types, core.resolve(parameter.of)[1]
        if type is not None and parameter.takes in ("Variable", "Field", "Function") and not (
                self.in_body or self.table.own["memberwise"] or self.table.own["types"]):
            self.open_to_all(value, type)
        check_void = (parameter.takes == "Variable" or (parameter.takes == "Field" and "." not in value.text)
                      or (parameter.takes == "Function" and self.table.own.get("accessor") == "get"))
        if check_void and type is not None and types[type].void:
            shown = (self.table.own["name"].rpartition(".")[2]
                     if not self.in_body and parameter.takes == "Variable" and self.table.own.get("accessor") == "set"
                     else value.text)
            raise CheckError(value, "E0103", f"'{shown}' can't be {types[type].word}, which has no values")
        if type is not None and parameter.takes in ("Variable", "Field", "Function"):
            # read_in_place checks the stack limit on a local constant only when it needs a copy.
            stored = parameter.takes == "Variable" and (
                parameter.has("immutable") if self.in_body else feature.kind in self.language.structural
                or layout.derived_operator(self.table.own))
            layout.check_size(self, value, type, constructor or parameter.takes == "Field" or stored)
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
            if made.immutable and self.in_body:
                made.const_value = next((self.exact(each) for each in core.values if isinstance(each, Core)), None)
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
        """Notes a type's @underlying type for its variants, and gives its @variant number the type's spare value."""
        self.underlying = next((core.resolve(p.of)[1] for p in core.feature.parameters if p.has("underlying")), None)
        for i, p in enumerate(core.feature.parameters):
            if p.has("variant") and p.takes == "Number":
                spare = self.types[self.owner].shape.get("spare")
                core.values[i] = Word(str(0 if spare is None else spare), core.word.token, core.word.expansion)

    def fit_variant(self, core: Core) -> None:
        """Binds a @variant node's owner type parameter and underlying integer type parameter."""
        if self.underlying is not None:
            core.types = dict.fromkeys(core.feature.generics, self.underlying)
        for p in core.feature.parameters:
            if p.has("declares") and p.of in core.feature.generics and self.owner is not None:
                core.types[p.of] = self.owner

    def fill_variant(self, core: Core) -> None:
        """Gives a @variant node its number, a value or a 1-based tag, which its type's interface has."""
        parameters = core.feature.parameters
        num_idx = next((i for i, p in enumerate(parameters) if p.has("variant") and p.takes == "Number"), None)
        if num_idx is None:
            return
        name = next(core.values[i] for i, p in enumerate(parameters) if p.has("declares"))
        # Where a second type has this type's name, these can be the other's: a variant then gets a number of its own.
        numbers = self.types[self.owner].shape.get("variants") or {}
        val = numbers.get(name.text, name.token)
        backing = self.types[self.underlying] if self.underlying is not None else None
        written = any(p.takes == "Number" and not p.has("variant") for p in parameters)
        if backing and name.text in numbers and not written and not backing.lowest <= val <= backing.highest:
            raise CheckError(name, "E0105", f"{val} doesn't fit in {backing.described}")
        core.values[num_idx] = Word(str(val), core.word.token, core.word.expansion)

    def given_value(self, child: list, expansion, type_first: bool) -> tuple:
        """Checks a value child, falling back to a TypeName Word when an infix overload expects one."""
        try:
            return self.checked(child, expansion), None
        except CheckError as error:
            if error.named or not (type_first and child[0] == NODE and len(child[4]) == 1 and child[4][0][0] == LEAF
                                   and self.language.grammar.patterns[child[1]][0] is self.language.reads):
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
            if p.takes == "Field" and isinstance(val, Word) and self.matched is not None:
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
        child, expansion = resolved(*value)
        saved = self.binding
        try:
            if child[0] == MANY:
                items = child[1]
                if len(items) != len(bound_types):
                    raise CheckError(core.word, "E0103", f"expected {plural(len(bound_types), 'binding')}, "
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
