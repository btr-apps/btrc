"""Reads one btrd file into its declarations and features.

btrd is the format spec/schema.btrd describes: annotations, then `keyword name;` for a
declaration, or `Result name<T>(Kind parameter, ...)` for a feature, which ends in `;` or in a
body in braces. The reader knows the format and not what any name in it means: loader.py checks
that, and builds a language's tables from what the reader gives it.
"""

import re
from pathlib import Path

from .lexer import END, NAME, NUMBER, SYMBOL, STRING, LexError, lex, location, number, unescape

SYMBOLS = tuple("!#$%&()*+,-./:;<=>?@[]^`{|}~")  # btrd's own symbols: each punctuation character is one
COMMENTS = re.compile(rb'("(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\')|//[^\n]*')


class LanguageError(RuntimeError):
    code = "E0003"


class Bare(str):
    """An identifier among an annotation's values, as opposed to a string in quotes."""


class Annotation:
    def __init__(self, name: str, where: str):
        self.name, self.where = name, where
        self.values: list = []  # its strings, numbers and identifiers, in order
        self.named: dict = {}  # its values of the form `name = value`

    def texts(self) -> list[str]:
        return [value for value in self.values if type(value) is str]

    def words(self) -> set[str]:
        return {value for value in self.values if isinstance(value, Bare)}

    def text(self) -> str:
        if not self.values or type(self.values[0]) is not str:
            raise LanguageError(f"{self.where}: the first value of @{self.name} is a string in quotes")
        return self.values[0]

    def follow(self, later: "Annotation") -> None:
        """Puts the texts of the template after this one where this one's say `{next}`."""
        self.values = [str.replace(self.text(), "{next}", later.text()), *self.values[1:]]
        self.named = {name: text.replace("{next}", later.named.get(name, "")) if type(text) is str else text
                      for name, text in self.named.items()}

    def number(self, name: str) -> int | None:
        value = self.named.get(name)
        if value is not None and type(value) is not int:
            raise LanguageError(f"{self.where}: `{name}` of @{self.name} is a number")
        return value


class Parameter:
    def __init__(self, name: str, kind: str, of: str | None, annotations: list[Annotation]):
        self.name, self.kind, self.annotations = name, kind, annotations
        self.of = of  # the T in `Kind<T>`
        self.takes = ""  # what a program writes for it: `code`, a `value`, or one name or number of its kind
        self.guard: bool | None = None  # with @whenTrue, True: it runs only where the feature's condition is true
        self.subtype: str | None = None  # with @subtype(T): qualified base type that a Type parameter must satisfy
        first = {annotation.name: annotation for annotation in reversed(annotations)}
        # `has(name)` is whether it has an annotation of that name, and `annotation(name)` is the first one or None.
        self.has, self.annotation = first.__contains__, first.get


