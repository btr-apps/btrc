"""Tokens to a syntax tree. The grammar is the features' patterns and nothing else.

The grammar is built from every feature's pattern, so nothing here knows what a statement or a
declaration is. The patterns of one kind form a trie: patterns that start the same way share their
first steps, and the parser chooses between them as late as the tokens allow. A pattern that
starts with a parameter of its own kind, like `a + b`, is left-recursive: it continues from the
node parsed before it, by operator precedence.

A tree is nested lists, so it can be cached and passed to a job:

    [NODE, pattern, at, first, children]  one use of a feature. `pattern` is the number of its
                                          pattern, which its overloads share; the type checker
                                          picks the overload. `at` is the token an error message
                                          points to: the operator of `a + b`, and otherwise the
                                          node's first token. `first` is the token the node starts
                                          at, and `children` are what the program wrote for the
                                          feature's parameters, in the pattern's order
    [LEAF, token, text]                   a name, a number or a character
    [MANY, children]                      what the program wrote for a parameter that repeats
    [PARAMETER, index, token]             in a shorthand's body only: a use of one of the
                                          shorthand's own parameters
    [MEMBER, pattern, token, label, n]    in a type's declaration only: a member that is checked
                                          by itself, so only its feature is recorded here, and
                                          which declaration of the file it is

Tokens are numbered from the start of the declaration the tree belongs to, so a declaration's tree
doesn't change when the code before it does.
"""

from .lexer import ALONE, BRACKETS, CHARACTER, END, NAME, NUMBER, STRING, SYMBOL, Tokens
from .loader import LITERAL, ONE, REPEAT, TYPE, VALUE, Language, a, part_parameters
from .reader import Feature, LanguageError

NODE, LEAF, MANY, PARAMETER, MEMBER = range(5)
# What the parser reads for a parameter: (CODE, kind, minimum) code of that kind whose precedence is
# at least `minimum`, (WORD, kind) one name, number or character, (PATH,) names joined by dots,
# (EACH, shape, separator) any number of the same, (OPTIONAL, shape) one that can be left out,
# and (GROUP_EACH, steps, separator) any number of a repeating group of literals and parameters,
# and (FUNCTION_NAME,) either a declared operator name or a plain function name.
CODE, WORD, PATH, EACH, OPTIONAL, GROUP_EACH, FUNCTION_NAME, ARGUMENT = range(8)
WORDS = {"Variable": NAME, "Function": NAME, "TypeName": NAME, "Field": NAME, "Name": NAME,
         "OfType": NAME, "Annotation": NAME, "Number": NUMBER, "Character": CHARACTER, "String": STRING}
EXPECTED = {NAME: "a name", NUMBER: "a number", CHARACTER: "a character", STRING: "a string"}


class ParseError(Exception):
    """What the parser expected at a token. Most are caught, since a pattern that fails is how the
    parser moves on to the next, so the message is put together only for the one that is reported.
    `guess` is whether it is from inside a part of a pattern that a program can leave out."""

    def __init__(self, token: int, expected: str, guess: bool = False):
        super().__init__(expected)
        self.token, self.expected, self.guess = token, expected, guess

    def message(self, tokens: Tokens) -> str:
        return f"expected {self.expected}, found {tokens.quoted(self.token)}"


def below(node: list):
    """Each part of a syntax tree, the node itself first."""
    yield node
    for each in node[4] if node[0] == NODE else node[1] if node[0] == MANY else ():
        yield from below(each)


class State:
    """A node of the trie of patterns: what can come next after the patterns' shared beginning."""

    def __init__(self, kind: str | None = None):
        self.kind = kind  # at the root of a kind's patterns: the kind, for an error message to name
        self.literals: dict[str, State] = {}
        self.parameters: list[tuple[tuple, State]] = []  # in the order the language declares them
        self.pattern: int | None = None  # the pattern that can end here
        self.precedence: int | None = None  # after the operator of a left-recursive pattern: its precedence
        self.guess: bool | None = None  # whether every pattern has it inside a part that a program can leave out
        self.stop_kind: str | None = None  # enclosing clause kind whose prefixes terminate a trailing `...`
        self.start_kind: str | None = None  # keyword-headed item kind whose prefixes continue an open `...`
        self.guards: dict[int, tuple[str, str, str]] = {}  # edge index -> (open, close, marker) lookahead guard

    def after(self, shape: tuple) -> State:
        for known, state in self.parameters:
            if known == shape:
                return state
        self.parameters.append((shape, State()))
        return self.parameters[-1][1]


