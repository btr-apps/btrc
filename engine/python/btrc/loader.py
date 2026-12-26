"""Reads a language's files into tables, and reports an error for anything it doesn't know.

Every file is btrd, the format spec/schema.btrd describes: annotations, then `keyword name;` for
a declaration or `Result name<T>(Kind parameter, ...)` for a feature. schema.btrd also declares every
annotation and every kind of parameter, so a language can use only what the compiler reads.

    load(directory)       a language: its kinds, types and features, and its target's templates
"""

import re
from pathlib import Path

from .features import ACCESS, TYPE, VALUE, collect_variant_categories, part_literals, resolve
from .lexer import ALONE
from .meta import (Meta, declare_alias, declare_extra, files_of, read_type_meta, register_categories,
                   type_components, validate_aliases)
from .reader import Bare, Declaration, Feature, LanguageError, a, once, only_one, qualifiers, read, split
from .type_text import Spelling, worked_out

COMPILED = "compiled"  # in a helper: the declaration it is used in, as another target compiles it: see embedded.py
HELPER = "helper"  # in a target's file: code of the target's own that its templates share, as {helper.name}
TYPE_NAME = re.compile(r"(?<![@:\w.$])[\w.$]+")  # one name in a type, skipping `@tag` effect prefixes


def renamed(type: str, names: dict) -> str:
    """A type with each name in it that `names` has something for replaced by that."""
    return TYPE_NAME.sub(lambda found: names.get(found.group(), found.group()), type)


class Type:
    reference_counted = False
    heap = False  # whether values are heap-allocated references (0-arg @referenceCounted)
    abstract = False  # whether it stands for every type a type parameter can be: see symbol_table.TypeParameter
    fields: dict = {}  # a type that a program declares has members: see symbol_table.UserType
    functions: dict = {}
    static_fields: dict = {}
    private_names: frozenset[str] = frozenset()
    generics: dict = {}
    variadic: str | None = None  # the trailing variadic type parameter, if any (`<T...>`)
    min_args = 0  # minimum type argument count required by a variadic type's spelling feature
    parameters: tuple = ()
    table = False  # a generic type has templates as a feature has, and is no feature of a virtual table
    instance_of: str | None = None
    arguments: dict = {}
    shape: dict | None = None  # what the build knows of a type that a program declares: see symbol_table.UserType
    counted: tuple[str, ...] = ()  # the type parameters it is reference counted with: see @referenceCounted
    valueless: str | None = None  # the type parameter that it has no values with: see @void
    allows_void: str | None = None  # the type parameter that may be void without making the type void: @void(allow=T)
    forbids: frozenset[str] = frozenset()  # effect families forbidden by an effect-qualified callable type
    base_type: str | None = None  # unqualified underlying type sharing the same target representation
    native = False  # whether only a package with @native can name it
    flattens = False  # whether one of itself is itself: see @flattens
    components = 0  # lane count for @components(N) generic vector types
    layout: tuple | None = None  # POD (size, align) or multipliers, and the most bytes and local bytes: @layout
    align = 0  # the least alignment of its values, where a program gives one: see @align
    derives: tuple = ()  # @derives (req_cats, grant_cat, min_fields, makes) on a generic type
    category: str | None = None  # the first category it is in, which a message names it by

    def __init__(self, name: str, categories: frozenset[str], lowest: int | float | None = None,
                 highest: int | float | None = None, mantissa: int | None = None):
        self.name, self.word, self.described, self.categories = name, name, name, categories
        self.lowest, self.highest = lowest, highest  # its range, if it is a number type
        self.mantissa = mantissa  # a floating-point type's precision in bits; a type without one has whole numbers only
        self.void = False  # whether it has no values

    def holds(self, other: Type) -> bool:
        """Whether every value of another number type is exactly a value of this one."""
        numbers = None not in (self.lowest, other.lowest) and not (self.abstract or other.abstract)
        if not numbers or not self.lowest <= other.lowest <= other.highest <= self.highest:
            return False
        if self.mantissa is None or other.mantissa is not None:
            return other.mantissa is None if self.mantissa is None else other.mantissa <= self.mantissa
        exact = 2 ** self.mantissa  # a floating-point type holds every whole number up to this one
        return -exact <= other.lowest and other.highest <= exact


