"""btrcpy, the Python engine of the btrc compiler.

A language lives in btrd files, not here. compiler/meta.btrd declares the words those files are
written in: every annotation, and every kind of hole a feature can have. A language's files give
its sorts, its types and its features, each feature with the pattern that is its syntax and, for a
shorthand, the body it stands for. A target's file gives the text that each type and each core
feature becomes. The mechanisms read those files and know no language:

    loader.py          reads a language's files into tables, and refuses what meta.btrd doesn't declare
    lexer.py           text to tokens, with the symbols the patterns spell
    parser.py          tokens to a tree, by a grammar built from the patterns
    symbol_table.py    what each name means: scopes, and what keeps a shorthand's own names its own
    types.py           which overload a piece of code means, and the type of every expression
    lowering.py        a use of a shorthand becomes its body, until only core features are left
    rules.py           facts about a whole unit, worked out from the facts its core features state
    code_generator.py  core features to the target's text, by the target's templates

    jobs.py            the units of work made of them: parse one file, check one unit
    stages.py          the build's queries for a language read this way

The build half, which knows no language:

    build.py           decides from one stat per file whether anything changed since the last build
    run.py             one build that has work to do: its inputs, its saved graph, its outputs, and the
                       queries that know no language
    queries.py         the build as queries over a saved graph, so a build reruns only what an edit reaches
    scheduler.py       runs units on this thread and on workers it starts when they pay off
    store.py           the content-addressed cache, shared by every package and branch
    toolchain.py       runs the C compiler and linker directly, once a probe shows that gives the same bytes

btrc itself still builds with the language half those mechanisms replace: these two files and the
ones in old/ (see its docstring), which only shrink.

    pipeline.py        the queries that parse, check and write a btrc program
    units.py           the units of work in Python: parse a file, check a function
"""
