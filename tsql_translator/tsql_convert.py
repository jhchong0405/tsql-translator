"""Conversion owner of the T-SQL translator.

One table decides each conversion of a value: the key is (source type, target type, target engine, mode, syntax
class), and the entry (``Conversion``) names the recipe that lowers it and what that recipe guarantees. A conversion
that the table does not certify (``lookup`` gives None) is refused loudly by its caller, never left to the native
CAST of the target.

The table is data. ``CONVERSIONS`` holds the entries of the generated file ``tsql_convert_allow.py``. ``allow_text``
writes that file and
``load_allow`` reads it back (as data: the file is parsed, never run); both read the field order ``FIELDS`` of this
module, so the generator, the seed and the loader cannot disagree on the format. At import the module loads the file
once; when the file is missing or malformed, ``CONVERSIONS`` stays empty (every conversion is uncertified) and
``ALLOW_PROBLEM`` says why.

Keys (``type_key``): a T-SQL type in lower case with its parameters and no blanks ("int", "tinyint",
"decimal(10,2)", "varchar(max)", "datetime2(3)", "datetimeoffset(7)", "uniqueidentifier"; "real" for float(1) to
float(24)), or its family, the name without parameters ("decimal", "varchar", "datetime2"), which matches every
parameter. ``lookup`` tries the exact source and target first, then the families; a recipe whose result depends on
the parameters (a narrower or a wider decimal, a text length) reads them itself when it lowers the value.

Modes are "read" and "write", or ``ANY`` for both. The syntax classes (``SYNTAXES``):

* "cast": CAST, and CONVERT without a style (an invalid value raises).
* "try_cast": TRY_CAST, and TRY_CONVERT without a style (an invalid value gives NULL).
* "assign": the conversion of a written value to its column at the conversion point (INSERT, UPDATE, MERGE).
* "edge": the conversion of a set-operation operand or of a VALUES row to the type of its set-operation node.
* "branch": the conversion of a CASE, IIF, and the X14
  number owner (``tsql_expr._owner_number``, ``x14_text_operand``) in "arithmetic"; "result" and "first" still fall
  back to a "branch" entry of the table.

The implicit edges of the edge pass have one class each (``EDGE_CONTEXTS``):
"compare" (a comparison), "case_compare" (the subject and a WHEN value of a simple CASE), "in_list" (the value and
an item of IN (..)), "in_query" (IN (subquery), ANY, ALL, SOME), "between" (the value and a bound: two compare
edges), "result" (a result of CASE, IIF, CHOOSE, COALESCE, GREATEST, LEAST), "first" (the second argument of
ISNULL, the default of LAG and LEAD: the type of the first one wins), "nullif" (the compare of NULLIF), "arithmetic"
(an operand of an arithmetic operator), "argument" (a function argument), "like" (an operand of LIKE) and "values"
(a VALUES row); a set-operation operand keeps "edge".

A lookup of a class falls back to the classes of ``SYNTAX_FALLBACK``: "assign", "edge", "branch" and the edge
contexts fall back to the "cast" entry of the same pair ("result" and "first" through "branch", "values" through
"edge" first): SQL Server's implicit conversion of a value is its CAST unless an entry of the class itself says
otherwise. The implicit forms were measured against the explicit CAST of each context on SQL
Server 2022 (decision f: each implicit cell of the read-CAST matrix with its operands CAST to the type of the edge):
every result, first, set-operation, VALUES, arithmetic, argument and LIKE context gives the CAST; a comparison
context gives it too except a text next to a tinyint or smallint (read as an int) and a text next to a time,
datetime2 or datetimeoffset (read with 7 fraction digits), which ``tsql_edges.compare_required`` converts so, and
the date and number pairs that the edge pass compares natively (date with datetime, int with smallmoney). So every
context keeps its fallback.

Shapes (``SHAPES``): an entry certifies the conversion for one source shape, "literal", "column" or "expression",
or for every shape, ``SHAPE_ANY``. A
lookup with a shape tries the entries of that shape first, then the ``SHAPE_ANY`` entries. The key of an entry of
``SHAPE_ANY`` is its five fields (source, target type, engine, mode, syntax class); an entry of a named shape adds the
shape (``entry_key``). ``param_domain`` names the parameters of the source and the target that the entry certifies
("" for the parameters of its key: those of an exact key, every parameter of a family key); the generator of the
matrix writes it (``param_domain_text``) and ``lookup`` enforces it (``param_admits``; a lookup goes on to the next
entry when an entry does not admit the parameters, so a parameter that no entry admits refuses). The parameters are classes in which a recipe behaves the
same (``param_class``): a text length "short" (shorter than the longest text of the source), "holds", "wide" (over
the Oracle bound) or "max", "n" for a source text; a decimal by its precision band and a scale of 0 or more; the
fraction digits 0, 1-6 or 7. An entry certifies the classes of its measured cells only, and the (source class,
target class) pairs of its measured cells only: when the pairs are not every combination of the classes of the two
sides, the clause ``pair=<source class>/<target class>|..`` names them. The grammar (``PARAM_AXES``,
``CLASS_AXES``, ``parse_param_domain``): clauses ``<source|target>.<lclass|dclass|fclass>=<class>|<class>..``, the
clause ``pair=<class>/<class>|..``
``<source|target>.<length|precision|scale|digits>=<v>|<v>..`` (a value an integer or max), joined by "; ";
``load_allow`` refuses a file with a clause outside it.

The recipe ``RECIPE_NATIVE`` keeps the native CAST of the target (certified equal to SQL Server by its evidence);
``RECIPE_REFUSE`` refuses the conversion (SQL Server rejects it, or it is measured different). Every other recipe
name is a lowering that the conversion owner of ``tsql_expr`` (``lower_cast``) maps to its function (``LOWERINGS``):
the X rule functions of the casts, and ``RECIPE_DATE`` for the D rules of ``tsql_dates`` (the owner checks that a D
rule takes the cast before it leaves it to that rule). ``RECIPE_LATER`` is an "assign" entry only: the conversion
point writes no CAST, and the write rule of P12 that decides the value converts it (X15: a number into a bit column).

Readers of the table: ``tsql_expr.lower_cast`` for every CAST, TRY_CAST, CONVERT and
TRY_CONVERT of P9 (the T-SQL casts and the casts of the conversion point), and ``tsql_expr.assign_needs_cast`` /
``assign_converts`` for the conversion point (``_typed_cast_needed``, ``_may_convert``): a written value gets
``CAST(value AS <column type>)`` unless its "assign" entry is ``RECIPE_NATIVE`` or ``RECIPE_LATER``.

The seed (``seed_conversions``, written by ``python tsql_convert.py --seed``): the recipe that the X and D rules
gave each pair of the census, ``RECIPE_REFUSE`` for the pairs that SQL Server rejects (Msg 529), no
entry for a pair that SQL Server converts and no rule translates, and the "assign" entries of the conversion point.
Its evidence ids: the write-matrix cells of a measurement (``--matrix``; PASS on that engine) and the census cell
"J2:<source>-><target>". The read-CAST matrix measurement replaces it
(``tools/tsql_read_cast_matrix.py --allowlist``, which reads the recipes of ``seed_conversions``).
"""