def shape(feature: Feature, index: int) -> tuple:
    """What the parser reads for one parameter of a feature."""
    parameter = feature.parameters[index]
    if parameter.kind == "Function" and parameter.has("declares") and feature.language.operators:
        return (FUNCTION_NAME,)
    if parameter.kind == "Arguments" and feature.language.named_argument is not None:
        return (ARGUMENT,)
    if parameter.kind in WORDS and not parameter.has("constant"):
        return WORD, WORDS[parameter.kind]
    if parameter.kind == "Module":
        return (PATH,)
    # Code of a kind, which the code that writes a type is too, or an expression.
    return CODE, {"code": parameter.kind, TYPE: TYPE, "TypeArguments": TYPE}.get(parameter.takes, VALUE)


def like(feature: Feature, index: int) -> tuple:
    """What overloads must have in common at one parameter: what the parser reads for it, and its
    annotations."""
    parameter = feature.parameters[index]
    annotations = sorted(annotation.name for annotation in parameter.annotations)
    if (feature.precedence is not None and feature.order and index == feature.order[0]
            and parameter.kind == "TypeName"):
        return VALUE, annotations, None
    reads = "word" if parameter.kind in WORDS else VALUE if parameter.kind == "Arguments" else shape(feature, index)[-1]
    return reads, annotations, None if parameter.guard is None else feature.condition


