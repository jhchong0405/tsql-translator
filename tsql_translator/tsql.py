"""The translator core: translate one T-SQL statement to Oracle 19c or PostgreSQL 16 (the public API is
``tsql_translator.translate``).

``translate(text, ctx)`` gives a ``Translation``: the one target statement that runs (exactly the text the user
sees), the rule ids that changed the tree, the warnings, or the refusal (a refusal id with its message and the
line and column when known). A construct without a proved equal result is refused, never dropped.

Pipeline:

* P2 pre-pass with the tokenizer of ``tsql_dialects.TsqlX`` (never a regex over strings or comments): split at GO
  lines (B01; ``GO n`` R02, other text after GO R49), statements on separate lines without ``;`` (B12), money
  literals (B08), backslash-newline in strings (B09), ``WITH (INDEX = n ..)`` hints (B05), ``OPTION (USE HINT
  (..))`` (B06), ``SET TRANSACTION ISOLATION LEVEL`` and, in Read, the SET options that change no result (B02, W29;
  R24 in Write), compound assignment (B11), ``DELETE FROM t FROM`` (M10), ``ADD CONSTRAINT .. DEFAULT .. FOR``
  (K06), ``QUOTED_IDENTIFIER OFF`` text; ``UPDATE/DELETE/INSERT/MERGE TOP`` is refused here (R16) because SQLGlot
  cannot parse it.
* P3 parse each batch with ``ErrorLevel.RAISE`` (R49 with line and column).
* P4 batch reduction: SET options (B02), USE (B03), comment-only statements (B04), the BEGIN TRAN/COMMIT wrapper
  (B10), DECLARE/SET/``SELECT @v =`` (V01). Exactly one statement must remain (R01); it reads the
  variables, session settings and USE of the statements before it only (a SET or USE after it has no effect, as on
  SQL Server). Hints and OPTION are removed with W04 (B05, B06); N05 ``'alias' = expr``.
* P5 refuse scan of the AST. P6 mode check (R48).
* P7 types: ``qualify`` on a copy of the tree, ``annotate_types``, and the types and catalogue keys go back to the
  user's own nodes (the output keeps the user's shape: no added aliases or expanded stars). Write needs every table
  and column typed (R19); Read goes on without types (W19). N08 expands ``SELECT *`` where a per-column rule
  must apply.
* P8 literal folds, P9 expression rules, P10 query rules, P11 text semantics and then the ORDER BY keys, P12 write
  rules: the lists of the rule modules (``tsql_base.walk``); the nodes without a type are typed again after P10.
* P13 names (``tsql_names.rename``). P14 generate with ``unsupported_level=ErrorLevel.RAISE`` (R25). P15 output
  checks: Oracle Read ``_statement_checks.oracle_read_check``, PostgreSQL ``_statement_checks.pg_statement``, at
  most 204,800 bytes (R51).

The translation is deterministic: the same (text, target, mode, options, schema signature, PACKAGE_VERSION, sqlglot
version) gives the same ``sql``. ``_disabled`` (rule and refusal ids to skip) is for the negative controls of the checks
only; the public API never sets it. ``translate`` runs the pipeline in
its own Decimal context of ``DECIMAL_PRECISION`` digits, not the context of the caller's thread: a
fold, a range check or an ``abs`` of a constant keeps every digit of a value of up to 400 significant digits.

Version guard: importing this module never fails for a missing or other sqlglot, or for a sqlglot whose import
raises another ImportError (``SQLGLOT_LOAD_ERROR`` keeps its class and text); ``AVAILABLE`` and ``PROBLEM`` say why
the translator is off, ``status()`` reads ``sqlglot.__version__`` again at each call and ``translate()`` raises
``Unavailable`` when the guard fails.

sqlglot logger: only while ``translate()`` runs, a filter on the ``sqlglot`` logger takes the records of the
translating thread into a per-thread list (they never reach the caller's handlers, so the caller's log gets no
statement text), and ``isEnabledFor`` of the logger object lets the warnings of that thread through also when the
caller set a higher level; a message that is not already a refusal becomes warning W27. The records of other threads
pass or stop as before (the level never changes; ``isEnabledFor`` gives them the answer of the method that was in
force before), and the last translation that ends removes both: the caller's logging configuration (handlers,
filters, ``propagate``, level, an ``isEnabledFor`` on the logger object) is not changed.

Shared SQLGlot classes: only while a translation runs are the fast tree walks installed (``tsql_base.walks``), and
only inside ``tsql_owner.instrumented()`` (the checks) the provenance hooks; the first user saves the attributes that
are there at that moment, and the last user that ends puts them back.
"""

