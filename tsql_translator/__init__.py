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

__version__ = "0.2.0"
__all__ = ["translate", "Translation", "Note", "Refused", "TARGETS", "MODES", "PROFILES", "__version__"]

TARGETS = ("postgres", "oracle")
MODES = ("read", "write")
PROFILES = (None, "odoo")
DEFAULT_ICU_COLLATIONS = ("en-US-x-icu", "und-x-icu")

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
    ``RETURNING .. INTO :o1, :o2, ..``; ``schema_state`` is "loaded", "partial", "missing" or "failed".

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
        where = "" if line is None else " at line %d" % line + ("" if column is None else ", column %d" % column)
        super().__init__("%s%s: %s" % (code, where, message))


def translate(sql: str, target: str, *, schema: dict | None = None, mode: str = "read", profile: str | None = None,
              text_rules: bool = True, nchar_keep: bool = False, charset: str | None = None,
              icu_collations: tuple[str, ...] = DEFAULT_ICU_COLLATIONS, lang: str = "en_US",
              company: int = 1) -> Translation:
    """Translate one T-SQL statement (with GO lines, DECLARE, SET, USE or BEGIN TRAN .. COMMIT around it, as the
    README lists them) to ``target``.

    ``target``: "postgres" (PostgreSQL 16) or "oracle" (Oracle 19c). ``schema``: an optional catalogue document of
    the target (docs/schema.md); with it the rules know the column types, without it the type rules are off (W19)
    and ``mode="write"`` is refused (R19). ``mode``: "read" (a query) or "write" (INSERT, UPDATE, DELETE, MERGE,
    TRUNCATE, SELECT INTO, DDL). ``profile``: None or "odoo" (docs/odoo.md; ``lang`` and ``company`` are its
    options). ``text_rules``: compare text as SQL Server does (case-insensitive, trailing spaces ignored; always on
    in Write). ``nchar_keep`` and ``charset`` (Oracle) and ``icu_collations`` (PostgreSQL) describe the target.

    Returns a ``Translation``. Raises ``Refused`` for a statement without a proved equal result, ``ValueError``
    for a bad argument (also a schema document with a wrong structure: the message names the bad part), and
    ``tsql_translator.tsql.Unavailable`` when another SQLGlot version is installed.

    >>> print(translate("SELECT ISNULL(NULL, 'x') AS v", "oracle").sql)
    SELECT
      COALESCE(NULL, 'x') AS "v"
    FROM DUAL
    """
    from . import tsql

    reason = tsql.problem()
    if reason is not None:
        raise tsql.Unavailable(reason)
    if target not in TARGETS:
        raise ValueError("target must be one of %s, not %r" % (", ".join(TARGETS), target))
    if mode not in MODES:
        raise ValueError("mode must be one of %s, not %r" % (", ".join(MODES), mode))
    if profile not in PROFILES:
        raise ValueError("profile must be None or 'odoo', not %r" % (profile,))
    if not isinstance(sql, str):
        raise ValueError("sql must be a str")
    options = tsql.Options(text_rules=bool(text_rules), lang=lang, company=company, nchar_keep=bool(nchar_keep),
                           icu_collations=tuple(icu_collations), charset=charset, profile=profile)
    with tsql.walks():  # the fast tree walks also for the build of the schema (tsql_base.walks)
        result = tsql.translate(sql, tsql.Context(target=target, mode=mode, schema=_schema(schema, target),
                                                  options=options))
    if not result.ok:
        refusal = result.refusal
        column, length = _token_span(sql, refusal.line, refusal.col)
        raise Refused(refusal.id, refusal.message, refusal.line, column, length)
    return Translation(sql=result.sql, target=target, mode=mode,
                       warnings=tuple(Note(n.id, n.text, n.rule) for n in result.warnings),
                       rules=tuple(result.rules),
                       returning=tuple(dict(c) for c in result.returning) if result.returning else None,
                       schema_state=result.schema_state)


def _schema(document, target):
    """The built schema of a catalogue document (kept for the next call with the same document), or None."""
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

    tsql_schema.check_document(document)

    text = json.dumps(document, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))
    key = hashlib.sha256(text.encode("utf-8")).hexdigest()
    with _SCHEMAS_LOCK:
        built = _SCHEMAS.get(key)
        if built is not None:
            _SCHEMAS.move_to_end(key)
            return built
    built = tsql_schema.build(json.loads(text))
    with _SCHEMAS_LOCK:
        _SCHEMAS[key] = built
        while len(_SCHEMAS) > _SCHEMAS_MAX:
            _SCHEMAS.popitem(last=False)
    return built


def _token_span(sql, line, end_column):
    """(column, length) of the token that ends at ``line``, ``end_column`` (the position that the parser gives),
    or (end_column, None) when no token of the text ends there."""
    if line is None or end_column is None:
        return end_column, None
    try:
        from . import tsql

        return tsql.token_span(sql, line, end_column)
    except Exception:  # noqa: BLE001 - a text that does not tokenize keeps the parser position
        return end_column, None
