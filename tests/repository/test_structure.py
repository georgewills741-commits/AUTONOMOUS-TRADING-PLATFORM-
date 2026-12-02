"""Repository structure tests, read from the source with `ast` (the Stage 1 plan, section 8).

- Amounts are built only in `atp.numeric` (ARCH-010, TEC-003; the numerical policy, N1 to N3,
  N7): outside it, no `Decimal(...)` call, no `Decimal` handed on as a converter or bound to
  another name, no star import from `decimal`, no call of a value's own type, and no use of the
  decimal context (reached through `decimal`), and `Decimal` reached through any module counts
  (`fractions.Decimal` is the same class). `Decimal`, or `Annotated[Decimal, ...]`, which stands
  for it, is a type use only in an annotation, a `type` statement, a type check, `cast` or
  `NewType`, or a type variable's bound (`Kind = Annotated[Decimal, ...]` could be called;
  `type Kind = ...` cannot); inside another type (`dict[str, Decimal]`, `Decimal | None`) it
  is a type use anywhere. Anywhere in
  `src/`: no `Decimal.from_float` or `create_decimal_from_float`; no TOML read without
  `parse_float`, no JSON read without `parse_float` and `parse_constant`, and no
  `ast.literal_eval`; no amount built from a value's text (`str()`, `repr()`, `format()`, an
  f-string, `.format()`, `json.dumps()`, or `%` formatting inside `amount()`).
- No silent rounding or conversion to float (N4): no `round()`, `to_integral`,
  `to_integral_value`, rounding dunders, `__float__`, or `__int__`; no `math`, `cmath`, or
  `statistics`; no `float` or `complex` called or handed on as a converter; no integer
  division, remainder, or `divmod` (also a decimal context's `divide_int`) outside the modules
  in `INTEGER_DIVISION_ALLOWED` (`atp.numeric._rounding`, `atp.measurement._statistics`,
  which finds a percentile's rank, and `atp.marketdata._archive`, which divides times only by
  the length of a day, `DAY_NS`). Only the modules in
  `FLOAT_ALLOWED` are exempt: `atp.quant._indicators`, whose indicators TEC-003 allows in
  floats (the Stage 2 plan's D5).
- No float reaches an amount (D5): a module in `FLOAT_ALLOWED` imports only what
  `FLOAT_MODULE_IMPORTS` and `FLOAT_NAME_IMPORTS` list, by name, in every form an import takes,
  so it reaches neither `atp.numeric`, which alone builds and rounds amounts, nor a module
  through which it could, nor a contract that holds an amount. Of the platform's names it
  imports, it calls only those in `FLOAT_CALLABLE`, reads only the members of `FLOAT_ENUMS`, and
  names the others only as types. It names no dunder and no builtin of `FLOAT_DYNAMIC`, which
  reach an object by a name computed at run time, and reads no contract method that builds or
  copies a contract (`from_json`, `from_python`, Pydantic's `model_*`). The other rules apply
  to it as to any module, but for N4's: it builds no `Decimal`. What no scanner sees, a value
  computed in floats combined with an amount it reads (through `int()`, say), is caught in
  review: such a module turns each amount it reads into a float at once.
- Outside `atp.contracts`, Pydantic is used only through the names in `PYDANTIC_ALLOWED`: no
  model that is not a contract, no Pydantic dataclass, `create_model`, `validate_call`,
  `TypeAdapter`, or `pydantic_core` (N2; the contract conventions).
- Imports between the platform's modules point one way: `atp.numeric` imports no other platform
  module; `atp.contracts` imports only `atp.numeric`. A new module needs its entry here. No
  module imports another package's private modules or names (`atp.<package>._<name>`, or
  `from atp.<package> import _<name>`). A name imported from the package root is the package
  it names (`from atp import contracts`), and so is an attribute path on the root
  (`atp.contracts.Outcome` after `import atp`).
- An outcome's private members are read only inside `atp.contracts` (ARCH-042).
- Validated market data is created only in `atp.marketdata._validation` (MKD-008, MKD-011;
  the Stage 2 plan's U5): elsewhere, no call of `Validated` under any name it is imported as,
  no `__new__` given it, no class built on it, and no use of the validator's private creator
  token, `_CREATOR`.
- Outside `atp.contracts`, input is validated only with a contract's `from_python` or
  `from_json`, which raise errors with redacted details; Pydantic's methods that validate
  without that redaction, or skip validation, are not called there (TEC-004, SEC-005).
- CCXT (TEC-005) is imported only in `atp.exchange`, SYS-01's package (EXA-004, EXA-011), also
  through `importlib`, and is never given a credential there: none of CCXT's credential names
  (`CCXT_CREDENTIALS`) is a keyword argument, a key of a dict literal, an assigned attribute or
  item, also one assigned by unpacking or as a `for`, `with`, or comprehension target, or
  `setattr`'s name (EXA-007, as DEC-073's decision 3 applies it; the Stage 2 plan's U4 and D1).
- Nothing in `src/` turns TLS verification off (the Stage 2 plan's U4): no switch of
  `TLS_SWITCHES` is given a value that turns it off (a false constant other than `None`, or
  `"NONE"`) as a keyword argument, a key of a dict literal, an assigned name, attribute, or
  item, also by unpacking or `:=`, a parameter's default, or through `setattr`; no name of
  `TLS_OFF_NAMES` is used, as a name, an attribute, an imported name, or a string; and no
  `SSLContext` is made with no protocol, or one other than `PROTOCOL_TLS_CLIENT`.

Each scanner is also run on planted samples in a temporary copy, so a scanner that stopped
finding anything would fail.
"""

from __future__ import annotations

import ast
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SOURCE_ROOT = REPOSITORY_ROOT / "src"
TESTS_ROOT = REPOSITORY_ROOT / "tests"

# Which platform modules each module may import (besides itself).
ALLOWED_IMPORTS: dict[str, frozenset[str]] = {
    "numeric": frozenset(),
    "contracts": frozenset({"numeric"}),
    "config": frozenset({"contracts", "numeric"}),
    "cli": frozenset({"config"}),
    "storage": frozenset({"config", "contracts", "numeric"}),
    "marketdata": frozenset({"contracts", "storage"}),
    "measurement": frozenset(),
    "health": frozenset({"contracts", "marketdata"}),
    "exchange": frozenset({"contracts", "marketdata"}),
    "quant": frozenset({"config", "contracts", "marketdata", "numeric"}),
}
# The one module that creates validated market data (MKD-008, MKD-011).
VALIDATED_CREATOR = "atp.marketdata._validation"
# The package that alone may import CCXT (TEC-005; EXA-004, EXA-011).
CCXT_OWNER = "atp.exchange"
# The database drivers and stores, and the packages that alone may import them (TEC-006; the
# Stage 2 plan's D4 and D6; master execution constitution §27): PostgreSQL's driver in the
# storage module and the systems that keep tables, which is SYS-02 now; DuckDB, for the archive,
# in SYS-02 only; and none of the other drivers, pools, toolkits, or file stores that a module
# could open a second database with.
DRIVER_OWNERS: dict[str, frozenset[str]] = {
    "psycopg": frozenset({"atp.storage", "atp.marketdata"}),
    "psycopg_binary": frozenset(),
    "psycopg_c": frozenset(),
    "psycopg_pool": frozenset(),
    "psycopg2": frozenset(),
    "asyncpg": frozenset(),
    "sqlalchemy": frozenset(),
    "sqlite3": frozenset(),
    "dbm": frozenset(),
    "shelve": frozenset(),
    "duckdb": frozenset({"atp.marketdata"}),
}
# The names CCXT reads a venue credential from (its `requiredCredentials`).
CCXT_CREDENTIALS = frozenset(
    {
        "apiKey",
        "secret",
        "password",
        "uid",
        "accountId",
        "login",
        "twofa",
        "privateKey",
        "walletAddress",
        "token",
    }
)
# Arguments, options, and attributes that turn TLS verification off when given a false value
# other than None, or "NONE" (requests' and CCXT's `verify`, CCXT's `validateServerSsl` and, in
# its asynchronous classes, `ssl_context`, aiohttp's `ssl` and `verify_ssl`, the ssl module's
# `check_hostname`, `verify_mode`, and `cert_reqs`, and urllib3's `assert_hostname`).
TLS_SWITCHES = frozenset(
    {
        "verify",
        "validateServerSsl",
        "ssl_context",
        "ssl",
        "verify_ssl",
        "check_hostname",
        "verify_mode",
        "cert_reqs",
        "assert_hostname",
    }
)
# Names that turn TLS verification off: `_create_stdlib_context` is the ssl module's other name
# for `_create_unverified_context`, and `CLIENT_AUTH`, the purpose of a server's context, gives
# a context that verifies no certificate when a client uses it (`src/` serves nothing over TLS).
TLS_OFF_NAMES = frozenset(
    {
        "CERT_NONE",
        "_create_unverified_context",
        "_create_stdlib_context",
        "PYTHONHTTPSVERIFY",
        "CLIENT_AUTH",
    }
)

FLOAT_CONVERSIONS = frozenset({"from_float", "create_decimal_from_float"})
# The decimal module's context functions and objects, found when reached through `decimal`
# (a `contextvars.Context`, or a class of the platform's own called `Context`, is not one).
MODULE_CONTEXT_NAMES = frozenset(
    {
        "localcontext",
        "setcontext",
        "getcontext",
        "DefaultContext",
        "BasicContext",
        "ExtendedContext",
        "Context",
    }
)
# Attributes of a decimal context, distinctive enough to find on any object.
CONTEXT_ATTRIBUTES = frozenset({"create_decimal", "traps"})
SILENT_ROUNDING = frozenset(
    {
        "to_integral",
        "to_integral_value",
        "__round__",
        "__floor__",
        "__ceil__",
        "__trunc__",
        "__float__",
        "__int__",
        "__floordiv__",
        "__rfloordiv__",
        "__mod__",
        "__rmod__",
        "__divmod__",
        "__rdivmod__",
        "remainder_near",
    }
)
# The operator module's names for integer division and remainder, also its dunder ones.
OPERATOR_DIVISION = frozenset(
    {
        "floordiv",
        "ifloordiv",
        "mod",
        "imod",
        "__floordiv__",
        "__ifloordiv__",
        "__mod__",
        "__imod__",
    }
)
# A decimal context's integer division, on any object (outside atp.numeric the context
# itself is a finding), and `divmod` reached as an attribute (`builtins.divmod`).
DIVISION_METHODS = frozenset({"divide_int", "divmod"})
# Modules that compute in floats or round without signalling (math.floor, math.isclose,
# statistics.fmean, ...): not imported at all.
FLOAT_MODULES = frozenset({"math", "cmath", "statistics"})
# Integer division and remainder truncate toward zero on a Decimal without signalling; the one
# module that implements rounding uses `divmod` exactly (N4). A module that divides only
# integers (timestamps, counts) gets its entry here by a reviewed change (numerical policy, N4).
INTEGER_DIVISION_ALLOWED = frozenset(
    {"atp.numeric._rounding", "atp.measurement._statistics", "atp.marketdata._archive"}
)
FLOAT_CONVERTERS = frozenset({"float", "complex"})
# Modules allowed to use floats and float rounding (TEC-003: indicators, signals, research).
# A module that needs it gets its entry here deliberately, by a reviewed change, and builds no
# amount (`float_isolation_findings`): the Quantitative Engine's indicators (the Stage 2 plan's
# U7 and D5).
FLOAT_ALLOWED: frozenset[str] = frozenset({"atp.quant._indicators"})
# What a module in `FLOAT_ALLOWED` may import, and nothing else (D5): whole modules, and names
# from modules. A name is added here by a reviewed change.
FLOAT_MODULE_IMPORTS = frozenset({"math"})
FLOAT_NAME_IMPORTS: dict[str, frozenset[str]] = {
    "__future__": frozenset({"annotations"}),
    "collections.abc": frozenset({"Iterable", "Sequence"}),
    "decimal": frozenset({"Decimal"}),
    "itertools": frozenset({"pairwise"}),
    "typing": frozenset({"Final"}),
    "atp.marketdata": frozenset(
        {"OhlcvBar", "Validated", "ValidationLimits", "bar_end_ns"}
    ),
    "atp.quant._common": frozenset(
        {
            "CalculationRefused",
            "RefusalCause",
            "calculation_id",
            "require_current",
            "require_validated",
        }
    ),
    "atp.quant._contracts": frozenset(
        {"Correlation", "IndicatorKind", "IndicatorValue"}
    ),
}
# Of the platform's names such a module imports: those it may call, the shared refusal and
# checks and the results it builds, which hold no amount; the enumerations whose members it may
# read. It names the others only as types.
FLOAT_CALLABLE = frozenset(
    {
        "CalculationRefused",
        "Correlation",
        "IndicatorValue",
        "bar_end_ns",
        "calculation_id",
        "require_current",
        "require_validated",
    }
)
FLOAT_ENUMS = frozenset({"IndicatorKind", "RefusalCause"})
# Builtins that reach a module or an object by a name computed at run time, as dunders do.
FLOAT_DYNAMIC = frozenset(
    {"compile", "eval", "exec", "getattr", "globals", "locals", "vars"}
)
# A contract's methods that build a contract; Pydantic's, which also copy one, are `model_*`.
CONTRACT_BUILDERS = frozenset({"from_json", "from_python"})
TEXT_OF_A_VALUE = frozenset({"str", "repr", "format", "ascii"})
AMOUNT_BUILDERS = frozenset({"amount", "amount_from_toml"})
PYDANTIC_MODELS = frozenset({"BaseModel", "RootModel"})
PYDANTIC_PACKAGES = frozenset({"pydantic", "pydantic_core"})
PYDANTIC_VALIDATORS = frozenset({"validate_call", "TypeAdapter", "create_model"})
# What a module outside atp.contracts may import from Pydantic, to declare a contract's fields
# (`ValidationInfo` types a cross-field check's argument; `ValidationError` is what building a
# contract in code raises).
PYDANTIC_ALLOWED = frozenset(
    {"Field", "AfterValidator", "field_validator", "ValidationInfo", "ValidationError"}
)
# Methods that write a value as text, on any object (`json.dumps(x)`, `x.__str__()`,
# `locale.str(x)`, which also rounds a float to 12 digits).
TEXT_METHODS = frozenset(
    {
        "format",
        "dumps",
        "__str__",
        "__repr__",
        "__format__",
        "str",
        "format_string",
        "currency",
    }
)
# Built-in functions that round or convert, refused when imported from `builtins` by name.
ROUNDING_BUILTINS = frozenset({"round", "divmod", "float", "complex"})
RAW_VALIDATION = frozenset(
    {
        "__pydantic_validator__",
        "validate_assignment",
        "model_validate",
        "model_validate_json",
        "model_validate_strings",
        "model_construct",
        "model_copy",
        "validate_python",
        "validate_json",
        "validate_strings",
        "construct",
        "parse_obj",
        "parse_raw",
        "parse_file",
        "from_orm",
    }
)