class Grammar:
    def __init__(self, language: Language):
        self.language = language
        kinds = [VALUE, TYPE, "Function", "Arguments", *language.kinds]
        self.prefix = {kind: State(kind) for kind in kinds}  # how a node of each kind can start
        self.infix = {kind: State() for kind in kinds}  # how a left-recursive pattern continues after its first operand
        self.patterns: list[list[Feature]] = []  # each pattern's overloads
        self.absent: list[list[int]] = []  # and where the parameters that it leaves out are among the children
        # For each overload of each pattern: the parameter that each child of the pattern's node is for, or None,
        # and the parameters that the pattern leaves out. The children are the first overload's.
        self.orders: list[list[tuple]] = []
        self.open_ends: list[tuple[State, str]] = []
        for feature in language.features:
            # A pattern with parts that a program can leave out is one pattern for each choice of them.
            for choice in range(1 << len(feature.groups)) if feature.parts else []:
                left_out = [group for number, group in enumerate(feature.groups) if choice >> number & 1]
                self.add(feature, [index for index in range(len(feature.parts))
                                   if not any(first <= index < after for first, after in left_out)])
        for state, owner_kind, item_kind, where in self.open_ends:
            item_pre = self.prefix.get(item_kind) if item_kind else None
            owner_pre = self.prefix[owner_kind]
            if item_pre is not None and item_pre.literals and not item_pre.parameters:
                state.start_kind = item_kind
            elif owner_pre.literals and not owner_pre.parameters:
                state.stop_kind = owner_kind
            else:
                raise LanguageError(f"{where}: a keyword or a symbol follows `...`, to end it")
        # The patterns that are a free word and values in parentheses, and the pattern of a call: a function that the
        # program declares with the name of such a word is called instead (closures.own_call).
        self.word_calls = {n: overloads[0].parts[0][1] for n, overloads in enumerate(self.patterns)
                           if overloads[0].contextual and [part[1] for part in overloads[0].parts[1:2]] == ["("]
                           and all(parameter.takes == "value" for parameter in overloads[0].parameters)}
        self.call = next((n for n, overloads in enumerate(self.patterns) if self.absent[n] and [
            parameter.takes for parameter in overloads[0].parameters] == ["Function", "TypeArguments", "Arguments"]),
            None)
        self.type_first = [any(f.precedence is not None and f.order and f.parameters[f.order[0]].takes == "TypeName"
                               for f in ovs) for ovs in self.patterns]
        prod_kinds = language.produced_kinds
        if prod_kinds:
            for state in self.prefix.values():
                if any(w[0] == CODE and w[1] in prod_kinds for w, _ in state.parameters):
                    state.parameters.sort(key=lambda e: 0 if e[0][0] == CODE and e[0][1] in prod_kinds else 1)
        self.add_guards()

    def add_guards(self) -> None:
        """Marks ambiguous delimited parameter edges whose closing delimiter is followed by a fixed marker."""
        seen: set = set()
        stack = [*self.prefix.values(), *self.infix.values()]
        while stack:
            state = stack.pop()
            if state in seen:
                continue
            seen.add(state)
            for lit, sub in state.literals.items():
                if lit in ALONE and len(sub.parameters) > 1:
                    guarded, plain = [], []
                    for edge in sub.parameters:
                        after = edge[1]
                        guard = None
                        if len(after.literals) == 1:
                            [(close_lit, post)] = after.literals.items()
                            if (close_lit in ALONE and close_lit != lit and post.pattern is None
                                    and not post.parameters and len(post.literals) == 1):
                                guard = (lit, close_lit, next(iter(post.literals)))
                        (guarded if guard else plain).append((edge, guard))
                    if guarded:
                        sub.parameters = [e for e, _ in guarded] + [e for e, _ in plain]
                        sub.guards = {i: g for i, (_, g) in enumerate(guarded)}
                stack.append(sub)
            stack.extend(after for _, after in state.parameters)

    def add(self, feature: Feature, written: list[int]) -> None:
        """Adds one pattern of a feature to the trie: the parts of it that are `written`."""
        parts, where = [feature.parts[index] for index in written], f"{feature.where}: '{feature.name}'"
        absent = sorted(feature.order.index(param) for index, part in enumerate(feature.parts)
                        if index not in written for param in part_parameters(part))
        first_shape = shape(feature, parts[0][1]) if parts[0][0] == ONE else None
        type_infix = (parts[0][0] == ONE and feature.precedence is not None
                      and feature.parameters[parts[0][1]].kind == "TypeName")
        left_recursive = first_shape == (CODE, feature.kind) or type_infix
        if left_recursive and (len(parts) < 2 or parts[1][0] != LITERAL or feature.precedence is None):
            raise LanguageError(f"{where}: a pattern that starts with its own node continues with a keyword or a "
                                f"symbol, and has a precedence")
        state = (self.infix if left_recursive else self.prefix)[feature.kind]
        for index, part in enumerate(parts):
            last = index == len(parts) - 1
            if index == 0 and left_recursive:
                continue
            # After this part the pattern is inside a part that a program can leave out, unless it ends that part.
            inside = any(first <= written[index] < after - 1 for first, after in feature.groups)
            if part[0] == LITERAL:
                state = state.literals.setdefault(part[1], State())
                if left_recursive and index == 1 and state.precedence not in (None, feature.precedence):
                    raise LanguageError(f"{where}: `{part[1]}` already has another precedence")
                state.precedence = feature.precedence if left_recursive and index == 1 else state.precedence
                state.guess = inside and state.guess is not False
                continue
            if part[0] == REPEAT:
                if last or parts[index + 1][0] != LITERAL:
                    raise LanguageError(f"{where}: a keyword or a symbol follows `...`, to end it")
                steps = tuple((LITERAL, each[1]) if each[0] == LITERAL
                              else (ONE, (CODE, shape(feature, each[1])[1], 0)
                                    if shape(feature, each[1])[0] == CODE else shape(feature, each[1]))
                              for each in part[1])
                state = state.after((GROUP_EACH, steps, part[2]))
                state.guess = inside and state.guess is not False
                continue
            wanted = shape(feature, part[1])
            if wanted[0] == CODE:
                # A pattern that ends with its own kind takes there only code of its own precedence
                # or higher, and only higher if it is left-recursive, so `a - b - c` is `(a - b) - c`.
                # A right-associative one takes its own precedence there, so `a ? b : c ? d : e`
                # is `a ? b : (c ? d : e)`.
                tight = last and wanted[1] == feature.kind and feature.precedence is not None
                looser = left_recursive and not feature.right
                wanted = (CODE, wanted[1], feature.precedence + looser if tight else 0)
                # Where an earlier feature takes several of these, this one is its overload that
                # takes exactly one: `i32(count)` beside `function(arguments, ...)`.
                several = [known for known, _ in state.parameters if known[0] == EACH
                           and (known[1] == wanted or (known[1] == (ARGUMENT,) and wanted == (CODE, VALUE, 0)))]
                if part[0] == ONE and several:
                    feature.exact[part[1]] = 1
                    wanted = several[0]
            trailing_open = False
            if part[0] != ONE:
                if last and part[2] is None and feature.kind not in (VALUE, self.language.top):
                    trailing_open = True
                elif last or parts[index + 1][0] != LITERAL:
                    raise LanguageError(f"{where}: a keyword or a symbol follows `...`, to end it")
                if wanted == (CODE, VALUE, 0) and any(k == (EACH, (ARGUMENT,), part[2]) for k, _ in state.parameters):
                    wanted = (ARGUMENT,)
                wanted = (EACH, wanted, part[2])
            elif feature.optional(written[index]) and wanted[0] != EACH:
                wanted = (OPTIONAL, wanted)
            state = state.after(wanted)
            if trailing_open:
                self.open_ends.append((state, feature.kind, wanted[1][1] if wanted[1][0] == CODE else None, where))
            state.guess = inside and state.guess is not False
        if state.pattern is None:
            state.pattern = len(self.patterns)
            self.patterns.append([])
            self.absent.append(absent)
            self.orders.append([])
        self.patterns[state.pattern].append(feature)
        first, left_out = self.patterns[state.pattern][0], self.absent[state.pattern]
        here = iter(index for position, index in enumerate(feature.order) if position not in absent)
        order = [None if position in left_out else next(here, None) for position in range(len(first.order))]
        self.orders[state.pattern].append((order, [feature.order[position] for position in absent]))
        same = [like(first, index) for position, index in enumerate(first.order) if position not in left_out] == [
            like(feature, index) for index in order if index is not None]
        if not same or next(here, None) is not None:
            raise LanguageError(f"{where}: it shares its pattern with '{first.name}', so the two may differ only "
                                f"in the types of their parameters")


