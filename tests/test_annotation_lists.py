"""Annotations written as one list: `@(dsp, inline)` is `@dsp @inline`, and `@(dsp)` is `@dsp`."""

import sys
import unittest

from test_build import ROOT
from test_language import Case

sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import jobs  # noqa: E402
from btrc.build import LANGUAGE  # noqa: E402
from formatted import Refused, format_source  # noqa: E402

LISTS = """class Counter {
	i64 count = 0;

	public Counter() {}

	@(requires(self.count >= (0)), noThrow) // the caller's rule
	public void add(@(range(min = 1)) i64 step) {
		self.count = self.count + step;
	}

	/// How many there are.
	@(get, inline) public i64 value() {
		return self.count;
	}
}

@(dsp, inline) f32 half(f32 value) {
	return value * 0.5;
}

@(realtime) i64 one() {
	return 1;
}

"""
SEPARATE = (LISTS.replace("@(requires(self.count >= (0)), noThrow)", "@requires(self.count >= (0)) @noThrow")
            .replace("@(range(min = 1))", "@range(min = 1)").replace("@(get, inline)", "@get @inline")
            .replace("@(dsp, inline)", "@dsp @inline").replace("@(realtime)", "@realtime"))
MAIN = ("Counter counter = Counter();", "counter.add(2);", "Console.print(counter.value);",
        "Console.print(half(3.0));", "Console.print(one());")


class AnnotationLists(Case):
    def test_a_list_is_the_same_program_as_separate_annotations(self):
        self.assertNotIn("@(", SEPARATE)
        lists = self.prints(["2", "1.5", "1"], *MAIN, before=LISTS, corpus="Gallery")
        separate = self.prints(["2", "1.5", "1"], *MAIN, before=SEPARATE, corpus="Gallery")
        self.assertEqual(lists.c("Gallery.Program"), separate.c("Gallery.Program"))

    def test_a_list_has_the_checks_of_its_annotations(self):
        self.reports("Program.btrc:2:20: error E0136: 'Vector.Vector' has effect 'allocates', "
                     "forbidden here (allocates)", "fill();",
                     before="@(realtime, noThrow) void fill() {\n\tVector<i64> all = Vector<i64>();\n}\n\n", corpus="Gallery")

    def test_a_wrong_list_is_reported_where_it_goes_wrong(self):
        for text, column, message in (
                ("@()", 3, "expected a name, found ')'"),
                ("@(realtime,)", 12, "expected a name, found ')'"),
                ("@(realtime noThrow)", 12, "expected ',' or ')', found 'noThrow'"),
                ("@(@realtime)", 3, "expected a name, found '@realtime'"),
                ("@(range(min = 0)", 18, "expected ',' or ')', found 'void'")):
            with self.subTest(text):
                self.reports(f"Program.btrc:1:{column}: error E0001: {message}", before=f"{text} void f() {{\n}}\n\n",
                             corpus="Gallery")
        self.reports("Program.btrc:1:3: error E0101: unknown annotation '@quick'",
                     before="@(quick) void f() {\n}\n\n", corpus="Gallery")
        with self.assertRaisesRegex(Refused, r"1:11: expected '\)' to end the list that '@\(' starts"):
            format_source("@(realtime", self.loaded())

    def loaded(self):
        return jobs.language({"language": str(LANGUAGE), "identity": "lists"})

    def test_the_formatter_keeps_lists_and_their_comments(self):
        loaded = self.loaded()
        self.assertEqual(format_source(LISTS, loaded).rstrip(), LISTS.rstrip())
        rough = ("@( dsp ,// on the audio thread\ninline )   f32 half(f32 value){return value*0.5;}\n"
                 "class A{\n@( inline,range(min=0) )i64 size(){return 3;}\n}\n")
        smooth = ("@(dsp, // on the audio thread\ninline) f32 half(f32 value) {\n\treturn value * 0.5;\n}\n\n"
                  "class A {\n\t@(inline, range(min = 0)) i64 size() {\n\t\treturn 3;\n\t}\n}\n")
        self.assertEqual(format_source(rough, loaded), smooth)
        self.assertEqual(format_source(smooth, loaded), smooth)
        with self.assertRaisesRegex(Refused, r"1:11: expected '\)' to end the list that '@\(' starts"):
            format_source("@(realtime", loaded)


if __name__ == "__main__":
    unittest.main()