def _python_files(root: Path) -> Iterator[Path]:
    yield from sorted(path for path in root.rglob("*.py") if path.is_file())


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _module_of(path: Path, source_root: Path) -> str:
    parts = path.relative_to(source_root).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _parents(tree: ast.Module) -> dict[ast.AST, ast.AST]:
    return {
        child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
    }


def _typing_names(tree: ast.Module, name: str) -> set[str]:
    """Local names for a typing construct: its own name, and any name it is imported as, from
    any module (`from typing import Annotated as A`)."""
    return {name} | {
        alias.asname
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.name == name and alias.asname
    }


def _subscript_of(subscript: ast.Subscript, names: set[str]) -> bool:
    """Whether a subscript's value is one of the names, or an attribute of that name."""
    value = subscript.value
    return (isinstance(value, ast.Name) and value.id in names) or (
        isinstance(value, ast.Attribute) and value.attr in names
    )


def _import_functions(tree: ast.Module) -> set[str]:
    """Names that import, run, or find a module named by a string: `import_module`,
    `resolve_name` (`pkgutil`'s), `locate` (`pydoc`'s), `run_module` (`runpy`'s), and
    `find_spec` (`importlib.util`'s), under any name each is imported as, and `__import__`."""
    return (
        {
            "import_module",
            "__import__",
            "resolve_name",
            "locate",
            "run_module",
            "find_spec",
        }
        | _imported_names(tree, "importlib", "import_module")
        | _imported_names(tree, "pkgutil", "resolve_name")
        | _imported_names(tree, "pydoc", "locate")
        | _imported_names(tree, "runpy", "run_module")
        | _imported_names(tree, "importlib.util", "find_spec")
    )


# The keyword each import function names its module by: `name` (`import_module`,
# `__import__`, `resolve_name`, `find_spec`), `mod_name` (`run_module`), `path` (`locate`).
MODULE_KEYWORDS = frozenset({"name", "mod_name", "path"})


def _named_module(node: ast.Call) -> str | None:
    """The module a call of an import function names by a constant, given first or by its
    keyword in `MODULE_KEYWORDS` (for `resolve_name`, the part before a colon); None for any
    other name."""
    given = (
        node.args[0]
        if node.args
        else next(
            (
                keyword.value
                for keyword in node.keywords
                if keyword.arg in MODULE_KEYWORDS
            ),
            None,
        )
    )
    if isinstance(given, ast.Constant) and isinstance(given.value, str):
        return given.value.split(":")[0]
    return None


def _module_named_in_text(node: ast.AST, import_functions: set[str]) -> str | None:
    """The module a node names by a constant: one given to an import function
    (`_named_module`), or one looked up in `sys.modules` (`sys.modules['x']` or
    `sys.modules.get('x')`, the attribute `modules` reached by any name); else None."""
    if isinstance(node, ast.Call) and _called_name(node) in import_functions:
        return _named_module(node)
    looked_up: ast.expr | None = None
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "modules"
    ):
        looked_up = node.slice
    elif (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "modules"
        and node.args
    ):
        looked_up = node.args[0]
    if isinstance(looked_up, ast.Constant) and isinstance(looked_up.value, str):
        return looked_up.value
    return None


def _type_use_only(
    node: ast.AST,
    parents: dict[ast.AST, ast.AST],
    annotated: set[str],
    unions: set[str],
) -> bool:
    """Whether a reference to a type is only a type hint or a type check, not a use as a value.

    The reference stands for the type itself, and so does an `Annotated[...]` around it
    (calling or subclassing `Annotated[Decimal, ...]` calls or subclasses `Decimal`), or a
    `Union[...]` with one member (which is that member). Where it
    stands for the type, it is a type use only as: either side of an `is` or `is not`
    comparison; a `case Decimal()` pattern; an annotation; the value of a `type` statement; the
    class argument of `isinstance` or `issubclass`, also in a tuple; the type argument of
    `cast` or `NewType`; or a type variable's bound or constraint. Anywhere else it is a value:
    called, subclassed, handed on, or assigned to a name that could then be called
    (`Kind = Annotated[Decimal, ...]`; a `type` statement makes an alias that cannot be). A
    type argument of another subscript (`dict[str, Decimal]`, `tuple[Decimal, ...]`) and a
    member of a `|` union (`Decimal | None`) make a different type, which builds no `Decimal`,
    so they are type uses wherever they are; `Annotated`'s metadata is a value. A call is
    never a type use (`Annotated[Decimal, Field(gt=Decimal("0"))]` builds an amount): the climb
    stops at it.
    """
    path: list[ast.AST] = [node]
    child = node
    while (parent := parents.get(child)) is not None:
        if (
            (isinstance(parent, ast.arg) and parent.annotation is child)
            or (
                isinstance(parent, ast.FunctionDef | ast.AsyncFunctionDef)
                and parent.returns is child
            )
            or (isinstance(parent, ast.AnnAssign) and parent.annotation is child)
            or (isinstance(parent, ast.TypeAlias) and parent.value is child)
            or (isinstance(parent, ast.TypeVar) and parent.bound is child)
            or (isinstance(parent, ast.MatchClass) and parent.cls is child)
            or (
                isinstance(parent, ast.Compare)
                and all(isinstance(op, ast.Is | ast.IsNot) for op in parent.ops)
            )
            or (isinstance(parent, ast.BinOp) and isinstance(parent.op, ast.BitOr))
        ):
            return True
        if isinstance(parent, ast.Call):
            name = _called_name(parent)
            return (
                (name == "cast" and parent.args[:1] == [child])
                or (name == "NewType" and parent.args[1:2] == [child])
                or (
                    name in {"isinstance", "issubclass", "TypeVar"}
                    and child in parent.args[1:]
                )
            )
        if isinstance(parent, ast.keyword):
            call = parents.get(parent)
            return (
                parent.arg == "bound"
                and isinstance(call, ast.Call)
                and _called_name(call) == "TypeVar"
            )
        if isinstance(parent, ast.Subscript) and parent.slice is child:
            arguments = child.elts if isinstance(child, ast.Tuple) else [child]
            if _subscript_of(parent, annotated):
                stands_for = arguments[:1]  # `Annotated[T, ...]` is T
            elif _subscript_of(parent, unions) and not isinstance(child, ast.Tuple):
                stands_for = arguments  # a one-member `Union[T]` is T
            else:
                return True  # a type argument of another type
            if not any(argument in path for argument in stands_for):
                return False  # `Annotated`'s metadata
            # It stands for the type it names: see where it is used.
        elif not isinstance(parent, ast.Tuple | ast.List):
            return False
        path.append(parent)
        child = parent
    return False


def _used_as_converter(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    """Whether a name is called, or handed on where it could be called: as an argument (not a
    type check's), a keyword, a default, a returned or assigned value, or a dictionary value."""
    parent = parents.get(node)
    if isinstance(parent, ast.Call):
        if parent.func is node:
            return True
        checks_type = isinstance(parent.func, ast.Name) and parent.func.id in {
            "isinstance",
            "issubclass",
        }
        return not checks_type and node in parent.args
    return (
        isinstance(parent, ast.keyword | ast.Return | ast.Lambda)
        or (
            isinstance(parent, ast.arguments)
            and node in parent.defaults + parent.kw_defaults
        )
        or (
            isinstance(parent, ast.Assign | ast.AnnAssign | ast.NamedExpr)
            and parent.value is node
        )
        or (isinstance(parent, ast.Dict) and node in parent.values)
    )


def _imported_names(tree: ast.Module, module: str, wanted: str) -> set[str]:
    """Local names bound to `module.wanted` (`from module import wanted [as x]`)."""
    return {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == module
        for alias in node.names
        if alias.name == wanted
    }


def _module_names(tree: ast.Module, module: str) -> set[str]:
    """Local names bound to the module itself (`import module [as x]`)."""
    return {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
        if alias.name == module
    }


def _reads_floats_as_amounts(node: ast.Call, wanted: tuple[str, ...]) -> bool:
    """Whether a TOML or JSON read names each reader in `wanted` as something other than None,
    the default that makes floats: `parse_float`, and for JSON `parse_constant` too, which
    reads `NaN`, `Infinity`, and `-Infinity` (`parse_float` never sees them)."""
    return all(
        any(
            keyword.arg == reader
            and not (
                isinstance(keyword.value, ast.Constant) and keyword.value.value is None
            )
            for keyword in node.keywords
        )
        for reader in wanted
    )


def _called_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _is_text_of_a_value(node: ast.AST) -> bool:
    """Whether an expression turns a value into text: `str(x)`, `repr(x)`, `format(x)`, an
    f-string with a replacement field, `'...'.format(x)`, `json.dumps(x)`, `x.__str__()`, or
    `'...' % x`."""
    return (
        (
            isinstance(node, ast.Call)
            and (
                (isinstance(node.func, ast.Name) and node.func.id in TEXT_OF_A_VALUE)
                or (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr in TEXT_METHODS
                )
            )
        )
        or (
            isinstance(node, ast.JoinedStr)
            and any(isinstance(part, ast.FormattedValue) for part in node.values)
        )
        or (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod))
    )


def decimal_findings(source_root: Path) -> list[str]:
    """Amounts built, or the decimal context touched, outside `atp.numeric`; float conversions.

    Outside `atp.numeric`, any reference to `Decimal` that is not only a type hint or a type
    check is a finding: a call, but also `Decimal` handed on as a converter, stored, returned,
    or bound to another name, whichever module it is reached through (`from fractions import
    Decimal` gives the same class). So are a star import from `decimal`, calling a value's own
    type (`type(x)(…)`, `x.__class__(…)`), and any use of the decimal context. Anywhere in
    `src/`, a conversion from a float, reading TOML without `parse_float` or JSON without
    `parse_float` and `parse_constant`, `ast.literal_eval` (it reads `0.1` as a float), and
    building an amount from a value's text (a float's text holds its binary error) are
    findings.
    """
    findings: list[str] = []
    for path in _python_files(source_root):
        module = _module_of(path, source_root)
        inside_numeric = module == "atp.numeric" or module.startswith("atp.numeric.")
        tree = _parse(path)
        parents = _parents(tree)
        decimal_names = {
            alias.asname or alias.name
            for imported in ast.walk(tree)
            if isinstance(imported, ast.ImportFrom)
            for alias in imported.names
            if alias.name == "Decimal"
        }
        decimal_modules = _module_names(tree, "decimal")
        annotated = _typing_names(tree, "Annotated")
        unions = _typing_names(tree, "Union")
        toml_loaders = _imported_names(tree, "tomllib", "load") | _imported_names(
            tree, "tomllib", "loads"
        )
        toml_modules = _module_names(tree, "tomllib")
        json_loaders = _imported_names(tree, "json", "load") | _imported_names(
            tree, "json", "loads"
        )
        json_modules = _module_names(tree, "json")
        json_decoders = {"JSONDecoder"} | {
            alias.asname
            for imported in ast.walk(tree)
            if isinstance(imported, ast.ImportFrom)
            for alias in imported.names
            if alias.name == "JSONDecoder" and alias.asname
        }
        amount_builders = AMOUNT_BUILDERS | {
            alias.asname
            for imported in ast.walk(tree)
            if isinstance(imported, ast.ImportFrom)
            for alias in imported.names
            if alias.name in AMOUNT_BUILDERS and alias.asname
        }
        for node in ast.walk(tree):
            where = f"{path.relative_to(source_root)}:{getattr(node, 'lineno', 0)}"
            if isinstance(node, ast.Attribute) and node.attr in FLOAT_CONVERSIONS:
                findings.append(f"{where}: float conversion {node.attr}")
            if (
                isinstance(node, ast.Call)
                and (
                    (isinstance(node.func, ast.Name) and node.func.id in toml_loaders)
                    or (
                        isinstance(node.func, ast.Attribute)
                        and node.func.attr in {"load", "loads"}
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id in toml_modules
                    )
                )
                and not _reads_floats_as_amounts(node, ("parse_float",))
            ):
                findings.append(f"{where}: TOML read without parse_float")
            if (
                isinstance(node, ast.Call)
                and (
                    (isinstance(node.func, ast.Name) and node.func.id in json_loaders)
                    or (
                        isinstance(node.func, ast.Attribute)
                        and node.func.attr in {"load", "loads"}
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id in json_modules
                    )
                    # However it is reached: json.JSONDecoder, json.decoder.JSONDecoder,
                    # or a name it is imported as.
                    or _called_name(node) in json_decoders
                )
                and not _reads_floats_as_amounts(
                    node, ("parse_float", "parse_constant")
                )
            ):
                findings.append(
                    f"{where}: JSON read without parse_float and parse_constant"
                )
            if (
                isinstance(node, ast.Call)
                and _called_name(node) in amount_builders
                and any(
                    _is_text_of_a_value(part)
                    for argument in [
                        *node.args,
                        *(keyword.value for keyword in node.keywords),
                    ]
                    for part in ast.walk(argument)
                )
            ):
                findings.append(f"{where}: an amount built from a value's text")
            if isinstance(node, ast.Call) and _called_name(node) == "literal_eval":
                findings.append(f"{where}: literal_eval reads numbers as floats")
            if inside_numeric:
                continue
            if (
                (isinstance(node, ast.Name) and node.id in decimal_names)
                or (isinstance(node, ast.Attribute) and node.attr == "Decimal")
            ) and not _type_use_only(node, parents, annotated, unions):
                findings.append(f"{where}: Decimal used as a value outside atp.numeric")
            if (
                isinstance(node, ast.ImportFrom)
                and node.module == "decimal"
                and any(alias.name == "*" for alias in node.names)
            ):
                findings.append(f"{where}: star import from decimal")
            if isinstance(node, ast.Call) and (
                (
                    isinstance(node.func, ast.Call)
                    and isinstance(node.func.func, ast.Name)
                    and node.func.func.id == "type"
                )
                or (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr == "__class__"
                )
            ):
                findings.append(f"{where}: a value's own type called")
            if (
                isinstance(node, ast.Attribute)
                and node.attr in MODULE_CONTEXT_NAMES
                and isinstance(node.value, ast.Name)
                and node.value.id in decimal_modules
            ) or (isinstance(node, ast.Attribute) and node.attr in CONTEXT_ATTRIBUTES):
                findings.append(f"{where}: decimal context used outside atp.numeric")
            if (
                isinstance(node, ast.ImportFrom)
                and node.module == "decimal"
                and any(
                    alias.name in MODULE_CONTEXT_NAMES | CONTEXT_ATTRIBUTES
                    for alias in node.names
                )
            ):
                findings.append(
                    f"{where}: decimal context imported outside atp.numeric"
                )
    return findings


