"""What a script may use: calls back from the host, compiling, memory in use, time, cancelling, whole numbers, and host functions by permission.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_scripting_limits.py
"""

from __future__ import annotations

import unittest

from test_stdlib_scripting_structs import _SharedStoreTestCase

DEPS = ["Library.Core", "Library.Scripting"]

HEADER = """
import Library.Core.Time.{Duration, ManualClock, Stopwatch};
import Library.Scripting.{Canceller, Engine, Error, Permissions, Value};

string attempt(ScriptEngine engine, string source) {
	try {
		return engine.eval(source).toString();
	} catch (ScriptCancelledError e) {
		return f"cancelled: {e.text}";
	} catch (ScriptBudgetError e) {
		return f"limit: {e.text}";
	} catch (ScriptSandboxError e) {
		return f"denied: {e.text}";
	} catch (ScriptRuntimeError e) {
		return f"error: {e.text}";
	}
}

/// Default permissions with every host function in `granted`.
ScriptPermissions granting(Vector<string> granted) {
	ScriptPermissions permissions = ScriptPermissions();
	for name in granted {
		permissions.grant(name);
	}
	return permissions;
}
"""


if __name__ == "__main__":
    unittest.main()