class Feature:
    def __init__(self, name: str, result: str, of: str | None, generics: dict[str, str | None],
                 parameters: list[Parameter], annotations: list[Annotation], body: str | None, where: str,
                 variadic: str | None = None):
        self.name, self.result, self.parameters, self.annotations = name, result, parameters, annotations
        self.by_name = {parameter.name: index for index, parameter in enumerate(parameters)}
        self.of = of  # the T in a result `Type<T>`: the type that the feature writes
        self.generics = generics  # each type parameter, and the category its type must be in
        self.variadic = variadic  # the trailing variadic type parameter, if any (`<A, R...>`)
        self.body, self.where = body, where
        self.kind = ""  # the kind of code it is, which the loader sets
        self.parts: list[tuple] = []
        self.groups: list[tuple] = []  # the parts that a program can leave out: each as (its first part, the one after)
        self.repeats: set[int] = set()  # its parameters that a program writes any number of
        self.order: list[int] = []  # its parameters, in the order the pattern has them
        self.precedence: int | None = None
        self.right = False  # whether it is right-associative
        self.exact: dict[int, int] = {}  # parameter index -> exact argument count required (e.g. 1 or @arity)
        self.components: tuple[str, ...] = ()  # swizzle alphabets declared via @components("xyzw", ...)
        self.unwritten: list[int] = []  # its parameters that no program writes, which the type checker fills
        self.callee: int | None = None  # index of the written Function parameter this feature calls, if any
        self.categories: list[str] = []  # the categories of the type it declares, after the one its name requires: @is
        self.cast = self.table = self.exits = False  # @coercion(subtype), @synthesized(virtualTable), exits/terminates
        self.generated = self.logic = ""  # @synthesized role and @logic role
        self.declares: list[str] = []  # what each of its @declares parameters is: a `Function`, a `Variable`
        self.inherits = False  # whether it calls a constructor of the type that its type extends: @super
        self.defaulted: list[int] = []  # its parameters for code that a program can leave out: @default
        self.label = ""  # its name in an error message: the keywords its pattern starts with, or its first symbol
        self.tree: list | None = None  # a shorthand's body, once parsed
        self.trees: list[list] | None = None  # structural shorthand's 1+ trees, expanded at parse time
        self.literal_fields: frozenset[str] = frozenset()  # literal @declares Field names inside `trees`
        self.steps: list | None = None  # an expression shorthand's statement steps, when its body has statements
        self.overloads: tuple[str, ...] = ()  # expression patterns this operator Function feature overloads
        self.overload_category: str | None = None  # added to the types that declare this operator themselves
        # Whether this @reducible is a derived @overload, which yields to direct ones, or one that is the last to try.
        self.derived = self.last = False
        self.setter_for: str | None = None  # the @lvalue core feature whose assignments redirect here
        self.part = self.part_call = None  # @assignTarget: the features for a change to a part of the value
        self.contextual: frozenset[str] = frozenset()  # identifier literals that stay free as program names
        self.accessor = ""  # @accessor role: "get", "set", or ""
        self.default_value = self.named_argument = self.default_argument = False  # default and named arguments
        self.scrutinee: int | None = None  # index of the @matches value parameter on an @exhaustive branch
        self.effects: tuple[str, ...] = ()  # @effect tags declared on this feature
        self.forbids: tuple[str, ...] = ()  # @forbids effect families declared on this feature
        self.handles: tuple[str, int, int, int] | None = None  # @handles: (effect, guarded, handlers, cleanup)
        self.contract = ""  # @contract role: "precondition", "postcondition", or ""
        self.callable = ""  # @callable role: "expression", "statements", "reference", "bound", "apply", or ""
        self.weak = False  # @weak feature (field wrapper or local declaration)
        self.weak_category: str | None = None  # required inner category declared by @weak(category)
        self.closes = False  # @closes wrapper on a method, interface signature, or parameter
        self.constraint = False  # @constraint wrapper narrowing an enclosing type parameter for one member
        self.bounds = self.proven = ""  # @bounds role and @proven fast-path role
        self.otherwise: str | None = None  # @proven on an expression: the feature that checks an unproven index
        # @derives (req_cats, grant_cat, min_fields) triples on a type feature
        self.derives: tuple[tuple[tuple[str, ...], str, int, str], ...] = ()
        self.align_wrap = self.mutating_wrap = False  # @align declaration wrapper and @mutating member wrapper
        self.scoped = self.owns_result = False  # @scope / @retains on the feature itself
        self.loops = False  # whether it has a loop: a @loop parameter, or a body that uses a feature which has one
        self.endless = ""  # the effect of such a loop where nothing shows that it ends: see loop_ends.py
        self.condition: int | None = None  # pattern-order index of the expression @whenTrue and @whenFalse name
        # What a core feature assigns: each parameter that is a place, with the one for the value it keeps there.
        self.assigns: list[tuple] = []
        self.language = None  # the Language it is a feature of, once that is loaded
        self.prelude: tuple[str, ...] = ()  # the @prelude types this feature requires (signature + body)
        self.sig_prelude: tuple[str, ...] = ()  # @prelude types required by this feature's signature alone
        # `annotation(name)` is its first annotation of that name, or None.
        self.annotation = {annotation.name: annotation for annotation in reversed(annotations)}.get

    def optional(self, part: int) -> bool:
        """Whether a part of its pattern is one that a program can leave out."""
        return any(first <= part < after for first, after in self.groups)