class TargetFile:
    """What one target's file declares: the target itself, and the templates of each type, of each
    core feature, of each function that the target supplies and of each helper, by the keyword that
    declares them. One with @when is for the types of a category; the one without is for the rest."""

    def __init__(self) -> None:
        self.target: Declaration | None = None
        self.templates: dict[str, dict] = {"type": {}, "irreducible": {}, "native": {}, HELPER: {}}


class Language(Spelling):
    def __init__(self, meta: Meta):
        self.meta = meta
        self.name = ""
        self.top = ""  # the kind a file is a list of
        self.kinds: list[str] = []
        self.lowers: dict[str, str] = {}  # each @reducesTo kind -> the kind its shorthands lower to
        self.types: dict[str, Type] = {}
        self.generic: dict[str, Type] = {}  # the generic types, like `Optional<T>`, by name
        self.aliases: dict[str, str] = {}  # @alias type name -> target type string (e.g. f32x4 -> Vec4<f32>)
        self.alias_names: dict[str, str] = {}  # canonical target type string -> preferred alias for spelling
        self.alias_where: dict[str, str] = {}  # alias name -> source location for load-time validation
        self.prelude: dict[str, str] = {}  # each @prelude type name -> its qualified name in a prelude
        self.prelude_generic: dict[str, Type] = {}  # the generic @prelude types, by name
        self.prelude_is: dict[str, set[str]] = {}  # the categories of each @prelude type, by its qualified name
        self.spelled: dict[str, Feature] = {}
        self.surfaces, self.conventions_raw, self.surface_cache, self.conventions_cache = {}, [], None, None
        self.features: list[Feature] = []
        self.targets: dict[str, TargetFile] = {}  # by target
        self.symbols: tuple[str, ...] = ()
        self.lists: set[str] = set()  # the symbols that start a list of what follows their first part
        self.keywords: frozenset[str] = frozenset()  # the words in its patterns, which no name can be
        self.grammar = self.target = None  # parser, lowering, and code generator caches
        self.flattens: frozenset[str] = frozenset()  # the generic types that have @flattens
        self.pattern_prelude: list[tuple[str, ...]] = []  # for each pattern: the @prelude types it may need
        self.pattern_members: list[tuple[str, ...]] = []  # for each pattern: operator member names it may use
        self.pattern_named: set[int] = set()
        self.asks: dict[int, tuple] = {}  # for a pattern that a parse has met: see interface.asked
        self.field_asks: dict[int, tuple] = {}  # the same for fields.asked
        self.pattern_library: set[int] = set()  # patterns that can need a @prelude type where all values are numbers
        self.setters: dict[str, Feature] = {}  # @lvalue core feature name -> its @assignTarget feature
        self.operators: dict[str, Feature] = {}  # operator name (e.g. `operator +`) -> its @overload Feature
        self.operator_categories: dict[str, str] = {}  # operator name -> category added to types declaring it
        # operator name -> the category of types that have a method of an interface too, that interface, and the method
        self.keys: dict[str, tuple[str, str, str]] = {}
        self.pattern_operators, self.setter_operators, self.op_feats = {}, {}, frozenset()
        self.method_call: Feature | None = None  # the core feature that calls a method on an object
        self.named_argument: Feature | None = None  # the @namedArgument feature for `name = value` arguments
        self.default_argument: Feature | None = None  # @synthesized(defaultArgument) filling omitted defaults
        self.unreachable: Feature | None = None  # the @synthesized(unreachable) case appended to exhaustive switches
        self.handler: Feature | None = None  # the @handles feature for structured error handling
        self.error_effect = ""  # the effect name handled by `handler`
        self.by_name: dict[str, Feature] = {}  # every feature by name
        self.structural: frozenset[str] = frozenset()  # declaration/member kinds expanded at parse time
        self.variant_kinds: frozenset[str] = frozenset()  # code kinds whose features declare @variant items
        self.effect_kinds: frozenset[str] = frozenset()  # code kinds whose features declare @effect or @forbids
        self.restrictions: frozenset[str] = frozenset()  # what a type like `const T` refuses: see @forbids
        self.produced_kinds: frozenset[str] = frozenset()  # those of them whose features only declare @effect
        self.void_type = ""  # the name of the language's @void type, if any
        self.cell: Feature | None = None  # @synthesized(cell) mutable capture cell feature
        self.mutating_feat: Feature | None = None  # @mutating member wrapper feature, if any
        self.block_lambda: Feature | None = None  # @callable(statements) feature that expression lambdas lower to
        self.expr_stmt: Feature | None = None  # core statement evaluating one expression (for void arrow lambdas)
        self.return_stmt: Feature | None = None  # core statement returning one @result value (for arrow lambdas)
        self.block_feat: Feature | None = None  # core @scope block feature wrapping lambda statements
        self.closure_category = ""  # category of the callable type accepting effect qualifiers
        self.type_kinds: frozenset[str] = frozenset()  # helper code kinds used only inside Type features
        self.forbid_labels: list[tuple[frozenset[str], str]] = []  # (forbids, label) sorted largest-first for spelling
        self.advice: list[tuple[frozenset[str], str]] = []  # (forbids, what code that needs one of these can do)
        self.spellings: dict[tuple[str, bool], str] = {}  # what `spell` gave, with the `rules` of now
        self.rules: list[tuple[frozenset[str], str]] = []  # the same for those of the program, while a check names them
        self.weak_declare: Feature | None = None  # @weak feature declaring a weak variable
        self.weak_effects: tuple[str, ...] = ()  # @effect tags produced by creating or storing a @weak reference
        self.box_effects: frozenset[str] = frozenset()  # @effect tags on `@synthesized(cell)` value parameter
        self.waits: frozenset[str] = frozenset()  # @effect tags of the features with @waits
        self.ends_later: tuple[frozenset[str], ...] = ()  # what each effect with @endsLater forbids
        self.texts: frozenset[str] = frozenset()  # the types of string literals, whose objects never change
        self.heap_categories: frozenset[str] = frozenset()  # categories whose every type is a heap object

    def typed(self, type: str | None, generics: dict) -> bool:
        """Whether a feature's signature names a type here: a type, a @prelude type, one of the
        feature's type parameters, or a generic type with those as its type arguments."""
        head, arguments = split(type or "")
        if not arguments:
            return head in self.types or head in self.aliases or head in generics or (
                head in self.prelude and head not in self.prelude_generic)
        generic = self.generic.get(head) or self.prelude_generic.get(head)
        arity = (generic is not None and (len(arguments) >= len(generic.generics) - 1 if generic.variadic is not None
                                          else len(arguments) == len(generic.generics)))
        return arity and all(self.typed(each, generics) for each in arguments)

    def qualify(self, type: str | None) -> str | None:
        """Replaces each @prelude type name in a type string with its full name."""
        if type is None or not self.prelude:
            return type
        return renamed(type, self.prelude)

    def flat(self, type: str) -> str:
        """A type with each @flattens type of itself replaced by the inner one: a `T??` is a `T?`."""
        if "<" not in (type := worked_out(type)) or not any(f in type for f in self.flattens):
            return type
        head, arguments = split(type)
        arguments = [self.flat(each) for each in arguments]
        nested = head in self.flattens and split(arguments[0])[0] == head
        return arguments[0] if nested else f"{head}<{','.join(arguments)}>"

    def present(self, type: str | None) -> str:
        """The type of an optional's value where there is one, or the type itself."""
        head, arguments = split(type or "")
        return arguments[0] if head in self.flattens else type or ""

    def converts(self, feature: Feature) -> bool:
        """Whether a feature's value is the one of its first parameter, as another type."""
        return feature.cast or feature in self.narrowed or feature in self.implicit

    def declare(self, declaration: Declaration, target: str | None) -> None:
        keyword, name, where = declaration.keyword, declaration.name, declaration.where
        if target is not None and keyword in self.targets[target].templates:  # these carry the target's templates
            self.meta.check(declaration.annotations, "template")
            others = self.targets[target].templates[keyword].setdefault(name, [])
            if (not (declaration.all("when") or declaration.all("mutating"))
                    and not all(e.all("when") or e.all("mutating") for e in others)):
                raise LanguageError(f"{where}: {target} already has a template for '{name}'")
            others.append(declaration)
            return
        self.meta.check(declaration.annotations, keyword)
        if keyword == "target":
            self.targets[name].target = declaration
        elif keyword == "language" and not self.name:
            self.name, self.top = name, str(declaration.all("root")[0].values[0]) if declaration.all("root") else ""
            self.lists = {each.text() for each in declaration.all("list")}
            if any(len(each) < 2 or not each.endswith("(") or each[0].isalnum() for each in self.lists):
                raise LanguageError(f"{where}: @list takes a symbol and then `(`, as in `@list(\"@(\")`")
        elif keyword == "node" and name not in self.kinds and name != VALUE:
            self.kinds.append(name)
            if declaration.all("reducesTo"):
                self.lowers[name] = str(declaration.all("reducesTo")[0].values[0])
        elif keyword == "type" and name not in (*self.types, *self.generic, *self.prelude, *self.aliases):
            self.declare_type(declaration)
        elif keyword in ("language", "node", "type"):
            raise LanguageError(f"{where}: '{name}' is already declared")
        elif not declare_extra(self, declaration):
            raise LanguageError(f"{where}: a language's files don't declare a `{keyword}`")

    def declare_type(self, declaration: Declaration) -> None:
        name, where, prelude = declaration.name, declaration.where, declaration.all("prelude")
        if prelude:
            value = prelude[0].values[0] if len(prelude) == 1 and len(prelude[0].values) == 1 else None
            if not isinstance(value, Bare) or "." not in value:
                raise LanguageError(f"{where}: @prelude on a type names its full type, as Module.Type")
            if any(each.name not in ("prelude", "is") for each in declaration.annotations):
                raise LanguageError(f"{where}: a @prelude type takes no other annotation than @is")
            self.prelude[name] = str(value)
            self.prelude_is[str(value)] = {str(each) for given in declaration.all("is") for each in given.values}
            if declaration.generics:
                made = Type(name, frozenset())
                made.generics, made.variadic = declaration.generics, declaration.variadic
                self.prelude_generic[name] = made
            return
        if declare_alias(self, declaration):
            return
        categories = [str(value) for each in declaration.all("is") for value in each.values]
        limits = [value for each in declaration.all("range") for value in each.values] or [None, None]
        mantissa = [value for each in declaration.all("precision") for value in each.values]
        if any(type(limit) not in (int, float, type(None)) for limit in limits) or any(
                type(bits) is not int for bits in mantissa):
            raise LanguageError(f"{where}: @range takes two numbers, and @precision a whole number")
        made = Type(name, frozenset(categories), *limits, *mantissa)
        made.category = categories[0] if categories else None
        made.generics, made.variadic = declaration.generics, declaration.variadic
        made.flattens, made.native = bool(declaration.all("flattens")), bool(declaration.all("native"))
        made.components = type_components(declaration)
        counted, void = (declaration.all(each) for each in ("referenceCounted", "void"))
        made.counted = tuple(str(v) for each in counted for v in each.values)
        made.heap = bool(counted) and not made.counted
        made.reference_counted = made.heap
        allow = void[0].named.get("allow") if void else None
        made.valueless = str(void[0].values[0]) if void and void[0].values else None
        made.allows_void = str(allow) if isinstance(allow, Bare) else None
        made.void = bool(void) and made.valueless is None and allow is None
        if counted and (not made.generics or any(not isinstance(v, Bare) or str(v) not in made.generics
                                                 for each in counted for v in each.values)):
            raise LanguageError(f"{where}: @referenceCounted on a type names one of its type parameters")
        if void and (allow is not None and (made.valueless is not None or not isinstance(allow, Bare)
                                            or made.allows_void not in made.generics)
                     or allow is None and (made.valueless in made.generics) != (
                         bool(made.generics) or made.valueless is not None)):
            raise LanguageError(f"{where}: @{void[0].name} on a type names one of its type parameters")
        if made.flattens and (len(made.generics) != 1 or made.variadic is not None):
            raise LanguageError(f"{where}: @flattens goes on a generic type with one type parameter")
        read_type_meta(declaration, made, where)
        (self.generic if made.generics else self.types)[name] = made


