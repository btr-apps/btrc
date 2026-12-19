"""How objects live in C.

An object is a struct on the heap that starts with a count of the references to it. Each class
gets these functions in its module's C file, written from its declaration alone, so they cost no
checking and read no function's body:

    Class__new(...)       makes one: zeroed and counted once, with its fields' starting values,
                          then runs the constructor's body, Class__init, if the class has one
    Class__retain(o)      counts one more reference and gives the object back
    Class__release(o)     counts one fewer. At none it runs the destructor, Class__destroy, which
                          may keep the object alive; if nothing did, it lets go of the object's
                          fields, last first, and frees it. Releasing nothing does nothing.
    Class__store(&p, o)   puts a reference in a place, then lets go of the one the place held, so
                          `node = node.next` is safe, and gives the object back

btrc names can't hold `__`, so these never meet a method's name. How an object is allocated and
freed is spelled in targets.btrd's @object.
"""

from __future__ import annotations

from .c import Printer, fill
from .language import Language, Type
from .parser import Declaration

def object_type(qualified: str, declaration: Declaration | None = None) -> Type:
    """A class's type, named with its module. The checker gives it the declaration, with each class
    the declaration's signatures name qualified the same way."""
    return Type(qualified, qualified.replace(".", "_") + " *", categories=frozenset({"object"}),
                declaration=declaration, is_object=True)


def function(type: Type, name: str) -> str:
    """The C name of one of a class's own functions: new, init, retain, release, store or destroy."""
    return f"{type.structure}__{name}"


def typedef(type: Type) -> str:
    return f"typedef struct {type.structure} {type.structure};"