class Declaration:
    """`keyword name;` with its annotations: a language, a kind, a type, a target, an annotation, a
    package or a dependency. A generic type is `type name<T>;`, with its type parameters."""

    def __init__(self, keyword: str, name: str, annotations: list[Annotation], where: str,
                 generics: dict[str, str | None] | None = None, variadic: str | None = None):
        self.keyword, self.name, self.annotations, self.where = keyword, name, annotations, where
        self.generics, self.variadic = generics or {}, variadic

    def all(self, name: str) -> list[Annotation]:
        return [annotation for annotation in self.annotations if annotation.name == name]

    def narrows(self, other: "Declaration") -> bool:
        """Whether this template is only for what the other one is for too, by their @when and @mutating."""
        mine, others = ([(each.name, *map(str, each.values)) for each in one.annotations
                         if each.name in ("when", "mutating")] for one in (self, other))
        return all(any(a[:2] == b[:2] and {*a} <= {*b} for a in mine) for b in others)

    def only(self, name: str) -> Annotation:
        """Its annotation of this name, of which it must have exactly one."""
        found = self.all(name)
        if len(found) != 1:
            raise LanguageError(f"{self.where}: '{self.name}' needs one @{name}")
        return found[0]


class Reader:
    """Reads one btrd file's declarations."""

    def __init__(self, source: str, file: str):
        self.source, self.file, self.position = source, file, 0
        self._line, self._at = 1, 0
        try:
            self.tokens = lex(source, SYMBOLS)
        except LexError as error:
            raise LanguageError(f"{file}:{location(source, error.offset)[0]}: {error}") from None

    def where(self) -> str:
        offset = self.tokens.starts[self.position]
        if offset >= self._at:
            self._line += self.source.count("\n", self._at, offset)
            self._at = offset
        else:
            self._line, self._at = self.source.count("\n", 0, offset) + 1, offset
        return f"{self.file}:{self._line}"

    def fail(self, expected: str) -> LanguageError:
        return LanguageError(f"{self.where()}: expected {expected}, found {self.tokens.quoted(self.position)}")

    def skip(self, symbol: str) -> bool:
        """Steps over a symbol if it is next."""
        found = self.tokens.kinds[self.position] == SYMBOL and self.tokens.text(self.position) == symbol
        if found:
            self.position += 1
        return found

    def expect(self, symbol: str) -> None:
        if not self.skip(symbol):
            raise self.fail(f"'{symbol}'")

    def take(self, kind: int, expected: str) -> str:
        if self.tokens.kinds[self.position] != kind:
            raise self.fail(expected)
        self.position += 1
        return self.tokens.text(self.position - 1)

    def declarations(self) -> list:
        found = []
        while self.tokens.kinds[self.position] != END:
            where, annotations = self.where(), self.annotations()
            (first, of), name = self.kind("a declaration"), self.take(NAME, "a name")
            while self.skip("."):  # a declaration's name can have parts, as a module's has
                name += "." + self.take(NAME, "a name")
            generics, variadic = self.generics()
            ended = self.skip(";")
            if ended and (of is not None or (generics and first not in ("type", "helper"))
                          or (variadic is not None and first != "type")):
                raise LanguageError(f"{where}: only a type or helper takes type parameters, after its name")
            if not ended and "." in name:
                raise self.fail("';'")
            found.append(Declaration(first, name, annotations, where, generics, variadic) if ended
                         else self.feature(first, of, name, generics, annotations, where, variadic))
        return found

    def generics(self) -> tuple[dict[str, str | None], str | None]:
        """Type parameters, if they are next: `<T, U : category>` or `<A, R...>`."""
        found, variadic = {}, None
        if self.skip("<"):
            while not found or self.skip(","):
                if variadic is not None:
                    raise LanguageError(f"{self.where()}: a variadic type parameter must be last")
                generic = self.take(NAME, "a type parameter")
                found[generic] = self.take(NAME, "a category") if self.skip(":") else None
                if self.skip("."):
                    self.expect(".")
                    self.expect(".")
                    variadic = generic
            self.expect(">")
        return found, variadic

    def kind(self, expected: str) -> tuple[str, str | None]:
        """A kind as a signature writes it: `Name`, or `Name<kinds>`, as the name and the text
        inside the angle brackets."""
        name, inside = self.take(NAME, expected), []
        if not self.skip("<"):
            return name, None
        while not inside or self.skip(","):
            head, of = self.kind("a type")
            if of is None and self.skip("."):
                self.expect(".")
                self.expect(".")
            inside.append(f"{head}<{of}>" if of else head)
        self.expect(">")
        return name, ",".join(inside)

    def annotations(self) -> list[Annotation]:
        found = []
        while self.skip("@"):
            annotation = Annotation(self.take(NAME, "an annotation's name"), self.where())
            found.append(annotation)
            if not self.skip("("):
                continue
            while not self.skip(")"):
                value = self.value()
                if isinstance(value, Bare) and self.skip("="):
                    annotation.named[str(value)] = self.value()
                else:
                    annotation.values.append(value)
                if not self.skip(","):
                    self.expect(")")
                    break
        return found

    def value(self):
        if self.skip("-"):
            return -number(self.take(NUMBER, "a number"))
        kind = self.tokens.kinds[self.position]
        if kind not in (STRING, NUMBER, NAME):
            raise self.fail("a string, a number or a name")
        text = self.take(kind, "")
        while kind == NAME and self.skip("."):
            text += "." + self.take(NAME, "a name")
        return unescape(text) if kind == STRING else number(text) if kind == NUMBER else Bare(text)

    def feature(self, result: str, of: str | None, name: str, generics: dict, annotations: list[Annotation],
                where: str, variadic: str | None = None) -> Feature:
        parameters, body = [], None
        self.expect("(")
        while not self.skip(")"):
            own, (kind, inside) = self.annotations(), self.kind("a parameter's kind")
            parameters.append(Parameter(self.take(NAME, "a parameter's name"), kind, inside, own))
            if not self.skip(","):
                self.expect(")")
                break
        if not self.skip(";"):
            self.expect("{")
            start, depth = self.tokens.starts[self.position], 1
            while depth:  # to the brace that closes the body, which the language's own lexer reads later on
                if self.tokens.kinds[self.position] == END:
                    raise self.fail("'}'")
                if self.skip("{"):
                    depth += 1
                elif self.skip("}"):
                    depth -= 1
                else:
                    self.position += 1
            body = self.source[start:self.tokens.starts[self.position - 1]]
        return Feature(name, result, of, generics, parameters, annotations, body, where, variadic)