import ast
import re
from dataclasses import dataclass
from pathlib import Path

TARGETS = ("oracle", "postgres")
MODES = ("read", "write")
ANY = "*"
EDGE_CONTEXTS = ("compare", "case_compare", "in_list", "in_query", "between", "result", "first", "nullif",
                 "arithmetic", "argument", "like", "edge", "values")
SYNTAXES = ("cast", "try_cast", "assign", "edge", "branch") + tuple(c for c in EDGE_CONTEXTS if c != "edge")
SYNTAX_FALLBACK = {"cast": ("cast",), "try_cast": ("try_cast",), "assign": ("assign", "cast"),
                   "edge": ("edge", "cast"), "branch": ("branch", "cast"),
                   "compare": ("compare", "cast"), "case_compare": ("case_compare", "cast"),
                   "in_list": ("in_list", "cast"), "in_query": ("in_query", "cast"), "between": ("between", "cast"),
                   "result": ("result", "branch", "cast"), "first": ("first", "branch", "cast"),
                   "nullif": ("nullif", "cast"), "arithmetic": ("arithmetic", "cast"),
                   "argument": ("argument", "cast"), "like": ("like", "cast"), "values": ("values", "edge", "cast")}
SHAPE_ANY = "value"
SHAPES = (SHAPE_ANY, "literal", "column", "expression")
FAILURES = ("raise", "null", "refuse", "none")
RECIPE_NATIVE = "native"
RECIPE_REFUSE = "refuse"
RECIPE_LATER = "later"
RECIPE_DATE = "date"
LOWERINGS = ("x05_cast_int", "x07_cast_text_int", "x08_try_cast", "x17_cast_bit", "x09_cast_text", "x24_cast_uuid",
             "x00_float_cast", "x00_money_cast", "x00_decimal_cast", RECIPE_DATE)
RECIPES = (RECIPE_NATIVE, RECIPE_REFUSE, RECIPE_LATER) + LOWERINGS
FIELDS = ("source", "target_type", "engine", "mode", "syntax", "recipe", "domain", "validation", "rounding",
          "bounds", "failure", "copies", "evidence", "shape", "param_domain")
TEXT_FIELDS = ("source", "target_type", "engine", "mode", "syntax", "recipe", "domain", "validation", "rounding",
               "bounds", "failure", "shape", "param_domain")
ALLOW_FORMAT = 2
FORMAT_FIELDS = {1: FIELDS[:13], 2: FIELDS}
FIELD_DEFAULTS = {"shape": SHAPE_ANY, "param_domain": ""}
ALLOW_PATH = Path(__file__).resolve().with_name("tsql_convert_allow.py")
ALLOW_NAMES = ("FORMAT", "GENERATED_BY", "MEASUREMENT", "FIELDS", "ENTRIES")
ALLOW_DOC = ("Conversion allowlist of the T-SQL translator: generated data, read by ``tsql_convert.load_allow``.\n\n"
             "Written by ``tsql_convert.allow_text`` (``tools/tsql_read_cast_matrix.py --allowlist`` after a read-CAST "
             "matrix\nmeasurement). Change it through the matrix and the "
             "generator, not by hand:\nthe loader reads the five names below as data and never runs the file.\n")