def pydantic_findings(source_root: Path) -> list[str]:
    """Pydantic constructs outside `atp.contracts` that validate without its rules.

    A `BaseModel` or `RootModel` that is not a contract, a Pydantic dataclass, `create_model`,
    `validate_call`, or a `TypeAdapter` would build values, `Decimal` from a float included,
    without the contract kernel's strictness and redaction. Outside `atp.contracts`, Pydantic
    is therefore imported only by name, and only the names in `PYDANTIC_ALLOWED`: no
    `import pydantic`, no import from its submodules, and nothing from `pydantic_core`. One of
    them named by a constant to an import function, or looked up in `sys.modules`, is a finding
    too (`_module_named_in_text`); a module named only at run time is caught in review.
    """
    findings: list[str] = []
    for path in _python_files(source_root):
        module = _module_of(path, source_root)
        if module == "atp.contracts" or module.startswith("atp.contracts."):
            continue
        tree = _parse(path)
        import_functions = _import_functions(tree)
        for node in ast.walk(tree):
            where = f"{path.relative_to(source_root)}:{getattr(node, 'lineno', 0)}"
            named = _module_named_in_text(node, import_functions)
            if named is not None and named.split(".")[0] in PYDANTIC_PACKAGES:
                findings.append(f"{where}: {named} imported by name")
            if isinstance(node, ast.ClassDef):
                for listed in node.bases:
                    base = listed.value if isinstance(listed, ast.Subscript) else listed
                    base_name = (
                        base.id
                        if isinstance(base, ast.Name)
                        else base.attr
                        if isinstance(base, ast.Attribute)
                        else None
                    )
                    if base_name in PYDANTIC_MODELS:
                        findings.append(
                            f"{where}: a Pydantic model that is not a contract"
                        )
            name = (
                node.attr
                if isinstance(node, ast.Attribute)
                else node.id
                if isinstance(node, ast.Name)
                else node.name
                if isinstance(node, ast.alias)
                else None
            )
            if name in PYDANTIC_VALIDATORS:
                findings.append(f"{where}: Pydantic {name} outside atp.contracts")
            if isinstance(node, ast.Import):
                findings.extend(
                    f"{where}: {alias.name} imported as a module outside atp.contracts"
                    for alias in node.names
                    if alias.name.split(".")[0] in {"pydantic", "pydantic_core"}
                )
            if isinstance(node, ast.ImportFrom) and node.module is not None:
                root = node.module.split(".")[0]
                if root == "pydantic_core" or (
                    root == "pydantic" and node.module != "pydantic"
                ):
                    findings.append(
                        f"{where}: import from {node.module} outside atp.contracts"
                    )
                elif node.module == "pydantic":
                    findings.extend(
                        f"{where}: Pydantic {alias.name} is not in PYDANTIC_ALLOWED"
                        for alias in node.names
                        if alias.name not in PYDANTIC_ALLOWED
                        and alias.name not in PYDANTIC_VALIDATORS
                    )
    return findings


# The module admitted to INTEGER_DIVISION_ALLOWED to turn times into days, the one divisor it
# may use, and that divisor's one value: a day's length in nanoseconds.
DAY_DIVISION_MODULE = "atp.marketdata._archive"
DAY_DIVISOR = "DAY_NS"
DAY_LENGTH_NS = 86_400_000_000_000
# Builtins that bind or reach a name computed at run time: in `DAY_DIVISION_MODULE` they, and
# every dunder, could rebind `DAY_NS` or reach `divmod` where the scanner does not look.
DAY_DYNAMIC = FLOAT_DYNAMIC | frozenset({"setattr", "delattr"})
# The dunders it may name, as an attribute only: a class's name, which it reports for an error.
DAY_DUNDER_ATTRIBUTES = frozenset({"__name__"})
# Modules that reach a function or a module by its name in text, which the archive imports none
# of: `operator`'s getters and callers, the resolvers, and `sys.modules`.
DAY_RESOLVER_MODULES = frozenset(
    {"operator", "pkgutil", "pydoc", "importlib", "runpy", "sys", "builtins"}
)


def _names_a_division(text: str) -> bool:
    """Whether a string names, as one of its parts between dots and colons, a dunder or a
    division function (`'operator:floordiv'`, `'__floordiv__'`)."""
    return any(
        part in OPERATOR_DIVISION | DIVISION_METHODS
        or (part.startswith("__") and part.endswith("__"))
        for part in text.replace(":", ".").split(".")
    )


def _day_divisor_bindings(tree: ast.Module) -> list[ast.AST]:
    """Every binding of `DAY_DIVISOR` that a module makes by its name: an assignment or
    deletion, a parameter, an import's name, an exception's or a pattern's name (a mapping
    pattern's rest included), a type parameter's, or a definition's. A binding by a name
    computed at run time is refused by `day_division_findings` in other ways, or in review."""
    return [
        node
        for node in ast.walk(tree)
        if (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Store | ast.Del)
            and node.id == DAY_DIVISOR
        )
        or (isinstance(node, ast.arg) and node.arg == DAY_DIVISOR)
        or (isinstance(node, ast.alias) and (node.asname or node.name) == DAY_DIVISOR)
        or (isinstance(node, ast.MatchMapping) and node.rest == DAY_DIVISOR)
        or (
            isinstance(
                node,
                ast.ExceptHandler
                | ast.MatchAs
                | ast.MatchStar
                | ast.FunctionDef
                | ast.AsyncFunctionDef
                | ast.ClassDef
                | ast.TypeVar
                | ast.ParamSpec
                | ast.TypeVarTuple,
            )
            and node.name == DAY_DIVISOR
        )
    ]


def _in_all(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    """Whether a node is an entry of a module's `__all__`: an element of the list or tuple
    assigned, or added, to it."""
    sequence = parents.get(node)
    statement = parents.get(sequence) if sequence is not None else None
    targets = (
        statement.targets
        if isinstance(statement, ast.Assign)
        else [statement.target]
        if isinstance(statement, ast.AnnAssign | ast.AugAssign)
        else []
    )
    return isinstance(sequence, ast.List | ast.Tuple) and any(
        isinstance(target, ast.Name) and target.id == "__all__" for target in targets
    )


def day_division_findings(source_root: Path) -> list[str]:
    """Integer division and remainder in `DAY_DIVISION_MODULE` other than by `DAY_NS`, the
    length of a day: the one division its admission allows. Only `//`, `%`, their augmented
    forms, and a call of `divmod` are allowed, each by `DAY_NS`; `divmod` named in any other way
    (handed on, or reached as an attribute and not called), the `operator` module's division,
    a context's `divide_int`, a shift, and `int` called on a true division are findings whatever
    they divide by. So are a star import there, an import of `DAY_RESOLVER_MODULES`, every
    builtin of `DAY_DYNAMIC` and every dunder named there (as a name or an attribute;
    `DAY_DUNDER_ATTRIBUTES` as an attribute only), a string naming a dunder or a division
    function (`_names_a_division`), and `DAY_NS` bound by its name anywhere but once,
    at module level, to a day's length in nanoseconds. Anywhere in `src/`, `DAY_NS` set or
    deleted as an attribute, given as a keyword, or written in a string other than as an entry
    of `__all__` is a finding. A name or a divisor computed at run time, and a true division
    truncated other than by a direct `int` call, are caught in review."""
    path = source_root / Path(*DAY_DIVISION_MODULE.split(".")).with_suffix(".py")
    tree = _parse(path)
    operator_names = {
        name
        for wanted in OPERATOR_DIVISION
        for name in _imported_names(tree, "operator", wanted)
    }
    findings: list[str] = []
    called: set[int] = set()
    for node in ast.walk(tree):
        divisor: ast.expr | None
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.FloorDiv, ast.Mod)):
            divisor = node.right
        elif isinstance(node, ast.AugAssign) and isinstance(
            node.op, (ast.FloorDiv, ast.Mod)
        ):
            divisor = node.value
        elif isinstance(node, ast.Call) and _called_name(node) == "divmod":
            called.add(id(node.func))
            divisor = (
                node.args[1] if len(node.args) == 2 and not node.keywords else None
            )
        else:
            continue
        if not (isinstance(divisor, ast.Name) and divisor.id == DAY_DIVISOR):
            findings.append(
                f"{DAY_DIVISION_MODULE}:{node.lineno}: divides by another value"
            )
    for node in ast.walk(tree):
        if id(node) in called:
            continue
        if (isinstance(node, ast.Name) and node.id in {"divmod", *operator_names}) or (
            isinstance(node, ast.Attribute)
            and node.attr in DIVISION_METHODS | OPERATOR_DIVISION
        ):
            findings.append(
                f"{DAY_DIVISION_MODULE}:{node.lineno}: divides in another form"
            )
    for node in ast.walk(tree):
        where = f"{DAY_DIVISION_MODULE}:{getattr(node, 'lineno', 0)}"
        word = (
            node.id
            if isinstance(node, ast.Name)
            else node.attr
            if isinstance(node, ast.Attribute)
            else ""
        )
        if word in DAY_DYNAMIC or (
            word.startswith("__")
            and word.endswith("__")
            and not (isinstance(node, ast.Attribute) and word in DAY_DUNDER_ATTRIBUTES)
        ):
            findings.append(f"{where}: reaches a name at run time ({word})")
        elif isinstance(node, ast.AugAssign | ast.BinOp) and isinstance(
            node.op, ast.RShift | ast.LShift
        ):
            findings.append(f"{where}: shifts")
        elif (
            isinstance(node, ast.Call)
            and _called_name(node) == "int"
            and any(
                isinstance(given, ast.BinOp) and isinstance(given.op, ast.Div)
                for given in node.args
            )
        ):
            findings.append(f"{where}: truncates a true division")
        elif isinstance(node, ast.ImportFrom) and any(
            alias.name == "*" for alias in node.names
        ):
            findings.append(f"{where}: imports every name of a module")
        elif (
            isinstance(node, ast.Import)
            and any(
                alias.name.split(".")[0] in DAY_RESOLVER_MODULES for alias in node.names
            )
        ) or (
            isinstance(node, ast.ImportFrom)
            and not node.level
            and (node.module or "").split(".")[0] in DAY_RESOLVER_MODULES
        ):
            findings.append(f"{where}: imports a module that reaches names in text")
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and _names_a_division(node.value)
        ):
            findings.append(f"{where}: names a dunder or a division in a string")
    for path in _python_files(source_root):
        other = _parse(path)
        parents = _parents(other)
        for node in ast.walk(other):
            where = f"{path.relative_to(source_root)}:{getattr(node, 'lineno', 0)}"
            if (
                isinstance(node, ast.Attribute)
                and node.attr == DAY_DIVISOR
                and isinstance(node.ctx, ast.Del | ast.Store)
            ) or (isinstance(node, ast.keyword) and node.arg == DAY_DIVISOR):
                findings.append(f"{where}: binds {DAY_DIVISOR} on another object")
            elif (
                isinstance(node, ast.Constant)
                and node.value == DAY_DIVISOR
                and not _in_all(node, parents)
            ):
                findings.append(f"{where}: names {DAY_DIVISOR} in a string")
    definition = [
        statement.target
        for statement in tree.body
        if isinstance(statement, ast.AnnAssign)
        and isinstance(statement.target, ast.Name)
        and statement.target.id == DAY_DIVISOR
        and isinstance(statement.value, ast.Constant)
        and type(statement.value.value) is int
        and statement.value.value == DAY_LENGTH_NS
    ]
    if _day_divisor_bindings(tree) != definition or len(definition) != 1:
        findings.append(
            f"{DAY_DIVISION_MODULE}: {DAY_DIVISOR} is not bound once, to a day's length"
        )
    return findings