class Writer:
    """Writes a class's C, and the pieces of it that other C files need."""

    def __init__(self, language: Language):
        self.language = language
        self.objects = language.target.objects
        self.printer = Printer(language.target.grammar)

    def type_of(self, name: str) -> Type | None:
        """A type a class's signature names: a built-in type, or a class, which the signature spells
        with its module. Anything else isn't a type, which the class's own check reports."""
        if name in self.language.types:
            return self.language.types[name]
        return object_type(name) if "." in name else None

    def c_name(self, name: str) -> str:
        return name + "_" if name in self.language.target.reserved else name

    def fields(self, declaration: Declaration) -> list[tuple[Declaration, Type]]:
        """A class's fields that have a type a value can have, in order."""
        found = []
        for member in declaration.members:
            type = self.type_of(member.result) if member.kind == "field" else None
            if type is not None and type.name != "void":
                found.append((member, type))
        return found

    def structure(self, type: Type) -> tuple[str, set[str], set[str]]:
        """A class's struct definition, and the typedefs and headers it needs."""
        count = self.language.types[self.objects.count_type]
        typedefs, includes = {typedef(type)}, {count.include} - {None}
        members = [(count.c, self.objects.count)]
        for member, field in self.fields(type.declaration):
            members.append((field.c, self.c_name(member.name)))
            if field.is_object:
                typedefs.add(typedef(field))
            elif field.include:
                includes.add(field.include)
        return self.printer.structure(type.structure, members), typedefs, includes

    def prototype(self, type: Type, name: str, parameters: list[tuple[str, str]] | None = None) -> str:
        """The prototype of one of a class's own functions. `new` and `init` take the constructor's
        parameters, as C types and names."""
        if name == "new":
            return self.printer.prototype(type.c, function(type, name), parameters or [])
        if name == "init":
            return self.printer.prototype("void", function(type, name), [(type.c, "self"), *(parameters or [])])
        if name == "store":
            return self.printer.prototype(type.c, function(type, name), [(type.c + "*", "place"), (type.c, "object")])
        result = type.c if name == "retain" else "void"
        return self.printer.prototype(result, function(type, name), [(type.c, "self" if name == "destroy" else "object")])

    def literal(self, text: str, type: Type) -> tuple[tuple | None, set[str], tuple[str, str] | None]:
        """A field's starting value as C, with the headers it needs, or the error it makes. It's a
        number, or a word a core feature defines with no parameters, like `true`."""
        negative, word = text.startswith("-"), text.lstrip("-")
        if word[:1].isdigit():
            digits = word.replace("_", "")
            if "integer" not in type.categories:
                return None, set(), ("E0103", f"expected {type.name}, found a number")
            if not type.holds(-int(digits) if negative else int(digits)):
                return None, set(), ("E0105", f"{text} doesn't fit in {type.name}")
            tree = fill(type.literal_tree, {"value": ("name", digits)})
            return ("unary", "-", tree) if negative else tree, {type.include} - {None}, None
        syntax = self.language.prefix.get(word)
        features = [feature for feature in syntax.features if not feature.parameters] if syntax else []
        if negative or not features:
            return None, set(), ("E0103", f"a field starts as a number or a word like `true`, not '{text}'")
        feature = features[0]
        if feature.result != type.name:
            return None, set(), ("E0103", f"expected {type.name}, found {feature.result}")
        tree = self.language.target.grammar.template(feature.annotation("emit").arguments[0], {}, False)
        include = feature.annotation("include")
        return tree, set(include.arguments) if include else set(), None

    # A class's own C and checks

    def check(self, module: str, declaration: Declaration) -> dict:
        """A class's C functions and the errors in its declaration, each at the index of the member
        it's in, or -1 for the class, so moving the class leaves this alone."""
        type = object_type(f"{module}.{declaration.name}", declaration)
        diagnostics, seen = [], {}
        for place, member in enumerate(declaration.members):
            label = member.kind if member.kind in ("constructor", "destructor") else member.name
            if label in seen:
                message = (f"a class has one {label}" if label in ("constructor", "destructor")
                           else f"'{label}' is already declared in this class")
                diagnostics.append([place, "E0111", message])
                continue
            seen[label] = member
            if member.kind == "function" and member.type_parameters:
                diagnostics.append([place, "E0103", "a method can't have type parameters yet"])
            if member.kind != "field":
                continue
            field = self.type_of(member.result)
            if field is None:
                diagnostics.append([place, "E0102", f"unknown type '{member.result}'"])
            elif field.name == "void":
                diagnostics.append([place, "E0103", "a field can't be void"])
            elif member.value is not None and field.is_object:
                diagnostics.append([place, "E0103", f"'{member.name}' holds an object, which has no value to "
                                                     f"write here; the constructor sets it"])
            elif member.value is not None:
                error = self.literal(member.value, field)[2]
                if error:
                    diagnostics.append([place, *error])
        unset = [member.name for member, field in self.fields(declaration) if field.is_object]
        if unset and "constructor" not in seen:
            diagnostics.append([-1, "E0116", f"'{declaration.name}' holds objects in "
                                                 f"{', '.join(repr(name) for name in unset)}, so it needs a "
                                                 f"constructor that sets them"])
        constructor = seen.get("constructor")
        parameters = []
        for parameter in constructor.parameters if constructor else []:
            parameter_type = self.type_of(parameter.type)
            if parameter_type is None or parameter_type.name == "void":
                return {"diagnostics": diagnostics, "functions": []}  # its own check reports it
            parameters.append((parameter_type, self.c_name(parameter.name)))
        if diagnostics:
            return {"diagnostics": diagnostics, "functions": []}
        return {"diagnostics": [], "functions": self.functions(module, type, constructor is not None, parameters,
                                                               "destructor" in seen)}

    def functions(self, module: str, type: Type, constructed: bool, parameters: list[tuple[Type, str]],
                  destroyed: bool) -> list[dict]:
        definition, typedefs, includes = self.structure(type)
        includes.add(self.objects.include)
        needs: set[str] = set()
        count = self.objects.count
        none = ("name", self.objects.none)
        self_, object_ = ("name", "self"), ("name", "object")

        def counted(target: tuple, step: str) -> tuple:
            field = ("arrow", target, count)
            return ("expression", ("binary", "=", field, ("binary", step, field, ("name", "1"))))

        def release_of(field: Type, value: tuple) -> tuple:
            if field.module != module:
                needs.add(self.prototype(field, "release") + ";")
                typedefs.add(typedef(field))
            return ("expression", ("call", function(field, "release"), [value]))

        # new
        body = [("declare", type.c, "self", fill(self.objects.allocate, {"type": type.structure})),
                ("if", ("binary", "==", self_, none), ("block", [("expression", self.objects.failed)]), None),
                ("expression", ("binary", "=", ("arrow", self_, count), ("name", "1")))]
        for member, field in self.fields(type.declaration):
            if member.value is not None:
                tree, headers, _ = self.literal(member.value, field)
                includes.update(headers)
                body.append(("expression", ("binary", "=", ("arrow", self_, self.c_name(member.name)), tree)))
        c_parameters = [(parameter.c, name) for parameter, name in parameters]
        for parameter, _ in parameters:
            if parameter.is_object:
                typedefs.add(typedef(parameter))
            elif parameter.include:
                includes.add(parameter.include)
        if constructed:
            body.append(("expression", ("call", function(type, "init"),
                                        [self_, *(("name", name) for _, name in c_parameters)])))
        body.append(("return", self_))
        made = [(self.prototype(type, "new", c_parameters), body)]

        # retain
        made.append((self.prototype(type, "retain"), [counted(object_, "+"), ("return", object_)]))

        # release
        releases = [release_of(field, ("arrow", object_, self.c_name(member.name)))
                    for member, field in reversed(self.fields(type.declaration)) if field.is_object]
        releases.append(("expression", fill(self.objects.free, {"object": object_})))
        last = ("binary", "==", ("arrow", object_, count), ("name", "0"))
        if destroyed:
            # The destructor runs with the object counted once, so a reference it makes and drops
            # again frees nothing twice, and one it keeps keeps the object.
            releases = [("expression", ("binary", "=", ("arrow", object_, count), ("name", "1"))),
                        ("expression", ("call", function(type, "destroy"), [object_])),
                        counted(object_, "-"), ("if", last, ("block", releases), None)]
        made.append((self.prototype(type, "release"),
                     [("if", ("binary", "==", object_, none), ("block", [("return", None)]), None),
                      counted(object_, "-"), ("if", last, ("block", releases), None)]))

        # store
        place = ("name", "place")
        made.append((self.prototype(type, "store"),
                     [("declare", type.c, "old", ("unary", "*", place)),
                      ("expression", ("binary", "=", ("unary", "*", place), object_)),
                      ("expression", ("call", function(type, "release"), [("name", "old")])),
                      ("return", object_)]))

        shared = {"needs": sorted(needs), "includes": sorted(includes), "typedefs": sorted(typedefs),
                  "structures": [definition], "diagnostics": []}
        return [{"prototype": prototype, "definition": f"{prototype} {self.printer.statement(('block', body))}",
                 **shared} for prototype, body in made]
