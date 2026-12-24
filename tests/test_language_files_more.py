"""More LanguageFiles tests for newer annotations and built-in kinds.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from btrc import jobs
from test_build import ROOT, Workspace, declared
from test_language import Case

ADDED = len((ROOT / "spec" / "language" / "btrc.btrd").read_text().splitlines()) + 2


class LanguageFilesMore(Case):
    def language(self, language: str = "", target: str = "", corpus: str = "Hello") -> Workspace:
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

    def test_overload_and_setter_can_declare_a_new_class_operator_in_btrd(self):
        added = (
            '\n@irreducible("operator <>") @overload("a <> b", category = ISwappable)\n'
            'Function<R> operatorSwap<R>();\n'
            '\n@irreducible("operator #") @overload("object # key")\n'
            'Function<R> operatorAt<R>();\n'
            '\n@irreducible("operator #=") @overload("atSet")\n'
            'Function<void> operatorAtSet();\n'
            '\n@reducible("a <> b", precedence = 12)\n'
            '@compileError("no \'<>\' takes these types")\n'
            'T swapFallback<T : number>(T a, T b);\n'
            '\n@irreducible("object # key", precedence = 15) @lvalue\n'
            'R atGet<O : object, K, R>(O object, K key, @overload Function<R> op);\n'
            '\n@assignTarget(atGet)\n'
            'void atSet<O : object, K, V>(O object, K key, V value, @overload Function<void> op);\n'
        )
        target = (
            '\n@emit("{op}({object}, {key})")\nirreducible atGet;\n'
            '\n@emit("{op}({object}, {key}, {value})")\nirreducible atSet;\n'
        )
        before = (
            "class Cell {\n"
            "\tpublic i64 v;\n"
            "\tpublic Cell(i64 v) { self.v = v; }\n"
            "\tpublic i64 operator <>(Cell other) { return self.v * 10 + other.v; }\n"
            "\tpublic i64 operator #(i64 k) { return self.v + k; }\n"
            "\tpublic void operator #=(i64 k, i64 val) { self.v = val - k; }\n"
            "}\n\n"
            "i64 combine<T : ISwappable>(T a, T b) {\n"
            "\treturn 1;\n"
            "}\n\n"
        )
        self.prints(
            ["12", "6", "10", "1"],
            "Cell a = Cell(1);",
            "Cell b = Cell(2);",
            "Console.print(a <> b);",
            "Console.print(a # 5);",
            "a # 3 = 13;",
            "Console.print(a.v);",
            "Console.print(combine(a, b));",
            language=added, target=target, before=before)

    def test_overload_and_setter_misuses_are_reported(self):
        for expected, added in (
                (f"language/btrc.btrd:{ADDED}: 'bad': a feature returning `Function` is an @irreducible @overload feature with no "
                 "parameters",
                 '\n@irreducible("operator ^^")\nFunction<R> bad<R>();\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @overload on a `Function` feature names one or more pattern strings",
                 '\n@irreducible("operator ^^") @overload\nFunction<R> bad<R>();\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @overload on a feature goes on a `Function` feature with pattern strings, "
                 "or on a @reducible expression with no values",
                 '\n@irreducible("bad a") @overload("a + b")\ni64 bad(i64 a);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @overload on a feature goes on a `Function` feature with pattern strings, "
                 "or on a @reducible expression with no values",
                 '\n@reducible("bad a") @overload("a + b")\ni64 bad(i64 a) {\n\ta\n}\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @overload names unknown pattern or @assignTarget 'nope'",
                 '\n@irreducible("operator ^^") @overload("nope")\nFunction<R> bad<R>();\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @assignTarget names an @lvalue @irreducible",
                 '\n@assignTarget(add)\nvoid bad<T>(T a, T b);\n'),
                (f"{declared('operators.btrd', 'indexSet')}: 'indexGet' already has an @assignTarget",
                 '\n@assignTarget(indexGet)\nvoid bad<T>(T a, T b);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': an @assignTarget feature is an expression",
                 '\n@assignTarget(indexGet)\nStatement bad<T>(T a, T b);\n')):
            with self.subTest(expected):
                self.refused(expected, added)

    def test_contextual_and_accessor_can_declare_multi_member_shorthands_in_btrd(self):
        added = (
            '\n@reducible("type name reads value;") @contextual("reads")\n'
            'Member readProp<T>(Type<T> type, Name name, T value) {\n'
            '\t@get type name() { return value; }\n'
            '}\n'
            '\n@reducible("cell type name = init;") @contextual("cell")\n'
            'Member cellProp<T>(Type<T> type, Name name, T init) {\n'
            '\tprivate type store = init;\n'
            '\t@get type name() { return self.store; }\n'
            '\t@set void name(type value) { self.store = value; }\n'
            '}\n'
        )
        before = (
            "class Box {\n"
            "\tpublic cell i64 x = 7;\n"
            "\tpublic i64 doubled reads self.x * 2;\n"
            "}\n\n"
        )
        self.prints(
            ["14", "20", "5", "6"],
            "i64 reads = 5;",
            "i64 cell = 6;",
            "Box b = Box();",
            "Console.print(b.doubled);",
            "b.x = 10;",
            "Console.print(b.doubled);",
            "Console.print(reads);",
            "Console.print(cell);",
            language=added, before=before)

    def test_contextual_and_accessor_misuses_are_reported(self):
        for expected, added in (
                (f"language/btrc.btrd:{ADDED}: 'bad': @contextual names identifier literals from the feature's pattern",
                 '\n@irreducible("bad x") @contextual("missing")\ni64 bad(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @contextual names identifier literals from the feature's pattern",
                 '\n@irreducible("bad + x") @contextual("+")\ni64 bad(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @accessor goes on a wrapper feature or a feature accessing a `Function`",
                 '\n@irreducible("bad x") @accessor(get)\ni64 bad(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: @accessor has no word `other`",
                 '\n@irreducible("bad member") @accessor(other)\nMember bad(Member member);\n')):
            with self.subTest(expected):
                self.refused(expected, added)

    def test_default_value_named_argument_default_argument_and_inline_work_from_btrd(self):
        workspace = self.workspace("Hello")
        folder = workspace.own_language()
        btrc_path, c_path = folder / "language" / "btrc.btrd", folder / "targets" / "c.btrd"
        # Replace `@namedArgument` with leading-literal `.name = value`, add custom `@defaultValue` whose value
        # parameter isn't named `value`, use `{T}` in `@synthesized(defaultArgument)`, add a shorthand calling with
        # named args, add a custom `@inline` wrapper `fast`, and add `operator ..` (containing dots).
        btrc_text = btrc_path.read_text().replace(
            '@irreducible("name = value") @namedArgument', '@irreducible(".name = value") @namedArgument')
        btrc_text += (
            '\n@irreducible("type name := expr") @defaultValue\n'
            'Parameter colonDefault<T>(Type<T> type, @declares Variable<T> name, @retains T expr,\n'
            '\t@defaultValue Function<void> owner, @defaultValue Number index);\n'
            '\n@irreducible("fast declaration") @inline\n'
            'Declaration fastDecl(Declaration declaration);\n'
            '\n@reducible("callWith(v)")\n'
            'i64 callWith(i64 v) {\n\tcompute(.b = v)\n}\n'
            '\n@irreducible("operator ..") @overload("a .. b")\n'
            'Function<R> operatorRange<R>();\n'
            '\n@reducible("a .. b", precedence = 10)\n'
            '@compileError("no \'..\' takes these types")\n'
            'T rangeFallback<T : number>(T a, T b);\n'
        )
        btrc_path.write_text(btrc_text)
        c_text = c_path.read_text().replace(
            '@emit("{owner}__default__{index}()")\nirreducible omittedArgument;',
            '@emit("(({T}){owner}__default__{index}())")\nirreducible omittedArgument;')
        c_text += (
            '\n@emit("{type} {name}", name = "{name}", type = "{type}",\n'
            '\tdefaults = "{type} {owner}__default__{index}(void) {{\\n\\treturn {expr};\\n}}",\n'
            '\tcleanup = "{type} {owner}__default__{index}(void) {{\\n\\t{before:\\n}\\n\\t{type} value__default = '
            '{expr};\\n\\t{cleanup:\\n}\\n\\treturn value__default;\\n}}",\n'
            '\tdefaultDeclarations = "{type} {owner}__default__{index}(void);")\n'
            'irreducible colonDefault;\n'
            '\n@emit("{declaration.defaults}", declarations = "{declaration.inlineDeclarations}",\n'
            '\thelpers = "{declaration.inlineHelpers}")\n'
            'irreducible fastDecl;\n'
        )
        c_path.write_text(c_text)
        workspace.write(
            "Extra.btrc",
            "fast public i64 triple(i64 x) {\n\treturn x * 3;\n}\n")
        before = (
            "import Hello.Extra;\n\n"
            "class Note {\n"
            "\tpublic i64 v;\n"
            "\tpublic Note(i64 v) { self.v = v; }\n"
            "\t~Note() { Console.print(0 - self.v); }\n"
            "\tpublic i64 operator ..(Note other) { return other.v - self.v; }\n"
            "}\n\n"
            "Note bump(Note n) { return Note(n.v + 1); }\n\n"
            "i64 takeNote(Note item := bump(Note(5))) { return item.v; }\n\n"
            "i64 compute(i64 a := 10, i64 b := 2) { return a * 10 + b; }\n\n"
        )
        workspace.main(
            "Console.print(compute());",
            "Console.print(compute(.b = 7));",
            "Console.print(callWith(9));",
            "Console.print(takeNote());",
            "Console.print(triple(8));",
            "Console.print(Note(3) .. Note(10));",
            before=before)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["102", "107", "109", "-5", "6", "-6", "24", "7", "-3", "-10"])
        self.assertIn("static inline int64_t Hello__Extra__triple(int64_t x) {", workspace.c("Hello.Program"))

    def test_default_value_named_argument_and_default_argument_misuses_are_reported(self):
        for expected, added in (
                (f"language/btrc.btrd:{ADDED}: 'bad': a feature returning `Arguments` is an @irreducible @namedArgument feature",
                 '\n@irreducible("name : value")\nArguments bad<T>(Name name, T value);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': a @namedArgument feature is `Arguments name<T>(Name name, T value)`",
                 '\n@irreducible("value") @namedArgument\nArguments bad<T>(T value);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': a language has one @namedArgument feature",
                 '\n@irreducible("name : value") @namedArgument\nArguments bad<T>(Name name, T value);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': a @synthesized(defaultArgument) feature is `T name<T>(Function<T> owner, Number index)`",
                 '\n@synthesized(defaultArgument)\ni64 bad(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': a language has one @synthesized(defaultArgument) feature",
                 '\n@synthesized(defaultArgument)\nT bad<T>(Function<T> owner, Number index);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @defaultValue goes on a feature that declares a `Variable` with a value",
                 '\n@irreducible("bad x") @defaultValue\ni64 bad(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @defaultValue on a parameter goes on a @defaultValue feature",
                 '\n@irreducible("bad")\ni64 bad(@defaultValue Number n);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @inline goes on a feature that wraps a declaration",
                 '\n@irreducible("bad x") @inline\ni64 bad(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @synthesized takes a word",
                 '\n@synthesized("temporary")\nT bad<T, V>(Variable<V> name, V value, T result);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @accessor takes a word",
                 '\n@irreducible("bad member") @accessor("get")\nMember bad(Member member);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @logic takes a word",
                 '\n@irreducible("bad a") @logic("negation")\nbool bad(bool a);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @coercion takes a word",
                 '\n@coercion("lossless")\ni64 bad(i32 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @referenceCounted goes on a feature that declares a type",
                 '\n@irreducible("bad x") @referenceCounted\ni64 bad(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @referenceCounted on a feature names its code parameters",
                 '\n@irreducible("bad name") @referenceCounted(name)\nDeclaration bad<T>(@declares TypeName<T> name);\n'),
                (f"language/btrc.btrd:{ADDED}: 'loopProp' is recursive: its body expands to 'loopProp'",
                 '\n@reducible("loop type name;") @contextual("loop")\n'
                 'Member loopProp<T>(Type<T> type, Name name) {\n\tloop type name;\n}\n'),
                (f"language/btrc.btrd:{ADDED + 4}: 'loopB' is recursive: its body expands to 'loopA'",
                 '\n@reducible("loopA type name;") @contextual("loopA")\n'
                 'Member loopA<T>(Type<T> type, Name name) {\n\tloopB type name;\n}\n'
                 '@reducible("loopB type name;") @contextual("loopB")\n'
                 'Member loopB<T>(Type<T> type, Name name) {\n\tloopA type name;\n}\n')):
            with self.subTest(expected):
                self.refused(expected, added)

    def test_structural_shorthand_backing_field_does_not_rename_parameter(self):
        # A structural shorthand whose literal backing field shares a name (`value`) with a setter parameter
        # must rename only the Field references, leaving the parameter and local variable intact.
        shorthand = (
            '\n@reducible("cell type name;") @contextual("cell")\n'
            'Member cellProp<T>(Type<T> type, Name name) {\n'
            '\tprivate type value;\n'
            '\t@get type name() { return self.value; }\n'
            '\t@set void name(type value) { self.value = value; }\n'
            '}\n'
        )
        workspace = self.prints(
            ["12", "42"],
            "Box b = Box(12);", "Console.print(b.score);", "b.score = 42;", "Console.print(b.score);",
            language=shorthand,
            before="class Box {\n\tpublic cell i64 score;\n\tpublic Box(i64 s) { self.score = s; }\n}\n\n")
        self.assertNotIn("Box.score.value", workspace.c("Hello.Program"))

    def test_a_second_target_generates_code_without_touching_python(self):
        # A tiny non-C language and target using a different separator `_`, different file sections,
        # and non-C syntax runs end-to-end through loader, parser, type checker, lowering and Writer.
        import json
        from btrc import jobs

        workspace = self.workspace("Hello")
        lang_dir = workspace.root / "tiny_lang"
        lang_dir.mkdir()
        (lang_dir / "tiny.btrd").write_text(
            '@root(Decl)\nlanguage tiny;\nnode Decl;\nnode Param;\nnode Stmt;\n'
            '@is(value, number, integer, signed) @range(-2147483648, 2147483647)\ntype num;\n'
            '@void\ntype unit;\n'
            '@irreducible("name")\nType<T> typeName<T>(TypeName<T> name);\n'
            '@irreducible("type name")\nParam param<T>(Type<T> type, @declares Variable<T> name);\n'
            '@irreducible("fn name(params, ...) -> result { body ... }")\n'
            'Decl func<R>(@declares Function<R> name, Param params, Type<R> result, @body Stmt body);\n'
            '@irreducible("return value;") @terminates\nStmt ret<R>(@result R value);\n'
            '@irreducible("digits")\nT numLit<T : number>(Number<T> digits);\n'
            '@irreducible("name") @lvalue\nT readVar<T>(Variable<T> name);\n'
            '@irreducible("(a)")\nT group<T>(T a);\n'
            '@irreducible("a + b", precedence = 12)\nT add<T : number>(T a, T b);\n'
            '@irreducible("a * b", precedence = 13)\nT mul<T : number>(T a, T b);\n'
            '@reducible("twice a", precedence = 14)\nT twice<T : number>(T a) {\n\ta + a\n}\n'
            '@synthesized(temporary)\nT hold<T, V>(Variable<V> name, V value, T result);\n'
        )
        (lang_dir / "ir.btrd").write_text(
            '@reserved("fn", "let")\n@separator("_")\n@probe("")\n'
            '@binary("*", precedence = 2, family = "mul")\n'
            '@binary("+", precedence = 3, family = "add")\n'
            '@file("-- {module}\\n{protos:\\n}\\n\\n{definitions:\\n\\n}\\n", extension = "ir")\n'
            '@header("use {name}")\n'
            'target ir;\n'
            '@emit("int32")\ntype num;\n'
            '@emit("unit")\ntype unit;\n'
            '@emit("{name}: {type}")\nirreducible param;\n'
            '@emit("fn {name}({params:, }) -> {result} {{\\n\\t{body:\\n}\\n}}",\n'
            '\tprotos = "declare {name}({params:, }) -> {result}")\nirreducible func;\n'
            '@emit("ret {value}")\nirreducible ret;\n'
            '@emit("{digits}")\nirreducible numLit;\n'
            '@emit("{name}")\nirreducible readVar;\n'
            '@emit("{a}")\nirreducible group;\n'
            '@emit("{a} + {b}")\nirreducible add;\n'
            '@emit("{a} * {b}")\nirreducible mul;\n'
            '@emit("(let {name} = {value}; {result})")\nirreducible hold;\n'
        )
        source = "fn scale(num x, num y) -> num {\n\treturn (twice (x + 1) + y) * 3;\n}\n"
        base = {"language": str(lang_dir), "identity": "tiny-ir"}
        parsed = json.loads(jobs.parse({**base, "source": source}))
        self.assertEqual(parsed["diagnostics"], [])
        decl = parsed["declarations"][0]
        own = {"module": "Demo.Math", "package": "Demo", "name": decl["label"], "n": 0,
               "parameters": decl["declares"]["parameters"], "labels": decl["declares"]["labels"],
               "defaults": [], "inline": False, "accessor": "", "result": decl["declares"]["result"],
               "generics": [], "types": []}
        checked = json.loads(jobs.check({
            **base, "module": "Demo.Math", "tree": decl["tree"], "own": own, "owner": None,
            "functions": {}, "types": {}, "type_names": {}, "variables": {}, "native": False}))
        self.assertEqual(checked["diagnostics"], [])
        target = jobs.target_of(base)
        self.assertEqual(target.extension, "ir")
        sections = {section: [entry] for section, entry in checked["forward"]["sections"].items()}
        text = target.module("Demo.Math", [], sections, [checked["definition"]])
        self.assertIn("declare Demo_Math_scale(x: int32, y: int32) -> int32", text)
        self.assertIn("fn Demo_Math_scale(x: int32, y: int32) -> int32 {\n"
                      "\tret ((let a = x + 1; a + a) + y) * 3\n}", text)
        self.assertNotIn("__", text)
        # Companion target file under `<target>/*.btrd` merges templates cleanly and rejects features.
        (lang_dir / "ir").mkdir()
        (lang_dir / "ir" / "extra.btrd").write_text('@emit("({a} * {b})")\nirreducible mul;\n')
        (lang_dir / "ir.btrd").write_text((lang_dir / "ir.btrd").read_text().replace('@emit("{a} * {b}")\nirreducible mul;\n', ""))
        base2 = {"language": str(lang_dir), "identity": "tiny-ir-split"}
        checked2 = json.loads(jobs.check({
            **base2, "module": "Demo.Math", "tree": decl["tree"], "own": own, "owner": None,
            "functions": {}, "types": {}, "type_names": {}, "variables": {}, "native": False}))
        self.assertEqual(checked2["diagnostics"], [])
        self.assertIn("((let a = x + 1; a + a) + y) * 3", checked2["definition"])
        (lang_dir / "ir" / "extra.btrd").write_text('@irreducible("oops")\nnum oops();\n')
        with self.assertRaises(Exception) as err:
            jobs.language({"language": str(lang_dir), "identity": "tiny-ir-bad"})
        self.assertIn("a target's file declares no features", str(err.exception))

    def test_variadic_and_binds_misuse_is_refused(self):
        for expected, added in (
                (f"language/btrc.btrd:{ADDED}: a variadic type parameter must be last",
                 "\ntype BadVar<A..., B>;\n"),
                (f"language/btrc.btrd:{ADDED}: @flattens goes on a generic type with one type parameter",
                 "\n@flattens\ntype BadFlat<T...>;\n"),
                (f"language/btrc.btrd:{ADDED}: 'badPack': variadic parameter 'items' must repeat in the pattern",
                 '\n@irreducible("pack items")\nvoid badPack<R...>(R items);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badBinds': @binds names a type parameter or a `Function` parameter",
                 '\n@irreducible("badb x")\nStatement badBinds(@binds(Unknown) Binding x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badBindNum': @binds on a `Number` parameter takes no values",
                 '\n@irreducible("badn x")\nBinding badBindNum<T>(@declares Variable<T> x, @binds(T) Number index);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badUnder': @underlying goes once on a feature that declares a type",
                 '\n@irreducible("badu t")\nStatement badUnder<U : integer>(@underlying Type<U> t);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badVarCat': @variant(category = ...) goes on a feature that declares a type",
                 '\n@irreducible("badvc")\nStatement badVarCat(@variant(category = spare) Number n);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badEndAll': @terminates(all = ...) names a repeating code parameter",
                 '\n@irreducible("bade x") @terminates(all = x)\nStatement badEndAll(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badExh': @exhaustive requires a @matches value and a repeating @matches code "
                 "parameter",
                 '\n@irreducible("badx x") @exhaustive\nStatement badExh(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badUnreach': a @synthesized(unreachable) feature is `Node name()`",
                 '\n@synthesized(unreachable)\nStatement badUnreach(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badLeave': @exits takes a word",
                 '\n@irreducible("badl;") @exits("loop")\nStatement badLeave();\n'),
                (f"language/btrc.btrd:{ADDED}: 'badVarFeat': @variant on a feature takes no named values",
                 '\n@irreducible("badvf") @variant(category = spare)\nEnumVariant badVarFeat();\n'),
                (f"language/btrc.btrd:{ADDED}: 'badMatch': @matches value and code parameters require @exhaustive",
                 '\n@irreducible("badm x { arms ... }")\nStatement badMatch<T>(@matches T x, @matches Case arms);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badVarBind': variadic parameter 'b' must repeat in the pattern",
                 '\n@irreducible("badvb b")\nStatement badVarBind<R...>(@binds(R) Binding b);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badVarNum': @variant on a `Number` parameter needs a type, @variant, or @memberOf",
                 '\n@irreducible("badvn;")\nStatement badVarNum(@variant Number n);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badEndBoth': @terminates(all = ...) names a repeating code parameter",
                 '\n@irreducible("badeb { a ... } { b ... }") @terminates(a, all = b)\nStatement badEndBoth(Statement a, Statement b);\n')):
            with self.subTest(expected):
                self.refused(expected, added)
        c_line = len((ROOT / "spec" / "targets" / "c.btrd").read_text().splitlines()) + 2
        for expected, target_added in (
                ("helper 'badH' takes at most one type parameter", '\n@emit("")\nhelper badH<A, B>;\n'),
                ("only a type or helper takes type parameters, after its name", '\n@emit("")\nhelper badV<T...>;\n')):
            with self.subTest(expected):
                self.refused(f"targets/c.btrd:{c_line}: {expected}", "", target=target_added)

    def test_effect_handler_contract_and_subtype_misuse_is_refused(self):
        for expected, added in (
                (f"language/btrc.btrd:{ADDED}: 'badEff': @effect takes a word",
                 '\n@irreducible("badeff;") @effect("io")\nStatement badEff();\n'),
                (f"language/btrc.btrd:{ADDED}: 'badForb': @forbids takes a word",
                 '\n@irreducible("badforb;") @forbids("io")\nStatement badForb();\n'),
                (f"language/btrc.btrd:{ADDED}: 'badRet': @retains on a feature goes on an expression",
                 '\n@irreducible("badret;") @retains\nStatement badRet();\n'),
                (f"language/btrc.btrd:{ADDED}: 'badSub': @subtype names a declared type",
                 '\n@irreducible("badsub t;")\nStatement badSub<T>(@subtype(NoSuchType) Type<T> t);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badHandle': @handles names an effect and distinct `guarded`, `handlers`, `cleanup`",
                 '\n@irreducible("badh a b") @handles(throws, guarded = a, handlers = a, cleanup = b)\n'
                 'Statement badHandle(Block a, Block b);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badHandle2': @handles `guarded`, `handlers`, `cleanup` are code parameters "
                 "(with `handlers` and `cleanup` repeating)",
                 '\n@irreducible("badh2 a b c") @handles(throws, guarded = a, handlers = b, cleanup = c)\n'
                 'Statement badHandle2(Block a, Block b, Block c);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badCon': @contract(precondition) wraps code with one condition",
                 '\n@irreducible("badc x") @contract(precondition)\nStatement badCon(bool x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badPost': @contract(postcondition) wraps code with one condition and one @result Variable",
                 '\n@irreducible("badp x d") @contract(postcondition)\nDeclaration badPost(bool x, Declaration d);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badRes': @result on a `Variable` goes on a @contract(postcondition) feature",
                 '\n@irreducible("badr;")\nStatement badRes<R>(@result Variable<R> x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badHandWord': @handles names an effect and distinct `guarded`, `handlers`, `cleanup`",
                 '\n@irreducible("badhw a b ... c ...") @handles("throws", guarded = a, handlers = b, cleanup = c)\n'
                 'Statement badHandWord(Block a, Block b, Block c);\n'),
                (f"{declared('errors.btrd', 'tryStatement')}: a language has one @handles feature",
                 '\n@irreducible("duph a b ... [[end c]]") @handles(throws, guarded = a, handlers = b, cleanup = c)\n'
                 'Statement dupHand(Block a, Catch b, Block c);\n')):
            with self.subTest(expected):
                self.refused(expected, added)
        # Custom effect, contract (pre + post with custom @result name), custom loop param hoisting, and @subtype.
        custom = (
            '\n@irreducible("fails;") @effect(customFail)\nStatement doCustomFail();\n'
            '\n@irreducible("@pure") @forbids(customFail)\nEffect pureEffect();\n'
            '\n@irreducible("check (cond) d") @contract(precondition)\nDeclaration checkDecl(bool cond, Declaration d);\n'
            '\n@irreducible("after (cond) d") @contract(postcondition)\n'
            'Declaration afterDecl<R>(bool cond, @result Variable<R> ans, Declaration d);\n'
            '\n@irreducible("repeatWhile (guard) body")\nStatement customLoop(bool guard, @loop Block body);\n'
            '\n@irreducible("must type;")\nStatement mustSub<T : object>(@subtype(Error) Type<T> type);\n'
        )
        custom_c = (
            '\n@emit("(void)0;")\nirreducible doCustomFail;\n'
            '\n@emit("")\nirreducible pureEffect;\n'
            '\n@emit("{d}", check = "if (!({cond})) {{\\n\\t{helper.contract}(\\"custom check\\");\\n}}")\nirreducible checkDecl;\n'
            '\n@emit("{d}", check = "if (!({cond})) {{\\n\\t{helper.contract}(\\"custom post\\");\\n}}",'
            ' returnRef = "ans__ret", returnPost = "{{\\n\\t{ret} ans__ret = {value};\\n\\t{check:\\n}\\n\\t{cleanup:\\n}\\n\\treturn ans__ret;\\n}}",'
            ' returnPostVoid = "{check:\\n}\\n{cleanup:\\n}\\nreturn;")\nirreducible afterDecl;\n'
            '\n@emit("while ({guard}) {body}",'
            ' hoisted = "for (;;) {{\\n\\t{guard.before:\\n}\\n\\tbool g__{n} = {guard};\\n\\t{guard.after:\\n}\\n\\tif (!g__{n}) break;\\n\\t{body}\\n}}")\n'
            '@include("stdbool.h")\nirreducible customLoop;\n'
            '\n@emit("(void)0;")\nirreducible mustSub;\n'
        )
        self.prints(["7", "3"], "Console.print(ok(7));", "i64 n = 0; repeatWhile (step(n) < 3) { n++; } Console.print(n);",
                    "must ArithmeticError;",
                    before="i64 step(i64 v) { return v; }\ncheck (x > 0)\nafter (ans == x)\n@pure\ni64 ok(i64 x) {\n\treturn x;\n}\n\n",
                    language=custom, target=custom_c, corpus="Gallery")
        ws_sub = self.language(custom, custom_c, corpus="Gallery")
        ws_sub.main("must string;")
        self.assertEqual(ws_sub.build().diagnostics, ["Program.btrc:2:7: error E0103: expected Error, found string"])
        ws = self.language(custom, custom_c)
        ws.main("bad();", before="@pure\nvoid bad() {\n\tfails;\n}\n\n")
        self.assertEqual(ws.build().diagnostics,
                         ["Program.btrc:3:2: error E0136: 'fails' has effect 'customFail', forbidden here (customFail)"])
        # Standalone mini-language with @contract(postcondition) + @result and NO @handles feature at all.
        tmp = tempfile.TemporaryDirectory(prefix="btrc-mini-post-")
        self.addCleanup(tmp.cleanup)
        mini_dir = Path(tmp.name)
        (mini_dir / "mini.btrd").write_text(
            '@root(Decl)\nlanguage mini;\nnode Decl;\nnode Stmt;\nnode Param;\n'
            '@is(num) @range(-2147483648, 2147483647) type i32;\n'
            '@irreducible("fn name(params, ...) -> res { body ... }")\n'
            'Decl fn<R>(@declares Function<R> name, Param params, Type<R> res, @body Stmt body);\n'
            '@irreducible("type name")\nParam param<T>(Type<T> type, @declares Variable<T> name);\n'
            '@irreducible("post (cond) d") @contract(postcondition)\n'
            'Decl postDecl<R>(bool cond, @result Variable<R> out, Decl d);\n'
            '@irreducible("return value;") @terminates\nStmt ret<R>(@result R value);\n'
            '@irreducible("name")\nType<T> tn<T>(TypeName<T> name);\n'
            '@irreducible("name")\n@lvalue T rd<T>(Variable<T> name);\n'
            '@irreducible("a > b", precedence = 6)\nbool gt(i32 a, i32 b);\n'
            '@irreducible("n")\nT lit<T : num>(Number<T> n);\n'
            '@is(bool) type bool;\n'
        )
        (mini_dir / "c.btrd").write_text(
            '@flags("-std=c11")\n@reserved("return")\n@separator("_")\n@probe("int main(void){return 0;}")\n'
            '@binary(">", precedence = 6, family = "rel")\n'
            '@file("{includes:\\n}\\n{definitions:\\n}", extension = "c")\n@header("#include <{name}>")\n'
            '@escape("[ -~]", "\\\\{octal}")\ntarget c;\n'
            '@emit("int") type i32;\n@emit("int") type bool;\n'
            '@emit("{type} {name}") irreducible param;\n'
            '@emit("{res} {name}({params:, }) {{\\n\\t{body:\\n}\\n}}") irreducible fn;\n'
            '@emit("{d}", check = "if (!({cond})) abort();", returnRef = "out_val",'
            ' returnPost = "{{\\n\\t{ret} out_val = {value};\\n\\t{check:\\n}\\n\\t{cleanup:\\n}\\n\\treturn out_val;\\n}}",'
            ' returnPostVoid = "{check:\\n}\\nreturn;") @include("stdlib.h") irreducible postDecl;\n'
            '@emit("return {value};") irreducible ret;\n@emit("{name}") irreducible rd;\n'
            '@emit("{a} > {b}") irreducible gt;\n@emit("{n}") irreducible lit;\n'
        )
        mbase = {"language": str(mini_dir), "identity": "mini-post"}
        mp = json.loads(jobs.parse({**mbase, "source": "post (out > 0)\nfn id(i32 x) -> i32 { return x; }\n"}))
        self.assertEqual(mp["diagnostics"], [])
        md = mp["declarations"][0]
        mown = {"module": "M", "package": "M", "name": md["label"], "n": 0,
                "parameters": md["declares"]["parameters"], "labels": md["declares"]["labels"],
                "defaults": [], "inline": False, "accessor": "", "result": md["declares"]["result"],
                "generics": [], "types": []}
        mc = json.loads(jobs.check({
            **mbase, "module": "M", "tree": md["tree"], "own": mown, "owner": None,
            "functions": {}, "types": {}, "type_names": {}, "variables": {}, "native": False}))
        self.assertEqual(mc["diagnostics"], [])
        self.assertIn("out_val = x;", mc["definition"])
        self.assertIn("if (!(out_val > 0)) abort();", mc["definition"])

    def test_callable_mini_language_and_misuse_is_refused(self):
        for expected, added in (
                (f"language/btrc.btrd:{ADDED}: 'badCallExpr': @callable(expression) doesn't match this feature's signature",
                 '\n@irreducible("badce x") @callable(expression)\nStatement badCallExpr(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badCallApply': @callable(apply) doesn't match this feature's signature",
                 '\n@irreducible("badca x") @callable(apply)\ni64 badCallApply(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badCallRef': @callable(reference) doesn't match this feature's signature",
                 '\n@irreducible("badcr f") @callable(reference)\nClosure<R> badCallRef<R>(Function<R> f);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badCell': a @synthesized(cell) feature is `T name<T>(T value)`",
                 '\n@synthesized(cell)\ni64 badCell(i64 a, i64 b);\n'),
                (f"language/btrc.btrd:{ADDED}: @void on a type names one of its type parameters",
                 '\n@void(allow = Z)\ntype BadAllow<T>;\n')):
            with self.subTest(expected):
                self.refused(expected, added)
        # Standalone custom language with its own Func<R(P...)> syntax and `fn(x) -> expr` lambdas.
        tmp = tempfile.TemporaryDirectory(prefix="btrc-mini-fn-")
        self.addCleanup(tmp.cleanup)
        mini_dir = Path(tmp.name)
        (mini_dir / "mini.btrd").write_text(
            '@root(Decl)\nlanguage mini;\nnode Decl;\nnode Stmt;\nnode Block;\nnode Param;\n'
            'node FnParam;\nnode LamParam;\n'
            '@is(num) @range(-2147483648, 2147483647) type i32;\n'
            '@void type unit;\n'
            '@is(fn) @referenceCounted @void(allow = R) type BoxFn<R, P...>;\n'
            '@irreducible("name") Type<T> tn<T>(TypeName<T> name);\n'
            '@irreducible("type") FnParam fp<T>(Type<T> type);\n'
            '@irreducible("Func<res(params, ...)>") Type<BoxFn<R, P...>> fnType<R, P...>(Type<R> res, FnParam<P> params);\n'
            '@irreducible("type name") Param pDecl<T>(Type<T> type, @declares Variable<T> name);\n'
            '@irreducible("type name") LamParam lpTyped<T>(Type<T> type, @declares Variable<T> name);\n'
            '@irreducible("name") LamParam lpInf<T>(@declares Variable<T> name);\n'
            '@irreducible("fn name(params, ...) -> res body")\n'
            'Decl defFn<R>(@declares Function<R> name, Param params, Type<R> res, @body Block body);\n'
            '@irreducible("{ body ... }") @scope @terminates(body) Block blk(Stmt body);\n'
            '@irreducible("type name = value;") Stmt declVar<T>(Type<T> type, @declares Variable<T> name, @retains T value);\n'
            '@irreducible("value;") Stmt exprStmt<T>(T value);\n'
            '@irreducible("return value;") @terminates Stmt retVal<R>(@result R value);\n'
            '@irreducible("name") @lvalue T rd<T>(Variable<T> name);\n'
            '@irreducible("n") T lit<T : num>(Number<T> n);\n'
            '@irreducible("a + b", precedence = 12) T add<T : num>(T a, T b);\n'
            '@irreducible("fn(params, ...) -> body", precedence = 2) @callable(expression)\n'
            'BoxFn<R, P...> arrLam<R, P...>(LamParam params, @body R body);\n'
            '@irreducible("fn(params, ...) body", precedence = 2) @callable(statements)\n'
            'BoxFn<R, P...> blkLam<R, P...>(LamParam params, @body Block body);\n'
            '@irreducible("target(args, ...)", precedence = 15) @callable(apply)\n'
            'R callFn<R, P...>(BoxFn<R, P...> target, P args);\n'
            '@synthesized(cell) T cell<T>(T value);\n'
        )
        (mini_dir / "c.btrd").write_text(
            '@flags("-std=c11")\n@reserved("return")\n@separator("_")\n@probe("int main(void){return 0;}")\n'
            '@binary("+", precedence = 4, family = "add")\n'
            '@file("{includes:\\n}\\n{types:\\n}\\n{layouts:\\n}\\n{helpers:\\n}\\n{definitions:\\n}", extension = "c")\n'
            '@header("#include <{name}>")\n@escape("[ -~]", "\\\\{octal}")\ntarget c;\n'
            '@emit("int") type i32;\n@emit("void") type unit;\n'
            '@emit("{type} {name}") irreducible pDecl;\n@emit("{type} {name}") irreducible lpTyped;\n'
            '@emit("{T} {name}") irreducible lpInf;\n'
            '@emit("{res} {name}({params:, }) {body}") irreducible defFn;\n'
            '@emit("{{\\n\\t{body:\\n}\\n}}") irreducible blk;\n'
            '@emit("{type} {name} = {value};") irreducible declVar;\n'
            '@emit("{value};") irreducible exprStmt;\n@emit("return {value};") irreducible retVal;\n'
            '@emit("{name}") irreducible rd;\n@emit("{n}") irreducible lit;\n@emit("{a} + {b}") irreducible add;\n'
            '@emit("struct btrc_obj {{ long ref; void (*drop)(void *); }};") helper obj;\n'
            '@emit("static void drop_obj(void *p) {{ struct btrc_obj *o = p; if (o && o->ref > 0 && --o->ref == 0) {{ if (o->drop) o->drop(o); free(o); }} }}") @include("stdlib.h") helper drop;\n'
            '@emit("{name} *", types = "typedef struct {name} {name};", '
            'layouts = "struct {name} {{ struct btrc_obj o; {R} (*f)(void *{P.argParam+:, }); }};", '
            'helpers = "static inline {R} {name}_call({name} *c{P.argParam+:, }) {{ return c->f(c{P.argName+:, }); }}", '
            'retain = "({value})", release = "{helper.drop}({value});", keep = "({value})", drop = "{helper.drop}", '
            'struct = "{name}", call = "{name}_call", empty = "NULL") '
            '@include("stddef.h") type BoxFn;\n'
            '@emit("{T} a_{n}") helper argParam<T>;\n@emit("a_{n}") helper argName<T>;\n'
            '@emit("{BoxFn<R,P>.call}({target}{args+:, })") irreducible callFn;\n'
            '@emit("") irreducible arrLam;\n'
            '@emit("({BoxFn<R,P>})&{env}", '
            'staticDef = "static {R} {env}inv(void *e{params+:, }) {{ (void)e; {body:\\n} }}\\nstatic const {BoxFn<R,P>.struct} {env} = {{ {{-1, NULL}}, {env}inv }};", '
            'heapPlainDef = "typedef struct {{ {BoxFn<R,P>.struct} b; {fields:\\n} }} {env}t;\\nstatic {R} {env}inv(void *raw{params+:, }) {{ {env}t *e = raw; {body:\\n} }}\\nstatic {BoxFn<R,P>} {env}new({envParams:, }) {{ {env}t *c = calloc(1, sizeof(*c)); c->b.o.ref = 1; c->b.f = {env}inv; {inits:\\n} return ({BoxFn<R,P>})c; }}", '
            'heapDef = "", heapExpr = "{env}new({captureArgs:, })") @include("stdlib.h") irreducible blkLam;\n'
            '@emit("", makeLocal = "", declareBox = "", makeParam = "", makeOwned = "", deref = "{value}", '
            'release = "", envField = "", envParam = "", envInit = "", envDrop = "", '
            'plainField = "{T} {name};", plainParam = "{T} {name}", plainInit = "c->{name} = {name};", '
            'plainDrop = "", envRead = "e->{name}") irreducible cell;\n'
        )
        mbase = {"language": str(mini_dir), "identity": "mini-fn"}
        src = "fn run(i32 k) -> i32 {\n\tFunc<i32(i32)> addK = fn(x) -> x + k;\n\treturn addK(5);\n}\n"
        mp = json.loads(jobs.parse({**mbase, "source": src}))
        self.assertEqual(mp["diagnostics"], [])
        md = mp["declarations"][0]
        mown = {"module": "M", "package": "M", "name": md["label"], "n": 0,
                "parameters": md["declares"]["parameters"], "labels": md["declares"]["labels"],
                "defaults": [], "inline": False, "accessor": "", "result": md["declares"]["result"],
                "generics": [], "types": []}
        mc = json.loads(jobs.check({
            **mbase, "module": "M", "tree": md["tree"], "own": mown, "owner": None,
            "functions": {}, "types": {}, "type_names": {}, "variables": {}, "native": False}))
        self.assertEqual(mc["diagnostics"], [])
        self.assertIn("M_run_fn_0_new(k)", mc["definition"])
        self.assertIn("BoxFn_2_i32_0_i32_0_call(addK, 5)", mc["definition"])
        # Load-time cross-feature & target template validation for @callable / @synthesized(cell).
        from btrc import loader
        for bad_lang, bad_c, expected in (
                ((mini_dir / "mini.btrd").read_text().replace("@synthesized(cell) T cell<T>(T value);\n", ""),
                 (mini_dir / "c.btrd").read_text(),
                 "@callable(statements) requires a @synthesized(cell) feature"),
                ((mini_dir / "mini.btrd").read_text().replace(
                    '@irreducible("fn(params, ...) body", precedence = 2) @callable(statements)\n'
                    'BoxFn<R, P...> blkLam<R, P...>(LamParam params, @body Block body);\n', ""),
                 (mini_dir / "c.btrd").read_text(),
                 "@callable(expression) requires @callable(statements)"),
                ((mini_dir / "mini.btrd").read_text(),
                 (mini_dir / "c.btrd").read_text().replace('heapExpr = "{env}new({captureArgs:, })"', ""),
                 "'blkLam' requires named template `heapExpr`"),
                ((mini_dir / "mini.btrd").read_text(),
                 (mini_dir / "c.btrd").read_text().replace('makeLocal = "", ', ""),
                 "'cell' requires named template `makeLocal`")):
            bad_dir = Path(tempfile.mkdtemp(prefix="btrc-mini-bad-"))
            self.addCleanup(shutil.rmtree, bad_dir)
            (bad_dir / "mini.btrd").write_text(bad_lang)
            (bad_dir / "c.btrd").write_text(bad_c)
            with self.subTest(expected):
                with self.assertRaises(loader.LanguageError) as err:
                    jobs.target_of({"language": str(bad_dir), "identity": f"bad-{bad_dir.name}"})
                self.assertIn(expected, str(err.exception))

    def test_ownership_concurrency_and_bounds_annotations_misuse_and_mini_language(self):
        for expected, added in (
                (f"language/btrc.btrd:{ADDED}: 'badWeakCat': @weak names a declared category",
                 '\n@irreducible("badw m") @weak(noSuchCat)\nMember badWeakCat(Member m);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badWeakExpr': @weak goes on a wrapper, a variable "
                 "declaration or a read of a variable",
                 '\n@irreducible("badw2 x") @weak\ni64 badWeakExpr(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badClosesExpr': @closes goes on a feature that wraps a member, signature or parameter",
                 '\n@irreducible("badc x") @closes\ni64 badClosesExpr(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badConstraint': @constraint wraps a member with `TypeName` and `OfType` parameters",
                 '\n@irreducible("badcon m") @constraint\nMember badConstraint(Member m);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badBoundsMin': @bounds(min) wraps code with 1 `Number` parameter(s)",
                 '\n@irreducible("badmin m") @bounds(min)\nMember badBoundsMin(Member m);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badBoundsRange': @bounds(range) wraps code with 2 `Number` parameter(s)",
                 '\n@irreducible("badrng n m") @bounds(range)\nMember badBoundsRange(Number<i64> n, Member m);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badBoundsLt': @bounds(lt) goes on a two-operand expression",
                 '\n@irreducible("badlt x") @bounds(lt)\nbool badBoundsLt(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badProvenIdx': @proven(index) wraps a member with 2 `Name` parameter(s)",
                 '\n@irreducible("badpi f m") @proven(index)\nMember badProvenIdx(Name f, Member m);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badProvenNz': @proven(nonzero) wraps a member with 1 `Name` parameter(s)",
                 '\n@irreducible("badpnz m") @proven(nonzero)\nMember badProvenNz(Member m);\n'),
                (f"language/btrc.btrd:{ADDED + 1}: @forbids goes on `feature` or `value`, not on `Name`",
                 '\n@irreducible("badpf n")\nStatement badParamForbids(@forbids(throws) Name n);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badParamForbidsStr': @forbids takes a word",
                 '\n@irreducible("badpf2 x")\nStatement badParamForbidsStr(@forbids("throws") i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'badTrace': @trace goes on a `@memberOf` `Field` parameter",
                 '\n@irreducible("badtr f")\nMember badTrace(@trace Field<i64> f);\n'),
                (f"{declared('ownership.btrd', 'weakDeclare')}: a language has one @weak variable declaration feature",
                 '\n@irreducible("dupw type name = value;") @weak(object)\nStatement dupWeak<T>(Type<T> type, @declares Variable<T> name, T value);\n')):
            with self.subTest(expected):
                self.refused(expected, added)
        # Missing required @weak target template (`load`/`store`/`release`) is refused at load time.
        ws_bad = self.workspace("Hello")
        rt_path = ws_bad.own_language() / "targets" / "c" / "runtime.btrd"
        rt_path.write_text(rt_path.read_text().replace('\tload = "({T}){helper.weakLoad}({expr})",\n', ""))
        bad_res = ws_bad.build()
        self.assertIsNone(bad_res.executable)
        self.assertTrue(any("'weakDeclare' requires named template `load`" in d for d in bad_res.diagnostics),
                        bad_res.diagnostics)
        # Custom @closes wrapper with a non-btrc keyword (`consumes`) uses its own label in diagnostics.
        ws_cl = self.language(
            language='\n@irreducible("consumes member") @closes\nMember consumesMember(Member member);\n'
                     '\n@irreducible("consumes parameter") @closes\nParameter consumesParam(Parameter parameter);\n',
            target='\n@emit("{member}")\nirreducible consumesMember;\n@emit("{parameter}")\nirreducible consumesParam;\n',
            corpus="Gallery",
        )
        ws_cl.main("bad(i64(1));", before="void bad(consumes i64 x) {}\n")
        cl_res = ws_cl.build()
        self.assertIsNone(cl_res.executable)
        self.assertTrue(any("error E0141:" in d and "'consumes'" in d for d in cl_res.diagnostics), cl_res.diagnostics)
        # Standalone custom language proving @bounds(min, lt) + pure dead-branch replacement without btrc names.
        tmp = tempfile.TemporaryDirectory(prefix="btrc-mini-bnd-")
        self.addCleanup(tmp.cleanup)
        mini_dir = Path(tmp.name)
        (mini_dir / "mini.btrd").write_text(
            '@root(Decl)\nlanguage mini;\nnode Decl;\nnode Stmt;\nnode Param;\n'
            '@is(num) @range(-2147483648, 2147483647) type i32;\n@is(bool) type bool;\n'
            '@irreducible("fn name(params, ...) -> res { body ... }")\n'
            'Decl fn<R>(@declares Function<R> name, Param params, Type<R> res, @body Stmt body);\n'
            '@irreducible("atLeast(low) p") @bounds(min)\nParam atLeast(Number<i32> low, Param p);\n'
            '@irreducible("type name")\nParam param<T>(Type<T> type, @declares Variable<T> name);\n'
            '@irreducible("when (cond) { yes ... } else { no ... }") @terminates(yes, no)\n'
            'Stmt branch(bool cond, @whenTrue(cond) Stmt yes, @whenFalse(cond) Stmt no);\n'
            '@irreducible("return value;") @terminates\nStmt ret<R>(@result R value);\n'
            '@irreducible("name")\nType<T> tn<T>(TypeName<T> name);\n'
            '@irreducible("name")\n@lvalue T rd<T>(Variable<T> name);\n'
            '@irreducible("a < b", precedence = 6) @bounds(lt)\nbool lt(i32 a, i32 b);\n'
            '@irreducible("n")\nT lit<T : num>(Number<T> n);\n'
        )
        (mini_dir / "c.btrd").write_text(
            '@flags("-std=c11")\n@reserved("return")\n@separator("_")\n@probe("int main(void){return 0;}")\n'
            '@binary("<", precedence = 6, family = "rel")\n'
            '@file("{includes:\\n}\\n{definitions:\\n}", extension = "c")\n@header("#include <{name}>")\n'
            '@escape("[ -~]", "\\\\{octal}")\ntarget c;\n'
            '@emit("int") type i32;\n@emit("int") type bool;\n'
            '@emit("{p}") irreducible atLeast;\n@emit("{type} {name}") irreducible param;\n'
            '@emit("{res} {name}({params:, }) {{\\n\\t{body:\\n}\\n}}") irreducible fn;\n'
            '@emit("if ({cond}) {{\\n\\t{yes:\\n}\\n}} else {{\\n\\t{no:\\n}\\n}}") irreducible branch;\n'
            '@emit("return {value};") irreducible ret;\n@emit("{name}") irreducible rd;\n'
            '@emit("{a} < {b}") irreducible lt;\n@emit("{n}") irreducible lit;\n'
        )
        mbase = {"language": str(mini_dir), "identity": "mini-bnd"}
        src = "fn clamp(atLeast(1) i32 x) -> i32 { when (x < 0) { return 99; } else { return x; } }\n"
        mp = json.loads(jobs.parse({**mbase, "source": src}))
        self.assertEqual(mp["diagnostics"], [])
        md = mp["declarations"][0]
        mown = {"module": "M", "package": "M", "name": md["label"], "n": 0,
                "parameters": md["declares"]["parameters"], "labels": md["declares"]["labels"],
                "defaults": [], "inline": False, "accessor": "", "result": md["declares"]["result"],
                "param_ranges": md["declares"].get("param_ranges", []), "generics": [], "types": []}
        mc = json.loads(jobs.check({
            **mbase, "module": "M", "tree": md["tree"], "own": mown, "owner": None,
            "functions": {}, "types": {}, "type_names": {}, "variables": {}, "native": False}))
        self.assertEqual(mc["diagnostics"], [])
        self.assertNotIn("return 99;", mc["definition"])
        self.assertIn("return x;", mc["definition"])

    def test_target_profile_flags_and_line_directive_validation(self):
        from btrc.build import build
        # Valid @flags(..., profile = ...) and @file(..., line = ...) compile cleanly on a copied language.
        ws = self.workspace()
        c_btrd = ws.own_language() / "targets" / "c.btrd"
        c_btrd.write_text(c_btrd.read_text().replace(
            '@flags("-O2", profile = release)',
            '@flags("-O2", profile = release)\n@flags("-O1", profile = custom)', 1))
        res = build(ws.package, ws.store, language=ws.language, profile="custom")
        self.assertEqual(res.diagnostics, [])
        # Misuse: invalid @file line placeholder is rejected at load time.
        bad = self.workspace()
        bad_c = bad.own_language() / "targets" / "c.btrd"
        bad_c.write_text(bad_c.read_text().replace('line = "#line {line} \\"{file}\\""',
                                                   'line = "#line {lineno} \\"{file}\\""', 1))
        res_bad = build(bad.package, bad.store, language=bad.language)
        self.assertTrue(any("{line}" in d and "{file}" in d for d in res_bad.diagnostics), res_bad.diagnostics)
        # Misuse: empty @flags profile name is rejected at load time.
        bad2 = self.workspace()
        bad2_c = bad2.own_language() / "targets" / "c.btrd"
        bad2_c.write_text(bad2_c.read_text().replace('@flags("-O2", profile = release)',
                                                     '@flags("-O2", profile = "")', 1))
        res_bad2 = build(bad2.package, bad2.store, language=bad2.language)
        self.assertTrue(any("non-empty name" in d for d in res_bad2.diagnostics), res_bad2.diagnostics)

    def test_extern_gating_platform_error_and_memory_range(self):
        from btrc.build import build
        # Hand-written code (even in a @native package) cannot use @extern features (E0123).
        ws = self.workspace()
        ws.write("Bad.btrc", '@externHeader("unistd.h");\npublic i32 f() { return @externErrno; }\n')
        res = build(ws.package, ws.store, language=ws.language)
        self.assertTrue(any("E0123" in d for d in res.diagnostics), res.diagnostics)
        ws_nat = self.workspace()
        (ws_nat.package / "package.btrd").write_text("@native\npackage Hello;\n")
        ws_nat.write("Bad.btrc", 'public i32 f() { return @externErrno; }\n')
        res_nat = build(ws_nat.package, ws_nat.store, language=ws_nat.language)
        self.assertTrue(any("E0123" in d for d in res_nat.diagnostics), res_nat.diagnostics)
        # PlatformError and MemoryRange<T> work cleanly in Core with 0 new @native supplied functions.
        ws_ok = self.workspace("Gallery")
        ws_ok.main(
            "MemoryRange<i64> r = MemoryRange.allocate<i64>(4);",
            "r.fill(7);",
            "r[2] = 99;",
            "MemoryRange<i64> s = r.slice(1, 2);",
            "Console.print(s.length);",
            "Console.print(s[0]);",
            "Console.print(s[1]);",
            "string txt = \"hi\";",
            "MemoryRange<u8> nb = txt.toNullTerminatedBytes();",
            "Console.print(nb.length);",
            "Console.print(string.fromBytes(nb, 2));",
            "try {",
            "\tthrow PlatformError(\"open\", 2);",
            "} catch (PlatformError e) {",
            "\tConsole.print(e.operation);",
            "\tConsole.print(e.code);",
            "\tConsole.print(e.message());",
            "}",
        )
        res_ok = build(ws_ok.package, ws_ok.store, language=ws_ok.language)
        self.assertEqual(res_ok.diagnostics, [])
        self.assertEqual(ws_ok.output(res_ok), ["2", "7", "99", "3", "hi", "open", "2", "open failed (2)"])
        # Schema misuse: @surface, @extern, @reader, @syntax, @map, @extends arity, and broken built-in conventions
        # are all rejected at load time (never silently ignored or deferred).
        for fname, snippet in (
            ("language/bindings.btrd", '\n@surface("x")\n@irreducible("zzz")\nDeclaration badSurf();\n'),
            ("language/bindings.btrd", '\n@extern\ntype BadExtType;\n'),
            ("conventions/c.btrd", '\n@map(foreign = "x", to = "i32")\nsyntax badMapOnSyn;\n'),
            ("conventions/c.btrd", '\n@syntax("x")\ntypeMap badSynOnMap;\n'),
            ("conventions/c.btrd", '\n@syntax("x", extra = "ignored")\nsyntax badNamedSyn;\n'),
            ("conventions/c.btrd", '\n@syntax(123)\nsyntax badIntSyn;\n'),
            ("conventions/c.btrd", '\n@map("pos_ignored", foreign = "x", to = "i32")\ntypeMap badPosMap;\n'),
            ("conventions/c.btrd", '\n@reader(invalid_reader)\nconvention badReaderConv;\n'),
            ("conventions/c.btrd", '\n@map(pattern = "[unclosed", ownership = "rc")\nhandle badRegexHandle;\n'),
            ("language/btrc.btrd", '\n@irreducible("badext t")\nDeclaration badExt<T>(@extends(c) Type<T> t);\n'),
        ):
            bad_s = self.workspace()
            bad_b = bad_s.own_language() / fname
            bad_b.write_text(bad_b.read_text() + snippet)
            res_s = build(bad_s.package, bad_s.store, language=bad_s.language)
            self.assertTrue(any("E0003" in d for d in res_s.diagnostics), (fname, res_s.diagnostics))

    def test_conventions_inheritance_custom_file_and_error_rejection(self):
        import tempfile
        from btrc import conventions
        from btrc.reader import LanguageError
        loaded = jobs.language({"language": str(ROOT / "spec"), "identity": "conv-test"})
        convs = conventions.load_conventions(loaded)
        self.assertEqual(set(convs), {"c", "posix", "apple", "windows", "android", "web"})
        self.assertEqual(convs["apple"].reader, "c")
        self.assertEqual(convs["android"].reader, "java")
        self.assertEqual(convs["web"].reader, "webidl")
        # Inheritance apple -> posix -> c merges scalar maps, handles, and syntax tables.
        self.assertEqual(convs["apple"].type_maps["int"]["to"], "i32")
        self.assertEqual(convs["apple"].type_maps["pid_t"]["to"], "i32")
        self.assertEqual(convs["apple"].type_maps["CFIndex"]["to"], "i64")
        self.assertIn("CF_RETURNS_RETAINED", convs["apple"].syntax_set("returns_retained"))
        self.assertIn("typedef", convs["apple"].syntax_set("type_decl"))
        # Surface templates load cleanly.
        surf = conventions.load_surface(loaded)
        self.assertIn("{headers}", surf.main("module"))
        self.assertIn("{dtor_body}", surf.main("handle"))
        # Package-local custom convention extending `c`.
        with tempfile.TemporaryDirectory(prefix="btrc-conv-") as tmp:
            custom = Path(tmp) / "mylib.btrd"
            custom.write_text(
                '@extends(c)\nconvention mylib;\n'
                '@map(foreign = "my_id_t", to = "u64")\ntypeMap m_id;\n'
                r'@map(pattern = "^MyObj\\s*\\*$", name = "MyObj", ownership = "unique", release = "my_free", rawType = "Address<u8>")' + '\n'
                'handle m_obj;\n'
            )
            with_custom = conventions.load_conventions(loaded, [custom])
            self.assertEqual(with_custom["mylib"].reader, "c")
            self.assertEqual(with_custom["mylib"].type_maps["my_id_t"]["to"], "u64")
            self.assertEqual(with_custom["mylib"].type_maps["size_t"]["to"], "i64")
            # Cycle rejection (E0003 / LanguageError).
            cyc_a = Path(tmp) / "cyc_a.btrd"
            cyc_b = Path(tmp) / "cyc_b.btrd"
            cyc_a.write_text("@extends(cyc_b)\nconvention cyc_a;\n")
            cyc_b.write_text("@extends(cyc_a)\nconvention cyc_b;\n")
            with self.assertRaisesRegex(LanguageError, "cycle"):
                conventions.load_conventions(loaded, [cyc_a, cyc_b])
            # Reader conflict rejection.
            bad_r = Path(tmp) / "bad_r.btrd"
            bad_r.write_text("@extends(c) @reader(java)\nconvention bad_r;\n")
            with self.assertRaisesRegex(LanguageError, "conflicts"):
                conventions.load_conventions(loaded, [bad_r])

    def test_generate_schema_row_render_meta_misuse_is_refused(self):
        import json
        from btrc import gen_btrd

        base = {"language": str(ROOT / "spec"), "identity": "gen-meta-test", "module": "T.M",
                "data": [], "target_rows": []}
        ok_tpl = ("t.btrd", '@render("file", body = "public i64 f() {{ return 0; }}\\n")\nrender file;\n')
        ok_sch = ("s.btrd", '@schema(fields = "v")\nschema s;\n')
        for label, schemas, tpl, expected in (
                ("undeclared ann on schema", [("s.btrd", '@bogusAnn\n@schema(fields = "v")\nschema s;\n')],
                 ok_tpl, "no annotation @bogusAnn"),
                ("string positional on schema", [("s.btrd", '@schema("junk", fields = "v")\nschema s;\n')],
                 ok_tpl, "positional argument must be a word"),
                ("integer positional on schema", [("s.btrd", '@schema(42, fields = "v")\nschema s;\n')],
                 ok_tpl, "positional argument must be a word"),
                ("unknown word on schema", [("s.btrd", '@schema(typo, fields = "v")\nschema s;\n')],
                 ok_tpl, "no word `typo`"),
                ("unknown named on schema", [("s.btrd", '@schema(fields = "v", badKey = "1")\nschema s;\n')],
                 ok_tpl, "no value named `badKey`"),
                ("invalid complete flag", [("s.btrd", '@schema(fields = "v", join = "a", complete = "maybe")\nschema s;\n')],
                 ok_tpl, "invalid @schema complete"),
                ("undeclared ann on row", [("s.btrd", '@schema(fields = "v")\nschema s;\n@fake\n@row("s", v = "1")\nrow a;\n')],
                 ok_tpl, "no annotation @fake"),
                ("extra pos on row", [("s.btrd", '@schema(fields = "v")\nschema s;\n@row("s", "extra", v = "1")\nrow a;\n')],
                 ok_tpl, "takes 1 values"),
                ("undeclared ann on render", [ok_sch],
                 ("t.btrd", '@fake\n@render("file", body = "")\nrender file;\n'), "no annotation @fake"),
                ("unknown named on render", [ok_sch],
                 ("t.btrd", '@render("file", body = "", badOpt = "1")\nrender file;\n'), "no value named `badOpt`"),
                ("extra pos on render", [ok_sch],
                 ("t.btrd", '@render("file", "extra", body = "")\nrender file;\n'), "takes 1 values"),
        ):
            with self.subTest(label):
                res = json.loads(gen_btrd.run_gen_job({**base, "schemas": schemas, "template": tpl}))
                self.assertTrue(any(expected in d[4] for d in res["diagnostics"]), res["diagnostics"])

    def test_derives_align_mutating_and_layout_annotations_and_mini_language(self):
        import subprocess
        from btrc.build import build
        from btrc.loader import load
        from btrc.reader import LanguageError

        def load_copy(rel: str, old: str, new: str):
            with tempfile.TemporaryDirectory(prefix="btrc-ann-err-") as d:
                dst = Path(d) / "spec"
                shutil.copytree(ROOT / "spec", dst)
                p = dst / rel
                txt = p.read_text()
                self.assertIn(old, txt)
                p.write_text(txt.replace(old, new, 1))
                load(dst)

        for label, path, old, new, expected in (
            ("layout non-pow2", "language/btrc.btrd", "@layout(4, 4)", "@layout(4, 3)", "power-of-two"),
            ("layout zero", "language/btrc.btrd", "@layout(4, 4)", "@layout(0, 4)", "positive size"),
            ("derives non-gen", "language/btrc.btrd", "@layout(4, 4)\ntype i32;",
             "@layout(4, 4)\n@derives(plain)\ntype i32;", "generic type"),
            ("derives neg min", "language/structs.btrd", "minFields = 1", "minFields = -1", "minFields"),
            ("derives non-type", "language/structs.btrd", '@irreducible("@alignOf<type>()")',
             '@derives(plain)\n@irreducible("@alignOf<type>()")', "declares a type"),
            ("align no num", "language/structs.btrd",
             '@irreducible("@align(alignment) declaration") @align\nDeclaration alignDeclaration(Number<i64> alignment, Declaration declaration);',
             '@irreducible("@align declaration") @align\nDeclaration alignDeclaration(Declaration declaration);', "one `Number`"),
            ("mut non-wrap", "language/structs.btrd", '@irreducible("@alignOf<type>()")',
             '@mutating\n@irreducible("@alignOf<type>()")', "wraps a member"),
        ):
            with self.subTest(misuse=label):
                with self.assertRaisesRegex(LanguageError, expected):
                    load_copy(path, old, new)

        with tempfile.TemporaryDirectory(prefix="btrc-mini-rec-") as td:
            tmp, spec = Path(td), Path(td) / "spec"
            (spec / "language").mkdir(parents=True)
            (spec / "targets").mkdir()
            (spec / "schema.btrd").write_text((ROOT / "spec" / "schema.btrd").read_text())
            (spec / "language" / "mini.btrd").write_text(
                "@root(Decl) language mini; node Decl; node Stmt; node Mem; node Param;\n"
                "@is(num, pod) @range(-2147483648, 2147483647) @layout(4, 4) type int;\n"
                "@void type void;\n@irreducible(\"name\") Type<T> typeName<T>(TypeName<T> name);\n"
                "@irreducible(\"fn name() { body ... }\") @entry Decl fn(@declares Function<int> name, @body Stmt body);\n"
                "@is(rec) @derives(pod, minFields = 1) @referenceCounted(members)\n"
                "@irreducible(\"rec name { members ... }\") Decl recDecl<O>(@declares TypeName<O> name, Mem members);\n"
                "@align @irreducible(\"align(bytes) decl\") Decl alignDecl(Number<int> bytes, Decl decl);\n"
                "@irreducible(\"type name;\") Mem fieldDecl<T>(Type<T> type, @declares Field<T> name);\n"
                "@mutating @irreducible(\"mut mem\") Mem mutMem(Mem mem);\n"
                "@constructor @irreducible(\"name(params, ...) { body ... }\")\n"
                "Mem ctor<O : rec>(@self O self, @declares Function<O> name, Param params, @body Stmt body);\n"
                "@irreducible(\"type name\") Param param<T>(Type<T> type, @declares Variable<T> name);\n"
                "@irreducible(\"void name() { body ... }\") Mem meth<O : rec>(@self O self, @declares Function<void> name, @body Stmt body);\n"
                "@irreducible(\"let type name = value;\") Stmt letS<T>(Type<T> type, @declares Variable<T> name, @retains T value);\n"
                "@irreducible(\"value;\") Stmt exprS<T>(T value);\n"
                "@irreducible(\"return value;\") @terminates Stmt ret<R>(@result R value);\n"
                "@irreducible(\"left = value\", precedence = 1) void assign<T>(@lvalue T left, @retains T value);\n"
                "@irreducible(\"name\") @lvalue T read<T>(Variable<T> name);\n"
                "@irreducible(\"obj.field\", precedence = 10) @lvalue T fld<O : rec, T>(O obj, @memberOf(obj) Field<T> field);\n"
                "@irreducible(\"fn(args, ...)\") R call<R>(Function<R> fn, Arguments args);\n"
                "@irreducible(\"obj.m(args, ...)\", precedence = 10) R callM<O : rec, R>(O obj, @memberOf(obj) Function<R> m, Arguments args);\n"
                "@irreducible(\"digits\") T numLit<T : num>(Number<T> digits);\n"
                "@irreducible(\"a + b\", precedence = 4) T add<T : num>(T a, T b);\n"
                "@irreducible(\"alignof(type)\") int alignOf<T : pod>(Type<T> type);\n"
            )
            (spec / "targets" / "c.btrd").write_text(
                '@flags("-std=c11", "-pedantic-errors")\n@separator("__")\n@probe("int main(void) { return 0; }\\n")\n'
                '@file("{includes:\\n}\\n{types:\\n}\\n{layouts:\\n}\\n{declarations:\\n}\\n{definitions:\\n}\\n", extension = "c")\n'
                '@header("#include <{name}>")\n@default\ntarget c;\n'
                '@emit("int32_t") @include("stdint.h") type int;\n@emit("void") type void;\n'
                '@emit("int main(void) {{\\n\\t{body:\\n}\\n}}") irreducible fn;\n'
                '@emit("", types = "typedef struct {name} {name};", layouts = "struct {name} {{\\n\\tunion {{ _Alignas({align}) struct {{ {members:\\n} }}; }};\\n}};", type = "{name}") @include("stdalign.h") irreducible recDecl;\n'
                '@emit("{decl}") irreducible alignDecl;\n@emit("{type} {name};") irreducible fieldDecl;\n'
                '@emit("{mem}", deref = "(*{name})") irreducible mutMem;\n'
                '@emit("{O} {name}({params:, |void}) {{\\n\\t{O} {self}__ = {{ 0 }};\\n\\t{O} *{self} = &{self}__;\\n\\t{body:\\n}\\n\\treturn {self}__;\\n}}", declarations = "{O} {name}({params:, |void});") irreducible ctor;\n'
                '@emit("{type} {name}") irreducible param;\n'
                '@mutating @emit("void {name}({O} *{self}) {{\\n\\t{body:\\n}\\n}}", declarations = "void {name}({O} *{self});") irreducible meth;\n'
                '@emit("void {name}({O} {self}) {{\\n\\t{body:\\n}\\n}}", declarations = "void {name}({O} {self});") irreducible meth;\n'
                '@emit("{type} {name} = {value};") irreducible letS;\n@emit("{value};") irreducible exprS;\n'
                '@emit("return {value};") irreducible ret;\n@emit("{left} = {value}") irreducible assign;\n'
                '@emit("{name}") irreducible read;\n@emit("{obj}.{field}") irreducible fld;\n'
                '@emit("{fn}({args:, })") irreducible call;\n'
                '@mutating @emit("{m}(&({obj}))") irreducible callM;\n@emit("{m}({obj})") irreducible callM;\n'
                '@emit("{digits}") irreducible numLit;\n@emit("{a} + {b}") irreducible add;\n'
                '@emit("((int32_t)_Alignof({type}))") @include("stdalign.h") irreducible alignOf;\n'
            )
            pkg = tmp / "MiniApp"
            pkg.mkdir()
            (pkg / "package.btrd").write_text("package MiniApp;\n")
            (pkg / "Main.mini").write_text(
                "align(16) rec Box { int x; mut void bump() { self.x = self.x + 1; } }\n"
                "fn main() { let Box b = Box(41); b.bump(); return b.x + alignof(Box); }\n"
            )
            res = build(pkg, tmp / "store", language=spec, jobs=1)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(subprocess.run([res.executable], check=False).returncode, 58)

    def test_an_annotation_that_a_program_declares_takes_any_form(self):
        """`node Annotation`: a feature declares one with @declares, and uses one where a pattern has `@name`."""
        workspace = self.language(
            '\n@irreducible("rule @name without first[[, rest]] ...;") @contextual("rule", "without")\n'
            "Declaration shortRule(ForbiddenEffect first, ForbiddenEffect rest,\n\t@declares Annotation name);\n",
            '\n@emit("")\nirreducible shortRule;\n', corpus="Gallery")
        before = "annotation @network;\n\nrule @calm without @network, @throws;\n\n@network void send() {}\n\n"
        workspace.main("mix();", before=before + "@calm void mix() {\n\tsend();\n}\n\n")
        self.assertEqual(workspace.build().diagnostics, [
            "Program.btrc:8:2: error E0136: 'send' has effect 'network', forbidden here (network)"])
        workspace.main(before=before + "rule @nested without @calm;\n\n@quiet void other() {}\n\n")
        self.assertEqual(workspace.build().diagnostics, [
            "Program.btrc:7:23: error E0139: '@calm' is a rule, and a rule forbids effects",
            "Program.btrc:9:2: error E0101: unknown annotation '@quiet'"])


if __name__ == "__main__":
    unittest.main()