def rounding_findings(source_root: Path) -> list[str]:
    """Silent rounding and conversion to float anywhere in `src/`.

    `round()` (called or referenced), `to_integral`, `to_integral_value`, and the rounding
    dunders round without signalling; `__float__`, `__int__`, and `float` called or handed on
    as a converter, convert (naming `float` in a type hint, a type check, or a tuple of types
    does not). The `math`, `cmath`, and `statistics` modules compute in floats or round, so
    importing them is a finding. Integer division (`//`), remainder (`%`, which is also `%`
    formatting), `divmod` (also as an attribute), their dunders, the `operator` module's
    `floordiv` and `mod` (also their dunder names), and a decimal context's `divide_int`
    truncate toward zero on a `Decimal` without signalling; only `atp.numeric._rounding` uses
    `divmod`, exactly. Only the modules in `FLOAT_ALLOWED` may use floats (TEC-003 allows them
    for indicators, signals, and research): the Quantitative Engine's indicators.
    """
    findings: list[str] = []
    for path in _python_files(source_root):
        module = _module_of(path, source_root)
        if module in FLOAT_ALLOWED:
            continue
        divides = module not in INTEGER_DIVISION_ALLOWED
        tree = _parse(path)
        parents = _parents(tree)
        operator_modules = _module_names(tree, "operator")
        builtins_modules = _module_names(tree, "builtins")
        operator_names = {
            name
            for wanted in OPERATOR_DIVISION
            for name in _imported_names(tree, "operator", wanted)
        }
        for node in ast.walk(tree):
            where = f"{path.relative_to(source_root)}:{getattr(node, 'lineno', 0)}"
            if (isinstance(node, ast.Name) and node.id == "round") or (
                isinstance(node, ast.Attribute)
                and node.attr == "round"
                and isinstance(node.value, ast.Name)
                and node.value.id in builtins_modules
            ):
                findings.append(f"{where}: round")
            if isinstance(node, ast.ImportFrom) and node.module == "builtins":
                findings.extend(
                    f"{where}: {alias.name} imported from builtins"
                    for alias in node.names
                    if alias.name in ROUNDING_BUILTINS
                )
            if isinstance(node, ast.Attribute) and node.attr in SILENT_ROUNDING:
                findings.append(f"{where}: {node.attr}")
            imported = (
                [alias.name for alias in node.names]
                if isinstance(node, ast.Import)
                else [node.module]
                if isinstance(node, ast.ImportFrom) and node.module
                else []
            )
            findings.extend(
                f"{where}: the float module {name}"
                for name in imported
                if name.split(".")[0] in FLOAT_MODULES
            )
            if divides and (
                (
                    isinstance(node, ast.BinOp | ast.AugAssign)
                    and isinstance(node.op, ast.FloorDiv | ast.Mod)
                )
                or (isinstance(node, ast.Name) and node.id == "divmod")
                or (isinstance(node, ast.Attribute) and node.attr in DIVISION_METHODS)
                or (isinstance(node, ast.Name) and node.id in operator_names)
                or (
                    isinstance(node, ast.Attribute)
                    and node.attr in OPERATOR_DIVISION
                    and isinstance(node.value, ast.Name)
                    and node.value.id in operator_modules
                )
            ):
                findings.append(f"{where}: integer division or remainder")
            if (
                isinstance(node, ast.Name)
                and node.id in FLOAT_CONVERTERS
                and _used_as_converter(node, parents)
            ):
                findings.append(f"{where}: {node.id} used as a converter")
            if (
                isinstance(node, ast.Attribute)
                and node.attr in FLOAT_CONVERTERS
                and isinstance(node.value, ast.Name)
                and node.value.id in builtins_modules
                and _used_as_converter(node, parents)
            ):
                findings.append(f"{where}: builtins.{node.attr} used as a converter")
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id in FLOAT_CONVERTERS
            ):
                # `float.fromhex(...)` builds a float too.
                findings.append(f"{where}: {node.value.id}.{node.attr}")
    return findings


