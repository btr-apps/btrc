"""The page's own thread, which a program with threads runs beside, in Chrome without a window.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_web_page_thread
"""

from __future__ import annotations

from tests import web_chrome
from tests.test_web_page import PageTest

PROGRAM = """import Library.Core.Concurrency.{Atomic, Mutex, Task, ThreadBound};
import Library.Core.Time.Clock;
import Library.Interop.Web.PageThread;

i64 begin() {
	Console.print("made once");
	return 5;
}

class Shared {
	static Atomic<i64> count = Atomic<i64>(begin());
}

/// Says where it ends.
class Ear {
	public Ear() {}

	public string text { get => "an ear"; }

	public ~Ear() {
		Console.print(PageThread.isHere() ? "ended on the page's thread" : "ended elsewhere");
	}
}

/// What the page's thread has done.
class Notes {
	public Vector<i64> numbers = [];
	public Notes() {}
}

void main() {
	ThreadBound<Notes> page = ThreadBound<Notes>(PageThread(), () => Notes());
	Shared.count.add(1);
	Console.print(PageThread.isHere());
	// The page's thread has what the program has set already, and what it sets is there for all.
	Console.print(page.ask<string>((_notes) => f"{PageThread.isHere()} {Shared.count.add(1)}"));
	Console.print(Shared.count.get());

	for (i64 i = 0; i < 1000; i += 1) {
		i64 number = i;
		page.tell((notes) => {
			notes.value.numbers.push(number);
		});
	}
	Console.print(page.ask<string>((notes) => {
		bool isInOrder = true;
		for (i64 i = 0; i < notes.value.numbers.length; i += 1) {
			isInOrder = isInOrder && notes.value.numbers[i] == i;
		}
		return f"{notes.value.numbers.length} {isInOrder}";
	}));

	Mutex<Vector<i64>> list = Mutex<Vector<i64>>([]);
	MutexGuard<Vector<i64>> guard = list.lock();
	// The page's thread may not sleep, so it goes round until the mutex is free.
	Task<bool> adding = page.start<bool>((_notes) => {
		list.lock().value.push(1);
		return true;
	});
	Clock.sleepMillis(50);
	Console.print(guard.value.length);
	guard.unlock();
	adding.join();
	Console.print(list.lock().value.length);

	for (i64 i = 0; i < 3; i += 1) {
		i64 number = i;
		try {
			page.ask<bool>((_notes) => {
				if (number == 0) {
					throw StateError("no such thing");
				} else if (number == 1) {
					Clock.sleepMillis(1);
				} else {
					VoidTask late = spawn(() => { Clock.sleepMillis(100); });
					late.detach();
					late.join();
				}
				return true;
			});
		} catch (IError error) {
			Console.print(error.message());
		}
	}

	// Work from many threads at once, and work that starts a thread.
	Vector<Task<i64>> asking = [];
	for (i64 i = 0; i < 8; i += 1) {
		i64 number = i;
		asking.push(spawn(() => page.ask<i64>((_notes) => number * number)));
	}
	i64 sum = 0;
	for each in asking {
		sum += each.join();
	}
	Console.print(sum);
	Console.print(page.ask<string>((_notes) => {
		try {
			return f"{page.ask<i64>((notes) => notes.value.numbers.length)}";
		} catch (StateError inside) {
			return inside.message();
		}
	}));
	Console.print(page.ask<Task<bool>>((_notes) => spawn(() => PageThread.isHere())).join());

	ThreadBound<Ear>? ear = ThreadBound<Ear>(PageThread(), () => Ear());
	Console.print(ear.ask<string>((guard) => guard.value.text));
	ear = null;
	page.ask<bool>((_notes) => true);
}
"""


class PageThreadTests(PageTest):
    device = "chrome"

    def test_a_program_gives_work_to_the_page(self):
        program = self.program("Page", PROGRAM, "Library.Interop.Web")
        chrome = self.open(program, lines=15)
        self.assertEqual((chrome.lines, chrome.errors), ([
            "made once", "false", "true 6", "7", "1000 true", "0", "1",
            "no such thing", "Clock.sleep: the thread of a page can't wait", "the end of a task: the thread of a page can't wait",
            "140", "work with a value can't wait for other work with the same value", "false", "an ear", "ended on the page's thread"], []), chrome.told())
        # Neither the page nor a scope of the browser calls a function that the program hasn't handed out.
        for made in ("new ProgramScope(() => 0, 0, {})", "ProgramPage.take(() => 0)"):
            self.assertEqual("TypeError", chrome.ask(f"(() => {{ try {{ {made}; }} catch (error) {{ return error.name; }} }})()"))

    def test_a_page_whose_program_asks_nothing_of_it_has_nothing_more(self):
        used = self.program("Used", PROGRAM, "Library.Interop.Web").read_bytes()
        plain = self.program("Plain", 'void main() { spawn(() => { Console.print("ran"); }).join(); }\n').read_bytes()
        pieces = web_chrome.pieces_of(used)
        self.assertGreater(len(pieces), 0)
        self.assertEqual(web_chrome.pieces_of(plain), [])
        page = web_chrome.page_of(plain)
        self.assertEqual(page, web_chrome.sections_of(used, b"btrc.page"))
        self.assertEqual(len(web_chrome.page_of(used)), len(page) + sum(len(piece) for _, piece in pieces))

    def test_an_error_on_the_page_ends_the_program(self):
        chrome = self.open(self.program("Fails", """import Library.Core.Concurrency.{Mutex, ThreadBound};
import Library.Core.Time.Clock;
import Library.Interop.Web.PageThread;

@requires(number > 3) @noThrow @send i64 above(i64 number) {
	return number;
}

void main() {
	ThreadBound<bool> page = ThreadBound<bool>(PageThread(), () => true);
	page.ask<bool>((_there) => {
		Console.print("before");
		return above(Clock.monotonicNanos() > 0 ? 2 : 4) > 0;
	});
	Console.print("after");
}
""", "Library.Interop.Web"), lines=2)
        self.assertEqual(chrome.lines, ["before"], chrome.told())
        self.assertIn("number > 3", " ".join(chrome.errors))