import logging
import re
import threading
import time
import traceback
from decimal import localcontext
from decimal import Context as DecimalContext

from . import __version__ as PACKAGE_VERSION
from ._contract import MAX_BYTES, Unavailable

VERSION = "1"  # the engine text of 0.1.0 ("tsql 1"), kept for programs that read it; PACKAGE_VERSION names the release
SQLGLOT_VERSION = "30.23.0"
DECIMAL_PRECISION = 400

SQLGLOT_LOAD_ERROR = None
try:
    import sqlglot
except ImportError as exc:  # the translator is off
    sqlglot = None
    if not (isinstance(exc, ModuleNotFoundError) and exc.name == "sqlglot"):
        SQLGLOT_LOAD_ERROR = "%s: %s" % (type(exc).__name__, " ".join(str(exc).split())[:200])

log = logging.getLogger("tsql_translator")


def sqlglot_found():
    return getattr(sqlglot, "__version__", None) if sqlglot is not None else None


def problem():
    """None when the translator can run, else the reason (names the sqlglot version found, or the error of a sqlglot
    that is installed but does not load)."""
    if SQLGLOT_LOAD_ERROR is not None:
        return "sqlglot does not load (%s): the translator needs sqlglot %s" % (SQLGLOT_LOAD_ERROR, SQLGLOT_VERSION)
    found = sqlglot_found()
    if found is None:
        return "sqlglot is not installed: the translator needs sqlglot %s" % SQLGLOT_VERSION
    if found != SQLGLOT_VERSION:
        return "sqlglot %s is installed: the translator needs sqlglot %s" % (found, SQLGLOT_VERSION)
    return None


PROBLEM = problem()
AVAILABLE = PROBLEM is None


def status():
    """The state of the version guard: ``available``, ``problem``, the sqlglot version and the translator text."""
    reason = problem()
    return {"available": reason is None, "problem": reason, "sqlglot": sqlglot_found(),
            "translator": "tsql-translator %s; sqlglot %s" % (PACKAGE_VERSION, sqlglot_found())}


