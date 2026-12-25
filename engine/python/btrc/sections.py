"""The order of the declarations in a file of the target: each after what it needs."""


def after(keys, needs) -> list:
    """The keys, each after what `needs` gives for it, and each once. In a cycle the first one comes last."""
    seen, out = set(), []

    def visit(key) -> None:
        if key not in seen:
            seen.add(key)
            for each in needs(key):
                visit(each)
            out.append(key)

    for key in keys:
        visit(key)
    return out


def order_section(items: list) -> list[str]:
    """Deduplicates section entries and orders keyed items topologically after their dependencies."""
    needs, by_key = {}, {}
    for raw in items:
        item_key, deps, text = raw if isinstance(raw, list) else ("", (), raw)
        if text not in needs:
            needs[text] = deps
            if item_key:
                by_key.setdefault(item_key, []).append(text)
    return after(needs, lambda text: [each for dep in needs[text] for each in by_key.get(dep, ())])
