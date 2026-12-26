"""What a closure on another thread may do: use what it makes, and change nothing that another thread can change."""

import signal
import subprocess
import unittest
from unittest import mock

from test_build import ROOT
from test_soundness import Programs

from btrc import effect_graph
from manifests import manifest

COUNTER = """
interface ICounts { void add(); }
class Counter implements ICounts {
    i64 n = 0;
    public void add() { self.n += 1; }
    public i64 value { get => self.n; }
}
class Slot<T> {
    private T held;
    public Slot(T held) { self.held = held; }
    @send public T get() { return self.held; }
    @send public void set(T held) { self.held = held; }
}
class Holder { public Counter counter; public Holder(Counter counter) { self.counter = counter; } }
"""


class Threads(Programs):
    def test_threads_cannot_share_a_static_field_that_changes(self):
        shared = """
        class Shared {
            public static i64 total = 0;
            public static const i64 LIMIT = 3;
            public Shared() {}
            public void add() { Shared.total += 1; }
        }
        void work() { Shared.total += 1; }
        i64 total() { return Shared.total; }
        """
        for line, via in (("work();", "main > work"), ("i64 n = total();", "main > total"),
                          ("Shared mine = Shared();\nmine.add();", "main > Shared.add")):
            found = self.reports_code("E0136", f"var a = spawn(() => {{ {line} }});", "a.join();", before=shared)
            self.assertIn(f"closure in 'main' forbids 'sharedMut', reached 'sharedMut' via {via}", found)
        self.assertIn("has effect 'sharedMut'", self.reports_code(
            "E0136", "var a = spawn(() => { Shared.total += 1; });", "a.join();", before=shared))
        for given in ("work", "() => { work(); }", "() => { Shared.total += 1; }"):  # a closure that the task makes
            found = self.reports_code("E0136", f"var a = spawn(() => {{ run({given}); }});", "a.join();",
                                      before=shared + "void run(Function<void()> given) { given(); }")
            self.assertIn("closure in 'main' forbids 'sharedMut', reached 'sharedMut' via main", found)
        self.prints(["3"], "var a = spawn(() => Shared.LIMIT);", "Console.print(a.join());", before=shared)

    def test_a_const_field_that_any_thread_can_use(self):
        """A list of objects with such a field leads to nothing that another thread could change, so a task can fill it.
        It can't if the field gets another object, or has one that is for one thread."""
        before = """
        class Progress { public const Atomic<i64> blocks = Atomic<i64>(0); public Progress() {} }
        class Link { public const Progress progress = Progress(); public Link() {} }
        i64 run(Link link) {
            Task<i64> task = spawn(() => {
                Vector<Link> all = [link];
                all.push(link);
                for each in all { each.progress.blocks.add(1); }
                return all.length;
            });
            link.progress.blocks.add(1);
            return task.join();
        }
        """
        self.prints(["2 3"], "Link link = Link();", "i64 length = run(link);",
                    'Console.print(f"{length} {link.progress.blocks.get()}");', before=before)
        for was, wanted in (("const Progress progress", "Progress progress"),
                            ("const Atomic<i64> blocks", "i64 count = 0; public const Atomic<i64> blocks")):
            with self.subTest(wanted):
                found = self.reports_code("E0136", "Console.print(run(Link()));", before=before.replace(was, wanted))
                self.assertIn("another thread can use 'link' too", found)

    def test_threads_can_count_with_the_same_static_cell(self):
        self.prints(["1", "true"], "Task<i64> a = spawn(tables);", "Task<i64> b = spawn(() => i64(numbers()));", "Console.print(a.join());",
                    "Console.print(b.join() > 0);", before="""
        import Library.Core.Collections.Handle;
        i64 tables() { HandleAllocator<i64> table = HandleAllocator<i64>(4); table.allocate(); return table.length; }
        i64 numbers() { HandleAllocator<i64> table = HandleAllocator<i64>(4); return table.allocate().table; }
        """)

    def test_a_call_goes_by_what_the_type_it_is_made_through_promises(self):
        # `twice` can be called from one thread only, so a Counter that is given can be changed by others.
        sources = """
        abstract class Source<T> { public abstract T read(i64 n); public T twice() { self.read(1); return self.read(2); } }
        class Counter extends Source<i64> {
            private Atomic<i64> now = Atomic<i64>(0);
            public Counter() {}
            @send @noThrow public override i64 read(i64 n) { return self.now.add(n) + n; }
        }
        class Later extends Counter { public Later() { super(); } }
        class Plain extends Source<i64> {
            i64 all = 0;
            public override i64 read(i64 n) { if (n < 0) { throw StateError("less"); } self.all += n; return self.all; }
        }
        """
        for type in ("Counter", "Later"):
            self.prints(["5", "3"], f"Console.print(spawned({type}()));", "Console.print(Plain().read(3));", before=sources + (
                f"i64 spawned({type} counter) {{ return spawn(() => counter.read(5)).join(); }}\n"
                f"@noThrow i64 quiet({type} counter) {{ return counter.read(1); }}"))
        self.assertIn("reached a write to an object via spawned > Source.read > Plain.read", self.reports_code(
            "E0136", "Console.print(spawned(Counter()));", before=sources + (
                "i64 spawned(Source<i64> source) { return spawn(() => source.read(5)).join(); }")))
        self.assertIn("'read' must keep effect restriction 'sharedMut' from 'Counter'", self.reports_code(
            "E0137", before=sources + "class Bad extends Counter { public Bad() { super(); } "
                                      "@noThrow public override i64 read(i64 n) { return n; } }"))

    def test_a_task_can_use_the_objects_that_it_makes(self):
        self.prints(["text", "6", "2", "9", "12", "3", "2"], 'string name = "  text ";',
                    "VoidTask pushed = spawn(() => { Vector<u8> v = Vector<u8>(); v.push(1); });", "pushed.join();",
                    "Console.print(spawn(() => name.trim()).join());", """
                    Task<i64> made = spawn(() => {
                        Map<string, i64> m = Map<string, i64>();
                        m["a"] = 3;
                        StringBuilder b = StringBuilder();
                        b.append("abc");
                        return (m["a"] || 0) + b.toString().length;
                    });""", "Console.print(made.join());",
                    "Task<i64> counted = spawn(() => { Counter c = Counter(); c.add(); c.add(); return c.value; });",
                    "Console.print(counted.join());",
                    "Console.print(spawn(() => { Function<i64()> nine = () => 9; return nine(); }).join());",
                    "Console.print(spawn(() => all().map((i64 n) => n * 2)"
                    ".reduce(0, (i64 a, i64 b) => a + b)).join());",
                    "Console.print(spawn(() => { Vector<i64> v = all(); v.sortBy((i64 a, i64 b) => b - a); "
                    "return v[0]; }).join());",
                    'Slot<string> slot = Slot<string>("a");',
                    "Console.print(spawn(() => { Vector<string> v = [slot.get()]; v.push(slot.get()); "
                    "return v.length; }).join());",
                    before="".join(f"import Library.Core.{name};\n" for name in ("Map", "StringBuilder", "Vector"))
                    + "Vector<i64> all() { return [1, 3, 2]; }\n" + COUNTER)

    def test_a_task_cannot_change_what_another_thread_has(self):
        for name, *lines in (("counter", "spawn(() => { counter.add(); });"),
                             ("counts", "ICounts counts = counter;", "spawn(() => { counts.add(); });"),
                             ("holder", "Holder holder = Holder(counter);", "spawn(() => { holder.counter.add(); });"),
                             ("holder", "Holder holder = Holder(counter);",
                              "spawn(() => { Counter mine = holder.counter; mine.add(); });"),
                             ("add", "Function<void()> add = () => { counter.add(); };", "spawn(() => { add(); });"),
                             ("all", "Vector<i64> all = [1];", "spawn(() => { all.push(2); });"),
                             ("counter", "spawn(() => { change(counter); });"),
                             ("slot", "Slot<Counter> slot = Slot<Counter>(counter);", "spawn(() => { slot.get().add(); });"),
                             ("slot", "Slot<Counter> slot = Slot<Counter>(counter);",
                              "spawn(() => { Counter mine = Counter(); slot.set(mine); mine.add(); });")):
            with self.subTest(lines[-1]):
                self.assertIn(f"another thread can use '{name}' too, so leave that to an Atomic, or to @send code", self.reports_code(
                    "E0136", "Counter counter = Counter();", *lines,
                    before=COUNTER + "void change(Counter counter) { counter.add(); }"))

    def test_a_task_can_call_what_implements_an_interface(self):
        sized = """
        interface ISized { i64 size(); }
        class Two implements ISized { public i64 size() { %s return 2; } }
        class Base { public i64 size() { return 3; } }
        class Three extends Base implements ISized {}
        i64 total(Vector<ISized> all) { i64 n = 0; for each in all { n += each.size(); } return n; }
        i64 broken() { throw Error("big"); }
        """
        lines = ("Console.print(spawn(() => { Vector<ISized> v = Vector<ISized>(); "
                 "v.push(Two()); v.push(Three()); return total(v); }).join());",
                 "Console.print(spawn(() => { Vector<i64> v = [1, 2, 3]; "
                 "IIterable<i64> all = v; return all.length; }).join());",
                 'Console.print(spawn(() => { try { return f"{broken()}"; } catch (IError e) { return e.message(); } })'
                 ".join());")
        self.prints(["5", "3", "big"], *lines, before=sized % "")
        found = self.reports_code("E0136", *lines, before="class Log { public static i64 n = 0; }"
                                  + sized % "Log.n += 1;")
        self.assertIn("reached 'sharedMut' via main > total > ISized.size > Two.size", found)
        self.assertEqual(1, found.count("error"), found)

    def test_an_override_keeps_the_restrictions_of_its_callers(self):
        base = "public class Base { public Base() {} public i64 size() { return 1; } }"
        use = """
        import Gallery.Base;
        import Gallery.Loud;
        @realtime i64 tick(Base base) { return base.size(); }
        @ui i64 draw(Base base) { return base.size(); }
        """
        loud = ("import Gallery.Base;\nimport Library.Core.Time.Clock;\n"
                "public class Loud extends Base {{ public Loud() {{ super(); }} {} }}")
        lines = ("Console.print(tick(Loud()) + draw(Loud()));",
                 "Console.print(spawn(() => { Base mine = Loud(); return mine.size(); }).join());")
        self.prints(["4", "2"], *lines, before=use, Base=base,
                    Loud=loud.format("public override i64 size() { return 2; }"))
        workspace = self.program(lines, use, "Gallery", {"Base": base, "Loud": loud.format(
            'static i64 calls = 0; '
            'public override i64 size() { Loud.calls += 1; Base made = Base(); Clock.waitMillis(1); return 2; }')})
        found = workspace.build().diagnostics
        self.assertEqual(4, len(found), found)  # one for each restriction that it breaks
        for who, effect in (("'tick'", "allocates"), ("'tick'", "blocks"), ("'draw'", "blocks"),
                            ("closure in 'main'", "sharedMut")):
            self.assertTrue(any(f"{who} forbids '{effect}'" in each and "Base.size > Loud.size" in each
                                for each in found), found)

    def test_an_override_in_another_package_keeps_the_restrictions_of_its_callers(self):
        workspace = self.program(("Task<f64> area = spawn(() => { Base mine = Loud(); return mine.size(); });",
                                  "Console.print(area.join() + draw(Loud()));"), """
        import Bases.Base;
        import Bases.User;
        import Library.Core.Time.Clock;
        class Loud extends Base {
            static i64 calls = 0;
            public Loud() { super(); }
            public override f64 size() { Loud.calls += 1; Clock.waitMillis(1); return 2.0; }
        }
        """, "Gallery", {})
        workspace.add("Bases", manifest("Bases", folders={"Library.Core": "../Core"}),
                      Base="public class Base { public Base() {} public f64 size() { return 1.0; } }",
                      User="import Bases.Base;\n@ui public f64 draw(Base base) { return base.size(); }")
        declared = workspace.package / "btrc.toml"
        declared.write_text(declared.read_text() + 'Bases = { path = "../Bases" }\n')
        found = workspace.build().diagnostics
        self.assertEqual(2, len(found), found)
        self.assertTrue(any("'draw' forbids 'blocks', reached 'blocks:threadWait' via draw > Base.size > Loud.size"
                            in each for each in found), found)
        self.assertTrue(any("closure in 'main' forbids 'sharedMut'" in each for each in found), found)

    def test_an_implementation_in_another_package_keeps_the_restrictions_of_its_callers(self):
        workspace = self.program(("Console.print(spawn(() => asked(Loud())).join());",), """
        import Bases.IAsked;
        import Bases.User;
        class Loud implements IAsked {
            static i64 calls = 0;
            public Loud() {}
            public i64 ask() { Loud.calls += 1; return 2; }
        }
        """, "Gallery", {})
        workspace.add("Bases", manifest("Bases", folders={"Library.Core": "../Core"}),
                      IAsked="public interface IAsked { i64 ask(); }",
                      User="import Bases.IAsked;\npublic i64 asked(IAsked each) { return each.ask(); }")
        declared = workspace.package / "btrc.toml"
        declared.write_text(declared.read_text() + 'Bases = { path = "../Bases" }\n')
        found = workspace.build().diagnostics
        self.assertEqual(1, len(found), found)
        self.assertIn("reached 'sharedMut' via main > asked > IAsked.ask > Loud.ask", found[0])

    def test_an_override_checks_nothing_again_but_the_restrictions(self):
        base = "public class Base { public Base() {} public i64 size() { return 1; } }"
        user = "import Gallery.Base;\n@ui public i64 draw(Base base) { return base.size(); }"
        workspace = self.prints(["1"], "Base base = Base();", "Console.print(draw(base));",
                                before="import Gallery.Base;\nimport Gallery.User;\nimport Gallery.Other;\n",
                                Base=base, User=user,
                                Other="import Library.Core.Time.Clock;\npublic class Other { public Other() {} }")

        def rebuilt(text: str, errors: int = 0) -> list[str]:
            workspace.write("Other.btrc", text)
            result = workspace.build()
            self.assertEqual(errors, len(result.diagnostics), result.diagnostics)
            return [each for each in result.ran() if each.startswith("check") and " Gallery.Other" not in each]

        other = ("import Gallery.Base;\nimport Library.Core.Time.Clock;\n"
                 "public class Other extends Base {{ public Other() {{ super(); }} {} }}")
        self.assertEqual([], rebuilt(other.format("")))
        self.assertEqual([], rebuilt(other.format("public override i64 size() { return 2; }")))
        self.assertEqual([], rebuilt(other.format("public override i64 size() { return 3; }")))
        self.assertEqual([], rebuilt(other.format('public override i64 size() { Console.print("size"); return 3; }')))
        self.assertEqual([], rebuilt(other.format(
            'public override i64 size() { Clock.waitMillis(1); return 3; }'), errors=1))
        self.assertEqual([], rebuilt(other.format("public override i64 size() { return 3; }")))

    def test_the_restrictions_are_searched_again_only_when_what_code_does_changes(self):
        workspace = self.prints(["3"], "Console.print(draw(1));",
                                before="i64 less(i64 n) { return n - 1; }\ni64 more(i64 n) { return n + 2; }\n"
                                       "@ui i64 draw(i64 n) { return more(n); }\n")
        for old, new, searches in (("n + 2", "n + 5", 0), ("return n + 5", "return less(n + 5)", 1),
                                   ("n - 1", "n - 2", 0)):
            workspace.edit("Program.btrc", old, new)
            with mock.patch.object(effect_graph, "verify", wraps=effect_graph.verify) as search:
                self.assertEqual([], workspace.build().diagnostics)
            self.assertEqual(searches, search.call_count, new)

    def test_the_search_for_a_broken_restriction_ends_where_releases_go_in_a_circle(self):
        def late(*_):
            raise TimeoutError("the search took a minute of CPU time")
        before = signal.signal(signal.SIGVTALRM, late)
        signal.setitimer(signal.ITIMER_VIRTUAL, 60)
        try:
            found = self.reports_code("E0136", "spawn(() => {}).join();", "throw Late();", before="""
            class Owner {
                public Owner? other = null;
                public Function<i64()>? clock = null;
                private i64 look() { Function<i64()>? clock = self.clock; return clock == null ? 0 : clock(); }
                private void finish() { self.other = null; i64 now = self.look(); }
                ~Owner() { try { self.finish(); } catch (IError ignored) {} }
            }
            class Late implements IError { Owner owner = Owner(); @send public string message() { return "late"; } }
            """)
        finally:
            signal.setitimer(signal.ITIMER_VIRTUAL, 0)
            signal.signal(signal.SIGVTALRM, before)
        self.assertIn("Owner.finish", found)

    def test_what_a_task_captures_is_checked_again_when_its_type_changes(self):
        workspace = self.prints(["3"], "Fixed three = Fixed();", "Console.print(spawn(() => three.size()).join());",
                                before="import Gallery.Fixed;\n",
                                Fixed="public class Fixed { public i64 n = 0; @send public i64 size() { return 3; } }")
        workspace.write("Fixed.btrc", "public class Fixed { public i64 n = 0; public i64 size() { self.n += 1; return 3; } }")
        self.assertIn("another thread can use 'three' too", str(workspace.build().diagnostics))

    def test_a_closure_with_an_atomic_can_change_the_objects_that_it_makes(self):
        work = ("class Work {\n\ti64 n = 0;\n\tpublic void step() { self.n += 1; }\n"
                "\tpublic i64 total() { return self.n; }\n}\n\n")
        self.prints(["6"], "Atomic<bool> stop = Atomic<bool>(false);", "Atomic<i64> sum = Atomic<i64>(0);",
                    "VoidTask task = spawn(() => {", "\tWork work = Work();", "\tVector<i64> list = [1];",
                    "\tlist.push(2);", "\twhile (!stop.get()) {", "\t\twork.step();",
                    "\t\tstop.set(work.total() > 3);", "\t}", "\tsum.add(list.length + work.total());", "});",
                    "task.join();", "Console.print(sum.get());", before=work)

    def test_a_task_can_give_away_an_object_that_it_made(self):
        work = ("class Work {\n\tpublic Vector<i64> list = [];\n\tpublic void step(i64 n) { self.list.push(n); }\n}\n\n")
        self.prints(["3", "3", "7"], "i64 count = 3;", "Atomic<i64> done = Atomic<i64>(0);", "Task<Work> task = spawn(() => {",
                    "\tWork work = Work();", "\tfor (i64 i = 0; i < count; i += 1) { work.step(i); done.add(1); }",
                    "\treturn work;", "});", "Work work = task.join();", "Console.print(work.list.length);",
                    "Console.print(done.get());", "work.step(7);", "Console.print(work.list[3]);", before=work)
        self.reports_code("E0136", "Work work = Work();", "Task<Work> task = spawn(() => { work.step(1); return work; });",
                          "Console.print(task.join().list.length);", before=work)
        self.reports_code("E0136", "Task<Work> one = spawn(() => { Work work = Work(); work.step(1); return work; });",
                          "VoidTask two = spawn(() => { Work work = one.join(); work.step(1); });", "two.join();", before=work)

    SHELF = """
        class Item {
            public i64 n = 0;
            public Vector<i64> list = [];
            public Item? next = null;
            public Spot spot = Spot();
            public void step() { self.n += 1; self.list.push(self.n); }
        }
        struct Spot { public i64 x = 0; @mut public void move() { self.x += 1; } }
        struct Slip { public Item item; public i64 n = 0; }
        class Pair { public Item one; public Item two; public Pair(Item one, Item two) { self.one = one; self.two = two; } }
        class Shelf {
            public Item first = Item();
            Item last = Item();
            i64 count = 0;
            @send public void put(Item item) { self.last = item; self.count += 1; }
            @send public Item take() { return self.last; }
            @send public (Item, i64) both() { return (self.last, self.count); }
            @send public string text() { return f"{self.count} items"; }
        }
        """

    def test_a_spawned_closure_can_change_what_it_makes_beside_what_it_was_given(self):
        self.prints(["3 items", "12", "8 7 1"], "Shelf shelf = Shelf();", "Atomic<i64> sum = Atomic<i64>(0);", "spawn(() => {",
                    "\tfor (i64 k = 0; k < 3; k += 1) {", "\t\tItem item = Item();", "\t\titem.n = 5 + k;", "\t\titem.step();",
                    "\t\tItem other = item;", "\t\tother.list[0] -= 1;", "\t\tstring text = f\"{other.n}:{item.list.length}\";",
                    "\t\tsum.add(text.length + 1);", "\t\tshelf.put(item);", "\t}", "}).join();", "Console.print(shelf.text());",
                    "Console.print(sum.get());", "var (last, _) = shelf.both();",
                    'Console.print(f"{last.n} {last.list[0]} {last.list.length}");', before=self.SHELF)

    def test_a_spawned_closure_cant_change_what_it_was_given_in_any_way_it_gets_there(self):
        for code in ("Item item = Item(); shelf.put(item); item.n = 4;",
                     "Item item = Item(); Item other = item; shelf.put(item); other.step();",
                     "Item item = Item(); Vector<Item> list = [item]; shelf.put(item); list[0].n = 4;",
                     "Item item = Item(); for (i64 k = 0; k < 3; k += 1) { item.n = k; shelf.put(item); }",
                     "Item item = shelf.take(); item.n = 4;", "Pair pair = Pair(Item(), shelf.first); pair.two.n = 4;",
                     "Pair pair = Pair(Item(), Item()); pair.two = shelf.first; pair.two.step();",
                     "Item item = Item(); item.next = shelf.first; Item? next = item.next; if (next != null) { next.n = 4; }",
                     "Function<void()> change = () => { shelf.first.n = 4; }; change();", "var (item, _) = shelf.both(); item.n = 4;",
                     "Slip slip = Slip(shelf.first); slip.item.n = 4;", "Item item = shelf.text() == \"\" ? Item() : shelf.first; item.n = 4;",
                     "for item in [shelf.first] { item.n = 4; }", "Item item = Item(); item = shelf.first; item.step();",
                     "Item item = Item(); spawn(() => { item.step(); }).join();",
                     "Function<Item()> get = () => shelf.first; get().n = 4;",
                     "Function<void(Item)> change = (Item each) => { each.n = 4; }; change(shelf.first);",
                     "Function<Item()> get = () => shelf.first; Item item = get(); item.n = 4;",
                     "Item item = Item(); Function<void()> change = () => { item.step(); }; shelf.put(item); change();",
                     "Item item = Item(); try { shelf.put(item); } finally { item.n = 4; }",
                     "shelf.first.spot.x = 4;", "shelf.first.spot.move();", "Item item = shelf.first; item.spot.x += 1;",
                     "Item item = Item(); if (shelf.text() == \"\") { shelf.put(item); } else { item.n = 3; } item.n = 4;"):
            with self.subTest(code):
                message = self.reports_code("E0136", "Shelf shelf = Shelf();", f"spawn(() => {{ {code} }}).join();",
                                            "Console.print(shelf.text());", before=self.SHELF)
                self.assertRegex(message, "another thread can use '\\w+' too, so leave that to an Atomic, or to @send code")

    def test_a_job_can_read_a_picture_and_hand_it_over(self):
        """What an app does with the pictures of a folder: a job for each file, and a mutex around what is ready."""
        workspace = self.program(("Console.print(pictures());",), """
        import Library.Core.Concurrency.{JobQueue, Mutex};
        import Library.Image.{Image, JPEGCodec, PixelFormat};
        import Library.System.File;
        void write(string path, i32 width) {
            MemoryRange<u8> bytes = MemoryRange.allocate<u8>(i64(width) * 8 * 4);
            File.writeBytes(path, JPEGCodec.encode(Image(i64(width), 8, PixelFormat.RGBA8, bytes)));
        }
        i64 pictures() {
            Atomic<i64> done = Atomic<i64>(0);
            Mutex<Vector<Image>> ready = Mutex<Vector<Image>>([]);
            JobQueue<string> jobs = JobQueue<string>(JobGroup(2), 8, (string path, RunningJob job) => {
                Image picture = JPEGCodec.decode(File.readBytes(path));
                ready.lock().value.push(picture);
                done.add(1);
            });
            for (i32 k = 1; k < 4; k += 1) {
                string path = f"{k}.jpg";
                write(path, 16 * k);
                jobs.add(path);
            }
            while (done.get() < 3) { runNextJob(); }
            i64 width = 0;
            MutexGuard<Vector<Image>> all = ready.lock();
            for each in all.value { width += each.width; }
            return width + done.get();
        }
        """, "Gallery", {})
        workspace.write("btrc.toml", manifest("Gallery", folders={
            f"Library.{name}": ROOT / "stdlib" / name for name in ("Core", "Image", "System")}))
        result = workspace.build(jobs=4)
        self.assertEqual([], result.diagnostics)
        shown = subprocess.run([str(result.executable)], cwd=workspace.package, capture_output=True, text=True, timeout=60)
        self.assertEqual(("99\n", ""), (shown.stdout, shown.stderr))

    def test_a_send_method_can_still_drop_what_a_closure_cant(self):
        message = self.reports_code("E0136", "Shelf<Last> shelf = Shelf<Last>();", "spawn(() => { shelf.put(null); }).join();", before="""
        class Count { public static i64 ended = 0; }
        class Last { ~Last() { Count.ended += 1; } }
        class Shelf<T> { T? one = null; @send public void put(T? value) { self.one = value; } }
        """)
        self.assertIn("main > Shelf.put > Last", message)

    def test_a_spawned_closure_cant_write_to_an_object_that_it_was_given(self):
        given = """
        struct Spot { public i64 x = 0; @mut public void move() { self.x += 1; } }
        class Point {
            public i64 x = 0;
            public Spot spot = Spot();
            public Point? next = null;
            public Vector<i64> list = [1];
            @inline public void step() { self.x += 1; }
            public static void change(Point point) { point.x = 4; }
        }
        """
        for write in ("p.x = 4;", "p.x += 1;", "p.spot.x = 4;", "p.spot.move();", "p.list[0] = 2;", "list[0] = 2;", "p.step();",
                      "Point.change(p);", "Point? next = p.next; if (next != null) { next.x = 4; }", "p.next = null;",
                      "Function<void()> inner = () => { p.x = 4; }; inner();"):
            with self.subTest(write):
                message = self.reports_code("E0136", "Point p = Point();", "Vector<i64> list = [1];", f"spawn(() => {{ {write} }}).join();",
                                            "Console.print(p.x + list[0]);", before=given)
                self.assertIn(f"another thread can use '{'list' if write.startswith('list') else 'p'}' too", message)
        self.prints(["8 3 2"], "Atomic<i64> sum = Atomic<i64>(0);", "Task<Point> task = spawn(() => {", "\tPoint p = Point();",
                    "\tp.x = 7;", "\tp.step();", "\tp.spot.move();", "\tp.list[0] = 3;", "\tSpot spot = Spot();", "\tspot.x = 1;",
                    "\tspot.move();", "\tsum.add(spot.x);", "\treturn p;", "});", "Point p = task.join();",
                    'Console.print(f"{p.x} {p.list[0]} {sum.get()}");', before=given)

    def test_a_callback_on_another_thread_changes_nothing_that_it_was_given(self):
        for thread in ('thread = "worker"', "realtime = true"):
            with self.subTest(thread):
                workspace = self.workspace("Gallery")
                workspace.write("ping.h", """#include <stdint.h>
                typedef void (*ping_t)(void *ctx, int32_t x);
                static inline void ping_later(ping_t fn, void *ctx) { fn(ctx, 3); }
                """)
                workspace.write("btrc.toml", manifest("Gallery", "Library.Core", native=True) + f"""
                [[native.bindings]]
                module = "Gallery.Raw"
                conventions = "c"
                header = ["ping.h"]
                symbols = []

                [[native.bindings.callbacks]]
                name = "Ping"
                sig-type = "ping_t"
                {thread}
                calls = [{{ name = "pingLater", symbol = "ping_later", fn = "fn", ctx = "ctx", fn-c-type = "ping_t" }}]
                """)
                for made, given in (("Counter", "counter.n += x;"), ("Atomic<i64>", "i64 old = counter.add(x);")):
                    workspace.write("Program.btrc", "import Gallery.Raw;\nimport Library.Core.Concurrency.Atomic;\n" + COUNTER + f"""
                    void main() {{
                        {made} counter = {made}({"0" if "<" in made else ""});
                        Ping ping = Ping((i32 x) => {{ {given} }});
                        try {{ pingLater(ping); }} finally {{ ping.close(); }}
                        Console.print("called");
                    }}
                    """)
                    result = workspace.build()
                    if "<" in made:
                        self.assertEqual([], result.diagnostics)
                        self.assertEqual(["called"], workspace.output(result))
                    else:
                        self.assertIn("E0136", " ".join(result.diagnostics))

    def test_what_a_closure_changes_counts_in_the_order_that_it_runs_in(self):
        for call, accepted in (("both(b = store(own, given), a = touch(own))", False), ("both(store(own, given), touch(own))", False),
                               ("both(b = touch(own), a = store(own, given))", True)):
            with self.subTest(call):
                before = COUNTER + """
                @send i64 store(Slot<Counter> slot, Counter counter) { slot.set(counter); return 1; }
                i64 touch(Slot<Counter> slot) { slot.get().add(); return 2; }
                i64 both(i64 a, i64 b) { return a * 10 + b; }
                """
                run = ("Counter given = Counter();", "Console.print(spawn(() => {",
                       f"    Slot<Counter> own = Slot<Counter>(Counter()); return {call};", "}).join());")
                if accepted:
                    self.prints(["12"], *run, before=before)
                else:
                    self.assertIn("sharedMut", self.reports_code("E0136", *run, before=before))

    def test_a_send_method_can_change_what_it_makes(self):
        maker = """
        class Item { public i64 n = 0; public void bump() { self.n += 1; } }
        class Maker {
            public Vector<i64> all = [];
            public Vector<Item> items = [];
            @send public i64 count(i64 n) {
                Vector<i64> own = Vector<i64>();
                for (i64 i = 0; i < n; i += 1) { own.push(i); }
                Item item = Item();
                item.bump();
                Vector<Item> mine = [item];
                mine[0].bump();
                KEEP
                return own.length * 10 + mine[0].n;
            }
        }
        """
        run = "Maker maker = Maker();", "Console.print(spawn(() => maker.count(3)).join());"
        self.prints(["32"], *run, before=maker.replace("KEEP", ""))
        for keep in ("self.all.push(1);", "self.items.push(item); item.bump();", "item.next(self.items[0]);", "own = self.all; own.push(1);"):
            with self.subTest(keep):
                before = maker.replace("KEEP", keep).replace("public void bump", "public Item? last = null; public void next(Item item) { self.last = item; }\n public void bump")
                self.assertIn("sharedMut", self.reports_code("E0136", *run, before=before))


    # What a thread uses, until its task is joined

    SUM = """
    i64 sum(Vector<i64> v) { i64 all = 0; for each in v { all += each; } return all; }
    class Box { public Vector<i64> items = [1]; public i64 n = 0; public Task<i64>? task = null; }
    """

    def test_code_can_change_what_a_thread_used_once_its_task_is_joined(self):
        self.prints(["2", "3", "6", "10", "28", "28", "35", "35", "36"], "Vector<i64> v = [1, 2];", "Task<i64> t = spawn(() => sum(v));",
                    "Console.print(v.length);", "Console.print(t.join());", "v.push(3);", "{ Task<i64> u = spawn(() => sum(v)); u.join(); }",
                    "Console.print(sum(v));", "v.push(4);", "Console.print(spawn(() => sum(v)).join());", "v.push(5);",
                    "v.push(6);", "v.push(7);", "Task<i64>? w = null;",
                    "try { w = spawn(() => sum(v)); } finally { if (w != null) { Console.print(w.join()); } }",
                    "Task<i64> x = spawn(() => sum(v));", "if (v.length > 2) { Console.print(x.join()); } else { x.join(); }",
                    "v.push(7);", "parallel for each in v { i64 n = sum(v) + each; }",
                    "for (i64 i = 0; i < 3; i += 1) { Task<i64> y = spawn(() => sum(v)); if (i == 1) { y.join(); break; } Console.print(y.join()); }",
                    "Task<i64> a = spawn(() => sum(v));", "Task<i64> b = spawn(() => sum(v));", "Vector<i64> own = [1];", "own.push(2);",
                    "Console.print(a.join() * 0 + b.join());", "a = spawn(() => sum(v));", "try { a.join(); } catch (IError e) { v.push(0); }",
                    "v.push(1);", "Console.print(sum(v));", before=self.SUM)

    def test_code_cant_change_what_a_thread_uses(self):
        task = "Task<i64> t = spawn(() => sum(v)); "
        for code, uses in (
                (task + "v.push(1); t.join();", "'v' until 't' is joined"), (task + "v[0] = 3;", "'v' until 't' is joined"),
                (task + "Vector<i64> w = v; w.push(1); t.join();", "'v' until 't'"), (task + "Task<i64> u = t; t.join(); v.push(1);", "'v' until 'u'"),
                (task + "if (v.length > 1 && t.join() > 2) { } v.push(1);", "'v' until 't'"),
                (task + "try { sum(v); t.join(); } catch (IError e) { v.push(3); }", "'v' until 't'"),
                ("Function<void()> add = () => { v.push(1); }; " + task + "add(); t.join();", "'v' until 't'"),
                ("Task<i64>? t = null; for (i64 i = 0; i < 3; i += 1) { t = spawn(() => sum(v)); if (i == 1) { break; } t.join(); } v.push(1);",
                 "'v' until 't'"),
                ("@send Function<i64()> work = () => sum(v); Task<i64> t = spawn(work); v.push(3);", "'v' until 't'"),
                ("Vector<Task<i64>> all = [spawn(() => sum(v))]; for each in all { each.join(); } v.push(1);", "'v', and no variable has its task"),
                (task + "Function<i64()> wait = () => t.join(); v.push(2); wait();", "'v', and no variable has its task"),
                ("Box b = Box(); Task<i64> t = spawn(() => sum(b.items)); b.n = 2; t.join();", "'b' until 't'")):
            with self.subTest(code):
                self.assertIn(f"another thread uses {uses}", self.reports_code("E0136", "Vector<i64> v = [1];", code, before=self.SUM))

    def test_a_task_that_nothing_joins_goes_on(self):
        """`wrong` functions drop a task that uses what other code can change, or change it themselves."""
        before = self.SUM + """
        void check(i64 n) { if (n > 3) { throw StateError("no"); } }
        void show(Vector<i64> v) { spawn(() => sum(v)).join(); }
        void all(Vector<i64> v, i64 n) { Task<i64> t = spawn(() => sum(v)); try { check(n); } finally { t.join(); } }
        void early(i64 n) { Vector<i64> v = [1]; Task<i64> t = spawn(() => sum(v)); if (n > 2) { return; } check(n); t.join(); v.push(2); }
        """
        self.prints(["ok"], "show([1]);", "all([1], 2);", "early(3);", "Vector<i64> v = [1];", "v.push(2);",
                    "{ Task<i64> t = spawn(() => sum(v)); }", 'Console.print("ok");', before=before)
        self.prints(["3", "2"], "Vector<i64> v = [1, 2];", "Console.print(copied(v));", "Console.print(v.length);",
                    before=self.SUM + """
            i64 copied(Vector<i64> v) {
                Vector<i64> own = v.clone();
                Vector<Task<i64>> tasks = [spawn(() => sum(own))];
                return tasks[0].join();
            }
            """)
        ended, used = "another thread still uses 'v' when this function has ended", "another thread uses 'v', and no variable has its task"
        for code, text in (
                ("void wrong(Vector<i64> v) { spawn(() => sum(v)); }", ended),
                ("void wrong(Vector<i64> v) { Task<i64> t = spawn(() => sum(v)); }", ended),
                ("void wrong(Vector<i64> v, i64 n) { Task<i64> t = spawn(() => sum(v)); check(n); t.join(); }", ended),
                ("void wrong(Vector<i64> v, i64 n) { Task<i64> t = spawn(() => sum(v)); if (n > 2) { return; } t.join(); }", ended),
                ("void wrong(Vector<i64> v) { Vector<Task<i64>> all = [spawn(() => sum(v))]; for t in all { t.join(); } }",
                 f"{ended}, and other code could change it then: start the threads with 'parallel for', which waits for them"),
                ("class Page { public i64 n = 0; public Page() {} } i64 count(Vector<Page> v) { return v.length; } "
                 "void wrong(Vector<Page> all) { Vector<Page> v = all.clone(); spawn(() => count(v)); }", ended),
                ("void wrong() { Vector<i64> v = [1]; spawn(() => sum(v)); v.push(2); }", used),
                ("void wrong() { Vector<i64> v = [1]; { Task<i64> t = spawn(() => sum(v)); } v.push(2); }", used),
                ("void wrong() { Vector<i64> v = [1]; Task<i64> t = spawn(() => sum(v)); t = spawn(() => 1); t.join(); v.push(2); }", used),
                ("void wrong() { Vector<i64> v = [1]; for (i64 i = 0; i < 3; i += 1) { v.push(2); spawn(() => sum(v)); } }", used),
                ("void wrong() { Vector<i64> v = [1]; for (i64 i = 0; i < 3; i += 1) { Task<i64> t = spawn(() => sum(v)); "
                 "if (i == 1) { continue; } t.join(); } v.push(2); }", used),
                ("void wrong(i64 n) { Vector<i64> v = [1]; try { Task<i64> t = spawn(() => sum(v)); check(n); t.join(); } "
                 "catch (IError e) { v.push(2); } }", used)):
            with self.subTest(code):
                self.assertIn(text, self.reports_code("E0136", "", before=before + code))

    def test_a_number_changes_under_a_lock_for_one_statement(self):
        """`+=` locks once, holds the lock for the read and the write, and lets it go at the end of the statement."""
        self.prints(["40010"], "Mutex<i64> total = Mutex<i64>(1);", "total.lock().value *= 10;",
                    "Parallel.forRange(0, 40000, (i64 i) => { total.lock().value += 1; });",
                    "Console.print(total.lock().value);",
                    before="import Library.Core.Concurrency.{Mutex, Parallel};\n")

    def test_a_guard_protects_what_a_thread_keeps(self):
        """A method without `@send` can change the list too, because it has the lock while it does."""
        self.prints(["true"], "Names names = Names();", "spawn(() => names.count());", "names.add();", "Console.print(names.count() == 3);",
                    before="""
        import Library.Core.Concurrency.Mutex;
        class Names {
            Mutex<Vector<string>> all = Mutex<Vector<string>>([]);
            public Names() {}
            @send public i64 count() { return self.all.lock().value.length; }
            public void add() {
                self.all.lock().value.push("a");
                MutexGuard<Vector<string>> guard = self.all.lock();
                guard.value.push("b");
                guard.value.push("c");
            }
        }
        """)

    def test_the_program_says_what_a_dropped_task_did(self):
        result = self.program(("Shelf shelf = Shelf();", "shelf.late();", "shelf.before();", "shelf.heard();", "shelf.detached();",
                               "i64 started = Clock.monotonicNanos();", "shelf.slow();",
                               "Console.print(Clock.monotonicNanos() - started < 1000000000);", "Clock.sleepMillis(300);"), """
        import Library.Core.Time.Clock;
        class Shelf {
            public Shelf() {}
            i64 fail(i64 millis) { Clock.sleepMillis(millis); if (millis >= 0) { throw StateError(f"after {millis}"); } return 1; }
            public void late() { spawn(() => Shelf().fail(100)); }
            public void before() { Task<i64> t = spawn(() => Shelf().fail(0)); t.waitFor(5000000000); }
            public void heard() { Task<i64> t = spawn(() => Shelf().fail(1)); try { t.join(); } catch (IError e) { Console.print(e.message()); } }
            public void detached() { Task<i64> t = spawn(() => Shelf().fail(2)); t.detach(); spawn(() => { Clock.sleepMillis(30000); }).detach(); }
            public void slow() { for (i64 i = 0; i < 20; i += 1) { spawn(() => { Clock.sleepMillis(30000); }); } }
        }
        """, "Gallery", {}).build()
        self.assertEqual([], result.diagnostics)
        done = subprocess.run([str(result.executable)], capture_output=True, text=True, timeout=60)
        self.assertEqual((0, ["after 1", "true"]), (done.returncode, done.stdout.splitlines()))
        self.assertEqual(["unhandled error in a task that 'Shelf.before' started: after 0", "unhandled error in a task that 'Shelf.late' started: after 100",
                          "the program ended while tasks that nothing had joined still ran: 20, started in Shelf.slow"], done.stderr.splitlines())

    def test_two_objects_that_code_is_given_can_be_the_same(self):
        for change in ("w.push(2);", "b.items = w;", "b.items.push(1);"):
            with self.subTest(change):
                self.assertIn("another thread uses 'v', which this could change too, until 't' is joined", self.reports_code(
                    "E0136", "", before=self.SUM + f"void both(Vector<i64> v, Vector<i64> w, Box b) {{ Task<i64> t = spawn(() => sum(v)); "
                                                   f"try {{ {change} }} finally {{ t.join(); }} }}"))
        self.prints(["3"], "Vector<i64> v = [1, 2];", "both(v, v);", before=self.SUM + """
        void both(Vector<i64> v, Vector<i64> w) {
            Vector<i64> own = []; Task<i64> t = spawn(() => sum(v));
            try { own.push(w.length); } finally { own.push(t.join()); }
            Console.print(own[1]); w.push(1);
        }
        """)

    def test_a_thread_doesnt_outlive_the_code_that_made_what_it_uses(self):
        for before in ("Task<i64> give(Vector<i64> v) { return spawn(() => sum(v)); }",
                       "void keep(Vector<i64> v, Box b) { b.task = spawn(() => sum(v)); }",
                       "Vector<Task<i64>> list(Vector<i64> v) { Vector<Task<i64>> all = []; all.push(spawn(() => sum(v))); return all; }"):
            with self.subTest(before):
                self.assertIn("another thread still uses 'v' when this function has ended", self.reports_code(
                    "E0136", "", before=self.SUM + before))
        self.prints(["6", "6"], "Console.print(own().join());", "Console.print(fine([1, 2, 3]));", before=self.SUM + """
        Task<i64> own() { Vector<i64> v = [1, 2, 3]; return spawn(() => sum(v)); }
        i64 fine(Vector<i64> v) { Vector<Task<i64>> all = [spawn(() => 1)]; Task<i64> t = spawn(() => sum(v)); return t.join(); }
        """)

    def test_a_thread_can_outlive_the_code_that_gave_it_what_any_thread_can_call(self):
        before = """
        class Settings {
            Atomic<i64> level = Atomic<i64>(0);
            i64 plain = 0;
            @send public i64 gain { get => self.level.get(); }
            @send public void add(i64 by) { self.level.add(by); }
            public void reset() { self.plain = 0; self.level.set(0); }
            public i64 read() { return self.plain; }
        }
        class Holder { public Settings settings = Settings(); }
        class Stream {
            Vector<VoidTask> tasks = [];
            public void start(Settings settings, Holder holder) { self.tasks.push(spawn(() => { CODE })); }
        }
        """
        self.prints(["3", "5"], "Settings settings = Settings();", "settings.add(1);",
                    "Stream stream = Stream();", "stream.start(settings, Holder());", "stream.tasks[0].join();", "Console.print(settings.gain);",
                    "VoidTask task = spawn(() => settings.add(5));", "settings.read();", "task.join();", "settings.reset();",
                    "spawn(() => settings.add(5)).join();", "Console.print(settings.gain);",
                    before=before.replace("CODE", "settings.add(settings.gain + 1);"))
        for code, name in (("settings.add(settings.read());", "settings"), ("holder.settings.add(1);", "holder"),
                           ("Settings same = settings; same.add(1);", "settings")):
            with self.subTest(code):
                self.assertIn(f"another thread still uses '{name}' when this function has ended", self.reports_code(
                    "E0136", "", before=before.replace("CODE", code)))

    def test_an_object_can_keep_a_closure_for_another_thread(self):
        before = self.SUM + """
        class Pool { public Atomic<i64> n = Atomic<i64>(0); @send void runBest() { self.n.add(1); } }
        class Queue {
            Pool pool;
            public Vector<i64> asked;
            public @send Function<void()>? job;
            Queue(i64 count) {
                Pool requests = Pool();
                Vector<i64> keys = [count];
                self.pool = requests;
                self.asked = keys;
                self.job = () => { requests.runBest(); };
            }
            i64 run() { self.asked.push(1); @send Function<void()>? job = self.job; if (job != null) { job(); } return self.pool.n.get(); }
        }
        class Jobs { Vector<VoidTask> all = []; void keep(VoidTask task) { self.all.push(task); } }
        void start(Jobs jobs, @send Function<void()> work) { jobs.keep(spawn(() => work())); }
        void later(Jobs jobs, Queue queue) { start(jobs, queue.job || () => { sum([1]); }); }
        """
        self.prints(["1", "2"], "Queue queue = Queue(2);", "Console.print(queue.run());", "Jobs jobs = Jobs();", "later(jobs, queue);", "jobs.all[0].join();",
                    "Console.print(queue.pool.n.get());", before=before)
        made = "Jobs jobs = Jobs(); Vector<i64> v = [1]; Queue queue = Queue(1); "
        for code, uses in (
                ("queue.asked = v; queue.job = () => { sum(v); }; later(jobs, queue); v.push(1);", "'jobs', and no variable has its task"),
                ("queue.job = () => { sum(v); }; later(jobs, queue); v.push(1);", "'v', and no variable has its task"),
                ("@send Function<void()>? f = () => { sum(v); }; start(jobs, f || () => { sum([1]); }); v.push(1);",
                 "'v', and no variable has its task"),
                ("start(jobs, v.length > 0 ? () => { sum(v); } : () => { sum([1]); }); v.push(1);", "'v', and no variable has its task"),
                ("@send Function<void()>? f = () => { sum(v); }; @send Function<void()>? g = f; VoidTask? t = null; "
                 "if (g != null) { t = spawn(g); } v.push(1); t?.join();", "'v' until 't'")):
            with self.subTest(code):
                self.assertIn(f"another thread uses {uses}", self.reports_code("E0136", made + code, before=before))

    def test_a_thread_can_give_a_text_that_it_makes_to_a_queue(self):
        workspace = self.program((
            "BlockingQueue<string> q = BlockingQueue<string>(4);", "i64 i = 3;", 'spawn(() => { q.push(f"{i}"); }).join();',
            "spawn(() => { q.push(text(i)); }).join();", 'spawn(() => { string s = "a" + f"b{i}"; q.push(s); }).join();',
            'while (q.length > 0) { Console.print(q.pop() || "none"); }'), """
        import Library.Core.Concurrency.BlockingQueue;
        string text(i64 i) { return f"{i + 1}"; }
        """, "Gallery", {})
        workspace.write("btrc.toml", manifest("Gallery", folders={
            f"Library.{each}": ROOT / "stdlib" / each for each in ("Core", "System")}))
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["3", "4", "ab3"])

    def test_a_closure_for_another_thread_says_which_variable_changes(self):
        self.assertIn("another thread can't use 't': it changes here, so copy it into a variable of its own", self.reports_code(
            "E0136", "for (i64 t = 0; t < 2; t += 1) { spawn(() => t).join(); }"))

    def test_a_send_method_must_take_over_the_memory_it_keeps(self):
        source = """class Cache {
    private MemoryRange<u8>? data = null;
    @send public void keep(MemoryRange<u8> bytes) { self.data = bytes; }
}
"""
        for before in (source, source.replace("self.data = bytes;", "var tail = bytes.sliceFrom(1); self.data = tail;"),
                       """class Cache {
    private const MemoryRange<u8> data;
    @send public Cache(const MemoryRange<u8> bytes) { self.data = bytes; }
}
"""):
            with self.subTest(before):
                error = self.reports_code("E0148", before=before)
                self.assertIn("memory from 'bytes'", error)
                self.assertIn("@exclusive", error)
        for before in (source.replace("keep(", "keep(@exclusive "), source.replace("= bytes;", "= bytes.clone();")):
            with self.subTest(before):
                self.prints([], "Cache c = Cache();", "c.keep(MemoryRange.allocate<u8>(1));", before=before)

    def test_an_object_of_safe_methods_leads_to_what_it_was_given(self):
        """Each method of a peer says that any thread can call it, but its page is still the code's that made the peer."""
        peer = """import Library.Core.Concurrency.{Atomic, BlockingQueue};
class Page { public i64 number = 0; public void change() { self.number += 1; } }
class Peer {
    private const Page page;
    public const Atomic<i64> calls = Atomic<i64>(0);
    public Peer(Page page) { self.page = page; }
    @send public i64 read() { self.calls.add(1); return self.page.number; }
}
Peer peerOf(Page page) { return Peer(page); }
"""
        read = "Page page = Page(); Peer peer = {}(page); Task<i64> t = spawn(() => peer.read()); "
        for make in ("Peer", "peerOf"):
            for code, change in (("E0136", "page.change();"), ("E0148", "BlockingQueue<Page>().push(page);")):
                with self.subTest(make=make, change=change):
                    self.assertIn("another thread uses 'page' until 't' is joined", self.reports_code(
                        code, read.format(make), f"try {{ {change} }} finally {{ t.join(); }}", before=peer, corpus="Gallery"))
            self.prints(["0 1"], read.format(make), "i64 seen = t.join();", "page.change();",
                        'Console.print(f"{seen} {page.number}");', before=peer, corpus="Gallery")
        # The thread can have the peer last, and then it runs the destructor.
        ending = peer.replace("return self.page.number;", "return 0;").replace("    @send", "    ~Peer() { self.page.change(); }\n    @send", 1)
        self.assertIn("another thread uses 'page', and no variable has its task", self.reports_code(
            "E0136", "Page page = Page(); Peer peer = Peer(page); spawn(() => { peer.read(); });", "page.change();", before=ending,
            corpus="Gallery"))
        # The queue gets what no thread changes, though the end of the peer runs code that changes the page.
        self.prints(["2"], """
            BlockingQueue<Atomic<i64>> all = BlockingQueue<Atomic<i64>>();
            for (i64 round = 0; round < 2; round += 1) {
                Peer peer = Peer(Page());
                all.push(peer.calls);
                spawn(() => { peer.read(); });
            }""", "Console.print(all.length);", before=peer.replace("    @send", """    ~Peer() { self.page.change(); }
    @send""", 1), corpus="Gallery")

    def test_only_one_thread_can_have_memory_that_anything_writes_to(self):
        made = "MemoryRange<u8> b = MemoryRange.allocate<u8>(8); "
        for code, expected in (
                ("VoidTask t = spawn(() => { b.fill(1); }); u8 x = b[0]; t.join();",
                 "this can't be used here: another thread uses 'b' until 't' is joined, and it writes to it"),
                ("const MemoryRange<u8> seen = b; Task<u8> t = spawn(() => seen[0]); b.copyFrom(seen); u8 x = t.join();",
                 "a write to a range isn't allowed here: another thread uses 'b' until 't' is joined"),
                ("parallel for n in [i64(1), 2] { b.fill(1); }",
                 "this function can run it on several threads at once, and it writes to 'b', in the body of 'parallel for'"),
                ("Vector<MemoryRange<u8>> all = [b, b]; parallel for part in all { part.fill(1); }",
                 "'Parallel.forEach' can't be used with 'MemoryRange<u8>': this closure can write to the 'MemoryRange<u8>' that "
                 "it gets, and other threads can have that too: give it one that is 'const'")):
            with self.subTest(code):
                self.assertIn(expected, self.reports_code("E0136", made + code))

    def test_each_call_of_a_parallel_loop_gets_a_part_of_its_own(self):
        self.prints(
            ["0 998001 1100401", "1"], "MemoryRange<i64> squares = MemoryRange.allocate<i64>(1050);",
            "Parallel.forParts(squares, 100, (i64 first, MemoryRange<i64> part) => {",
            "    for (i64 i = 0; i < part.length; i += 1) { part[i] = (first + i) * (first + i); }", "});",
            'Console.print(f"{squares[0]} {squares[999]} {squares[1049]}");',
            "Parallel.forParts(squares.sliceTo(0), 5, (i64 first, MemoryRange<i64> part) => { part.fill(1); });",
            "Console.print(squares[1]);", before="import Library.Core.Concurrency.Parallel;\n")


if __name__ == "__main__":
    unittest.main()
