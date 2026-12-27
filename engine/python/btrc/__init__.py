"""btrcpy, the btrc compiler in Python.

A language is declared in btrd files, not here. spec/schema.btrd declares what those files can
use: every annotation, and every built-in parameter node. A language's files declare its grammar
nodes, its types and its features: each feature has the pattern that is its syntax and, for a
reducible feature, the body that replaces it. A target's file has a template for each type and each
irreducible feature. The compiler's phases read those files and know no language:

    reader.py          reads one btrd file into its declarations and features
    restrictions.py    what the restrictions of a function say of an effect and of each other
    loader.py          a language's files to its tables, and refuses what schema.btrd doesn't declare
    languages.py       a language and its targets, loaded once for all jobs, from tables that the store keeps
    lexer.py           source text to tokens, with the symbols that the patterns use
    parser.py          tokens to a syntax tree, by a grammar built from the patterns
    type_names.py      the name of a type as text, from the tree of what a program writes
    type_text.py       that text: the lengths in it, and how a message writes it
    symbol_table.py    what each name refers to: scopes, and keeping the names in a reducible's
                       body apart from the program's
    interface.py       parse-time passes: independent members, declaration interfaces and mentions
    types.py           the type checker: overload resolution and type inference
    inference.py       infers the types that the type checker needs
    members.py         resolves member accesses, operators and assignment targets
    flow_analysis.py   what a test tells about a variable in the code that runs after it
    lowering.py        replaces each reducible use with its body, until only irreducible features remain
    lengths.py         how many items a program wrote, and the check of an array's index
    elements.py        changes a part of an element where it is stored
    synthesized.py     the members that a type has without declaring them: a struct's constructor, those that are
                       made from fields, and the values of an enum
    derived.py         what a type gets from the values in it: its categories, and whether it can be a key
    rules.py           the checks that need a whole function, such as: every path returns a value
    promises.py        the checks of a contract, of handlers, and of what an override keeps of its function
    workgroups.py      what the threads of a GPU's workgroup do together, and how a CPU runs them in turn
    templates.py       a target's file, read once: its operators, its reserved names and its templates
    slots.py           and the text of a template: its lines, and the slots in them
    code_generator.py  a checked declaration to the target's code, by filling the target's templates

    manifest.py        a package's btrc.toml and btrc.lock, checked against spec/manifest.toml
    jobs.py            the two jobs that run those phases: parse one file, check one declaration
    meta.py            what spec/schema.btrd declares, which every annotation is checked against
    stages.py          the build's queries for those jobs
    modules.py         and those for the names of modules: what a package and its files can import
    descriptions.py    and what `check` gets besides the code: the shape of a type, and the declaration itself
    constant_rules.py  and those for constants: which are numbers, and which are stored as data
    program.py         the build's queries for the program: the instances of generic functions it uses,
                       its files in the target, its objects and its executable
    effect_queries.py  and those for what the declarations of the whole program do together: effect_graph.py
    sections.py        the order of the declarations in a file of the target

The build, which knows no language either:

    build.py           decides from one stat per file whether anything changed since the last build
    run.py             one build that has work to do: its inputs, its saved graph, its outputs, and the
                       queries for files, modules, the C compiler and the linker
    queries.py         the build as queries over a saved graph, so a build reruns only what an edit reaches
    scheduler.py       runs jobs on this thread and on workers it starts when they pay off
    workers.py         those workers: copies of the process, or new ones
    store.py           the content-addressed cache, shared by every package and branch
    installed.py       the graph of a check of the standard library, which a package's first check begins with
    toolchain.py       runs the C compiler and linker directly, once a probe shows that gives the same bytes
    packages.py        the packages that a package uses, from folders, the stdlib and git repositories, which
                       tools/packages asks
    libraries.py       the libraries that a program is linked with, and a package built as one
    declarations.py    what tools/declarations needs to write the C declarations that a binding uses
"""
