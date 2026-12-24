"""What `btrc.toml` says about a library: what every system has, what one system has, and mistakes that are errors."""

from __future__ import annotations

import sys
import unittest

from test_interop_safety import Interop

HOST, OTHER = ("macos", "linux") if sys.platform == "darwin" else ("linux", "macos")


class OnSystems(Interop):
    """One entry binds one module for several systems, and `on` says what differs."""

    HEADER = (
        "#include <stdint.h>\nstatic inline int32_t everywhere(void) { return 1; }\n"
        "#ifdef __APPLE__\nstatic inline int32_t with_macos(int32_t *more) { *more = 3; return 2; }\n"
        "#else\nstatic inline int32_t with_linux(int32_t *more) { *more = 3; return 2; }\n#endif\n")
    MANIFEST = f'os = ["{HOST}", "{OTHER}"]\nsymbols = ["everywhere"]\n' + "".join(
        f'[native.bindings.on.{system}]\nsymbols = ["with_{system}"]\n'
        f'[native.bindings.on.{system}.overrides.with_{system}]\nparameters = {{ more = "out" }}\n'
        for system in (HOST, OTHER))

    @unittest.expectedFailure  # E0144: unknown binding field 'on'
    def test_a_module_has_what_every_system_has_and_what_this_one_adds(self):
        self.prints(["1 (2, 3)"], self.MANIFEST, self.HEADER,
                    f'void main() {{\n\tConsole.print(f"{{everywhere()}} {{with_{HOST}()}}");\n}}\n')

    @unittest.expectedFailure  # E0144: unknown binding field 'on'
    def test_what_does_not_fit_together_is_an_error(self):
        for message, manifest in (
                ("'App.Raw' has 'on.windows', but it isn't bound for that system",
                 f'os = ["{HOST}"]\nsymbols = []\n[native.bindings.on.windows]\nsymbols = ["everywhere"]\n'),
                ("'App.Raw' has 'on.beos', but it isn't bound for that system",
                 'symbols = []\n[native.bindings.on.beos]\nsymbols = ["everywhere"]\n'),
                (f"'App.Raw' has 'everywhere' in 'symbols' and again in 'on.{OTHER}'",
                 f'symbols = ["everywhere"]\n[native.bindings.on.{OTHER}]\nsymbols = ["everywhere"]\n'),
                (f"'App.Raw' has 'module' in 'on.{OTHER}': an entry has one for all its systems",
                 f'symbols = ["everywhere"]\n[native.bindings.on.{OTHER}]\nmodule = "App.Other"\n'),
                ("unknown binding field 'symbol'", f'symbols = []\n[native.bindings.on.{OTHER}]\nsymbol = []\n')):
            with self.subTest(message=message):
                self.refuses(message, manifest, self.HEADER)


class Tables(Interop):
    @unittest.expectedFailure  # it is ignored without a word
    def test_a_table_that_btrc_does_not_read_is_an_error(self):
        for table in ("[[native.pkg-config]]", "[dependencies]", "[[native.sources]]", "[native.binding]"):
            with self.subTest(table=table):
                self.refuses(f"'{table.strip('[]')}' isn't one of its tables" if "." in table
                             else "'dependencies.zlib' isn't one of its tables",
                             f'symbols = []\n{table}\nzlib = "1"\n', "")


if __name__ == "__main__":
    unittest.main()