if AVAILABLE:
    from sqlglot import exp
    from sqlglot.errors import ErrorLevel, UnsupportedError

    from . import _statement_checks
    from . import tsql_arguments
    from . import tsql_assign
    from . import tsql_casts
    from . import tsql_checks
    from . import tsql_date_math
    from . import tsql_date_offsets
    from . import tsql_dates
    from . import tsql_ddl
    from . import tsql_dialects
    from . import tsql_dml
    from . import tsql_edges
    from . import tsql_final
    from . import tsql_literals
    from . import tsql_names
    from . import tsql_numbers
    from . import tsql_owner
    from . import tsql_pivot
    from . import tsql_query
    from . import tsql_rows
    from . import tsql_schema
    from . import tsql_volatile
    from . import tsql_windows
    from . import tsql_write_values
    from ._contract import MODES, PROFILES
    from .tsql_base import (REFUSALS, REFUSAL_VARIANTS, TARGETS, Context, Note, Options, Refusal,  # noqa: F401
                            RefuseError, RuleContext, Translation, refuse_long, walk, walks, written_size)
    from .tsql_batch import ANSI, _detail, _first_word, parse, prepass
    from .tsql_rules import ORDER_RULES, P8_RULES, P9_RULES, P10_RULES, P11_RULES, P12_RULES
    from .tsql_session import reduce
    from .tsql_structure import mode_check, refuse_scan, structural
    from .tsql_typing import _pg_money_values, _pg_order_names, p7_types, type_tree
    from .tsql_variable_values import _v01_sources, _v01_too_long

    __all__ = ["translate", "Options", "Context", "Translation", "Refusal", "Note", "VERSION", "PACKAGE_VERSION",
               "status", "AVAILABLE", "PROBLEM", "Unavailable", "write_problem"]

    def write_problem():
        """None when the rule lists that a T-SQL Write needs are registered, else the reason. A caller refuses every T-SQL Write while it is
        set; ``translate()`` itself still translates a write (the checks measure the rules)."""
        modules = {"tsql_dates": tsql_dates, "tsql_query": tsql_query, "tsql_dml": tsql_dml}
        missing = []
        for label, path, ids in WRITE_RULE_LISTS:
            module, attr = path.split(".")
            registered = {getattr(rule, "id", None) for rule in getattr(modules[module], attr, None) or ()}
            if not set(ids) <= registered:
                missing.append(label)
        if not missing:
            return None
        return ("T-SQL Write is not available in this build: the %s are not installed yet, so a write could change "
                "other rows than SQL Server. Write it in the target SQL." % ", ".join(missing))

    # -- sqlglot logger capture -----------------------------------------------------------------------------------

    _LOCAL = threading.local()
    _SQLGLOT_LOG = logging.getLogger("sqlglot")

    class _Capture(logging.Filter):
        """The capture of SQLGlot warnings while a translation runs. A record of a thread that translates goes to the
        list of that thread and nowhere else. The ``sqlglot`` logger is enabled for WARNING and above in such a thread
        only (``_enabled``): its level never changes, so a record of another thread is logged or dropped as the
        caller's configuration says, also while the capture starts and ends."""

        def __init__(self):
            super().__init__()
            self.users = 0
            self.restore = None  # how to put back the ``isEnabledFor`` of the logger object when the last user ends

        def filter(self, record):
            messages = getattr(_LOCAL, "messages", None)
            if messages is None:
                return True
            try:
                messages.append(record.getMessage())
            except Exception:  # noqa: BLE001 - a broken log record must not break a translation
                messages.append(str(record.msg))
            return False

    def _enabled(before):
        """``isEnabledFor`` of the ``sqlglot`` logger while the capture runs: true for WARNING and above in a thread
        that translates (the warnings of a translation do not depend on the caller's level), else the answer of
        ``before``, the method that was in force when the capture started (found by normal attribute lookup: the
        method of a Logger subclass or a function on the logger object). Each installation makes a new one, and its
        ``before`` never changes: a thread that is inside it when the last translation ends still gets that answer."""
        def enabled(level):
            if level >= logging.WARNING and getattr(_LOCAL, "messages", None) is not None \
                    and not _SQLGLOT_LOG.disabled:
                return True
            return before(level)
        return enabled

    _CAPTURE = _Capture()
    _CAPTURE_LOCK = threading.Lock()

    def _capture_start():
        """Start the capture of SQLGlot warnings for this thread. The first user adds the filter and an ``_enabled``
        to the ``sqlglot`` logger; ``_capture_end`` of the last user takes both back. Neither changes what another
        thread logs."""
        with _CAPTURE_LOCK:
            if _CAPTURE.users == 0:
                own = vars(_SQLGLOT_LOG)
                _CAPTURE.restore = ("isEnabledFor" in own, own.get("isEnabledFor"))
                _SQLGLOT_LOG.addFilter(_CAPTURE)
                _SQLGLOT_LOG.isEnabledFor = _enabled(_SQLGLOT_LOG.isEnabledFor)
            _CAPTURE.users += 1
        _LOCAL.messages = []

    def _capture_end():
        """The SQLGlot messages of this thread's translation; the logger is as before when no other thread
        translates: an ``isEnabledFor`` that the caller set on the logger object is there again (the same object),
        else none is there."""
        messages = getattr(_LOCAL, "messages", None) or []
        _LOCAL.messages = None
        with _CAPTURE_LOCK:
            _CAPTURE.users -= 1
            if _CAPTURE.users == 0:
                had, method = _CAPTURE.restore
                if had:
                    _SQLGLOT_LOG.isEnabledFor = method
                else:
                    del _SQLGLOT_LOG.isEnabledFor
                _CAPTURE.restore = None
                _SQLGLOT_LOG.removeFilter(_CAPTURE)
        return messages

    # The rules that a T-SQL Write needs, by the rule ids that the modules register. A caller refuses a T-SQL Write
    # while one is missing: see write_problem().
    WRITE_RULE_LISTS = (("date literals", "tsql_dates.LITERAL_RULES", ("L01",)),
                        ("text rules", "tsql_query.TEXT_RULES", ("T02",)),
                        ("write rules", "tsql_dml.WRITE_RULES", ("M06", "M07", "M08")))

    # -- comments -------------------------------------------------------------------------------------------------

    def safe_comments(root):
        """Keep a comment only when it cannot end the target comment early or become an Oracle hint."""
        for node in root.walk():
            comments = node.comments
            if not comments:
                continue
            kept = []
            for comment in comments:
                if "*/" in comment or "/*" in comment or re.search(r"[\x00-\x08\x0b-\x1f]", comment):
                    continue
                text = comment.rstrip()
                if text.lstrip().startswith("+"):
                    text = " " + text.lstrip()
                kept.append(text)
            node.comments = kept or None

    # -- P15 output checks ----------------------------------------------------------------------------------------

    def refuse_length(size, rc):
        """R51 of a translation of ``size`` bytes or more, with the variable whose copies made it too long."""
        if rc.data.get("v01_size") and rc.data["v01_size"][2][1] > 1:
            _v01_too_long(rc, size)
        rc.refuse("R51")

    def output_check(sql, rc):
        if len(sql.encode("utf-8")) > MAX_BYTES:
            refuse_length(len(sql.encode("utf-8")), rc)
        try:
            if rc.postgres:
                if _statement_checks.pg_statement(sql) != sql:
                    raise _statement_checks.StatementError("the translation holds more than one statement")
            elif not rc.write:
                _statement_checks.oracle_read_check(sql)
        except _statement_checks.StatementError as exc:
            rc.refuse("R25", detail="the translation fails the output check: %s" % exc.message)

    def final_form_check(root, rc):
        for limit in root.find_all(exp.Limit):
            options = limit.args.get("limit_options")
            if options is not None and options.args.get("percent"):
                # never dropped (Oracle would write FETCH FIRST n ROWS): Q02 of the query rules rewrites it
                rc.refuse("R25", node=limit, detail="this TOP .. PERCENT has no translation")
            if options is not None and options.args.get("with_ties"):
                # never dropped (Oracle would write FETCH FIRST n ROWS ONLY, PostgreSQL LIMIT n WITH TIES): Q03 of the
                # query rules writes FETCH FIRST n ROWS WITH TIES
                rc.refuse("R25", node=limit, detail="this TOP .. WITH TIES has no translation")
        if rc.oracle and rc.returning is None:
            # OUTPUT on Oracle needs RETURNING .. INTO with out binds (M04 sets rc.returning); a bare RETURNING is
            # rejected by Oracle
            returning = root.find(exp.Returning)
            if returning is not None:
                rc.refuse("R20", message=REFUSAL_VARIANTS["R20_statement"], node=returning)

    # -- translate ------------------------------------------------------------------------------------------------

    def _pipeline(text, rc):
        batches = prepass(text, rc)
        rc.data["batch_texts"] = [b for b, _ in batches]
        rc.data["batch_offsets"] = [offset for _, offset in batches]
        statements = parse(batches, rc)
        _mark_money_literals(statements, rc)
        offsets = rc.data["batch_offsets"]
        for batch, statement in statements:
            rc.data["line_offset"] = offsets[batch] if batch < len(offsets) else 0
            tsql_numbers.zero_subnormal_literals(statement, rc)
        for batch, statement in statements:
            rc.data["line_offset"] = offsets[batch] if batch < len(offsets) else 0
            tsql_checks.cte_queries(statement, rc)
            tsql_windows.value_queries(statement, rc)
            tsql_windows.order_sources(statement)
        root = reduce(statements, rc)
        tsql_checks.syntax_errors(root, rc)
        rc.root = root
        tsql_write_values.sequence_placement(root, rc)
        source_keyword = _first_word(root.sql(dialect="tsql"))
        if isinstance(root, exp.Select) and root.args.get("with_") is not None:
            source_keyword = "WITH"
        root = structural(root, rc)
        refuse_scan(root, rc)
        mode_check(root, rc)
        tsql_pivot.nest_clause_chains(root, rc)
        tsql_rows.null_columns(root, rc)
        tsql_rows.recursion_limit(root, rc)
        p7_types(root, rc)
        tsql_windows.order_duplicates(root, rc)
        _v01_sources(root, rc)
        tsql_checks.static_type_errors(root, rc)
        tsql_checks.neutral_window_keys(root)
        tsql_checks.float_frame_order(root, rc)
        tsql_windows.percentile_fractions(root, rc)
        tsql_names.n08_expand_star(root, rc)
        tsql_edges.elaborate(root, rc)
        tsql_assign.assign_conversion(root, rc)  # every written value, before the rule walks
        tsql_assign.default_conversion(root, rc)
        tsql_arguments.int_parameter_casts(root, rc)
        tsql_date_math.date_parameter_casts(root, rc)
        tsql_assign.assign_coverage(root, rc)
        root = walk(root, tsql_volatile.once_rules(P8_RULES, rc), rc)
        tsql_literals.l06_warn(root, rc)
        root = walk(root, tsql_volatile.once_rules(P9_RULES, rc), rc)
        root = walk(root, tsql_volatile.once_rules(P10_RULES, rc), rc)
        if rc.schema is not None and not rc.schema.failed:
            type_tree(root, rc, only_missing=True)
        root = walk(root, tsql_volatile.once_rules(P11_RULES, rc), rc)
        root = walk(root, tsql_volatile.once_rules(ORDER_RULES, rc), rc)
        root = walk(root, tsql_volatile.once_rules(P12_RULES, rc), rc)
        tsql_literals.l06_settle(root, rc)
        tsql_final.final_write_check(root, rc)
        tsql_final.final_volatile_check(root, rc)
        tsql_final.final_cast_check(root, rc)
        tsql_date_offsets.final_dto_text_check(root, rc)
        tsql_date_offsets.final_dto_read_check(root, rc)
        tsql_edges.ledger_check(root, rc)
        final_form_check(root, rc)
        rc.root = root
        root = tsql_names.rename(root, rc)
        if rc.postgres:
            _pg_order_names(root)
            _pg_money_values(root, rc)
        safe_comments(root)
        dialect = tsql_dialects.target_dialect(rc.target)
        refuse_long(written_size(root))
        try:
            sql = root.sql(dialect=dialect, pretty=True, unsupported_level=ErrorLevel.RAISE, copy=False)
        except UnsupportedError as exc:
            rc.refuse("R25", detail=_detail(exc))
        sql = sql.strip()
        if not isinstance(root, tsql_ddl.PlsqlDropIfExists):  # a PL/SQL block keeps the ``;`` of its END
            sql = sql.rstrip(";").rstrip()
        output_check(sql, rc)
        tsql_final.emitted_volatile_check(sql, rc)
        return sql, source_keyword

    def _mark_money_literals(statements, rc):
        """meta["tsql_money"] on each number literal that B08 found as a money literal ($2.5): V01 and L06 read it as
        money (L06: '' is money 0 there, as SQL Server converts it). One past the money range is refused."""
        ends = rc.data.get("money_ends")
        if not ends:
            return
        offsets = rc.data.get("batch_offsets") or []
        for batch, statement in statements:
            offset = rc.data["line_offset"] = offsets[batch] if batch < len(offsets) else 0
            for literal in statement.find_all(exp.Literal):
                if not literal.is_string and (offset, literal.meta_get("line"), literal.meta_get("col")) in ends:
                    tsql_casts.mark_money_literal(literal, rc)

    def translate(text, ctx, *, _disabled=frozenset()):
        """Translate one T-SQL text for ``ctx`` (a Context). Never raises for the user's text: a refusal is a
        Translation with ok False. Raises Unavailable when the version guard fails and ValueError for a bad context
        (also a schema whose ``kind`` is not the target)."""
        reason = problem()
        if reason is not None:
            raise Unavailable(reason)
        if not isinstance(ctx, Context) or ctx.target not in TARGETS or ctx.mode not in MODES:
            raise ValueError("ctx must be a tsql.Context with target in %s and mode in %s" % (TARGETS, MODES))
        if ctx.schema is not None and getattr(ctx.schema, "kind", None) != ctx.target:
            raise ValueError("ctx.schema is a %r schema, the target is %r: build the schema from a catalogue document "
                             "of the target" % (getattr(ctx.schema, "kind", None), ctx.target))
        options = ctx.options if isinstance(ctx.options, Options) else Options()
        if options.profile not in PROFILES:
            raise ValueError("profile must be one of %s" % (PROFILES,))
        started = time.perf_counter()
        with walks():  # the fast tree walks (tsql_base.walks) while the translator works, the SQLGlot ones after it
            schema = tsql_schema.for_profile(ctx.schema, options.profile)
        rc = RuleContext(ctx.target, ctx.mode, options, schema, _disabled)
        _capture_start()
        sql = keyword = source_keyword = None
        refusal = None
        try:
            with localcontext(DecimalContext(prec=DECIMAL_PRECISION)):
                with walks(), tsql_owner.translation():
                    if not isinstance(text, str) or not text.strip():
                        rc.refuse("R25", detail="the statement is empty")
                    try:
                        sql, source_keyword = _pipeline(text, rc)
                    except RefuseError as exc:
                        if exc.message == REFUSALS["R51"]:
                            refuse_length(MAX_BYTES, rc)
                        raise
                    keyword = _first_word(sql)
        except RefuseError as exc:
            refusal = exc.refusal()
        except RecursionError:
            refusal = Refusal("R51", REFUSALS["R51"])
        except Exception as exc:  # noqa: BLE001 - an internal error is a refusal; the log gets the traceback
            log.error("internal error %s\n%s", type(exc).__name__,
                      "".join(traceback.format_tb(exc.__traceback__)).rstrip())
            refusal = Refusal("R25", REFUSALS["R25"].format(detail="internal error %s" % type(exc).__name__))
        finally:
            messages = _capture_end()
        for message in messages:
            clean = " ".join(ANSI.sub("", message).split())[:300]
            if refusal is None or clean not in refusal.message:
                rc.warn("W27", message=clean)
                break
        if schema is None:
            state = "missing"
        elif schema.failed:
            state = "failed"
        elif rc.untyped_tables:
            state = "partial"
        else:
            state = "loaded"
        signature = schema.short_signature if schema is not None and not schema.failed else None
        translator = "tsql-translator %s; sqlglot %s; schema %s" % (PACKAGE_VERSION, sqlglot_found(),
                                                                    signature or "-")
        ok = refusal is None
        return Translation(ok=ok, sql=sql if ok else None, keyword=keyword if ok else None,
                           source_keyword=source_keyword, rules=list(rc.rules), warnings=list(rc.notes.values()),
                           refusal=refusal, returning=rc.returning if ok else None, schema_state=state,
                           translator=translator, elapsed_ms=int(round((time.perf_counter() - started) * 1000)),
                           schema_signature=signature)


else:  # the version guard failed: the translator is off

    def translate(text, ctx, *, _disabled=frozenset()):
        raise Unavailable(problem())

    def write_problem():
        return problem()
