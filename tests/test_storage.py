"""What a container promises: its values end once, each destructor finds the container whole, and it takes no more
memory or time than it needs. And what a destructor can do to other objects.
"""

import subprocess
import unittest

from shared_tools import thread_sanitizer
from test_language import Case

COUNTED = """
class Count {
    public static i64 made = 0;
    public static i64 ended = 0;
    public static i64 most = 0;
    public static void show() { Console.print(f"{Count.made} {Count.made - Count.ended}"); Count.made = 0; Count.ended = 0; }
}
class Leaf {
    public Leaf() { Count.made += 1; Count.most = Math.max(Count.most, Count.made - Count.ended); }
    ~Leaf() { Count.ended += 1; }
}
"""


class Containers(Case):
    def prints(self, expected: list[str], *lines: str, before: str = "", corpus: str = "Gallery", **modules: str):
        return super().prints(expected, *lines, before=before, corpus=corpus, **modules)

    def test_a_container_is_whole_wherever_a_destructor_can_run(self):
        workspace = self.workspace("Containers")
        result = workspace.build(jobs=4)
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["done"])

    def test_objects_that_a_destructor_adds_to_its_own_object_end_with_it(self):
        # The last one gives itself to an object that it keeps, so both stay.
        self.leaves(["1 x Boxed.box -> Box.inside -> Boxed", "made at Program.btrc:41; '@weak' on Box.inside ends this"],
                    *(f"{name}(true); Count.show();" for name in ("Few", "Many", "Boxed")), printed=["3 0", "41 0", "2 2"],
                    before=COUNTED + """
        class Few {
            Vector<Few> all = [];
            bool first;
            Leaf leaf = Leaf();
            public Few(bool first) { self.first = first; }
            ~Few() {
                try { if (self.first) { for (i64 i = 0; i < 2; i += 1) { self.all.push(Few(false)); } } } catch (IError e) { }
            }
        }
        class Many {
            Vector<Many> all = [];
            bool first;
            Leaf leaf = Leaf();
            public Many(bool first) { self.first = first; }
            ~Many() {
                try { if (self.first) { for (i64 i = 0; i < 40; i += 1) { self.all.push(Many(false)); } } } catch (IError e) { }
            }
        }
        class Box { Boxed inside; Leaf leaf = Leaf(); public Box(Boxed inside) { self.inside = inside; } }
        class Boxed {
            Box? box = null;
            Leaf leaf = Leaf();
            public Boxed(bool first) { }
            ~Boxed() { try { self.box = Box(self); } catch (IError e) { } }
        }
        """)

    def test_a_ring_that_a_realtime_function_lets_go_of_is_in_the_report(self):
        self.leaves(["1 x Voice.me -> Voice", "made at Program.btrc:5; '@weak' on Voice.me ends this"],
                    "Player player = Player();", "player.fill();", "player.drop();", before="""
        class Voice { public Voice? me = null; }
        class Player {
            Voice? one = null;
            public void fill() { Voice voice = Voice(); voice.me = voice; self.one = voice; }
            @realtime public void drop() { self.one = null; }
        }
        """)

    def test_a_push_counts_no_reference_to_the_storage_of_its_list(self):
        workspace = self.prints(["2"], "Vector<Node> list = [];", "list.push(Node());", "list.push(Node());",
                                "Console.print(list.length);", before="class Node { public Node? next = null; }")
        text = workspace.c("Library.Core.Vector", instances=True)
        body = text[text.index("Vector__push__1__Gallery__Program__Node__0__direct__(void *self__, Gallery__Program__Node * value__1) {"):]
        self.assertNotIn("Storage__1__Gallery__Program__Node__0__re", body[:body.index("\n}\n")])

    # Text

    def test_plain_values_end_without_a_step_for_each(self):
        workspace = self.workspace("Gallery")
        workspace.main("Vector<u8> bytes = [1, 2, 3];", "bytes.clear();", "Console.print(bytes.length);")
        self.assertEqual(["0"], workspace.output(workspace.build(jobs=4)))
        # Memory.destroy is generic. For bytes its first check returns before the loop.
        code = workspace.c("Library.Core.Memory.Memory", instances=True)
        self.assertRegex(code, r"destroy__1__u8__0\(uint8_t \* (\w+), int64_t \w+\) \{\s+"
                               r"if \(!\w+__holdsReferences__1__u8__0\(\1\)\) \{\s+return;\s+\}")
        self.assertRegex(code, r"holdsReferences__1__u8__0\(uint8_t \* (\w+)\) \{\s+"
                               r"return !btrc__copy__\(\1, \1, \(size_t\)0 \* sizeof\(uint8_t\)\);")
        self.assertRegex(code, r"bool btrc__copy__\([^)]+\) \{\s+if \(bytes__ > 0U\) \{\s+"
                               r"memmove\([^)]+\);\s+\}\s+return true;\s+\}")

    def prints_in_core(self, expected: list[str], code: str):
        """What this code prints as a function of Core, which alone can use a `TextWriter` by its name."""
        workspace = self.workspace("Gallery")
        (workspace.root / "Core" / "Shown.btrc").write_text(
            "import Library.Core.String;\nimport Library.Core.Text.TextWriter;\n\n"
            f"public void showInCore() {{\n{code}\n}}\n")
        workspace.write("Program.btrc", "import Library.Core.Shown;\n\nvoid main() { showInCore(); }\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), expected)

    def test_a_finished_text_never_changes(self):
        self.prints_in_core(["hello world", "helloXXXXXX", "hello world", "hello world!", "hello world"], """
        TextWriter one = TextWriter(64);
        one.append("hello");
        TextWriter two = one;
        one.append(" world");
        string text = one.finish();
        two.append("XXXXXX");
        Console.print(text);
        Console.print(two.finish());
        Console.print(one.finish());
        one.append("!");
        Console.print(one.finish());
        Console.print(text);
        """)

    def test_a_copy_of_a_writer_keeps_its_own_text_when_the_other_is_finished(self):
        self.prints_in_core(["hello", "helloXX", "hello", "helloXX!"], """
        TextWriter one = TextWriter(64);
        one.append("hello");
        TextWriter two = one;
        two.append("XX");
        string text = one.finish();
        Console.print(text);
        Console.print(two.finish());
        two.append("!");
        Console.print(text);
        Console.print(two.finish());
        """)

    # Threads

    def test_tasks_can_read_an_empty_list_and_a_finished_text(self):
        self.prints(["0", "0"], "Vector<i64> list = [];", "i64 before = Runtime.allocationCount();",
                    "MemoryRange<i64> one = list.memoryRange();", "MemoryRange<i64> two = list.memoryRange();",
                    "Console.print(Runtime.allocationCount() - before);", "Console.print(one.length + two.length);")
        workspace = self.workspace("Gallery")
        with thread_sanitizer(self, workspace.root):
            workspace.store = workspace.root / "store"
            workspace.main("i64 sum = 0;", "for (i64 i = 0; i < 200; i += 1) {", "\tVector<i64> list = [];",
                           "\tStringBuilder builder = StringBuilder();", '\tbuilder.append("hello");',
                           "\tstring text = builder.toString();", "\tTask<i64> one = spawn(() => list.memoryRange().length);",
                           "\tTask<i64> two = spawn(() => list.memoryRange().length + text.length);",
                           "\tsum += builder.toString().length + one.join() + two.join();", "}", "Console.print(sum);")
            result = workspace.build(jobs=4)
        self.assertEqual(result.diagnostics, [])
        ran = subprocess.run([str(result.executable)], capture_output=True, text=True)
        self.assertEqual((ran.stdout, ran.stderr[:2000]), ("2000\n", ""))


if __name__ == "__main__":
    unittest.main()