@dataclass(frozen=True)
class Conversion:
    """One certified conversion (one entry of the table).

    ``source``      the source type key (``type_key``) or family.
    ``target_type`` the target type key or family (the T-SQL type the value is converted to).
    ``engine``      the target engine: "oracle" or "postgres".
    ``mode``        "read", "write" or ``ANY``.
    ``syntax``      the syntax class (``SYNTAXES``).
    ``recipe``      the name of the lowering (``RECIPE_NATIVE``, ``RECIPE_REFUSE`` or a lowering of ``tsql_expr``).
    ``domain``      the input domain that the recipe accepts (for a text source: the SQL Server grammar it checks).
    ``validation``  how the recipe checks a value against the domain before it converts it.
    ``rounding``    how the recipe rounds (half away from zero, truncation, the 1/300 s grid ..), "" when exact.
    ``bounds``      the range that the recipe checks after rounding (tinyint, money ..), "" when the target type
                    holds every converted value.
    ``failure``     what an invalid value gives (``FAILURES``): "raise" (an error, as SQL Server raises), "null"
                    (NULL, the TRY forms), "refuse" (the translation is refused), "none" (no value is invalid).
    ``copies``      how many times the lowered SQL evaluates its input (more than 1 needs ``tsql_expr.once_value``
                    for a random or a sequence value).
    ``evidence``    the matrix cell ids that certify the entry.
    ``shape``       the source shape that the entry certifies (``SHAPES``), ``SHAPE_ANY`` for every shape.
    ``param_domain`` the parameters that the entry certifies, "" for the parameters of its key.
    """
    source: str
    target_type: str
    engine: str
    mode: str
    syntax: str
    recipe: str
    domain: str = ""
    validation: str = ""
    rounding: str = ""
    bounds: str = ""
    failure: str = "raise"
    copies: int = 1
    evidence: tuple = ()
    shape: str = SHAPE_ANY
    param_domain: str = ""

    @property
    def key(self):
        return entry_key(self.source, self.target_type, self.engine, self.mode, self.syntax, self.shape)

    @property
    def context(self):
        return self.mode, self.syntax

    def row(self):
        """The entry as a tuple in ``FIELDS`` order (the form of the generated file)."""
        return tuple(getattr(self, name) for name in FIELDS)


def entry_key(source, target_type, engine, mode, syntax, shape=SHAPE_ANY):
    """The key of an entry in the table: the five fields, and the shape when it is not ``SHAPE_ANY``."""
    key = (source, target_type, engine, mode, syntax)
    return key if shape == SHAPE_ANY else key + (shape,)


PARAM_AXES = {"varchar": ("length",), "nvarchar": ("length",), "char": ("length",), "nchar": ("length",),
              "decimal": ("precision", "scale"), "datetime2": ("digits",), "time": ("digits",),
              "datetimeoffset": ("digits",)}
CLASS_AXES = {"varchar": "lclass", "nvarchar": "lclass", "char": "lclass", "nchar": "lclass", "decimal": "dclass",
              "datetime2": "fclass", "time": "fclass", "datetimeoffset": "fclass"}
PARAM_CLAUSE = re.compile(r"^(source|target)\.(length|precision|scale|digits)=((?:\d+|max)(?:\|(?:\d+|max))*)$")
CLASS_CLAUSE = re.compile(r"^(source|target)\.(lclass|dclass|fclass)=([a-z0-9_]+(?:\|[a-z0-9_]+)*)$")
PAIR_CLAUSE = re.compile(r"^pair=([a-z0-9_]+/[a-z0-9_]+(?:\|[a-z0-9_]+/[a-z0-9_]+)*)$")
TEXT_BOUND = {"varchar": 4000, "nvarchar": 4000, "char": 2000, "nchar": 2000}
DECIMAL_BANDS = ((1, 9), (10, 18), (19, 28), (29, 38))
TEXT_SIZE = {"tinyint": 3, "smallint": 6, "int": 11, "bigint": 20, "bit": 1, "money": 21, "smallmoney": 12,
             "float": 24, "real": 24, "date": 10, "datetime": 19, "smalldatetime": 19, "uniqueidentifier": 36}


def key_params(key):
    """{axis: value} of the parameters of a type key ("decimal(7,2)" -> precision 7, scale 2; "varchar(max)" ->
    length "max"); {} for a family key or a type without parameters."""
    family, _, rest = (key or "").partition("(")
    if not rest:
        return {}
    values = rest[:-1].split(",")
    return {axis: (value if value == "max" else int(value))
            for axis, value in zip(PARAM_AXES.get(family, ()), values) if value}


def text_size(key):
    """The length of the longest SQL Server text of a value of the type key ``key`` (CAST to varchar(max): the edge
    values of the read-CAST matrix): the length of a text type ("max": no bound), the digits of a decimal with its
    sign, point and leading 0, the text of a date or time type with its fraction and offset; 8000 for a type that
    this table does not know (every length is shorter)."""
    family = type_family(key)
    params = key_params(key)
    if family in TEXT_BOUND:
        length = params.get("length")
        return float("inf") if length in (None, "max") else length
    if family == "decimal":
        return params.get("precision", 18) + 3
    if family in ("time", "datetime2", "datetimeoffset"):
        digits = params.get("digits", 7)
        clock = 8 + (digits + 1 if digits else 0)
        return clock + {"time": 0, "datetime2": 11, "datetimeoffset": 18}[family]
    return TEXT_SIZE.get(family, 8000)


def param_class(side, key, other):
    """The parameter class of the type key ``key`` on ``side`` ("source" or "target") of a conversion with the type
    key ``other`` on the other side, or None for a type without parameters or a family key:

    * a text length: "max"; a length over the Oracle bound of the type (``TEXT_BOUND``: VARCHAR2 4000, CHAR 2000)
      "wide"; else on the target side "short" when it is shorter than the longest text of the source
      (``text_size``), "holds" when it holds it, and on the source side "n";
    * a decimal: the precision band (1-9, 10-18, 19-28, 29-38) with scale 0 or a scale greater than 0
      ("p10_18s0", "p10_18s1");
    * the fraction digits of datetime2, time and datetimeoffset: 0, 1-6 and 7 ("d0", "d1_6", "d7")."""
    family = type_family(key)
    axis = CLASS_AXES.get(family)
    params = key_params(key)
    if axis is None or not params:
        return None
    if axis == "lclass":
        length = params.get("length")
        if length == "max":
            return "max"
        if length > TEXT_BOUND[family]:
            return "wide"
        if side == "source":
            return "n"
        return "short" if length < text_size(other) else "holds"
    if axis == "dclass":
        precision, scale = params.get("precision", 18), params.get("scale", 0)
        band = next(("p%d_%d" % (low, high) for low, high in DECIMAL_BANDS if low <= precision <= high), None)
        return None if band is None else "%ss%d" % (band, 0 if scale == 0 else 1)
    digits = params.get("digits", 7)
    return "d0" if digits == 0 else "d7" if digits >= 7 else "d1_6"


