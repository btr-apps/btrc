"""Expands each entry point of a module into one function of scalar instructions, for `@format(bitstream)`.

A call is written in place. A value of a type with parts is a tuple of its parts, and an instruction with such an
operand is made once for each of them, so a target that has no calls, vectors or structs runs code that does. Which
instructions, definitions and records there are comes from the target's `.btrd` templates, as these forms:

- `(macro name ($a ($b default) *more) forms...)`: `(name x y)` stands for the forms. An argument is evaluated
  first, `$b` is `default` without one, and what `*more` stands for is copied as it is.
- `(def %symbol table list nodes...)`: a definition, which goes into the list when something first refers to it.
- `(size %type bytes lane)`: a scalar's size in memory, and the bytes of the lane that it is loaded in.
- `(type %type (%part offset)...)`: a type with parts.
- `(fn %name ((%a %type)...) (%result %type) statements...)`: a function. `ref` in place of a type makes the parameter
  the place that the argument names, and not a variable of its own.
- `(expand %name arguments...)`: the value of a call of it, whose statements are written here.
- `(lazy %name value)`: a value that is made at the start of the entry point when something first refers to it.
- `(entry name (lazies) body nodes...)`: an entry point, and what is in its file.

The target's macros `slot`, `load`, `store`, `plus`, `number`, `nil`, `load:<memory>:<type>`, `lane:<memory>:<type>`
and `store:<memory>:<type>` make the instructions of variables and memory."""

import dataclasses
import re

from .bitstream import Assembler
from .encoder import Lowerer, parse_sexp

NAME = re.compile(r"\$\w+")
CONTROL = {"sel", "rep", "rep_post", "exit_loop", "next_loop"}
NODES = {"rec": 1, "subblock": 2, "bits": 0, "bytes": 0}  # how many words each has before its own nodes


class Unsupported(Exception):
    """An entry point, and what it does that its target can't."""


@dataclasses.dataclass(frozen=True)
class Slots:
    """A variable: one slot for each scalar, nested like the parts of its type."""
    of: tuple | str


@dataclasses.dataclass(frozen=True)
class Memory:
    """A value in a buffer, `offset` bytes after `base`, or the whole buffer while `base` is None."""
    kind: str
    ty: str
    handle: str
    base: str | None = None
    offset: int = 0


def scalars(value) -> list:
    """The scalars of a value, in order."""
    return [each for part in value for each in scalars(part)] if isinstance(value, tuple) else [value]


def by_part(do, *values):
    """What `do` gives for each scalar of the values, nested as they are. One without parts goes with every part."""
    counts = [len(each) for each in values if isinstance(each, tuple)]
    if not counts:
        return do(*values)
    return tuple(by_part(do, *(each[i] if isinstance(each, tuple) else each for each in values))
                 for i in range(max(counts)))


def filled(macro: list, args: list, value) -> list:
    """The forms that the use of a macro stands for."""
    params, *body = macro
    given = {}

    def copied(node):
        if isinstance(node, list):
            return [each for x in node for each in (given[x] if isinstance(x, str) and x in given else [copied(x)])]
        return NAME.sub(lambda m: given[m[0]][0], node) if isinstance(node, str) else node

    for i, param in enumerate(params):
        name, *default = param if isinstance(param, list) else [param]
        given[name] = args[i:] if name[0] == "*" else [value(args[i] if i < len(args) else copied(default)[0])]
    return copied(body)