def load(directory: Path, meta: Meta | None = None, parsed: list[tuple[str, list]] | None = None) -> Language:
    """A language folder's files, read and checked: every btrd file under it."""
    language, names, target_dirs = Language(meta or Meta()), set(), {}
    files = [(rel := str(path.relative_to(directory)), read(path, rel)) for path in files_of(directory)
             ] if parsed is None else parsed
    files = sorted(files, key=lambda item: (len(Path(item[0]).parts), item[0]))
    for rel, declarations in files:
        targets = [each.name for each in declarations if isinstance(each, Declaration) and each.keyword == "target"]
        if len(targets) > 1 or (targets and language.targets.setdefault(targets[0], TargetFile()).target is not None):
            raise LanguageError(f"{Path(rel).name}: a target is declared once, in a file of its own")
        parent = Path(rel).parent
        owner = target_dirs.setdefault(parent / targets[0], targets[0]) if targets else target_dirs.get(parent)
        for declaration in declarations:
            if isinstance(declaration, Declaration):
                language.declare(declaration, owner)
            elif owner is not None:
                raise LanguageError(f"{declaration.where}: a target's file declares no features")
            elif declaration.name in names:
                raise LanguageError(f"{declaration.where}: '{declaration.name}' is already declared")
            else:
                language.meta.check(declaration.annotations, "feature")
                language.features.append(declaration)
                names.add(declaration.name)
    if not language.name or language.top not in language.kinds:
        raise LanguageError(f"{directory.name}: a language declares `@root(Node) language name;` and that node")
    for kind, target_kind in language.lowers.items():
        if (target_kind != VALUE and target_kind not in language.kinds) or target_kind == kind or (
                target_kind in language.lowers):
            raise LanguageError(f"{language.name}: @reducesTo on '{kind}' names another node")
    language.categories = {category for type in [*language.types.values(), *language.generic.values()]
                           for category in type.categories}
    validate_aliases(language, split)
    language.flattens = frozenset(name for name, type in language.generic.items() if type.flattens)
    for feature in language.features:
        feature.categories = [str(v) for a in feature.annotations if a.name == "is" for v in a.values]
    # What a type can be that not every value of its bits belongs to, as an enum, and what it is if zero belongs to it.
    language.limited = next(((feature.categories, str(said.named["zeroCategory"]))
                             for feature in language.features for parameter in feature.parameters
                             if (said := parameter.annotation("variant")) and "zeroCategory" in said.named), ([], ""))
    declared = [(feature, category) for feature in language.features for parameter in feature.parameters
                if parameter.kind == "TypeName" and parameter.has("declares") for category in (
                    feature.generics.get(parameter.of), *feature.categories)]
    op_cats = {str(f.annotation("overload").named[name]) for f in language.features if f.annotation("overload")
               for name in ("category", "key") if name in f.annotation("overload").named}
    register_categories(language, declared, op_cats, collect_variant_categories(language.features))
    symbols, keywords = set(ALONE) | {"."}, set()
    for feature in language.features:
        resolve(language, feature, split, a)
        if feature.kind == "Function":
            name = feature.annotation("irreducible").text()
            language.operators[name] = feature
            if feature.overload_category:
                language.operator_categories[name] = feature.overload_category
                if key := feature.annotation("overload").named.get("key"):
                    method = str(feature.annotation("overload").named["hash"])
                    language.keys[name] = str(key), language.prelude[method.partition(".")[0]], method
        literals = part_literals(feature.parts)
        keywords.update(literal for literal in literals if literal.isidentifier() and literal not in feature.contextual)
        symbols.update(literal for literal in literals if not literal.isidentifier())
    symbols |= language.lists
    language.symbols, language.keywords = tuple(sorted(symbols)), frozenset(keywords)
    language.variant_kinds = frozenset(f.kind for f in language.features if f.annotation("variant") is not None)
    named = {f.kind for f in language.features  # those that have a feature with an annotation of the program
             if any(p.takes == "Annotation" and not p.has("declares") for p in f.parameters)}
    language.effect_kinds = frozenset({f.kind for f in language.features} - {VALUE, TYPE, language.top} - {
        f.kind for f in language.features if not (f.effects or f.forbids or f.kind in named)})
    language.restrictions = frozenset(each for f in language.features if f.kind == TYPE for each in f.forbids)
    language.produced_kinds = language.effect_kinds - {f.kind for f in language.features if f.forbids}
    language.void_type = next((name for name, t in language.types.items() if t.void), "")
    by_name = language.by_name = {feature.name: feature for feature in language.features}
    language.field_accessors = {next(iter(found.words())): feature.name for feature in language.features
                                if (found := feature.annotation("fieldAccessor")) is not None}
    for feature in language.features:
        for name in (feature.otherwise, feature.part, feature.part_call, *(each[3] for each in feature.derives)):
            if name and (name not in by_name or by_name[name].body is None):
                raise LanguageError(f"{feature.where}: '{feature.name}': '{name}' is no @reducible feature")
        if feature.setter_for is None:
            continue
        target = by_name.get(feature.setter_for)
        if target is None or target.body is not None or target.error or target.annotation("lvalue") is None:
            raise LanguageError(f"{feature.where}: '{feature.name}': @assignTarget names an @lvalue @irreducible")
        if target.name in language.setters:
            raise LanguageError(f"{feature.where}: '{feature.name}': '{target.name}' already has an @assignTarget")
        language.setters[target.name] = feature
    method_calls = [feature for feature in language.features if feature.body is None and not feature.error
                    and [p.takes for p in feature.parameters] == ["value", "Function", "TypeArguments", "Arguments"]
                    and feature.parameters[1].has("memberOf") and not feature.parameters[1].has("super")]
    language.method_call = method_calls[0] if method_calls else None
    language.tables = once([feature for feature in language.features if feature.table],
                           lambda feature: feature.parameters[0].takes,
                           "a language has one @synthesized(virtualTable) feature of each form")
    once([feature for feature in language.features if feature.annotation("default")], lambda feature: feature.kind,
         "a node has one @default feature")
    typed = {parameter.kind for feature in language.features if "TypeName" in feature.declares
             for parameter in feature.parameters}
    language.structural = frozenset({language.top} | {p.kind for f in language.features if "TypeName" in f.declares
                                                      for p in f.parameters if p.takes == "code"})
    for feature, name in ((feature, name) for feature in language.features for name in ("extends", "implements")):
        if "TypeName" not in feature.declares and feature.kind not in typed and any(
                each.has(name) for each in feature.parameters):
            raise LanguageError(f"{feature.where}: '{feature.name}': @{name} goes on a feature that declares a type, "
                                f"or on one of a node that such a feature takes")
    implicit = [feature for feature in language.features if feature.annotation("coercion") is not None]
    language.narrowed = [feature for feature in implicit if "narrowed" in feature.annotation("coercion").words()]
    language.implicit = [feature for feature in implicit if feature not in language.narrowed]
    temporary = [feature for feature in language.features if feature.generated == "temporary"]
    reads = [feature for feature in language.features if feature.annotation("lvalue") is not None
             and [parameter.takes for parameter in feature.parameters] == ["Variable"]]
    if len(temporary) > 1 or (temporary and not reads):
        raise LanguageError(f"{temporary[-1].where}: '{temporary[-1].name}': a language has one "
                            f"@synthesized(temporary) feature, and an @lvalue feature that reads a variable")
    language.temporary = temporary[0] if temporary else None
    language.reads = reads[0] if reads else None
    language.member = next((each for each in language.features if each.annotation("lvalue") is not None
                            and [parameter.takes for parameter in each.parameters] == ["value", "Field"]), None)
    language.sequence = only_one([f for f in language.features if f.generated == "sequence"], "@synthesized(sequence)")
    language.named_argument = only_one([f for f in language.features if f.named_argument], "@namedArgument")
    def_args = [f for f in language.features if f.default_argument]
    language.default_argument = only_one(def_args, "@synthesized(defaultArgument)")
    language.unreachable = only_one([f for f in language.features if f.generated == "unreachable"],
                                    "@synthesized(unreachable)")
    language.handler = only_one([f for f in language.features if f.handles is not None], "@handles")
    language.error_effect = language.handler.handles[0] if language.handler is not None else ""
    language.cell = only_one([f for f in language.features if f.generated == "cell"], "@synthesized(cell)")
    language.mutating_feat = next((f for f in language.features if f.mutating_wrap), None)
    language.block_lambda = only_one([f for f in language.features if f.callable == "statements"],
                                     "@callable(statements)")
    language.weak_declare = only_one([f for f in language.features if f.weak and "Variable" in f.declares],
                                     "@weak variable declaration")
    language.weak_effects = tuple(dict.fromkeys(e for f in language.features if f.weak for e in f.effects))
    language.box_effects = frozenset(str(v) for p in (language.cell.parameters if language.cell else ())
                                     if (ea := p.annotation("effect")) is not None for v in ea.values)
    language.tasks = frozenset(split(f.result)[0] for f in language.features if any(
        language.box_effects and language.box_effects <= qualifiers(p.kind)[0] for p in f.parameters))
    language.ends_later = tuple(frozenset(f.forbids) for f in language.features if f.annotation("endsLater"))
    language.waits = frozenset(f"{e}:{f.label}" for f in language.features if f.annotation("waits") for e in f.effects)
    language.texts = frozenset(f.result for f in language.features if any(p.takes == "String" for p in f.parameters))
    language.forbid_labels = sorted(
        [(frozenset(f.forbids), f.label) for f in language.features
         if f.forbids and f.kind in (*language.effect_kinds, TYPE)],
        key=lambda item: (-len(item[0]), item[1]))
    language.advice = [(frozenset(f.forbids), said.texts()[0]) for f in language.features
                       if f.forbids and (said := f.annotation("compileError"))]
    in_type = {p.kind for f in language.features if f.kind == TYPE for p in f.parameters if p.takes == "code"}
    in_other = {p.kind for f in language.features if f.kind != TYPE for p in f.parameters if p.takes == "code"}
    language.type_kinds = frozenset(in_type - in_other)
    results = [f for f in language.features if f.body is None
               and any(p.has("result") and p.takes == "value" for p in f.parameters)]
    language.statement_kind = results[0].kind if results else None
    language.return_stmt = results[0] if results else None
    language.expr_stmt = next((f for f in language.features if f.body is None and f.kind == language.statement_kind
                               and [p.takes for p in f.parameters] == ["value"] and f.parameters[0].kind in f.generics
                               and not f.exits), None)
    if language.block_lambda is not None:
        if language.cell is None:
            raise LanguageError(f"{language.block_lambda.where}: '{language.block_lambda.name}': "
                                f"@callable(statements) requires a @synthesized(cell) feature")
        bk = next(p.kind for p in language.block_lambda.parameters if p.has("body"))
        language.block_feat = next((f for f in language.features if f.body is None and f.kind == bk
                                    and len(f.parameters) == 1 and (f.scoped or f.parameters[0].has("scope"))), None)
        ct = language.generic.get(split(language.block_lambda.result)[0])
        language.closure_category = ct.category or "" if ct is not None else ""
    for expr_lam in (f for f in language.features if f.callable == "expression"):
        if None in (language.block_lambda, language.block_feat, language.return_stmt, language.expr_stmt):
            raise LanguageError(f"{expr_lam.where}: '{expr_lam.name}': @callable(expression) requires "
                                f"@callable(statements), a @scope block feature, and result/expression statements")
    made = [language.generic.get(split(feature.result)[0]) for feature in language.implicit]
    language.left_out = [(str(only.values[0]), {*feature.effects}) for feature in language.features
                         for each in feature.parameters if (only := each.annotation("without"))]
    language.wraps = {generic.category for generic in made if generic is not None}
    return language