def read(path: Path, file: str) -> list:
    """One btrd file's declarations."""
    try:
        return Reader(path.read_text(), file).declarations()
    except OSError:
        raise LanguageError(f"{file}: there's no such file") from None


def canonical(data: bytes) -> bytes:
    """A btrd file's non-empty lines with comments stripped, preserving string literals."""
    return b"\n".join(stripped for line in COMMENTS.sub(rb"\1", data).splitlines() if (stripped := line.strip()))


def qualifiers(type: str) -> tuple[frozenset[str], str]:
    """Splits leading `@tag1@tag2!Base` effect qualifiers from a type string."""
    if type.startswith("@") and "!" in type:
        prefix, _, base = type.partition("!")
        return frozenset(t for t in prefix.split("@") if t), base
    return frozenset(), type


def qualify_type(forbids, base: str) -> str:
    """Attaches sorted `@tag` effect qualifiers to a base type string."""
    tags = sorted(set(forbids))
    return f"{''.join(f'@{t}' for t in tags)}!{base}" if tags else base


def covers(forbids, others) -> bool:
    """Whether some effects include all of some others: `blocks` is of every kind, so it includes `blocks:io`."""
    return all(each in forbids or each.partition(":")[0] in forbids for each in others)


def ends_later(language, forbids) -> bool:
    """Whether no object ends in code with some restrictions: it ends in the code after it (@endsLater)."""
    return any(each <= {*forbids} for each in language.ends_later)


