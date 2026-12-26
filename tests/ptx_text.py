"""Checks PTX without NVIDIA's driver, and with the driver where there is one.

Every register is declared once in its block, before what uses it, and something writes it. Each operand has the size
that the instruction's types say, a float's number is written as its bits, and a branch goes to a label of the function.
"""

import re
from pathlib import Path

import gpu_devices

SIZES = {"pred": 0, **{f"{kind}{size}": max(size, 32) for kind in "busf" for size in (8, 16, 32, 64)}}
SPECIAL = {f"%{name}.{axis}" for name in ("tid", "ntid", "ctaid") for axis in "xyz"}
ALIKE = {"mov", "add", "sub", "mul", "div", "rem", "min", "max", "and", "or", "xor", "not", "neg", "abs", "sqrt", "fma", "mad", "brev"}
PART = re.compile(r"""\s+|//.*|(?P<label>[%\w]+):|(?P<brace>[{}])|(?P<head>\.(version|target|address_size|reqntid)\ .*)
    |\.visible\ \.entry\ (?P<entry>\w+)\((?P<parameters>[^)]*)\)|(?P<line>[^;{}]*(\{[^{}]*\}[^;{}]*)*);""", re.X)


def shape(name: str) -> list:
    """What an instruction's operands are: a size, "label", "memory" or "any", from the result on."""
    base, *words = name.split(".")
    types = [SIZES[word] for word in words if word in SIZES]
    if "wide" in words:  # the product of two numbers has 64 bits, and so has what mad adds to it
        return [64, 32, 32, 64] if base == "mad" else [64, 32, 32]
    if base in ALIKE:
        return types * {"mad": 4, "fma": 4}.get(base, 2 if base in ("mov", "not", "neg", "abs", "sqrt", "brev") else 3)
    return {"shl": [*types, *types, 32], "shr": [*types, *types, 32], "setp": [0, *types, *types],
            "selp": [*types * 3, 0], "cvt": types, "popc": [32, *types], "clz": [32, *types], "cvta": [64, "any"],
            "ld": [*types, "memory"], "st": ["memory", *types], "atom": [*types, "memory", *types * (2 if "cas" in words else 1)],
            "bra": ["label"], "ret": [], "bar": ["any"],
            "tex": [32, "memory", 32] if "level" in words else [32, "memory"],
            "txq": [32, "memory", 32] if "level" in words else [32, "memory"]}[base]


