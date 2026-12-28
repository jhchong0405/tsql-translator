import re

from sqlglot import exp

from .tsql_base import REFUSAL_VARIANTS
from .tsql_batch import (SET_OPTIONS, SetOption, _command_detail, _command_refusal, _statement_position, _variable_name,
                         _variable_position, group_alias_check)
from .tsql_structure import _reduce_use, refuse_scan
from .tsql_variables import _assign, _inline_variables, _reduce_select_assign


def reduce(statements, rc):
    """P4: the one remaining statement after SET / USE / comments / BEGIN TRAN / DECLARE / SET @v."""
    variables = {}
    main = []
    # The variables, the session settings and the USE database when the main statement starts: a DECLARE, SET @v,
    # SELECT @v =, SET option or USE after it does not change what it reads (SQL Server runs the statements in
    # order).
    at_main = None
    transaction = {"begin": 0, "commit": 0}
    offsets = rc.data.get("batch_offsets") or []
    main_offset = 0
    for position, (batch, statement) in enumerate(statements):
        rc.data["line_offset"] = offsets[batch] if batch < len(offsets) else 0
        if isinstance(statement, exp.Semicolon):
            if rc.enabled("B04"):
                rc.applied("B04")
                continue
        if isinstance(statement, exp.Set):
            _reduce_set(statement, batch, variables, rc)
            continue
        if isinstance(statement, exp.Use):
            _reduce_use(statement, rc)
            continue
        if isinstance(statement, exp.Declare):
            _reduce_declare(statement, batch, variables, rc)
            continue
        if isinstance(statement, exp.Transaction):
            transaction["begin"] += 1
            transaction.setdefault("begin_at", len(main))
            continue
        if isinstance(statement, exp.Commit):
            transaction["commit"] += 1
            transaction.setdefault("commit_at", len(main))
            continue
        if isinstance(statement, exp.Rollback):
            rc.refuse("R10", **_statement_position(statement, batch, rc))
            continue
        if isinstance(statement, exp.Select) and statement.expressions \
                and all(isinstance(e, exp.EQ) and _variable_name(e.this) for e in statement.expressions):
            _reduce_select_assign(statement, batch, variables, rc)
            continue
        if isinstance(statement, (exp.IfBlock, exp.WhileBlock, exp.Block)):
            rc.refuse("R03", **_statement_position(statement, batch, rc))
            continue
        if isinstance(statement, exp.Execute):
            rc.refuse("R04", **_statement_position(statement, batch, rc))
            continue
        if isinstance(statement, exp.Command):
            rid = _command_refusal(statement)
            setting = None
            if rid == "R24" and (statement.name or "").upper() == "SET":
                rest = statement.args.get("expression")
                rest = rest.name if isinstance(rest, exp.Expr) else str(rest or "")
                setting = " ".join(rest.split())[:80]
            rc.refuse(rid, detail=_command_detail(statement), **_statement_position(statement, batch, rc),
                      message=None if setting is None else REFUSAL_VARIANTS["R24_set"].format(setting=setting))
            continue
        main.append((batch, statement))
        if len(main) == 1:
            main_offset = rc.data["line_offset"]
        if at_main is None:
            at_main = ({name: dict(entry) for name, entry in variables.items()}, dict(rc.session),
                       rc.data.get("use_link"))
    if transaction["begin"] or transaction["commit"]:
        if transaction["begin"] != 1 or transaction["commit"] != 1 or len(main) != 1 \
                or transaction.get("begin_at") != 0 or transaction.get("commit_at") != 1:
            rc.refuse("R10")
        elif rc.enabled("B10"):
            rc.applied("B10")
    if not main:
        rc.refuse("R25", detail="no statement is left to run")
        return None
    if len(main) > 1:
        for other_batch, other in main:
            rc.data["line_offset"] = offsets[other_batch] if other_batch < len(offsets) else 0
            refuse_scan(other, rc)  # a specific refusal (SCOPE_IDENTITY, #temp, @@ROWCOUNT) tells more
        second_batch, second = main[1]
        rc.data["line_offset"] = offsets[second_batch] if second_batch < len(offsets) else 0
        rc.refuse("R01", **_statement_position(second, second_batch, rc))
    rc.data["line_offset"] = main_offset
    variables, session, use_link = at_main
    rc.session.clear()
    rc.session.update(session)
    if use_link is None:
        rc.data.pop("use_link", None)
    else:
        rc.data["use_link"] = use_link
    batch, statement = main[0]
    group_alias_check(statement, rc)
    _inline_variables(statement, batch, variables, rc)
    return statement