def advice(language, forbids, effect) -> str:
    """What to do about an effect that some code may not have, if the restriction that forbids it says so. What a
    restriction says is left out where the code has a wider one."""
    return next((f": {text}" for tags, text in language.advice if tags <= {*forbids} and covers(tags, (effect,))
                 and not any(tags < wider <= {*forbids} for wider, _ in language.forbid_labels)), "")


def a(word: str) -> str:
    """A word with its article, for an error message: a statement, an expression, an IEquatable."""
    shown = word if word[0].isupper() and len(word) > 1 and word[1].isupper() else word.lower()
    return f"an {shown}" if shown[0] in "AEIOUaeiou" else f"a {shown}"


def split(type: str) -> tuple[str, list[str]]:
    """A type's name and its type arguments: `Map<K,Vector<V>>` is `Map`, with `K` and `Vector<V>`."""
    if not type.endswith(">"):
        return type, []
    head, _, inside = type[:-1].partition("<")
    found, depth, start = [], 0, 0
    for index, character in enumerate(inside):
        depth += (character == "<") - (character == ">")
        if character == "," and not depth:
            found.append(inside[start:index])
            start = index + 1
    return head, [*found, inside[start:]] if inside else []


def pack(declarations: list) -> list:
    """Serializes parsed btrd declarations into marshal-safe tuples."""
    def val(v):
        return (isinstance(v, Bare), str(v) if isinstance(v, Bare) else v)

    def ann(a: Annotation):
        return (a.name, a.where, [val(v) for v in a.values], [(k, *val(v)) for k, v in a.named.items()])

    return [(0, d.keyword, d.name, [ann(a) for a in d.annotations], d.where, list(d.generics.items()), d.variadic)
            if isinstance(d, Declaration) else
            (1, d.name, d.result, d.of, list(d.generics.items()),
             [(p.name, p.kind, p.of, [ann(a) for a in p.annotations]) for p in d.parameters],
             [ann(a) for a in d.annotations], d.body, d.where, d.variadic)
            for d in declarations]


def unpack(raw: list) -> list:
    """Rebuilds Declaration and Feature objects from `pack()` tuples."""
    def ann(item: tuple) -> Annotation:
        made = Annotation(item[0], item[1])
        made.values = [Bare(v) if bare else v for bare, v in item[2]]
        made.named = {k: Bare(v) if bare else v for k, bare, v in item[3]}
        return made
    return [Declaration(r[1], r[2], [ann(a) for a in r[3]], r[4], dict(r[5]), r[6]) if r[0] == 0 else
            Feature(r[1], r[2], r[3], dict(r[4]),
                    [Parameter(n, k, of, [ann(a) for a in anns]) for n, k, of, anns in r[5]],
                    [ann(a) for a in r[6]], r[7], r[8], r[9])
            for r in raw]


PATTERN = re.compile(r'[A-Za-z_]\w*"|@?[A-Za-z_]\w*|\.\.\.|\[\[|\]\]|[()\[\]{},;]|[^\s\w()\[\]{},;]+')
LITERAL, ONE, SEVERAL, REPEAT = range(4)
GROUP = ("[[", "]]")
LENGTH = "Number"  # the category of a type parameter that is a whole number, as in `N : Number`
PLACE = "place"  # the category of a type whose values are places in memory, so that a copy of one is another one


def part_parameters(part: tuple) -> list[int]:
    """The parameter indices inside one pattern part."""
    if part[0] == REPEAT:
        return [each[1] for each in part[1] if each[0] != LITERAL]
    return [part[1]] if part[0] != LITERAL else []


def part_literals(parts: list[tuple]) -> list[str]:
    """Every literal keyword or symbol in a feature's pattern, including separators and repeating groups."""
    found = []
    for part in parts:
        found += [each[1] for each in part[1] if each[0] == LITERAL] if part[0] == REPEAT else []
        if part[0] != ONE and part[-1] is not None:
            found.append(part[-1])
    return found


