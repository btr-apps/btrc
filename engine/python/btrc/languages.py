"""The language and its targets, loaded once in each interpreter, with everything that is built from them once.

A language's files are read and checked once for each version of btrc. After that the store has them as tables, with the
parsed bodies of the shorthands and what each pattern can need, and a worker makes its language from those.
"""

import os
import threading
from pathlib import Path

from . import interface as declarations
from . import loader, lowering, meta, reader, sharing, templates
from .build import packed
from .parser import LEAF, NODE, Grammar, below
from .store import places, saved

_languages: dict[tuple[str, str, str], loader.Language] = {}


def _write_cache(cache: Path, tables: object) -> None:
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.parent / f".{cache.name}.{os.getpid()}.{threading.get_ident()}"
    tmp.write_bytes(packed(tables))
    os.replace(tmp, cache)


def language(job: dict) -> loader.Language:
    """The language, with everything that is built from it once: its grammar, its shorthands'
    parsed bodies and its target. Loaded once per interpreter, using cached parsed btrd tables
    for the requested target when the store has them."""
    raw_id, req = job.get("raw", job["identity"]), job.get("target", "")
    known = job["language"], raw_id, req
    store_dir = Path(job["store"]) / "lang" if job.get("store") and raw_id else None
    if known in _languages:
        return _languages[known]
    directory = Path(job["language"])
    chosen, selected = req, None
    cache = store_dir / f"{raw_id}-{req}" if store_dir is not None and req else None
    tables = saved(job["store"], "lang", cache.name) if cache is not None else None
    if tables is None:
        picked = meta.select_btrd_files(directory, req)
        if picked is not None:
            chosen, selected = picked
            cache = store_dir / f"{raw_id}-{chosen}" if store_dir is not None else None
            tables = saved(job["store"], "lang", cache.name) if cache is not None else None
    if there := tables is not None:
        meta_raw, files_raw, prepared = tables
        loaded = loader.load(directory, meta.Meta(reader.unpack(meta_raw), True),
                             [(rel, reader.unpack(each)) for rel, each in files_raw])
    else:
        meta_decls = meta.schema()
        files = [(rel := str(p.relative_to(directory)), reader.read(p, rel))
                 for p in selected or meta.files_of(directory)]
        packs = reader.pack(meta_decls), [(rel, reader.pack(each)) for rel, each in files]
        loaded = loader.load(directory, meta.Meta(meta_decls), files)
    loaded.grammar = Grammar(loaded)
    if there:
        prepare(loaded, *prepared)
    else:
        lowering.prepare(loaded)
    loaded.compiled_targets = {}
    # A type that declares no constructor gets one with no parameters and an empty body, if its
    # declaration takes the kind of code that a constructor is.
    constructors = declarations.blank(loaded, "constructor", 1)
    loaded.constructed, loaded.default_constructor = next(iter(constructors.items()), (None, None))
    loaded.inline_member = next((pattern for pattern, (each, *_) in enumerate(loaded.grammar.patterns)
                                 if each.annotation("inline") and each.kind == loaded.constructed), None)
    loaded.defaults = declarations.blank(loaded, "default")  # by kind of code: what a program can leave out
    for feature in loaded.features:
        feature.defaulted = [index for index, parameter in enumerate(feature.parameters)
                             if parameter.kind in loaded.defaults]
    loaded.mentioned = declarations.mentioned(loaded)
    bind_overloads(loaded)
    loaded.pattern_heads = overload_heads(loaded)
    if not there:
        loaded.pattern_prelude = prelude_uses(loaded)
        tables = *packs, ((
            loaded.pattern_prelude, loaded.pattern_members, loaded.pattern_named, loaded.pattern_library), [
                (each.tree, each.trees, each.steps, each.repeated, each.loops, each.literal_fields, each.prelude,
                 each.sig_prelude) for each in loaded.features])
        if cache is not None:
            _write_cache(cache, tables)
    loaded._tables, loaded._cache_target = tables, chosen
    _languages[known] = loaded
    if chosen and chosen != req:
        _languages[job["language"], raw_id, chosen] = loaded
    return loaded


def prepare(loaded: loader.Language, patterns: tuple, features: list[tuple]) -> None:
    """Gives a language what `lowering.prepare` and `prelude_uses` worked out when its tables went into the store."""
    loaded.pattern_prelude, loaded.pattern_members, loaded.pattern_named, loaded.pattern_library = patterns
    for each, known in zip(loaded.features, features):
        (each.tree, each.trees, each.steps, each.repeated, each.loops, each.literal_fields, each.prelude,
         each.sig_prelude) = known


