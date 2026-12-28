"""The supported surface for a program that embeds the translator and keeps its own catalogue cache
(docs/embedding.md).

``translate(text, context)`` gives the whole result of the engine: ``ok``, ``sql``, ``keyword``, ``source_keyword``,
``rules``, ``warnings`` (``id``, ``text``, ``rule``), ``refusal`` (``id``, ``message``, ``line``, ``col``: the column of
the last character of the token, not of its first), ``returning``, ``schema_state``, ``schema_signature``,
``translator`` and ``elapsed_ms``. A refusal is a result with ``ok`` False, not an exception. ``build_schema(document,
signature)`` builds the schema of a catalogue document once, for a cache that the program keys by
``schema_signature(document)``; ``translate`` raises ValueError for a schema whose ``kind`` is not the target.
``TsqlSchema(kind, None, failed=reason)`` is the schema of a catalogue that could not be built: a translation with it
has ``schema_state`` "failed".

Importing this module never fails for a missing or other sqlglot version, or for a sqlglot that does not load:
``AVAILABLE``, ``problem()`` and ``status()`` say whether the translator can run. While it cannot, ``translate``,
``Context``, ``Options``, ``build_schema``, ``schema_signature``, ``TsqlSchema`` and ``enable_provenance`` raise
``Unavailable``.

The names of ``__all__`` and the fields of the result are the supported surface; the modules behind them (``tsql``,
``tsql_base``, ``tsql_schema``, ..) are internal and can change in any release.
"""

from . import tsql
from ._contract import PROFILES, Unavailable
from .tsql import AVAILABLE, PACKAGE_VERSION, VERSION, problem, status, translate, write_problem

__all__ = ["Context", "Options", "translate", "status", "write_problem", "problem", "VERSION", "PACKAGE_VERSION",
           "AVAILABLE", "Unavailable", "build_schema", "schema_signature", "TsqlSchema", "PROFILES",
           "enable_provenance"]


def _reason():
    return problem() or tsql.PROBLEM


if AVAILABLE:
    from .tsql import Context, Options
    from .tsql_schema import build as build_schema
    from .tsql_schema import TsqlSchema
    from .tsql_schema import signature as schema_signature
else:
    def _unavailable(*args, **kwargs):
        raise Unavailable(_reason())

    Context = Options = build_schema = schema_signature = TsqlSchema = _unavailable


def enable_provenance():
    """Turn the run-time provenance on for the rest of the process, as ``TSQL_TRANSLATOR_PROVENANCE=1`` does: every
    conversion and type mark records who made it, and the final check refuses (R25 internal) a node that no owner
    made. It replaces the constructor of the watched SQLGlot classes and the ``type`` property of ``Expression`` until
    the process ends. A second call, or a call in a process that has the environment switch, changes nothing; a
    translation that runs while it is called keeps the mode of its start."""
    if not AVAILABLE or problem() is not None:
        raise Unavailable(_reason())
    from . import tsql_owner

    tsql_owner.instrument_process()