def _param_values(values):
    return "|".join([str(v) for v in sorted(v for v in values if v != "max")] + (["max"] if "max" in values else []))


def param_domain_text(source, target_type, keys):
    """The ``param_domain`` of an entry of the source ``source`` and the target ``target_type`` (type keys or
    families) certified by the (source key, target key) pairs ``keys``: one clause per family side with the
    parameter classes of the pairs (``param_class``, axis ``CLASS_AXES``), and the clause ``pair=`` of the class
    pairs when both sides are such families and the pairs are not every combination of their classes; "" when no
    side is a family with parameters."""
    clauses, sides = [], []
    for side, index, key in (("source", 0, source), ("target", 1, target_type)):
        if "(" in key or key not in CLASS_AXES:
            continue
        values = {param_class(side, pair[index], pair[1 - index]) for pair in keys} - {None}
        if values:
            clauses.append("%s.%s=%s" % (side, CLASS_AXES[key], "|".join(sorted(values))))
            sides.append(values)
    if len(sides) == 2:
        pairs = {(param_class("source", a, b), param_class("target", b, a)) for a, b in keys}
        pairs = {p for p in pairs if None not in p}
        if pairs != {(a, b) for a in sides[0] for b in sides[1]}:
            clauses.append("pair=%s" % "|".join("%s/%s" % p for p in sorted(pairs)))
    return "; ".join(clauses)


_DOMAINS = {}


def parse_param_domain(text):
    """{(side, axis): {values}} of a ``param_domain`` text; raises ValueError for a text that is not in the grammar
    (see the module text)."""
    known = _DOMAINS.get(text)
    if known is not None:
        return known
    out = {}
    for clause in [c.strip() for c in (text or "").split(";") if c.strip()]:
        found = PAIR_CLAUSE.match(clause)
        if found:
            out[("pair", "class")] = frozenset(tuple(v.split("/")) for v in found.group(1).split("|"))
            continue
        found = PARAM_CLAUSE.match(clause)
        if found:
            out[(found.group(1), found.group(2))] = frozenset(v if v == "max" else int(v)
                                                              for v in found.group(3).split("|"))
            continue
        found = CLASS_CLAUSE.match(clause)
        if not found:
            raise ValueError("param_domain clause %r is not <source|target>.<axis>=<v>|<v>.." % clause)
        out[(found.group(1), found.group(2))] = frozenset(found.group(3).split("|"))
    if len(_DOMAINS) < 4096:
        _DOMAINS[text] = out
    return out


def param_admits(text, source_key, target_key):
    """True when the parameters of ``source_key`` and ``target_key`` are inside the ``param_domain`` ``text``: on a
    class axis (``CLASS_AXES``) the class of the parameters (``param_class``) is one of the measured classes; on a
    number axis a number between the smallest and the
    largest measured number, "max" only when it was measured; with a ``pair=`` clause the (source class, target
    class) pair is one of the measured pairs. An axis that the type does not have is admitted."""
    for (side, axis), values in parse_param_domain(text).items():
        if side == "pair":
            pair = (param_class("source", source_key, target_key), param_class("target", target_key, source_key))
            if None not in pair and pair not in values:
                return False
            continue
        if axis in ("lclass", "dclass", "fclass"):
            key, other = (source_key, target_key) if side == "source" else (target_key, source_key)
            found = param_class(side, key, other)
            if found is not None and found not in values:
                return False
            continue
        value = key_params(source_key if side == "source" else target_key).get(axis)
        if value is None:
            continue
        if value == "max":
            if "max" not in values:
                return False
            continue
        numbers = [v for v in values if v != "max"]
        if not numbers or not min(numbers) <= value <= max(numbers):
            return False
    return True


KEY_NAMES = {"integer": "int", "numeric": "decimal", "boolean": "bit"}
_KEYS = {}


def type_key(dtype):
    """The key text of a T-SQL type (``exp.DataType`` or a T-SQL type text); None for None."""
    if dtype is None:
        return None
    if isinstance(dtype, str):
        text = dtype.strip().lower().replace(" ", "")
        if text == "real":
            return "real"
        from .tsql_base import build_type
        dtype = build_type(text)
    params = []
    for param in dtype.expressions:
        value = getattr(param, "this", param)
        params.append(value.name if hasattr(value, "name") else str(value))
    cache = (dtype.this, tuple(params))
    key = _KEYS.get(cache)
    if key is None:
        text = dtype.sql(dialect="tsql").lower().replace(" ", "")
        name, paren, rest = text.partition("(")
        name = KEY_NAMES.get(name, name)
        if name == "float" and rest[:-1].isdigit():
            name, paren, rest = ("real" if int(rest[:-1]) <= 24 else "float"), "", ""
        key = name + paren + rest
        if len(_KEYS) < 4096:
            _KEYS[cache] = key
    return key


def type_family(key):
    """The family of a type key: "decimal(10,2)" -> "decimal"."""
    return key.partition("(")[0] if key else key


def _key_pairs(source, target):
    pairs = []
    for pair in ((source, target), (source, type_family(target)), (type_family(source), target),
                 (type_family(source), type_family(target))):
        if pair not in pairs:
            pairs.append(pair)
    return pairs


CONVERSIONS = {}
ALLOW_PROBLEM = None