def overload_heads(loaded: loader.Language) -> list[tuple]:
    """Per-pattern generic-head guards for sound overload pre-filtering on concrete argument types."""
    excluded = ({loader.split(f.result)[0] for f in loaded.implicit}
                | {loader.split(f.parameters[0].kind)[0] for f in loaded.narrowed}
                | {loader.split(f.result)[0] for f in loaded.features if f.callable})
    open_coercion = any(f.result in f.generics and not (f.annotation("coercion").words() & {"lossless", "subtype"})
                        for f in loaded.implicit)
    out = []
    for overloads, orders in zip(loaded.grammar.patterns, loaded.grammar.orders):
        if open_coercion or len(overloads) <= 2:
            out.append(())
            continue
        guards = tuple(tuple(
            (pos, head + "<", loaded.generic[head].categories) for pos, idx in enumerate(order[0])
            if idx is not None and feat.parameters[idx].takes == "value"
            and (head := loader.split(feat.parameters[idx].kind)[0]) in loaded.generic and head not in excluded)
            for feat, order in zip(overloads, orders))
        out.append(guards if any(guards) else ())
    return out


def target_of(job: dict, lazy: bool = False) -> templates.Target:
    """Returns the compiled target requested by `job`, caching each target once per language. A `lazy` one compiles
    a template when a program first uses it, without the identifiers that all of them have. The store keeps those of
    a target that was compiled as a whole, and then any later one can be lazy and have them."""
    loaded, name = language(job), job.get("target", "")
    if name not in loaded.compiled_targets:
        known = f"{job['raw']}-{loaded._cache_target}-names" if job.get("raw") and loaded._cache_target else ""
        identifiers = saved(job["store"], "lang", known) if known else None
        compiled = (templates.load(loaded, name, True, set(identifiers or ())) if lazy or identifiers is not None
                    else templates.load(loaded, name))
        if known and not lazy and identifiers is None:
            _write_cache(Path(job["store"], "lang", known), sorted(compiled.identifiers))
        loaded.compiled_targets[name] = loaded.compiled_targets.setdefault(compiled.name, compiled)
    return loaded.compiled_targets[name]


def share(job: dict) -> None:
    """Writes what the workers of a build start with into its store, if this process loaded it for another one."""
    loaded, target = language(job), target_of(job)
    name = f"{job['raw']}-{loaded._cache_target}"
    for file, value in ((name, loaded._tables), (f"{name}-names", sorted(target.identifiers))):
        if loaded._cache_target and not any(map(os.path.exists, places(job["store"], "lang", file))):
            _write_cache(Path(job["store"], "lang", file), value)


def bind_overloads(language: loader.Language) -> None:
    """Connects each @overload operator feature to the expression patterns and @assignTarget features it
    overloads, and records the valid parameter counts (arities) of each operator."""
    by_syntax: dict[str, tuple[int, int]] = {}
    for pattern, overloads in enumerate(language.grammar.patterns):
        feature = overloads[0]
        syntax = feature.annotation("irreducible") or feature.annotation("reducible")
        if syntax and feature.kind == loader.VALUE:
            operands = sum(1 for index in feature.order if feature.parameters[index].takes == "value")
            by_syntax.setdefault(syntax.text(), (pattern, operands - 1))
    by_setter = {feature.name: sum(1 for p in feature.parameters if p.takes == "value") - 1
                 for feature in language.setters.values()}
    for name, feature in language.operators.items():
        fixed = None if feature.of is None or feature.of in feature.generics else feature.of
        arities = set()
        for target in feature.overloads:
            if target in by_syntax:
                pattern, arity = by_syntax[target]
                if arity < 0:
                    raise reader.LanguageError(f"{feature.where}: '{feature.name}': '{target}' has no receiver operand")
                language.pattern_operators[pattern] = (name, arity, feature.overload_category, fixed)
                arities.add(arity)
            elif target in by_setter:
                arity = by_setter[target]
                language.setter_operators[target] = (name, arity, fixed)
                arities.add(arity)
            else:
                raise reader.LanguageError(f"{feature.where}: '{feature.name}': @overload names unknown pattern or "
                                           f"@assignTarget '{target}'")
        feature.arities = frozenset(arities)
    language.op_feats = frozenset(f.name for p in language.pattern_operators for f in language.grammar.patterns[p])