class Text:
    def __init__(self, text: str):
        self.text, self.used, self.read, self.written = text, set(), set(), set()
        self.scopes: list[dict[str, object]] = [{}]
        self.labels = set(re.findall(r"^\s*([%\w]+):", text, re.M))
        self.entries, self.heads, at = {}, [], 0
        while at < len(text):
            part = PART.match(text, at)
            assert part and part.end() > at, f"not PTX: {text[at:at + 120]!r}"
            at = part.end()
            if part["head"]:
                self.heads.append(part["head"])
            elif part["entry"]:
                self.entries[part["entry"]] = [each.strip() for each in part["parameters"].split(",") if each.strip()]
                self.scopes[0].update({re.search(r"(\w+)(\[\d+\])?$", each)[1]: "symbol" for each in self.entries[part["entry"]]})
            elif part["brace"] == "{":
                self.scopes.append({})
            elif part["brace"]:
                self.scopes.pop()
            elif part["line"] is not None:
                self.line(part["line"].strip())
        assert len(self.scopes) == 1, "a block has no end"
        assert not self.read - self.written, f"nothing writes {sorted(self.read - self.written)[:5]}"

    def declare(self, name: str, what) -> None:
        assert name not in self.scopes[-1], f"{name} is declared twice"
        self.scopes[-1][name] = what

    def line(self, line: str) -> None:
        if line.startswith((".local", ".global", ".shared")):
            assert (found := re.search(r"\.align \d+ \.\w+ ([%\w]+)(\[\d+\])+", line)), line
            return self.declare(found[1], "symbol")
        if line.startswith(".reg"):
            _, kind, names = line.split(None, 2)
            for name in names.split(","):
                many = re.fullmatch(r"([%\w]+)<(\d+)>", name.strip())
                for each in [f"{many[1]}{n}" for n in range(int(many[2]))] if many else [name.strip()]:
                    self.declare(each, SIZES[kind[1:]])
            return
        guard = re.match(r"@!?(%\w+) ", line)
        if guard:
            self.operand(guard[1], 0, line, False)
            line = line[guard.end():]
        name, _, rest = line.partition(" ")
        self.used.add(name)
        given = [each.strip() for each in re.findall(r"(?:\[[^\]]*\]|\{[^}]*\}|[^,\[{])+", rest) if each.strip()]
        wanted = shape(name)
        assert len(given) == len(wanted), f"{line}: {len(wanted)} operands"
        floats = "f32" if ".f32" in name and not name.startswith(("cvt", "tex", "txq")) else ""
        for n, (each, what) in enumerate(zip(given, wanted)):
            whole = re.fullmatch(r"\{(.*)\}", each)
            for one in whole[1].split(",") if whole else [each]:
                assert not (floats and re.fullmatch(r"-?\d+|0x.*", one.strip())), f"{line}: a float is written as its bits"
                self.operand(one.strip(), what, line, n == 0 and not name.startswith(("st", "bra", "bar")))

    def operand(self, each: str, what, line: str, result: bool) -> None:
        if what == "label":
            assert each in self.labels, f"{line}: no such label"
        elif what == "memory":
            assert re.fullmatch(r"\[.*\]", each), f"{line}: {each} is no address"
            assert re.fullmatch(r"\[[%\w]+(\+\d+(\*\d+)?)?(,.*)?\]", each), f"{line}: an address has one register or parameter, and a number"
            for n, name in enumerate(re.findall(r"%\w+|\bp\d+", each)):  # an address, then the coordinates of a texel
                self.operand(name, "any" if name[0] == "p" else 32 if n else 64, line, False)
        elif each[0] in "-0123456789":
            assert not result and re.fullmatch(r"-?\d+|0x[0-9A-F]{4}|0f[0-9A-F]{8}|0d[0-9A-F]{16}", each), (
                f"{line}: {each}")  # 0x and four digits are the bits of an f16, which no instruction has as its type
        elif each not in SPECIAL:
            found = next((scope[each] for scope in reversed(self.scopes) if each in scope), None)
            assert found is not None, f"{line}: {each} isn't declared"
            assert what in ("any", found) or found == "symbol" and line.startswith("mov.b64"), f"{line}: {each} has {found} bits"
            if found != "symbol":
                (self.written if result else self.read).add(each)


def verify_ptx(path: str | Path) -> dict:
    """What one file says: its entry point and the entry's parameters, its instructions, the sizes of items, the text."""
    text = Path(path).read_text()
    found = Text(text)
    assert [each.split()[0] for each in found.heads] == [".version", ".target", ".address_size", ".reqntid"], found.heads
    [(entry, parameters)] = found.entries.items()
    errors = gpu_devices.ptx_errors(text, entry)
    assert not errors, f"{errors}\n---\n{text}"
    multiplied = {int(size) for size in re.findall(r"m(?:ul|ad)\.wide\.u32 [^,;]+, [^,;]+, (\d+)[,;]", text)}  # an index, by an item's size
    return {"entry": entry, "parameters": parameters, "used": found.used, "multiplied": multiplied, "text": text}


def verify_ptx_files(paths) -> dict[str, dict]:
    """Checks every file of a build, by its entry point's own name."""
    found = {}
    for path in map(Path, paths):
        name = path.stem.rpartition(".")[2]
        found[name] = verify_ptx(path)
        assert found[name]["entry"].endswith(f"_q{name}"), "a file is named after its entry point"
    return found