class Parser:
    def __init__(self, tokens: Tokens, grammar: Grammar, parameters: dict[str, tuple] | None = None):
        self.tokens = tokens
        self.grammar = grammar
        self.parameters = parameters or {}  # in a shorthand's body: each of its parameters by name, as (index, shape)
        self.position = 0
        self.taken = 0  # how many characters of the next token a pattern already took: see `part`
        self.base = 0  # the token the declaration being parsed starts at
        self.furthest: ParseError | None = None  # the error at the furthest token, which is the one to report
        self.stops: list[dict] = []  # stack of enclosing list-terminator literals for trailing `...` clauses

    def word(self) -> str:
        """The next token if it is a name or a symbol, which a pattern's literal can match; else ""."""
        if self.tokens.kinds[self.position] not in (NAME, SYMBOL):
            return ""
        text = self.tokens.text(self.position)
        return text[self.taken:] if self.taken else text

    def part(self, literals: dict) -> int:
        """Where the next token is a symbol that only starts with a symbol that a pattern goes on
        with, the pattern takes that part of it: the first `>` of the `>>` that ends
        `Box<Box<i64>>`. This is how many characters that is, or 0."""
        word = self.word()
        return next((size for size in range(len(word) - 1, 0, -1) if word[:size] in literals), 0)

    def fail(self, expected: str, outer: bool = True, guess: bool = False):
        """Reports what was expected here. The error at the furthest token is the one to report. Of
        two at one token it is the first, unless the later one is `outer`: it names a whole kind of
        code, which says more than the first thing one of its patterns expected. A `guess` gives
        way to any later one: the program may not have meant the part that it is in."""
        error, furthest = ParseError(self.position, expected, guess), self.furthest
        if furthest is None or error.token > furthest.token or (
                error.token == furthest.token and (outer or furthest.guess)):
            self.furthest = error
        raise error

    def declarations(self, kind: str) -> list[tuple]:
        """Parses a file: nodes of one kind up to its end. Returns each as the token it starts at
        and its tree, whose own tokens are numbered from there."""
        found = []
        while self.tokens.kinds[self.position] != END:
            self.base = self.position
            found.append((self.base, self.node(kind)))
        return found

    def node(self, kind: str, minimum: int = 0) -> list:
        first = self.position
        passed = self.parameters.get(self.word())
        if passed is not None and passed[1][:2] == (CODE, kind):
            self.position += 1
            node = [PARAMETER, passed[0], first - self.base]
        else:
            children: list = []
            pattern = self.match(self.grammar.prefix[kind], children)
            node = [NODE, pattern, first - self.base, first - self.base, children]
        while True:
            step = self.grammar.infix[kind].literals.get(self.word())
            if step is None or step.precedence < minimum:
                return node
            operator, children = self.position, [node]
            self.position, self.taken = operator + 1, 0
            node = [NODE, self.match(step, children), operator - self.base, first - self.base, children]

    def match(self, state: State, children: list) -> int:
        """Follows the trie from `state` as far as the tokens match. Returns the pattern that ends
        there, and appends what it parsed for the parameters to `children`."""
        here, taken, filled = self.position, self.taken, len(children)
        word = self.word()
        after = state.literals.get(word)
        if after is not None:
            self.position = here + 1
            if taken:
                self.taken = 0
        elif len(word) > 1 and self.tokens.kinds[here] == SYMBOL:
            part = self.part(state.literals)
            after, self.taken = state.literals.get(word[:part]), taken + part
        if after is not None:
            try:
                return self.match(after, children)
            except ParseError:
                self.position, self.taken = here, taken
                del children[filled:]
        for idx, (wanted, after) in enumerate(state.parameters):
            if idx in state.guards and not self.has_marker(*state.guards[idx]):
                continue
            if wanted[0] == WORD and self.tokens.kinds[here] != wanted[1] and not self.parameters:
                continue  # a token of another kind: this pattern can't go on, and no error is needed to say so
            try:
                if wanted[0] == GROUP_EACH:
                    children.extend(self.each_group(wanted[1], wanted[2], after))
                else:
                    children.append(self.parameter(wanted, after))
                return self.match(after, children)
            except ParseError:
                self.position, self.taken = here, taken
                del children[filled:]
        if state.pattern is None:
            self.fail(self.expected(state), state.kind is not None, state.guess)
        for position in self.grammar.absent[state.pattern]:  # what the program left out is none of it
            children.insert(position, [MANY, []])
        return state.pattern

    def has_marker(self, open_lit: str, close_lit: str, marker: str) -> bool:
        """Flat token scan: True iff matching `close_lit` for already-consumed `open_lit` precedes `marker`."""
        kinds, pos, depth = self.tokens.kinds, self.position, 1
        while depth and kinds[pos] != END:
            if kinds[pos] in (NAME, SYMBOL):
                text = self.tokens.text(pos)
                if text == open_lit:
                    depth += 1
                elif text == close_lit:
                    depth -= 1
            pos += 1
        return depth == 0 and kinds[pos] in (NAME, SYMBOL) and self.tokens.text(pos) == marker

    def expected(self, state: State) -> str:
        if state.kind is not None:
            return a(state.kind)
        if state.literals:
            return " or ".join(f"'{word}'" for word in sorted(state.literals))
        wanted = state.parameters[0][0]
        if wanted[0] == GROUP_EACH:
            first = wanted[1][0]
            return f"'{first[1]}'" if first[0] == LITERAL else self.expected_of(first[1])
        wanted = wanted[1] if wanted[0] in (EACH, OPTIONAL) else wanted
        return self.expected_of(wanted)

    def expected_of(self, wanted: tuple) -> str:
        if wanted[0] == ARGUMENT:
            return a(VALUE)
        return a(wanted[1]) if wanted[0] == CODE else EXPECTED[wanted[1]] if wanted[0] == WORD else "a name"

    def parameter(self, wanted: tuple, after: State) -> list:
        token = self.position
        if wanted[0] == EACH:
            return self.each(wanted[1], wanted[2], after)
        if wanted[0] == OPTIONAL:
            return [MANY, [self.parameter(wanted[1], after)]]
        if wanted[0] == CODE:
            return self.node(wanted[1], wanted[2])
        passed = self.parameters.get(self.word())
        if passed is not None and (passed[1] == wanted or (
                wanted[0] == FUNCTION_NAME and passed[1] == (WORD, NAME))):
            self.position += 1
            return [PARAMETER, passed[0], token - self.base]
        if wanted[0] == ARGUMENT:
            state = self.grammar.prefix["Arguments"]
            starts_named = (bool(state.literals) and self.word() in state.literals) or (
                self.tokens.kinds[token] == NAME and bool(state.parameters)
                and (not self.parameters or self.word() not in self.parameters)
                and token + 1 < len(self.tokens.kinds)
                and self.tokens.text(token + 1) in state.parameters[0][1].literals)
            if starts_named:
                here, taken = self.position, self.taken
                try:
                    children: list = []
                    pattern = self.match(state, children)
                    return [NODE, pattern, here - self.base, here - self.base, children]
                except ParseError:
                    self.position, self.taken = here, taken
            return self.node(VALUE, 0)
        if wanted[0] == FUNCTION_NAME:
            state = self.grammar.prefix["Function"]
            if self.word() in state.literals:
                here, taken = self.position, self.taken
                try:
                    pattern = self.match(state, [])
                    return [LEAF, here - self.base, self.grammar.patterns[pattern][0].annotation("irreducible").text()]
                except ParseError:
                    self.position, self.taken = here, taken
            return [LEAF, token - self.base, self.one(NAME)]
        if passed is not None and passed[1][0] == WORD:
            self.fail(EXPECTED[wanted[1]] if wanted[0] == WORD else "a name", False)
        names = [self.one(NAME if wanted[0] == PATH else wanted[1])]
        while wanted[0] == PATH and self.word() == "." and self.tokens.kinds[self.position + 1] == NAME:
            self.position, self.taken = self.position + 1, 0
            names.append(self.one(NAME))
        return [LEAF, token - self.base, ".".join(names)]

    def ends(self, literals: dict) -> bool:
        """Whether the next token is one of the keywords and symbols that end a parameter that
        repeats, or a symbol that starts with one."""
        word = self.word()
        return word in literals or (len(word) > 1 and self.tokens.kinds[self.position] == SYMBOL
                                    and self.part(literals) > 0)

    def one(self, kind: int) -> str:
        """Steps over one name, number, character or string and returns it. A keyword is not a name."""
        text = self.tokens.text(self.position)
        if self.tokens.kinds[self.position] != kind or (kind == NAME and text in self.grammar.language.keywords):
            self.fail(EXPECTED[kind], False)
        self.position += 1
        return text

    def each(self, wanted: tuple, separator: str | None, after: State) -> list:
        """Parses a parameter that repeats: nodes up to the keyword or symbol that follows them."""
        return self.each_group(((ONE, wanted),), separator, after)[0]

    def each_group(self, steps: tuple, separator: str | None, after: State) -> list:
        """Parses a repeating group of literals and parameters up to the symbol that follows them."""
        groups = [[] for step in steps if step[0] != LITERAL]
        start_lits = self.grammar.prefix[after.start_kind].literals if after.start_kind is not None else None
        literals = (after.literals if after.literals or after.stop_kind is None
                    else {**(self.stops[-1] if self.stops else {}), **self.grammar.prefix[after.stop_kind].literals})
        kinds = self.tokens.kinds
        self.stops.append(literals)
        try:
            while (self.word() in start_lits if start_lits is not None
                   else (not self.ends(literals) and kinds[self.position] != END)):
                self.item(steps, separator, after, groups)
                if separator is None:
                    continue
                if self.word() != separator:
                    break
                self.position, self.taken = self.position + 1, 0
                if self.ends(literals) and BRACKETS.get(self.word(), 0) > 0:  # only a list in brackets ends with one
                    first = steps[0]
                    self.fail(f"'{first[1]}'" if first[0] == LITERAL else self.expected_of(first[1]))
        finally:
            self.stops.pop()
        return [[MANY, group] for group in groups]

    def item(self, steps: tuple, separator: str | None, after: State, groups: list[list]) -> None:
        """Parses one item of a repeating group, and puts each of its parameters in the list for it."""
        slots = iter(groups)
        for step in steps:
            if step[0] != LITERAL:
                next(slots).append(self.parameter(step[1], after))
                continue
            if self.word() != step[1]:
                self.fail(f"'{step[1]}'", False)
            self.position, self.taken = self.position + 1, 0
