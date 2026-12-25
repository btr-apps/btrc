"""What the language's own files can and can't declare. Each test adds a feature to a copy of the
language by writing btrd only, and builds a program that uses it, or checks the error that a wrong
declaration gets.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import re
import unittest

from test_build import HELLO, ROOT, Workspace, build
from test_language import COUNTERS, GEOMETRY, Case
from manifests import manifest, tables

LANGUAGE = [(ROOT / "spec" / name).read_text().splitlines() for name in ("language/btrc.btrd", "targets/c.btrd")]
ADDED, ADDED_C = len(LANGUAGE[0]) + 2, len(LANGUAGE[1]) + 2  # the line that a test's addition to each file starts on
TARGET = 1 + next(index for index, line in enumerate(LANGUAGE[1]) if line.startswith("@flags"))  # where `c` is declared


class LanguageFiles(Case):
    """A feature is added to the language by writing btrd, and by nothing else: no Python changes."""

    EXCHANGE = ('\n@reducible("exchange a, b;")\nStatement exchange<T>(@lvalue T a, @lvalue T b) {\n'
                "\t{\n\t\tvar held = a;\n\t\ta = b;\n\t\tb = held;\n\t}\n}\n")
    DIFFER = '\n@irreducible("a <> b", precedence = 6)\nbool differ<T : integer>(T a, T b);\n'
    AFTER = ('\n@irreducible("after first when (condition) block")\nStatement after(Statement first, bool condition, Block block);\n',
             '\n@emit("{first}\\nif ({condition}) {block}")\nirreducible after;\n')
    HALVE = '\n@irreducible("halve a", precedence = 14)\nT halve<T : number>(T a);\n'
    HALVE_C = ('\n@when(T, floating) @emit("{a} * 0.5{T.suffix}")\nirreducible halve;\n', '\n@emit("({T})({a} >> 1)")\nirreducible halve;\n')
    COUNT = ("\ni32 count(bool value);\n", '\n@emit("(int32_t){value}")\nirreducible count;\n')
    PAIR = ('\n/// Two values of one type.\ntype Pair<T>;\n\n@irreducible("pair of type", precedence = 1)\n'
            'Type<Pair<T>> pairType<T>(Type<T> type);\n\n@irreducible("pair(first, second)")\nPair<T> pairOf<T>(T first, T second);\n'
            '\n@irreducible("first pair", precedence = 14)\nT firstOf<T>(Pair<T> pair);\n')
    PAIR_C = ('\n@emit("{name}", layouts = "typedef struct {name} {{\\n\\t{T} first;\\n\\t{T} second;\\n}} {name};")\n'
              'type Pair;\n', '\n@emit("({Pair<T>}){{ {first}, {second} }}")\nirreducible pairOf;\n\n@emit("{pair}.first")\nirreducible firstOf;\n')

    TESTS = ('\n@irreducible("exists value", precedence = 14) @narrows(value)\nbool exists<T>(Optional<T> value);\n'
             '\n@irreducible("unless (condition) then")\nStatement unless(bool condition, @whenFalse(condition) Block then);\n'
             '\n@irreducible("both(a, b)") @logic(conjunction)\nbool both(bool a, bool b);\n'
             '\n@irreducible("either(a, b)") @logic(disjunction)\nbool either(bool a, bool b);\n'
             '\n@irreducible("isnt(a)") @logic(negation)\nbool isnt(bool a);\n')
    TESTS_C = ('\n@when(T, object) @emit("{value} != NULL")\nirreducible exists;\n\n@emit("{value}.present")\nirreducible exists;\n'
               '\n@emit("if (!({condition})) {then}")\nirreducible unless;\n\n@emit("({a} && {b})")\nirreducible both;\n'
               '\n@emit("({a} || {b})")\nirreducible either;\n\n@emit("!({a})")\nirreducible isnt;\n')
    SOME = "i64? some(i64 value) {\n\treturn value;\n}\n\n"
    REPLACE = ('\n@irreducible("replace result name(parameters, ...) { body ... }") @overrides\n'
               "Member replaceMethod<O : object, R>(@self O self, Type<R> result, @declares Function<R> name,\n"
               "\tParameter parameters, @body Statement body);\n"
               '\n@irreducible("parent.method(arguments, ...)", precedence = 15)\nR callParents<O : object, R>(@self O self, '
               "@memberOf(O) @super Function<R> method, Arguments arguments);\n")
    REPLACE_C = ('\n@emit("{result} {name}__direct__(void *self__{parameters+:, }) {{\\n\\t{O} {self} = self__;\\n'
                 '\\t{body:\\n}\\n}}",\n\tdeclarations = "{result} {name}__direct__(void *self__{parameters+:, });")\n'
                 'irreducible replaceMethod;\n\n@emit("{method}__direct__({self}{arguments+:, })")\nirreducible callParents;\n')

    def language(self, language: str = "", target: str = "", corpus: str = "Hello") -> Workspace:
        """A workspace whose own copy of the language has `language` added to btrc.btrd, on line
        ADDED after an empty line, and `target` added to c.btrd, on line ADDED_C."""
        workspace = self.workspace(corpus)
        folder = workspace.own_language()
        for name, text in (("language/btrc.btrd", language), ("targets/c.btrd", target)):
            with (folder / name).open("a") as file:
                file.write(text)
        return workspace

    def prints(self, expected: list[str], *lines: str, language: str = "", target: str = "", before: str = "",
               corpus: str = "Hello") -> Workspace:
        workspace = self.language(language, target, corpus)
        workspace.main(*lines, before=before)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), expected)
        return workspace

    def refused(self, expected: str, language: str = "", target: str = "") -> None:
        result = self.language(language, target).build()
        self.assertIsNone(result.executable)
        self.assertEqual(result.diagnostics, [f"error E0003: {expected}"])

    def test_a_core_feature_is_a_pattern_and_a_template(self):
        workspace = self.prints(["1"], "i32 leftSide = 1;", "i32 rightSide = 2;", "if (leftSide <> rightSide) {",
                                "\tConsole.print(leftSide);", "}",
                                language=self.DIFFER, target='\n@emit("{a} != {b}")\nirreducible differ;\n')
        self.assertIn("\tif (leftSide != rightSide) {\n", workspace.c("Hello.Program"))

    def test_a_language_says_how_a_list_of_symbols_starts(self):
        workspace = self.language()
        file = workspace.language / "language" / "btrc.btrd"
        whole = file.read_text()
        for value in ('"@"', '"("', '"list("'):
            file.write_text(whole.replace('@list("@(")', f"@list({value})"))
            self.assertEqual(workspace.build().diagnostics, [
                "error E0003: language/btrc.btrd:9: @list takes a symbol and then `(`, as in `@list(\"@(\")`"])

    def test_a_shorthand_is_a_pattern_and_a_body(self):
        # The body's variable `held` and the program's are different variables.
        workspace = self.prints(["2", "1"], "i32 held = 1;", "i32 partner = 2;", "exchange held, partner;",
                                "exchange held, partner;", "exchange held, partner;", "Console.print(held);",
                                "Console.print(partner);", language=self.EXCHANGE)
        self.assertIn("\t{\n\t\tint32_t held__2 = held;\n\t\theld = partner;\n\t\tpartner = held__2;\n\t}\n",
                      workspace.c("Hello.Program"))

    def test_a_shorthand_works_on_objects(self):
        self.prints(["2", "1", "2"], "Counter a = Counter(1);", "Counter b = Counter(2);", "exchange a, b;",
                    "Console.print(a.value());", language=self.EXCHANGE, before=COUNTERS, corpus="Objects")

    def test_a_feature_can_be_a_way_to_write_a_type(self):
        the = '\n@irreducible("the type")\nType<T> the<T>(Type<T> type);\n'
        self.prints(["5"], "the i32 x = 5;", "Console.print(x);", language=the)
        refused = f"language/btrc.btrd:{ADDED}: 'the': a feature that writes a type is an @irreducible feature with result `Type<T>`"
        self.refused(refused, '\n@reducible("the type")\nType<T> the<T>(Type<T> type) {\n\ttype\n}\n')
        self.refused(refused, '\n@irreducible("the type")\nType the<T>(Type<T> type);\n')
        self.refused(refused, '\n@irreducible("the type")\nbool<T> the<T>(Type<T> type);\n')
        # Where a pattern goes on with a symbol, it takes that much of a longer one: here each `|` of the `||`.
        self.prints(["5"], "the |the |i32|| x = 5;", "Console.print(x);",
                    language='\n@irreducible("the |type|")\nType<T> the<T>(Type<T> type);\n')

    def test_a_generic_type_is_a_type_for_each_type_argument(self):
        # `Pair<T>` is a type for each T, written `pair of T`. A feature that takes a `Pair<T>` gives T its type.
        workspace = self.prints(["3", "5", "true", "3"], "pair of i32 p = pair(3, 4);", "Console.print(first p);",
                                "pair of i64 q = pair(5, 6);", "Console.print(first q);", "pair of i64? r = pair(7, null);",
                                "Console.print(first r != null);", "var nestedPair = pair(p, p);",
                                "Console.print(first first nestedPair);", language=self.PAIR, target="".join(self.PAIR_C))
        # The target's template is filled for each instance, once in a file, after its type arguments.
        c = workspace.c("Hello.Program")
        made = ["Pair__1__i32__0", "Pair__1__i64__0", "Optional__1__i64__0", "Pair__1__Optional__1__i64__0",
                "Pair__1__Pair__1__i32__0"]
        self.assertEqual([line.split()[2] for line in c.splitlines()
                          if line.startswith("typedef struct ") and not line.startswith("typedef struct btrc__")], made)
        self.assertIn("\tPair__1__Pair__1__i32__0 nestedPair = (Pair__1__Pair__1__i32__0){ p, p };\n", c)
        for expected, line in (("18: error E0103: expected pair of i32, found a number", "pair of i32 p = 3;"),
                               ("18: error E0106: no 'pair' takes (a number, bool)", "pair of i32 p = pair(3, true);"),
                               ("10: error E0103: expected i32, found pair of T", "i32 x = pair(3, 4);"),
                               ("16: error E0103: expected pair of i32, found a number", "i32 x = first 3;"),
                               ("2: error E0102: 'pair of void' is no type: void has no values", "pair of void p = 3;"),
                               # An expression can't have that type either.
                               ("2: error E0102: 'pair of void' is no type: void has no values",
                                "pair(Console.print(true), Console.print(true));")):
            workspace.main(line)
            self.assertEqual(workspace.build().diagnostics, [f"Program.btrc:2:{expected}"])
        # A type parameter of a generic type can ask for a category, as a feature's can.
        workspace = self.language(self.PAIR.replace("Pair<T>;", "Pair<T : number>;"), "".join(self.PAIR_C))
        workspace.main("pair of bool p = pair(true, false);")
        self.assertEqual(workspace.build().diagnostics,
                         ["Program.btrc:2:2: error E0102: 'pair of bool' is no type: it takes a number, not bool"])

    def test_a_feature_can_write_a_generic_class_of_the_program_with_its_type_arguments(self):
        # The feature has a `TypeName` parameter for the class and a `Type` parameter for its type arguments.
        # A message writes the type as the first such feature of the language does.
        of = '\n@irreducible("name of [arguments, ...]")\nType<G<A>> ofType<G, A>(TypeName<G> name, Type<A> arguments);\n'
        two = "class Two<A, B> {\n\tpublic A? first = null;\n\tpublic B? second = null;\n}\n\n"
        workspace = self.prints(["3", "true"], "Two of [i64, bool] two = Two();", "Console.print(two.first || 3);",
                                "Two<i64, bool> same = two;", "Console.print(same.second == null);", language=of, before=two)
        workspace.main("Two of [i64, bool] two = Two();", "Two of [bool, i64] other = two;", before=two)
        self.assertEqual(workspace.build().diagnostics,
                         ["Program.btrc:8:29: error E0103: expected Two<bool, i64>, found Two<i64, bool>"])
        refused = (f"language/btrc.btrd:{ADDED}: 'ofType': `Type<G<A>>` is a type parameter of the feature, or a generic type of "
                   f"the types that its `Type` parameters write: one of the language's, or the one that its `TypeName` "
                   f"parameter names")
        self.refused(refused, '\n@irreducible("name of")\nType<G<A>> ofType<G, A>(TypeName<G> name);\n')
        self.refused(refused, '\n@irreducible("of [arguments, ...]")\nType<G<A>> ofType<G, A>(Type<A> arguments);\n')
        self.refused(refused, '\n@irreducible("name of [arguments, ...]")\nType<G<A>> ofType<G, A>(Type<G> name, Type<A> arguments);\n')

    def test_a_generic_type_can_have_no_values_where_its_type_argument_has_none(self):
        # With @void(T), a `Pair<void>` is the type of an expression: here a pair of two calls that return
        # nothing. The target has a template for it.
        nothing = self.PAIR.replace("type Pair<T>;", "@void(T)\ntype Pair<T>;")
        target = "".join(self.PAIR_C) + '\n@when(T, void) @emit("({first}, {second})")\nirreducible pairOf;\n'
        calls = "pair(Console.print(true), Console.print(false))"
        workspace = self.prints(["true", "false"], f"{calls};", language=nothing, target=target)
        self.assertRegex(workspace.c("Hello.Program"), r'\n\t\((\w+)\(true\), \1\(false\)\);\n')
        # No program can write the type, no variable has it, and it is no value for a feature to take.
        for expected, line in (("2: error E0102: 'pair of void' is no type: void has no values", f"pair of void p = {calls};"),
                               ("6: error E0103: 'p' can't be pair of void, which has no values", f"var p = {calls};"),
                               ("2: error E0106: no 'first' takes (pair of void)", f"first {calls};")):
            workspace.main(line)
            self.assertEqual(workspace.build().diagnostics, [f"Program.btrc:2:{expected}"])

    def test_a_wrong_generic_type_is_refused(self):
        void = "@void on a type names one of its type parameters"
        for expected, language in (
                (void, "\n@void(U)\ntype One<T>;\n"), (void, "\n@void\ntype One<T>;\n"), (void, "\n@void(T)\ntype Plain;\n"),
                ("only a type or helper takes type parameters, after its name", "\nkind Thing<T>;\n"),
                ("only a type or helper takes type parameters, after its name", "\nkind<T> Thing;\n"),
                ("only a type or helper takes type parameters, after its name", "\ntype<T> Thing;\n"),
                ("@flattens goes on a generic type with one type parameter", "\n@flattens\ntype Two<A, B>;\n"),
                ("@referenceCounted on a type names one of its type parameters", "\n@referenceCounted(U)\ntype One<T>;\n"),
                ("@referenceCounted on a type names one of its type parameters", "\n@referenceCounted\ntype Plain;\n"),
                ("'Optional' is already declared", "\ntype Optional<T>;\n"),
                ("'odd': its type parameter 'i32' has the name of a type",
                 '\n@irreducible("odd a", precedence = 14)\nbool odd<i32>(i32 a);\n'),
                ("'pairs': `Type<Optional<i32>>` is a type parameter of the feature, or a generic type of the types "
                 "that its `Type` parameters write: one of the language's, or the one that its `TypeName` parameter "
                 "names", '\n@irreducible("pairs")\nType<Optional<i32>> pairs();\n'),
                ("'twice': its result, Optional<T,T>, is no node, type or type parameter",
                 '\n@irreducible("twice a", precedence = 14)\nOptional<T, T> twice<T>(T a);\n'),
                ("'bare': the node of 'a' is no node, type or type parameter",
                 '\n@irreducible("bare a", precedence = 14)\nbool bare(Optional a);\n')):
            with self.subTest(language):
                self.refused(f"language/btrc.btrd:{ADDED}: {expected}", language)
        template, cores = self.PAIR_C
        self.refused(f"targets/c.btrd:{TARGET}: c has no template for 'Pair'", self.PAIR)
        self.refused(f"targets/c.btrd:{ADDED_C + 3}: 'pairOf' has no parameter or type parameter 'Foo<T>'", self.PAIR,
                     template + cores.replace("{Pair<T>}", "{Foo<T>}"))
        self.refused(f"targets/c.btrd:{ADDED_C}: every template of 'Pair' has a @when, and one must be for the rest", self.PAIR,
                     "\n@when(T, number)" + template[1:] + cores)
        self.refused(f"targets/c.btrd:{ADDED_C}: @when names a type parameter of 'Pair', then types and categories", self.PAIR,
                     "\n@when(U, number)" + template[1:] + template + cores)

    def test_a_feature_says_what_it_tells_about_a_variable(self):
        # `exists a` narrows `a` where it is true, as `a != null` does. `unless` runs its block where its
        # condition is false. `both` is true only where both are, `either` is false only where both are, and
        # `isnt` is true where its parameter is false.
        self.prints(["6", "7", "9", "8", "8"], "i64? a = some(5);", "i64? b = some(2);", "if (exists a) {",
                    "\tConsole.print(a + 1);", "}", "unless (a == null) {", "\tConsole.print(a + 2);", "}",
                    "if (both(exists a, exists b)) {", "\tConsole.print(a + b + 2);", "}", "if (isnt(exists b)) {",
                    "\treturn;", "}", "Console.print(b + 6);", "if (either(a == null, b == null)) {", "\treturn;", "}",
                    "Console.print(a + b + 1);", language=self.TESTS, target=self.TESTS_C, before=self.SOME)
        unchecked = "error E0119: this may have no value: check it with `!= null` first"
        for lines in (["i64? a = some(5);", "unless (exists a) {", "\tConsole.print(a);", "}"],
                      ["i64? a = some(5);", "if (either(exists a, true)) {", "\tConsole.print(a);", "}"],
                      ["i64? a = some(5);", "if (isnt(exists a)) {", "\tConsole.print(a);", "}"]):
            workspace = self.language(self.TESTS, self.TESTS_C)
            workspace.main(*lines, before=self.SOME)
            self.assertEqual(workspace.build().diagnostics, [f"Program.btrc:8:17: {unchecked}"])

    def test_a_wrong_test_is_refused(self):
        exists, unless = (f"\n{each.strip()}\n" for each in self.TESTS.split("\n\n")[:2])
        named = "@whenTrue and @whenFalse name one expression of the feature, which its pattern has before the parameters they are on"
        for expected, language in (
                ("'exists': @narrows names its parameters, and 'other' isn't one", exists.replace("(value)", "(other)")),
                ("'exists': @narrows goes on a feature whose parameters are expressions",
                 '\n@irreducible("exists name") @narrows(name)\nbool exists<T>(Variable<T> name);\n'),
                ("@narrows takes 1 values, and this has 0", exists.replace("(value)", "()")),
                ("'unless': @whenFalse names another of its parameters", unless.replace("@whenFalse(condition)", "@whenFalse(test)")),
                ("'play': @memberOf names another of its parameters or a type parameter",
                 '\n@irreducible("play object.method")\nR play<O : object, R>(O object, @memberOf(owner) Function<R> method);\n'),
                (f"'unless': {named}", unless.replace("bool condition, @whenFalse(condition)", "@whenFalse(then) bool condition,")),
                (f"'unless': {named}", unless.replace("@whenFalse(condition)", "@whenTrue(condition) @whenFalse(condition)")),
                (f"'choose': {named}", '\n@irreducible("choose (a, b) first second")\nStatement choose(bool a, bool b, '
                                       "@whenTrue(a) Block first, @whenTrue(b) Block second);\n"),
                ("'unless': @logic(conjunction) goes on a feature whose parameters are expressions",
                 unless.replace('then")', 'then") @logic(conjunction)')),
                ("'both': @logic(negation) goes on a feature whose parameters are one expression",
                 '\n@irreducible("both(a, b)") @logic(negation)\nbool both(bool a, bool b);\n'),
                ("'isnt': @compileError goes on a feature with @forbids or @coercion(narrowed), or on a @reducible in place of its "
                 "body",
                 '\n@irreducible("isnt(a)") @compileError("no")\nbool isnt(bool a);\n'),
                ("'isnt' is a @reducible with a body, or an @irreducible, a @coercion, an @assignTarget or a @synthesized feature "
                 "without one",
                 '\n@reducible("isnt(a)") @compileError("no")\nbool isnt(bool a) {\n\t!a\n}\n'),
                ("'orElse': it shares its pattern with 'or', so the two may differ only in the types of their parameters",
                 '\n@irreducible("a || b", precedence = 4)\nbool orElse<T : number>(T a, T b);\n')):
            with self.subTest(language):
                self.refused(f"language/btrc.btrd:{ADDED}: {expected}", language)
        self.refused(f"language/btrc.btrd:{ADDED + 1}: @whenTrue goes on `code` or `value`, not on `Variable`",
                     '\n@irreducible("exists name")\nbool exists<T>(@whenTrue(name) Variable<T> name);\n')

    def test_an_implicit_feature_can_be_for_a_narrowed_variable_only(self):
        # `some p` narrows a pair, and a narrowed pair is read as its first number. The feature's @compileError is the
        # message for a pair that isn't narrowed where a number is expected.
        narrowed = ('\n@irreducible("some pair", precedence = 14) @narrows(pair)\nbool some<T : number>(Pair<T> pair);\n'
                    '\n@coercion(narrowed) @compileError("check this pair with `some` first")\nT firstIn<T>(Pair<T> pair);\n')
        target = "".join(self.PAIR_C) + '\n@emit("{pair}.first != 0")\nirreducible some;\n\n@emit("{pair}.first")\nirreducible firstIn;\n'
        self.prints(["3", "4"], "pair of i32 p = pair(3, 4);", "if (some p) {", "\ti32 x = p;", "\tConsole.print(x);",
                    "\tConsole.print(p + 1);", "}", language=self.PAIR + narrowed, target=target)
        workspace = self.language(self.PAIR + narrowed, target)
        workspace.main("pair of i32 p = pair(3, 4);", "i32 x = p;")
        self.assertEqual(workspace.build().diagnostics,
                         ["Program.btrc:3:10: error E0119: check this pair with `some` first"])

    def test_a_shorthand_cant_run_a_narrowed_read_after_it_assigns_the_variable(self):
        # An expression is checked where the program wrote it. This body assigns to `target` before it runs
        # `value`, so `value` can't read the variable as narrowed.
        clear = ('\n@reducible("clear target then value;")\nStatement clearThen<T>(@lvalue Optional<T> target, '
                 "i64 value) {\n\t{\n\t\ttarget = null;\n\t\tConsole.print(value);\n\t}\n}\n")
        self.prints(["7", "false"], "i64? a = 5;", "clear a then 7;", "Console.print(a != null);", language=clear)
        workspace = self.language(clear)
        workspace.main("i64? a = 5;", "clear a then a + 1;")
        self.assertEqual(workspace.build().diagnostics, ["Program.btrc:3:15: error E0120: 'a' is assigned before this "
                                                         "runs, so it can't be read as checked here"])

    def test_a_statement_can_start_with_a_symbol(self):
        raised = ('\n@reducible("++ variable;")\nStatement raise<T : integer>(@lvalue T variable) {\n'
                  "\tvariable += 1;\n}\n")
        self.prints(["2"], "i32 x = 1;", "++ x;", "Console.print(x);", language=raised)

    def test_an_expression_after_code_can_use_what_the_code_declares(self):
        # The condition can read the variable that the statement just declared.
        workspace = self.prints(["2", "3"], "after i32 startValue = 2; when (startValue < 3) {",
                                "\tConsole.print(startValue);", "}", "Console.print(startValue + 1);",
                                language=self.AFTER[0], target=self.AFTER[1])
        self.assertIn("\tint32_t startValue = 2;\n\tif (startValue < 3) {\n", workspace.c("Hello.Program"))
        for lines, expected in [(("after i32 a = 2; when (a) {", "}"), "2:25: error E0103: expected bool, found i32"),
                                (("after i32 a = 2; when (b < 3) {", "\ti32 b = 1;", "}"),
                                 "2:25: error E0101: unknown name 'b'")]:
            workspace = self.language(*self.AFTER)
            workspace.main(*lines)
            self.assertEqual(workspace.build().diagnostics, [f"Program.btrc:{expected}"])

    def test_an_assignable_expression_after_code_is_checked_as_one_before_it(self):
        # `target` follows a statement in this feature's pattern, so it is checked after the statement.
        added = ('\n@irreducible("after first store target;")\nStatement storeAfter<T : integer>(Statement first, '
                 "@lvalue T target);\n", '\n@emit("{first}\\n{target} = 0;")\nirreducible storeAfter;\n')
        self.prints(["0"], "i32 b = 3;", "after i32 a = 1; store b;", "Console.print(b);", language=added[0],
                    target=added[1])
        for lines, expected in [(("after i32 a = 1; store a + 1;",),
                                 "2:27: error E0108: 'after' needs an expression that can be assigned to"),
                                (("const i32 b = 3;", "after i32 a = 1; store b;"),
                                 "3:25: error E0108: 'b' is a constant, so it can't be assigned")]:
            workspace = self.language(*added)
            workspace.main(*lines)
            self.assertEqual(workspace.build().diagnostics, [f"Program.btrc:{expected}"])

    def test_an_expression_after_code_can_decide_the_type_of_its_feature(self):
        # Only `value` says what T is, and `value` is checked after the statement before it.
        workspace = self.language('\n@irreducible("after first take value")\nT take<T>(Statement first, T value);\n',
                                  '\n@emit("{first} {value}")\nirreducible take;\n')
        workspace.main("i32 x = after i64 a = 1; take a;")
        self.assertEqual(workspace.build().diagnostics, ["Program.btrc:2:10: error E0103: expected i32, found i64"])

    def test_a_shorthand_can_take_a_function_and_its_arguments(self):
        # The body gets the function's name and the arguments as the program wrote them.
        negated = ('\n@reducible("negated function(arguments, ...)")\nR negated<R : signed>(Function<R> function, '
                   "Arguments arguments) {\n\t-function(arguments)\n}\n")
        workspace = self.prints(["-9", "-25"], "Console.print(negated square(3));", "i32 five = 5;",
                                "Console.print(negated square(five));", language=negated, before=GEOMETRY)
        c = workspace.c("Hello.Program")
        self.assertIn("int32_t call__1 = Hello__Geometry__square(3);\n", c)
        self.assertIn("(int32_t)((uint32_t)0 - (uint32_t)call__1)", c)
        for expected, line in (("4:24: error E0101: unknown name 'cube'", "Console.print(negated cube(3));"),
                               ("4:16: error E0103: 'square' takes 1 argument, not 2",
                                "Console.print(negated square(3, 4));"),
                               ("4:31: error E0103: expected i32, found bool", "Console.print(negated square(true));")):
            workspace = self.language(negated)
            workspace.main(line, before=GEOMETRY)
            self.assertEqual(workspace.build().diagnostics, [f"Program.btrc:{expected}"])

    LOUD = "i32 loud() {\n\tConsole.print(i32(100));\n\treturn 4;\n}\n\n"

    def test_a_shorthand_that_is_an_expression_can_read_an_expression_more_than_once(self):
        # The expression is still evaluated once: `loud` prints one line. What it returns is kept in a variable
        # of the body's, which the language's @synthesized(temporary) feature gives its value before the body runs. A
        # variable or a number needs no other variable: it is written at each place.
        twice = '\n@reducible("twice a", precedence = 14)\nT twice<T : integer>(T a) {\n\ta + a\n}\n'
        workspace = self.prints(["100", "8", "6", "10"], "Console.print(twice loud());", "i32 x = 3;",
                                "Console.print(twice x);", "i32 ten = twice 5;", "Console.print(ten);", language=twice,
                                before=self.LOUD)
        c = workspace.c("Hello.Program")
        self.assertIn("\tint32_t call__1 = Hello__Program__loud();\n", c)
        self.assertRegex(c, r"\tint32_t (a\w*) = call__1;\n\t\w+\(\(int32_t\)\(\(uint32_t\)\1 \+ \(uint32_t\)\1\)\);\n")
        self.assertIn("(int32_t)((uint32_t)x + (uint32_t)x)", c)
        self.assertIn("\tint32_t ten = (int32_t)((uint32_t)5 + (uint32_t)5);\n", c)
        # A number through such a shorthand still gets its type from its context, which must be one the
        # shorthand is declared for.
        workspace = self.language(twice)
        workspace.main("f64 x = twice 5;")
        self.assertEqual(workspace.build().diagnostics, ["Program.btrc:2:10: error E0103: expected f64, found an integer"])

    def test_an_expression_that_a_body_reads_where_code_doesnt_always_run_is_evaluated_first(self):
        # `a` is under the conditional's @whenFalse, and the shorthand doesn't say that it runs only sometimes.
        # So it runs every time, before the body: `loud` prints its line though the result is 0.
        unless = '\n@reducible("a unless b", precedence = 2)\nT unless<T : integer>(T a, bool b) {\n\tb ? 0 : a\n}\n'
        self.prints(["100", "0", "100", "4"], "Console.print(loud() unless true);", "Console.print(loud() unless false);",
                    language=unless, before=self.LOUD)
        # With @whenFalse on its own parameter, the shorthand says that `a` runs only where `b` is false.
        guarded = unless.replace("T unless<T : integer>(T a, bool b)", "T unless<T : integer>(@whenFalse(b) T a, bool b)")
        self.refused(f"language/btrc.btrd:{ADDED}: 'unless': @whenTrue and @whenFalse name one expression of the feature, which its "
                     "pattern has before the parameters they are on", guarded)

    def test_a_temporary_feature_is_one_variable_one_value_and_one_result(self):
        for expected, added in (
                ("'hold': a language has one @synthesized(temporary) feature, and an @lvalue feature that reads a "
                 "variable",
                 "\n@synthesized(temporary)\nT hold<T, V>(Variable<V> name, V value, T result);\n"),
                ("'hold': a @synthesized(temporary) feature is `T name<T, V>(Variable<V> name, V value, T result)`",
                 "\n@synthesized(temporary)\nT hold<T>(T value);\n"),
                ("'hold': a @synthesized(temporary) feature is `T name<T, V>(Variable<V> name, V value, T result)`",
                 "\n@synthesized(temporary)\nV hold<T, V>(Variable<V> name, V value, T result);\n"),
                ("'hold' is a @reducible with a body, or an @irreducible, a @coercion, an @assignTarget or a @synthesized feature "
                 "without one",
                 '\n@synthesized(temporary) @irreducible("hold value")\nT hold<T>(T value);\n')):
            with self.subTest(added):
                self.refused(f"language/btrc.btrd:{ADDED}: {expected}", added)

    def test_an_error_that_only_an_instance_of_a_generic_function_has_is_reported(self):
        # Two overloads that both fit an i32, where only one fits every type T can be.
        twin = ('\n@irreducible("twin a", precedence = 14)\nT twinNumber<T : number>(T a);\n'
                '\n@irreducible("twin a", precedence = 14)\nT twinInteger<T : integer>(T a);\n')
        workspace = self.language(twin, '\n@emit("{a}")\nirreducible twinNumber;\n\n@emit("{a}")\nirreducible twinInteger;\n')
        workspace.main("i32 one = 1;", "Console.print(same(one));",
                       before="T same<T : number>(T a) {\n\treturn twin a;\n}\n\n")
        self.assertEqual(workspace.build().diagnostics, [
            "Program.btrc:7:16: error E0107: 'same' can't be used with 'i32': "
            "'twin' is ambiguous here: more than one declaration matches (Program.btrc:2)"])

    def test_a_core_feature_can_put_a_line_before_its_statement_and_one_after_it(self):
        # `after` is also written where the statement returns from the function.
        mark = ('\n@irreducible("mark value", precedence = 14)\nT mark<T : integer>(T value);\n',
                '\n@emit("{value}", before = "puts(\\"before\\");", after = "puts(\\"after\\");") '
                '@include("stdio.h")\nirreducible mark;\n')
        same = "i32 same(i32 x) {\n\treturn mark x;\n}\n\n"
        workspace = self.prints(["before", "5", "after", "before", "after", "6"], "i32 five = 5;",
                                "Console.print(mark five);", "Console.print(same(6));", language=mark[0], target=mark[1],
                                before=same)
        self.assertIn("\tputs(\"before\");\n\t{\n\t\tint32_t value__return = x;\n\t\tputs(\"after\");\n"
                      "\t\treturn value__return;\n\t}\n", workspace.c("Hello.Program"))

    def test_a_shorthand_that_uses_itself_with_the_same_types_is_reported(self):
        # A body can use its own shorthand with other types. With the same types it would never end. Which
        # overload a body's code means depends on the types, so this is found where a program uses the shorthand.
        again = '\n@reducible("again block")\nStatement again(Block block) {\n\tagain block\n}\n'
        ping = ('\n@reducible("ping block")\nStatement ping(Block block) {\n\tpong block\n}\n'
                '\n@reducible("pong block")\nStatement pong(Block block) {\n\tping block\n}\n')
        for name, language in (("again", again), ("ping", ping)):
            workspace = self.language(language)
            workspace.main(f"{name} {{", "}")
            self.assertEqual(workspace.build().diagnostics, [
                f"Program.btrc:2:2: error E0003: '{name}' is recursive: its body uses it with the same types, in the "
                f"body of '{'pong' if name == 'ping' else name}'" + ", in the body of 'ping'" * (name == "ping")])

    def test_a_shorthand_with_an_error_is_an_overload_that_no_program_may_use(self):
        # Adding two bools fits no overload of `+` but this one, so the program gets its message: the first
        # one where the left side is a variable, and the second one for any other expression.
        added = ('\n@reducible("a + b", precedence = 12)\n@compileError("a bool isn\'t a number: is this the wrong variable?", '
                 '"a bool isn\'t a number")\nbool addBools(bool a, bool b);\n')
        for expected, lines in (("3:20: error E0121: a bool isn't a number: is this the wrong variable?",
                                 ["bool yes = true;", "Console.print(yes + true);"]),
                                ("2:21: error E0121: a bool isn't a number", ["Console.print(true + true);"])):
            workspace = self.language(added)
            workspace.main(*lines)
            self.assertEqual(workspace.build().diagnostics, [f"Program.btrc:{expected}"])
        # Numbers still add: the overload for them fits, and it converts nothing.
        self.prints(["3"], "i32 one = 1;", "Console.print(one + 2);", language=added)
        # The error is at the program's own code, also where a shorthand's body is what uses the overload.
        both = added + '\n@reducible("both(a, b)")\nbool both(bool a, bool b) {\n\ta + b\n}\n'
        workspace = self.language(both)
        workspace.main("Console.print(both(true, false));")
        self.assertEqual(workspace.build().diagnostics, ["Program.btrc:2:16: error E0121: a bool isn't a number"])
        # It has no template, since it never reaches the code generator.
        self.refused(f"targets/c.btrd:{ADDED_C}: c has a template for 'addBools', which the language doesn't declare", added,
                     '\n@emit("{a} + {b}")\nirreducible addBools;\n')

    def test_a_wrong_use_of_a_shorthands_value_is_the_programs_error(self):
        # The body of `==` is fine. The program uses its value where an i64 is expected.
        workspace = self.language()
        workspace.main("i64? a = 5;", "i64 x = a == null;")
        self.assertEqual(workspace.build().diagnostics, ["Program.btrc:3:12: error E0103: expected i64, found bool"])

    def test_an_error_in_a_shorthands_body_is_reported_where_the_shorthand_is_used(self):
        # This one's signature takes any integer variable, and its body then assigns a bool to it.
        workspace = self.language('\n@reducible("reset variable;")\nStatement reset<T : integer>(@lvalue T variable) '
                                  "{\n\tvariable = true;\n}\n")
        workspace.main("i32 x = 1;", "reset x;")
        self.assertEqual(workspace.build().diagnostics,
                         ["Program.btrc:3:2: error E0106: no '=' takes (i32, bool), in the body of 'reset'"])

    def test_editing_a_shorthand_checks_its_uses_again(self):
        workspace = Workspace(self)
        language = workspace.own_language() / "language" / "btrc.btrd"
        self.assertEqual(workspace.build().diagnostics, [])
        language.write_text(language.read_text().replace("left = left + value\n", "left = value + left\n"))
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertIn("check Hello.Geometry.sumOfSquares", result.ran())
        self.assertEqual(workspace.output(result), HELLO)

    def test_a_core_feature_can_have_a_template_for_some_types(self):
        self.prints(["3", "3.5", "127"], "i32 a = 7;", "f64 b = 7.0;", "u8 c = 255;", "Console.print(halve a);",
                    "Console.print(halve b);", "Console.print(halve c);", language=self.HALVE, target="".join(self.HALVE_C))
        self.refused(f"targets/c.btrd:{ADDED_C}: every template of 'halve' has a @when, and one must be for the rest",
                     self.HALVE, self.HALVE_C[0])
        for wrong in ("S, floating", "T, half"):
            self.refused(f"targets/c.btrd:{ADDED_C}: @when names a type parameter of 'halve', then types and categories",
                         self.HALVE, self.HALVE_C[0].replace("T, floating", wrong) + self.HALVE_C[1])
        self.refused(f"targets/c.btrd:{ADDED_C}: @when goes on a template of an irreducible feature or of a generic type, and 'i32' "
                     "is neither", target='\n@when(T, floating) @emit("int")\ntype i32;\n')
        # `referenceCounted` there is for the types whose values are reference counted: an object, or an optional one.
        counted = '\n@when(T, referenceCounted) @emit("true")\nirreducible counted;\n\n@emit("false")\nirreducible counted;\n'
        self.prints(["true", "false", "true", "false", "1"], "Counter c = Counter(1);", "i32 n = 1;", "Counter? o = c;",
                    "i32? m = n;", "Console.print(counted c);", "Console.print(counted n);", "Console.print(counted o);",
                    "Console.print(counted m);", language='\n@irreducible("counted a", precedence = 14)\nbool counted<T>(T a);\n',
                    target=counted, before=COUNTERS, corpus="Objects")

    def test_a_helper_is_code_that_templates_share(self):
        # Both features use the helper, and one of them through a helper that uses it. A file that
        # uses any of them has the helper's lines once, before the lines of the helper that uses it.
        language = ('\n@irreducible("floor a", precedence = 14)\ni32 floor(i32 a);\n'
                    '\n@irreducible("twice a", precedence = 14)\ni32 twice(i32 a);\n')
        least = ('\n@emit("atLeastZero", helpers = "static inline int32_t atLeastZero(int32_t a) {{\\n'
                 '\\treturn a < 0 ? 0 : a;\\n}}")\n@include("stdint.h")\nhelper least;\n')
        double = ('\n@emit("doubled", helpers = "static inline int32_t doubled(int32_t a) {{\\n'
                  '\\treturn 2 * {helper.least}(a);\\n}}")\nhelper double;\n')
        cores = '\n@emit("{helper.least}({a})")\nirreducible floor;\n\n@emit("{helper.double}({a})")\nirreducible twice;\n'
        workspace = self.prints(["0", "4", "8", "0"], "i32 low = -3;", "Console.print(floor low);",
                                "Console.print(floor 4);", "Console.print(twice 4);", "Console.print(twice low);",
                                language=language, target=least + double + cores)
        c = workspace.c("Hello.Program")
        self.assertEqual(c.count("static inline int32_t atLeastZero(int32_t a) {\n"), 1)
        self.assertEqual(c.count("static inline int32_t doubled(int32_t a) {\n"), 1)
        self.assertLess(c.index("int32_t atLeastZero"), c.index("int32_t doubled"))
        # A helper uses the helpers before it in the file, and has no parameters and one template.
        self.refused(f"targets/c.btrd:{ADDED_C}: there's no helper 'least' before 'double'", language, double + least + cores)
        self.refused(f"targets/c.btrd:{ADDED_C}: there's no helper 'most' before 'floor'", language,
                     cores.replace("helper.least", "helper.most") + least + double)
        self.refused(f"targets/c.btrd:{ADDED_C}: 'least' has no parameter or type parameter 'a'", language,
                     least.replace('"atLeastZero"', '"atLeastZero({a})"'))
        self.refused(f"targets/c.btrd:{ADDED_C + 4}: c already has a template for 'least'", language, least + least)
        self.refused(f"targets/c.btrd:{ADDED_C}: @when names a type parameter of 'least', then types and categories",
                     language, least.replace("\n@emit", "\n@when(T, floating) @emit", 1))

    def test_an_implicit_feature_converts_an_expression_to_the_type_that_is_expected(self):
        self.prints(["1", "2"], "i32 x = true;", "Console.print(x);", "Console.print(x + x);",
                    language="\n@coercion" + self.COUNT[0], target=self.COUNT[1])
        # With `lossless`, only between number types where no value is lost, and bool is no number.
        workspace = self.language("\n@coercion(lossless)" + self.COUNT[0], self.COUNT[1])
        workspace.main("i32 x = true;")
        self.assertEqual(workspace.build().diagnostics, ["Program.btrc:2:10: error E0103: expected i32, found bool"])
        self.refused(f"language/btrc.btrd:{ADDED}: @coercion has no word `exact`", "\n@coercion(exact)" + self.COUNT[0])
        self.refused(f"language/btrc.btrd:{ADDED}: 'count': a @coercion feature is an expression made from one expression",
                     "\n@coercion\ni32 count(bool value, bool other);\n")
        self.refused(f"language/btrc.btrd:{ADDED}: 'count' is a @reducible with a body, or an @irreducible, a @coercion, an @assignTarget "
                     "or a @synthesized feature without one", '\n@coercion @irreducible("count value")' + self.COUNT[0])

    def test_an_operator_can_be_right_associative(self):
        implies = '\n@irreducible("a => b", precedence = 2, right)\nbool implies(bool a, bool b);\n'
        self.prints(["true", "false"], "Console.print(false => false => false);",
                    "Console.print((false => false) => false);", language=implies,
                    target='\n@emit("!{a} || {b}")\nirreducible implies;\n')
        self.refused(f"language/btrc.btrd:{ADDED}: @irreducible has no word `left`", implies.replace("right", "left"))

    def test_a_feature_can_take_one_expression_where_another_takes_several(self):
        # `i32(true)` has the pattern of a call. This overload fits it because it has exactly one argument.
        added = ('\n@irreducible("type(value)")\nT fromBool<T : integer>(TypeName<T> type, bool value);\n',
                 '\n@emit("({T}){value}")\nirreducible fromBool;\n')
        self.prints(["1", "2"], "Console.print(i32(true));", "Console.print(i32(false) + 2);", language=added[0],
                    target=added[1])
        workspace = self.language(*added)
        workspace.main("Console.print(i32(true, false));")
        self.assertEqual(workspace.build().diagnostics, ["Program.btrc:2:16: error E0106: no 'i32' takes (bool, bool)"])

    def test_what_the_compiler_doesnt_declare_is_refused(self):
        self.refused(f"language/btrc.btrd:{ADDED}: there's no annotation @fast", '\n@fast @irreducible("hurry;")\nStatement hurry();\n')
        self.refused(f"language/btrc.btrd:{ADDED + 1}: @scope goes on `code` or `feature`, not on `value`",
                     '\n@irreducible("keep value;")\nStatement keep(@scope bool value);\n')
        self.refused(f"language/btrc.btrd:{ADDED}: @entry takes 0 values, and this has 1",
                     '\n@irreducible("keep value;") @entry(1)\nStatement keep(bool value);\n')
        self.refused(f"language/btrc.btrd:{ADDED}: 'keep': the node of 'value' is no node, type or type parameter",
                     '\n@irreducible("keep value;")\nStatement keep(Widget value);\n')
        self.refused(f"language/btrc.btrd:{ADDED}: 'keep': its result, Widget, is no node, type or type parameter",
                     '\n@irreducible("keep value;")\nWidget keep(bool value);\n')
        self.refused(f"language/btrc.btrd:{ADDED}: a language's files don't declare a `package`", "\npackage Hello ;\n")
        self.refused(f"language/btrc.btrd:{ADDED}: @range takes two numbers, and @precision a whole number",
                     "\n@is(value) @range(0, 1) @precision(1.5)\ntype half;\n")

    def test_a_program_can_leave_out_a_part_of_a_pattern(self):
        # `rest` repeats, and `second` is one or none: a parameter in such a part has no value where it is left out.
        added = ('\n@irreducible("summed(first [[plus rest, ...]])")\ni32 summed(i32 first, i32 rest);\n'
                 '\n@irreducible("pick(first [[or second]] [[times scale]])")\ni32 pick(i32 first, i32 second, i32 scale);\n',
                 '\n@emit("({first}{rest+: + })")\nirreducible summed;\n'
                 '\n@emit("({first}{second+: + }){scale+: * }")\nirreducible pick;\n')
        workspace = self.prints(["1", "6", "1", "3", "4", "12"], "Console.print(summed(1));",
                                "Console.print(summed(1 plus 2, 3));", "Console.print(pick(1));",
                                "Console.print(pick(1 or 2));", "Console.print(pick(1 times 4));",
                                "Console.print(pick(1 or 2 times 4));", language=added[0], target=added[1])
        self.assertIn("\tbtrc__print__int32_t__((1 + 2) * 4);\n", workspace.c("Hello.Program"))
        for line, expected in (("Console.print(pick(1 or 2 or 3));", "28: error E0001: expected ')' or 'times', found 'or'"),
                               ("Console.print(pick(1 times 4 or 2));", "31: error E0001: expected ')', found 'or'"),
                               ("Console.print(pick(1 or true));", "16: error E0106: no 'pick' takes (a number, bool)")):
            workspace.main(line)
            self.assertEqual(workspace.build().diagnostics, [f"Program.btrc:2:{expected}"])
        wrong = "`[[` and `]]` go around a part of the pattern that a program can leave out, and not inside one another"
        for expected, pattern in ((f"'pick': {wrong}", "pick(first [[or [[second]] ]])"),
                                  (f"'pick': {wrong}", "pick(first [[]] second)"),
                                  (f"'pick': {wrong}", "pick(first ]] second)"),
                                  ("'pick': `[[` has no `]]`", "pick(first [[or second)")):
            self.refused(f"language/btrc.btrd:{ADDED}: {expected}", f'\n@irreducible("{pattern}")\ni32 pick(i32 first, i32 second);\n')
        # Overloads of one pattern can leave out different parts: `pick(first)` is `pick` with no `second`, or `pickWide`.
        self.prints(["1", "3", "10"], "i32 small = 1;", "i64 wide = 5;", "Console.print(pick(small));",
                    "Console.print(pick(small or 2));", "Console.print(pick(wide));",
                    language='\n@irreducible("pick(first [[or second]])")\ni32 pick(i32 first, i32 second);\n'
                             '\n@irreducible("pick(first)")\ni64 pickWide(i64 first);\n',
                    target='\n@emit("({first}{second+: + })")\nirreducible pick;\n\n@emit("({first} * 2)")\nirreducible pickWide;\n')
        # What they write is the same, but for the types.
        self.refused(f"language/btrc.btrd:{ADDED + 3}: 'pickPlace': it shares its pattern with 'pick', so the two may differ only "
                     "in the types of their parameters", '\n@irreducible("pick(first [[or second]])")\ni32 pick(i32 first, '
                     'i32 second);\n\n@irreducible("pick(first)")\ni32 pickPlace(@lvalue i32 first);\n')

    def test_a_feature_can_take_the_type_arguments_of_a_call(self):
        # A shorthand passes them on to the call in its body, and a feature can write them its own way.
        first = "T first<T>(T a, T b) {\n\treturn a;\n}\n\n"
        added = ('\n@reducible("apply function[[<typeArguments, ...>]] to (arguments, ...)")\n'
                 'R apply<R>(Function<R> function, TypeArguments typeArguments, Arguments arguments) {\n'
                 '\tfunction<typeArguments>(arguments)\n}\n'
                 '\n@irreducible("make function[[of typeArguments, ...]] with (arguments, ...)")\n'
                 'R make<R>(Function<R> function, TypeArguments typeArguments, Arguments arguments);\n',
                 '\n@emit("{function}({arguments:, })")\nirreducible make;\n')
        workspace = self.prints(["3", "3", "1.5", "3", "2.5"], "i64 n = 3;", "Console.print(apply first<i64> to (n, 4));",
                                "Console.print(apply first to (n, 4));",
                                "Console.print(apply first<f64> to (1, 2) + 0.5);",
                                "Console.print(make first with (n, 4));",
                                "Console.print(make first of f64 with (2, 3) + 0.5);", before=first,
                                language=added[0], target=added[1])
        for line, expected in (("Console.print(make first of i64, bool with (n, 4));",
                                "30: error E0103: 'first' takes 1 type argument, not 2"),
                               ("Console.print(apply first<bool> to (n, 4));", "38: error E0103: expected bool, found i64")):
            workspace.main("i64 n = 3;", line, before=first)
            self.assertEqual(workspace.build().diagnostics, [f"Program.btrc:7:{expected}"])
        # The types are for a function, which the feature names first, and a program can write any number of them.
        wrong = "`TypeArguments` repeats, as `types, ...` does, and comes after the `Function` parameter that names the " \
                "function they are for"
        for pattern, make in (("make<types, ...>(arguments, ...)", "i32 make(TypeArguments types, Arguments arguments);"),
                              ("make<types, ...> function", "R make<R>(TypeArguments types, Function<R> function);"),
                              ("make function<types>", "R make<R>(Function<R> function, TypeArguments types);")):
            self.refused(f"language/btrc.btrd:{ADDED}: 'make': {wrong}", f'\n@irreducible("{pattern}")\n{make}\n')
        self.refused(f"language/btrc.btrd:{ADDED}: 'apply': its body must use 'types' once, and uses it 0 times",
                     '\n@reducible("apply function<types, ...>(arguments, ...)")\nR apply<R>(Function<R> function, '
                     'TypeArguments types, Arguments arguments) {\n\tfunction(arguments)\n}\n')

    def test_a_value_computed_from_several_fields_can_be_stored(self):
        self.prints(["2", "4"], "Counter c = Counter(4);", "i32 n = howMany(c, step, step);", "Console.print(n);",
                    language='\n@irreducible("howMany(obj, fields, ...)")\n'
                             'i32 howMany<O : object>(O obj, @memberOf(obj) Field<i32> fields, @count(fields) Number n);\n',
                    target='\n@emit("{n}")\nirreducible howMany;\n', before=COUNTERS, corpus="Objects")

    def test_a_type_or_a_name_can_repeat_or_be_left_out(self):
        # Each of several is checked the way one is: here every type is T, and every field is a field of the object.
        added = ('\n@irreducible("first(types, ...)")\ni32 first<T : integer>(Type<T> types);\n'
                 '\n@irreducible("sum(object [[with fields, ...]])")\n'
                 'T sum<O : object, T : integer>(O object, @memberOf(object) Field<T> fields);\n',
                 '\n@emit("(int32_t)({types:)(})1")\nirreducible first;\n'
                 '\n@emit("((void){object}, ({T})sizeof(\\"{fields:_}\\"))")\nirreducible sum;\n')  # the length of the names
        workspace = self.prints(["1", "10", "1", "4"], "Console.print(first(i64, i64));", "Counter c = Counter(4);",
                                "Console.print(sum(c with step, step));", "i32 none = sum(c);",
                                "Console.print(none);", language=added[0], target=added[1], before=COUNTERS,
                                corpus="Objects")
        for line, expected in (("first(i64, i32)", "27: error E0103: expected i64, found i32"),
                               ("first(Counter, i64)", "22: error E0103: expected an integer, found Counter"),
                               ("first(i64, Widget)", "27: error E0102: unknown type 'Widget'"),
                               ("sum(Counter(4) with step, z)", "42: error E0101: 'Counter' has no member 'z'"),
                               ("sum(Counter(4) with count)", "36: error E0115: 'count' is private to 'Counter'")):
            workspace.main(f"Console.print({line});", before=COUNTERS)
            self.assertEqual(workspace.build().diagnostics, [f"Program.btrc:4:{expected}"])
        once = "is one name, so its pattern has it once and not in a part that a program can leave out"
        for expected, language in (
                (f"'show': 'names' {once}", '@irreducible("show names, ...;")\nStatement show<T>(Variable<T> names);'),
                (f"'show': 'name' {once}", '@irreducible("show [[name]];")\nStatement show<T>(Variable<T> name);'),
                (f"'run': 'functions' {once}", '@irreducible("run functions, ...;")\nStatement run<R>(Function<R> functions);'),
                (f"'both': 'names' {once}", '@irreducible("type names, ...;")\nStatement both<T>(Type<T> type, @declares '
                                            'Variable<T> names);'),
                (f"'spell': 'letters' {once}", '@irreducible("spell letters ...")\ni32 spell(Character letters);')):
            self.refused(f"language/btrc.btrd:{ADDED}: {expected}", f"\n{language}\n")

    ACCESS = ('\n@irreducible("hidden member") @private\nMember hiddenMember(Member member);\n'
              '\n@irreducible("show member") @public\nMember openMember(Member member);\n',
              '\n@emit("{member}")\nirreducible hiddenMember;\n\n@emit("{member}")\nirreducible openMember;\n')
    OPEN = ("class Open {\n\thidden i32 n = 1;\n\tshow i32 m = 2;\n\n\tshow i32 sum() {\n\t\treturn self.n + self.m;\n"
            "\t}\n}\n\n")

    def test_a_feature_can_say_who_can_use_what_its_code_declares(self):
        workspace = self.prints(["5"], "Console.print(Open().sum() + Open().m);", language=self.ACCESS[0],
                                target=self.ACCESS[1], before=self.OPEN)
        for before, line, expected in (
                (self.OPEN, "Console.print(Open().n);", "11:23: error E0115: 'n' is private to 'Open'"),
                (self.OPEN.replace("show i32 m", "show hidden i32 m"), "Console.print(true);",
                 "3:7: error E0122: a declaration says once who can use it, and 'hidden' says it again")):
            workspace.main(line, before=before)
            self.assertEqual(workspace.build().diagnostics, [f"Program.btrc:{expected}"])
        one = "a feature has one of @public and @private, for what its code declares"
        self.refused(f"language/btrc.btrd:{ADDED}: 'both': {one}", '\n@irreducible("both member") @public @private\n'
                                                           'Member both(Member member);\n')
        self.refused(f"language/btrc.btrd:{ADDED}: 'loud': {one}", '\n@irreducible("loud a", precedence = 14) @public\n'
                                                           'bool loud(bool a);\n')

    SUPPLIED = ('\n@irreducible("supplied result name(parameters, ...);") @native\n'
                "Declaration supplied<R>(Type<R> result, @declares Function<R> name, Parameter parameters);\n"
                "\n/// A place in a file.\n@is(address) @native\ntype Place<T>;\n",
                '\n@emit("")\nirreducible supplied;\n\n@emit("{T} *")\ntype Place;\n'
                '\n@emit("{n} * 2")\nnative Hello.Program.twice;\n')

    def test_a_feature_can_declare_a_function_that_the_target_supplies(self):
        workspace = self.language(*self.SUPPLIED)
        workspace.write("btrc.toml", manifest("Hello", native=True))
        workspace.main("Place<i64>? place = null;", "Console.print(twice(4) + 1);", "Console.print(place == null);",
                       before="supplied i64 twice(i64 n);\n\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["9", "true"])
        # A call is the target's template for the function, and the function itself is no code.
        self.assertIn("(int64_t)((uint64_t)(4 * 2) + (uint64_t)1)", workspace.c("Hello.Program"))
        self.assertNotIn("twice", workspace.c("Hello.Program"))
        # Only a package with `native = true` can declare one, or name a type that is for such packages.
        only = "error E0123: only a package with `native = true` can"
        workspace.write("btrc.toml", manifest("Hello"))
        self.assertEqual(workspace.build().diagnostics, [
            f"Program.btrc:1:1: {only} declare a function with 'supplied'", f"Program.btrc:4:2: {only} name 'Place'"])
        one = "a @native feature declares a function, and has no @body, or wraps a declaration"
        self.refused(f"language/btrc.btrd:{ADDED}: 'supplied': {one}", '\n@irreducible("supplied result name() body") @native\n'
                     "Declaration supplied<R>(Type<R> result, @declares Function<R> name, @body Block body);\n")
        self.refused(f"language/btrc.btrd:{ADDED}: 'supplied': {one}", '\n@irreducible("supplied a;") @native\nStatement supplied(bool a);\n')
        self.refused(f"language/btrc.btrd:{ADDED}: @native takes 0 values, and this has 1",
                     '\n@irreducible("supplied a;") @native(1)\nStatement supplied(bool a);\n')
        self.refused(f"language/btrc.btrd:{ADDED + 1}: @native goes on `feature` or `type`, not on `value`",
                     '\n@irreducible("supplied a;")\nStatement supplied(@native bool a);\n')
        self.refused(f"targets/c.btrd:{ADDED_C}: @native goes on `feature` or `type`, not on `template`",
                     target='\n@native @emit("{n} * 2")\nnative Hello.Program.twice;\n')

    USE = ('\n@irreducible("use prefix:(modules, ...);")\nDeclaration use(Module prefix, @inside(prefix) Module modules);\n'
           '\n@irreducible("uses modules, ...;")\nDeclaration uses(Module modules);\n',
           '\n@emit("")\nirreducible use;\n\n@emit("")\nirreducible uses;\n')

    def test_the_name_of_a_module_can_be_inside_the_name_of_another(self):
        self.prints(["14"], "Console.print(sumOfSquares(3));", language=self.USE[0], target=self.USE[1],
                    before="use Hello:(Geometry);\n\n")
        workspace = self.prints(["14"], "Console.print(sumOfSquares(3));", language=self.USE[0], target=self.USE[1],
                                before="uses Hello.Geometry;\n\n")
        # The module that the others are inside is no module itself.
        workspace.main("Console.print(true);", before="use Hello:(Geometry, Missing);\nuses Hello;\n\n")
        self.assertEqual(workspace.build().diagnostics, ["Program.btrc:1:22: error E0112: there's no module 'Hello.Missing'",
                                                         "Program.btrc:2:6: error E0112: there's no module 'Hello'"])
        named = "@inside names another of its parameters, a `Module`"
        for expected, declared in (
                (f"language/btrc.btrd:{ADDED}: 'use': {named}", "Module prefix, @inside(other) Module modules"),
                (f"language/btrc.btrd:{ADDED}: 'use': {named}", "Module prefix, @inside(modules) Module modules"),
                (f"language/btrc.btrd:{ADDED + 1}: @inside takes 1 values, and this has 0", "Module prefix, @inside Module modules")):
            self.refused(expected, f'\n@irreducible("use prefix:(modules, ...);")\nDeclaration use({declared});\n')
        self.refused(f"language/btrc.btrd:{ADDED + 1}: @inside goes on `Module`, not on `value`",
                     '\n@irreducible("keep a in b;")\nStatement keep(bool a, @inside(a) bool b);\n')
        self.refused(f"language/btrc.btrd:{ADDED}: 'keep': {named}",
                     '\n@irreducible("keep a in b;")\nDeclaration keep(bool a, @inside(a) Module b);\n')

    def test_a_feature_can_declare_a_function_that_replaces_the_parents(self):
        # A second way to write a method that replaces the parent's, and to call the parent's from it.
        self.prints(["7"], "Animal animal = Dog();", "Console.print(animal.legs());", language=self.REPLACE,
                    target=self.REPLACE_C,
                    before="class Animal {\n\tpublic i64 legs() {\n\t\treturn 4;\n\t}\n}\n\n"
                           "class Dog extends Animal {\n\tpublic replace i64 legs() {\n\t\treturn parent.legs() + 3;\n\t}\n}\n\n")
        object = "is for a function that is called on an object, so the feature has a parameter for that object"
        late = '\n@irreducible("late result name(parameters, ...) { body ... }")\nMember late'
        for expected, added in (
                (f"'replaceMethod': @overrides {object}", self.REPLACE.replace("<O : object, R>(@self O self, ", "<R>(")),
                ("'replaceMember': @overrides goes on a feature that declares a function",
                 '\n@irreducible("replace member") @overrides\nMember replaceMember<O : object>(@self O self, Member member);\n'),
                (f"'callObjects': @super {object}",
                 '\n@irreducible("object parent.method(arguments, ...)", precedence = 15)\nR callObjects<O : object, R>(O object, '
                 "@memberOf(O) @super Function<R> method, Arguments arguments);\n"),
                (f"'late': @virtual {object}", f"{late}<R>(Type<R> result, @declares Function<R> name, Parameter parameters, "
                                               "@body Statement body, @virtual Number place);\n"),
                ("'late': @virtual goes on a feature that declares a function",
                 '\n@irreducible("late member")\nMember late<O : object>(@self O self, Member member, @virtual Number place);\n')):
            with self.subTest(added):
                self.refused(f"language/btrc.btrd:{ADDED}: {expected}", added)

    def test_a_feature_says_what_the_types_it_declares_are(self):
        # @is: every class is then a shape too, which a type parameter can ask for.
        sides = '\n@irreducible("sides value", precedence = 14)\ni64 sides<T : shape>(T value);\n'
        workspace = self.language(sides, '\n@emit("({value} != NULL ? 4 : 0)")\nirreducible sides;\n')
        file = workspace.language / "language" / "btrc.btrd"
        file.write_text(file.read_text().replace("@is(class)", "@is(class, shape)"))
        workspace.main("Note note = Note();", "i64 n = sides note;", "Console.print(n);", before="class Note {\n}\n\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["4"])
        workspace.main("i64 five = 5;", "i64 n = sides five;", "Console.print(n);")
        self.assertEqual(workspace.build().diagnostics, ["Program.btrc:3:10: error E0106: no 'sides' takes (i64)"])
        self.refused(f"language/btrc.btrd:{ADDED}: 'sides': no type is a shape", sides)
        self.refused(f"language/btrc.btrd:{ADDED}: 'loud': @is goes on a feature that declares a type",
                     '\n@irreducible("loud a", precedence = 14) @is(shape)\nbool loud(bool a);\n')
        # @abstract: a type that is declared through the feature has no objects of its own.
        partial = '\n@irreducible("partial declaration") @abstract\nDeclaration partialDeclaration(Declaration declaration);\n'
        target = '\n@emit("{declaration}")\nirreducible partialDeclaration;\n'
        clip = "partial class Clip {\n\tpublic i64 plays = 2;\n}\n\nclass Song extends Clip {\n}\n\n"
        self.prints(["2"], "Clip clip = Song();", "Console.print(clip.plays);", language=partial, target=target, before=clip)
        workspace = self.language(partial, target)
        workspace.main("Clip clip = Clip();", before=clip)
        self.assertEqual(workspace.build().diagnostics, [
            "Program.btrc:9:14: error E0125: 'Clip' has no objects of its own: only a type that extends it has"])
        # @extends and @implements are for where a type is declared.
        self.refused(f"language/btrc.btrd:{ADDED}: 'like': @extends goes on a feature that declares a type, or on one of a node "
                     "that such a feature takes",
                     '\n@irreducible("like type value", precedence = 14)\nbool like<T : class>(@extends Type<T> type, bool value);\n')

    def test_a_default_feature_is_the_code_that_a_program_leaves_out(self):
        language = ('\n/// What a count ends with.\nnode Tail;\n\n@irreducible("finally(values, ...);") @default\n'
                    'Tail tail(i64 values);\n\n@irreducible("tally { [[tail]] }")\nStatement count(Tail tail);\n')
        target = ('\n@emit("printf(\\"%d\\\\n\\", (int)(0{values+: + }));") @include("stdio.h")\nirreducible tail;\n'
                  '\n@emit("{tail}")\nirreducible count;\n')
        self.prints(["0", "3"], "tally { }", "i64 one = 1;", "tally { finally(one, 2); }", language=language, target=target)
        nothing = "a @default feature is an @irreducible feature that a program can write with nothing in it: each parameter in " \
                  "its pattern repeats"
        self.refused(f"language/btrc.btrd:{ADDED}: 'tail': {nothing}", '\n@irreducible("finally(value);") @default\nStatement tail(i64 value);\n')
        self.refused(f"language/btrc.btrd:{ADDED}: 'tail': {nothing}",
                     '\n@reducible("finally(values, ...);") @default\nStatement tail(i64 values) {\n\t{\n\t}\n}\n')
        self.refused(f"language/btrc.btrd:{ADDED}: 'callAgain': a node has one @default feature, and 'callParent' is one",
                     '\n@irreducible("again(arguments, ...);") @default\nParentCall callAgain<O : object, P : class>(@self O self, '
                     "@super Function<P> constructor, Arguments arguments);\n")

    def test_a_wrong_virtual_table_feature_is_refused(self):
        # What the two @synthesized(virtualTable) features of the language do is in test_inheritance.py: a class's table in C.
        for expected, added in (
                ("'entry': a @synthesized(virtualTable) feature is `Node name<T>(Type<T> type, Number first)` or "
                 "`Node name<R>(Function<R> function)`", "\n@synthesized(virtualTable)\nMember entry(bool value);\n"),
                ("'other': a language has one @synthesized(virtualTable) feature of each form, and 'virtualFunction' is one",
                 "\n@synthesized(virtualTable)\nMember other<R>(Function<R> function);\n"),
                ("'other' is a @reducible with a body, or an @irreducible, a @coercion, an @assignTarget or a @synthesized feature "
                 "without one", '\n@synthesized(virtualTable) @irreducible("other function")\nMember other<R>(Function<R> function);\n')):
            with self.subTest(added):
                self.refused(f"language/btrc.btrd:{ADDED}: {expected}", added)

    def test_a_wrong_feature_is_refused(self):
        self.refused(f"language/btrc.btrd:{ADDED}: 'block' is already declared", '\n@irreducible("keep value;")\nStatement block(bool value);\n')
        self.refused(f"language/btrc.btrd:{ADDED}: 'keep': its pattern names each of its parameters once, except the ones that "
                     "no program writes", '\n@irreducible("keep;")\nStatement keep(bool value);\n')
        # The arguments of a call are any number of expressions, checked against the parameters of a function,
        # which the feature names first.
        for pattern, apply in (("apply(arguments, ...)", "i32 apply(Arguments arguments);"),
                               ("apply function(arguments, ...)", "R apply<R>(Arguments arguments, Function<R> function);"),
                               ("apply function(arguments)", "R apply<R>(Function<R> function, Arguments arguments);")):
            self.refused(f"language/btrc.btrd:{ADDED}: 'apply': `Arguments` repeats, as `arguments, ...` does, and comes after "
                         f"the `Function` parameter that names the function they are for",
                         f'\n@irreducible("{pattern}")\n{apply}\n')
        # Only a target's file has the target's code.
        self.refused(f"language/btrc.btrd:{ADDED}: @emit goes on `template`, not on `feature`",
                     '\n@irreducible("a <> b", precedence = 6) @emit("{a} != {b}")\nbool differ<T : integer>(T a, T b);\n')

    def test_a_core_feature_and_its_template_must_match(self):
        self.refused(f"targets/c.btrd:{TARGET}: c has no template for 'differ'", self.DIFFER)
        self.refused(f"targets/c.btrd:{ADDED_C}: c has a template for 'differ', which the language doesn't declare",
                     target='\n@emit("{a} != {b}")\nirreducible differ;\n')
        self.refused(f"targets/c.btrd:{ADDED_C}: c already has a template for 'equal'", target='\n@emit("{a} != {b}")\nirreducible equal;\n')
        self.refused(f"targets/c.btrd:{ADDED_C}: 'differ' has no parameter or type parameter 'c'", self.DIFFER,
                     '\n@emit("{a} != {c}")\nirreducible differ;\n')

    def test_a_second_target_requires_default_or_explicit_selection(self):
        workspace = self.language()
        workspace.target = ""
        for each in workspace.language.glob("targets/*.btrd"):  # as on a computer that no target names
            each.write_text(re.sub(r"@default\(.*\)\n", "", each.read_text()))
        c_file = workspace.language / "targets" / "c.btrd"
        c_text = c_file.read_text()
        (workspace.language / "targets" / "other.btrd").write_text('@separator("_q")\n@file("{definitions:\\n}", extension = "o")\ntarget other;\n')
        # With @default on c, building without --target picks c cleanly.
        self.assertEqual(workspace.build().diagnostics, [])
        # Removing @default from c makes selection ambiguous unless --target is given.
        c_file.write_text(c_text.replace("@default\n", ""))
        n_targets = sum(1 for p in workspace.language.rglob("*.btrd") if "\ntarget " in "\n" + p.read_text())
        self.assertEqual(workspace.build().diagnostics,
                         [f"error E0003: btrc: has {n_targets} targets, and none has @default"])
        self.assertEqual(workspace.build(target="c").diagnostics, [])
        # Two @default targets are refused.
        c_file.write_text(c_text)
        (workspace.language / "targets" / "other.btrd").write_text('@default\n@separator("_q")\n@file("{definitions:\\n}", extension = "o")\ntarget other;\n')
        self.assertEqual(workspace.build().diagnostics,
                         ["error E0003: btrc: more than one target has @default for this computer"])
        # Unknown --target reports cleanly.
        self.assertEqual(workspace.build(target="missing").diagnostics,
                         ["error E0003: btrc: unknown target 'missing'"])

    def test_a_target_says_which_macros_its_c_compiler_defines(self):
        # The binder uses @predefined when checking a foreign target without its compiler.
        file = "targets/web.btrd"
        target = (ROOT / "spec" / file).read_text()
        line = target.splitlines().index("@extends(c)") + 1
        for macros, expected in (
                ('"WIDTH=2", "TWICE(x)=((x) * 2)"', []),
                ('"WIDTH"', ["btrc.toml: error E0144: Hello.Raw: symbol 'LIMIT' not found in declared headers/sources"]),
                ('"2=WIDTH"', [f"btrc.toml: error E0144: Hello.Raw: {file}:{line}: @predefined takes macros as `-D` does, not '2=WIDTH'"]),
                ('"WIDTH=2", 4', [f"btrc.toml: error E0144: Hello.Raw: {file}:{line}: @predefined takes macros as `-D` does, not '4'"])):
            workspace = self.language()
            (workspace.language / file).write_text(target.replace("@extends(c)", f"@predefined({macros})\n@extends(c)", 1))
            tables(workspace.package, '[[native.bindings]]\nmodule = "Hello.Raw"\nconventions = "c"\nheader = ["raw.h"]\n'
                                      'symbols = ["LIMIT"]\n')
            # The machine's own compiler doesn't have these macros, so it takes the second LIMIT, which no binding can have.
            workspace.write("raw.h", "#if defined(TWICE) && WIDTH == 2\n#define LIMIT 40\n#else\n#define LIMIT 40.5\n#endif\n")
            workspace.main("i64 limit = LIMIT();", before="import Hello.Raw;\n\n")
            result = build(workspace.package, workspace.store, language=workspace.language, target="web", check_only=True)
            self.assertEqual([d for d in result.diagnostics if not expected or "E0112" not in d], expected)

    def test_a_wrong_shorthand_is_refused(self):
        # A body evaluates each expression it is given exactly once. Only a shorthand that is an expression
        # can keep one in a variable, and so read it twice.
        self.refused(f"language/btrc.btrd:{ADDED}: 'twice': its body must use 'a' once, and uses it 2 times",
                     '\n@reducible("twice a;")\nStatement twice<T : integer>(T a) {\n\ta + a;\n}\n')
        self.refused(f"language/btrc.btrd:{ADDED}: 'either': its body must use 'b' once, and uses it 2 times",
                     '\n@reducible("a either b", precedence = 2)\nbool either(bool a, @whenFalse(a) bool b) {\n'
                     "\ta ? b : b\n}\n")
        self.refused(f"language/btrc.btrd:{ADDED}: 'ignore': its body must use 'a' once, and uses it 0 times",
                     '\n@reducible("ignore a;")\nStatement ignore<T : integer>(T a) {\n\t{\n\t}\n}\n')
        self.refused(f"language/btrc.btrd:{ADDED}: 'calls': its body must use 'arguments' once, and uses it 2 times",
                     '\n@reducible("calls function(arguments, ...)")\nR calls<R : number>(Function<R> function, '
                     "Arguments arguments) {\n\tfunction(arguments) + function(arguments)\n}\n")
        # A body is written in the language itself, and is one statement or one expression.
        self.refused(f"language/btrc.btrd:{ADDED}: 'lower': in its body, expected ';', found 'minus'",
                     '\n@reducible("lower name by amount;")\nStatement lower<T : integer>(@lvalue T name, T amount) '
                     "{\n\tname = name minus amount;\n}\n")
        self.refused(f"language/btrc.btrd:{ADDED}: 'both': in its body, expected the end of the body, found 'a'",
                     '\n@reducible("both a;")\nStatement both<T : integer>(@lvalue T a) {\n\ta = a;\n\ta = a;\n}\n')

    def test_string_count_escape_and_prelude_types_are_checked(self):
        # A core feature can take a String, count its UTF-8 bytes or a repeating parameter's items with @count.
        language = ('\n@irreducible("measure text")\ni64 measure(String text, @count(text) Number length);\n'
                    '\n@irreducible("howmany(items, ...)")\ni64 howmany<T : integer>(T items, @count(items) Number total);\n')
        target = ('\n@emit("((void)\\"{text}\\", (int64_t){length})")\nirreducible measure;\n'
                  '\n@emit("((int64_t){total})")\nirreducible howmany;\n')
        self.prints(["5", "0", "3"], 'Console.print(measure "café");', "i64 one = 1;",
                    "Console.print(howmany());", "Console.print(howmany(one, 2, 3));",
                    language=language, target=target)
        # @count names another parameter that repeats or is a String.
        bad_count = "@count names another parameter that repeats or is a `String`"
        for expected, added in (
                (f"'bad': {bad_count}", '\n@irreducible("bad x")\ni64 bad(i64 x, @count(x) Number n);\n'),
                (f"'bad': {bad_count}", '\n@irreducible("bad x")\ni64 bad(i64 x, @count(y) Number n);\n'),
                (f"'bad': {bad_count}", '\n@irreducible("bad")\ni64 bad(@count(n) Number n);\n')):
            self.refused(f"language/btrc.btrd:{ADDED}: {expected}", added)
        self.refused(f"language/btrc.btrd:{ADDED + 1}: @count goes on `Number`, not on `value`",
                     '\n@irreducible("bad items, ...")\ni64 bad(i64 items, @count(items) i64 n);\n')
        # @place is a number or a text, never a value.
        self.refused(f"language/btrc.btrd:{ADDED + 1}: @place goes on `Number` or `String`, not on `value`",
                     '\n@irreducible("bad")\ni64 bad(@place(line) i64 line);\n')
        # A @prelude type can also declare its categories.
        self.assertEqual(self.language("\n@prelude(A.B) @is(value)\ntype Thing;\n").build().diagnostics, [])
        self.refused(f"language/btrc.btrd:{ADDED + 1}: @prelude takes 1 values, and this has 0",
                     "\n@prelude\ntype Thing;\n")
        for expected, added in (
                ("@prelude on a type names its full type, as Module.Type", "\n@prelude(Plain)\ntype Thing;\n"),
                ("@prelude on a type names its full type, as Module.Type", '\n@prelude("A.B")\ntype Thing;\n'),
                ("a @prelude type takes no other annotation than @is", "\n@prelude(A.B) @native\ntype Thing;\n")):
            self.refused(f"language/btrc.btrd:{ADDED}: {expected}", added)
        self.refused(f"language/btrc.btrd:{ADDED + 2}: 'Thing' is already declared",
                     "\n@prelude(A.B)\ntype Thing;\n@prelude(A.B)\ntype Thing;\n")
        # @escape on a target validates its regex and escape format.
        workspace = self.language()
        c_file = workspace.language / "targets" / "c.btrd"
        original = c_file.read_text()
        for replacement, expected in (
                ('@escape("[ -~]", "\\\\{octal}")\n@escape("[ -~]", "\\\\{hex}")\ntarget c;',
                 "c already has @escape"),
                ('@escape("[ -~]", "\\\\{bad}")\ntarget c;',
                 "@escape knows `octal`, `hex` and `decimal`, not `bad`"),
                ('@escape("[", "\\\\{hex}")\ntarget c;', "@escape regex:"),
                ("target c;", "c needs @escape for `String` parameters")):
            c_file.write_text(original.replace('@escape("[ -!#->@-\\\\[\\\\]-~]", "\\\\{octal}")\ntarget c;', replacement))
            result = workspace.build()
            self.assertIsNone(result.executable)
            self.assertIn(expected, result.diagnostics[0])

    def test_sequence_and_multi_statement_expression_shorthands_are_checked(self):
        # An expression shorthand's body can be variable declarations, expression statements (repeating per item)
        # and a final return statement.
        total = ('\n@reducible("sum(items, ...)")\ni64 sum(i64 items) {\n'
                 "\ti64 total = 0;\n\ttotal += items;\n\treturn total;\n}\n")
        self.prints(["0", "10"], "Console.print(sum());", "Console.print(sum(1, 2, 3, 4));", language=total)
        # Misuse of @synthesized(sequence) and statement-body rules are refused when the language loads.
        for expected, added in (
                ("'seq': a language has one @synthesized(sequence) feature",
                 "\n@synthesized(sequence)\nT seq<A, T>(A first, T result);\n"),
                ("'seq': a @synthesized(sequence) feature is `T name<A, T>(A first, T result)`",
                 "\n@synthesized(sequence)\nT seq<T>(T value);\n"),
                ("'bad': in its body, only a variable declaration, an expression statement and a final result are allowed",
                 '\n@reducible("bad x")\ni64 bad(i64 x) {\n\tif (x > 0) {\n\t\treturn x;\n\t}\n\treturn 0;\n}\n'),
                ("'bad': in its body, the final statement must come last",
                 '\n@reducible("bad x")\ni64 bad(i64 x) {\n\treturn x;\n\ti64 y = 1;\n}\n'),
                ("'bad': its body must end with a final result",
                 '\n@reducible("bad x")\ni64 bad(i64 x) {\n\ti64 y = x;\n}\n')):
            with self.subTest(expected):
                self.refused(f"language/btrc.btrd:{ADDED}: {expected}", added)

    def test_lowers_and_given_work_for_custom_builder_kinds(self):
        # A @reducesTo(Expression) kind's shorthands can receive an enclosing body's variable via @context.
        language = ('\n@reducesTo(Expression)\nnode Step;\n'
                    '\n@reducible("addStep value")\nStep putStep(@context Vector<i64> list, i64 value) {\n'
                    "\tlist.push(value)\n}\n"
                    '\n@reducible("gather { steps ... }")\nVector<i64> gatherSteps(Step steps) {\n'
                    "\tvar list = Vector<i64>(0);\n\tsteps;\n\treturn list;\n}\n")
        self.prints(["3", "20"], "var xs = gather { addStep 10 addStep 20 addStep 30 };", "Console.print(xs.length);",
                    "Console.print(xs.get(1));", language=language, corpus="Gallery")
        # Misuses of @reducesTo and @context are refused.
        self.refused("btrc: @reducesTo on 'Step' names another node", "\n@reducesTo(Missing)\nnode Step;\n")
        self.refused("btrc: @reducesTo on 'Step' names another node", "\n@reducesTo(Step)\nnode Step;\n")
        self.refused(f"language/btrc.btrd:{ADDED + 2}: 'bad': every feature of 'Step' is a @reducible",
                     '\n@reducesTo(Expression)\nnode Step;\n@irreducible("bad")\nStep bad();\n')
        # Using a @context feature with no matching enclosing variable reports E0101.
        workspace = self.language('\n@reducible("orphan value")\ni64 orphan(@context i64 host, i64 value) {\n'
                                  "\thost + value\n}\n")
        workspace.main("i64 x = orphan 5;")
        self.assertEqual(workspace.build().diagnostics, ["Program.btrc:2:10: error E0101: no value for 'host' here"])

    def test_repeating_pattern_groups_are_checked(self):
        # A repeating `[[...]]` group parses paired items in lockstep.
        pairs = ('\n@reducible("pairs([[left => right]], ...)")\ni64 pairs(i64 left, i64 right) {\n'
                 "\ti64 total = 0;\n\ttotal += left * right;\n\treturn total;\n}\n")
        self.prints(["0", "14"], "Console.print(pairs());", "Console.print(pairs(1 => 2, 3 => 4));", language=pairs)
        self.refused(f"language/btrc.btrd:{ADDED}: 'bad': a repeating `[[...]]` group holds parameters and literals",
                     '\n@irreducible("bad([[x]], ...)")\ni64 bad();\n')
        self.refused(f"language/btrc.btrd:{ADDED}: 'bad': a keyword or a symbol follows `...`, to end it",
                     '\n@irreducible("bad [[a: b]], ...")\ni64 bad(i64 a, i64 b);\n')


if __name__ == "__main__":
    unittest.main()