def prelude_uses(language: loader.Language) -> list[tuple[str, ...]]:
    """For each feature: the @prelude types it requires. For each pattern: the @prelude types and
    operator member names any of its overloads or their shorthand bodies may use."""
    known = set(language.prelude.values())
    required, possible, ops, refs, maybe = {}, {}, {}, {}, {}
    named = sharing.ways((overloads[0].name, i) for i, overloads in enumerate(language.grammar.patterns))
    for feature in language.features:
        specs = [feature.result, *(p.kind for p in feature.parameters), *(p.of for p in feature.parameters if p.of),
                 *(p.subtype for p in feature.parameters if p.subtype)]
        sig_direct = {name for each in specs if each for name in loader.TYPE_NAME.findall(each) if name in known}
        feature.sig_prelude = tuple(sorted(sig_direct))
        direct, patterns = set(sig_direct), set()
        for node in [node for tree in lowering.body_nodes(feature) for node in below(tree)]:
            if node[0] == NODE:
                patterns.add(node[1])
            elif node[0] == LEAF and node[2] in language.prelude:
                direct.add(language.prelude[node[2]])
        setter = language.setters.get(feature.name)
        maybe[feature.name] = {feature.otherwise, *((setter.part, setter.part_call) if setter else ())} - {None}
        patterns.update(i for name in maybe[feature.name] for i in named(name))
        direct_ops = ({language.setter_operators[setter.name][0]}
                      if setter is not None and setter.name in language.setter_operators else set())
        direct_ops |= {language.pattern_operators[p][0] for p in patterns if p in language.pattern_operators}
        required[feature.name], possible[feature.name], ops[feature.name], refs[feature.name] = (
            set(direct), set(direct), direct_ops, patterns)
    named_feat = {feature.name for feature in language.features if feature.named_argument}
    changed = True
    while changed:
        changed = False
        for feature in language.features:
            for pattern in refs[feature.name]:
                overloads = language.grammar.patterns[pattern]
                must = (set() if pattern in language.pattern_operators or overloads[0].name in maybe[feature.name]
                        else set.intersection(*(required[each.name] for each in overloads)))
                may = set().union(*(possible[each.name] for each in overloads))
                op_may = set().union(*(ops[each.name] for each in overloads))
                for names, more in ((required, must), (possible, may), (ops, op_may)):
                    if not more <= names[feature.name]:
                        names[feature.name] |= more
                        changed = True
                if feature.name not in named_feat and any(each.name in named_feat for each in overloads):
                    named_feat.add(feature.name)
                    changed = True
    for feature in language.features:
        feature.prelude = tuple(sorted(required[feature.name]))
    language.pattern_named = {i for i, overloads in enumerate(language.grammar.patterns)
                              if any(each.name in named_feat for each in overloads)}
    foreign = {*language.generic, *known}  # code that names only numbers has none of these, unless a pattern makes one
    names = lambda *types: not foreign.isdisjoint(loader.TYPE_NAME.findall(" ".join(filter(None, types))))
    numbers = {each for type in language.types.values() if not (
        type.reference_counted or type.heap or type.native or type.abstract) for each in type.categories}

    def takes(each: loader.Feature) -> bool:
        """Whether code of numbers can use a feature: it takes nothing that a number can't be, and names no function or
        member, since fields.mark looks at those by their names."""
        return not any(
            p.takes == "Function" or p.has("memberOf")
            or names(p.kind, p.of if p.takes in ("Variable", "TypeName") else None)
            or not numbers >= {category for one in (p.kind, p.of) if (category := each.generics.get(one))}
            for p in each.parameters)

    language.pattern_library = {i for i, overloads in enumerate(language.grammar.patterns) if any(
        (possible[each.name] or names(each.result)) and takes(each) for each in overloads)}
    language.pattern_members = [
        tuple(sorted({*(language.pattern_operators[i][:1] if i in language.pattern_operators else ()),
                      *(op for feature in overloads for op in ops[feature.name])}))
        for i, overloads in enumerate(language.grammar.patterns)]
    return [tuple(sorted({name for feature in overloads for name in possible[feature.name]}))
            for overloads in language.grammar.patterns]
