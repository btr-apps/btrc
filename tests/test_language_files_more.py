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
from test_build import ROOT, Workspace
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
            '\n@core("operator <>") @overload("a <> b", category = ISwappable)\n'
            'Function<R> operatorSwap<R>();\n'
            '\n@core("operator #") @overload("object # key")\n'
            'Function<R> operatorAt<R>();\n'
            '\n@core("operator #=") @overload("atSet")\n'
            'Function<void> operatorAtSet();\n'
            '\n@shorthand("a <> b", precedence = 12)\n'
            '@error("no \'<>\' takes these types")\n'
            'T swapFallback<T : number>(T a, T b);\n'
            '\n@core("object # key", precedence = 15) @assignable\n'
            'R atGet<O : object, K, R>(O object, K key, @overload Function<R> op);\n'
            '\n@setter(atGet)\n'
            'void atSet<O : object, K, V>(O object, K key, V value, @overload Function<void> op);\n'
        )
        target = (
            '\n@emit("{op}({object}, {key})")\ncore atGet;\n'
            '\n@emit("{op}({object}, {key}, {value})")\ncore atSet;\n'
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
                (f"language/btrc.btrd:{ADDED}: 'bad': a feature returning `Function` is a @core @overload feature with no "
                 "parameters",
                 '\n@core("operator ^^")\nFunction<R> bad<R>();\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @overload on a `Function` feature names one or more pattern strings",
                 '\n@core("operator ^^") @overload\nFunction<R> bad<R>();\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @overload on a feature goes on a `Function` feature with pattern strings, "
                 "or on a @shorthand expression with no values",
                 '\n@core("bad a") @overload("a + b")\ni64 bad(i64 a);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @overload on a feature goes on a `Function` feature with pattern strings, "
                 "or on a @shorthand expression with no values",
                 '\n@shorthand("bad a") @overload("a + b")\ni64 bad(i64 a) {\n\ta\n}\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @overload names unknown pattern or @setter 'nope'",
                 '\n@core("operator ^^") @overload("nope")\nFunction<R> bad<R>();\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @setter names an @assignable @core feature",
                 '\n@setter(add)\nvoid bad<T>(T a, T b);\n'),
                ("language/operators.btrd:52: 'indexSet': 'indexGet' already has a @setter",
                 '\n@setter(indexGet)\nvoid bad<T>(T a, T b);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': a @setter feature is an expression",
                 '\n@setter(indexGet)\nStatement bad<T>(T a, T b);\n')):
            with self.subTest(expected):
                self.refused(expected, added)

    def test_contextual_and_accessor_can_declare_multi_member_shorthands_in_btrd(self):
        added = (
            '\n@shorthand("type name reads value;") @contextual("reads")\n'
            'Member readProp<T>(Type<T> type, Name name, T value) {\n'
            '\t@get type name() { return value; }\n'
            '}\n'
            '\n@shorthand("cell type name = init;") @contextual("cell")\n'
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
                 '\n@core("bad x") @contextual("missing")\ni64 bad(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @contextual names identifier literals from the feature's pattern",
                 '\n@core("bad + x") @contextual("+")\ni64 bad(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @accessor goes on a wrapper feature or a feature accessing a `Function`",
                 '\n@core("bad x") @accessor(get)\ni64 bad(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: @accessor has no word `other`",
                 '\n@core("bad member") @accessor(other)\nMember bad(Member member);\n')):
            with self.subTest(expected):
                self.refused(expected, added)

    def test_default_value_named_argument_default_argument_and_inline_work_from_btrd(self):
        workspace = self.workspace("Hello")
        folder = workspace.own_language()
        btrc_path, c_path = folder / "language" / "btrc.btrd", folder / "targets" / "c.btrd"
        # Replace `@namedArgument` with leading-literal `.name = value`, add custom `@defaultValue` whose value
        # parameter isn't named `value`, use `{T}` in `@generated(defaultArgument)`, add a shorthand calling with
        # named args, add a custom `@inline` wrapper `fast`, and add `operator ..` (containing dots).
        btrc_text = btrc_path.read_text().replace(
            '@core("name = value") @namedArgument', '@core(".name = value") @namedArgument')
        btrc_text += (
            '\n@core("type name := expr") @defaultValue\n'
            'Parameter colonDefault<T>(Type<T> type, @declares Variable<T> name, @retains T expr,\n'
            '\t@defaultValue Function<void> owner, @defaultValue Number index);\n'
            '\n@core("fast declaration") @inline\n'
            'Declaration fastDecl(Declaration declaration);\n'
            '\n@shorthand("callWith(v)")\n'
            'i64 callWith(i64 v) {\n\tcompute(.b = v)\n}\n'
            '\n@core("operator ..") @overload("a .. b")\n'
            'Function<R> operatorRange<R>();\n'
            '\n@shorthand("a .. b", precedence = 10)\n'
            '@error("no \'..\' takes these types")\n'
            'T rangeFallback<T : number>(T a, T b);\n'
        )
        btrc_path.write_text(btrc_text)
        c_text = c_path.read_text().replace(
            '@emit("{owner}__default__{index}()")\ncore omittedArgument;',
            '@emit("(({T}){owner}__default__{index}())")\ncore omittedArgument;')
        c_text += (
            '\n@emit("{type} {name}", name = "{name}", type = "{type}",\n'
            '\tdefaults = "{type} {owner}__default__{index}(void) {{\\n\\treturn {expr};\\n}}",\n'
            '\tcleanup = "{type} {owner}__default__{index}(void) {{\\n\\t{before:\\n}\\n\\t{type} value__default = '
            '{expr};\\n\\t{cleanup:\\n}\\n\\treturn value__default;\\n}}",\n'
            '\tdefaultDeclarations = "{type} {owner}__default__{index}(void);")\n'
            'core colonDefault;\n'
            '\n@emit("{declaration.defaults}", declarations = "{declaration.inlineDeclarations}",\n'
            '\thelpers = "{declaration.inlineHelpers}")\n'
            'core fastDecl;\n'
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
                (f"language/btrc.btrd:{ADDED}: 'bad': a feature returning `Arguments` is a @core @namedArgument feature",
                 '\n@core("name : value")\nArguments bad<T>(Name name, T value);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': a @namedArgument feature is `Arguments name<T>(Name name, T value)`",
                 '\n@core("value") @namedArgument\nArguments bad<T>(T value);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': a language has one @namedArgument feature",
                 '\n@core("name : value") @namedArgument\nArguments bad<T>(Name name, T value);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': a @generated(defaultArgument) feature is `T name<T>(Function<T> owner, Number index)`",
                 '\n@generated(defaultArgument)\ni64 bad(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': a language has one @generated(defaultArgument) feature",
                 '\n@generated(defaultArgument)\nT bad<T>(Function<T> owner, Number index);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @defaultValue goes on a feature that declares a `Variable` with a value",
                 '\n@core("bad x") @defaultValue\ni64 bad(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @defaultValue on a parameter goes on a @defaultValue feature",
                 '\n@core("bad")\ni64 bad(@defaultValue Number n);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @inline goes on a feature that wraps a declaration",
                 '\n@core("bad x") @inline\ni64 bad(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @generated takes a word",
                 '\n@generated("temporary")\nT bad<T, V>(Variable<V> name, V value, T result);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @accessor takes a word",
                 '\n@core("bad member") @accessor("get")\nMember bad(Member member);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @logic takes a word",
                 '\n@core("bad a") @logic("negation")\nbool bad(bool a);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @implicit takes a word",
                 '\n@implicit("lossless")\ni64 bad(i32 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @referenceCounted goes on a feature that declares a type",
                 '\n@core("bad x") @referenceCounted\ni64 bad(i64 x);\n'),
                (f"language/btrc.btrd:{ADDED}: 'bad': @referenceCounted on a feature names its code parameters",
                 '\n@core("bad name") @referenceCounted(name)\nDeclaration bad<T>(@declares TypeName<T> name);\n'),
                (f"language/btrc.btrd:{ADDED}: 'loopProp' is recursive: its body expands to 'loopProp'",
                 '\n@shorthand("loop type name;") @contextual("loop")\n'
                 'Member loopProp<T>(Type<T> type, Name name) {\n\tloop type name;\n}\n'),
                (f"language/btrc.btrd:{ADDED + 4}: 'loopB' is recursive: its body expands to 'loopA'",
                 '\n@shorthand("loopA type name;") @contextual("loopA")\n'
                 'Member loopA<T>(Type<T> type, Name name) {\n\tloopB type name;\n}\n'
                 '@shorthand("loopB type name;") @contextual("loopB")\n'
                 'Member loopB<T>(Type<T> type, Name name) {\n\tloopA type name;\n}\n')):
            with self.subTest(expected):
                self.refused(expected, added)

    def test_structural_shorthand_backing_field_does_not_rename_parameter(self):
        # A structural shorthand whose literal backing field shares a name (`value`) with a setter parameter
        # must rename only the Field references, leaving the parameter and local variable intact.
        shorthand = (
            '\n@shorthand("cell type name;") @contextual("cell")\n'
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
            '@files(Decl)\nlanguage tiny;\nkind Decl;\nkind Param;\nkind Stmt;\n'
            '@is(value, number, integer, signed) @range(-2147483648, 2147483647)\ntype num;\n'
            '@void\ntype unit;\n'
            '@core("name")\nType<T> typeName<T>(TypeName<T> name);\n'
            '@core("type name")\nParam param<T>(Type<T> type, @declares Variable<T> name);\n'
            '@core("fn name(params, ...) -> result { body ... }")\n'
            'Decl func<R>(@declares Function<R> name, Param params, Type<R> result, @body Stmt body);\n'
            '@core("return value;") @ends\nStmt ret<R>(@result R value);\n'
            '@core("digits")\nT numLit<T : number>(Number<T> digits);\n'
            '@core("name") @assignable\nT readVar<T>(Variable<T> name);\n'
            '@core("(a)")\nT group<T>(T a);\n'
            '@core("a + b", precedence = 12)\nT add<T : number>(T a, T b);\n'
            '@core("a * b", precedence = 13)\nT mul<T : number>(T a, T b);\n'
            '@shorthand("twice a", precedence = 14)\nT twice<T : number>(T a) {\n\ta + a\n}\n'
            '@generated(temporary)\nT hold<T, V>(Variable<V> name, V value, T result);\n'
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
            '@emit("{name}: {type}")\ncore param;\n'
            '@emit("fn {name}({params:, }) -> {result} {{\\n\\t{body:\\n}\\n}}",\n'
            '\tprotos = "declare {name}({params:, }) -> {result}")\ncore func;\n'
            '@emit("ret {value}")\ncore ret;\n'
            '@emit("{digits}")\ncore numLit;\n'
            '@emit("{name}")\ncore readVar;\n'
            '@emit("{a}")\ncore group;\n'
            '@emit("{a} + {b}")\ncore add;\n'
            '@emit("{a} * {b}")\ncore mul;\n'
            '@emit("(let {name} = {value}; {result})")\ncore hold;\n'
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
        (lang_dir / "ir" / "extra.btrd").write_text('@emit("({a} * {b})")\ncore mul;\n')
        (lang_dir / "ir.btrd").write_text((lang_dir / "ir.btrd").read_text().replace('@emit("{a} * {b}")\ncore mul;\n', ""))
        base2 = {"language": str(lang_dir), "identity": "tiny-ir-split"}
        checked2 = json.loads(jobs.check({
            **base2, "module": "Demo.Math", "tree": decl["tree"], "own": own, "owner": None,
            "functions": {}, "types": {}, "type_names": {}, "variables": {}, "native": False}))
        self.assertEqual(checked2["diagnostics"], [])
        self.assertIn("((let a = x + 1; a + a) + y) * 3", checked2["definition"])
        (lang_dir / "ir" / "extra.btrd").write_text('@core("oops")\nnum oops();\n')
        with self.assertRaises(Exception) as err:
            jobs.language({"language": str(lang_dir), "identity": "tiny-ir-bad"})
        self.assertIn("a target's file declares no features", str(err.exception))

    def test_variadic_and_binds_misuse_is_refused(self):
        for expected, added in (
                ("language/btrc.btrd:749: a variadic type parameter must be last",
                 "\ntype BadVar<A..., B>;\n"),
                ("language/btrc.btrd:749: @flattens goes on a generic type with one type parameter",
                 "\n@flattens\ntype BadFlat<T...>;\n"),
                ("language/btrc.btrd:749: 'badPack': variadic parameter 'items' must repeat in the pattern",
                 '\n@core("pack items")\nvoid badPack<R...>(R items);\n'),
                ("language/btrc.btrd:749: 'badBinds': @binds names a type parameter or a `Function` parameter",
                 '\n@core("badb x")\nStatement badBinds(@binds(Unknown) Binding x);\n'),
                ("language/btrc.btrd:749: 'badBindNum': @binds on a `Number` parameter takes no values",
                 '\n@core("badn x")\nBinding badBindNum<T>(@declares Variable<T> x, @binds(T) Number index);\n'),
                ("language/btrc.btrd:749: 'badUnder': @underlying goes once on a feature that declares a type",
                 '\n@core("badu t")\nStatement badUnder<U : integer>(@underlying Type<U> t);\n'),
                ("language/btrc.btrd:749: 'badVarCat': @variant(category = ...) goes on a feature that declares a type",
                 '\n@core("badvc")\nStatement badVarCat(@variant(category = spare) Number n);\n'),
                ("language/btrc.btrd:749: 'badEndAll': @ends(all = ...) names a repeating code parameter",
                 '\n@core("bade x") @ends(all = x)\nStatement badEndAll(i64 x);\n'),
                ("language/btrc.btrd:749: 'badExh': @exhaustive requires a @matches value and a repeating @matches code "
                 "parameter",
                 '\n@core("badx x") @exhaustive\nStatement badExh(i64 x);\n'),
                ("language/btrc.btrd:749: 'badUnreach': a @generated(unreachable) feature is `Kind name()`",
                 '\n@generated(unreachable)\nStatement badUnreach(i64 x);\n'),
                ("language/btrc.btrd:749: 'badLeave': @leaves takes a word",
                 '\n@core("badl;") @leaves("loop")\nStatement badLeave();\n'),
                ("language/btrc.btrd:749: 'badVarFeat': @variant on a feature takes no named values",
                 '\n@core("badvf") @variant(category = spare)\nEnumVariant badVarFeat();\n'),
                ("language/btrc.btrd:749: 'badMatch': @matches value and code parameters require @exhaustive",
                 '\n@core("badm x { arms ... }")\nStatement badMatch<T>(@matches T x, @matches Case arms);\n'),
                ("language/btrc.btrd:749: 'badVarBind': variadic parameter 'b' must repeat in the pattern",
                 '\n@core("badvb b")\nStatement badVarBind<R...>(@binds(R) Binding b);\n'),
                ("language/btrc.btrd:749: 'badVarNum': @variant on a `Number` parameter needs a type, @variant, or @memberOf",
                 '\n@core("badvn;")\nStatement badVarNum(@variant Number n);\n'),
                ("language/btrc.btrd:749: 'badEndBoth': @ends(all = ...) names a repeating code parameter",
                 '\n@core("badeb { a ... } { b ... }") @ends(a, all = b)\nStatement badEndBoth(Statement a, Statement b);\n')):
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
                ("language/btrc.btrd:749: 'badEff': @effect takes a word",
                 '\n@core("badeff;") @effect("io")\nStatement badEff();\n'),
                ("language/btrc.btrd:749: 'badForb': @forbids takes a word",
                 '\n@core("badforb;") @forbids("io")\nStatement badForb();\n'),
                ("language/btrc.btrd:749: 'badRet': @retains on a feature goes on an expression",
                 '\n@core("badret;") @retains\nStatement badRet();\n'),
                ("language/btrc.btrd:749: 'badSub': @subtype names a declared type",
                 '\n@core("badsub t;")\nStatement badSub<T>(@subtype(NoSuchType) Type<T> t);\n'),
                ("language/btrc.btrd:749: 'badHandle': @handles names an effect and distinct `guarded`, `handlers`, `cleanup`",
                 '\n@core("badh a b") @handles(throws, guarded = a, handlers = a, cleanup = b)\n'
                 'Statement badHandle(Block a, Block b);\n'),
                ("language/btrc.btrd:749: 'badHandle2': @handles `guarded`, `handlers`, `cleanup` are code parameters "
                 "(with `handlers` and `cleanup` repeating)",
                 '\n@core("badh2 a b c") @handles(throws, guarded = a, handlers = b, cleanup = c)\n'
                 'Statement badHandle2(Block a, Block b, Block c);\n'),
                ("language/btrc.btrd:749: 'badCon': @contract(precondition) wraps code with one condition",
                 '\n@core("badc x") @contract(precondition)\nStatement badCon(bool x);\n'),
                ("language/btrc.btrd:749: 'badPost': @contract(postcondition) wraps code with one condition and one @result Variable",
                 '\n@core("badp x d") @contract(postcondition)\nDeclaration badPost(bool x, Declaration d);\n'),
                ("language/btrc.btrd:749: 'badRes': @result on a `Variable` goes on a @contract(postcondition) feature",
                 '\n@core("badr;")\nStatement badRes<R>(@result Variable<R> x);\n'),
                ("language/btrc.btrd:749: 'badHandWord': @handles names an effect and distinct `guarded`, `handlers`, `cleanup`",
                 '\n@core("badhw a b ... c ...") @handles("throws", guarded = a, handlers = b, cleanup = c)\n'
                 'Statement badHandWord(Block a, Block b, Block c);\n'),
                ("language/errors.btrd:67: 'tryStatement': a language has one @handles feature",
                 '\n@core("duph a b ... [[end c]]") @handles(throws, guarded = a, handlers = b, cleanup = c)\n'
                 'Statement dupHand(Block a, Catch b, Block c);\n')):
            with self.subTest(expected):
                self.refused(expected, added)
        # Custom effect, contract (pre + post with custom @result name), custom loop param hoisting, and @subtype.
        custom = (
            '\n@core("fails;") @effect(customFail)\nStatement doCustomFail();\n'
            '\n@core("@pure") @forbids(customFail)\nEffect pureEffect();\n'
            '\n@core("check (cond) d") @contract(precondition)\nDeclaration checkDecl(bool cond, Declaration d);\n'
            '\n@core("after (cond) d") @contract(postcondition)\n'
            'Declaration afterDecl<R>(bool cond, @result Variable<R> ans, Declaration d);\n'
            '\n@core("repeat (guard) body")\nStatement customLoop(bool guard, @loop Block body);\n'
            '\n@core("must type;")\nStatement mustSub<T : object>(@subtype(Error) Type<T> type);\n'
        )
        custom_c = (
            '\n@emit("(void)0;")\ncore doCustomFail;\n'
            '\n@emit("")\ncore pureEffect;\n'
            '\n@emit("{d}", check = "if (!({cond})) {{\\n\\t{helper.contract}(\\"custom check\\");\\n}}")\ncore checkDecl;\n'
            '\n@emit("{d}", check = "if (!({cond})) {{\\n\\t{helper.contract}(\\"custom post\\");\\n}}",'
            ' returnRef = "ans__ret", returnPost = "{{\\n\\t{ret} ans__ret = {value};\\n\\t{check:\\n}\\n\\t{cleanup:\\n}\\n\\treturn ans__ret;\\n}}",'
            ' returnPostVoid = "{check:\\n}\\n{cleanup:\\n}\\nreturn;")\ncore afterDecl;\n'
            '\n@emit("while ({guard}) {body}",'
            ' hoisted = "for (;;) {{\\n\\t{guard.before:\\n}\\n\\tbool g__{n} = {guard};\\n\\t{guard.after:\\n}\\n\\tif (!g__{n}) break;\\n\\t{body}\\n}}")\n'
            '@include("stdbool.h")\ncore customLoop;\n'
            '\n@emit("(void)0;")\ncore mustSub;\n'
        )
        self.prints(["7", "3"], "Console.print(ok(7));", "i64 n = 0; repeat (step(n) < 3) { n++; } Console.print(n);",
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
            '@files(Decl)\nlanguage mini;\nkind Decl;\nkind Stmt;\nkind Param;\n'
            '@is(num) @range(-2147483648, 2147483647) type i32;\n'
            '@core("fn name(params, ...) -> res { body ... }")\n'
            'Decl fn<R>(@declares Function<R> name, Param params, Type<R> res, @body Stmt body);\n'
            '@core("type name")\nParam param<T>(Type<T> type, @declares Variable<T> name);\n'
            '@core("post (cond) d") @contract(postcondition)\n'
            'Decl postDecl<R>(bool cond, @result Variable<R> out, Decl d);\n'
            '@core("return value;") @ends\nStmt ret<R>(@result R value);\n'
            '@core("name")\nType<T> tn<T>(TypeName<T> name);\n'
            '@core("name")\n@assignable T rd<T>(Variable<T> name);\n'
            '@core("a > b", precedence = 6)\nbool gt(i32 a, i32 b);\n'
            '@core("n")\nT lit<T : num>(Number<T> n);\n'
            '@is(bool) type bool;\n'
        )
        (mini_dir / "c.btrd").write_text(
            '@flags("-std=c11")\n@reserved("return")\n@separator("_")\n@probe("int main(void){return 0;}")\n'
            '@binary(">", precedence = 6, family = "rel")\n'
            '@file("{includes:\\n}\\n{definitions:\\n}", extension = "c")\n@header("#include <{name}>")\n'
            '@escape("[ -~]", "\\\\{octal}")\ntarget c;\n'
            '@emit("int") type i32;\n@emit("int") type bool;\n'
            '@emit("{type} {name}") core param;\n'
            '@emit("{res} {name}({params:, }) {{\\n\\t{body:\\n}\\n}}") core fn;\n'
            '@emit("{d}", check = "if (!({cond})) abort();", returnRef = "out_val",'
            ' returnPost = "{{\\n\\t{ret} out_val = {value};\\n\\t{check:\\n}\\n\\t{cleanup:\\n}\\n\\treturn out_val;\\n}}",'
            ' returnPostVoid = "{check:\\n}\\nreturn;") @include("stdlib.h") core postDecl;\n'
            '@emit("return {value};") core ret;\n@emit("{name}") core rd;\n'
            '@emit("{a} > {b}") core gt;\n@emit("{n}") core lit;\n'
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
                ("language/btrc.btrd:749: 'badCallExpr': @callable(expression) doesn't match this feature's signature",
                 '\n@core("badce x") @callable(expression)\nStatement badCallExpr(i64 x);\n'),
                ("language/btrc.btrd:749: 'badCallApply': @callable(apply) doesn't match this feature's signature",
                 '\n@core("badca x") @callable(apply)\ni64 badCallApply(i64 x);\n'),
                ("language/btrc.btrd:749: 'badCallRef': @callable(reference) doesn't match this feature's signature",
                 '\n@core("badcr f") @callable(reference)\nClosure<R> badCallRef<R>(Function<R> f);\n'),
                ("language/btrc.btrd:749: 'badCell': a @generated(cell) feature is `T name<T>(T value)`",
                 '\n@generated(cell)\ni64 badCell(i64 a, i64 b);\n'),
                ("language/btrc.btrd:749: @void on a type names one of its type parameters",
                 '\n@void(allow = Z)\ntype BadAllow<T>;\n')):
            with self.subTest(expected):
                self.refused(expected, added)
        # Standalone custom language with its own Func<R(P...)> syntax and `fn(x) -> expr` lambdas.
        tmp = tempfile.TemporaryDirectory(prefix="btrc-mini-fn-")
        self.addCleanup(tmp.cleanup)
        mini_dir = Path(tmp.name)
        (mini_dir / "mini.btrd").write_text(
            '@files(Decl)\nlanguage mini;\nkind Decl;\nkind Stmt;\nkind Block;\nkind Param;\n'
            'kind FnParam;\nkind LamParam;\n'
            '@is(num) @range(-2147483648, 2147483647) type i32;\n'
            '@void type unit;\n'
            '@is(fn) @referenceCounted @void(allow = R) type BoxFn<R, P...>;\n'
            '@core("name") Type<T> tn<T>(TypeName<T> name);\n'
            '@core("type") FnParam fp<T>(Type<T> type);\n'
            '@core("Func<res(params, ...)>") Type<BoxFn<R, P...>> fnType<R, P...>(Type<R> res, FnParam<P> params);\n'
            '@core("type name") Param pDecl<T>(Type<T> type, @declares Variable<T> name);\n'
            '@core("type name") LamParam lpTyped<T>(Type<T> type, @declares Variable<T> name);\n'
            '@core("name") LamParam lpInf<T>(@declares Variable<T> name);\n'
            '@core("fn name(params, ...) -> res body")\n'
            'Decl defFn<R>(@declares Function<R> name, Param params, Type<R> res, @body Block body);\n'
            '@core("{ body ... }") @scope @ends(body) Block blk(Stmt body);\n'
            '@core("type name = value;") Stmt declVar<T>(Type<T> type, @declares Variable<T> name, @retains T value);\n'
            '@core("value;") Stmt exprStmt<T>(T value);\n'
            '@core("return value;") @ends Stmt retVal<R>(@result R value);\n'
            '@core("name") @assignable T rd<T>(Variable<T> name);\n'
            '@core("n") T lit<T : num>(Number<T> n);\n'
            '@core("a + b", precedence = 12) T add<T : num>(T a, T b);\n'
            '@core("fn(params, ...) -> body", precedence = 2) @callable(expression)\n'
            'BoxFn<R, P...> arrLam<R, P...>(LamParam params, @body R body);\n'
            '@core("fn(params, ...) body", precedence = 2) @callable(statements)\n'
            'BoxFn<R, P...> blkLam<R, P...>(LamParam params, @body Block body);\n'
            '@core("target(args, ...)", precedence = 15) @callable(apply)\n'
            'R callFn<R, P...>(BoxFn<R, P...> target, P args);\n'
            '@generated(cell) T cell<T>(T value);\n'
        )
        (mini_dir / "c.btrd").write_text(
            '@flags("-std=c11")\n@reserved("return")\n@separator("_")\n@probe("int main(void){return 0;}")\n'
            '@binary("+", precedence = 4, family = "add")\n'
            '@file("{includes:\\n}\\n{types:\\n}\\n{layouts:\\n}\\n{helpers:\\n}\\n{definitions:\\n}", extension = "c")\n'
            '@header("#include <{name}>")\n@escape("[ -~]", "\\\\{octal}")\ntarget c;\n'
            '@emit("int") type i32;\n@emit("void") type unit;\n'
            '@emit("{type} {name}") core pDecl;\n@emit("{type} {name}") core lpTyped;\n'
            '@emit("{T} {name}") core lpInf;\n'
            '@emit("{res} {name}({params:, }) {body}") core defFn;\n'
            '@emit("{{\\n\\t{body:\\n}\\n}}") core blk;\n'
            '@emit("{type} {name} = {value};") core declVar;\n'
            '@emit("{value};") core exprStmt;\n@emit("return {value};") core retVal;\n'
            '@emit("{name}") core rd;\n@emit("{n}") core lit;\n@emit("{a} + {b}") core add;\n'
            '@emit("struct btrc_obj {{ long ref; void (*drop)(void *); }};") helper obj;\n'
            '@emit("static void drop_obj(void *p) {{ struct btrc_obj *o = p; if (o && o->ref > 0 && --o->ref == 0) {{ if (o->drop) o->drop(o); free(o); }} }}") @include("stdlib.h") helper drop;\n'
            '@emit("{name} *", types = "typedef struct {name} {name};", '
            'layouts = "struct {name} {{ struct btrc_obj o; {R} (*f)(void *{P.argParam+:, }); }};", '
            'helpers = "static inline {R} {name}_call({name} *c{P.argParam+:, }) {{ return c->f(c{P.argName+:, }); }}", '
            'retain = "({value})", release = "{helper.drop}({value});", keep = "({value})", drop = "{helper.drop}", '
            'struct = "{name}", call = "{name}_call", empty = "NULL") '
            '@include("stddef.h") type BoxFn;\n'
            '@emit("{T} a_{n}") helper argParam<T>;\n@emit("a_{n}") helper argName<T>;\n'
            '@emit("{BoxFn<R,P>.call}({target}{args+:, })") core callFn;\n'
            '@emit("") core arrLam;\n'
            '@emit("({BoxFn<R,P>})&{env}", '
            'staticDef = "static {R} {env}inv(void *e{params+:, }) {{ (void)e; {body:\\n} }}\\nstatic const {BoxFn<R,P>.struct} {env} = {{ {{-1, NULL}}, {env}inv }};", '
            'heapPlainDef = "typedef struct {{ {BoxFn<R,P>.struct} b; {fields:\\n} }} {env}t;\\nstatic {R} {env}inv(void *raw{params+:, }) {{ {env}t *e = raw; {body:\\n} }}\\nstatic {BoxFn<R,P>} {env}new({envParams:, }) {{ {env}t *c = calloc(1, sizeof(*c)); c->b.o.ref = 1; c->b.f = {env}inv; {inits:\\n} return ({BoxFn<R,P>})c; }}", '
            'heapDef = "", heapExpr = "{env}new({captureArgs:, })") @include("stdlib.h") core blkLam;\n'
            '@emit("", makeLocal = "", declareBox = "", makeParam = "", makeOwned = "", deref = "{value}", '
            'release = "", envField = "", envParam = "", envInit = "", envDrop = "", '
            'plainField = "{T} {name};", plainParam = "{T} {name}", plainInit = "c->{name} = {name};", '
            'plainDrop = "", envRead = "e->{name}") core cell;\n'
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
        # Load-time cross-feature & target template validation for @callable / @generated(cell).
        from btrc import loader
        for bad_lang, bad_c, expected in (
                ((mini_dir / "mini.btrd").read_text().replace("@generated(cell) T cell<T>(T value);\n", ""),
                 (mini_dir / "c.btrd").read_text(),
                 "@callable(statements) requires a @generated(cell) feature"),
                ((mini_dir / "mini.btrd").read_text().replace(
                    '@core("fn(params, ...) body", precedence = 2) @callable(statements)\n'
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
                ("language/btrc.btrd:749: 'badWeakCat': @weak names a declared category",
                 '\n@core("badw m") @weak(noSuchCat)\nMember badWeakCat(Member m);\n'),
                ("language/btrc.btrd:749: 'badWeakExpr': @weak goes on a wrapper or a variable declaration",
                 '\n@core("badw2 x") @weak\ni64 badWeakExpr(i64 x);\n'),
                ("language/btrc.btrd:749: 'badClosesExpr': @closes goes on a feature that wraps a member, signature or parameter",
                 '\n@core("badc x") @closes\ni64 badClosesExpr(i64 x);\n'),
                ("language/btrc.btrd:749: 'badConstraint': @constraint wraps a member with `TypeName` and `OfType` parameters",
                 '\n@core("badcon m") @constraint\nMember badConstraint(Member m);\n'),
                ("language/btrc.btrd:749: 'badBoundsMin': @bounds(min) wraps code with 1 `Number` parameter(s)",
                 '\n@core("badmin m") @bounds(min)\nMember badBoundsMin(Member m);\n'),
                ("language/btrc.btrd:749: 'badBoundsRange': @bounds(range) wraps code with 2 `Number` parameter(s)",
                 '\n@core("badrng n m") @bounds(range)\nMember badBoundsRange(Number<i64> n, Member m);\n'),
                ("language/btrc.btrd:749: 'badBoundsLt': @bounds(lt) goes on a two-operand expression",
                 '\n@core("badlt x") @bounds(lt)\nbool badBoundsLt(i64 x);\n'),
                ("language/btrc.btrd:749: 'badProvenIdx': @proven(index) wraps a member with 2 `Name` parameter(s)",
                 '\n@core("badpi f m") @proven(index)\nMember badProvenIdx(Name f, Member m);\n'),
                ("language/btrc.btrd:749: 'badProvenNz': @proven(nonzero) wraps a member with 1 `Name` parameter(s)",
                 '\n@core("badpnz m") @proven(nonzero)\nMember badProvenNz(Member m);\n'),
                ("language/btrc.btrd:750: @forbids goes on `feature` or `value`, not on `Name`",
                 '\n@core("badpf n")\nStatement badParamForbids(@forbids(throws) Name n);\n'),
                ("language/btrc.btrd:749: 'badParamForbidsStr': @forbids takes a word",
                 '\n@core("badpf2 x")\nStatement badParamForbidsStr(@forbids("throws") i64 x);\n'),
                ("language/btrc.btrd:749: 'badTrace': @trace goes on a `@memberOf` `Field` parameter",
                 '\n@core("badtr f")\nMember badTrace(@trace Field<i64> f);\n'),
                ("language/ownership.btrd:9: 'weakDeclare': a language has one @weak variable declaration feature",
                 '\n@core("dupw type name = value;") @weak(object)\nStatement dupWeak<T>(Type<T> type, @declares Variable<T> name, T value);\n')):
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
            language='\n@core("consumes member") @closes\nMember consumesMember(Member member);\n'
                     '\n@core("consumes parameter") @closes\nParameter consumesParam(Parameter parameter);\n',
            target='\n@emit("{member}")\ncore consumesMember;\n@emit("{parameter}")\ncore consumesParam;\n',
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
            '@files(Decl)\nlanguage mini;\nkind Decl;\nkind Stmt;\nkind Param;\n'
            '@is(num) @range(-2147483648, 2147483647) type i32;\n@is(bool) type bool;\n'
            '@core("fn name(params, ...) -> res { body ... }")\n'
            'Decl fn<R>(@declares Function<R> name, Param params, Type<R> res, @body Stmt body);\n'
            '@core("atLeast(low) p") @bounds(min)\nParam atLeast(Number<i32> low, Param p);\n'
            '@core("type name")\nParam param<T>(Type<T> type, @declares Variable<T> name);\n'
            '@core("when (cond) { yes ... } else { no ... }") @ends(yes, no)\n'
            'Stmt branch(bool cond, @where(cond) Stmt yes, @unless(cond) Stmt no);\n'
            '@core("return value;") @ends\nStmt ret<R>(@result R value);\n'
            '@core("name")\nType<T> tn<T>(TypeName<T> name);\n'
            '@core("name")\n@assignable T rd<T>(Variable<T> name);\n'
            '@core("a < b", precedence = 6) @bounds(lt)\nbool lt(i32 a, i32 b);\n'
            '@core("n")\nT lit<T : num>(Number<T> n);\n'
        )
        (mini_dir / "c.btrd").write_text(
            '@flags("-std=c11")\n@reserved("return")\n@separator("_")\n@probe("int main(void){return 0;}")\n'
            '@binary("<", precedence = 6, family = "rel")\n'
            '@file("{includes:\\n}\\n{definitions:\\n}", extension = "c")\n@header("#include <{name}>")\n'
            '@escape("[ -~]", "\\\\{octal}")\ntarget c;\n'
            '@emit("int") type i32;\n@emit("int") type bool;\n'
            '@emit("{p}") core atLeast;\n@emit("{type} {name}") core param;\n'
            '@emit("{res} {name}({params:, }) {{\\n\\t{body:\\n}\\n}}") core fn;\n'
            '@emit("if ({cond}) {{\\n\\t{yes:\\n}\\n}} else {{\\n\\t{no:\\n}\\n}}") core branch;\n'
            '@emit("return {value};") core ret;\n@emit("{name}") core rd;\n'
            '@emit("{a} < {b}") core lt;\n@emit("{n}") core lit;\n'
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


if __name__ == "__main__":
    unittest.main()
