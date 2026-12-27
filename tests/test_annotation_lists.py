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


class AnnotationLists(Case):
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
