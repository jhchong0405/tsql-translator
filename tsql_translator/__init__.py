"""Translate one T-SQL (SQL Server) statement to PostgreSQL 16 or Oracle 19c.

The promise: the translated statement gives the same result as SQL Server, or ``translate`` refuses the statement
with a code, a message and the position of the token.

>>> from tsql_translator import translate
>>> print(translate("SELECT TOP 3 name FROM orders ORDER BY id", "postgres").sql)
SELECT
  name
FROM orders
ORDER BY
  id NULLS FIRST
LIMIT 3
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from dataclasses import dataclass

from ._contract import DEFAULT_ICU_COLLATIONS, MODES, PROFILES, TARGETS, Unavailable

__version__ = "0.3.0"
__all__ = ["translate", "Translation", "Note", "Refused", "Unavailable", "TARGETS", "MODES", "PROFILES",
           "__version__"]

_SCHEMAS: OrderedDict = OrderedDict()
_SCHEMAS_MAX = 32
_SCHEMAS_LOCK = threading.Lock()


@dataclass(frozen=True)
class Note:
    """One warning of a translation: the statement runs, and ``text`` says what can differ.

    >>> translate("SELECT GETDATE() AS now", "oracle").warnings[-1].code
    'W08'
    """

    code: str
    text: str
    rule: str | None = None


@dataclass(frozen=True)
class Translation:
    """The result of ``translate``: the one target statement, exactly the text to run.

    ``warnings`` are ``Note`` items; ``rules`` are the ids of the rules that changed the statement;
    ``returning`` is set for an Oracle OUTPUT (rule M04): the out-bind columns ``[{"name", "type"}]`` of
    ``RETURNING .. INTO :o1, :o2, ..`` (the name of an expression without an alias is ""); ``schema_state`` is
    "loaded", "partial", "missing" or "failed".

    >>> result = translate("SELECT 1 AS one", "postgres")
    >>> result.sql, result.target
    ('SELECT\\n  1 AS one', 'postgres')
    """

    sql: str
    target: str
    mode: str
    warnings: tuple[Note, ...]
    rules: tuple[str, ...]
    returning: tuple[dict, ...] | None
    schema_state: str


class Refused(Exception):
    """The statement has no translation with a proved equal result. ``code`` is a refusal code (R01 .. R51,
    docs/codes.md), ``message`` says why; ``line`` and ``column`` (1-based) and ``length`` mark the token when it
    is known, else they are None.

    >>> try:
    ...     translate("EXEC sp_who", "postgres")
    ... except Refused as refusal:
    ...     print(refusal.code, refusal.line, refusal.column, refusal.length)
    R04 1 6 6
    """

    def __init__(self, code: str, message: str, line: int | None = None, column: int | None = None,
                 length: int | None = None):
        self.code = code
        self.message = message
        self.line = line
        self.column = column
        self.length = length
        super().__init__("%s%s: %s" % (code, self.where, message))

    def __reduce__(self):
        return type(self), (self.code, self.message, self.line, self.column, self.length)

    @property
    def where(self) -> str:
        if self.line is None:
            return ""
        return " at line %d" % self.line + ("" if self.column is None else ", column %d" % self.column)


def translate(sql: str, target: str, *, schema: dict | None = None, mode: str = "read", profile: str | None = None,
              text_rules: bool = True, nchar_keep: bool = False, charset: str | None = None,
              icu_collations: tuple[str, ...] = DEFAULT_ICU_COLLATIONS, lang: str = "en_US",
              company: int = 1) -> Translation:
    """Translate one T-SQL statement (with GO lines, DECLARE, SET, USE or BEGIN TRAN .. COMMIT around it, as the
    README lists them) to ``target``.

    ``target``: "postgres" (PostgreSQL 16) or "oracle" (Oracle 19c). ``schema``: an optional catalogue document of
    the target (docs/schema.md); with it the rules know the column types, without it the type rules are off (W19 for a
    statement that reads a table) and ``mode="write"`` is refused (R19), except CREATE TABLE and DROP TABLE. ``mode``:
    "read" (a query) or "write" (INSERT, UPDATE, DELETE, MERGE, TRUNCATE, SELECT INTO, DDL). ``profile``: None or "odoo"
    (docs/odoo.md; ``lang`` and ``company`` are its options). ``text_rules``: compare text as SQL Server does
    (case-insensitive, trailing spaces ignored; always on in Write). ``nchar_keep`` and ``charset`` (Oracle) and
    ``icu_collations`` (PostgreSQL) describe the target. ``lang`` is a language code, ``company`` an int above 0,
    ``icu_collations`` a tuple or a list of names.

    Returns a ``Translation``. Raises ``Refused`` for a statement without a proved equal result, ``ValueError``
    for a bad argument (also a schema document with a wrong structure: the message names the bad part), and
    ``Unavailable`` when another SQLGlot version is installed.

    >>> print(translate("SELECT ISNULL(NULL, 'x') AS v", "oracle").sql)
    SELECT
      COALESCE(NULL, 'x') AS "v"
    FROM DUAL
    """
    from . import tsql

    reason = tsql.problem()
    if reason is not None:
        raise Unavailable(reason)
    if target not in TARGETS:
        raise ValueError("target must be one of %s, not %r" % (", ".join(TARGETS), target))
    if mode not in MODES:
        raise ValueError("mode must be one of %s, not %r" % (", ".join(MODES), mode))
    if not isinstance(sql, str):
        raise ValueError("sql must be a str")
    options = tsql.Options(text_rules=text_rules, lang=lang, company=company, nchar_keep=nchar_keep,
                           icu_collations=icu_collations, charset=charset, profile=profile)
    with tsql.walks():  # the fast tree walks also for the build of the schema (tsql_base.walks)
        built = _schema(schema, target, options.profile == "odoo")
        result = tsql.translate(sql, tsql.Context(target=target, mode=mode, schema=built, options=options))
    if not result.ok:
        refusal = result.refusal
        column, length = _token_span(sql, refusal.line, refusal.col)
        raise Refused(refusal.id, refusal.message, refusal.line, column, length)
    return Translation(sql=result.sql, target=target, mode=mode,
                       warnings=tuple(Note(n.id, n.text, n.rule) for n in result.warnings),
                       rules=tuple(result.rules),
                       returning=tuple(dict(c) for c in result.returning) if result.returning else None,
                       schema_state=result.schema_state)


def _schema(document, target, odoo):
    """The built schema of a catalogue document, or None. It is kept for the next call with the same document: only
    the first call checks and builds. ``odoo``: with the Odoo flags of the document."""
    if document is None:
        return None
    if not isinstance(document, dict):
        raise ValueError("schema: a catalogue document is a dict (docs/schema.md), not %s" % type(document).__name__)
    kind = document.get("kind", target)
    if kind != target:
        raise ValueError("schema: the document is a %r catalogue document, the target is %r" % (kind, target))
    if "kind" not in document:
        document = dict(document, kind=target)
    from . import tsql_schema

    tsql_schema.check_names(document)
    try:
        text = json.dumps(document, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        key = hashlib.sha256(text.encode("utf-8")).hexdigest(), odoo
    except (TypeError, ValueError, RecursionError) as exc:
        tsql_schema.check_document(document)
        raise _not_json(exc) from None
    with _SCHEMAS_LOCK:
        built = _SCHEMAS.get(key)
        if built is not None:
            _SCHEMAS.move_to_end(key)
            return built
    try:
        document = json.loads(text)
    except RecursionError as exc:
        raise _not_json(exc) from None
    tsql_schema.check_document(document)
    built = tsql_schema.build_owned(document, tsql_schema.signature(document), odoo)
    with _SCHEMAS_LOCK:
        _SCHEMAS[key] = built
        while len(_SCHEMAS) > _SCHEMAS_MAX:
            _SCHEMAS.popitem(last=False)
    return built


def _not_json(exc):
    return ValueError("schema: the document must hold JSON values and string keys only (docs/schema.md): %s" % exc)


def _token_span(sql, line, end_column):
    """(column, length) of the token that ends at ``line``, ``end_column`` (the position that the parser gives),
    or (end_column, None) when no token of the text ends there."""
    if line is None or end_column is None:
        return end_column, None
    try:
        from . import tsql_batch

        return tsql_batch.token_span(sql, line, end_column)
    except Exception:  # noqa: BLE001 - a text that does not tokenize keeps the parser position
        return end_column, None