def _reduce_set(statement, batch, variables, rc):
    position = _statement_position(statement, batch, rc)
    for item in statement.expressions:
        eq = item.this if isinstance(item, exp.SetItem) else item
        if not isinstance(eq, exp.EQ):
            shown = " ".join(statement.sql(dialect="tsql").split())[4:80]
            rc.refuse("R24", message=REFUSAL_VARIANTS["R24_set"].format(setting=shown), **position)
            continue
        var = _variable_name(eq.this)
        if var is not None:
            _assign(var, eq.expression, batch, variables, rc, node=eq)
            continue
        option = (eq.this.name if isinstance(eq.this, (exp.Column, exp.Identifier, exp.Var)) else "").upper()
        value_node = eq.expression
        value = (value_node.name if isinstance(value_node, (exp.Var, exp.Literal, exp.National, exp.Column,
                                                            exp.Identifier))
                 else value_node.sql(dialect="tsql")).strip()
        _apply_set_option(option, value, position, rc)


def _apply_set_option(option, value, position, rc):
    entry, shown = SET_OPTIONS.get(option, SetOption()), "%s %s" % (option, value)
    if entry.refusal_in_write is not None and rc.write:
        rc.refuse(entry.refusal_in_write, **position)
    if entry.removed_values is None or not re.fullmatch(entry.removed_values, value, re.I | re.S):
        rid, variant = next((rid, variant) for values, rid, variant in entry.refusals
                            if re.fullmatch(values, value, re.I | re.S))
        rc.refuse(rid, **position, language=value.strip("'\""),
                  message=None if variant is None else REFUSAL_VARIANTS[variant].format(option=option, value=value,
                                                                                        setting=shown))
    elif entry.session_change is not None:
        rc.session.update(entry.session_change(value))
        rc.session[option.lower() + "_at"] = position
    if option in SET_OPTIONS and rc.enabled("B02"):
        rc.applied("B02")


def _reduce_declare(statement, batch, variables, rc):
    declared = set()  # SQL Server declares the variables of one DECLARE when the statement ends (Msg 137)
    for item in statement.expressions:
        kind = item.args.get("kind")
        names = item.this if isinstance(item.this, list) else [item.this]
        if not isinstance(kind, exp.DataType):
            rc.refuse("R05", node=item)
            continue
        for name_node in names:
            var = _variable_name(name_node)
            if var is None:
                rc.refuse("R24")
                continue
            if var in variables and variables[var]["batch"] == batch:
                # SQL Server Msg 134: the batch does not compile
                rc.refuse("R49", message=REFUSAL_VARIANTS["R49_declared_twice"].format(var="@" + var))
            default = item.args.get("default")
            declared.add(var)
            if isinstance(default, exp.Expr):
                early = sorted({n for n in (_variable_name(p) for p in default.find_all(exp.Parameter)) if n}
                               & declared)
                if early:
                    rc.refuse("R49", message=REFUSAL_VARIANTS["R49_variable_in_declare"].format(var="@" + early[0]),
                              **_variable_position(early[0], batch, rc))
            variables[var] = {"type": kind, "value": None, "batch": batch, "query": False}
            if isinstance(default, exp.Expr):
                _assign(var, default, batch, variables, rc, node=item)
