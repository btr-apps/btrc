"""btrcpy, the Python engine of the btrc compiler.

The language lives in btrd files, not here. language/types.btrd says what each type is in C,
language/core.btrd gives each core feature's pattern and the C it becomes, language/features/ holds
the shorthands, each written in btrc as the plainer code it stands for, and language/targets.btrd
holds the C target's reserved words, flags, headers and main wrapper. The engine reads them, builds
its parser from the patterns, checks and lowers code by following them, and emits only core C.

The build half, which knows no language:

    build.py      decides from one stat per file whether anything changed since the last build
    run.py        one build that has work to do: its inputs, its saved graph, its outputs, and the
                  queries that know no language
    queries.py    the build as queries over a saved graph, so a build reruns only what an edit reaches
    scheduler.py  runs units on this thread and on workers it starts when they pay off
    store.py      the content-addressed cache, shared by every package and branch
    toolchain.py  runs the C compiler and linker directly, once a probe shows that gives the same bytes

The language half being replaced. Its queries and units, then the files in old/ (see its docstring),
which only shrink:

    pipeline.py   the queries that parse, check and write a btrc program
    units.py      the units of work in Python: parse a file, check a function

    lexer.py      source text to tokens, with the symbols the patterns use
    parser.py     declarations, with a fixed syntax, and bodies, with a parser built from the patterns
    tree.py       a body's syntax tree as flat arrays, children before their parent
    language.py   reads types.btrd, core.btrd, features/ and targets.btrd
    checker.py    type checks one function, or one instance of a generic one, and builds its C as a tree
    objects.py    how objects live in C: a class's struct and its counting functions
    c.py          C templates as trees, and the printer that writes them with only the parentheses needed
"""