def _imported_modules(
    tree: ast.Module, module: str, is_package: bool
) -> Iterator[tuple[str, tuple[str, ...]]]:
    """Each imported module, with the names imported from it (none for `import module`).

    A name imported from the package root is the package it names (`from atp import contracts`
    and `from .. import contracts` import `atp.contracts`). So is an attribute path on a name
    bound to the root (`import atp` or `import atp.numeric`, then `atp.contracts.Outcome`; the
    root's own dunders, such as `atp.__path__`, are not modules), and a module named by a
    constant given to an import function (`_import_functions`), first or by its keyword, or
    looked up in `sys.modules` (`_module_named_in_text`). A module named only at run time (a
    computed or relative name given to one of them) is caught in review.
    """
    parents = _parents(tree)
    import_functions = _import_functions(tree)
    root_names = {
        alias.asname or "atp"
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
        if alias.name == "atp" or (alias.name.startswith("atp.") and not alias.asname)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from ((alias.name, ()) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names = tuple(alias.name for alias in node.names)
            if node.level:
                package = module if is_package else module.rpartition(".")[0]
                for _ in range(node.level - 1):
                    package = package.rpartition(".")[0]
                imported = f"{package}.{node.module}" if node.module else package
            elif node.module:
                imported = node.module
            else:
                continue
            if imported == "atp":
                yield from ((f"atp.{name}", ()) for name in names)
            else:
                yield imported, names
        elif (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in root_names
            and not node.attr.startswith("__")
        ):
            path = ["atp", node.attr]
            child: ast.AST = node
            while (
                isinstance(parent := parents.get(child), ast.Attribute)
                and parent.value is child
            ):
                path.append(parent.attr)
                child = parent
            yield ".".join(path), ()
        elif (named := _module_named_in_text(node, import_functions)) is not None:
            yield named, ()


def import_cycles(allowed: dict[str, frozenset[str]]) -> list[str]:
    """The modules that can reach themselves through the allowed imports: a cycle would let two
    modules import each other through a third (Gate 3's J-08 at checkpoint A)."""

    def reaches(start: str, target: str) -> bool:
        seen: set[str] = set()
        waiting = list(allowed.get(start, ()))
        while waiting:
            module = waiting.pop()
            if module == target:
                return True
            if module not in seen:
                seen.add(module)
                waiting.extend(allowed.get(module, ()))
        return False

    return sorted(module for module in allowed if reaches(module, module))


def driver_findings(source_root: Path) -> list[str]:
    """Imports of a database driver or store outside the packages `DRIVER_OWNERS` gives it, in
    each form `_imported_modules` reads: an import statement, a name bound to the root package,
    and a module named by a constant given to an import function; a module named only at run
    time is caught in review."""
    findings: list[str] = []
    for path in _python_files(source_root / "atp"):
        module = _module_of(path, source_root)
        package = ".".join(module.split(".")[:2])
        for imported, _names in _imported_modules(
            _parse(path), module, path.name == "__init__.py"
        ):
            driver = imported.split(".")[0]
            if driver in DRIVER_OWNERS and package not in DRIVER_OWNERS[driver]:
                findings.append(f"{module}: imports {imported}")
    return findings


def import_findings(source_root: Path) -> list[str]:
    """Imports between platform modules that the allowed directions do not permit."""
    findings: list[str] = []
    for path in _python_files(source_root / "atp"):
        module = _module_of(path, source_root)
        parts = module.split(".")
        if len(parts) < 2:
            owner = None
        else:
            owner = parts[1]
            if owner not in ALLOWED_IMPORTS:
                findings.append(
                    f"{module}: module {owner} has no entry in ALLOWED_IMPORTS"
                )
                continue
        tree = _parse(path)
        for imported, names in _imported_modules(
            tree, module, path.name == "__init__.py"
        ):
            imported_parts = imported.split(".")
            if imported_parts == ["atp"] and owner is not None:
                continue  # `import atp`: what it reaches is checked as attribute paths
            if imported_parts[0] != "atp":
                continue
            target = imported_parts[1] if len(imported_parts) > 1 else None
            if owner is None:
                findings.append(f"{module}: the package root imports {imported}")
            elif target != owner and target not in ALLOWED_IMPORTS[owner]:
                findings.append(f"{module}: imports {imported}")
            elif target != owner and any(
                part.startswith("_") for part in imported_parts[2:]
            ):
                findings.append(f"{module}: imports the private module {imported}")
            elif target != owner and any(name.startswith("_") for name in names):
                # `from atp.numeric import _context` reaches a private module or name too.
                findings.append(f"{module}: imports a private name from {imported}")
    return findings


def _named_only_as_a_type(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    """Whether a name is used only as a type: either side of an `is` or `is not` comparison,
    the class argument of `isinstance` or `issubclass` (also in a tuple), or inside an
    annotation, but not inside a call or a lambda there."""
    parent = parents.get(node)
    if isinstance(parent, ast.Compare) and all(
        isinstance(op, ast.Is | ast.IsNot) for op in parent.ops
    ):
        return True
    item = parent if isinstance(parent, ast.Tuple) else node
    check = parents.get(item)
    if (
        isinstance(check, ast.Call)
        and isinstance(check.func, ast.Name)
        and check.func.id in {"isinstance", "issubclass"}
        and check.args[1:] == [item]
    ):
        return True
    child = node
    while (parent := parents.get(child)) is not None and not isinstance(
        parent, ast.Call | ast.Lambda
    ):
        if (
            (isinstance(parent, ast.arg) and child is parent.annotation)
            or (
                isinstance(parent, ast.FunctionDef | ast.AsyncFunctionDef)
                and child is parent.returns
            )
            or (isinstance(parent, ast.AnnAssign) and child is parent.annotation)
        ):
            return True
        child = parent
    return False


def float_isolation_findings(source_root: Path) -> list[str]:
    """Where a module allowed to use floats could make an amount (the Stage 2 plan's D5: no
    float reaches an amount).

    It imports only what `FLOAT_MODULE_IMPORTS` and `FLOAT_NAME_IMPORTS` list, in every form the
    import scanner reads (`import`, `from`, relative imports, a path on the package root,
    `importlib`): so it reaches neither `atp.numeric`, which alone builds and rounds amounts,
    nor a module through which it could (another of the platform's, `sys`, `importlib`), nor a
    contract that holds an amount. Of the platform's names it imports, under any name it
    imports them as, it calls only those in `FLOAT_CALLABLE`, reads only the members of those
    in `FLOAT_ENUMS` (names in capitals), and uses the others only as types. It names no
    dunder, as a name or an attribute, and no builtin of `FLOAT_DYNAMIC`, and it reads no
    method that builds or copies a contract (`CONTRACT_BUILDERS`, Pydantic's `model_*`), on a
    class or on an instance.
    """
    platform = {
        name
        for imported, names in FLOAT_NAME_IMPORTS.items()
        if imported.split(".")[0] == "atp"
        for name in names
    }
    findings: list[str] = []
    for path in _python_files(source_root / "atp"):
        module = _module_of(path, source_root)
        if module not in FLOAT_ALLOWED:
            continue
        tree = _parse(path)
        parents = _parents(tree)
        for imported, names in _imported_modules(
            tree, module, path.name == "__init__.py"
        ):
            refused = set(names) - FLOAT_NAME_IMPORTS.get(imported, frozenset())
            if refused:
                findings.append(
                    f"{module}: imports {', '.join(sorted(refused))} from {imported}"
                )
            elif not names and imported not in FLOAT_MODULE_IMPORTS:
                findings.append(f"{module}: imports {imported}")
        local = {
            alias.asname or alias.name: alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            for alias in node.names
            if alias.name in platform
        }
        for node in ast.walk(tree):
            where = f"{path.relative_to(source_root)}:{getattr(node, 'lineno', 0)}"
            word = (
                node.id
                if isinstance(node, ast.Name)
                else node.attr
                if isinstance(node, ast.Attribute)
                else ""
            )
            if word in FLOAT_DYNAMIC or (word.startswith("__") and word.endswith("__")):
                findings.append(f"{where}: {word}")
            if isinstance(node, ast.Attribute) and (
                node.attr in CONTRACT_BUILDERS or node.attr.startswith("model_")
            ):
                findings.append(f"{where}: {node.attr}")
            if not isinstance(node, ast.Name) or node.id not in local:
                continue
            name = local[node.id]
            parent = parents.get(node)
            if isinstance(parent, ast.Call) and parent.func is node:
                if name not in FLOAT_CALLABLE:
                    findings.append(f"{where}: calls {name}")
            elif isinstance(parent, ast.Attribute):
                if name not in FLOAT_ENUMS or not parent.attr.isupper():
                    findings.append(f"{where}: reads {name}.{parent.attr}")
            elif name not in FLOAT_CALLABLE | FLOAT_ENUMS and not _named_only_as_a_type(
                node, parents
            ):
                findings.append(f"{where}: uses {name} as a value")
    return findings


def private_outcome_findings(
    roots: list[Path], private_names: frozenset[str]
) -> list[str]:
    """Reads of an outcome's private members outside `atp.contracts`."""
    findings: list[str] = []
    for root in roots:
        for path in _python_files(root):
            if "atp/contracts" in path.as_posix():
                continue
            for node in ast.walk(_parse(path)):
                names: list[str] = []
                if isinstance(node, ast.Attribute):
                    names.append(node.attr)
                elif isinstance(node, ast.MatchClass):
                    names.extend(node.kwd_attrs)
                elif (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id in {"getattr", "setattr", "hasattr", "delattr"}
                ):
                    names.extend(
                        argument.value
                        for argument in node.args[1:2]
                        if isinstance(argument, ast.Constant)
                        and isinstance(argument.value, str)
                    )
                findings.extend(
                    f"{path}:{getattr(node, 'lineno', 0)}: {name}"
                    for name in names
                    if name in private_names
                )
    return findings


def _names_validated(node: ast.AST, names: set[str]) -> bool:
    """Whether `node` names `Validated`: by one of `names`, or as an attribute."""
    return (isinstance(node, ast.Name) and node.id in names) or (
        isinstance(node, ast.Attribute) and node.attr == "Validated"
    )


def validated_findings(source_root: Path) -> list[str]:
    """Where validated market data could be created outside `atp.marketdata._validation`: a
    call of `Validated` under any name it is imported as, a `__new__` given it, a class built
    on it, and any use of the validator's private creator token, `_CREATOR` (a name, an
    attribute, an import, or a string given to `getattr` and its kin)."""
    findings: list[str] = []
    for path in _python_files(source_root):
        if _module_of(path, source_root) == VALIDATED_CREATOR:
            continue
        tree = _parse(path)
        names = _typing_names(tree, "Validated")
        for node in ast.walk(tree):
            where = f"{path.relative_to(source_root)}:{getattr(node, 'lineno', 0)}"
            if isinstance(node, ast.Call) and _names_validated(node.func, names):
                findings.append(f"{where}: Validated(...)")
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "__new__"
                and any(_names_validated(argument, names) for argument in node.args)
            ):
                findings.append(f"{where}: __new__(Validated)")
            elif isinstance(node, ast.ClassDef) and any(
                _names_validated(base, names) for base in node.bases
            ):
                findings.append(f"{where}: a class built on Validated")
            elif (
                (isinstance(node, ast.Name) and node.id == "_CREATOR")
                or (isinstance(node, ast.Attribute) and node.attr == "_CREATOR")
                or (
                    isinstance(node, ast.ImportFrom)
                    and any(alias.name == "_CREATOR" for alias in node.names)
                )
                or (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id in {"getattr", "setattr", "hasattr", "delattr"}
                    and any(
                        isinstance(argument, ast.Constant)
                        and argument.value == "_CREATOR"
                        for argument in node.args[1:2]
                    )
                )
            ):
                findings.append(f"{where}: _CREATOR")
    return findings


def raw_validation_findings(source_root: Path) -> list[str]:
    """Calls of Pydantic's methods that validate without redaction, or skip validation, outside
    `atp.contracts` (including the deprecated version 1 names and `copy(update=…)`)."""
    findings: list[str] = []
    for path in _python_files(source_root):
        module = _module_of(path, source_root)
        if module == "atp.contracts" or module.startswith("atp.contracts."):
            continue
        for node in ast.walk(_parse(path)):
            where = f"{path.relative_to(source_root)}:{getattr(node, 'lineno', 0)}"
            if isinstance(node, ast.Attribute) and node.attr in RAW_VALIDATION:
                findings.append(f"{where}: {node.attr}")
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "copy"
                and any(keyword.arg == "update" for keyword in node.keywords)
            ):
                findings.append(f"{where}: copy(update=...)")
    return findings


def _in_package(module: str, package: str) -> bool:
    return module == package or module.startswith(f"{package}.")


def ccxt_findings(source_root: Path) -> list[str]:
    """Imports of CCXT outside `atp.exchange`."""
    findings: list[str] = []
    for path in _python_files(source_root / "atp"):
        module = _module_of(path, source_root)
        if _in_package(module, CCXT_OWNER):
            continue
        tree = _parse(path)
        for imported, _ in _imported_modules(tree, module, path.name == "__init__.py"):
            if imported == "ccxt" or imported.startswith("ccxt."):
                findings.append(f"{module}: imports {imported}")
    return findings


def _unpacked(
    target: ast.expr, value: ast.expr | None
) -> list[tuple[ast.expr, ast.expr | None]]:
    """A target with the value it binds; an unpacking's targets, each with its element, by
    position, of a tuple or list of the same length, which is the element it binds whenever
    the code runs, else with no known value."""
    if isinstance(target, ast.Starred):
        return _unpacked(target.value, None)
    if isinstance(target, ast.Tuple | ast.List):
        values: list[ast.expr | None] = [None] * len(target.elts)
        if isinstance(value, ast.Tuple | ast.List) and len(value.elts) == len(
            target.elts
        ):
            values = list(value.elts)
        return [
            pair
            for element, element_value in zip(target.elts, values, strict=True)
            for pair in _unpacked(element, element_value)
        ]
    return [(target, value)]


def _assigned(node: ast.AST) -> list[tuple[ast.expr, ast.expr | None]]:
    """The targets a node binds, each with the value bound: an assignment's, unpackings and
    `:=` included, and a `for`, `with`, or comprehension target's, whose value is not known."""
    if isinstance(node, ast.Assign):
        return [
            pair for target in node.targets for pair in _unpacked(target, node.value)
        ]
    if isinstance(node, ast.AnnAssign | ast.AugAssign | ast.NamedExpr):
        return _unpacked(node.target, node.value)
    if isinstance(node, ast.For | ast.AsyncFor | ast.comprehension):
        return _unpacked(node.target, None)
    if isinstance(node, ast.With | ast.AsyncWith):
        return [
            pair
            for item in node.items
            if item.optional_vars is not None
            for pair in _unpacked(item.optional_vars, None)
        ]
    return []


def _defaults(node: ast.AST) -> list[tuple[object, ast.expr | None]]:
    """A function's parameters with their defaults: each positional one that has a default,
    and each keyword-only one, None the default of one without."""
    if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
        return []
    arguments = node.args
    positional = arguments.posonlyargs + arguments.args
    pairs: list[tuple[ast.arg, ast.expr | None]] = list(
        zip(
            positional[len(positional) - len(arguments.defaults) :],
            arguments.defaults,
            strict=True,
        )
    )
    # A keyword-only parameter without a default has None as its default here.
    pairs += zip(arguments.kwonlyargs, arguments.kw_defaults, strict=True)
    return [(argument.arg, default) for argument, default in pairs]


def _given(node: ast.AST) -> list[tuple[object, ast.expr | None]]:
    """The names a node gives a value to, each with the value: a keyword argument, a key of a
    dict literal, `setattr`'s name, and an assigned attribute or item, by unpacking or as a
    `for`, `with`, or comprehension target too."""
    given: list[tuple[object, ast.expr | None]] = []
    if isinstance(node, ast.keyword):
        given.append((node.arg, node.value))
    elif isinstance(node, ast.Dict):
        given.extend(
            (key.value, value)
            for key, value in zip(node.keys, node.values, strict=True)
            if isinstance(key, ast.Constant)
        )
    elif (
        isinstance(node, ast.Call)
        and _called_name(node) == "setattr"
        and len(node.args) == 3
        and isinstance(node.args[1], ast.Constant)
    ):
        given.append((node.args[1].value, node.args[2]))
    for target, value in _assigned(node):
        if isinstance(target, ast.Attribute):
            given.append((target.attr, value))
        elif isinstance(target, ast.Subscript) and isinstance(
            target.slice, ast.Constant
        ):
            given.append((target.slice.value, value))
    return given


def credential_findings(source_root: Path) -> list[str]:
    """In `atp.exchange`, each place that gives a value to one of CCXT's credential names."""
    findings: list[str] = []
    for path in _python_files(source_root / "atp"):
        if not _in_package(_module_of(path, source_root), CCXT_OWNER):
            continue
        for node in ast.walk(_parse(path)):
            where = f"{path.relative_to(source_root)}:{getattr(node, 'lineno', 0)}"
            findings.extend(
                f"{where}: the credential {name}"
                for name, _ in _given(node)
                if name in CCXT_CREDENTIALS
            )
    return findings


def _off(value: ast.expr | None) -> bool:
    """Whether a value turns a TLS switch off: a constant that is false but not `None`, such as
    `False`, `0`, or `""` (requests reads any false `verify` but `None` as off), or `"NONE"`,
    which urllib3 reads as `CERT_NONE`."""
    return (
        isinstance(value, ast.Constant)
        and value.value is not None
        and (not value.value or value.value == "NONE")
    )


def _client_protocol(value: ast.expr) -> bool:
    """Whether a value names the ssl module's `PROTOCOL_TLS_CLIENT`."""
    if isinstance(value, ast.Attribute):
        return value.attr == "PROTOCOL_TLS_CLIENT"
    return isinstance(value, ast.Name) and value.id == "PROTOCOL_TLS_CLIENT"


def _unverified_context(node: ast.AST) -> bool:
    """Whether a node makes an `SSLContext` with no protocol, or one other than
    `PROTOCOL_TLS_CLIENT`: such a context verifies no certificate."""
    if not isinstance(node, ast.Call) or _called_name(node) != "SSLContext":
        return False
    protocols = [
        *node.args[:1],
        *(given.value for given in node.keywords if given.arg == "protocol"),
    ]
    return not protocols or not _client_protocol(protocols[0])


def tls_findings(source_root: Path) -> list[str]:
    """Each place in `src/` that turns TLS verification off."""
    findings: list[str] = []
    for path in _python_files(source_root):
        for node in ast.walk(_parse(path)):
            where = f"{path.relative_to(source_root)}:{getattr(node, 'lineno', 0)}"
            given = [
                *_given(node),
                *_defaults(node),
                *(
                    (target.id, value)
                    for target, value in _assigned(node)
                    if isinstance(target, ast.Name)
                ),
            ]
            findings.extend(
                f"{where}: {name} turned off"
                for name, value in given
                if name in TLS_SWITCHES and _off(value)
            )
            if _unverified_context(node):
                findings.append(f"{where}: SSLContext without PROTOCOL_TLS_CLIENT")
            if isinstance(node, ast.Name):
                named: object = node.id
            elif isinstance(node, ast.Attribute):
                named = node.attr
            elif isinstance(node, ast.alias):
                named = node.name
            elif isinstance(node, ast.Constant):
                named = node.value
            else:
                continue
            if named in TLS_OFF_NAMES:
                findings.append(f"{where}: {named}")
    return findings


@pytest.mark.req("ARCH-010", "TEC-003")
def test_amounts_are_built_only_in_atp_numeric() -> None:
    assert decimal_findings(SOURCE_ROOT) == []


@pytest.mark.req("ARCH-010", "TEC-003")
def test_nothing_rounds_outside_the_named_directions() -> None:
    assert rounding_findings(SOURCE_ROOT) == []


@pytest.mark.req("TEC-004")
def test_no_pydantic_validation_outside_the_contract_kernel() -> None:
    assert pydantic_findings(SOURCE_ROOT) == []


@pytest.mark.req("TEC-008")
def test_imports_between_modules_point_one_way() -> None:
    assert import_findings(SOURCE_ROOT) == []


@pytest.mark.req("TEC-003", "ARCH-010")
def test_no_float_module_builds_an_amount() -> None:
    assert FLOAT_ALLOWED == {"atp.quant._indicators"}
    assert all(
        (SOURCE_ROOT / Path(*module.split("."))).with_suffix(".py").is_file()
        for module in FLOAT_ALLOWED
    )
    assert FLOAT_CALLABLE | FLOAT_ENUMS <= {
        name
        for module, names in FLOAT_NAME_IMPORTS.items()
        if module.startswith("atp.")
        for name in names
    }
    assert float_isolation_findings(SOURCE_ROOT) == []


def test_input_is_validated_only_through_the_redacting_methods() -> None:
    assert raw_validation_findings(SOURCE_ROOT) == []


@pytest.mark.req("MKD-001", "MKD-008", "MKD-011")
def test_only_the_market_data_system_creates_validated_data() -> None:
    assert validated_findings(SOURCE_ROOT) == []


@pytest.mark.req("TEC-008")
def test_the_allowed_imports_form_no_cycle() -> None:
    assert import_cycles(ALLOWED_IMPORTS) == []


def test_the_cycle_finder_finds_planted_cycles() -> None:
    assert import_cycles({"a": frozenset({"b"}), "b": frozenset({"a"})}) == ["a", "b"]
    assert import_cycles(
        {"a": frozenset({"b"}), "b": frozenset({"c"}), "c": frozenset({"a"})}
    ) == ["a", "b", "c"]
    assert import_cycles({"a": frozenset({"b"}), "b": frozenset()}) == []


@pytest.mark.req("TEC-006")
def test_the_database_drivers_are_imported_only_where_storage_is() -> None:
    assert driver_findings(SOURCE_ROOT) == []


@pytest.mark.parametrize(
    ("module", "planted"),
    [
        ("quant", "import psycopg\n"),
        ("config", "from psycopg import sql\n"),
        ("storage", "import duckdb\n"),
        ("exchange", "import importlib\nimportlib.import_module('duckdb')\n"),
        ("health", "import psycopg_binary\n"),
        ("quant", "import importlib\nimportlib.import_module(name='duckdb')\n"),
        ("quant", "__import__(name='psycopg')\n"),
        ("quant", "import pkgutil\npkgutil.resolve_name('duckdb')\n"),
        ("quant", "from pkgutil import resolve_name as find\nfind('duckdb:connect')\n"),
        ("quant", "import sqlite3\n"),
        ("health", "from psycopg_pool import ConnectionPool\n"),
        ("exchange", "import shelve\n"),
        ("config", "import dbm.gnu\n"),
        ("storage", "import asyncpg\n"),
        ("marketdata", "import psycopg2\n"),
        ("exchange", "from sqlalchemy import create_engine\n"),
        ("health", "import importlib.util\nimportlib.util.find_spec('psycopg')\n"),
        ("health", "from importlib.util import find_spec as spec\nspec('duckdb')\n"),
        ("health", "import pydoc\npydoc.locate('psycopg')\n"),
        ("health", "import pydoc\npydoc.locate(path='duckdb')\n"),
        ("health", "from pydoc import locate as find\nfind('duckdb')\n"),
        ("health", "import runpy\nrunpy.run_module('duckdb')\n"),
        ("health", "import runpy\nrunpy.run_module(mod_name='duckdb')\n"),
        ("health", "from runpy import run_module as run\nrun('duckdb')\n"),
        ("health", "import sys\nm = sys.modules['psycopg']\n"),
        ("health", "import sys\nm = sys.modules.get('duckdb')\n"),
    ],
)
def test_the_driver_scanner_finds_planted_samples(
    copy_of_source: Path, module: str, planted: str
) -> None:
    (copy_of_source / "atp" / module / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert driver_findings(copy_of_source)


def test_every_platform_module_has_an_import_rule() -> None:
    modules = {path.name for path in (SOURCE_ROOT / "atp").iterdir() if path.is_dir()}
    modules.discard("__pycache__")
    assert modules == set(ALLOWED_IMPORTS)


def test_outcome_private_members_are_read_only_inside_contracts() -> None:
    from atp.contracts import Outcome

    private_names = frozenset(Outcome.__slots__)
    assert private_names, "the outcome keeps its kind and value in private slots"
    assert private_outcome_findings([SOURCE_ROOT, TESTS_ROOT], private_names) == []


@pytest.mark.req("TEC-005", "EXA-004", "EXA-011")
def test_ccxt_is_imported_only_in_atp_exchange() -> None:
    assert ccxt_findings(SOURCE_ROOT) == []


@pytest.mark.req("TEC-005", "EXA-007")
def test_ccxt_is_never_given_a_credential() -> None:
    assert credential_findings(SOURCE_ROOT) == []


def test_nothing_turns_tls_verification_off() -> None:
    assert tls_findings(SOURCE_ROOT) == []


@pytest.fixture
def bare_source(tmp_path: Path) -> Path:
    """A source tree with only the packages' `__init__` files: a sample planted there is the
    only code the scanners read, so one list entry is tried at a time, quickly."""
    root = tmp_path / "bare"
    for package in ("atp", "atp/numeric", "atp/contracts", "atp/exchange"):
        (root / package).mkdir(parents=True, exist_ok=True)
        (root / package / "__init__.py").write_text("", encoding="utf-8")
    return root


# One sample per entry of each scanner list, the entries written out here, so removing an entry
# from a list fails a test.
LIST_SAMPLES = [
    *(
        ("rounding", f"def f(x):\n    return x.{name}()\n")
        for name in (
            "to_integral",
            "to_integral_value",
            "__round__",
            "__floor__",
            "__ceil__",
            "__trunc__",
            "__float__",
            "__int__",
            "__floordiv__",
            "__rfloordiv__",
            "__mod__",
            "__rmod__",
            "__divmod__",
            "__rdivmod__",
            "remainder_near",
        )
    ),
    *(
        ("rounding", f"import operator\nf = operator.{name}\n")
        for name in (
            "floordiv",
            "ifloordiv",
            "mod",
            "imod",
            "__floordiv__",
            "__ifloordiv__",
            "__mod__",
            "__imod__",
        )
    ),
    *(
        ("rounding", f"from operator import {name}\nx = {name}(1, 2)\n")
        for name in (
            "floordiv",
            "ifloordiv",
            "mod",
            "imod",
            "__floordiv__",
            "__ifloordiv__",
            "__mod__",
            "__imod__",
        )
    ),
    *(
        ("rounding", f"def f(c, x, y):\n    return c.{name}(x, y)\n")
        for name in ("divide_int", "divmod")
    ),
    *(("rounding", f"import {name}\n") for name in ("math", "cmath", "statistics")),
    *(("rounding", f"x = {name}\n") for name in ("float", "complex")),
    *(
        ("rounding", f"from builtins import {name}\n")
        for name in ("round", "divmod", "float", "complex")
    ),
    *(
        ("decimal", f"import decimal\nx = decimal.{name}\n")
        for name in (
            "localcontext",
            "setcontext",
            "getcontext",
            "DefaultContext",
            "BasicContext",
            "ExtendedContext",
            "Context",
        )
    ),
    *(
        ("decimal", f"def f(c):\n    return c.{name}\n")
        for name in ("create_decimal", "traps")
    ),
    *(
        ("decimal", f"def f(x):\n    return x.{name}(0.5)\n")
        for name in ("from_float", "create_decimal_from_float")
    ),
    *(
        ("decimal", f"from atp.numeric import amount\nx = amount({name}(0.1))\n")
        for name in ("str", "repr", "format", "ascii")
    ),
    *(
        (
            "decimal",
            f"from atp.numeric import amount\ndef f(v):\n    return amount(v.{name}())\n",
        )
        for name in (
            "format",
            "dumps",
            "__str__",
            "__repr__",
            "__format__",
            "str",
            "format_string",
            "currency",
        )
    ),
    *(
        ("decimal", f"from atp.numeric import {name}\nx = {name}(str(0.1))\n")
        for name in ("amount", "amount_from_toml")
    ),
    *(
        ("pydantic", f"from pydantic import {name}\nclass T({name}):\n    pass\n")
        for name in ("BaseModel", "RootModel")
    ),
    *(
        ("pydantic", f"import pydantic\nx = pydantic.{name}\n")
        for name in ("validate_call", "TypeAdapter", "create_model")
    ),
    *(
        ("credentials", f"def f(e):\n    return e.configure({name}='x')\n")
        for name in (
            "apiKey",
            "secret",
            "password",
            "uid",
            "accountId",
            "login",
            "twofa",
            "privateKey",
            "walletAddress",
            "token",
        )
    ),
    *(
        ("tls", f"def f(c):\n    return c.connect({name}=False)\n")
        for name in (
            "verify",
            "validateServerSsl",
            "ssl_context",
            "ssl",
            "verify_ssl",
            "check_hostname",
            "verify_mode",
            "cert_reqs",
            "assert_hostname",
        )
    ),
    *(
        ("tls", f"import ssl\nx = getattr(ssl, '{name}')\n")
        for name in (
            "CERT_NONE",
            "_create_unverified_context",
            "_create_stdlib_context",
            "PYTHONHTTPSVERIFY",
            "CLIENT_AUTH",
        )
    ),
]
# Each scanner, and the package a sample is planted in: amounts may be built in atp.numeric,
# and Pydantic may be used in atp.contracts, so their samples go to the other one.
LIST_SCANNERS = {
    "rounding": (rounding_findings, "numeric"),
    "decimal": (decimal_findings, "contracts"),
    "pydantic": (pydantic_findings, "numeric"),
    "credentials": (credential_findings, "exchange"),
    "tls": (tls_findings, "numeric"),
}


@pytest.mark.parametrize(("scanner", "planted"), LIST_SAMPLES)
def test_every_entry_of_a_scanner_list_is_found(
    bare_source: Path, scanner: str, planted: str
) -> None:
    findings, package = LIST_SCANNERS[scanner]
    (bare_source / "atp" / package / "planted.py").write_text(planted, encoding="utf-8")
    assert findings(bare_source)


@pytest.fixture
def copy_of_source(tmp_path: Path) -> Path:
    destination = tmp_path / "src"
    shutil.copytree(
        SOURCE_ROOT, destination, ignore=shutil.ignore_patterns("__pycache__")
    )
    return destination


@pytest.mark.parametrize(
    "planted",
    [
        "from decimal import Decimal\nx = Decimal.from_float(0.5)\n",
        "import decimal\nx = decimal.getcontext().create_decimal_from_float(0.5)\n",
        "from decimal import Decimal\nx = Decimal('1')\n",
        "from decimal import Decimal as D\nx = D('1')\n",
        "import decimal as d\nx = d.Decimal('1')\n",
        "import json\nfrom decimal import Decimal\nx = json.loads('1', parse_float=Decimal)\n",
        "from decimal import Decimal\nx = list(map(Decimal, ['1']))\n",
        "import decimal\nD = decimal.Decimal\n",
        "import decimal\nwith decimal.localcontext() as c:\n    pass\n",
        "import decimal\ndecimal.getcontext().traps\n",
        "from decimal import setcontext\n",
        "import decimal\nx = decimal.Context(prec=5)\n",
        "from decimal import *\nx = Decimal('1')\n",
        "from decimal import Decimal\nCONVERTERS = {'amount': Decimal}\n",
        "from decimal import Decimal\ndef f(s, convert=Decimal):\n    return convert(s)\n",
        "from decimal import Decimal\ndef f():\n    return Decimal\n",
        "from decimal import Decimal\nx = [Decimal]\n",
        "from decimal import Decimal\nif (D := Decimal):\n    pass\n",
        "def f(x):\n    return type(x)('0.1')\n",
        "def f(x):\n    return x.__class__('0.1')\n",
        "import tomllib\nx = tomllib.loads('a = 1')\n",
        "from tomllib import loads\nx = loads('a = 1')\n",
        "from tomllib import load\ndef f(stream):\n    return load(stream)\n",
        "from decimal import Decimal\nconvert = lambda: Decimal\n",
        "from decimal import Decimal\ndef f(t):\n    return t == Decimal\n",
        "import json\nx = json.loads('1.5', parse_float=None)\n",
        "import json\nfrom atp.numeric import amount\nx = amount(json.dumps(0.1))\n",
        "from atp.numeric import amount\nx = amount((0.1).__str__())\n",
        "from fractions import Decimal\nx = Decimal('0.1')\n",
        "import fractions\nx = fractions.Decimal('0.1')\n",
        (
            "from decimal import Decimal\nfrom typing import Annotated\n"
            "from pydantic import Field\n"
            "Price = Annotated[Decimal, Field(gt=Decimal('0'))]\n"
        ),
        "from decimal import Decimal\nx = {'a': 1}[Decimal('1')]\n",
        "import ast\nx = ast.literal_eval('0.1')\n",
        "from decimal import Decimal\nx = {}[list(map(Decimal, ['1']))]\n",
        "def f(context):\n    context.traps.clear()\n",
        "from ast import literal_eval\nx = literal_eval('[0.1]')\n",
        "import json\nx = json.loads('1.5')\n",
        "import json\ndef f(stream):\n    return json.load(stream)\n",
        "from json import loads\nx = loads('1.5')\n",
        "import json\ndecoder = json.JSONDecoder()\n",
        "import json.decoder\ndecoder = json.decoder.JSONDecoder()\n",
        "from json.decoder import JSONDecoder\ndecoder = JSONDecoder()\n",
        "from atp.numeric import amount as to_amount\nx = to_amount(str(0.1))\n",
        "from atp.numeric import amount\nx = amount(value=str(0.1))\n",
        "from atp.numeric import amount\nx = amount(str(0.1).strip())\n",
        "from atp.numeric import amount\nx = amount(str(1 / 3))\n",
        "from atp.numeric import amount\nx = amount(repr(0.1))\n",
        "from atp.numeric import amount\nx = amount(format(0.1))\n",
        "from atp.numeric import amount\nx = amount(ascii(0.1))\n",
        "from atp.numeric import amount\ny = 0.1\nx = amount(f'{y}')\n",
        "from atp.numeric import amount\nx = amount('{}'.format(0.1))\n",
        "from atp.numeric import amount\nx = amount('%s' % 0.1)\n",
        "import atp.numeric\nx = atp.numeric.amount(str(0.1))\n",
        "from atp.numeric import amount_from_toml\nx = amount_from_toml(str(0.1))\n",
        (
            "from decimal import Decimal\nfrom typing import Annotated\n"
            "x = Annotated[Decimal, 'm']('NaN')\n"
        ),
        "from decimal import Decimal\nfrom typing import Annotated\nKind = Annotated[Decimal, 'm']\n",
        (
            "from decimal import Decimal\nfrom typing import Annotated\n"
            "class Money(Annotated[Decimal, 'm']):\n    pass\n"
        ),
        "from decimal import Decimal\nfrom typing import TypeAlias\nPrice: TypeAlias = Decimal\n",
        (
            "from decimal import Decimal\nfrom typing import Annotated as A\n"
            "x = A[Decimal, 'm']('NaN')\n"
        ),
        "from decimal import Decimal\nimport typing\nx = typing.Annotated[Decimal, 'm']('1')\n",
        "from decimal import Decimal\nfrom typing import Annotated\nx: Annotated[int, Decimal] = 1\n",
        "import json\nfrom atp.numeric import amount\nx = json.loads('1', parse_float=amount)\n",
        (
            "import json\nfrom atp.numeric import amount\n"
            "x = json.loads('1', parse_float=amount, parse_constant=None)\n"
        ),
        "from json import JSONDecoder as Reader\ndecoder = Reader()\n",
        "from decimal import Decimal\nfrom typing import Union\nx = Union[Decimal]('NaN')\n",
        "from decimal import Decimal\nimport typing\nx = typing.Union[Decimal]('1')\n",
        "from atp.numeric import amount\nimport locale\nx = amount(locale.str(0.1))\n",
    ],
)
def test_the_decimal_scanner_finds_planted_samples(
    copy_of_source: Path, planted: str
) -> None:
    (copy_of_source / "atp" / "contracts" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert decimal_findings(copy_of_source)


def test_a_decimal_type_check_is_not_a_finding(copy_of_source: Path) -> None:
    planted = (
        "import tomllib\n"
        "import json\n"
        "from decimal import Decimal\n"
        "from typing import Annotated\n"
        "from atp.numeric import amount, amount_from_toml\n"
        "type Kind = Annotated[Decimal, 'metadata']\n"
        "value: Decimal | None = None\n"
        "def f(x: Decimal) -> bool:\n"
        "    return isinstance(x, (Decimal, int)) or type(x) is Decimal\n"
        "document = tomllib.loads('a = 1', parse_float=amount_from_toml)\n"
        "message = json.loads('{}', parse_float=amount, parse_constant=amount)\n"
        "price = amount('1.5')\n"
        "text = json.dumps({'price': str(price)})\n"
        "from contextvars import Context\n"
        "from typing import TypeVar, cast\n"
        "type Prices = dict[str, Decimal]\n"
        "type Ledger = tuple[Decimal, ...]\n"
        "type Price = Decimal\n"
        "T = TypeVar('T', bound=Decimal)\n"
        "def g(x: object, c: Context) -> Decimal:\n"
        "    return cast(Decimal, x)\n"
        "def h(x: object) -> Decimal | None:\n"
        "    if isinstance(x, Decimal | int):\n"
        "        return cast(Decimal | None, x)\n"
        "    match x:\n"
        "        case Decimal():\n"
        "            return x\n"
        "    return None\n"
        "class Box[V: Decimal]:\n"
        "    pass\n"
        "U = TypeVar('U', bound=Decimal | None)\n"
        "W = TypeVar('W', Decimal, int)\n"
        "Ledger = dict[str, Decimal]\n"
        "class Book(dict[str, Decimal]):\n"
        "    pass\n"
        "Maybe = Decimal | None\n"
        "from typing import NewType\n"
        "Price = NewType('Price', Decimal)\n"
        "from typing import Annotated as A\n"
        "import typing\n"
        "y: A[Decimal, 'm'] | typing.Annotated[Decimal, 'n'] | None = None\n"
        "from collections.abc import Callable\n"
        "def k(handler: Callable[[Decimal], None]) -> None:\n"
        "    pass\n"
        "price: Decimal\n"
        "from typing import Union\n"
        "Either = Union[Decimal, int]\n"
    )
    (copy_of_source / "atp" / "contracts" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert decimal_findings(copy_of_source) == []


@pytest.mark.parametrize(
    "planted",
    [
        "def f(x):\n    return round(x)\n",
        "def f(x):\n    return x.to_integral_value()\n",
        "def f(x):\n    return x.to_integral()\n",
        "def f(x):\n    return x.__round__()\n",
        "def f(x):\n    return x.__floor__()\n",
        "r = round\n",
        "import builtins\nr = builtins.round\n",
        "import math\ndef f(x):\n    return math.floor(x)\n",
        "import math as m\ndef f(x):\n    return m.trunc(x)\n",
        "from math import ceil\ndef f(x):\n    return ceil(x)\n",
        "from math import isclose\n",
        "import cmath\n",
        "import statistics\n",
        "from statistics import fmean\n",
        "def f(x):\n    return float(x)\n",
        "convert = float\n",
        "convert = lambda: float\n",
        "CONVERTERS = {'ratio': float}\n",
        "def f(x):\n    return complex(x)\n",
        "def f(p, t):\n    return p - p.remainder_near(t)\n",
        "def f(x):\n    return x.__float__()\n",
        "def f(x, tick):\n    return x // tick * tick\n",
        "def f(x, tick):\n    return x % tick\n",
        "def f(x, tick):\n    x //= tick\n    return x\n",
        "def f(x, tick):\n    return divmod(x, tick)\n",
        "def f(x, tick):\n    return x.__floordiv__(tick)\n",
        "def f(x, tick):\n    return x.__mod__(tick)\n",
        "import operator\ndef f(x, tick):\n    return operator.floordiv(x, tick)\n",
        "from operator import mod\ndef f(x, tick):\n    return mod(x, tick)\n",
        "def f(x):\n    return x.__int__()\n",
        "from operator import __floordiv__\ndef f(x, tick):\n    return __floordiv__(x, tick)\n",
        "def f(context, x, tick):\n    return context.divide_int(x, tick)\n",
        "import builtins\ndef f(x, tick):\n    return builtins.divmod(x, tick)\n",
        "import builtins\ndef f(x):\n    return builtins.float(x)\n",
        "import builtins as b\nr = b.round\n",
        "from builtins import round as r\n",
        "from builtins import float\n",
        "def f(text):\n    return float.fromhex(text)\n",
    ],
)
def test_the_rounding_scanner_finds_planted_samples(
    copy_of_source: Path, planted: str
) -> None:
    (copy_of_source / "atp" / "numeric" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert len(rounding_findings(copy_of_source)) == 1


def test_a_float_type_hint_or_check_is_not_a_finding(copy_of_source: Path) -> None:
    planted = (
        "def f(x: float) -> float | None:\n"
        "    return x if isinstance(x, float) else None\n"
        "def g(x, y):\n"
        "    return x / y\n"
    )
    (copy_of_source / "atp" / "numeric" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert rounding_findings(copy_of_source) == []


@pytest.mark.parametrize(
    "planted",
    [
        "from pydantic import BaseModel\nclass T(BaseModel):\n    x: int\n",
        "import pydantic\nclass T(pydantic.RootModel[int]):\n    pass\n",
        "from pydantic import validate_call\n",
        "from pydantic.dataclasses import dataclass\n",
        "from pydantic import TypeAdapter\n",
        "from pydantic import dataclasses\n@dataclasses.dataclass\nclass T:\n    x: int\n",
        "import pydantic\n@pydantic.dataclasses.dataclass\nclass T:\n    x: int\n",
        "import pydantic\nT = pydantic.create_model('T', x=(int, ...))\n",
        "from pydantic import create_model\n",
        "from pydantic import BeforeValidator\n",
        "from pydantic.functional_validators import BeforeValidator\n",
        "from pydantic_core import SchemaValidator\n",
        "import pydantic_core\n",
        "def f(module):\n    return module.create_model('T')\n",
        "from atp.contracts._model import BaseModel\nclass T(BaseModel):\n    x: int\n",
        "import importlib\nm = importlib.import_module('pydantic')\n",
        "from importlib import import_module as load\nm = load('pydantic.dataclasses')\n",
        "import importlib\nm = importlib.import_module(name='pydantic')\n",
        "m = __import__(name='pydantic_core')\n",
        "import pkgutil\nm = pkgutil.resolve_name('pydantic:BaseModel')\n",
        "import sys\nm = sys.modules['pydantic']\n",
        "import pydoc\nm = pydoc.locate('pydantic.BaseModel')\n",
    ],
)
def test_the_pydantic_scanner_finds_planted_samples(
    copy_of_source: Path, planted: str
) -> None:
    (copy_of_source / "atp" / "numeric" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert pydantic_findings(copy_of_source)


def test_the_listed_pydantic_names_are_not_findings(copy_of_source: Path) -> None:
    planted = (
        "from pydantic import AfterValidator, Field, ValidationError, ValidationInfo\n"
        "from pydantic import field_validator\n"
    )
    (copy_of_source / "atp" / "numeric" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert pydantic_findings(copy_of_source) == []


def test_integer_division_is_allowed_only_in_the_rounding_module(
    copy_of_source: Path,
) -> None:
    rounding = copy_of_source / "atp" / "numeric" / "_rounding.py"
    assert "divmod" in rounding.read_text(encoding="utf-8")
    assert rounding_findings(copy_of_source) == []
    (copy_of_source / "atp" / "numeric" / "_other.py").write_text(
        rounding.read_text(encoding="utf-8"), encoding="utf-8"
    )
    assert rounding_findings(copy_of_source)


def test_the_archive_divides_times_only_by_the_length_of_a_day() -> None:
    assert DAY_DIVISION_MODULE in INTEGER_DIVISION_ALLOWED
    assert day_division_findings(SOURCE_ROOT) == []


@pytest.mark.parametrize(
    "planted",
    [
        "x = 7 // 2\n",
        "x = 7 % DAY\n",
        "x = 7\nx //= 3\n",
        "x = 7\nx %= DAY\n",
        "x = divmod(7, 2)\n",
        "x = divmod(7, b=DAY_NS)\n",
        "f = divmod\nx = f(7, DAY_NS)\n",
        "import builtins\nf = builtins.divmod\n",
        "import operator\nx = operator.floordiv(7, DAY_NS)\n",
        "import operator as op\nx = op.mod(7, DAY_NS)\n",
        "from operator import ifloordiv as f\nx = f(7, DAY_NS)\n",
        "x = context.divide_int(7, DAY_NS)\n",
        "DAY_NS = 7\n",
        "del DAY_NS\n",
        "def f(DAY_NS: int) -> int:\n    return 7 // DAY_NS\n",
        "for DAY_NS in (7,):\n    pass\n",
        "from os import sep as DAY_NS\n",
        "def DAY_NS() -> None:\n    pass\n",
        "try:\n    pass\nexcept ValueError as DAY_NS:\n    pass\n",
        "match {}:\n    case {**DAY_NS}:\n        pass\n",
        "def f[DAY_NS]() -> None:\n    pass\n",
        "def f[**DAY_NS]() -> None:\n    pass\n",
        "def f[*DAY_NS]() -> None:\n    pass\n",
        'globals()["DAY_NS"] = 7\n',
        "g = globals\n",
        "f = setattr\n",
        "f = delattr\n",
        'import sys\nsetattr(sys.modules[__name__], "DAY_NS", 7)\n',
        "import builtins\nf = builtins.exec\n",
        "import sys\nm = sys.modules[__spec__.name]\n",
        "m = __name__\n",
        "d = ValueError.__dict__\n",
        "from atp.marketdata._contracts import *  # noqa: F403\n",
        "x = 7 >> 1\n",
        "x = 7\nx <<= 1\n",
        "x = int(7 / 2)\n",
        "import operator\nf = operator.methodcaller('__floordiv__', 7)\n",
        "import operator\nf = operator.attrgetter('__floordiv__')\n",
        "import pkgutil\nf = pkgutil.resolve_name('operator:floordiv')\n",
        "import pydoc\nf = pydoc.locate('operator.floordiv')\n",
        "import runpy\n",
        "import importlib.util\n",
        "from operator import attrgetter\n",
        "f = '__floordiv__'\n",
        "f = 'operator.floordiv'\n",
        "f = 'operator:mod'\n",
        "f = 'divmod'\n",
        "f = '__dict__'\n",
        "import pkgutil\n",
        "import pydoc\n",
        "import sys\n",
        "import builtins\n",
    ],
)
def test_the_day_division_scanner_finds_planted_samples(
    copy_of_source: Path, planted: str
) -> None:
    path = copy_of_source / Path(*DAY_DIVISION_MODULE.split(".")).with_suffix(".py")
    path.write_text(path.read_text(encoding="utf-8") + planted, encoding="utf-8")
    assert day_division_findings(copy_of_source)


@pytest.mark.parametrize(
    "planted",
    [
        "from atp.marketdata import _archive\n_archive.DAY_NS = 7\n",
        "from atp.marketdata import _archive\ndel _archive.DAY_NS\n",
        'from atp.marketdata import _archive\nsetattr(_archive, "DAY_NS", 7)\n',
        'from atp.marketdata import _archive\n_archive.__dict__["DAY_NS"] = 7\n',
        "from atp.marketdata import _archive\nvars(_archive).update(DAY_NS=7)\n",
        'NAME = "DAY" "_NS"\n',
        '__all__ = list("DAY_NS")\n',
    ],
)
def test_the_day_division_scanner_finds_a_binding_from_another_module(
    copy_of_source: Path, planted: str
) -> None:
    (copy_of_source / "atp" / "quant" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert day_division_findings(copy_of_source)


def test_the_day_division_scanner_allows_a_day_s_length_in_all(
    copy_of_source: Path,
) -> None:
    exported = copy_of_source / "atp" / "marketdata" / "__init__.py"
    assert '    "DAY_NS",\n' in exported.read_text(encoding="utf-8")
    assert day_division_findings(copy_of_source) == []
    (copy_of_source / "atp" / "quant" / "planted.py").write_text(
        '__all__ = ["DAY_NS"]\n__all__ += ("DAY_NS",)\n', encoding="utf-8"
    )
    assert day_division_findings(copy_of_source) == []


def test_the_day_division_scanner_allows_division_by_a_day(
    copy_of_source: Path,
) -> None:
    path = copy_of_source / Path(*DAY_DIVISION_MODULE.split(".")).with_suffix(".py")
    planted = "x = divmod(7, DAY_NS)\ny = 7 // DAY_NS\nz = 7\nz %= DAY_NS\n"
    path.write_text(path.read_text(encoding="utf-8") + planted, encoding="utf-8")
    assert day_division_findings(copy_of_source) == []


def test_the_day_division_scanner_requires_a_day_s_length(copy_of_source: Path) -> None:
    path = copy_of_source / Path(*DAY_DIVISION_MODULE.split(".")).with_suffix(".py")
    text = path.read_text(encoding="utf-8")
    definition = f"{DAY_DIVISOR}: Final = 86_400_000_000_000\n"
    assert text.count(definition) == 1
    hour = f"{DAY_DIVISOR}: Final = 3_600_000_000_000\n"
    path.write_text(text.replace(definition, hour), encoding="utf-8")
    assert day_division_findings(copy_of_source)


def test_a_float_conversion_is_found_inside_atp_numeric_too(
    copy_of_source: Path,
) -> None:
    planted = "from decimal import Decimal\nx = Decimal.from_float(0.5)\n"
    (copy_of_source / "atp" / "numeric" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert [
        finding
        for finding in decimal_findings(copy_of_source)
        if "from_float" in finding
    ]


@pytest.mark.parametrize(
    ("module", "planted"),
    [
        ("numeric", "from atp.contracts import Outcome\n"),
        ("numeric", "import atp.contracts\n"),
        ("contracts", "from atp.config import x\n"),
        ("contracts", "from atp.numeric._context import PRECISION\n"),
        ("contracts", "from atp.numeric import _context\n"),
        ("contracts", "from atp.numeric import _amount\nx = _amount.amount('1')\n"),
        ("contracts", "from ..numeric import _context\n"),
        ("numeric", "from atp import contracts\n"),
        ("numeric", "from .. import contracts\n"),
        ("numeric", "import atp\nx = atp.contracts.Outcome\n"),
        ("numeric", "import atp.numeric\nx = atp.contracts.Outcome\n"),
        ("numeric", "import atp as platform\nx = platform.contracts.Outcome\n"),
        ("contracts", "import atp\nx = atp.numeric._context.PRECISION\n"),
        ("contracts", "from atp import config\n"),
        # The command-line module imports only atp.config, and no module imports it.
        ("cli", "from atp.contracts import Contract\n"),
        ("cli", "from atp.numeric import amount\n"),
        ("config", "from atp.cli import main\n"),
        ("config", "from atp import cli\n"),
        ("contracts", "import atp.cli\n"),
        ("numeric", "from atp.config import load_configuration\n"),
        ("exchange", "from atp.health import ClockMonitor\n"),
        ("quant", "from atp.exchange import RateLimit\n"),
        ("numeric", "import importlib\nm = importlib.import_module('atp.contracts')\n"),
        (
            "numeric",
            "from importlib import import_module as load\nm = load('atp.contracts')\n",
        ),
        (
            "numeric",
            "import importlib\nm = importlib.import_module(name='atp.contracts')\n",
        ),
        ("config", "m = __import__(name='atp.marketdata')\n"),
        (
            "config",
            "import pkgutil\nm = pkgutil.resolve_name('atp.marketdata:Trade')\n",
        ),
        ("config", "import pydoc\nm = pydoc.locate('atp.storage.Database')\n"),
        ("config", "import sys\nm = sys.modules['atp.storage']\n"),
        ("config", "import runpy\nrunpy.run_module('atp.marketdata')\n"),
        (
            "config",
            "import importlib.util\ns = importlib.util.find_spec('atp.marketdata')\n",
        ),
    ],
)
def test_the_import_scanner_finds_planted_samples(
    copy_of_source: Path, module: str, planted: str
) -> None:
    (copy_of_source / "atp" / module / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert len(import_findings(copy_of_source)) == 1


def test_an_allowed_import_from_the_package_root_is_not_a_finding(
    copy_of_source: Path,
) -> None:
    planted = (
        "import atp\n"
        "import atp.numeric\n"
        "from atp import numeric\n"
        "from .. import numeric as n\n"
        "from . import _model\n"
        "x = atp.__path__\n"
        "y = atp.numeric.amount\n"
        "z = atp.contracts._model\n"
    )
    (copy_of_source / "atp" / "contracts" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert import_findings(copy_of_source) == []


def test_a_relative_import_is_resolved(copy_of_source: Path) -> None:
    planted = "from ..contracts import Outcome\n"
    (copy_of_source / "atp" / "numeric" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert len(import_findings(copy_of_source)) == 1


@pytest.mark.parametrize(
    "planted",
    [
        "from atp.numeric import amount\n",
        "import atp.numeric\n",
        "from atp import numeric\n",
        "from .. import numeric\n",
        "from ..numeric import divide\n",
        "import atp\nx = atp.numeric.amount\n",
        "import importlib\nm = importlib.import_module('atp.numeric')\n",
        # Through another of the platform's modules, or a module that reaches any.
        "from atp.quant._spread import amount as _a\nX = _a(int(2.5 * 100))\n",
        "from atp.quant import _slippage\nx = _slippage.divide\n",
        "import atp.quant._slippage\nx = atp.quant._slippage.divide\n",
        "import atp.quant\nx = atp.quant._spread.amount(3)\n",
        "import sys\nx = sys.modules['atp.numeric'].amount(int(1.5))\n",
        "from . import _common\n",
        "import itertools\n",
        "from atp.marketdata import *\n",
        "from atp.quant._common import unsigned\n",
        "from atp.quant._spread import amount\n",
        # A contract that holds an amount, built from a float's text.
        (
            "import json\nfrom atp.quant._contracts import DepthMetrics\n"
            "x = DepthMetrics.from_json(json.dumps({'band': repr(0.1)}))\n"
        ),
        "def f(d):\n    return d.item.from_json(repr(0.1))\n",
        "def f(d):\n    return d.item.model_copy()\n",
        # The platform's names used beyond their list.
        "x = OhlcvBar(open=0.1)\n",
        "from atp.marketdata import OhlcvBar as Bar\nx = Bar(open=0.1)\n",
        "x = OhlcvBar.model_fields\n",
        "x = OhlcvBar.CLOSE\n",
        "x = IndicatorKind._missing_\n",
        "x = [OhlcvBar]\n",
        "def f(x: list[g(OhlcvBar)]) -> None:\n    return None\n",
        # An object reached by a name computed at run time.
        "x = bar_end_ns.__globals__\n",
        "x = __import__('atp.numeric')\n",
        "x = getattr(RefusalCause, 'mro')\n",
        "x = vars(math)\n",
        "x = eval('1')\n",
    ],
)
def test_the_float_isolation_scanner_finds_planted_samples(
    copy_of_source: Path, planted: str
) -> None:
    module = copy_of_source / "atp" / "quant" / "_indicators.py"
    assert float_isolation_findings(copy_of_source) == []
    module.write_text(module.read_text(encoding="utf-8") + planted, encoding="utf-8")
    assert float_isolation_findings(copy_of_source)


def test_a_float_module_s_allowed_uses_are_not_findings(copy_of_source: Path) -> None:
    planted = (
        "from ._common import calculation_id as digest\n"
        "from atp.marketdata import OhlcvBar as Bar\n"
        "def f(x: Bar, y: Sequence[Validated[Bar]]) -> Bar | None:\n"
        "    z: list[Bar] = []\n"
        "    if isinstance(x, (Bar, Validated)) or type(x) is Bar or z:\n"
        "        raise CalculationRefused(RefusalCause.UNDEFINED, digest('a', '1', [], []))\n"
        "    return None\n"
    )
    module = copy_of_source / "atp" / "quant" / "_indicators.py"
    module.write_text(module.read_text(encoding="utf-8") + planted, encoding="utf-8")
    assert float_isolation_findings(copy_of_source) == []


@pytest.mark.parametrize(
    "planted",
    [
        "def f(o):\n    return o._kind\n",
        "def f(o):\n    return getattr(o, '_kind')\n",
        "def f(o):\n    match o:\n        case object(_kind=k):\n            return k\n",
    ],
)
def test_the_private_member_scanner_finds_planted_samples(
    tmp_path: Path, planted: str
) -> None:
    (tmp_path / "planted.py").write_text(planted, encoding="utf-8")
    assert len(private_outcome_findings([tmp_path], frozenset({"_kind"}))) == 1


@pytest.mark.parametrize(
    "method",
    [
        "model_validate",
        "model_validate_json",
        "model_validate_strings",
        "model_construct",
        "model_copy",
        "validate_python",
        "validate_json",
        "validate_strings",
        "construct",
        "parse_obj",
        "parse_raw",
        "parse_file",
        "from_orm",
        "__pydantic_validator__",
        "validate_assignment",
    ],
)
def test_the_raw_validation_scanner_finds_planted_samples(
    copy_of_source: Path, method: str
) -> None:
    planted = f"def f(model, data):\n    return model.{method}(data)\n"
    (copy_of_source / "atp" / "numeric" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert len(raw_validation_findings(copy_of_source)) == 1


@pytest.mark.parametrize(
    "planted",
    [
        "from atp.marketdata import Validated\n\nx = Validated(1, 2, creator=3)\n",
        "from atp.marketdata import Validated as V\n\nx = V(1, 2, creator=3)\n",
        "import atp.marketdata\n\nx = atp.marketdata.Validated(1, 2, creator=3)\n",
        "from atp.marketdata import Validated\n\nx = object.__new__(Validated)\n",
        "from atp.marketdata import Validated\n\nclass Mine(Validated):\n    pass\n",
        "from atp.marketdata._validation import _CREATOR\n",
        "x = _CREATOR\n",
        "import atp.marketdata._validation as v\n\nx = v._CREATOR\n",
        "import atp.marketdata._validation as v\n\nx = getattr(v, '_CREATOR')\n",
    ],
)
def test_the_validated_data_scanner_finds_planted_samples(
    copy_of_source: Path, planted: str
) -> None:
    (copy_of_source / "atp" / "numeric" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert len(validated_findings(copy_of_source)) == 1


def test_a_type_use_of_validated_data_is_not_a_finding(copy_of_source: Path) -> None:
    planted = (
        "from atp.marketdata import Validated\n\n"
        "def f(v: Validated[object]) -> bool:\n    return isinstance(v, Validated)\n"
    )
    (copy_of_source / "atp" / "numeric" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert validated_findings(copy_of_source) == []


def test_a_copy_with_update_is_found(copy_of_source: Path) -> None:
    planted = "def f(model):\n    return model.copy(update={'a': 1})\n"
    (copy_of_source / "atp" / "numeric" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert len(raw_validation_findings(copy_of_source)) == 1


@pytest.mark.parametrize(
    "planted",
    [
        "import ccxt\n",
        "import ccxt.async_support as exchanges\n",
        "from ccxt import okx\n",
        "from ccxt.pro import okx\n",
        "import importlib\nm = importlib.import_module('ccxt')\n",
    ],
)
def test_the_ccxt_scanner_finds_planted_samples(
    copy_of_source: Path, planted: str
) -> None:
    (copy_of_source / "atp" / "marketdata" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert len(ccxt_findings(copy_of_source)) == 1


def test_ccxt_inside_atp_exchange_is_not_a_finding(copy_of_source: Path) -> None:
    planted = "import ccxt\nfrom ccxt.pro import okx\n"
    (copy_of_source / "atp" / "exchange" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert ccxt_findings(copy_of_source) == []


@pytest.mark.parametrize(
    "planted",
    [
        "def f(e):\n    return e.configure(apiKey='x')\n",
        "x = {'secret': 'y'}\n",
        "def f(e):\n    e.password = 'y'\n",
        "def f(e):\n    e.uid: str = 'y'\n",
        "def f(c):\n    c['login'] = 'y'\n",
        "def f(e):\n    setattr(e, 'privateKey', 'y')\n",
        "def f(e, k):\n    e.apiKey, e.timeout = k, 5\n",
        "def f(e, k):\n    [e.secret] = [k]\n",
        "def f(e, k):\n    *e.accountId, e.timeout = k\n",
        "def f(e, k):\n    e.token += k\n",
        "def f(e, k):\n    (e.timeout, (e.walletAddress, e.verbose)) = (5, k)\n",
        "def f(e, keys):\n    for e.apiKey in keys:\n        pass\n",
        "async def f(e, keys):\n    async for e.password in keys:\n        pass\n",
        "def f(e, k):\n    with k() as e.secret:\n        pass\n",
        "async def f(e, k):\n    async with k() as (e.login, e.timeout):\n        pass\n",
        "def f(e, keys):\n    return [None for e.uid in keys]\n",
    ],
)
def test_the_credential_scanner_finds_planted_samples(
    copy_of_source: Path, planted: str
) -> None:
    (copy_of_source / "atp" / "exchange" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert len(credential_findings(copy_of_source)) == 1


def test_other_names_given_in_atp_exchange_are_not_findings(
    copy_of_source: Path,
) -> None:
    planted = (
        "def f(e, k):\n"
        "    e.timeout, e.rateLimit = 5, k\n"
        "    [e.verbose] = [False]\n"
        "    apiKey = k\n"
        "    return e.configure(timeout=5)\n"
    )
    (copy_of_source / "atp" / "exchange" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert credential_findings(copy_of_source) == []


def test_a_credential_name_outside_atp_exchange_is_not_a_finding(
    copy_of_source: Path,
) -> None:
    planted = "x = {'password': 'y'}\n"
    (copy_of_source / "atp" / "config" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert credential_findings(copy_of_source) == []


@pytest.mark.parametrize(
    "planted",
    [
        "def f(c):\n    return c.get(verify=False)\n",
        "def f(c):\n    return c.get(ssl=0)\n",
        "x = {'verify': False}\n",
        "def f(context):\n    context.check_hostname = False\n",
        "def f(options):\n    options['verify_ssl'] = False\n",
        "def f(e):\n    setattr(e, 'verify', False)\n",
        "import ssl\nx = ssl.CERT_NONE\n",
        "x = CERT_NONE\n",
        "from ssl import CERT_NONE\n",
        "import ssl\nc = ssl._create_unverified_context()\n",
        "import os\nos.environ['PYTHONHTTPSVERIFY'] = '0'\n",
        "x = {'validateServerSsl': False}\n",
        "def f(e):\n    e.ssl_context = False\n",
        "import ssl\nc = ssl._create_stdlib_context()\n",
        "def f(c):\n    c.verify, c.timeout = False, 5\n",
        "def f(c):\n    [c.timeout, c.verify] = [5, 0]\n",
        "def f(c):\n    verify = False\n    return c.get(verify=verify)\n",
        "def f(c):\n    ssl: bool = False\n    return c.get(ssl=ssl)\n",
        "def f(c):\n    return c.get(x=(verify := False))\n",
        "def f(c, url, verify=False):\n    return c.get(url, verify=verify)\n",
        "def f(c, ssl=0, /):\n    return c.get(ssl=ssl)\n",
        "def f(c, a):\n    *a.rest, c.verify = 0, False\n",
        "async def f(c, *, check_hostname=False):\n    return c\n",
        "g = lambda c, verify_ssl=False: c\n",
        "def f(c):\n    return c.get(verify='')\n",
        "def f(c):\n    return c.get(check_hostname=0.0)\n",
        "import urllib3\np = urllib3.PoolManager(cert_reqs='NONE')\n",
        "import ssl\nc = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)\n",
        "import ssl\nc = ssl.SSLContext()\n",
        "import ssl\nc = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)\n",
        "from ssl import SSLContext\nc = SSLContext(protocol=2)\n",
    ],
)
def test_the_tls_scanner_finds_planted_samples(
    copy_of_source: Path, planted: str
) -> None:
    (copy_of_source / "atp" / "exchange" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert tls_findings(copy_of_source)


def test_tls_verification_left_on_is_not_a_finding(copy_of_source: Path) -> None:
    planted = (
        "def f(c, context, verify=True, *, ssl_context=None):\n"
        "    c.get(verify=True)\n"
        "    c.get(ssl=None)\n"
        "    c.get(ssl=context)\n"
        "    context.check_hostname = True\n"
        "    c.verify, c.timeout = True, 0\n"
        "    c.verify, c.timeout = False, 5, 6\n"
        "    timeout = False\n"
        "    validateServerSsl = context\n"
        "    ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)\n"
        "    SSLContext(protocol=PROTOCOL_TLS_CLIENT)\n"
        "    c.get(verify='ca-bundle.pem', cert_reqs='CERT_REQUIRED')\n"
        "    return {'verify': True, 'name': 'CERT_NONE is never used'}\n"
    )
    (copy_of_source / "atp" / "exchange" / "planted.py").write_text(
        planted, encoding="utf-8"
    )
    assert tls_findings(copy_of_source) == []