def lookup(source, target_type, engine, mode, syntax="cast", table=None, shape=SHAPE_ANY):
    """The ``Conversion`` that certifies the conversion of a value of type ``source`` to ``target_type`` on
    ``engine`` in ``mode``, syntax class or edge context ``syntax`` and source shape ``shape``, or None when the
    table does not certify it (the caller refuses). The search: each syntax class of ``SYNTAX_FALLBACK[syntax]`` in
    order, then the mode before ``ANY``, then the shape before ``SHAPE_ANY``, then the exact types before the
    families; an entry whose ``param_domain`` does not admit the parameters of ``source`` and ``target_type``
    (``param_admits``) is passed over. ``source`` and ``target_type`` are ``exp.DataType`` nodes or type texts;
    ``table`` replaces ``CONVERSIONS`` (the negative controls of the checks). With the default shape and entries
    without a ``param_domain`` the search is the search of the rounds."""
    table = CONVERSIONS if table is None else table
    if not table:
        return None
    source, target_type = type_key(source), type_key(target_type)
    if source is None or target_type is None:
        return None
    pairs = _key_pairs(source, target_type)
    shapes = (shape,) if shape == SHAPE_ANY else (shape, SHAPE_ANY)
    for syntax_class in SYNTAX_FALLBACK.get(syntax, (syntax,)):
        for entry_mode in (mode, ANY):
            for entry_shape in shapes:
                for src, dst in pairs:
                    found = table.get(entry_key(src, dst, engine, entry_mode, syntax_class, entry_shape))
                    if found is not None and (not found.param_domain
                                              or param_admits(found.param_domain, source, target_type)):
                        return found
    return None


def _entry(row, index, fields=FIELDS):
    where = "entry %d of the allowlist" % index
    if not isinstance(row, tuple) or len(row) != len(fields):
        raise ValueError("%s is not a tuple of the %d fields %s" % (where, len(fields), ", ".join(fields)))
    values = dict(FIELD_DEFAULTS)
    values.update(zip(fields, row))
    for name in TEXT_FIELDS:
        if not isinstance(values[name], str):
            raise ValueError("%s: %s is not a text" % (where, name))
    for name in ("source", "target_type", "recipe"):
        if not values[name]:
            raise ValueError("%s: %s is empty" % (where, name))
    if values["engine"] not in TARGETS:
        raise ValueError("%s: engine %r is not one of %s" % (where, values["engine"], TARGETS))
    if values["mode"] not in MODES + (ANY,):
        raise ValueError("%s: mode %r is not one of %s" % (where, values["mode"], MODES + (ANY,)))
    if values["syntax"] not in SYNTAXES:
        raise ValueError("%s: syntax %r is not one of %s" % (where, values["syntax"], SYNTAXES))
    if values["failure"] not in FAILURES:
        raise ValueError("%s: failure %r is not one of %s" % (where, values["failure"], FAILURES))
    if values["shape"] not in SHAPES:
        raise ValueError("%s: shape %r is not one of %s" % (where, values["shape"], SHAPES))
    try:
        parse_param_domain(values["param_domain"])
    except ValueError as exc:
        raise ValueError("%s: %s" % (where, exc)) from exc
    if not isinstance(values["copies"], int) or isinstance(values["copies"], bool) or values["copies"] < 0:
        raise ValueError("%s: copies is not a count" % where)
    if not isinstance(values["evidence"], tuple) or not all(isinstance(e, str) and e for e in values["evidence"]):
        raise ValueError("%s: evidence is not a tuple of cell ids" % where)
    for name in ("source", "target_type"):
        try:
            key = type_key(values[name])
        except Exception as exc:
            raise ValueError("%s: %s %r is not a T-SQL type (%s)" % (where, name, values[name], exc)) from exc
        if key != values[name]:
            raise ValueError("%s: %s %r is not a type key (type_key gives %r)" % (where, name, values[name], key))
    return Conversion(**values)


def load_allow(path=None):
    """{key: Conversion} of the generated allowlist file (``ALLOW_PATH`` by default). The file is parsed as data:
    it may hold its docstring and the assignments of ``ALLOW_NAMES`` to literals only. A file of format 1 loads with
    the defaults of ``FIELD_DEFAULTS`` for the fields that it does not have.
    Raises OSError for a missing file and ValueError (or SyntaxError) for a malformed one: a wrong format, field list
    or entry, or a key twice."""
    path = Path(path) if path is not None else ALLOW_PATH
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    values = {}
    for index, statement in enumerate(tree.body):
        if index == 0 and isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant) \
                and isinstance(statement.value.value, str):
            continue
        if not (isinstance(statement, ast.Assign) and len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Name) and statement.targets[0].id in ALLOW_NAMES):
            raise ValueError("%s line %d: only the docstring and the assignments of %s are allowed"
                             % (path.name, statement.lineno, ", ".join(ALLOW_NAMES)))
        values[statement.targets[0].id] = ast.literal_eval(statement.value)
    missing = [name for name in ALLOW_NAMES if name not in values]
    if missing:
        raise ValueError("%s does not assign %s" % (path.name, ", ".join(missing)))
    fmt = values["FORMAT"]
    fields = FORMAT_FIELDS.get(fmt) if isinstance(fmt, int) and not isinstance(fmt, bool) else None
    if fields is None:
        raise ValueError("%s has format %r, this loader reads the formats %s"
                         % (path.name, fmt, ", ".join(str(f) for f in sorted(FORMAT_FIELDS))))
    if tuple(values["FIELDS"]) != fields:
        raise ValueError("%s has the fields %s, not %s" % (path.name, values["FIELDS"], fields))
    if not isinstance(values["ENTRIES"], tuple):
        raise ValueError("%s: ENTRIES is not a tuple" % path.name)
    table = {}
    for index, row in enumerate(values["ENTRIES"]):
        conversion = _entry(row, index, fields)
        if conversion.key in table:
            raise ValueError("%s: entry %d has the key %s of an earlier entry" % (path.name, index, conversion.key))
        table[conversion.key] = conversion
    return table


