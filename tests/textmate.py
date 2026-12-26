"""Colors a text by a TextMate grammar as an editor does, with what the extension's grammar uses of that."""

import re


def colors(grammar: dict, text: str) -> dict[int, str]:
    """The color of each character that has one. In a line, the pattern that matches first wins, and of two at the same
    place the one that is listed first. Inside a pattern with a begin and an end, its end is the first of all."""

    def listed(patterns: list[dict]) -> list[dict]:
        found = []
        for each in patterns:
            each = grammar["repository"][each["include"][1:]] if "include" in each else each
            found += [each] if "match" in each or "begin" in each else listed(each["patterns"])
        return found

    def compiled(name: str, patterns: list[dict], end: str | None) -> tuple:
        return name, end and re.compile(end), [(re.compile(each.get("match") or each["begin"]), each)
                                               for each in listed(patterns)]

    made, inside, start = {}, [compiled("", grammar["patterns"], None)], 0
    known: dict[int, tuple] = {}
    for line in text.split("\n"):
        at = 0
        while True:
            name, end, patterns = inside[-1]
            found = [(match.start(), number, match, each) for number, (pattern, each) in enumerate(
                ([(end, None)] if end else []) + patterns) if (match := pattern.search(line, at))]
            if not found:
                break
            first, _, match, each = min(found, key=lambda one: one[:2])
            color = name if each is None else each.get("name", name)
            made |= {start + place: name for place in range(at, first)} | {
                start + place: color for place in range(first, match.end())}
            if each is None:
                inside.pop()
            elif "begin" in each:
                inside.append(known.setdefault(id(each), compiled(color, each["patterns"], each["end"])))
            elif match.end() == at:
                break
            at = match.end()
        made |= {start + place: inside[-1][0] for place in range(at, len(line))}
        start += len(line) + 1
    return {place: color for place, color in made.items() if color}
