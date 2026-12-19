"""btrcpy, the Python engine of the btrc compiler.

The language lives in btrd files, not here: language/types.btrd says what each type is in C, and
language/core.btrd gives each core feature's pattern and the C it becomes. The engine reads them,
builds its parser from the patterns, and checks and emits code by following them.

    lexer.py     source text to tokens, with the symbols the patterns use
    parser.py    declarations, with a fixed syntax, and bodies, with a parser built from the patterns
    tree.py      a body's syntax tree as flat arrays
    language.py  reads types.btrd and core.btrd
    checker.py   type checks one function and writes its C
    units.py     the units of work: parse a file, check a function, compile a module, link
    store.py     the content-addressed cache
    build.py     runs the units in stages, in parallel, skipping every unit whose inputs are cached
"""