def allow_text(conversions, generated_by, measurement=None):
    """The text of the generated allowlist file for ``conversions`` (``Conversion`` records, or rows in ``FIELDS``
    order), sorted by key: ``generated_by`` names the tool and its run, ``measurement`` the matrix measurement
    (its folder or id) or None for a seed. ``load_allow`` of the text gives the same records back."""
    rows = sorted(c.row() if isinstance(c, Conversion) else tuple(c) for c in conversions)
    lines = ['"""%s"""' % ALLOW_DOC, "", "FORMAT = %d" % ALLOW_FORMAT, "GENERATED_BY = %r" % (generated_by,),
             "MEASUREMENT = %r" % (measurement,), "FIELDS = %r" % (FIELDS,)]
    if rows:
        lines.append("ENTRIES = (")
        lines.extend("    %r," % (row,) for row in rows)
        lines.append(")")
    else:
        lines.append("ENTRIES = ()")
    return "\n".join(lines) + "\n"


INTS = ("tinyint", "smallint", "int", "bigint")
INT_RANK = {"tinyint": 1, "smallint": 2, "int": 3, "bigint": 4}
MONEYS = ("money", "smallmoney")
FLOATS = ("float", "real")
NUMBERS = INTS + ("decimal",) + MONEYS + FLOATS
TEXTS = ("varchar", "nvarchar", "char", "nchar")
CHARS = ("char", "nchar")
DATES = ("date", "time", "datetime", "smalldatetime", "datetime2", "datetimeoffset")
UUID = "uniqueidentifier"
CENSUS = NUMBERS + ("bit",) + TEXTS + DATES + (UUID,)
DAY_NUMBERS = ("datetime", "smalldatetime")
DATETIME2_KEYS = tuple("datetime2(%d)" % digits for digits in range(8))
J2_SOURCES = ("tinyint", "smallint", "int", "bigint", "decimal", "money", "float", "bit", "date", "datetime",
              "datetime2", UUID, "varchar", "time", "smallmoney", "real", "datetimeoffset", "smalldatetime")
J2_TARGETS = ("tinyint", "smallint", "int", "bigint", "decimal", "money", "smallmoney", "float", "real", "bit", "char",
              "varchar", "nvarchar", "date", "time", "datetime", "smalldatetime", "datetime2", "datetimeoffset", UUID)
MSG_529 = "SQL Server rejects it (Msg 529: the explicit conversion is not allowed)"
MATRIX_SOURCE_TYPES = {
    "lit_int": "int", "lit_bigint": "decimal", "lit_dec": "decimal", "lit_money": "money", "lit_float": "float",
    "lit_text_num": "varchar", "lit_text_date": "varchar", "lit_text_uid": "varchar", "lit_bit": "bit",
    "lit_date": "date", "lit_datetime": "datetime", "lit_datetime2": "datetime2", "lit_time": "time",
    "lit_uid": UUID, "var_int": "int", "var_dec": "decimal", "var_money": "money", "var_float": "float",
    "var_bit": "bit", "var_date": "date", "var_datetime": "datetime", "var_datetime2": "datetime2",
    "var_time": "time", "var_uid": UUID, "var_text": "varchar", "getdate": "datetime", "sysdatetime": "datetime2",
    "newid": UUID, "dateadd_col": "datetime", "dateadd_text": "datetime", "col_int": "int", "col_dec": "decimal",
    "col_money": "money", "col_float": "float", "col_bit": "bit", "col_date": "date", "col_datetime": "datetime",
    "col_datetime2": "datetime2", "col_uid": UUID, "col_text": "varchar", "subquery": "decimal", "case": "decimal",
    "cast": "decimal", "text_dmy": "varchar", "text_999": "varchar", "isnull_ti_si": "tinyint",
    "lag_ti_si": "tinyint", "isnull_int_bit_bi": "int", "rand": "float", "rand_row": "int", "chain_int_40": "int",
    "chain_dec_40": "decimal", "seq": "bigint", "chain_text_80": "varchar", "csv_40": "varchar"}
EVIDENCE_CELLS = 3


def _row(recipe, domain="", validation="", rounding="", bounds="", failure="raise", copies=1):
    return {"recipe": recipe, "domain": domain, "validation": validation, "rounding": rounding, "bounds": bounds,
            "failure": failure, "copies": copies}


def _refused():
    return _row(RECIPE_REFUSE, validation=MSG_529, failure="refuse", copies=0)