def parse_pattern(feature: Feature, syntax, names: list[str], where: str) -> None:
    """Breaks a feature's pattern string into literals, parameters, optional groups and repeats."""
    parts, opened = feature.parts, None
    named = {f"@{each.name}": ("@", each.name) for each in feature.parameters if each.kind == "Annotation"}
    words = [part for word in PATTERN.findall(syntax.text() if syntax else "") for part in named.get(word, (word,))]
    position = 0
    while position < len(words):
        word = words[position]
        if word in GROUP:
            if (word == GROUP[0]) != (opened is None) or opened == len(parts):
                raise LanguageError(f"{where}: `[[` and `]]` go around a part of the pattern that a program "
                                    f"can leave out, and not inside one another")
            if opened is None:
                opened = len(parts)
            elif position + 1 < len(words) and words[position + 1] == "...":
                parts[opened:], opened, position = [repeat_group(parts[opened:], None, where)], None, position + 2
                continue
            elif (position + 2 < len(words) and words[position + 2] == "..."
                  and words[position + 1] not in GROUP and words[position + 1] not in names):
                parts[opened:] = [repeat_group(parts[opened:], words[position + 1], where)]
                opened, position = None, position + 3
                continue
            else:
                feature.groups.append((opened, len(parts)))
                opened = None
        elif word != "...":
            parts.append((ONE, names.index(word)) if word in names else (LITERAL, word))
        elif parts and parts[-1][0] == ONE:
            parts[-1] = (SEVERAL, parts[-1][1], None)
        elif len(parts) > 1 and parts[-1][0] == LITERAL and parts[-2][0] == ONE:
            parts[-2:] = [(SEVERAL, parts[-2][1], parts[-1][1])]
        else:
            raise LanguageError(f"{where}: `...` follows a parameter, or a parameter and its separator")
        position += 1
    if opened is not None:
        raise LanguageError(f"{where}: `[[` has no `]]`")
    feature.order = [index for part in feature.parts for index in part_parameters(part)]
    feature.repeats = {index for pos, part in enumerate(parts) for index in part_parameters(part)
                       if part[0] in (SEVERAL, REPEAT) or feature.optional(pos)}
    for parameter in (feature.parameters[index] for index in feature.repeats):
        if parameter.has("declares") or parameter.takes in ("Variable", "Function", "Character"):
            raise LanguageError(f"{where}: '{parameter.name}' is one name, so its pattern has it once and not "
                                f"in a part that a program can leave out")
    for index, parameter in enumerate(feature.parameters):
        before = [each.takes for each in feature.parameters[:index] if not each.has("declares")]
        if parameter.takes in ("Arguments", "TypeArguments") and (
                index not in feature.repeats or "Function" not in before):
            raise LanguageError(f"{where}: `{parameter.takes}` repeats, as `{parameter.name}, ...` does, and comes "
                                f"after the `Function` parameter that names the function they are for")
    literals = [part[1] for index, part in enumerate(parts) if part[0] == LITERAL and not feature.optional(index)]
    leading = []  # the words the pattern starts with, and the dots between them, as in `Console.print`
    for part in feature.parts:
        if part[0] != LITERAL or not (part[1] == "." or part[1][0].isalpha()):
            break
        leading.append(part[1])
    feature.label = "".join(leading) or (literals[0] if literals else feature.name)


def repeat_group(inner: list[tuple], separator: str | None, where: str) -> tuple:
    """Validates a repeating `[[...]]` group of literals and parameters."""
    if not any(each[0] == ONE for each in inner) or any(each[0] not in (LITERAL, ONE) for each in inner):
        raise LanguageError(f"{where}: a repeating `[[...]]` group holds parameters and literals")
    return REPEAT, tuple(inner), separator


def only_one(features: list[Feature], label: str) -> Feature | None:
    if len(features) > 1:
        raise LanguageError(f"{features[-1].where}: '{features[-1].name}': a language has one {label} feature")
    return features[0] if features else None


def once(features: list[Feature], key, rule: str) -> dict[str, Feature]:
    """Some features by a key that only one of them may have."""
    found: dict[str, Feature] = {}
    for feature in features:
        if found.setdefault(key(feature), feature) is not feature:
            raise LanguageError(f"{feature.where}: '{feature.name}': {rule}, and '{found[key(feature)].name}' is one")
    return found