class Expansion(Lowerer):
    """The expansion of one entry point. `known` has the module's forms, by their first word and their name."""

    def __init__(self, known: dict[str, dict], cfg: list, name: str, lazies: list, body: list, *nodes):
        super().__init__([cfg])
        self.known, self.name, self.defs = known, name, dict(known["def"])
        self.lazy = known["lazy"] | {symbol: value for _, symbol, value in lazies}
        self.lists, self.flags, self.held, self.slot_types, self.calls, self.exit = {}, {}, {}, {}, [], ""
        self.taken, self.free = [], {}  # slots of this call, and by type those of calls that ended
        self.slots, self.head, main = [], [("%_start", [])], self.blocks
        self.start_block("%_main")
        self.place(body)
        self.emit_tpl("ret_void", {})
        self.blocks, self.term = self.head, False
        self.emit_tpl("br", {"$dst": "%_main"})
        self.head[0][1][:0] = self.slots
        self.lists["body"] = self.instructions(self.head + main)
        self.nodes = self.plan(nodes)

    # What the file has: definitions and records.

    def plan(self, forms: list) -> list:
        """The nodes that forms stand for, after the definitions they refer to."""
        out = []
        for form in forms:
            h, *rest = form if isinstance(form, list) else [None]
            if h in self.known["macro"]:
                out += self.plan(filled(self.known["macro"][h], rest, self.expr))
            elif h == "each":
                out.append(self.lists.setdefault(rest[0], []))
            elif h == "given":
                out += self.plan(rest[1] if self.flags.get(rest[0]) or self.lists.get(rest[0]) else rest[2])
            elif h in NODES:
                out.append((h, *rest[:NODES[h]], self.plan(rest[NODES[h]:])))
            elif h in ("mark", "span", "digest"):
                out.append(tuple(form))
            elif (made := self.expr(form)) is not None:
                out.append(self.needed(made))
        return out

    def needed(self, atom: str) -> str:
        """Defines the symbol in an operand."""
        symbol = atom if atom.startswith("%") else atom.partition(":")[2]
        if self.defs.get(symbol):
            (table, where, *nodes), self.defs[symbol] = self.defs[symbol], None
            planned = self.plan(nodes)
            self.lists.setdefault(where, []).append(("def", symbol, table, planned))
        return atom

    def instructions(self, blocks: list) -> list:
        """The nodes of the blocks that something jumps to."""
        by_label, seen, todo, out = dict(blocks), set(), [blocks[0][0]], []
        while todo:
            seen.add(label := todo.pop())
            todo += [each for each in by_label[label][-1][2] if each in by_label and each not in seen]
        for label, made in blocks:
            if label in seen:
                out.append(("def", label, "blk", []))
                out += [("ins", symbol, self.cfg["relative"], op, [self.needed(str(each)) for each in operands])
                        for symbol, op, operands in made]
        return out

    # What the function does.

    def at_start(self, node):
        """Evaluates a form at the start of the entry point, after the forms that it refers to, also from a branch.
        Its variables live until the end, so they are none of a call that ended, which later calls write to again."""
        kept = self.blocks, self.term, self.env, self.free, self.taken
        self.blocks, self.term, self.env, self.free, self.taken = [("", [])], False, {}, {}, []
        made = self.place(node)
        (_, first), *more = self.blocks
        self.head[-1][1].extend(first)
        self.head += more
        self.blocks, self.term, self.env, self.free, self.taken = kept
        return made

    def slot(self, ty: str) -> str:
        """A new slot, which is made before everything else."""
        kept, self.blocks = self.blocks, [("", self.slots)]
        made = self.expr(["slot", ty])
        self.blocks = kept
        return made

    def stmt(self, node) -> None:
        if node and not self.term:
            self.place(node)

    def arg(self, node, prev=None):
        if node in self.lazy and node not in self.env:
            self.env[node] = self.lazy[node] = self.at_start(self.lazy[node])
        return self.env.get(node, node)

    def expr(self, node):
        """The value of a form: what is in a place, if the form names one."""
        made = self.place(node)
        if isinstance(made, Slots):
            return by_part(self.read, made.of)
        return self.fetch(made) if isinstance(made, Memory) and made.base is not None else made

    def steps(self, forms: list):
        self.run(forms[:-1])
        return self.place(forms[-1]) if forms else None

    def place(self, node):
        """The value of a form, or the place that it names."""
        if not isinstance(node, list):
            return self.arg(node)
        h, *rest = node
        if h in self.known["macro"]:
            return self.steps(filled(self.known["macro"][h], rest, self.expr))
        if h == "seq":
            return self.steps(rest)
        if h == "part":
            return self.part(self.place(rest[0]), int(rest[1]))
        if h == "expand":
            return self.call(*rest)
        if h == "def":
            self.defs.setdefault(rest[0], rest[1:])
            return rest[0]
        if h == "variable":
            self.env[rest[0]] = self.variable(rest[1], *map(self.expr, rest[2:]))
        elif h == "st":
            value = self.expr(rest[1])
            self.store(self.place(rest[0]), value)
        elif h == "ret":
            self.emit_tpl("br", {"$dst": self.exit})
        elif h == "put":
            self.lists.setdefault(rest[0], []).append(self.plan(rest[1:]))
        elif h in CONTROL:
            super().stmt(node)
        else:
            return self.made(h, *map(self.expr, rest))
        return None

    def made(self, h: str, head, *args):
        """The value of a form whose arguments are all values."""
        if h == "op":
            return by_part(lambda *each: self.instruction(int(head), each), *args)
        if h == "eff":
            return self.emit_fn(int(head), args)
        if h == "parts":
            return head, *args
        if h == "mem":
            return Memory(head, *args)
        if h == "at":
            return dataclasses.replace(head, base=args[0] if args else "")
        if h == "zero":
            return self.shaped(head, (self.expr(["nil", ty]) for ty, _ in self.leaves(head)))
        if h == "count":
            return str(sum(len(self.lists.get(name, ())) for name in (head, *args)))
        if h == "flags":
            self.flags[head] = self.flags.get(head, 0) | int(args[0] if args else "0", 0)
            return None if args else str(self.flags[head])
        if h != "fold":
            raise ValueError(f"unknown form {h!r}")
        first, *others = args if len(args) > 1 else scalars(args[0])
        for each in others:
            first = self.expr([head, first, each])
        return first

    def instruction(self, op: int, operands: tuple) -> str:
        out = self.fresh()
        self.emit_fn(op, [each.handle if isinstance(each, Memory) else each for each in operands], out)
        return out

    def call(self, name: str, *args):
        params, (result, ty), *body = self.known["fn"][name]
        if name in self.calls:
            raise Unsupported(self.name, f"a function that calls itself, which '{name.partition('_')[2]}' does")
        given = [(param, ty, self.place(each) if ty == "ref" else self.expr(each))
                 for (param, ty), each in zip(params, args)]
        kept, self.taken = (self.env, self.loops, self.exit, self.taken), []
        self.env, self.loops, self.exit = {result: self.variable(ty)}, [], self.fresh("%_x")
        self.env |= {param: value if ty == "ref" else self.variable(ty, value) for param, ty, value in given}
        self.calls.append(name)
        self.run([*body, ["ret"]])
        self.start_block(self.exit)
        value = self.expr(result)
        self.calls.pop()
        for slot in self.taken:
            self.free.setdefault(self.slot_types[slot], []).append(slot)
        self.env, self.loops, self.exit, self.taken = kept
        return value

    # Variables and memory.

    def variable(self, ty: str, value=None) -> Slots:
        made = []
        for each, _ in self.leaves(ty):
            if each not in self.known["size"]:  # a buffer has no slot, since nothing is stored for it
                made.append(self.fresh())
            else:
                made.append(self.free[each].pop() if self.free.get(each) else self.slot(each))
            self.taken.append(made[-1])
            self.slot_types[made[-1]] = each
        slots = Slots(self.shaped(ty, iter(made)))
        if value is not None:
            self.store(slots, value)
        return slots

    def read(self, slot: str):
        return self.held[slot] if slot in self.held else self.expr(["load", slot, self.slot_types[slot]])

    def part(self, whole, i: int):
        if isinstance(whole, tuple):
            return whole[i]
        if isinstance(whole, Slots):
            return Slots(whole.of[i])
        ty, offset = self.known["type"][whole.ty][i]
        return dataclasses.replace(whole, ty=ty, offset=whole.offset + int(offset))

    def leaves(self, ty: str, offset: int = 0) -> list:
        """The scalars of a type, each with its offset."""
        if ty not in self.known["type"]:
            return [(ty, offset)]
        return [each for part, at in self.known["type"][ty] for each in self.leaves(part, offset + int(at))]

    def shaped(self, ty: str, values):
        """A value of a type from its scalars."""
        if ty not in self.known["type"]:
            return next(values)
        return tuple(self.shaped(part, values) for part, _ in self.known["type"][ty])

    def runs(self, at: Memory) -> list:
        """The scalars of a value in memory, as neighbours that one instruction reaches: type, size, offset, count."""
        out, row = [], self.cfg["row"]
        for ty, offset in self.leaves(at.ty, at.offset):
            size, lane = map(int, self.known["size"][ty])
            last, _, first, n = out[-1] if out else ("", 0, 0, 0)
            if (last == ty and offset == first + n * size and size == lane and n < self.cfg["lanes"]
                    and offset // row == first // row):
                out.pop()
            else:
                first, n = offset, 0
            out.append((ty, size, first, n + 1))
        return out

    def address(self, at: Memory, offset: int) -> str:
        if at.base and not offset:
            return at.base
        number = self.expr(["number", str(offset)])
        return self.expr(["plus", at.base, number]) if at.base else number

    def fetch(self, at: Memory):
        """Loads a value from memory: by rows, from a kind of memory that is addressed so."""
        out, row = [], self.cfg["row"] if at.kind == self.cfg["rows"] else 0
        for ty, size, first, n in self.runs(at):
            lane, within = int(self.known["size"][ty][1]), first % row if row else 0
            where = self.expr(["number", str(first // row)]) if row else self.address(at, first)
            got = self.expr([f"load:{at.kind}:{ty}", at.handle, where, str((1 << n) - 1)])
            out += [self.expr([f"lane:{at.kind}:{ty}", got, str(byte // lane), str(8 * (byte % lane))])
                    for byte in range(within, within + n * size, size)]
        return self.shaped(at.ty, iter(out))

    def store(self, place, value) -> None:
        values = iter(scalars(value))
        if isinstance(place, Memory):
            for ty, _, first, n in self.runs(place):
                self.expr([f"store:{place.kind}:{ty}", place.handle, self.address(place, first), str((1 << n) - 1),
                           *(next(values) for _ in range(n))])
            return
        for slot, each in zip(scalars(place.of), values):
            if not isinstance(each, Memory):
                self.expr(["store", slot, each])
            elif self.held.setdefault(slot, each) != each:
                raise Unsupported(self.name, "a choice between buffers while the shader runs")


def encode(target, text: str) -> dict[str, bytes]:
    """The files that a module's text stands for, by what each adds to the module's name: an entry point's own name,
    or nothing for `@format(words)`, whose one file has them all."""
    forms, known, cfg = parse_sexp(text), {h: {} for h in ("macro", "def", "size", "type", "fn", "lazy", "entry")}, []
    if target.format == "words":
        return {"": Lowerer(forms).pack_words()}
    forms.sort(key=lambda form: form[0] != "macro")
    while forms:
        form = forms.pop(0)
        if form[0] == "cfg":
            cfg = form
        elif form[0] in known["macro"]:
            forms[:0] = filled(known["macro"][form[0]], form[1:], str)
        else:
            known[form[0]][form[1]] = form[2] if form[0] == "lazy" else form[2:]
    files = {}
    for symbol, entry in known["entry"].items():
        name = symbol.rpartition(target.separator)[2]
        made = Expansion(known, cfg, name, *entry)
        files[f".{name}"] = Assembler(made.cfg).assemble(made.nodes)
    return files