def _seed_cast(source, target, safe):
    """The seed entry of CAST (``safe`` False) or TRY_CAST (True) of the family ``source`` to ``target``: the recipe
    that the X and D rules of the base gave the pair, ``RECIPE_REFUSE`` for Msg 529, or None
    for a pair that SQL Server converts and no rule translates (refused as not certified)."""
    fail = "null" if safe else "raise"
    number = source in NUMBERS or source == "bit"
    text = source in TEXTS
    if target in INTS:
        if number:
            wider = source not in INTS + ("bit",) or (source in INTS and INT_RANK[source] > INT_RANK[target])
            exact = source in INTS + ("bit",)
            return _row("x05_cast_int", rounding="" if exact else "toward zero (money: half away from zero)",
                        bounds="%s range" % target if wider else "", failure=fail if wider else "none",
                        copies=4 if wider else 1)
        if text:
            return _row("x08_try_cast" if safe else "x07_cast_text_int", domain="INTEGER_TEXT",
                        validation="the integer text grammar of SQL Server, then the range", bounds="%s range" % target,
                        failure=fail, copies=6)
        return None if source in DAY_NUMBERS else _refused()
    if target == "decimal":
        if number:
            return _row("x00_decimal_cast", rounding="half away from zero at the scale" + (
                " (of the binary value)" if source in FLOATS else ""), bounds="precision - scale integral digits",
                        failure=fail, copies=6 if source in FLOATS else 1)
        if text:
            return _row("x08_try_cast" if safe else "x00_decimal_cast", domain="DECIMAL_TEXT",
                        validation="the decimal text grammar of SQL Server", rounding="half away from zero at the scale",
                        bounds="precision - scale integral digits", failure=fail, copies=4)
        return None if source in DAY_NUMBERS else _refused()
    if target in MONEYS:
        if number:
            return _row("x00_money_cast", rounding="half away from zero at 4 decimals" + (
                " (of the binary value)" if source in FLOATS else ""), bounds="%s range" % target, failure=fail,
                        copies=4)
        if text:
            return _row("x08_try_cast" if safe else "x00_money_cast", domain="MONEY_TRY_TEXT",
                        validation="the money text grammar of SQL Server (currency sign, thousands commas)",
                        rounding="half away from zero at 4 decimals", bounds="%s range" % target, failure=fail,
                        copies=8)
        return None if source in DAY_NUMBERS else _refused()
    if target in FLOATS:
        if number:
            return _row("x00_float_cast", rounding="nearest binary value", failure="none")
        if text:
            return _row("x08_try_cast" if safe else "x00_float_cast", domain="FLOAT_TRY_TEXT",
                        validation="the float text grammar of SQL Server (no NaN, no Infinity)",
                        rounding="nearest binary value", bounds="finite", failure=fail, copies=8)
        if source in DAY_NUMBERS:
            return _row(RECIPE_DATE, validation="D21 (days since 1900-01-01)", failure="none", copies=2)
        return _refused()
    if target == "bit":
        if number:
            return _row("x17_cast_bit", validation="n <> 0", failure="none", copies=2)
        if text:
            return _row("x17_cast_bit", domain="TRUE, FALSE or INTEGER_TEXT", validation="the bit text grammar",
                        failure=fail, copies=6)
        return None if source in DAY_NUMBERS else _refused()
    if target in TEXTS:
        if number or text or source == UUID or source in ("date", "datetime", "smalldatetime", "datetime2"):
            return _row("x09_cast_text", validation="the SQL Server text of the value (X10), cut or '*' to the length",
                        failure="none" if text else fail, copies=2)
        return _row(RECIPE_DATE, validation="D23 (the SQL Server text of the date or time value)", failure="none",
                    copies=4)
    if target in DATES:
        if text:
            return _row(RECIPE_DATE, domain="the date texts of SQL Server (DATEFORMAT)", validation="D17 (L01 for a "
                        "literal)", failure=fail, copies=35)
        if source in DATES:
            if (source, target) in (("time", "date"), ("date", "time")):
                return _refused()
            return _row(RECIPE_DATE, validation="D13, D14, D15 or D22", rounding="the SQL Server rounding of the type",
                        failure="none", copies=4)
        if source in NUMBERS and target in DAY_NUMBERS:
            return _row(RECIPE_DATE, validation="D21 (days since 1900-01-01)", failure="none", copies=2)
        if source == "bit" and target in DAY_NUMBERS:
            return _row(RECIPE_DATE, validation="D21 of the bit as an int (days since 1900-01-01)", failure="none",
                        copies=2)
        return _refused()
    if target == UUID:
        if text:
            return _row("x24_cast_uuid", domain="UUID_TEXT", validation="the uniqueidentifier text grammar of SQL Server",
                        failure=fail, copies=3)
        if source == UUID:
            return _row(RECIPE_NATIVE, failure="none")
        return _refused()
    return None


def _datetime2_digits(key):
    return int(key[len("datetime2("):-1])


def _seed_assign(engine=None):
    """[(source, column type, recipe)] of the "assign" entries: the written values that need no CAST at the
    conversion point (``RECIPE_NATIVE``: the assignment of the target equals SQL Server's; ``RECIPE_LATER``: a write
    rule converts it). Every other pair falls back to its "cast" entry (the conversion point writes the CAST, and
    ``lower_cast`` lowers it). Group GB adds the conversions of the base that had none: a float into
    decimal or money, and a source wider than money or smallmoney (the range). On PostgreSQL a char or nchar value
    into a varchar or nvarchar column is not native (``engine``): the assignment of bpchar to varchar drops the
    trailing blanks that SQL Server keeps, so the X09 lowering writes the padded text; on
    Oracle neither (a CHAR value into a shorter VARCHAR2 raised ORA-12899 for its blanks; X09 writes the SQL Server
    assignment: ``_oracle_char_assigned``). On
    Oracle a float into a real column is not native: BINARY_DOUBLE into BINARY_FLOAT gives Inf where SQL Server
    raises Msg 232; on PostgreSQL neither: float8 into real raises its underflow at or below 2^-150
    where SQL Server stores 0. The write then takes the CAST entry and its finalizer, which the
    read-CAST matrix decides and the write set of the required cells certifies."""
    out = []
    for column in INTS:
        out.extend((source, column, RECIPE_NATIVE) for source in INTS if INT_RANK[source] <= INT_RANK[column])
    out.extend((source, "decimal", RECIPE_NATIVE) for source in INTS + ("decimal",) + MONEYS)
    out.extend((source, "money", RECIPE_NATIVE) for source in ("tinyint", "smallint", "int") + MONEYS)
    out.extend((source, "smallmoney", RECIPE_NATIVE) for source in ("tinyint", "smallint", "smallmoney"))
    out.extend((source, column, RECIPE_NATIVE) for column in FLOATS for source in NUMBERS
               if (source, column) != ("float", "real"))
    out.append(("bit", "bit", RECIPE_NATIVE))
    out.extend((source, "bit", RECIPE_LATER) for source in NUMBERS)
    out.extend((source, column, RECIPE_NATIVE) for column in TEXTS for source in TEXTS
               if source not in CHARS or column in CHARS)
    out.extend((family, family, RECIPE_NATIVE) for family in ("date", "time", "datetime", "smalldatetime",
                                                              "datetimeoffset", UUID))
    out.extend((source, column, RECIPE_NATIVE) for source in DATETIME2_KEYS for column in DATETIME2_KEYS
               if _datetime2_digits(source) <= _datetime2_digits(column))
    return out


def exact_type(dtype):
    """``dtype`` with the fraction digits that SQL Server gives a datetime2, datetimeoffset or time without them (7),
    so that an "assign" lookup of it finds the exact entries (the key without digits is the family key)."""
    if dtype is not None and not dtype.expressions and dtype.this.name in ("DATETIME2", "TIMESTAMPTZ", "TIME"):
        from .tsql_base import build_type
        return build_type({"DATETIME2": "datetime2(7)", "TIMESTAMPTZ": "datetimeoffset(7)",
                           "TIME": "time(7)"}[dtype.this.name])
    return dtype


def matrix_evidence(path):
    """{(source family, target family, engine): [cell id]} of the PASS cells of a write-matrix measurement
    (``tools/tsql_write_matrix.py --measure``: one JSON line per cell), at most ``EVIDENCE_CELLS`` per key."""
    import json
    out = {}
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            cell = json.loads(line)
            source = MATRIX_SOURCE_TYPES.get(cell.get("source"))
            if source is None or not cell.get("type"):
                continue
            target = type_family(type_key(cell["type"]))
            for engine, result in (cell.get("targets") or {}).items():
                if engine in TARGETS and (result or {}).get("status") == "PASS":
                    cells = out.setdefault((source, target, engine), [])
                    if len(cells) < EVIDENCE_CELLS:
                        cells.append("matrix:%s" % cell["id"])
    return out


def seed_conversions(evidence=None):
    """The seed table: [Conversion] of every pair of ``CENSUS`` x ``CENSUS`` (CAST and TRY_CAST, both modes) that
    ``_seed_cast`` gives, and the "assign" entries of ``_seed_assign`` (write mode), on both targets. ``evidence``:
    ``matrix_evidence`` of a measurement, or None."""
    evidence = evidence or {}
    out = {}

    def add(source, target, engine, mode, syntax, row):
        cells = list(evidence.get((type_family(source), type_family(target), engine), ()))
        if type_family(source) in J2_SOURCES and type_family(target) in J2_TARGETS and syntax == "cast":
            cells.append("J2:%s->%s" % (type_family(source), type_family(target)))
        conversion = Conversion(source, target, engine, mode, syntax, row["recipe"], row["domain"],
                                row["validation"], row["rounding"], row["bounds"], row["failure"], row["copies"],
                                tuple(cells))
        out[conversion.key] = conversion
    for engine in TARGETS:
        for source in CENSUS:
            for target in CENSUS:
                for syntax in ("cast", "try_cast"):
                    row = _seed_cast(source, target, syntax == "try_cast")
                    if row is not None:
                        add(source, target, engine, ANY, syntax, row)
        for source, target, recipe in _seed_assign(engine):
            failure = "none"
            add(source, target, engine, "write", "assign",
                _row(recipe, validation="a write rule of P12 converts it (X15)" if recipe == RECIPE_LATER else
                     "the assignment of the target equals SQL Server's", failure=failure))
    return [out[key] for key in sorted(out)]


def write_seed(path=None, matrix=None):
    """Write the seed table (``seed_conversions``) to ``path`` (``ALLOW_PATH`` by default) with ``allow_text``;
    ``matrix``: a write-matrix measurement file for the evidence ids. Returns the number of entries."""
    conversions = seed_conversions(matrix_evidence(matrix) if matrix else None)
    origin = Path(matrix).parent.name + "/" + Path(matrix).name if matrix else "no measurement"
    text = allow_text(conversions, "tsql_convert.py --seed: the recipes of the X and D rules, "
                      "Msg 529 refusals and the assign entries; evidence: the write-matrix PASS cells of %s and the "
                      "census J2 of the judges" % origin, None)
    target = Path(path) if path is not None else ALLOW_PATH
    target.write_text(text, encoding="utf-8")
    return len(conversions)


def install(table):
    """Make ``table`` ({key: Conversion}) the table of ``lookup``; returns the table it replaced (a copy)."""
    before = dict(CONVERSIONS)
    CONVERSIONS.clear()
    CONVERSIONS.update(table)
    return before


def _install_allow():
    global ALLOW_PROBLEM
    try:
        install(load_allow())
        ALLOW_PROBLEM = None
    except (OSError, ValueError, SyntaxError) as exc:
        install({})
        ALLOW_PROBLEM = "%s: %s" % (ALLOW_PATH.name, exc)


_install_allow()


def main(argv=None):
    """``python tsql_convert.py --seed [--matrix FILE] [--out FILE]``: write the seed table."""
    import argparse
    import sys
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    parser = argparse.ArgumentParser(description="Write the seed of the conversion table (tsql_convert_allow.py).")
    parser.add_argument("--seed", action="store_true", required=True, help="write the seed table")
    parser.add_argument("--matrix", help="a write-matrix measurement (JSON lines) for the evidence ids")
    parser.add_argument("--out", help="the file to write (default: tsql_convert_allow.py next to this module)")
    args = parser.parse_args(argv)
    print("wrote %d entries" % write_seed(args.out, args.matrix))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
